"""Seeress watcher: the agent that starts the capture, and the older logger's analysis.

The capture is seeress.capture. The agent here starts it, and starts it again after a
reboot and whenever it ends:

  seeress watch-start                    write the agent and load it. It answers with what
                                         the capture then says of itself
  seeress watch-stop                     unload the agent
  seeress watch-analyze [--hours N] [--no-llm]
                                         the older analysis of the spike files: per-domain
                                         time, repeated visit sequences, flow proposals from
                                         the local model

Run as a module (`python -m seeress.watcher`), it starts the capture: that is what the
agent installed on 2026-11-25 names, and a restart of it must not bring the older logger
back. The older logger's loop is still in this file, with its tests, until it is taken out.

Everything stays on this machine. Nothing here is interpreted as it is recorded: all
mining happens in analyze(), offline, on your own file.
"""

import asyncio
import json
import os
import plistlib
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import activity, capture, config

WATCH_DIR = Path.home() / ".seeress" / "watch"
PORT_FILE = Path.home() / "Library/Application Support/Google/Chrome/DevToolsActivePort"
POLL_FOCUS_S = 5.0
FOCUS_GAP_CAP_S = 180.0  # longer gaps = away, not browsing
LABEL = "ai.seeress.spike-watch"


# ---------------------------------------------------------------- logging ---


class Log:
    def __init__(self):
        WATCH_DIR.mkdir(parents=True, exist_ok=True)
        self.path = WATCH_DIR / f"spike-{time.strftime('%Y%m%d')}.jsonl"
        self._f = open(self.path, "a")
        self._last_tab_info: dict[str, tuple[str, str]] = {}  # target -> (url, title)

    def ev(self, kind: str, **kw):
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, **kw}
        self._f.write(json.dumps(rec) + "\n")
        self._f.flush()

    def tab_event(self, kind: str, target: str, url: str, title: str):
        """Dedup identical infoChanged repeats (title churn fires these)."""
        if kind == "nav":
            prev = self._last_tab_info.get(target)
            if prev == (url, title):
                return
            self._last_tab_info[target] = (url, title)
        elif kind == "tab_close":
            self._last_tab_info.pop(target, None)
        self.ev(kind, target=target, url=url, title=title)


def _read_port() -> tuple[int, str]:
    lines = PORT_FILE.read_text().splitlines()
    return int(lines[0]), lines[1].strip()


def _active_tab() -> tuple[str | None, str | None]:
    try:
        out = subprocess.run(
            [
                "osascript",
                "-e",
                'tell application "Google Chrome" to get {URL, title} '
                "of active tab of front window",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        url, _, title = out.partition(", ")
        return (url, title) if url else (None, None)
    except Exception:
        return None, None


async def _ws_loop(log: Log):
    import websockets  # in the venv via browser-use

    while True:
        try:
            port, path = _read_port()
            # No proxy: every tab's address and title pass this way, and a proxy that is
            # named would see them, even for a loopback address.
            async with websockets.connect(
                f"ws://127.0.0.1:{port}{path}", max_size=2**22, proxy=None
            ) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "id": 1,
                            "method": "Target.setDiscoverTargets",
                            "params": {"discover": True},
                        }
                    )
                )
                log.ev("connected", port=port)
                async for msg in ws:
                    m = json.loads(msg)
                    method = m.get("method", "")
                    if method == "Target.targetCreated":
                        ti = m["params"]["targetInfo"]
                        if ti.get("type") == "page":
                            log.tab_event(
                                "tab_open",
                                ti["targetId"][:8],
                                ti.get("url", ""),
                                ti.get("title", ""),
                            )
                    elif method == "Target.targetInfoChanged":
                        ti = m["params"]["targetInfo"]
                        if ti.get("type") == "page":
                            log.tab_event(
                                "nav", ti["targetId"][:8], ti.get("url", ""), ti.get("title", "")
                            )
                    elif method == "Target.targetDestroyed":
                        log.tab_event("tab_close", m["params"]["targetId"][:8], "", "")
        except (OSError, FileNotFoundError) as e:
            log.ev("chrome_down", error=type(e).__name__)
        except Exception as e:  # unexpected — log and keep the loop alive
            log.ev("ws_error", error=f"{type(e).__name__}: {e}"[:200])
        await asyncio.sleep(5)


