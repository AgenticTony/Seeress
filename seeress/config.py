"""Seeress configuration: the profiles, the home folder and the settings file.

Two profiles, two doors (never a switch to forget):
  personal : the user's own Chrome. A cloud model is allowed; a local one is the fallback.
  client   : a Chromium Seeress owns. LOCAL ONLY: no cloud endpoint is even listed.

Settings that differ per machine live in SEERESS_HOME/config.toml (by default
~/.seeress/config.toml):

    [routing]
    client_domains = ["portal.corp.example.com"]   # never sent to a cloud model

    [[endpoints]]                                  # tried before the built-in ones
    name = "tenant"
    base_url = "https://models.tenant.example/v1"
    model = "tenant-large"                         # optional
    api_key_env = "TENANT_KEY"                     # optional

    [capture]                                      # every key is optional
    days = ["mon", "tue", "wed", "thu", "fri"]     # Monday to Friday when left out
    from = "08:00"                                 # 08:00 when left out
    to = "18:00"                                   # 18:00 when left out
    keep_days = 30                                 # 30 when left out
    port = 9222                                    # the port a browser started with remote
                                                   # debugging as a flag listens on, for a
                                                   # capture the system starts (macOS)

A file Seeress cannot understand raises ConfigError. It is never skipped: an ignored
setting could be the one that keeps client pages away from a cloud model.
"""

import http.client
import io
import ipaddress
import json
import os
import re
import socket
import sys
import time
import tomllib
import urllib.request
from collections.abc import Buffer, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Protocol, cast
from urllib.parse import urlsplit

from .activity import Schedule
from .errors import ConfigError

CONFIG_FILE = "config.toml"


@dataclass(frozen=True)
class Endpoint:
    """An OpenAI-compatible chat endpoint. A model of None means SEERESS_MODEL_<NAME> decides."""

    name: str
    base_url: str
    model: str | None
    api_key_env: str | None


@dataclass(frozen=True)
class Profile:
    """A door: which browser it drives and which model endpoints it may use."""

    name: str
    description: str
    endpoints: tuple[Endpoint, ...]
    browser: str


PROFILES: Mapping[str, Profile] = {
    "personal": Profile(
        name="personal",
        description="Everyday work. A cloud model is allowed; a local one is the fallback.",
        endpoints=(
            Endpoint("glm", "https://api.z.ai/api/paas/v4", None, "ZAI_API_KEY"),
            Endpoint("ollama-local", "http://localhost:11434/v1", "nemotron-3.5-lightning", None),
        ),
        browser="chrome",  # attach to the user's Chrome
    ),
    "client": Profile(
        name="client",
        description="Client work. LOCAL ONLY. Nothing leaves the machine.",
        endpoints=(
            Endpoint("ollama-local", "http://localhost:11434/v1", "nemotron-3.5-lightning", None),
        ),
        # slotstream 125B (Anthropic-native, port 11435) is the escalation tier,
        # wired via its own adapter when needed. Still local.
        browser="client-chromium",  # a Chromium on a profile Seeress owns
    ),
}

DEFAULT_PROFILE = "personal"
OLLAMA_URL = "http://localhost:11434"

# The browser-use CLI that ships in this virtual environment (it may not be on PATH).
BU_CLI = os.path.join(os.path.dirname(sys.executable), "browser-use")

CHROME_PORT_FILE = Path("Library/Application Support/Google/Chrome/DevToolsActivePort")

# How long the capture waits for the whole answer on the port the settings name, from the
# moment the ask begins, and how much of the answer it reads: the status line and the headers
# counted. The port is a number in a settings file, and anything on this machine may listen
# there. A browser answers in 592 bytes, in a few hundredths of a second (2026-12-03, on a
# Chrome 158 that Seeress started).
ASK_SECONDS = 2.0
ANSWER_AT_MOST = 4096

