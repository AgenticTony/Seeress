"""Seeress configuration: the settings file, the profiles and the two doors' browser addresses.

A settings file Seeress cannot understand is an error, never a silent fallback: an
ignored setting could be the one that keeps client pages away from a cloud model.
"""

import errno
import http.client
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Buffer, Callable
from pathlib import Path

import pytest

from seeress import activity, config
from seeress.errors import ConfigError

PORT_FILE = Path("Library/Application Support/Google/Chrome/DevToolsActivePort")

CLIENT_DOMAINS = """
[routing]
client_domains = ["Portal.Corp.Example.COM.", ".intranet"]
"""

ENDPOINTS = """
[[endpoints]]
name = "tenant"
base_url = "https://models.tenant.example/v1"
model = "tenant-large"
api_key_env = "TENANT_KEY"

[[endpoints]]
name = "local-smart"
base_url = "http://127.0.0.1:11435/v1"
"""


def settings_file(home: Path, text: str) -> Path:
    path = home / ".seeress" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# ------------------------------------------------------- settings file ---


def test_without_a_settings_file_everything_is_empty(home: Path) -> None:
    assert config.load_settings() == config.Settings()


def test_client_domains_are_read_and_normalised(home: Path) -> None:
    settings_file(home, CLIENT_DOMAINS)

    settings = config.load_settings()

    assert settings.client_domains == ("portal.corp.example.com", "intranet")
    assert settings.endpoints == ()


def test_extra_endpoints_are_read(home: Path) -> None:
    settings_file(home, ENDPOINTS)

    settings = config.load_settings()

    assert settings.endpoints == (
        config.Endpoint("tenant", "https://models.tenant.example/v1", "tenant-large", "TENANT_KEY"),
        config.Endpoint("local-smart", "http://127.0.0.1:11435/v1", None, None),
    )
    assert settings.client_domains == ()


@pytest.mark.parametrize(
    "domain",
    [
        "https://portal.corp.example.com",
        "portal.corp.example.com/inbox",
        "portal corp example com",
        "corp..example.com",
        "-leading.example.com",
        "",
    ],
)
def test_a_client_domain_that_is_not_a_hostname_is_refused(home: Path, domain: str) -> None:
    settings_file(home, f'[routing]\nclient_domains = ["{domain}"]\n')

    with pytest.raises(ConfigError, match="not a domain name"):
        config.load_settings()


def test_invalid_toml_is_refused(home: Path) -> None:
    settings_file(home, "[routing\nclient_domains = [\n")

    with pytest.raises(ConfigError, match="not valid TOML"):
        config.load_settings()


def test_a_misnamed_key_is_refused_instead_of_ignored(home: Path) -> None:
    settings_file(home, '[routing]\nclient_domain = ["portal.corp.example.com"]\n')

    with pytest.raises(ConfigError, match="unknown setting 'client_domain'"):
        config.load_settings()


def test_an_unknown_top_level_table_is_refused(home: Path) -> None:
    settings_file(home, "[routing2]\nclient_domains = []\n")

    with pytest.raises(ConfigError, match="unknown setting 'routing2'"):
        config.load_settings()


@pytest.mark.parametrize(
    "url",
    [
        "ftp://models.example/v1",
        "models.example/v1",
        "https://user:secret@models.example/v1",
        "https://models.example/v1?api_key=abc",
        "https://models.example/v1#fragment",
        "https:///v1",
    ],
)
def test_an_endpoint_url_that_is_not_plain_http_is_refused(home: Path, url: str) -> None:
    settings_file(home, f'[[endpoints]]\nname = "x"\nbase_url = "{url}"\n')

    with pytest.raises(ConfigError, match="endpoint 'x'"):
        config.load_settings()


def test_an_endpoint_without_a_name_or_url_is_refused(home: Path) -> None:
    settings_file(home, '[[endpoints]]\nmodel = "m"\n')

    with pytest.raises(ConfigError, match="needs a name and a base_url"):
        config.load_settings()


def test_the_home_folder_can_be_moved_for_tests_and_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SEERESS_HOME", str(tmp_path / "elsewhere"))
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "config.toml").write_text(CLIENT_DOMAINS)

    assert config.seeress_home() == tmp_path / "elsewhere"
    assert config.load_settings().client_domains == ("portal.corp.example.com", "intranet")


# ------------------------------------------------------------- profiles ---