async def _focus_loop(log: Log):
    last = None
    fails = 0
    disabled = False
    while True:
        if not disabled:
            url, title = _active_tab()
            if url is None:
                fails += 1
                if fails == 3:
                    disabled = True
                    log.ev(
                        "focus_unavailable",
                        note="osascript blocked in this context; tab events only",
                    )
            else:
                fails = 0
                if (url, title) != last:
                    log.ev("focus", url=url, title=title)
                    last = (url, title)
        await asyncio.sleep(POLL_FOCUS_S)


async def _amain(seconds: float | None):
    log = Log()
    log.ev("spike_start", pid=os.getpid())
    stop = asyncio.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    tasks = [asyncio.create_task(_ws_loop(log)), asyncio.create_task(_focus_loop(log))]
    if seconds:
        await asyncio.sleep(seconds)
    else:
        await stop.wait()
    for t in tasks:
        t.cancel()
    log.ev("spike_stop")


def logger_main(seconds: float | None = None):
    try:
        asyncio.run(_amain(seconds))
    except KeyboardInterrupt:
        pass


# ---------------------------------------------------------------- control ---

NOW_STARTS = (
    "The agent ai.seeress.spike-watch now starts the capture. It starts again after a reboot,"
    " and whenever it ends."
)
STOP = "stop -> seeress watch-stop"


def _held_quiet(seconds: float) -> str:
    """What is said of a capture that holds the home and has said nothing for seconds.

    Which capture it is, is not known. The agent's own holds the lock before it reports for
    the first time, and Chrome may keep it waiting there; one started by hand holds it while
    the agent's waits behind. Both are said, with what there is to do in either case, and
    with what was last written: said before as one started by hand, which was not known.
    """
    return (
        f"A capture holds this home, and has said nothing for {seconds:g} seconds. It may be"
        " the agent's own, before it reports for the first time, or one started by hand that"
        " the agent's waits behind. If Chrome asks whether to allow remote debugging, answer"
        " it. To hand over from a capture started by hand, stop that one. What was last"
        " written of the capture, by whichever process:"
    )


def _another_capture(said: dict[str, Any]) -> str:
    """Why nothing was started: a capture that holds no lock is running for this home. What
    there is to do."""
    pid, state, since = said["pid"], said["state"], said["since"]
    return (
        "Nothing was changed. A capture that holds no lock is running for this home:"
        f" pid {pid}, {state} since {since}. A capture takes the lock on the code of today, so"
        " this one runs on code from before there was one, and the agent's would record"
        " beside it: every event, twice. Stop that capture first, with Ctrl-C in the terminal"
        f" that runs it, or with kill {pid} once ps -p {pid} shows it is the capture. Then run"
        " seeress watch-start again."
    )


def _taken_away(pending: Path) -> str:
    """Take away the new file, written beside the old one and not put in its place. What is
    said when it could not be taken away: nothing reads it, and the next start writes over it."""
    try:
        pending.unlink()
    except OSError:
        if pending.exists():
            return f" The new file is left beside, as {pending.name}: it is read by nothing."
    return ""


