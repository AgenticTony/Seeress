"""seeress.watcher: the agent that starts the capture, and the older analysis.

The older logger was a spike at the prototype-0.1 tag, and is replaced by the capture at
the swap. What remains of it is characterised here, and the agent that now starts the
capture is tested as the swap makes it.
"""

import asyncio
import json
import os
import runpy
import subprocess
import sys
import time
import warnings
from pathlib import Path

import pytest

from seeress import activity, brain, capture, config, watcher
from tests.conftest import Patcher

AGENT_DIR = Path("Library/LaunchAgents")

Event = dict[str, str]


def event(kind: str, url: str, minutes_ago: float = 0) -> Event:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - minutes_ago * 60))
    return {"ts": stamp, "kind": kind, "url": url, "title": "a page", "target": "ABCD"}


def write(directory: Path, name: str, events: list[Event]) -> None:
    (directory / name).write_text("".join(json.dumps(item) + "\n" for item in events))


@pytest.fixture
def watch_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "watch"
    directory.mkdir()
    monkeypatch.setattr(watcher, "WATCH_DIR", directory)
    return directory


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.Example.com/path?q=1", "example.com"),
        ("https://web.telegram.org/", "web.telegram.org"),
        ("https://wikipedia.org/wiki/X", "wikipedia.org"),
        ("https://workplace.example.com/", "workplace.example.com"),
        ("https://intranet.corp/", "intranet.corp"),
        ("", ""),
        ("about:blank", ""),
        ("chrome://settings/", ""),
        ("chrome-extension://abc/popup.html", ""),
        ("devtools://devtools/bundled/x.html", ""),
        ("data:text/html,hi", ""),
        ("not-a-url", ""),
    ],
)
def test_domain_rules(url: str, expected: str) -> None:
    assert watcher._domain(url) == expected


def test_events_are_read_from_every_spike_file_and_broken_lines_are_skipped(
    watch_dir: Path,
) -> None:
    recent = [event("nav", "https://a.example.com/"), event("tab_open", "https://b.example.com/")]
    write(watch_dir, "spike-20261121.jsonl", recent)
    (watch_dir / "spike-20261124.jsonl").write_text(
        "{not json}\n" + json.dumps(event("nav", "https://c.example.com/")) + "\n"
    )

    loaded = watcher._load_events(None)

    assert [item["url"] for item in loaded] == [
        "https://a.example.com/",
        "https://b.example.com/",
        "https://c.example.com/",
    ]


def test_events_can_be_limited_to_the_last_hours(watch_dir: Path) -> None:
    write(watch_dir, "spike-20261121.jsonl", [event("nav", "https://old.example.com/", 300)])
    write(watch_dir, "spike-20261124.jsonl", [event("nav", "https://new.example.com/", 30)])

    assert [item["url"] for item in watcher._load_events(1)] == ["https://new.example.com/"]


def test_analysis_without_data_says_so(watch_dir: Path) -> None:
    assert watcher.analyze(no_llm=True) == "no watcher data yet — run `seeress watch-start` first"


def test_analysis_without_the_brain_writes_a_report(watch_dir: Path) -> None:
    events: list[Event] = []
    for _ in range(3):
        events += [event("nav", "https://a.example.com/x"), event("nav", "https://b.example.com/y")]
    write(watch_dir, "spike-20261124.jsonl", events)

    report = watcher.analyze(no_llm=True)

    assert "## Most-visited domains (visit runs)" in report
    assert "  3×  a.example.com" in report
    assert "- **3×**  a.example.com → b.example.com" in report
    saved = list(watch_dir.glob("analysis-*.md"))
    assert len(saved) == 1
    assert report.endswith(f"\n\n[saved {saved[0]}]")
    assert saved[0].read_text() == report.removesuffix(f"\n\n[saved {saved[0]}]") + "\n"