# The marker by which Seeress knows a browser for its own. It is a cookie of this name,
# planted at this address and nowhere else, with a value only the door that planted it
# knows. A browser that carries it is one Seeress started for a door, and nothing in it is
# a person's work. `seeress.bodies` plants it and asks for it. `seeress.capture` looks
# for it by name and site together: a page may name a cookie of its own site as the marker
# is named, and that is no marker.
MARKER_URL = "http://seeress.invalid/"
MARKER_KEY = "seeress_body"
MARKER_HOST = "seeress.invalid"

_HOSTNAME = re.compile(
    r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
    r"(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*\.?$"
)


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class CaptureSettings:
    """When the capture records, and for how long it keeps what it recorded.

    start and end are the hours of the schedule, its first and its last. In the settings
    file the end is written as the time the capture stops, so "18:00" is an end of 17.

    port is the port Chrome listens on for its DevTools, when the settings name one. The
    browser is asked there for its address only where the file Chrome publishes it cannot
    be read, as macOS does not let a capture it started read it (since 27.2.1, on
    2026-12-03): see address_on.
    """

    days: frozenset[int] = frozenset({0, 1, 2, 3, 4})
    start: int = 8
    end: int = 17
    keep_days: int = 30
    port: int | None = None

    @property
    def schedule(self) -> Schedule:
        """The schedule of the capture, as the miner reads one."""
        return Schedule(self.days, self.start, self.end)


@dataclass(frozen=True)
class Settings:
    """What the settings file says. Without a file, the lists are empty and the capture
    keeps its defaults."""

    client_domains: tuple[str, ...] = ()
    endpoints: tuple[Endpoint, ...] = ()
    capture: CaptureSettings = field(default_factory=CaptureSettings)


def seeress_home() -> Path:
    """Where Seeress keeps its own files. SEERESS_HOME moves it."""
    raw = os.environ.get("SEERESS_HOME")
    return Path(raw).expanduser() if raw else Path.home() / ".seeress"


def is_loopback(url: str) -> bool:
    """True when the URL's host is this machine: localhost or a loopback address."""
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return False
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback


def chrome_address() -> str:
    """The address Chrome publishes for the DevTools of this user's own Chrome.

    Chrome hides DevTools behind a per-client approval sheet, and publishes the live address
    in DevToolsActivePort under this user's home: the port on the first line and the path on
    the second.

    Raises what reading the file raises, because the two ways of finding nothing are not the
    same to the user. FileNotFoundError: Chrome publishes no file, because it is not running
    or has remote debugging off. PermissionError: the file is there and the system will not
    let this process read it, as macOS does not let one it started.
    """
    port, _, ws_path = (Path.home() / CHROME_PORT_FILE).read_text().strip().partition("\n")
    return f"ws://127.0.0.1:{port.strip()}{ws_path.strip()}"


# The address a browser gives of itself on its port, as Chrome gives it (seen on 2026-12-03,
# on a Chrome 158 that Seeress started with a flag): the loopback address by number, the
# port in decimal, and the path of a browser with its number. Nothing else is taken. A name,
# or another address of this machine, may be another listener than the one that answered; a
# path that ends as a tab's is another endpoint; and a query, a fragment or a user would be
# carried into the reason the connection was refused, which is logged. The capture asks by
# number, and is answered by it.
BROWSER_ON_PORT = re.compile(
    r"ws://127\.0\.0\.1:(\d{1,5})/devtools/browser/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
)