def start() -> str:
    """Write the agent and load it. Returns what to tell the person.

    The agent runs the capture, and not the older logger. It is unloaded first, so a capture
    of the agent's that is running ends here and is started again on the new file. What is
    answered is what the capture then says of itself. Before, "running" was said as soon as
    launchctl had loaded the file: loaded on 2026-11-25, its logger recorded nothing from
    2026-12-02 on, and nothing said so.

    The new file is written beside the old one, whole, before anything is unloaded, and put in
    its place only then: a write that fails leaves the agent as it was. It is written by the
    system's own writer for its format, so a home with an ampersand in its name is no fault,
    and it names the home absolute, whatever folder this was run from. When the loading
    fails, the system is asked whether an agent is loaded, and the answer says which is at
    work: the one before, on the file it had, or none. When a step cannot be run at all, the
    answer says what is true where it stopped (until 2026-12-03 all three were said as one):
    before the unloading, nothing was changed; after it, nothing records, and the answer says
    which file is in the agent's place and what is loaded at the next sign-in.

    Nothing is changed while a capture that holds no lock is running for the home: one
    started by hand on code from before there was a lock. The agent's would record beside it,
    every event twice.
    """
    home = Path(os.path.abspath(config.seeress_home()))
    try:
        other = capture.without_the_lock(home)
    except OSError as error:
        return (
            "Nothing was changed: whether another capture records for this home could not be"
            f" asked. {error}"
        )
    if other is not None:
        return _another_capture(other)
    before = capture.reported_by(home)
    py = capture.interpreter()
    plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    watch = activity.private_folder(home / "watch")
    agent = {
        "Label": LABEL,
        "ProgramArguments": [py, "-m", "seeress.capture", "--home", str(home)],
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(watch / "logger.log"),
        "StandardErrorPath": str(watch / "logger.log"),
    }
    pending = plist.with_name(f"{plist.name}.new")
    try:
        plist.parent.mkdir(parents=True, exist_ok=True)
        pending.write_bytes(plistlib.dumps(agent))
    except OSError as error:
        return f"Nothing was changed: the agent's file could not be written. {error}"
    try:
        subprocess.run(["launchctl", "unload", str(plist)], capture_output=True, text=True)
    except OSError as error:
        left = _taken_away(pending)
        return f"Nothing was changed: the agent before could not be unloaded. {error}{left}"
    try:
        os.replace(pending, plist)
    except OSError as error:
        there = (
            "The file in place is the one before, and it is loaded at the next sign-in"
            if plist.is_file()
            else "No file is in place, and no agent is loaded at the next sign-in"
        )
        left = _taken_away(pending)
        return (
            "Nothing records now: the agent before is unloaded, and the new file could not be"
            f" put in its place. {error} {there}. Run seeress watch-start again.{left}"
        )
    try:
        loaded = subprocess.run(["launchctl", "load", str(plist)], capture_output=True, text=True)
    except OSError as error:
        return (
            "Nothing records now: launchctl could not be run to load the agent."
            f" {error} The new file is in its place and is not loaded: it is loaded at the"
            " next sign-in, or now: seeress watch-start again. Its log:"
            f" {watch / 'logger.log'}"
        )
    if loaded.returncode == 0:
        return "\n".join([NOW_STARTS, _the_capture_says(home, before), STOP])
    failed = f"launchctl load failed: {loaded.stderr.strip()}"
    still = subprocess.run(["launchctl", "list", LABEL], capture_output=True, text=True)
    if still.returncode == 0:
        return (
            f"{failed}. The agent before is still loaded, as it was. The new file is written,"
            " and is loaded at the next sign-in, or now: seeress watch-stop, then seeress"
            " watch-start."
        )
    return (
        f"{failed}. Nothing records now: no agent is loaded. The file is written; run seeress"
        f" watch-start again to load it. Its log: {watch / 'logger.log'}"
    )


def _the_capture_says(home: Path, before: int | None) -> str:
    """The first report of the capture the agent started, in a line. Or why there is none.

    A capture that waits behind another writes nothing, and so does one that is gone. The
    lock of the home tells a holder from what is gone: the holder keeps it, and what is gone
    holds nothing. Which capture holds it is not known (see _held_quiet).
    """
    word = capture.first_word(home, before, seconds=capture.FIRST_WORD_SECONDS)
    if word is not None:
        return word
    with capture.the_only_capture(home) as free:
        if not free:
            # The capture takes the lock and then writes its report. Between the two the lock
            # is held and there is no word: looked for once more, with no wait.
            word = capture.first_word(home, before, seconds=0.0)
            if word is not None:
                return word
            return f"{_held_quiet(capture.FIRST_WORD_SECONDS)}\n{capture.status(home)}"
    return (
        f"No word from the capture in {capture.FIRST_WORD_SECONDS:g} seconds."
        f" {capture.status(home)}\n"
        f"Its log: {home / 'watch' / 'logger.log'}"
    )