def test_analysis_asks_only_the_client_brain_and_appends_its_proposals(
    watch_dir: Path, patch: Patcher, capsys: pytest.CaptureFixture[str]
) -> None:
    write(watch_dir, "spike-20261121.jsonl", [event("nav", "https://a.example.com/")])
    asked: list[brain.Chosen] = []

    def fake_chat(endpoint: brain.Chosen, messages: object, timeout: float = 300) -> str:
        asked.append(endpoint)
        return "1. A proposal"

    patch(brain, "chat", fake_chat)

    report = watcher.analyze()

    assert asked == [
        brain.Chosen("ollama-local", "http://localhost:11434/v1", "nemotron-3.5-lightning", "local")
    ]
    assert "## Flow proposals (local brain)\n\n1. A proposal" in report
    assert "asking local brain" in capsys.readouterr().out


def test_the_report_never_goes_to_a_model_that_is_not_on_this_machine(
    home: Path, watch_dir: Path, patch: Patcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report is one person's activity, so only a model on this machine may read it."""
    write(watch_dir, "spike-20261121.jsonl", [event("nav", "https://a.example.com/")])
    settings = home / ".seeress" / "config.toml"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        '[[endpoints]]\nname = "tenant"\nbase_url = "https://models.tenant.example/v1"\n'
        'api_key_env = "TENANT_KEY"\n'
    )
    monkeypatch.setenv("TENANT_KEY", "t")
    asked: list[brain.Chosen] = []

    def fake_chat(endpoint: brain.Chosen, messages: object, timeout: float = 300) -> str:
        asked.append(endpoint)
        return "1. A proposal"

    patch(brain, "chat", fake_chat)

    watcher.analyze()

    assert [endpoint.name for endpoint in asked] == ["ollama-local"]


class Done:
    returncode = 0
    stderr = ""


def record_launchctl(monkeypatch: pytest.MonkeyPatch, commands: list[list[str]]) -> None:
    def fake_run(args: list[str], **kwargs: object) -> Done:
        commands.append(args)
        return Done()

    monkeypatch.setattr(subprocess, "run", fake_run)


SINCE = "2026-12-03T18:00:00"
BEFORE = "2026-12-03T17:00:00"
WHEN = activity.epoch(SINCE)
RECORDING = f"Capture is recording since {SINCE} (pid {os.getpid()}): 0 events."
NOW_STARTS = (
    "The agent ai.seeress.spike-watch now starts the capture. It starts again after a reboot,"
    " and whenever it ends."
)
HELD_QUIET = (
    "A capture holds this home, and has said nothing for 0 seconds. It may be the agent's own,"
    " before it reports for the first time, or one started by hand that the agent's waits"
    " behind. If Chrome asks whether to allow remote debugging, answer it. To hand over from"
    " a capture started by hand, stop that one. What was last written of the capture, by"
    " whichever process:"
)
THE_AGENT = (["launchctl", "unload", "{plist}"], ["launchctl", "load", "{plist}"])
NO_WORD = "No word from the capture in 0 seconds."


def the_agent(plist: Path) -> list[list[str]]:
    return [[step.format(plist=plist) for step in command] for command in THE_AGENT]


def written_by(home: Path, pid: int) -> None:
    """The report under home, as the process of that number wrote it."""
    path = home / "watch" / capture.STATUS_FILE
    report = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**report, "pid": pid}) + "\n", encoding="utf-8")


def load_starts_a_capture(
    monkeypatch: pytest.MonkeyPatch, commands: list[list[str]], home: Path
) -> None:
    """launchctl as the swap makes it. Loading starts the capture, a process of its own that
    writes its first report at once. The report is written from here, so it is read as the
    report of a process that is running."""

    def run(args: list[str], **kwargs: object) -> Done:
        commands.append(args)
        if args[1] == "load":
            capture.write_status(home, "connected", None, events=0, last_event=None, now=WHEN)
        return Done()

    monkeypatch.setattr(subprocess, "run", run)


