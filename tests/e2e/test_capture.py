"""End to end, with a real browser: the capture.

These start a real Chromium, headless, on a throwaway profile inside a throwaway Seeress
home, and the capture on a connection of its own to it. Each test stops the browser. None
of them attaches to the user's Chrome: looking up its address fails loudly in the fixture.
One runs the browser tool, to plant the marker as the product does, and that tool's library
asks 127.0.0.1:9222 for a browser's version before it reads the address Seeress gave it. It
is a read of a version string on this machine, and the README says so under Development.

A copy, a cut and a paste are not made by the browser here: each reads or overwrites the
clipboard of the machine. The listener of the capture is handed the event the browser would
have made, in the world it runs in, and the line it leaves is read like any other.

Run them with:  .venv/bin/python -m pytest -m e2e
"""

import gc
import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Buffer, Callable, Iterator
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from seeress import activity, bodies, capture, config
from seeress.errors import CaptureError

from .cdp import Browser, listened, until

pytestmark = pytest.mark.e2e

TITLE = "A page whose title must never be written"
QUERY = "a-query-that-must-never-be-written"
TYPED = "Qx7-violet-orchid-9Z"
# When this module was loaded: after the process that runs it began, before any of its tests.
LOADED_AT = time.time()
# A browser's number, in the shape Chrome gives one: the capture takes an address from a
# port only in that shape (seeress.config.address_on).
A_NUMBER = "00000000-0000-4000-8000-000000000000"

PAGE = f"""<!doctype html>
<html><head><title>{TITLE}</title><meta charset="utf-8"></head>
<body>
<h1>A page for the capture</h1>
<form id="signup" onsubmit="return false">
  <input name="query" type="text">
  <input name="secret" type="password">
  <input name="code" autocomplete="one-time-code">
  <input name="card" autocomplete="cc-number">
  <input name="many" autocomplete="section-pay cc-csc">
  <input name="field-4711">
  <select name="country"><option value="se">Sweden</option>
  <option value="dk">Denmark</option></select>
  <button type="button" data-testid="save">Save</button>
  <button type="submit">Send</button>
</form>
<div id="box"><span id="item-4711">x</span><button id="btn-9">Plain</button></div>
<my-widget><span>inside a custom element</span></my-widget>
<iframe src="/frame" title="a frame"></iframe>
<script>
  window.whatThePageSees = () =>
    typeof window.seeressEvent + " and " + typeof window.__seeressListening;
</script>
</body></html>"""

FRAME = """<!doctype html><title>A frame</title>
<button data-testid="in-frame">In a frame</button>"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/redirect"):
            # Answered with a redirect to another page of this site, as a page's script may ask.
            self.send_response(302)
            self.send_header("Location", "/arrived")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        page = FRAME.encode("utf-8") if self.path.startswith("/frame") else PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def site() -> Iterator[str]:
    """Pages served on this machine. The origin is returned."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def written_into(home: Path) -> Callable[[activity.Event], None]:
    """What the capture gives its events to: the record under this home."""

    def emit(event: activity.Event) -> None:
        activity.write_event(home, event)

    return emit


class Recording:
    """The capture on a browser Seeress started, writing into the Seeress home of the test."""

    def __init__(self, address: str, home: Path) -> None:
        self.home = home
        self.recorder = capture.Recorder(address, written_into(home))

    def start(self) -> None:
        self.recorder.start()

    def events(self) -> list[activity.Event]:
        return activity.read_events(self.home)

    def kinds(self) -> list[str]:
        return [event.kind for event in self.events()]

    def of_kind(self, kind: str) -> list[activity.Event]:
        return [event for event in self.events() if event.kind == kind]

    def written(self) -> str:
        """All that the capture wrote, as text."""
        return "".join(
            path.read_text(encoding="utf-8")
            for path in sorted((self.home / "watch").glob("activity-*.jsonl"))
        )

    def stop(self) -> None:
        self.recorder.stop()


def record_on(home: Path, address: str) -> Recording:
    """The capture started on the browser, and waited for until it has begun.

    A browser tells of the tabs that are open before it answers the first commands of the
    capture, and the capture has begun once it has attached them. A tab opened after that
    leaves a line for its page. One opened before is a tab the capture found open, and leaves
    none. So a tab is opened on the empty page, which leaves no line either way, and the
    capture is listened for in it. Before this wait, which of the two a test's tab was
    depended on a race of milliseconds.
    """
    recording = Recording(address, home)
    recording.start()
    own = Browser(address)
    try:
        probe = own.tab("about:blank")
        listened(probe)
        probe.close()
    finally:
        own.close()
    return recording


def parts_of(text: str, least: int = 4) -> list[str]:
    """Every run of least characters or more in text."""
    return [
        text[start:end] for start in range(len(text)) for end in range(start + least, len(text) + 1)
    ]


def nothing_of(typed: str, written: str) -> None:
    """No part of what was typed, four characters or more, is in what was written."""
    assert typed not in written
    leaks = [part for part in parts_of(typed) if part in written]
    assert leaks == [], f"{leaks[:3]} of what was typed is in what was written"


def waited_a_moment() -> None:
    """Long enough for an event that was sent to arrive. Nothing else."""
    time.sleep(0.6)


# ------------------------------------------------------------------- the plan ---


