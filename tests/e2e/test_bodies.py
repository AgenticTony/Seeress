"""End to end, with a real browser: the client body and its marker.

These start a real Chromium, headless, on a throwaway profile inside a throwaway Seeress
home. They never touch the user's Chrome: looking up its address fails loudly in here, and
a test that needs the personal door points it at the throwaway body. Each test stops the
browser and the daemon it started.

Run them with:  uv run pytest -m e2e
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from seeress import bodies, config
from seeress.errors import IsolationError

from .conftest import client_body

pytestmark = pytest.mark.e2e


def test_a_fresh_body_has_no_marker_and_is_accepted_once_it_has_one(home: Path) -> None:
    body = client_body()

    address = body.ensure_running(headless=True)
    fresh = bodies.attempt("client", address)

    assert address is not None
    assert fresh.readable, fresh
    assert fresh.probe is not None
    # a key that was never set is reported as absent, not as an error
    assert fresh.probe.marker is None
    assert (fresh.probe.daemon, fresh.probe.kind) == ("seeress-client", "cdp")

    bodies.ensure("client", headless=True)

    after = bodies.attempt("client", address)
    assert after.readable, after
    assert after.probe is not None
    assert after.probe.marker == body.nonce()


def test_the_marker_is_kept_when_the_browser_is_restarted(home: Path) -> None:
    body = client_body()
    bodies.ensure("client", headless=True)

    assert body.stop() is True
    deadline = time.monotonic() + 15
    while body.address() is not None and time.monotonic() < deadline:
        time.sleep(0.2)
    assert body.address() is None

    address = body.ensure_running(headless=True)
    again = bodies.attempt("client", address)

    assert again.readable, again
    assert again.probe is not None
    assert again.probe.marker == body.nonce()


def test_the_personal_door_refuses_the_client_body(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The personal door may use a cloud model. It must not read the client browser."""
    bodies.ensure("client", headless=True)
    body = client_body()
    address = body.address()
    assert address is not None
    # stand the client body where the user's Chrome would be
    monkeypatch.setattr(config, "browser_env", lambda profile: {"BU_CDP_WS": address})

    with pytest.raises(IsolationError, match="client browser"):
        bodies.ensure("personal")


def test_the_marker_origin_is_not_a_real_site() -> None:
    """Stated where it is checked: the marker's origin can never resolve."""
    assert bodies.MARKER_URL == "http://seeress.invalid/"


def test_the_door_s_check_is_not_answered_by_a_redirect() -> None:
    """The whole way, on two servers of this machine: the one on the port answers with a
    redirect to the other, which answers as a browser would, with the very address that was
    asked about. Nothing is on the address, so the answer is False, and the other server is
    not asked. No browser is started. With the redirect handler the library gives, the answer
    was True (2026-12-03)."""
    asked: list[str] = []
    port_asked: list[int] = []
    other_port: list[int] = []

    class Other(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append("another port")
            said = json.dumps(
                {"webSocketDebuggerUrl": f"ws://127.0.0.1:{port_asked[0]}/devtools/browser/none"}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(said)))
            self.end_headers()
            self.wfile.write(said)

        def log_message(self, format: str, *args: object) -> None:
            return

    class Redirecting(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append("the port")
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{other_port[0]}/json/version")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    other = ThreadingHTTPServer(("127.0.0.1", 0), Other)
    other_port.append(other.server_address[1])
    first = ThreadingHTTPServer(("127.0.0.1", 0), Redirecting)
    port_asked.append(first.server_address[1])
    threads = [
        threading.Thread(target=server.serve_forever, daemon=True) for server in (other, first)
    ]
    for thread in threads:
        thread.start()
    try:
        address = f"ws://127.0.0.1:{port_asked[0]}/devtools/browser/none"
        assert bodies.answers(address) is False
    finally:
        for server in (first, other):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=5)

    assert asked == ["the port"]