def address_on(port: int, *, ask: Callable[[str], str] | None = None) -> str | None:
    """The address the browser gives of itself on a port of this machine, or None.

    A Chrome started with remote debugging as a flag answers any process of this machine that
    asks its DevTools port for /json/version, and the answer holds the address the file holds
    (seen on 2026-12-03 on a Chrome 158 that Seeress started that way). So a capture the
    system started, which macOS does not let read that file, finds such a browser still when
    the settings name the port. A Chrome that switches remote debugging on in its own setting
    is not such a browser: it answered 404 on that path and on every other tried (seen on
    2026-12-04 on the founder's own Chrome 158), and there is no address. The port is asked
    only from the file's refusal: the file is Chrome's word about this user's own browser,
    where a port is a number in a settings file.

    This machine alone is asked, through no proxy, and no answer sends the ask elsewhere. The
    answer is used only when it is the address a browser gives of itself, as Chrome gives it
    (BROWSER_ON_PORT): ws://127.0.0.1, the port asked in decimal, and /devtools/browser/ with
    a number in Chrome's shape, and nothing more. None when nothing answers, or when what
    answers is not that.
    """
    ask = ask if ask is not None else _ask_loopback
    try:
        said = json.loads(ask(f"http://127.0.0.1:{port}/json/version"))
    except (OSError, http.client.HTTPException, ValueError):
        return None
    if not isinstance(said, dict):
        return None
    given = said.get("webSocketDebuggerUrl")
    if not isinstance(given, str):
        return None
    found = BROWSER_ON_PORT.fullmatch(given)
    return given if found is not None and found[1] == str(port) else None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """In place of the redirect handler an opener is built with, which sends a request
    wherever an answer names: to another port, or to another machine. With this one, an
    answer that sends the request elsewhere raises, as an answer that is not expected does.

    What listens on a port of this machine is trusted to be what the settings say, and is not
    known to be. The capture asks on such a port for the browser's address, a door asks
    whether a browser answers on one, and a model on this machine is asked with the prompt:
    sent elsewhere from there, it would leave the machine, past the guard that lets a client
    page speak only to a model on this machine.
    """

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def direct_opener() -> urllib.request.OpenerDirector:
    """An opener that asks this machine alone: it names no proxy, and it follows no redirect. A
    named proxy would stand between Seeress and what it asks, and see what is sent, as it would
    for a door (seeress.env)."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


class _Receiving(Protocol):
    """What _Bounded reads through: the two asks of a socket it makes itself. A test's stand-in
    for a socket is held to the same two."""

    def settimeout(self, value: float | None, /) -> None: ...
    def recv_into(self, buffer: Buffer, /, nbytes: int = 0, flags: int = 0) -> int: ...


class _Bounded(io.RawIOBase):
    """What is read of the socket that answered an ask: no more than at_most bytes, and none
    once the deadline has passed. The socket is never asked for more at a time than is left
    of the bound, so the bound holds whatever the reader above asks for; at the bound, the
    answer has ended.

    The deadline bounds the whole ask, where a timeout bounds each wait. An answer that came
    a byte at a time, each byte within the timeout, was waited for as long as it kept coming
    (2026-12-03: a byte every 0.05 seconds, and five seconds later it was waited for still).
    """

    def __init__(
        self,
        sock: _Receiving,
        at_most: int,
        deadline: float | None,
        *,
        now: Callable[[], float] | None = None,
    ) -> None:
        super().__init__()
        self._sock = sock
        self._left = at_most
        self._deadline = deadline
        self._now = now if now is not None else time.monotonic

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Buffer, /) -> int:
        if self._left <= 0:
            return 0
        left = None if self._deadline is None else self._deadline - self._now()
        if left is not None and left <= 0:
            raise TimeoutError("the ask ran out of time")
        self._sock.settimeout(left)
        read = self._sock.recv_into(memoryview(buffer)[: self._left])
        self._left -= read
        return read


class _BoundedSocket:
    """A socket as the library reads an answer through it: its file for reading is bounded
    (_Bounded). For the rest, it is the socket."""

    def __init__(self, sock: socket.socket, at_most: int, deadline: float | None) -> None:
        self._sock = sock
        self._at_most = at_most
        self._deadline = deadline

    def makefile(self, mode: str, *rest: Any) -> io.BufferedReader:
        if "r" not in mode:  # the library asks for the answer as "rb", and for nothing else
            raise OSError(f"a file is asked of the socket for {mode!r}")
        return io.BufferedReader(_Bounded(self._sock, self._at_most, self._deadline))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)


class _BoundedConnection(http.client.HTTPConnection):
    """A connection for one ask, whose answer is read bounded (_Bounded). Its deadline is the
    timeout, counted from when the connection is made: that is when the ask begins."""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        timeout: float | None = None,
        source_address: tuple[str, int] | None = None,
        blocksize: int = 8192,
    ) -> None:
        super().__init__(host, port, timeout, source_address, blocksize)
        self.deadline = None if timeout is None else time.monotonic() + timeout

    def connect(self) -> None:
        super().connect()
        if self.sock is not None:
            # the wrapper stands in for the socket, as far as the library is concerned
            self.sock = cast(
                socket.socket, _BoundedSocket(self.sock, ANSWER_AT_MOST, self.deadline)
            )


class _BoundedHTTP(urllib.request.HTTPHandler):
    """The HTTP of the ask of the port, through a connection whose answer is bounded."""

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_BoundedConnection, req)


def _ask_opener() -> urllib.request.OpenerDirector:
    """The opener of the ask of the port: as direct_opener, and its HTTP goes through a
    connection that reads at most ANSWER_AT_MOST bytes of the answer, the status line and the
    headers counted, and reads none once ASK_SECONDS have passed since the ask began.

    The ask of a model is not bounded so: its answer is long, and is read whole.
    """
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect(), _BoundedHTTP()
    )


def _ask_loopback(url: str) -> str:
    """Ask this machine, through no proxy and following no redirect (_ask_opener), and read
    at most ANSWER_AT_MOST of the answer, the status line and the headers counted, within
    ASK_SECONDS of the ask's beginning. Returns what was answered. Raises what the ask
    raises."""
    with _ask_opener().open(url, timeout=ASK_SECONDS) as answer:
        raw: bytes = answer.read(ANSWER_AT_MOST)
    return raw.decode("utf-8")


def browser_env(profile: str) -> dict[str, str]:
    """The browser address for a door that attaches to a browser it did not start.

    personal: the user's own Chrome, at the address it publishes; read it and pass it to the
    browser tool explicitly. When it cannot be read, for whatever reason, the door is given
    no address: the browser tool finds a browser of its own, or none. It is never given one
    that was made up.
    """
    if PROFILES[profile].browser != "chrome":
        return {}
    try:
        address = chrome_address()
    except (OSError, UnicodeDecodeError):
        # Chrome is not running, publishes nothing, is not this process's to read, or
        # publishes what is not text.
        return {}
    return {"BU_CDP_WS": address}


def load_settings(home: Path | None = None) -> Settings:
    """Read the settings file. Raise ConfigError when it cannot be understood."""
    path = (home or seeress_home()) / CONFIG_FILE
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return Settings()
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    try:
        document = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from exc

    routing = _table(document, "routing", path)
    endpoints = document.get("endpoints", [])
    if not isinstance(endpoints, list):
        raise ConfigError(f"{path}: 'endpoints' must be a list of tables")
    capture = document.get("capture", {})
    if not isinstance(capture, dict):
        raise ConfigError(f"{path}: 'capture' must be a table")
    return Settings(
        client_domains=_client_domains(routing, path),
        endpoints=tuple(_endpoint(item, path) for item in endpoints),
        capture=_capture(capture, path),
    )


def _table(document: Mapping[str, object], key: str, path: Path) -> Mapping[str, object]:
    extra = sorted(set(document) - {"routing", "endpoints", "capture"})
    if extra:
        raise ConfigError(f"{path}: unknown setting {extra[0]!r}")
    value = document.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{path}: {key!r} must be a table")
    return value


_HOUR = re.compile(r"([01][0-9]|2[0-3]):00")


def _capture(raw: Mapping[str, object], path: Path) -> CaptureSettings:
    """The [capture] table. Every key is optional, and each is refused unless it is whole:
    a schedule with minutes in it, or a day of the week misspelt, would record at hours
    nobody chose."""
    unknown = sorted(set(raw) - {"days", "from", "to", "keep_days", "port"})
    if unknown:
        raise ConfigError(f"{path}: unknown setting {unknown[0]!r}")
    days = raw.get("days", list(DAYS[:5]))
    if not isinstance(days, list) or not _are_days(days):
        raise ConfigError(
            f"{path}: 'days' must be a list of day names, and not empty: "
            "mon, tue, wed, thu, fri, sat or sun, in lower case."
        )
    start = _hour(raw.get("from", "08:00"), "from", path)
    stop = _hour(raw.get("to", "18:00"), "to", path, midnight=True)
    if stop <= start:
        raise ConfigError(
            f"{path}: 'to' must be after 'from'. A schedule that runs past midnight is not taken."
        )
    keep_days = raw.get("keep_days", 30)
    if isinstance(keep_days, bool) or not isinstance(keep_days, int) or keep_days < 1:
        raise ConfigError(f"{path}: 'keep_days' must be a whole number of days, 1 or more.")
    return CaptureSettings(
        frozenset(DAYS.index(day) for day in days),
        start,
        stop - 1,
        keep_days,
        _port(raw.get("port"), path),
    )


def _port(value: object, path: Path) -> int | None:
    """The port Chrome listens on, as the [capture] table names one, or None when it names
    none.

    Refused unless it is a number a port can be. A made-up one would have the capture ask
    the wrong port of this machine, and be refused, each time it tries."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise ConfigError(f"{path}: 'port' must be a port: a whole number from 1 to 65535.")
    return value


