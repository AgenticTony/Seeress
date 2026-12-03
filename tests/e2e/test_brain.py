"""End to end, without a browser: the request to a model on this machine.

Two servers on this machine, on ports the system gives: the one asked answers as no model
does, with a redirect to the other, which answers as a model would and keeps what it was
asked. Nothing here is near 9222 or 9223, and no other host is asked.

Run them with:  uv run pytest -m e2e
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from seeress import brain
from seeress.errors import BrainError

pytestmark = pytest.mark.e2e

SECRET = "a prompt that must stay on this machine"


@pytest.mark.parametrize("code", [301, 302, 303])
def test_a_model_that_answers_with_a_redirect_is_not_followed(code: int) -> None:
    """The model's address answers with a redirect to another port, where a server answers as
    a model would. The library's handler followed such an answer: the request became a GET,
    without the body but with the key in its header, and the answer from the other port was
    taken for the model's (2026-12-03). Now nothing is sent to the other port, and the status
    is reported. A 307 or 308 was never followed for a POST, by the library itself."""
    asked: list[str] = []
    first_port: list[int] = []
    other_port: list[int] = []

    class Other(BaseHTTPRequestHandler):
        """Answers as a model would, from another port, and keeps what it was asked."""

        def do_GET(self) -> None:
            self._keep("GET", b"")

        def do_POST(self) -> None:
            self._keep("POST", self.rfile.read(int(self.headers.get("Content-Length", "0"))))

        def _keep(self, how: str, body: bytes) -> None:
            asked.append(
                f"other {how} {self.path}; the key {self.headers.get('Authorization')!r};"
                f" the prompt in the body: {SECRET.encode() in body}"
            )
            said = json.dumps(
                {"choices": [{"message": {"content": "answered by the other server"}}]}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(said)))
            self.end_headers()
            self.wfile.write(said)

        def log_message(self, format: str, *args: object) -> None:
            return

    class Redirecting(BaseHTTPRequestHandler):
        """Answers with a redirect to the other port: as no model does."""

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            asked.append("first POST /chat/completions")
            self.send_response(code)
            self.send_header("Location", f"http://127.0.0.1:{other_port[0]}/chat/completions")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    other = ThreadingHTTPServer(("127.0.0.1", 0), Other)
    other_port.append(other.server_address[1])
    first = ThreadingHTTPServer(("127.0.0.1", 0), Redirecting)
    first_port.append(first.server_address[1])
    threads = [
        threading.Thread(target=server.serve_forever, daemon=True) for server in (other, first)
    ]
    for thread in threads:
        thread.start()
    try:
        model = brain.Chosen("a model", f"http://127.0.0.1:{first_port[0]}", "m", "the key")
        with pytest.raises(BrainError, match=f"answered HTTP {code}"):
            brain.chat(model, [brain.message("user", SECRET)], timeout=10)
    finally:
        for server in (first, other):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=5)

    assert asked == ["first POST /chat/completions"]