def test_start_makes_the_agent_start_the_capture_and_prints_its_first_word(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Since the swap the agent starts the capture, and not the older logger. It said
    "running" as soon as launchctl had loaded the file: loaded on 2026-11-25, its logger ran
    on from 2026-12-02 and recorded nothing. Now what is printed is what the capture says of
    itself, from a process other than the one whose report was there."""
    commands: list[list[str]] = []
    load_starts_a_capture(monkeypatch, commands, config.seeress_home())
    capture.write_status(
        config.seeress_home(), "stopped", None, events=4, last_event=SINCE, now=WHEN - 3600
    )
    written_by(config.seeress_home(), 777)  # the capture before, long gone

    answer = watcher.start()

    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    text = plist.read_text()
    assert f"<string>{capture.interpreter()}</string>" in text
    assert "<string>-m</string><string>seeress.capture</string>" in text
    assert f"<string>--home</string><string>{config.seeress_home()}</string>" in text
    assert "seeress.watcher" not in text
    assert f"<string>{config.seeress_home()}/watch/logger.log</string>" in text
    assert "<key>KeepAlive</key><true/>" in text
    assert commands == the_agent(plist)
    assert answer == f"{NOW_STARTS}\n{RECORDING}\nstop -> seeress watch-stop"


def test_start_says_so_when_the_capture_says_nothing_in_time(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capture that cannot write its report, or that the system never started, says
    nothing. That is not "running"."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 0.0)

    answer = watcher.start()

    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    assert commands == the_agent(plist)
    assert answer == (
        f"{NOW_STARTS}\n"
        f"{NO_WORD} Capture has never run here.\n"
        f"Its log: {config.seeress_home()}/watch/logger.log\n"
        "stop -> seeress watch-stop"
    )


def test_start_says_what_is_known_of_a_capture_that_holds_the_home_and_says_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capture holds the home and has said nothing. The agent's own holds it before it
    reports for the first time, and one started by hand holds it while the agent's waits
    behind: of a holder that has said nothing for ten seconds, which of the two it is, is
    not known. Said as "started by hand", it was wrong each time Chrome had not let the"
    agent's in yet. Now what is said is what is known, what to do in either case, and
    what was last written, as the last word of whichever process wrote it."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 0.0)
    capture.write_status(
        config.seeress_home(), "connected", None, events=0, last_event=None, now=WHEN
    )

    with capture.the_only_capture(config.seeress_home()):
        answer = watcher.start()

    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    assert commands == the_agent(plist)
    assert answer == f"{NOW_STARTS}\n{HELD_QUIET}\n{RECORDING}\nstop -> seeress watch-stop"
    assert "started by hand is still running" not in answer


def test_start_takes_the_capture_s_word_over_a_lock_held_for_a_moment(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The capture takes the lock and then writes its report. Between the two the lock is
    held and there is no word. The word is looked for once more, with no wait, before it is
    said that a capture holds the home and has said nothing."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 0.0)
    words = iter([None, RECORDING])

    def first_word(*args: object, **kwargs: object) -> str | None:
        return next(words)

    monkeypatch.setattr(capture, "first_word", first_word)

    with capture.the_only_capture(config.seeress_home()):
        answer = watcher.start()

    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    assert commands == the_agent(plist)
    assert answer == f"{NOW_STARTS}\n{RECORDING}\nstop -> seeress watch-stop"


def test_start_waits_for_the_capture_s_word_as_long_as_it_says(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The capture is another process, and takes a moment to start. The wait for its first
    report is the one named. It is not cut short because a test finds no wait convenient."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    asked: list[float] = []

    def first_word(
        home: Path, before: int | None, *, seconds: float, **kwargs: object
    ) -> str | None:
        asked.append(seconds)
        return RECORDING

    monkeypatch.setattr(capture, "first_word", first_word)

    answer = watcher.start()

    assert asked == [capture.FIRST_WORD_SECONDS]
    assert answer == f"{NOW_STARTS}\n{RECORDING}\nstop -> seeress watch-stop"


def test_the_seconds_said_are_the_one_constant(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The wait for the first word is named in one place, and every word said of it comes
    from there: the constant was defined twice, and the two could have drifted apart. The
    second look, once the home is found held, waits no time at all and is asked for none."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 7.0)
    asked: list[float] = []

    def first_word(
        home: Path, before: int | None, *, seconds: float, **kwargs: object
    ) -> str | None:
        asked.append(seconds)
        return None

    monkeypatch.setattr(capture, "first_word", first_word)

    with capture.the_only_capture(config.seeress_home()):
        held = watcher.start()
    answer = watcher.start()

    assert asked == [7.0, 0.0, 7.0]
    assert "has said nothing for 7 seconds" in held
    assert "No word from the capture in 7 seconds." in answer
    assert "10 seconds" not in held + answer


def test_start_does_not_take_the_report_of_the_capture_before_for_the_new_one_s_word(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The system loaded the agent, and no capture started or it ended at once. The report
    that is there is the one from before. Said as the new capture's word, it would read as
    an answer from a capture that is running, and only "not running" would hint at it."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 0.0)
    capture.write_status(
        config.seeress_home(), "stopped", None, events=4, last_event=SINCE, now=WHEN - 3600
    )
    written_by(config.seeress_home(), 777)

    answer = watcher.start()

    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    assert commands == the_agent(plist)
    assert answer == (
        f"{NOW_STARTS}\n"
        f"{NO_WORD} Capture is not running. It last reported stopped at {BEFORE}.\n"
        f"Its log: {config.seeress_home()}/watch/logger.log\n"
        "stop -> seeress watch-stop"
    )


def test_the_watcher_run_as_a_module_starts_the_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    """`python -m seeress.watcher` is what the agent installed on 2026-11-25 names. Run
    after the swap, it has to start the capture: a restart of that agent would bring the
    older logger back.

    The module is run from its source again, so a patch on the module as it was imported
    does not reach it: while the block named the older logger, this test started it, on
    2026-12-03. It reached nothing, because a unit test starts no process, and it did not
    end for thirty seconds. Now the first process it reaches for ends the test at once.
    """
    asked: list[list[str]] = []

    def main() -> int:
        asked.append(sys.argv[1:])
        return 3

    def refuse(*args: object, **kwargs: object) -> None:
        # Nothing in the older logger's loop catches this one, where it swallows an
        # Exception and waits for the limit of the test.
        raise SystemExit("the older logger's loop was started, and reached for a process")

    monkeypatch.setattr(capture, "main", main)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(sys, "argv", ["seeress.watcher", "--home", "/nowhere", "--seconds", "1"])

    with pytest.raises(SystemExit) as ended, warnings.catch_warnings():
        # The module is imported already, and runpy says so.
        warnings.simplefilter("ignore", RuntimeWarning)
        runpy.run_module("seeress.watcher", run_name="__main__")

    assert ended.value.code == 3
    assert asked == [["--home", "/nowhere", "--seconds", "1"]]


def test_a_failed_load_is_reported(
    home: Path, watch_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The home is asked for, though every test has one: this test runs `start()`, which
    writes a file under it. Once it did not, and rewrote the real logger's LaunchAgent file."""

    class Failed:
        returncode = 1
        stderr = "service already loaded"

    def fake_run(args: list[str], **kwargs: object) -> Failed:
        return Failed()

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert watcher.start() == "launchctl load failed: service already loaded"


def test_stop_unloads_and_removes_the_agent(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []
    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>")
    record_launchctl(monkeypatch, commands)

    assert watcher.stop() == "watcher stopped"
    assert commands == [["launchctl", "unload", str(plist)]]
    assert not plist.exists()


def test_the_logger_s_connection_has_no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """A proxy must never see what is said to this machine: every tab's address and its
    title pass on this connection. Tried on the library: with HTTP_PROXY named, a loopback
    address went to the proxy by default, and not with proxy=None."""
    import websockets

    asked: dict[str, object] = {}

    class Standing:
        """A connection to nowhere: it records how it was asked for and says nothing."""

        def __init__(self, address: str, **options: object) -> None:
            asked.update(options)

        async def __aenter__(self) -> "Standing":
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def send(self, message: str) -> None:
            raise RuntimeError("enough: the test asks only how the connection was asked for")

    class Ended(BaseException):
        """Ends the loop of the logger, as no error it catches would."""

    reads = iter([(9222, "/devtools/browser/one")])

    def read_port() -> tuple[int, str]:
        try:
            return next(reads)
        except StopIteration:
            raise Ended from None

    said: list[tuple[str, dict[str, object]]] = []

    class Log:
        def ev(self, kind: str, **fields: object) -> None:
            said.append((kind, fields))

    async def no_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(websockets, "connect", Standing)
    monkeypatch.setattr(watcher, "_read_port", read_port)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    with pytest.raises(Ended):
        asyncio.run(watcher._ws_loop(Log()))  # type: ignore[arg-type]

    assert asked.get("proxy", "never asked") is None
    assert asked  # the connection was made, and this is how it was asked for