def _are_days(days: list[object]) -> bool:
    return bool(days) and all(isinstance(day, str) and day in DAYS for day in days)


def _hour(value: object, key: str, path: Path, *, midnight: bool = False) -> int:
    """A whole hour written HH:00, as its number.

    With midnight, "24:00" is taken too, as 24: it is where a schedule ends, and no hour
    begins there. Before it was refused, the latest end was "23:00", and that made 22 the
    last hour: the last hour of the day could never be captured.
    """
    if midnight and value == "24:00":
        return 24
    if not isinstance(value, str) or (found := _HOUR.fullmatch(value)) is None:
        raise ConfigError(f'{path}: {key!r} must be a whole hour written HH:00, as "08:00".')
    return int(found.group(1))


def _client_domains(routing: Mapping[str, object], path: Path) -> tuple[str, ...]:
    unknown = sorted(set(routing) - {"client_domains"})
    if unknown:
        raise ConfigError(f"{path}: unknown setting {unknown[0]!r}")
    raw = routing.get("client_domains", [])
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ConfigError(f"{path}: 'client_domains' must be a list of domain names")
    return tuple(_hostname(item, path) for item in raw)


def _hostname(raw: str, path: Path) -> str:
    value = raw.strip().lower().lstrip(".").rstrip(".")
    if not _HOSTNAME.fullmatch(value):
        raise ConfigError(
            f"{path}: {raw!r} is not a domain name. Write a hostname such as "
            '"portal.corp.example.com": no scheme, no path, no spaces.'
        )
    return value