def stop() -> str:
    plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    subprocess.run(["launchctl", "unload", str(plist)], capture_output=True)
    if plist.exists():
        plist.unlink()
    return "watcher stopped"


# --------------------------------------------------------------- analysis ---


def _domain(url: str) -> str:
    url = url.strip()
    if not url or url.startswith(("chrome", "about:", "data:", "devtools")):
        return ""
    try:
        rest = url.split("://", 1)[1]
    except IndexError:
        return ""
    host = rest.split("/", 1)[0]
    return host.lower().removeprefix("www.") or ""


def _load_events(hours: float | None) -> list[dict[str, Any]]:
    events = []
    cutoff = time.time() - hours * 3600 if hours else 0
    for f in sorted(WATCH_DIR.glob("spike-*.jsonl")):
        for line in f.read_text().splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if cutoff and time.mktime(time.strptime(ev["ts"], "%Y-%m-%dT%H:%M:%S")) < cutoff:
                continue
            events.append(ev)
    return events


def _parse_ts(ts: str) -> float:
    return time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%S"))


def analyze(hours: float | None = None, no_llm: bool = False) -> str:
    from .brain import endpoint_for

    events = _load_events(hours)
    if not events:
        return "no watcher data yet — run `seeress watch-start` first"

    # -- domain visit sequence: prefer focus stream, fall back to nav events --
    focus = [e for e in events if e["kind"] == "focus" and _domain(e.get("url", ""))]
    seq_domains: list[str] = []
    domain_seconds: dict[str, float] = {}
    if focus:
        for i, e in enumerate(focus):
            d = _domain(e["url"])
            seq_domains.append(d)
            if i + 1 < len(focus):
                gap = min(_parse_ts(focus[i + 1]["ts"]) - _parse_ts(e["ts"]), FOCUS_GAP_CAP_S)
                domain_seconds[d] = domain_seconds.get(d, 0.0) + max(gap, 0.0)
    else:
        for e in events:
            if e["kind"] in ("nav", "tab_open") and _domain(e.get("url", "")):
                seq_domains.append(_domain(e["url"]))

    # collapse consecutive repeats (one "visit" per domain run)
    visits: list[str] = []
    for d in seq_domains:
        if not visits or visits[-1] != d:
            visits.append(d)
    visit_counts: dict[str, int] = {}
    for d in visits:
        visit_counts[d] = visit_counts.get(d, 0) + 1

    # ordered behavior chains for the brain: n-grams alone miss varied rituals
    # (same event source as seq_domains, but keeping timestamps)
    ts_domains: list[tuple[str, str]] = []
    if focus:
        for e in focus:
            ts_domains.append((e["ts"], _domain(e["url"])))
    else:
        for e in events:
            if e["kind"] in ("nav", "tab_open"):
                d = _domain(e.get("url", ""))
                if d:
                    ts_domains.append((e["ts"], d))
    hour_chains: dict[str, list[str]] = {}
    for ts, d in ts_domains:
        hr = ts[:13]  # YYYY-MM-DDTHH
        chain = hour_chains.setdefault(hr, [])
        if not chain or chain[-1] != d:
            chain.append(d)

    # -- repeated multi-step sequences (n-grams over the visit sequence) --
    seqs: dict[tuple[str, ...], int] = {}
    for n in range(2, 7):
        for i in range(len(visits) - n + 1):
            gram = tuple(visits[i : i + n])
            if len(set(gram)) >= 2:  # multi-domain only = a *flow* shape
                seqs[gram] = seqs.get(gram, 0) + 1
    repeated = sorted(
        ((g, c) for g, c in seqs.items() if c >= 3),
        key=lambda gc: gc[1] * len(gc[0]),
        reverse=True,
    )[:15]

    # -- tab churn --
    nav_counts: dict[str, int] = {}
    for e in events:
        if e["kind"] == "nav":
            d = _domain(e.get("url", ""))
            if d:
                nav_counts[d] = nav_counts.get(d, 0) + 1

    window = f"last {int(hours)}h" if hours else "all recorded time"
    lines = [
        f"# Seeress spike analysis — {window}",
        f"_generated {time.strftime('%Y-%m-%d %H:%M')}, "
        f"{len(events)} events, focus stream: {'yes' if focus else 'no (tab events only)'}_\n",
    ]

    lines.append("## Time per domain (focus, hours:h)")
    for d, s in sorted(domain_seconds.items(), key=lambda kv: -kv[1])[:12]:
        lines.append(f"- {s / 3600:5.1f}h  {d}")
    lines.append("\n## Most-visited domains (visit runs)")
    for d, c in sorted(visit_counts.items(), key=lambda kv: -kv[1])[:12]:
        lines.append(f"- {c:3d}×  {d}")
    lines.append("\n## Repeated multi-step sequences (flow candidates)")
    if repeated:
        for g, c in repeated:
            lines.append(f"- **{c}×**  {' → '.join(g)}")
    else:
        lines.append("- none found yet (need ≥3 repeats of a multi-domain sequence)")
    lines.append("\n## Tab churn (navigations per domain)")
    for d, c in sorted(nav_counts.items(), key=lambda kv: -kv[1])[:8]:
        lines.append(f"- {c:3d} navs  {d}")
    # the ordered timeline — this is where varied-but-real rituals live
    lines.append("\n## Ordered behavior chain (full, consecutive repeats collapsed)")
    full_chain: list[str] = []
    for _, d in ts_domains:
        if not full_chain or full_chain[-1] != d:
            full_chain.append(d)
    if full_chain:
        shown = " → ".join(full_chain[:150])
        lines.append(shown + (" …(truncated)" if len(full_chain) > 150 else ""))
    lines.append("\n## Hour-by-hour chains (ordered, collapsed)")
    for hr in sorted(hour_chains):
        chain = hour_chains[hr]
        lines.append(f"- **{hr[11:]}h** ({len(chain):3d} moves): " + " → ".join(chain[:40]))
    report = "\n".join(lines)

    out = WATCH_DIR / f"analysis-{time.strftime('%Y%m%d-%H%M')}.md"
    out.write_text(report + "\n")

    if no_llm:
        return report + f"\n\n[saved {out}]"

    # -- local brain: turn the mining into flow proposals (nothing leaves) --
    # The report is one person's activity. None says "the page could not be checked",
    # which makes the guard allow a model on this machine and nothing else.
    ep = endpoint_for("client", None)
    from .brain import chat

    prompt = (
        "You are analyzing one person's browser activity mining report "
        "to find AUTOMATABLE repetitive workflows.\n\n"
        f"{report}\n\n"
        "The 'Ordered behavior chain' and 'Hour-by-hour chains' sections show the "
        "actual TIME-ORDERED sequence of domains visited. Use them: a ritual can be "
        "repetitive even when its exact order varies between rounds (e.g. the same "
        "cluster of tool-sites visited together many times, even if interleaved with "
        "one-off research sites). Clusters that recur across multiple hours count as "
        "repetition even if no rigid A→B→C loop appears.\n\n"
        "Propose up to 5 concrete flows. For each: (1) name, (2) what it does, "
        "(3) the domain sequence it follows, (4) why it is valuable "
        "(estimate times/week saved), (5) a confidence 1-5 that it is truly "
        "repetitive rather than coincidental. Only propose flows grounded in the "
        "ordered data above. Be blunt: if the data shows no real repetitive work, "
        "say so."
    )
    print("[seeress] asking local brain (first call after idle may take 2-4 min)...", flush=True)
    proposals = chat(ep, [{"role": "user", "content": prompt}], timeout=600)
    with open(out, "a") as f:
        f.write("\n## Flow proposals (local brain)\n\n" + proposals + "\n")
    return report + "\n\n## Flow proposals (local brain)\n\n" + proposals + f"\n\n[saved {out}]"


if __name__ == "__main__":
    # What the agent installed on 2026-11-25 names. Run after the swap, it starts the
    # capture: a restart of that agent must not bring the older logger back.
    sys.exit(capture.main())