def test_two_profiles_exist_with_the_documented_names() -> None:
    assert set(config.PROFILES) == {"personal", "client"}
    assert config.DEFAULT_PROFILE == "personal"


def test_personal_attaches_to_chrome_and_lists_the_cloud_endpoint_first() -> None:
    profile = config.PROFILES["personal"]

    assert profile.browser == "chrome"
    assert [endpoint.name for endpoint in profile.endpoints] == ["glm", "ollama-local"]


def test_client_lists_only_a_loopback_endpoint() -> None:
    profile = config.PROFILES["client"]

    assert profile.browser == "client-chromium"
    assert all(config.is_loopback(endpoint.base_url) for endpoint in profile.endpoints)


def test_browser_tool_sits_next_to_the_interpreter() -> None:
    assert os.path.join(os.path.dirname(sys.executable), "browser-use") == config.BU_CLI


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://localhost:11434/v1", True),
        ("http://127.0.0.1:11434/v1", True),
        ("http://127.5.4.3:11435/v1", True),
        ("http://[::1]:11434/v1", True),
        ("https://localhost:8443/v1", True),
        ("https://localhost.evil.example/v1", False),
        ("https://127.0.0.1.evil.example/v1", False),
        ("https://api.z.ai/api/paas/v4", False),
        ("https://2130706433.example/v1", False),
        ("file:///etc/passwd", False),
        ("", False),
    ],
)
def test_loopback_is_decided_by_the_hostname(url: str, expected: bool) -> None:
    assert config.is_loopback(url) is expected


# ------------------------------------------------- the user's own Chrome ---


def test_personal_env_reads_the_live_websocket_address_from_chrome(home: Path) -> None:
    port_file = home / PORT_FILE
    port_file.parent.mkdir(parents=True)
    port_file.write_text("9333\n/devtools/browser/abc-def\n")

    env = config.browser_env("personal")

    assert env == {"BU_CDP_WS": "ws://127.0.0.1:9333/devtools/browser/abc-def"}


def test_personal_env_is_empty_when_chrome_publishes_nothing(home: Path) -> None:
    assert config.browser_env("personal") == {}


