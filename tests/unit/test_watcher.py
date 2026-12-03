"""seeress.watcher: the agent that starts the capture, and the older analysis.

The older logger was a spike at the prototype-0.1 tag, and is replaced by the capture at
the swap. What remains of it is characterised here, and the agent that now starts the
capture is tested as the swap makes it.
"""

import asyncio
import errno
import json
import os
import plistlib
import runpy
import stat
import subprocess
import sys
import time
import warnings
from pathlib import Path
from typing import Any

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


class Refused:
    """What launchctl answered to one of its asks."""

    def __init__(self, returncode: int, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr


def launchctl_as(
    monkeypatch: pytest.MonkeyPatch, commands: list[list[str]], answers: dict[str, object]
) -> None:
    """launchctl answering as told, by the step it is asked for. Any other ask is answered
    well. An OSError is raised, as when the tool cannot be run."""

    def run(args: list[str], **kwargs: object) -> object:
        commands.append(args)
        answer = answers.get(args[1], Done())
        if isinstance(answer, OSError):
            raise answer
        return answer

    monkeypatch.setattr(subprocess, "run", run)


def the_agent_file(plist: Path) -> dict[str, Any]:
    """What the agent's file says, read by the system's own reader for its format."""
    said: dict[str, Any] = plistlib.loads(plist.read_bytes())
    return said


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
HOLDS_NO_LOCK = (
    "Nothing was changed. A capture that holds no lock is running for this home: pid"
    f" {os.getpid()}, connected since {SINCE}. A capture takes the lock on the code of"
    " today, so this one runs on code from before there was one, and the agent's would"
    " record beside it: every event, twice. Stop that capture first, with Ctrl-C in the"
    " terminal that runs it, or with"
    f" kill {os.getpid()} once ps -p {os.getpid()} shows it is the capture. Then run"
    " seeress watch-start again."
)


def the_agent(plist: Path) -> list[list[str]]:
    return [[step.format(plist=plist) for step in command] for command in THE_AGENT]


NOT_RUN = OSError(errno.ENOENT, "No such file or directory", "launchctl")


def the_file_beside_gone_at_the_unloading(
    monkeypatch: pytest.MonkeyPatch, commands: list[list[str]], plist: Path
) -> None:
    """The system answering as it does, and the file written beside gone by the time it is to
    be put in its place. The replace is the system's own, and fails as the system makes it."""

    def run(args: list[str], **kwargs: object) -> Done:
        commands.append(args)
        plist.with_name(plist.name + ".new").unlink()
        return Done()

    monkeypatch.setattr(subprocess, "run", run)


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
    named = config.seeress_home()
    assert the_agent_file(plist) == {
        "Label": "ai.seeress.spike-watch",
        "ProgramArguments": [
            capture.interpreter(),
            "-m",
            "seeress.capture",
            "--home",
            str(named),
        ],
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(named / "watch" / "logger.log"),
        "StandardErrorPath": str(named / "watch" / "logger.log"),
    }
    assert "seeress.watcher" not in plist.read_text()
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


@pytest.mark.skipif(sys.platform == "win32", reason="the system holds no lock on a file there")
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


@pytest.mark.skipif(sys.platform == "win32", reason="the system holds no lock on a file there")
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


@pytest.mark.skipif(sys.platform == "win32", reason="the system holds no lock on a file there")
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

    def main(argv: list[str] | None = None) -> int:
        # The signature of the real one: given nothing, it reads what the process was run with.
        asked.append(list(sys.argv[1:] if argv is None else argv))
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


def test_start_names_a_home_with_an_ampersand_in_its_name(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent's file is in a format of its own, where an ampersand means something. Written
    by hand as text, a home with one in its name made a file no reader would take, and by then
    the agent that was there had been unloaded."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 0.0)
    named = home / "Tom & Jerry" / ".seeress"
    monkeypatch.setenv("SEERESS_HOME", str(named))

    answer = watcher.start()

    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    assert the_agent_file(plist)["ProgramArguments"][-2:] == ["--home", str(named)]
    assert commands == the_agent(plist)
    assert answer.startswith(NOW_STARTS)


def test_start_names_an_absolute_home_whatever_folder_it_runs_from(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SEERESS_HOME may be named relative to a folder, as a shell allows. The agent does not
    run in that folder: given the name as it was, it would look for the home where it is not,
    and record into another, or nowhere."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 0.0)
    monkeypatch.setenv("SEERESS_HOME", "a home beside")
    monkeypatch.chdir(home)

    answer = watcher.start()

    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    named = home / "a home beside"
    assert the_agent_file(plist)["ProgramArguments"][-2:] == ["--home", str(named)]
    assert the_agent_file(plist)["StandardOutPath"] == str(named / "watch" / "logger.log")
    assert f"Its log: {named / 'watch' / 'logger.log'}" in answer


@pytest.mark.parametrize(
    ("state", "reason"), [("connected", None), ("failed", "KeyError: 'targetId'")]
)
def test_start_changes_nothing_while_a_capture_that_holds_no_lock_is_running(
    home: Path, monkeypatch: pytest.MonkeyPatch, state: str, reason: str | None
) -> None:
    """A capture started by hand before the swap takes no lock: there was none to take. The
    agent's would have taken the free lock and recorded beside it, every event twice, and
    each would have overwritten the other's report. The starter asks first, and changes
    nothing while that one runs. One that has failed runs all the same, and tries again: it
    was not named, and the starter went on."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>")
    capture.write_status(config.seeress_home(), state, reason, events=9, last_event=None, now=WHEN)

    answer = watcher.start()

    assert commands == []
    assert plist.read_text() == "<plist/>"
    assert not plist.with_name(f"{plist.name}.new").exists()
    assert answer == HOLDS_NO_LOCK.replace("connected since", f"{state} since")


def test_start_goes_on_where_the_number_of_an_ended_capture_s_report_is_another_process_s(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capture started by hand was stopped while refused, and its report says so still:
    stopped is written only by one that was recording. Days later another process has its
    number. Taken for a capture running on code from before the lock, the starter changed
    nothing and named that process to stop, and nothing cleared it. The system says when that
    process began: after the report was written, so it is no capture, and the starter goes
    on."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 0.0)
    reason = "The file where Chrome publishes its address could not be read (PermissionError)"
    capture.write_status(
        config.seeress_home(), "refused", reason, events=0, last_event=None, now=WHEN
    )
    wrote = capture._written(config.seeress_home())
    assert wrote is not None
    monkeypatch.setattr(capture, "_began", lambda pid: wrote + 3600.0)

    answer = watcher.start()

    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    assert commands == the_agent(plist)
    assert answer == (
        f"{NOW_STARTS}\n"
        f"{NO_WORD} Capture is not running. It last reported refused at {SINCE}: {reason}.\n"
        f"Its log: {config.seeress_home()}/watch/logger.log\n"
        "stop -> seeress watch-stop"
    )


def test_start_changes_nothing_and_says_so_when_the_lock_cannot_be_asked(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whether another capture holds the lock is asked of a file. When that file cannot be
    opened, the answer is not a guess: nothing is changed, and the fault is named."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    capture.write_status(
        config.seeress_home(), "connected", None, events=0, last_event=None, now=WHEN
    )
    (config.seeress_home() / "watch" / capture.LOCK_FILE).mkdir()

    answer = watcher.start()

    assert commands == []
    assert not (home / AGENT_DIR / "ai.seeress.spike-watch.plist").exists()
    assert not (home / AGENT_DIR / "ai.seeress.spike-watch.plist.new").exists()
    assert answer.startswith(
        "Nothing was changed: whether another capture records for this home could not be asked."
    )
    assert capture.LOCK_FILE in answer


def test_a_file_that_cannot_be_written_changes_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new file is written beside the old one first. Only when it is whole is the agent
    before unloaded, and the file put in its place. A write that fails leaves the agent as it
    was: loaded, and with the file it had."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("the file the agent before was loaded from")
    (plist.parent / "ai.seeress.spike-watch.plist.new").mkdir()  # nothing can be written there

    answer = watcher.start()

    assert commands == []
    assert plist.read_text() == "the file the agent before was loaded from"
    assert answer.startswith("Nothing was changed: the agent's file could not be written.")


def test_the_new_file_is_whole_before_anything_is_unloaded(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order of it: written beside the old one, then unloaded, then put in its place, then
    loaded. Read at the moment of the unloading, the file beside is the whole of the new
    one."""
    commands: list[list[str]] = []
    seen: list[object] = []
    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"

    def run(args: list[str], **kwargs: object) -> Done:
        commands.append(args)
        if args[1] == "unload":
            pending = plist.with_name(plist.name + ".new")
            seen.append(plistlib.loads(pending.read_bytes()) if pending.exists() else None)
        return Done()

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 0.0)

    watcher.start()

    assert seen == [the_agent_file(plist)]
    assert not plist.with_name(plist.name + ".new").exists()
    assert commands == the_agent(plist)


def test_start_makes_the_folder_of_the_log_for_the_user_alone(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent writes what the capture says into a log under the folder of the record, which
    the system does not make for it. The starter makes it before the agent is loaded, private
    as every folder of the record is. Looked for at the loading: later, the capture's own lock
    makes the folder too, and would hide its absence."""
    commands: list[list[str]] = []
    watch = config.seeress_home() / "watch"
    made: list[bool] = []

    def run(args: list[str], **kwargs: object) -> Done:
        commands.append(args)
        if args[1] == "load":
            made.append(watch.is_dir() and stat.S_IMODE(watch.stat().st_mode) == 0o700)
            capture.write_status(
                config.seeress_home(), "connected", None, events=0, last_event=None, now=WHEN
            )
        return Done()

    monkeypatch.setattr(subprocess, "run", run)
    assert not watch.exists()

    watcher.start()

    assert made == [True]


def test_a_failed_load_is_reported_and_says_that_nothing_records(
    home: Path, watch_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The home is asked for, though every test has one: this test runs `start()`, which writes
    a file under it. Once it did not, and rewrote the real logger's LaunchAgent file.

    When the loading fails, the system is asked whether an agent is loaded. None is: nothing
    records, and that is said with what there is to do about it."""
    commands: list[list[str]] = []
    launchctl_as(
        monkeypatch,
        commands,
        {"load": Refused(1, "service already loaded"), "list": Refused(113, "Could not find")},
    )
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 0.0)

    answer = watcher.start()

    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    assert commands == [*the_agent(plist), ["launchctl", "list", "ai.seeress.spike-watch"]]
    assert answer == (
        "launchctl load failed: service already loaded. Nothing records now: no agent is"
        " loaded. The file is written; run seeress watch-start again to load it. Its log:"
        f" {config.seeress_home()}/watch/logger.log"
    )


def test_a_failed_load_with_the_agent_before_still_loaded_says_which_is_at_work(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loading failed, and the agent before was not unloaded: it is the one at work, as
    it was loaded. The new file is written and will be loaded at the next sign-in. Said as
    "nothing records" would have sent the person to look for a fault that was not there."""
    commands: list[list[str]] = []
    launchctl_as(monkeypatch, commands, {"load": Refused(1, "service already loaded")})
    monkeypatch.setattr(capture, "FIRST_WORD_SECONDS", 0.0)

    answer = watcher.start()

    assert answer == (
        "launchctl load failed: service already loaded. The agent before is still loaded, as"
        " it was. The new file is written, and is loaded at the next sign-in, or now:"
        " seeress watch-stop, then seeress watch-start."
    )


def test_an_unloading_that_cannot_be_run_changes_nothing_and_says_so(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tool of the system could not be run to unload the agent before. Nothing was changed:
    that agent is as it was, and the new file written beside is taken away. Until 2026-12-03
    this was said as "nothing records now", and the new file as written: the person was sent
    to look for a capture that was down while the agent before was at work."""
    commands: list[list[str]] = []
    launchctl_as(monkeypatch, commands, {"unload": NOT_RUN})
    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("the file the agent before was loaded from")

    answer = watcher.start()

    assert commands == [["launchctl", "unload", str(plist)]]
    assert plist.read_text() == "the file the agent before was loaded from"
    assert not plist.with_name(plist.name + ".new").exists()
    assert answer == (
        "Nothing was changed: the agent before could not be unloaded."
        " [Errno 2] No such file or directory: 'launchctl'"
    )


@pytest.mark.skipif(not hasattr(stat, "UF_IMMUTABLE"), reason="the system has no immutable flag")
def test_a_new_file_that_cannot_be_put_in_its_place_is_not_said_to_be_in_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent before is unloaded, and the new file cannot be put in its place: on the real
    filesystem, over a file made immutable, which is the system's own refusal and leaves both
    files as they were (seen on 2026-12-03). The file in place is the one before, and it is
    what is loaded at the next sign-in. Until 2026-12-03 this was said as "the agent is written
    and not loaded": the person was told that the new one would start at the next sign-in,
    and it is the one before that does."""
    commands: list[list[str]] = []
    record_launchctl(monkeypatch, commands)
    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("the file the agent before was loaded from")
    os.chflags(plist, stat.UF_IMMUTABLE)
    try:
        answer = watcher.start()
    finally:
        os.chflags(plist, 0)

    assert commands == [["launchctl", "unload", str(plist)]]
    assert plist.read_text() == "the file the agent before was loaded from"
    assert not plist.with_name(plist.name + ".new").exists()
    assert answer == (
        "Nothing records now: the agent before is unloaded, and the new file could not be put"
        f" in its place. [Errno 1] Operation not permitted: '{plist}.new' -> '{plist}'"
        " The file in place is the one before, and it is loaded at the next sign-in. Run"
        " seeress watch-start again."
    )


def test_when_no_file_was_in_place_none_is_said_to_be_loaded_at_the_next_sign_in(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first start ever: no file of an agent's was in place, and the one written beside is
    gone by the time it is to be put there, so the replace fails as the system makes it fail.
    Nothing is in place, and nothing is loaded at the next sign-in."""
    commands: list[list[str]] = []
    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    assert not plist.parent.exists()
    the_file_beside_gone_at_the_unloading(monkeypatch, commands, plist)

    answer = watcher.start()

    assert commands == [["launchctl", "unload", str(plist)]]
    assert not plist.exists()
    assert not plist.with_name(plist.name + ".new").exists()
    assert answer == (
        "Nothing records now: the agent before is unloaded, and the new file could not be put"
        " in its place. [Errno 2] No such file or directory:"
        f" '{plist}.new' -> '{plist}' No file is in place, and no agent is loaded at the next"
        " sign-in. Run seeress watch-start again."
    )


def test_a_loading_that_cannot_be_run_is_said_and_the_new_file_is_in_its_place(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent before is unloaded and the new file is in its place, and the tool of the
    system could not be run to load it. Nothing records now, and the file is loaded at the
    next sign-in: this is the one case where "written and not loaded" was true. Now it says
    that the file is in its place, and what to do."""
    commands: list[list[str]] = []
    launchctl_as(monkeypatch, commands, {"load": NOT_RUN})

    answer = watcher.start()

    plist = home / AGENT_DIR / "ai.seeress.spike-watch.plist"
    assert commands == the_agent(plist)  # the loading was asked for, and could not be run
    assert the_agent_file(plist)["Label"] == "ai.seeress.spike-watch"
    assert not plist.with_name(plist.name + ".new").exists()
    assert answer == (
        "Nothing records now: launchctl could not be run to load the agent. [Errno 2] No such"
        " file or directory: 'launchctl' The new file is in its place and is not loaded: it"
        " is loaded at the next sign-in, or now: seeress watch-start again. Its log:"
        f" {config.seeress_home()}/watch/logger.log"
    )


def test_a_new_file_that_cannot_be_taken_away_is_said_to_be_left(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new file could not be taken away either. It is said, with its name: nothing reads
    a file of that name there, and the next start writes over it."""
    commands: list[list[str]] = []
    launchctl_as(monkeypatch, commands, {"unload": NOT_RUN})
    pending = home / AGENT_DIR / "ai.seeress.spike-watch.plist.new"
    unlink = Path.unlink

    def refusing(self: Path, missing_ok: bool = False) -> None:
        if self == pending:
            raise OSError(errno.EACCES, "Permission denied")
        unlink(self, missing_ok)

    monkeypatch.setattr(Path, "unlink", refusing)

    answer = watcher.start()

    assert pending.is_file()
    assert answer == (
        "Nothing was changed: the agent before could not be unloaded."
        " [Errno 2] No such file or directory: 'launchctl' The new file is left beside, as"
        " ai.seeress.spike-watch.plist.new: it is read by nothing."
    )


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