def test_a_click_in_a_page_is_an_event_with_the_site_and_the_path(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/one/two?token={QUERY}#top")
    try:
        listened(tab)
        tab.click('[data-testid="save"]')
        (event,) = until(lambda: recording.of_kind("click"), "a click event", 10)

        assert (event.site, event.path) == ("127.0.0.1", "/one/two")
        assert event.target == tab.id[:8]
        assert event.action == activity.Action(
            "click", "button", 'button[data-testid="save"]', None
        )
        written = recording.written()
        nothing_of(QUERY, written)
        assert TITLE not in written
        assert [path.name for path in (home / "watch").iterdir()] == [
            f"activity-{time.strftime('%Y%m%d')}.jsonl"
        ]
    finally:
        tab.close()
        recording.stop()


def test_what_a_person_types_is_in_no_event(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.type_text(TYPED, 'input[name="query"]')
        (event,) = until(lambda: recording.of_kind("input"), "an input event", 10)

        assert event.action is not None and event.action.field == "text"
        nothing_of(TYPED, recording.written())
    finally:
        tab.close()
        recording.stop()


def test_a_page_in_a_second_context_of_the_browser_is_not_captured(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    context = own.private_context()
    private = own.tab(f"{site}/private", context=context)
    open_page = own.tab(f"{site}/open")
    try:
        private.wait_loaded()
        private.click('[data-testid="save"]')
        waited_a_moment()

        listened(open_page)
        open_page.click('[data-testid="save"]')
        until(
            lambda: len(recording.of_kind("click")) == 1,
            "the click in the page of the default context",
            10,
        )

        # A line for the page the tab was opened at, and the click on it. And nothing for
        # the page of the other context: neither a line for its page nor for the click.
        assert [(event.kind, event.path) for event in recording.events()] == [
            ("navigate", "/open"),
            ("click", "/open"),
        ]
    finally:
        open_page.close()
        private.close()
        own.call("Target.disposeBrowserContext", {"browserContextId": context})
        recording.stop()


# ------------------------------------------------------- what the listener does ---


def test_a_click_inside_a_frame_is_not_the_person_s_click(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        in_frame = (
            'document.querySelector("iframe").contentDocument'
            ".querySelector('[data-testid=\"in-frame\"]')"
        )
        until(lambda: tab.run(f"!!{in_frame}"), "the frame to have loaded", 10)
        x, y = tab.run(
            "(() => { const outer = document.querySelector('iframe').getBoundingClientRect();"
            f" const inner = {in_frame}.getBoundingClientRect();"
            " return [outer.left + inner.left + inner.width / 2,"
            " outer.top + inner.top + inner.height / 2]; })()"
        )
        tab.click_at(x, y)  # a mouse's click, on the button that is in the frame
        waited_a_moment()

        tab.click('[data-testid="save"]')
        until(lambda: len(recording.of_kind("click")) == 1, "the click in the page", 10)
        waited_a_moment()

        assert [
            event.action and event.action.fingerprint for event in recording.of_kind("click")
        ] == ['button[data-testid="save"]']
    finally:
        tab.close()
        recording.stop()


@pytest.mark.parametrize(
    "selector, field",
    [
        pytest.param('input[name="secret"]', "password", id="a password"),
        pytest.param('input[name="code"]', "one-time-code", id="a one-time code"),
        pytest.param('input[name="card"]', "card", id="a card number"),
        pytest.param('input[name="many"]', "card", id="a card code, named after another token"),
        pytest.param('input[name="query"]', "text", id="text"),
    ],
)
def test_the_kind_of_a_field_is_what_the_page_says_it_is_and_its_content_is_never_read(
    home: Path, browser: tuple[Browser, str], site: str, selector: str, field: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.type_text(TYPED, selector)
        (event,) = until(lambda: recording.of_kind("input"), f"an input event for {selector}", 10)

        assert event.action is not None and event.action.field == field
        nothing_of(TYPED, recording.written())
    finally:
        tab.close()
        recording.stop()


def test_the_digits_of_a_name_are_replaced_and_an_id_with_digits_is_no_name(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.type_text(TYPED, 'input[name="field-4711"]')
        tab.click("#btn-9")
        until(
            lambda: recording.kinds() == ["navigate", "input", "click"],
            "the line of the page, an input and a click",
            10,
        )

        _, named, placed = (event.action for event in recording.events())
        assert named is not None and named.fingerprint == 'input[name="field-####"]'
        assert placed is not None
        assert placed.fingerprint == (
            "html:nth-child(1)>body:nth-child(2)>div:nth-child(3)>button:nth-child(2)"
        )
    finally:
        tab.close()
        recording.stop()


def test_a_click_on_a_custom_element_is_a_click_on_an_element(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        # The element itself is clicked, on padding of its own: a mouse that clicked in the
        # middle of it would click the text inside it.
        x, y = tab.run(
            "(() => { const w = document.querySelector('my-widget'); w.style.padding = '12px';"
            " const r = w.getBoundingClientRect(); return [r.left + 4, r.top + 4]; })()"
        )
        tab.click_at(x, y)
        (event,) = until(lambda: recording.of_kind("click"), "a click event", 10)

        assert event.action is not None
        assert event.action.tag == "my-widget"
        assert (
            event.action.fingerprint == "html:nth-child(1)>body:nth-child(2)>my-widget:nth-child(4)"
        )
    finally:
        tab.close()
        recording.stop()


def test_an_input_is_reported_once_per_visit_of_a_field(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.type_text("first", 'input[name="query"]')
        until(lambda: len(recording.of_kind("input")) == 1, "the first input", 10)

        tab.type_text("second", 'input[name="query"]')
        waited_a_moment()
        assert len(recording.of_kind("input")) == 1

        tab.leave('input[name="query"]')
        tab.type_text("third", 'input[name="query"]')
        until(
            lambda: len(recording.of_kind("input")) == 2,
            "the input after the field lost the focus",
            10,
        )
    finally:
        tab.close()
        recording.stop()


def test_a_select_is_reported_once_as_a_select(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.pick("select", "d")  # for Denmark, as a keyboard chooses
        (event,) = until(lambda: recording.of_kind("select"), "a select event", 10)
        waited_a_moment()

        # The line of the page, then the select once: not the input a select also fires.
        assert recording.kinds() == ["navigate", "select"]
        assert event.action == activity.Action("select", "select", 'select[name="country"]', None)
    finally:
        tab.close()
        recording.stop()


def test_a_submit_is_reported(home: Path, browser: tuple[Browser, str], site: str) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.click('button[type="submit"]')  # as a person submits a form: its button is clicked
        (event,) = until(lambda: recording.of_kind("submit"), "a submit event", 10)

        assert event.action == activity.Action("submit", "form", 'form[id="signup"]', None)
    finally:
        tab.close()
        recording.stop()


def test_the_page_s_own_scripts_can_neither_see_the_listener_nor_report_in_its_place(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.click('[data-testid="save"]')
        until(lambda: recording.of_kind("click"), "a click, which shows the listener is in", 10)

        assert tab.run("window.whatThePageSees()") == "undefined and undefined"
        forged = tab.run(
            "(() => { try { window.seeressEvent(JSON.stringify("
            "{type: 'input', tag: 'input', fingerprint: 'forged', field: 'text'}));"
            " return 'called'; } catch (error) { return error.name; } })()"
        )
        assert forged == "TypeError"
        tab.click('[data-testid="save"]')
        until(lambda: len(recording.of_kind("click")) == 2, "the second click", 10)

        assert recording.kinds() == ["navigate", "click", "click"]
        assert "forged" not in recording.written()
    finally:
        tab.close()
        recording.stop()


# ---------------------------------------------------- a copy, a cut and a paste ---

# What a person types into a field after a paste. None of it is ever in the record.
AFTER_PASTE = "Rw3-amber-heron-5T"
# What a person copies, cuts or pastes. The browser hands it with the event, and the listener
# never reads it: none of it is ever in the record.
CLIPPED = "Hm4-slate-curlew-8B"


@pytest.mark.parametrize(
    ("name", "field"),
    [
        pytest.param("query", "text", id="a text field"),
        pytest.param("secret", "password", id="a password field"),
    ],
)
def test_a_paste_into_a_field_is_one_line_and_no_line_for_the_change_it_made(
    home: Path, browser: tuple[Browser, str], site: str, name: str, field: str
) -> None:
    """The plan's test for a paste, as far as it can be made without the clipboard of the
    machine. The browser says a paste twice: as a paste, and then as the change it made in
    the field, an input. The first is a line, with the element and the kind of the field. The
    second is not: a paste into a field is one event.

    The browser hands what was pasted with the event, and the field holds it. None of it is in
    the record. What is typed into the field after the paste is another thing, and is a line,
    as any input is: the field had been reported by nothing since it was focused. One that
    had been is reported once for that visit of the keyboard, and not again."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        selector = f'input[name="{name}"]'
        tab.to_listener("paste", selector, clipped=CLIPPED)
        (pasted,) = until(lambda: recording.of_kind("paste"), "a paste event", 10)
        nothing_of(CLIPPED, recording.written())

        assert pasted.action == activity.Action("paste", "input", selector, field)
        tab.to_listener("input", selector, inputType="insertFromPaste")
        waited_a_moment()
        assert recording.kinds() == ["navigate", "paste"]

        tab.type_text(AFTER_PASTE, selector)
        until(lambda: len(recording.of_kind("input")) == 1, "an input after the paste", 10)
        assert recording.kinds() == ["navigate", "paste", "input"]
        nothing_of(CLIPPED, recording.written())
        nothing_of(AFTER_PASTE, recording.written())
    finally:
        tab.close()
        recording.stop()


def test_a_cut_from_a_field_is_one_line_and_no_line_for_the_change_it_made(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """A cut is said twice too: as a cut, and as the change it made in the field. A field that
    was cut from and never typed into has one line, and it is the cut's. The browser hands
    what was cut with the event, and the field held it. None of it is in the record."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.to_listener("cut", 'input[name="query"]', clipped=CLIPPED)
        tab.to_listener("input", 'input[name="query"]', inputType="deleteByCut")
        (cut,) = until(lambda: recording.of_kind("cut"), "a cut event", 10)
        nothing_of(CLIPPED, recording.written())
        waited_a_moment()

        assert cut.action == activity.Action("cut", "input", 'input[name="query"]', "text")
        assert recording.kinds() == ["navigate", "cut"]
        nothing_of(CLIPPED, recording.written())
    finally:
        tab.close()
        recording.stop()


def test_a_copy_leaves_one_line(home: Path, browser: tuple[Browser, str], site: str) -> None:
    """A copy is made on a selection as often as in a field. The element is the one the browser
    says it was made on, and it is no field. What was copied is selected in it, the browser
    hands it with the event, and it is never read: none of it is in the record."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.to_listener("copy", "#box", clipped=CLIPPED)
        (copied,) = until(lambda: recording.of_kind("copy"), "a copy event", 10)
        nothing_of(CLIPPED, recording.written())
        waited_a_moment()

        assert copied.action == activity.Action("copy", "div", 'div[id="box"]', "other")
        assert recording.kinds() == ["navigate", "copy"]
        nothing_of(CLIPPED, recording.written())
        assert TITLE not in recording.written()
    finally:
        tab.close()
        recording.stop()


def test_a_copy_a_cut_and_a_paste_a_page_s_script_makes_are_not_taken_for_a_person_s(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """A page can say that a copy, a cut or a paste happened, and a script of its could say so
    a hundred times a minute. The browser does not trust such an event, and neither does the
    capture. The page's own listener at the window hears them, as the capture's does."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        heard = tab.run(
            "(() => { window.heard = [];"
            " for (const type of ['copy', 'cut', 'paste']) {"
            "  window.addEventListener(type, (event) => window.heard.push(event.isTrusted), true);"
            "  document.querySelector('input[name=query]').dispatchEvent("
            "   new ClipboardEvent(type, {bubbles: true}));"
            " }"
            " return window.heard; })()"
        )
        waited_a_moment()

        assert heard == [False, False, False]
        # Nothing but the line of the page the tab was opened at.
        assert recording.kinds() == ["navigate"]
    finally:
        tab.close()
        recording.stop()


# ------------------------------------------------------------- the connection ---


def test_a_page_open_before_the_capture_started_is_listened_to(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    tab = own.tab(f"{site}/")
    try:
        tab.wait_loaded()  # open before the capture is, which is the point
        recording = record_on(home, address)
        listened(tab)

        def a_click() -> list[activity.Event]:
            tab.click('[data-testid="save"]')
            return recording.of_kind("click")

        until(a_click, "a click on a page that was already open", 10)
        waited_a_moment()
        # And no line for a navigation. The browser told of the tab before it answered the
        # first commands of the capture, and a tab the capture found open is not a page the
        # person went to while it watched.
        assert recording.of_kind("navigate") == []
        assert recording.of_kind("click")
    finally:
        tab.close()
        if "recording" in locals():
            recording.stop()


def test_a_navigation_keeps_the_listener(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.click('[data-testid="save"]')
        until(lambda: len(recording.of_kind("click")) == 1, "the click on the first page", 10)

        tab.go(f"{site}/second")
        listened(tab)
        tab.click('[data-testid="save"]')
        until(lambda: len(recording.of_kind("click")) == 2, "the click on the second page", 10)

        assert [(event.kind, event.path) for event in recording.events()] == [
            ("navigate", "/"),
            ("click", "/"),
            ("navigate", "/second"),
            ("click", "/second"),
        ]
    finally:
        tab.close()
        recording.stop()


def test_a_navigation_leaves_one_line_and_the_title_is_in_no_line(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """The plan's test. A line is written for each page a tab goes to, as the older logger
    wrote one. Until 2026-12-03 the capture wrote none: a line was written for a click, an
    input, a submit or a select inside a page, so a day of reading and navigating showed
    nothing in its record. Found on the first run beside the older logger, on 2026-11-26:
    by eight the one held 88 navigations, and the other none.

    The line says the site, the path without its query and its fragment, the tab and the
    second. The browser gives the title of the page with its address, and no line holds it.
    """
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        (opened,) = recording.events()  # the page the tab was opened at
        assert opened.kind == "navigate"

        tab.go(f"{site}/second?token={QUERY}#top")
        listened(tab)
        waited_a_moment()

        (first, second) = recording.events()
        assert first == opened
        assert (second.kind, second.site, second.path, second.target, second.action) == (
            "navigate",
            "127.0.0.1",
            "/second",
            tab.id[:8],
            None,
        )
        # The browser tells of the tab again when only the fragment or the query of its
        # address changes. Neither is another page, and neither leaves a line.
        tab.run("location.hash = 'another'")
        tab.run("history.pushState({}, '', '/second?token=again')")
        waited_a_moment()
        assert recording.events() == [first, second]
        written = recording.written()
        nothing_of(QUERY, written)
        assert TITLE not in written
        assert [path.name for path in (home / "watch").iterdir()] == [
            f"activity-{time.strftime('%Y%m%d')}.jsonl"
        ]

        # And the page it came to is listened to: the first click there is an event, with
        # that page's site and path.
        tab.click('[data-testid="save"]')
        (event,) = until(lambda: recording.of_kind("click"), "a click event", 10)
        assert (event.site, event.path) == ("127.0.0.1", "/second")
        assert recording.events() == [first, second, event]
    finally:
        tab.close()
        recording.stop()


def test_a_page_a_tab_is_sent_to_by_its_own_script_leaves_a_line_as_any_page_does(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """The capture does not ask what started a navigation: a line is written for each page a
    tab goes to, whoever sent the tab there. A page's script sets `location`, asks
    `history.pushState` for another path, and is answered by a redirect. Each leaves one
    line, with the query and the fragment left out, and no line says who sent the tab. A
    page can so put a path of its own choosing in the record, as a link of its own can."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        (opened,) = recording.events()
        assert (opened.kind, opened.path) == ("navigate", "/")

        def lines(count: int, what: str) -> list[activity.Event]:
            """The record once it holds count events: waited for, as a navigation takes a moment."""
            until(lambda: len(recording.events()) == count, what, 10)
            return recording.events()

        tab.run("location.href = '/by-location?token=hidden#top'")
        lines(2, "the line for the page a script set the location to")
        listened(tab)
        tab.run("history.pushState({}, '', '/by-push-state')")
        lines(3, "the line for the path a script pushed")
        tab.run("location.href = '/redirect'")
        lines(4, "the line for the page a redirect brought the tab to")
        listened(tab)

        found = recording.events()
        assert [(event.kind, event.path, event.action) for event in found] == [
            ("navigate", "/", None),
            ("navigate", "/by-location", None),
            ("navigate", "/by-push-state", None),
            ("navigate", "/arrived", None),
        ]
        assert {event.target for event in found} == {tab.id[:8]}
        written = recording.written()
        nothing_of("token=hidden", written)
        assert TITLE not in written
    finally:
        tab.close()
        recording.stop()


def test_stopping_the_capture_ends_its_thread_and_the_page_is_listened_to_no_more(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    recording.start()  # a second start starts nothing more
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.click('[data-testid="save"]')
        until(lambda: recording.of_kind("click"), "a click before the stop", 10)
        before = recording.events()  # the line of the page, and the click
        alive = recording.recorder.running
        assert alive is True

        recording.stop()

        assert recording.recorder.running is False
        assert recording.recorder.error is None
        tab.click('[data-testid="save"]')
        waited_a_moment()
        assert recording.events() == before  # what there was before, and no more
    finally:
        tab.close()
        recording.stop()  # and a second stop is nothing


def test_an_address_where_nothing_listens_ends_the_capture_with_the_error(
    home: Path, browser: tuple[Browser, str]
) -> None:
    recorder = capture.Recorder("ws://127.0.0.1:9/devtools/browser/none", lambda event: None)
    recorder.start()

    until(lambda: recorder.error, "the error of a capture that could not connect", 10)

    assert isinstance(recorder.error, OSError)
    assert recorder.running is False
    recorder.stop()


def test_an_event_that_cannot_be_written_ends_the_capture_and_keeps_the_error(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """A capture that cannot write ends, and says so, instead of going on and recording
    nothing."""
    own, address = browser
    (home / "watch").write_text("a file where the folder should be", encoding="utf-8")
    recorder = capture.Recorder(address, written_into(home))
    recorder.start()
    tab = own.tab(f"{site}/")
    try:

        def a_click() -> BaseException | None:
            tab.click('[data-testid="save"]')
            return recorder.error

        until(a_click, "the error of a capture that could not write", 10)
    finally:
        tab.close()
        recorder.stop()

    assert isinstance(recorder.error, OSError)
    assert recorder.running is False


# ---------------------------------------------------------------- the marker ---


def test_a_browser_that_carries_the_marker_is_attached_to_nothing_and_the_capture_ends(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """The plan's test. The marker is planted as the product plants it: with the browser
    tool, through bodies.ensure, on the browser Seeress started for the client door."""
    own, address = browser
    bodies.ensure("client", headless=True)
    # Not record_on: it waits for the capture to begin, and this one ends before it can.
    recording = Recording(address, home)
    recording.start()
    tab = own.tab(f"{site}/")
    try:
        until(lambda: recording.recorder.error, "the capture to end", 10)

        error = recording.recorder.error
        assert isinstance(error, CaptureError)
        assert "This browser is Seeress's own: it carries the marker." in str(error)
        tab.wait_loaded()  # and listens nowhere: no tab here waits for the capture
        tab.click('[data-testid="save"]')
        tab.type_text(TYPED, 'input[name="query"]')
        waited_a_moment()
        assert recording.events() == []
        assert recording.recorder.running is False
    finally:
        tab.close()
        recording.stop()


def test_the_capture_takes_no_notice_of_any_cookie_but_the_marker(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """A cookie of another name, for another site, is nobody's business. It is not in the
    way of the capture, and nothing of it is written."""
    own, address = browser
    tab = own.tab(f"{site}/")
    tab.wait_loaded()
    tab.call(
        "Network.setCookie",
        {"name": "a-personal-cookie", "value": "something-of-the-person", "url": f"{site}/"},
    )
    tab.close()
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)

        def a_click() -> list[activity.Event]:
            tab.click('[data-testid="save"]')
            return recording.of_kind("click")

        until(a_click, "a click", 10)
        waited_a_moment()

        assert recording.recorder.error is None
        assert "a-personal-cookie" not in recording.written()
        assert "something-of-the-person" not in recording.written()
    finally:
        tab.close()
        recording.stop()


# ---------------------------------------------------- what is kept of nothing ---


def test_a_cookie_a_page_sets_with_the_marker_s_name_is_no_marker(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """A page may name a cookie of its own site as the marker is named. The marker is set at
    seeress.invalid and nowhere else. Before, any cookie so named ended the capture, and a
    logger on a person's own Chrome tried again every five seconds, and ended again."""
    own, address = browser
    tab = own.tab(f"{site}/")
    recording: Recording | None = None
    try:
        tab.wait_loaded()
        tab.run("document.cookie = 'seeress_body=1; Max-Age=31536000; Path=/'")
        recording = record_on(home, address)
        listened(tab)
        tab.click('[data-testid="save"]')
        heard = until(
            lambda: recording.of_kind("click") or recording.recorder.error,
            "a click in the page, with such a cookie in the jar",
            10,
        )
    finally:
        tab.close()
        if recording is not None:
            recording.stop()

    assert recording.recorder.error is None, recording.recorder.error
    assert len(heard) == 1  # the click was recorded: the capture went on
    assert recording.events() == heard


def test_the_title_of_a_page_is_nowhere_in_what_the_capture_wrote(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/search?q={QUERY}#result", context=None)
    try:
        listened(tab)
        tab.type_text(TYPED, 'input[name="query"]')
        tab.click('[data-testid="save"]')
        tab.click('button[type="submit"]')
        until(
            lambda: recording.kinds() == ["navigate", "input", "click", "click", "submit"],
            "the line of the page, an input, two clicks and a submit",
            10,
        )  # and not merely five events of any kind
    finally:
        tab.close()
        recording.stop()

    written = "".join(path.read_text(encoding="utf-8") for path in (home / "watch").iterdir())
    assert TITLE not in written
    assert QUERY not in written
    nothing_of(TYPED, written)


# ------------------------------------------------------ what is kept, and the status ---


def said(home: Path) -> dict[str, object]:
    """What the capture last said of itself under this home, and nothing before it has."""
    try:
        found: dict[str, object] = json.loads(
            (home / "watch" / "capture-status.json").read_text(encoding="utf-8")
        )
        return found
    except (OSError, ValueError):
        return {}


def a_click_on(day: str) -> activity.Event:
    """A click at ten in the morning of that day, as 2026-10-25."""
    return activity.Event(1, f"{day}T10:00:00", "click", "example.org", "/", "1A2B3C4D", None)


def test_a_capture_on_an_address_where_nothing_listens_says_it_is_down_and_why(
    home: Path,
) -> None:
    recorder = capture.Recorder(
        "ws://127.0.0.1:9/devtools/browser/none", lambda event: None, status=capture.Status(home)
    )
    recorder.start()
    try:
        until(lambda: recorder.error, "the error of a capture that could not connect", 10)
    finally:
        recorder.stop()

    report = capture.status(home)

    assert report.startswith("Capture is down since ")
    assert "ConnectionRefusedError" in report
    assert report.endswith("Is remote debugging on in Chrome? chrome://inspect/#remote-debugging")


def test_a_capture_that_is_recording_says_since_when_and_what_it_has_written(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """The count is written as the events come here, so that the test need not wait: every
    is nothing. The schedule is the whole day, whatever the hour the test runs at."""
    own, address = browser
    status = capture.Status(home, every=0)
    gate = capture.Gate(home, schedule=activity.Schedule(frozenset(range(7)), 0, 23), status=status)
    recorder = capture.Recorder(address, gate, status=status)
    recorder.start()
    tab = own.tab(f"{site}/")
    try:
        until(lambda: said(home).get("state") == "connected", "the capture to be recording", 10)
        since = said(home)["since"]
        listened(tab)
        tab.click('[data-testid="save"]')
        until(lambda: said(home)["events"] == 1, "the capture to count the click", 10)
        count, last = said(home)["events"], said(home)["last_event"]
        events = activity.read_events(home)
        recording = capture.status(home)
    finally:
        tab.close()
        recorder.stop()

    assert len(events) == count
    assert events[-1].ts == last
    assert recording == (
        f"Capture is recording since {since} (pid {os.getpid()}):"
        f" {count} event{'' if count == 1 else 's'}, the last at {last}."
    )
    assert recorder.error is None
    assert capture.status(home) == (
        f"Capture is not running. It last reported stopped at {said(home)['since']}."
    )


def test_what_is_kept_is_done_as_soon_as_the_capture_connects_and_then_not_at_once(
    home: Path, browser: tuple[Browser, str]
) -> None:
    """Again comes every so often: after an hour by default, and not before."""
    kept: list[int] = []
    recorder = capture.Recorder(browser[1], lambda event: None, keep=lambda: kept.append(len(kept)))
    recorder.start()
    try:
        until(lambda: kept, "what is kept to be done as the capture connects", 10)
        time.sleep(0.3)
    finally:
        recorder.stop()

    assert kept == [0]
    assert recorder.error is None


def test_what_is_kept_is_done_again_every_so_often(
    home: Path, browser: tuple[Browser, str]
) -> None:
    kept: list[int] = []
    recorder = capture.Recorder(
        browser[1], lambda event: None, keep=lambda: kept.append(len(kept)), every=0.05
    )
    recorder.start()
    try:
        until(lambda: len(kept) >= 3, "what is kept to be done again and again", 10)
    finally:
        recorder.stop()

    assert kept[:3] == [0, 1, 2]
    assert recorder.error is None


def test_what_is_past_the_days_kept_is_deleted_as_the_capture_connects(
    home: Path, browser: tuple[Browser, str]
) -> None:
    """Thirty days are kept, and today is 25 November 2026. A click of 26 October is thirty
    days old and stays; one of 25 October is older and goes."""
    old = activity.write_event(
        home, a_click_on("2026-10-25"), now=activity.epoch("2026-10-25T10:00:00")
    )
    kept = activity.write_event(
        home, a_click_on("2026-10-26"), now=activity.epoch("2026-10-26T10:00:00")
    )

    def keep() -> None:
        capture.retention(home, 30, today=date(2026, 11, 25))

    recorder = capture.Recorder(browser[1], lambda event: None, keep=keep)
    recorder.start()
    try:
        until(lambda: not old.exists(), "what is past the days kept to be deleted", 10)
    finally:
        recorder.stop()

    assert kept.exists()
    assert recorder.error is None


def test_a_fault_of_the_capture_s_own_is_kept_and_said(
    home: Path, browser: tuple[Browser, str], site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What is not one of the capture's errors is a fault. It is kept as the error of the
    capture and nothing is raised on the thread, and the status says the capture failed,
    and why."""
    own, address = browser
    raised: list[object] = []
    monkeypatch.setattr(threading, "excepthook", raised.append)

    def a_fault(event: activity.Event) -> None:
        raise RuntimeError("a fault of the capture's own")

    recorder = capture.Recorder(address, a_fault, status=capture.Status(home))
    recorder.start()
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.click('[data-testid="save"]')
        until(lambda: recorder.error, "the fault to be kept as the error of the capture", 10)
    finally:
        tab.close()
        recorder.stop()

    assert raised == []  # nothing raised on the thread
    assert str(recorder.error) == "a fault of the capture's own"
    assert capture.status(home) == (
        f"Capture has failed since {said(home)['since']}: RuntimeError: a fault of the"
        " capture's own. It tries again every 5 seconds."
    )


def test_a_status_that_cannot_be_written_hides_no_error(home: Path) -> None:
    """The folder of the record is a file here, so nothing can be said. What ended the
    capture is the error raised all the same, and not the failure to say it."""
    (home / "watch").write_text("a file where the folder should be", encoding="utf-8")
    recorder = capture.Recorder(
        "ws://127.0.0.1:9/devtools/browser/none", lambda event: None, status=capture.Status(home)
    )
    recorder.start()
    try:
        until(lambda: recorder.error, "the error of a capture that could not connect", 10)
    finally:
        recorder.stop()

    assert type(recorder.error).__name__ == "ConnectionRefusedError"


def a_capture_whose_keeping_failed(address: str, home: Path) -> str:
    """Run a capture whose keeping of the record fails at once. Returns what the status says
    of it, and holds nothing of the capture: what it left behind is free to be destroyed."""

    def keep() -> None:
        raise OSError("the record could not be deleted")

    recorder = capture.Recorder(address, lambda event: None, keep=keep, status=capture.Status(home))
    recorder.start()
    try:
        until(lambda: recorder.error, "the error of what could not be kept", 10)
    finally:
        recorder.stop()

    assert str(recorder.error) == "the record could not be deleted"
    return capture.status(home)


def test_a_failure_of_what_is_kept_ends_the_capture_and_says_why(
    home: Path, browser: tuple[Browser, str], caplog: pytest.LogCaptureFixture
) -> None:
    """What keeps the record is done on the loop of the capture. A failure there is not
    hidden: the capture ends with it, and the status says why. And the capture leaves
    nothing behind it unread: the answer it was waiting for is given up, and read."""
    report = a_capture_whose_keeping_failed(browser[1], home)
    assert report.startswith("Capture is down since ")
    assert "OSError: the record could not be deleted" in report

    gc.collect()  # what the capture left behind is destroyed here, and says so if unread
    complained = [
        record.getMessage()
        for record in caplog.records
        if record.name == "asyncio" and "Task" in record.getMessage()
    ]
    assert complained == []


def test_nothing_is_kept_by_a_capture_that_cannot_connect(home: Path) -> None:
    """What is kept is done once the capture has connected, and not before."""
    kept: list[int] = []
    recorder = capture.Recorder(
        "ws://127.0.0.1:9/devtools/browser/none", lambda event: None, keep=lambda: kept.append(0)
    )
    recorder.start()
    try:
        until(lambda: recorder.error, "the error of a capture that could not connect", 10)
    finally:
        recorder.stop()

    assert kept == []


# --------------------------------------------------------- what the sixth review found ---


def test_a_fingerprint_is_cut_whole_and_never_inside_a_character(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """A name whose two hundredth and two hundred and first units of sixteen bits are an
    emoji: `button[data-testid="` takes twenty, and a hundred and seventy-nine letters take
    what is left before it. Cut at two hundred in the page, the name would end in half of
    the emoji, and no file could hold the line it was written on."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.run(
            "(() => { const b = document.createElement('button');"
            " b.setAttribute('data-testid', 'a'.repeat(179) + '\\u{1F600}' + 'tail');"
            " document.body.appendChild(b); })()"
        )
        tab.click(f'[data-testid^="{"a" * 179}"]')
        found = until(
            lambda: recording.of_kind("click") or recording.recorder.error,
            "a click on the element with the long name",
            10,
        )
    finally:
        tab.close()
        recording.stop()

    assert recording.recorder.error is None, recording.recorder.error
    (event,) = found
    assert len(event.action.fingerprint) == 200
    assert event.action.fingerprint.endswith("\U0001f600")
    written = recording.written()
    assert "\U0001f600" in written  # whole
    assert not any(0xD800 <= ord(char) <= 0xDFFF for char in written)  # and no half of one


def test_the_browser_names_its_default_context_and_puts_its_tabs_in_it(
    home: Path, browser: tuple[Browser, str]
) -> None:
    """The capture listens to a tab only when the browser puts it in the context it names as
    its default one. What the real browser answers is held here, as it is."""
    own, _ = browser

    contexts = own.call("Target.getBrowserContexts")
    default = contexts.get("defaultBrowserContextId")

    assert isinstance(default, str) and default
    pages = [
        info for info in own.call("Target.getTargets")["targetInfos"] if info["type"] == "page"
    ]
    assert pages
    assert all(info.get("browserContextId") == default for info in pages)


def test_one_large_message_from_a_page_does_not_end_the_capture(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """Every tab has its runtime on, so what a page says to its console comes to the
    capture. A message over the old bound of four mebibytes ended the connection, and every
    tab with it."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)  # the rule: the page is loaded and the listener is in it
        tab.run("console.log('x'.repeat(5 * 2**20))")
        waited_a_moment()
        tab.click('[data-testid="save"]')
        found = until(
            lambda: recording.of_kind("click") or recording.recorder.error,
            "a click after a large message from the page",
            10,
        )
    finally:
        tab.close()
        recording.stop()

    assert recording.recorder.error is None, recording.recorder.error
    (event,) = found
    assert event.kind == "click"


# ------------------------------------------------- only what a person does is theirs ---


def test_a_click_a_page_s_script_makes_is_not_taken_for_a_person_s(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """A page can say that a click happened. The browser does not trust such an event, and
    neither does the capture: it would let a page write what it chose, at any rate."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        for _ in range(5):
            tab.click_by_script('[data-testid="save"]')
        waited_a_moment()
        # Nothing but the line of the page the tab was opened at.
        assert recording.kinds() == ["navigate"]

        tab.click('[data-testid="save"]')  # the browser's own click, as a mouse makes it
        (event,) = until(lambda: recording.of_kind("click"), "a click event", 10)
    finally:
        tab.close()
        recording.stop()

    assert event.action == activity.Action("click", "button", 'button[data-testid="save"]', None)


def test_an_input_a_page_s_script_makes_is_not_taken_for_a_person_s(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.run(
            "for (const field of document.querySelectorAll('input')) {"
            " field.value = 'written by a script';"
            " field.dispatchEvent(new Event('input', {bubbles: true})); }"
        )
        waited_a_moment()
        # Nothing but the line of the page the tab was opened at.
        assert recording.kinds() == ["navigate"]

        tab.type_text(TYPED, 'input[name="query"]')
        (event,) = until(lambda: recording.of_kind("input"), "an input event", 10)
    finally:
        tab.close()
        recording.stop()

    assert (event.action.tag, event.action.field) == ("input", "text")


def test_a_change_a_page_s_script_makes_on_a_select_is_not_taken_for_a_person_s(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.run(
            "const select = document.querySelector('select'); select.selectedIndex = 1;"
            " select.dispatchEvent(new Event('input', {bubbles: true}));"
            " select.dispatchEvent(new Event('change', {bubbles: true}));"
        )
        waited_a_moment()
        # Nothing but the line of the page the tab was opened at.
        assert recording.kinds() == ["navigate"]

        tab.pick("select", "s")  # back to Sweden, as a keyboard chooses: a change that is real
        (event,) = until(lambda: recording.of_kind("select"), "a select event", 10)
    finally:
        tab.close()
        recording.stop()

    assert event.action == activity.Action("select", "select", 'select[name="country"]', None)


def test_a_lone_surrogate_in_a_name_does_not_end_the_capture(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """An attribute may hold an unpaired surrogate, and no file can hold one. Before, the
    write of the click raised UnicodeEncodeError, and that ended the capture in every tab:
    a page could end it with one attribute. The name is made whole in the page, and the
    click is recorded."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.run(
            "(() => { const b = document.createElement('button'); b.id = 'surrogate';"
            " b.setAttribute('data-testid', 'probe-\\ud800-end');"
            " document.body.appendChild(b); })()"
        )
        tab.click("#surrogate")
        heard = until(
            lambda: recording.of_kind("click") or recording.recorder.error,
            "a click on the element so named",
            10,
        )
    finally:
        tab.close()
        recording.stop()

    assert recording.recorder.error is None, repr(recording.recorder.error)
    assert len(heard) == 1
    assert heard[0].action is not None
    assert heard[0].action.fingerprint == 'button[data-testid="probe-\ufffd-end"]'
    assert heard[0].action.fingerprint.encode("utf-8")  # and so a file can hold it


def test_a_long_address_or_a_long_tag_makes_no_line_over_its_bound(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """A page chooses the address of its own tab and the name of its own element. Before, one
    click wrote a line of 2 MB, and at 200 events a minute that was 25 GB an hour from one
    tab. The path is cut at 2,048 characters and the tag at 100, and the click is kept."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/" + "a" * 3000)  # a page's own long address, by a navigation
    try:
        listened(tab)
        tab.run(
            "(() => { const b = document.createElement('x-' + 'a'.repeat(5000));"
            " b.id = 'long'; b.textContent = 'long'; document.body.appendChild(b); })()"
        )
        tab.click("#long")
        heard = until(
            lambda: recording.of_kind("click") or recording.recorder.error,
            "a click on the element so named",
            10,
        )
    finally:
        tab.close()
        recording.stop()

    assert recording.recorder.error is None, repr(recording.recorder.error)
    assert len(heard) == 1
    assert heard[0].path == "/" + "a" * 2047
    assert heard[0].action is not None
    assert heard[0].action.tag == "x-" + "a" * 98
    assert all(len(event.path) <= 2048 for event in recording.events())


def test_a_zero_in_a_name_is_replaced_as_every_digit_is(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """The digits of a name are replaced, and not only those from one to nine: an identifier
    with a zero in it is another one on every visit, as any other is."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.run(
            "(() => { const b = document.createElement('button'); b.id = 'row';"
            " b.setAttribute('data-testid', 'row-2048'); b.textContent = 'row';"
            " document.body.appendChild(b); })()"
        )
        tab.click("#row")
        heard = until(
            lambda: recording.of_kind("click") or recording.recorder.error,
            "a click on the element so named",
            10,
        )
    finally:
        tab.close()
        recording.stop()

    assert recording.recorder.error is None, repr(recording.recorder.error)
    assert len(heard) == 1
    assert heard[0].action is not None
    assert heard[0].action.fingerprint == 'button[data-testid="row-####"]'


def test_an_image_s_description_and_a_field_s_hint_name_no_element(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """An image's alt text says what the image is, and a field's placeholder says what to
    type there. Both are prose, often about a person, and neither names an element: with no
    attribute that does, each is told apart by its place. Their ids have a digit in them,
    and an id with a digit in it is no name."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.run(
            "(() => {"
            " const img = document.createElement('img'); img.id = 'picture-1';"
            " img.alt = 'A photo of a person'; img.src = '/pixel.png';"
            " img.style = 'width: 40px; height: 40px; display: block';"
            " document.body.appendChild(img);"
            " const field = document.createElement('input'); field.id = 'hinted-1';"
            " field.placeholder = 'Write to a person'; document.body.appendChild(field);"
            " })()"
        )
        tab.click("#picture-1")
        tab.type_text(TYPED, "#hinted-1")
        until(
            lambda: recording.kinds() == ["navigate", "click", "input"] or recording.recorder.error,
            "the line of the page, a click and an input",
            10,
        )
    finally:
        tab.close()
        recording.stop()

    assert recording.recorder.error is None, repr(recording.recorder.error)
    _, placed, typed = recording.events()
    assert placed.action is not None and typed.action is not None
    assert placed.action.fingerprint.startswith(
        "html:nth-child(1)>body:nth-child(2)>img:nth-child("
    )
    assert typed.action.fingerprint.startswith(
        "html:nth-child(1)>body:nth-child(2)>input:nth-child("
    )
    assert "photo" not in recording.written()
    assert "Write" not in recording.written()


def test_prose_is_no_name_for_an_element(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """An aria-label says something, often about a person, and a page writes what it likes
    in one. So it is not read. An element that has no other name is told apart by its
    place, and the prose is nowhere in what was written."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.run(
            "(() => { const b = document.createElement('button');"
            " b.setAttribute('aria-label', 'Order 4711 for Anna: paid');"
            " document.body.appendChild(b); })()"
        )
        tab.click("button[aria-label]")
        (event,) = until(lambda: recording.of_kind("click"), "a click on the unnamed element", 10)
    finally:
        tab.close()
        recording.stop()

    assert event.action is not None
    assert event.action.tag == "button"
    placed = event.action.fingerprint
    assert placed.startswith("html:nth-child(1)>body:nth-child(2)>button:nth-child(")
    written = recording.written()
    for word in ("Order", "4711", "Anna", "paid", "aria"):
        assert word not in written


# -------------------------------------------------- a page cannot silence the capture ---


def test_a_page_that_stops_its_events_going_further_cannot_silence_the_capture(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """A page may stop every event at the window, so that nothing lower down hears it. The
    capture's listener sits on the window too, and hears first."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.run(
            "for (const type of ['click', 'input', 'change', 'submit'])"
            " window.addEventListener(type, (event) => event.stopPropagation(), true);"
        )
        tab.click('[data-testid="save"]')
        (event,) = until(lambda: recording.of_kind("click"), "a click event", 10)
    finally:
        tab.close()
        recording.stop()

    assert event.action == activity.Action("click", "button", 'button[data-testid="save"]', None)


def test_the_capture_hears_again_after_a_page_opens_its_document_again(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """Opening a document again takes away every listener of its window and keeps the
    world the listener ran in. A script that writes to a loaded page does this, and the
    tab would have been deaf until it navigated."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        for opening in (1, 2):
            tab.run(
                "document.open(); document.write('<button data-testid=\"save\">Save</button>');"
                " document.close();"
            )
            waited_a_moment()
            tab.click('[data-testid="save"]')
            until(
                lambda opening=opening: len(recording.of_kind("click")) == opening,
                f"click number {opening}, after reopening number {opening}",
                10,
            )
        one, two = recording.of_kind("click")
    finally:
        tab.close()
        recording.stop()

    assert [event.action for event in (one, two)] == [
        activity.Action("click", "button", 'button[data-testid="save"]', None)
    ] * 2


def test_an_element_that_has_an_id_and_a_test_id_is_named_by_its_test_id(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """Of the attributes that may name an element, the first that is there names it, always
    in the same order: a test id, then an id, then a name."""
    own, address = browser
    recording = record_on(home, address)
    tab = own.tab(f"{site}/")
    try:
        listened(tab)
        tab.run(
            "(() => { const b = document.createElement('button'); b.id = 'the-one';"
            " b.setAttribute('data-testid', 'the-test'); document.body.appendChild(b); })()"
        )
        tab.click("#the-one")
        (event,) = until(lambda: recording.of_kind("click"), "a click on the element", 10)
    finally:
        tab.close()
        recording.stop()

    assert event.action == activity.Action(
        "click", "button", 'button[data-testid="the-test"]', None
    )


# ---------------------------------------------------------------- the logger ---


def test_python_m_seeress_capture_is_the_logger(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """The entry point as a process, on the address of a browser Seeress started and a home
    of its own: it records a click, and stops when its time is up, and says what it wrote.
    The home's settings say all day, so that the hour the test runs at is nothing to it."""
    own, address = browser
    (home / "config.toml").write_text(
        '[capture]\ndays = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]\n'
        'from = "00:00"\nto = "24:00"\n',
        encoding="utf-8",
    )
    tab = own.tab(f"{site}/")
    # The interpreter of this run, an address given, and a home of the test's own.
    logger = subprocess.Popen(
        [sys.executable, "-m", "seeress.capture", address, "--home", str(home), "--seconds", "4"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "SEERESS_HOME": str(home)},
    )
    try:
        listened(tab)
        tab.click('[data-testid="save"]')
        until(lambda: activity.read_events(home), "the click in the record", 10)
        out, err = logger.communicate(timeout=20)
    finally:
        tab.close()
        if logger.poll() is None:
            logger.kill()
            logger.wait()

    assert logger.returncode == 0, err
    assert out == ""
    assert "1 events written; 0 outside the schedule; 0 over the cap" in err
    assert "It last reported stopped at" in err
    assert capture.status(home).startswith("Capture is not running. It last reported stopped at ")


def test_the_browser_gives_on_its_port_the_address_it_publishes_in_its_file(
    browser: tuple[Browser, str],
) -> None:
    """The other way to the browser for a capture the system started, which macOS does
    not let read the file: asked on the port it listens on, over loopback, the browser
    gives the same address. Seen on 2026-12-03 on Chrome 158, the version of the one on
    the founder's machine. For a browser started with a flag, as this one is (bodies.launch
    gives it the port as a flag). The founder's own, which switches remote debugging on in
    its settings, gave none there on 2026-12-04: it answered 404 on that port."""
    _, published = browser

    port = urlsplit(published).port
    assert port is not None

    assert config.address_on(port) == published


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="the file must be one this process may not read: not on Windows, and not as root",
)
def test_a_capture_the_file_is_refused_to_finds_the_browser_on_the_port_of_the_settings(
    home: Path, browser: tuple[Browser, str], site: str
) -> None:
    """The capture as a process, with no address given and the file refused: the file is
    there, under a home of the test's own, and may be read by no one. On macOS 27.2.1 the
    system refuses the capture it starts the real file, in the same step, with the same
    error. The settings name the port of the browser Seeress started, and the capture asks
    it there, and records."""
    own, address = browser
    port = urlsplit(address).port
    assert port is not None
    (home / "config.toml").write_text(
        '[capture]\ndays = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]\n'
        'from = "00:00"\nto = "24:00"\n'
        f"port = {port}\n",
        encoding="utf-8",
    )
    refused = home.parent / "a home the file is refused in"
    published = refused / "Library/Application Support/Google/Chrome/DevToolsActivePort"
    published.parent.mkdir(parents=True)
    published.write_text("9222\n/devtools/browser/none\n", encoding="utf-8")
    published.chmod(0o000)
    tab = own.tab(f"{site}/")
    logger = subprocess.Popen(
        [sys.executable, "-m", "seeress.capture", "--home", str(home), "--seconds", "4"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "HOME": str(refused), "SEERESS_HOME": str(home)},
    )
    try:
        listened(tab)
        tab.click('[data-testid="save"]')
        until(lambda: activity.read_events(home), "the click in the record", 10)
        out, err = logger.communicate(timeout=20)
    finally:
        tab.close()
        if logger.poll() is None:
            logger.kill()
            logger.wait()

    assert logger.returncode == 0, err
    assert out == ""
    assert "1 events written; 0 outside the schedule; 0 over the cap" in err
    assert "the address came from the port" in err and "PermissionError" in err
    assert "refused" not in err


def test_when_a_process_began_is_asked_of_the_system(tmp_path: Path) -> None:
    """No browser is started. The system is asked when a process began, and answers to the
    second: this process began before its tests were loaded, and not a day before that. Of a
    number that no process has, nothing is said. And the rule is asked end to end: a report
    written by this process is the capture's while the system says the process began before
    it, and no capture's once the report is made older than the process."""
    began = capture._began(os.getpid())

    assert began is not None
    assert LOADED_AT - 86400 < began <= LOADED_AT + 1
    assert capture._began(2**31 - 1) is None

    capture.write_status(tmp_path, "connected", None, events=0, last_event=None)
    said = capture._report(tmp_path)
    assert said is not None
    since = said["since"]
    assert capture.status(tmp_path) == (
        f"Capture is recording since {since} (pid {os.getpid()}): 0 events."
    )

    old = LOADED_AT - 400 * 86400
    os.utime(tmp_path / "watch" / capture.STATUS_FILE, (old, old))

    assert capture.status(tmp_path) == (
        f"Capture is not running. It last reported connected at {since}."
    )


def test_an_answer_that_sends_the_ask_of_the_port_elsewhere_is_not_followed() -> None:
    """The whole way, on two servers of this machine: the one on the port answers with a
    redirect to the other, which answers as a browser would, naming the port that was asked.
    The other is not asked, and there is no address. No browser is started."""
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
        assert config.address_on(port_asked[0]) is None
    finally:
        for server in (first, other):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=5)

    assert asked == ["the port"]


def test_a_404_on_the_port_as_a_browser_switched_on_in_its_settings_gives_is_no_address() -> None:
    """The whole way, on a server of this machine that answers as the founder's own Chrome
    answered on 2026-12-04 (Chrome 158, remote debugging on through Chrome's own setting and
    not by a flag): 404 to every path, with an empty body. The port is asked once, on the one
    path, and there is no address. A browser started with a flag gives its address there, as
    the test above holds. No browser is started."""
    asked: list[str] = []

    class NotFound(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(404)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), NotFound)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert config.address_on(port) is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert asked == ["/json/version"]


def test_an_answer_whose_headers_pass_the_bound_is_read_to_the_bound_and_no_further(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole way, on a server of this machine. Its answer holds 98 header lines, 96 of
    them of 60,000 bytes, and a body with a browser's address in it. The library reads the
    status line and the headers before it looks at the body, so with the body alone bounded
    it read 5,761,005 bytes, and took the address (2026-12-03). Now the bytes are bounded
    where they come in. Counted on the socket of the ask itself, by what is asked of it. No
    browser is started."""
    read = [0]
    ports: list[int] = []
    real = socket.socket.recv_into

    def counted(self: socket.socket, buffer: Buffer, nbytes: int = 0, flags: int = 0) -> int:
        got = real(self, buffer, nbytes, flags)
        try:
            of_the_ask = self.getpeername()[1] == ports[0]
        except OSError:
            of_the_ask = False
        if of_the_ask:
            read[0] += got
        return got

    class Padding(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            said = json.dumps(
                {"webSocketDebuggerUrl": f"ws://127.0.0.1:{ports[0]}/devtools/browser/{A_NUMBER}"}
            ).encode("utf-8")
            try:
                # every line written raw and in order: the handler's own headers go out last
                self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                for _ in range(96):
                    self.wfile.write(b"X-Pad: " + b"a" * 60_000 + b"\r\n")
                self.wfile.write(b"Content-Type: application/json\r\n")
                self.wfile.write(b"Content-Length: " + str(len(said)).encode("ascii") + b"\r\n")
                self.wfile.write(b"\r\n" + said)
            except OSError:
                return  # the ask stopped reading, and closed the socket

        def log_message(self, format: str, *args: object) -> None:
            return

    monkeypatch.setattr(socket.socket, "recv_into", counted)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Padding)
    ports.append(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        began = time.monotonic()

        assert config.address_on(ports[0]) is None

        assert time.monotonic() - began < config.ASK_SECONDS + 1.0
        assert 0 < read[0] <= config.ANSWER_AT_MOST
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_an_answer_that_comes_slowly_is_given_up_when_its_time_is_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole way, on a server of this machine that answers a byte every few hundredths of
    a second, for as long as it is asked. A timeout bounds each wait, so every byte is
    waited for and taken, and the ask goes on for as long as the answer does, with the lock
    of the home held and no report written (2026-12-03: five seconds later, it was still
    being waited for). The ask has one deadline now. No browser is started."""
    monkeypatch.setattr(config, "ASK_SECONDS", 0.5)

    class Slow(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            try:
                self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Pad: ")
                while True:
                    self.wfile.write(b"a")
                    time.sleep(0.05)
            except OSError:
                return  # the ask was given up, and the socket closed

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    answers: list[str | None] = []

    def ask() -> None:
        answers.append(config.address_on(port))

    asking = threading.Thread(target=ask, daemon=True)
    began = time.monotonic()
    asking.start()
    try:
        asking.join(timeout=5)
        took = time.monotonic() - began

        assert asking.is_alive() is False, "the ask was still waiting five seconds later"
        assert answers == [None]
        assert took < config.ASK_SECONDS + 2.0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_the_home_of_a_test_refuses_the_user_s_own_chrome(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixture of the home makes two things fail loudly: looking up the user's Chrome,
    and reading where it publishes its address. A capture started with no address does the
    second, and one test starts a capture as a process, so it is guarded as the first is.
    Should the fixture stop guarding either, this fails. Nothing real is read then either:
    the home of the user is the home of the test here."""
    monkeypatch.setenv("HOME", str(home.parent))

    with pytest.raises(AssertionError, match="must not read where the user's own Chrome is"):
        config.chrome_address()
    with pytest.raises(AssertionError, match="must not attach to the user's own Chrome"):
        config.browser_env("client")