def _endpoint(raw: object, path: Path) -> Endpoint:
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: each endpoint must be a table")
    allowed = {"name", "base_url", "model", "api_key_env"}
    if sorted(set(raw) - allowed):
        raise ConfigError(f"{path}: endpoint {raw.get('name', '')!r} has an unknown setting")
    for item in raw.values():
        if not isinstance(item, str):
            raise ConfigError(f"{path}: endpoint settings must be strings")
    name, base_url = raw.get("name"), raw.get("base_url")
    if not name or not base_url:
        raise ConfigError(f"{path}: an endpoint needs a name and a base_url")
    parts = urlsplit(base_url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise ConfigError(
            f"{path}: endpoint {name!r} needs an http or https base_url without "
            "credentials, a query or a fragment"
        )
    return Endpoint(
        name=name,
        base_url=base_url.rstrip("/"),
        model=raw.get("model") or None,
        api_key_env=raw.get("api_key_env") or None,
    )


def domain_matches(hostname: str, client_domains: Iterable[str]) -> bool:
    """True when the hostname is a client domain or one of its subdomains.

    The match is on a hostname boundary: corp.example.com covers portal.corp.example.com
    and neither notcorp.example.com nor corp.example.com.evil.example.
    """
    return any(hostname == domain or hostname.endswith(f".{domain}") for domain in client_domains)