def test_personal_env_is_empty_when_chrome_publishes_what_is_not_text(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file is read as text, and what is not text ends the reading with an error that is
    no error of the system. A door was ended by a traceback for it, where for a file it may
    not read it is given no address."""

    def not_text() -> str:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(config, "chrome_address", not_text)

    assert config.browser_env("personal") == {}


def test_client_env_is_empty_even_when_chrome_is_running(home: Path) -> None:
    port_file = home / PORT_FILE
    port_file.parent.mkdir(parents=True)
    port_file.write_text("9333\n/devtools/browser/abc-def\n")

    assert config.browser_env("client") == {}


def refused_by_macos(monkeypatch: pytest.MonkeyPatch, error: OSError) -> None:
    """Every read of a file raises an error of the kind given, as macOS refused a process it
    started the file in Chrome's folder, on 2026-12-03."""

    def read_text(self: Path, *args: object, **kwargs: object) -> str:
        raise type(error)(*error.args)

    monkeypatch.setattr(Path, "read_text", read_text)


def test_chrome_s_address_is_read_where_chrome_publishes_it(home: Path) -> None:
    """The port is the first line, the path the second. A space left beside either is not
    part of the address."""
    port_file = home / PORT_FILE
    port_file.parent.mkdir(parents=True)
    port_file.write_text("9333 \n /devtools/browser/abc-def\n")

    assert config.chrome_address() == "ws://127.0.0.1:9333/devtools/browser/abc-def"


def test_chrome_s_address_raises_what_the_file_does_when_chrome_publishes_no_file(
    home: Path,
) -> None:
    """Chrome is not running, or has remote debugging off. The error is left for the caller
    to tell from a refusal: the two have different fixes."""
    with pytest.raises(FileNotFoundError):
        config.chrome_address()


def test_chrome_s_address_raises_the_refusal_when_macos_refuses_the_file(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused_by_macos(monkeypatch, PermissionError(errno.EPERM, "Operation not permitted"))

    with pytest.raises(PermissionError):
        config.chrome_address()


def test_personal_env_is_empty_when_macos_refuses_the_file(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The browser tool finds a browser of its own, or none. It is never given an address
    that was made up."""
    refused_by_macos(monkeypatch, PermissionError(errno.EPERM, "Operation not permitted"))

    assert config.browser_env("personal") == {}


# ------------------------------------------ the browser's address on its port ---

SAID_BY_THE_BROWSER = json.dumps(
    {
        "Browser": "Chrome/158.0.8127.91",
        "Protocol-Version": "1.3",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9333/devtools/browser/abc-def",
    }
)


def answering(text: str) -> tuple[Callable[[str], str], list[str]]:
    """A stand-in for the ask of loopback: it answers with the text, and keeps what it was
    asked."""
    asked: list[str] = []

    def ask(url: str) -> str:
        asked.append(url)
        return text

    return ask, asked


def test_the_browser_gives_its_address_to_any_process_that_asks_its_port() -> None:
    """Chrome answers a process of this machine that asks its DevTools port what the address
    is. So a capture the system started, which macOS does not let read the file in Chrome's
    folder, can find the browser when the settings name the port. Seen on 2026-12-03 on a
    Chrome 158 that Seeress started: the answer held the address the file held."""
    ask, asked = answering(SAID_BY_THE_BROWSER)

    where = config.address_on(9333, ask=ask)

    assert where == "ws://127.0.0.1:9333/devtools/browser/abc-def"
    assert asked == ["http://127.0.0.1:9333/json/version"]


def test_the_address_under_the_name_of_this_machine_is_taken_too() -> None:
    """Of this machine is what config.is_loopback decides, as for every door and endpoint:
    the name of this machine is one of its addresses. The browser answers under the name it
    was asked by, and is asked by its address."""
    under_the_name = json.dumps({"webSocketDebuggerUrl": "ws://localhost:9333/devtools/browser/ab"})
    ask, _ = answering(under_the_name)

    assert config.address_on(9333, ask=ask) == "ws://localhost:9333/devtools/browser/ab"


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("", id="nothing"),
        pytest.param("<html>a server that is no browser</html>", id="a page"),
        pytest.param(json.dumps({"Browser": "Chrome/158.0.8127.91"}), id="no address in it"),
        pytest.param(
            json.dumps({"webSocketDebuggerUrl": "ws://10.0.0.5:9333/devtools/browser/abc-def"}),
            id="an address on another machine",
        ),
        pytest.param(
            json.dumps({"webSocketDebuggerUrl": "ws://127.0.0.1:9444/devtools/browser/abc-def"}),
            id="an address on another port",
        ),
        pytest.param(
            json.dumps({"webSocketDebuggerUrl": "ws://example.com:9333/devtools/browser/x"}),
            id="an address under a name",
        ),
        pytest.param(
            json.dumps({"webSocketDebuggerUrl": "ws://127.0.0.1:9333/devtools/page/abc-def"}),
            id="the address of a tab, and not of the browser",
        ),
        pytest.param(
            json.dumps({"webSocketDebuggerUrl": "wss://127.0.0.1:9333/devtools/browser/abc"}),
            id="another scheme",
        ),
        pytest.param(json.dumps({"webSocketDebuggerUrl": 9333}), id="a number"),
        pytest.param(
            json.dumps({"webSocketDebuggerUrl": "ws://127.0.0.1:none/devtools/browser/abc-def"}),
            id="a port that is no number",
        ),
        pytest.param(
            json.dumps({"webSocketDebuggerUrl": "ws://[::1:9333/devtools/browser/abc-def"}),
            id="a host that is cut short",
        ),
        pytest.param("[]", id="a list"),
        pytest.param('{"webSocketDebuggerUrl": "ws://127.0.0.1:9333/', id="cut short"),
    ],
)
def test_what_is_not_a_browser_s_address_on_this_machine_and_port_is_no_address(
    text: str,
) -> None:
    """The port is a number in a settings file, and anything on this machine can listen
    there. The answer is used only when it is a browser's address, of this machine, on the
    port asked: the capture is connected to nothing else."""
    ask, _ = answering(text)

    assert config.address_on(9333, ask=ask) is None


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"), id="no text"
        ),
        pytest.param(http.client.RemoteDisconnected("closed without a response"), id="no response"),
        pytest.param(http.client.BadStatusLine("garbage"), id="no HTTP in it"),
        pytest.param(TimeoutError("timed out"), id="too slow"),
        pytest.param(ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"), id="closed"),
    ],
)
def test_when_the_port_does_not_answer_as_a_browser_does_there_is_no_address(
    error: Exception,
) -> None:
    """Chrome may be on another port, or not running, or something else may listen there. The
    capture goes on, and is refused as it was."""

    def ask(url: str) -> str:
        raise error

    assert config.address_on(9333, ask=ask) is None


class Answered:
    """What the ask of loopback gets back from the port: a body it can read."""

    def __init__(self, body: bytes) -> None:
        self.body = body
        self.reads: list[int | None] = []

    def read(self, size: int | None = -1) -> bytes:
        self.reads.append(size)
        return self.body

    def __enter__(self) -> "Answered":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None


def test_the_port_is_asked_through_no_proxy_and_a_bounded_length_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A proxy named for this machine would stand between the capture and the browser. And
    the port is a number in a settings file: what answers there is read a bounded length,
    whatever it is."""
    answered = Answered(SAID_BY_THE_BROWSER.encode())
    built: list[tuple[urllib.request.BaseHandler, ...]] = []
    build = urllib.request.build_opener

    def through_no_proxy(
        *handlers: urllib.request.BaseHandler,
    ) -> urllib.request.OpenerDirector:
        built.append(handlers)
        return build(*handlers)

    def opened(
        self: urllib.request.OpenerDirector, url: str, timeout: float | None = None
    ) -> Answered:
        assert (url, timeout) == ("http://127.0.0.1:9333/json/version", config.ASK_SECONDS)
        return answered

    # A proxy is named, as it is on machines behind one: it must not stand in between.
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9/")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9/")
    monkeypatch.setattr(urllib.request, "build_opener", through_no_proxy)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", opened)

    assert config.address_on(9333) == "ws://127.0.0.1:9333/devtools/browser/abc-def"
    given = [handler for handler in built[0] if isinstance(handler, urllib.request.ProxyHandler)]
    assert [getattr(handler, "proxies", "not a ProxyHandler") for handler in given] == [{}]
    assert answered.reads == [config.ANSWER_AT_MOST]


def test_an_answer_that_sends_the_ask_of_the_port_elsewhere_is_not_followed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What listens on the port is trusted to be the browser, and is not known to be. An
    answer that sends the ask elsewhere, to another port or to another machine, is not
    followed: the opener Python builds by default follows one, and so took another server's
    answer (tried on 2026-12-03, on two servers of this machine). So the ask is made by an
    opener that refuses a redirect, as it refuses a proxy. The ask itself is a double here:
    what is held is what the opener does with the answer. The answer of the port is handed to
    the opener as the loop hands it: a body, which the redirect handler of the library reads
    before it sends the ask on."""
    built: list[urllib.request.OpenerDirector] = []
    build = urllib.request.build_opener

    def built_as_given(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
        opener = build(*handlers)
        built.append(opener)
        return opener

    sent_on: list[str] = []

    def opened(
        self: urllib.request.OpenerDirector, url: str, timeout: float | None = None
    ) -> Answered:
        sent_on.append(url)
        return Answered(SAID_BY_THE_BROWSER.encode())

    monkeypatch.setattr(urllib.request, "build_opener", built_as_given)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", opened)

    assert config.address_on(9333) is not None

    (opener,) = built
    asked = urllib.request.Request("http://127.0.0.1:9333/json/version")
    asked.timeout = config.ASK_SECONDS  # set by the opener when it opens a request
    elsewhere_to = (
        "http://127.0.0.1:1/json/version",  # another port of this machine
        "https://example.com/json/version",  # another machine
        "ftp://127.0.0.1/json/version",  # a scheme the library follows too
    )
    for code in (301, 302, 303, 307, 308):
        for other in elsewhere_to:
            elsewhere = http.client.HTTPMessage()
            elsewhere["Location"] = other
            with pytest.raises(urllib.error.HTTPError):
                opener.error("http", asked, io.BytesIO(b""), code, "a redirect", elsewhere)
    assert sent_on == ["http://127.0.0.1:9333/json/version"]


class Trickling:
    """A socket that answers each ask with the next of its pieces, and says what was asked of
    it: how much at a time, and how long it was told to wait. To read from a socket, nothing
    is asked of it but this."""

    def __init__(self, pieces: list[bytes]) -> None:
        self.pieces = pieces
        self.asked: list[int] = []
        self.waits: list[float | None] = []

    def settimeout(self, seconds: float | None) -> None:
        self.waits.append(seconds)

    def recv_into(self, buffer: Buffer, nbytes: int = 0, flags: int = 0) -> int:
        view = memoryview(buffer)
        self.asked.append(view.nbytes)
        piece = self.pieces.pop(0) if self.pieces else b""
        view[: len(piece)] = piece
        return len(piece)


def test_no_more_is_asked_of_the_socket_than_is_left_of_the_bound() -> None:
    """The library reads the status line and the headers of an answer before it looks at the
    body, in pieces of its own choosing: with the body alone bounded, an answer with 98
    header lines, 96 of them of 60,000 bytes, was read whole, 5,761,005 bytes of it, and the
    address in it was taken (2026-12-03). So the bound is kept where the bytes come in. Five
    bytes may be read; the reader's own buffer is larger than that, so each ask is for all
    that is left: five, then three, and then no more is asked."""
    sock = Trickling([b"ab", b"cde", b"f"])

    answer = io.BufferedReader(config._Bounded(sock, 5, None))

    assert answer.read(100) == b"abcde"
    assert answer.read(100) == b""
    assert sock.asked == [5, 3]


def test_once_the_deadline_is_past_the_socket_is_not_asked_again() -> None:
    """A timeout bounds each wait, and the whole ask has one deadline: an answer a byte at a
    time, each within the timeout, was waited for as long as it kept coming. Each wait is for
    the time left, and once the deadline is past nothing more is asked of the socket."""
    tick = [10.0]
    sock = Trickling([b"a"])

    answer = io.BufferedReader(config._Bounded(sock, 100, 12.5, now=lambda: tick[0]))
    assert answer.read(1) == b"a"
    assert sock.waits == [2.5]

    tick[0] = 12.5
    with pytest.raises(TimeoutError, match="ran out of time"):
        answer.read(1)
    assert sock.waits == [2.5]


def test_the_ask_of_the_port_is_bounded_and_the_ask_of_a_model_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What is handed to the builder of openers. For the ask of the port: no proxy, no
    redirect, and HTTP through the bounded connection. For the ask of a model: the first two
    and not the third, for its answer is long and is read whole."""
    built: list[tuple[urllib.request.BaseHandler, ...]] = []
    build = urllib.request.build_opener

    def built_as_given(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
        built.append(handlers)
        return build(*handlers)

    monkeypatch.setattr(urllib.request, "build_opener", built_as_given)

    config._ask_opener()
    config.direct_opener()

    (port, model) = built
    assert [type(handler) for handler in port] == [
        urllib.request.ProxyHandler,
        config.NoRedirect,
        config._BoundedHTTP,
    ]
    assert [type(handler) for handler in model] == [urllib.request.ProxyHandler, config.NoRedirect]


def test_the_time_of_an_ask_runs_from_when_it_begins() -> None:
    """The deadline is set when the connection is made, which is when the ask begins, and not
    when the answer starts to come, nor again at each wait: an answer may keep the library
    waiting before its first byte, and between its lines. A connection is made nothing of
    until it is connected, so no socket is asked for here."""
    before = time.monotonic()
    connection = config._BoundedConnection("127.0.0.1", 9333, timeout=config.ASK_SECONDS)
    after = time.monotonic()

    assert connection.deadline is not None
    assert before + config.ASK_SECONDS <= connection.deadline <= after + config.ASK_SECONDS
    assert config._BoundedConnection("127.0.0.1", 9333).deadline is None


# ------------------------------------------------------- capture settings ---


CAPTURE = """
[capture]
days = ["mon", "wed", "fri"]
from = "09:00"
to = "17:00"
keep_days = 7
port = 9222
"""


def test_the_capture_settings_are_read(home: Path) -> None:
    settings_file(home, CAPTURE)

    capture = config.load_settings().capture

    assert (capture.days, capture.start, capture.end, capture.keep_days, capture.port) == (
        frozenset({0, 2, 4}),
        9,
        16,
        7,
        9222,
    )
    assert capture.schedule == activity.Schedule(frozenset({0, 2, 4}), 9, 16)


def test_the_capture_settings_by_default_are_monday_to_friday_eight_to_six(
    home: Path,
) -> None:
    """For thirty days. They are the schedule the miner has always kept."""
    capture = config.load_settings().capture

    assert (capture.days, capture.start, capture.end, capture.keep_days) == (
        frozenset({0, 1, 2, 3, 4}),
        8,
        17,
        30,
    )
    assert capture.port is None  # the file Chrome publishes is the only place looked
    from seeress import miner

    assert capture.schedule == activity.DEFAULT_SCHEDULE
    assert capture.schedule == miner.DEFAULT_SCHEDULE


def test_a_settings_file_without_the_capture_section_has_the_defaults(home: Path) -> None:
    settings_file(home, CLIENT_DOMAINS)

    assert config.load_settings().capture == config.CaptureSettings()


@pytest.mark.parametrize(
    "text, message",
    [
        pytest.param(
            '[capture]\nday = ["mon"]\n', "unknown setting 'day'", id="a key it does not know"
        ),
        pytest.param('[capture]\ndays = ["monday"]\n', "'days'", id="a day not of the seven"),
        pytest.param('[capture]\ndays = ["MON"]\n', "'days'", id="a day in upper case"),
        pytest.param("[capture]\ndays = []\n", "'days'", id="no day at all"),
        pytest.param('[capture]\ndays = "mon"\n', "'days'", id="days as a text"),
        pytest.param("[capture]\ndays = [1]\n", "'days'", id="a day as a number"),
        pytest.param('[capture]\nfrom = "08:30"\n', "'from'", id="a start with minutes"),
        pytest.param('[capture]\nto = "18:30"\n', "'to'", id="an end with minutes"),
        pytest.param('[capture]\nfrom = "8:00"\n', "'from'", id="a start not written as HH:00"),
        pytest.param('[capture]\nfrom = "25:00"\n', "'from'", id="an hour that is none"),
        pytest.param("[capture]\nfrom = 8\n", "'from'", id="a start as a number"),
        pytest.param('[capture]\nto = "07:00"\n', "'to'", id="an overnight schedule"),
        pytest.param('[capture]\nto = "08:00"\n', "'to'", id="a schedule with no time in it"),
        # Refused as an hour that is none, and not because the default end would come before
        # it: so the message says.
        pytest.param(
            '[capture]\nfrom = "24:00"\n',
            "'from' must be a whole hour written HH:00",
            id="a start at midnight",
        ),
        pytest.param('[capture]\nto = "24:30"\n', "'to'", id="an end with minutes past midnight"),
        pytest.param("[capture]\nkeep_days = 0\n", "'keep_days'", id="nothing kept"),
        pytest.param('[capture]\nkeep_days = "30"\n', "'keep_days'", id="days as a text"),
        pytest.param("[capture]\nkeep_days = 2.5\n", "'keep_days'", id="days with a fraction"),
        pytest.param("[capture]\nkeep_days = true\n", "'keep_days'", id="days as true"),
        pytest.param("[capture]\nport = 0\n", "'port' must be a port", id="no port at all"),
        pytest.param(
            "[capture]\nport = 65536\n", "'port' must be a port", id="a number that is no port"
        ),
        pytest.param('[capture]\nport = "9222"\n', "'port' must be a port", id="a port as a text"),
        pytest.param(
            "[capture]\nport = 9222.0\n", "'port' must be a port", id="a port that is not whole"
        ),
        pytest.param("[capture]\nport = true\n", "'port' must be a port", id="a port as true"),
    ],
)
def test_a_capture_setting_seeress_cannot_understand_is_refused(
    home: Path, text: str, message: str
) -> None:
    """Never skipped: an ignored setting could be the one that was meant to keep the
    capture to working hours."""
    path = settings_file(home, text)

    with pytest.raises(ConfigError) as caught:
        config.load_settings()

    assert str(path) in str(caught.value)
    assert message in str(caught.value)


def test_a_capture_setting_that_is_no_table_is_refused(home: Path) -> None:
    settings_file(home, "capture = 1\n")

    with pytest.raises(ConfigError, match="'capture' must be a table"):
        config.load_settings()


def test_a_schedule_may_end_at_midnight(home: Path) -> None:
    """The latest end taken was "23:00", and that made 22 the last hour: the last hour of the
    day could never be captured. "24:00" is where a schedule ends, and no hour begins there."""
    settings_file(home, '[capture]\nfrom = "22:00"\nto = "24:00"\n')

    schedule = config.load_settings().capture.schedule

    assert (schedule.start, schedule.end) == (22, 23)
    late = time.mktime((2026, 11, 20, 23, 30, 0, 0, 0, -1))  # a Friday, half past eleven
    assert activity.due(late, schedule)
