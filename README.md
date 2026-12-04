# Seeress — your personal browser agent

Local brains. Your browser. No credits, no cloud, no telemetry.

**Status: a working prototype with foundations under it. Not production grade.** The
agent loop, flows and the capture of what a person does in a page work. It ran
beside the older logger for three days; since 2026-12-03 the agent that
`watch-start` installs starts it (see "The capture"). Under them: a lock file,
1,788 unit and contract tests, 77 in the browser suite, strict types, lint,
three import contracts and a CI workflow. They pass on the machine this was
built on (macOS, arm64). The first green run in CI after the search on steps was
published, on GitHub's macOS runner, is
[45851658608](https://github.com/AgenticTony/Seeress/actions/runs/45851658608):
lint, types, three import contracts, 1,593 unit and contract tests, 59 on a real
browser, and the egress check clean on every door.

**Not verified.** The personal door's acceptance was last proven on a throwaway Chromium
that stands where your Chrome does, not on your Chrome. A copy, a cut and a paste are
proven only by handing its listener the events: no real one has been made on a person's
browser yet. The capture has recorded on one person's own Chrome, from a terminal and,
since 2026-12-04, from the agent: a capture the system started, refused for sixteen
minutes, connected without a restart and wrote 52 events in its first minutes of input
(6 of them navigations). On one machine (macOS 27.2.1) the system does not let a capture
it starts read where Chrome publishes its address, and `capture-status` names the ways
out (see "The capture"). A port in the settings asks nothing of the system, and is a way
out for a browser started with remote debugging as a flag only: on 2026-12-04 a person's
own Chrome 158 gave nothing on it. The other two ways are Full Disk Access for the
agent's Python, and a capture started from a terminal.

**Verified end-to-end 2026-11-20**: nemotron (Ollama) drove a real browser task
start-to-finish through the client (local-only) profile.

## What it is

A code-writing agent in your own browser:

    brain (Ollama nemotron today; optional GLM cloud brain; a 125B slotstream
           tier exists as a model but is not wired into Seeress)
      → writes Python (code-writing agent pattern)
        → browser-use daemon executes it in a real browser via CDP
          → result feeds back → loop until DONE/BLOCKED

Built on open-source parts: browser-use for the browser, Ollama for the model,
`websockets` for the DevTools connection, and Python's standard library for the rest.

## Two doors, never a switch

| Door | Model | Browser |
|---|---|---|
| `bin/seeress-personal "task"` | GLM (cloud) if `ZAI_API_KEY` is set, else Ollama on this machine | your everyday Chrome, through its debugging port |
| `bin/seeress-client "task"` | Ollama on this machine; no cloud endpoint is listed for it | a Chromium that Seeress starts and owns |

Both scripts run one command line, `python -m seeress.cli --profile personal|client`. The
same command line is installed as `seeress` (in `.venv/bin`, after `uv sync`). Where this
README writes `seeress <command>`, a door runs the same command from the folder of the
repository: `./bin/seeress-personal <command>` or `./bin/seeress-client <command>`.
The profile decides three things, and each is closed on its own:

- **Which model may answer.** Before each model request Seeress reads the hostname of the
  open page. On a domain in `client_domains`, or when the browser cannot be asked, only a
  model on this machine may answer. If none can, Seeress stops before anything is sent.
- **Which browser is driven.** A door drives only the browser it can prove is its own. The
  client door's browser carries a marker that only it has; a browser without the right one
  is refused before any model request. The personal door refuses any browser that carries
  that marker.
- **Where the browser can go.** The browser of the client door has no way out except this
  machine and the client's own sites. Left to itself, a fresh browser talks to its vendor
  at once: 26 connections to 14 Google hosts in its first 12 seconds, measured here.

## What holds, and what proves it

| Control | Proof |
|---|---|
| Domain guard fails closed | `tests/unit/test_brain.py` and `test_agent.py`: a client domain and its subdomains remove every cloud endpoint; a page that cannot be read counts as a client page |
| Door isolation | 58 tests in `tests/unit/test_bodies.py`, and 4 on a real Chromium in `tests/e2e/test_bodies.py` |
| Allow-listed environments | `tests/unit/test_env.py`; the egress check, which starts Seeress with 21 planted settings. None reaches a child as it was planted: four names reach the browser tool's child by design, three switches with the values Seeress forces, and the library's home, set to a folder of Seeress's own |
| Model-written code | `seeress/browser_api.py`: the prompt is built from the library's real helper list, and a step may use those helpers and plain builtins only |
| Browser with no route out | `tests/e2e/test_route.py`, and the egress check, which asks for a page from an address that is not exempt and requires a refusal |
| Nothing leaves the machine | `tools/egress_check.py`, a step in CI |
| Only what an event holds leaves the record | `tests/unit/test_activity.py`, `tests/unit/test_capture.py`, `tests/contract/test_contracts.py` and 63 tests in `tests/e2e/test_capture.py`, 54 of them on a real browser: a site, a path without query or fragment, a tab, a second and an action. No title and no query reaches one |
| Only what the browser did is a person's | `tests/e2e/test_capture.py`: 54 of its 63 tests are on a browser Seeress starts. A click, an input or a change that a script in the page made is not recorded, and a page that stops its events at the document does not silence the capture. Two ways a script has of making the browser trust its work are recorded as a person's, and a page a tab is sent to by a script is a line as any other: see the known limits |
| The steps of a task: a model is told the kinds only, and nothing is remembered | `tests/unit/test_steps.py`, `tests/unit/test_mine.py` and 3 tests on a real browser in `tests/e2e/test_steps.py`: the prompt holds the kinds of the steps and no page or element, a proposal's file holds neither, and a copy-and-paste job between two tabs is found from three days |
| The capture reaches its browser and nothing else | the egress check's third door: the capture asks no model, and no other machine |
| No proxy between Seeress and the browser | Each DevTools connection names no proxy: `tests/unit/test_capture.py`, `tests/unit/test_watcher.py`, `tests/unit/test_bodies.py`. Tried on the library: with a proxy named, a loopback address goes to it by default |
| No proxy between Seeress and a model on this machine | `tests/unit/test_brain.py`: a request to a loopback address is sent through an opener that names no proxy, and a request to any other address through one that keeps the environment's proxies. Tried on the library: with `http_proxy` named, a request to this machine went to the proxy. The egress check plants six proxy names, in both cases, and requires that no door used one |
| No request Seeress makes follows a redirect | Three requests: the capture asks the port of the settings for the browser's address, a door asks whether a browser answers on an address, and the prompt goes to a model. Each goes through an opener that follows no redirect (`seeress/config.py`: `direct_opener`, `NoRedirect`). Tried on 2026-12-03, on two servers of this machine: with the handler the library gives, a server that answered with a redirect sent the request to the other, and the answer from there was taken for the browser's, or for the model's, with the key in its header; and a door was told a browser was where none was. Held in `tests/unit/test_config.py`, `tests/unit/test_bodies.py` and `tests/unit/test_brain.py`, and on two real servers in `tests/e2e/test_capture.py`, `tests/e2e/test_bodies.py` and `tests/e2e/test_brain.py`. A model endpoint that answers with a redirect is reported with its status |
| The record is for the user alone | `tests/unit/test_activity.py` and `tests/unit/test_capture.py`: the capture's files are `0600`, and the folder is `0700` when it is made and when it is found open. Before, a folder made as every process makes one was left as it was found |
| A failure is a failure | `tests/unit/test_cli.py`: every command exits 1 and prints the reason, a file that cannot be read or deleted included |

Nothing in the browser tool's own code was changed to get here. Its switches are set from
outside, and what Seeress relies on is pinned to its source by contract tests in
`tests/contract/`.

## Settings

Settings that differ per machine live in `~/.seeress/config.toml`. `SEERESS_HOME` moves
the folder.

```toml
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
to = "18:00"                                   # 18:00 when left out; "24:00" is the whole day
keep_days = 30                                 # 30 when left out
port = 9222                                    # off when left out; see "The capture"
```

A file Seeress cannot understand stops it. No setting is ever skipped: an ignored one
could be the one that keeps client pages away from a cloud model. The same
`client_domains` list names the sites the client door's browser may reach.

`[capture]` is the schedule of the capture: outside it nothing is recorded, and a day of
the record is deleted once it is more than `keep_days` days before today. `port` is for a
capture the system starts on macOS, which the system does not let read where Chrome
publishes its address, when the browser was started with remote debugging as a flag: the
port it listens on, and the capture asks the browser for its address there. A Chrome that
switches remote debugging on in its own settings gives none there (see "The capture").

## Usage

Talk to it (chat with history — this is the main door):

    ./bin/seeress-personal                     # chat in your real Chrome
    ./bin/seeress-client                      # chat, local-only, isolated browser
    ./bin/seeress-personal chat --companion companions/researcher.md

Workflows — the agent writes them, you replay them free:

    ./bin/seeress-personal create-flow check-hemnet "open hemnet.se, search 'Malmö villa', print the first 5 listing prices"
    ./bin/seeress-client run check-hemnet     # deterministic replay: no LLM, ~seconds, 0 cost
    ./bin/seeress-personal flows              # list saved flows

Automations — schedule any flow (writes a LaunchAgent; activate when ready):

    ./bin/seeress-personal schedule check-hemnet --daily 08:00
    ./bin/seeress-personal schedule check-hemnet --every 30

One-shot (still works as before):

    ./bin/seeress-client "Open the IANA example domains page and report the h1"
    ./bin/seeress-personal "check example.com"

Agent-written flows are verified to parse before saving. The flow-writing prompt
enforces bare `js()` expressions and load-verification with one retry (learned live:
example.com intermittently errors from the daemon browser; iana.org is the reliable
smoke-test target).

### Find the repetitive work

The activity logger notes which site you were on, and when. **Its record holds more than
that today.** The spike logger keeps each tab's address in full, query included, and its
page title, in a plain file under your home. Seeress reads only the site, the path without
the query, and the second from it. **A path is shown to you and never sent to a model.**
What reaches a model about the record is a site, an hour of the day, counts and the kinds
of the steps of a task. The capture described below also records a click, an input, a
submit, a select, a copy, a cut or a paste, and one line for each page a tab goes to, and
never a title, a query or typed text. From the record Seeress finds the patterns of sites
that come back on different days, and the sequences of steps that do: the same clicks,
inputs and submits in the same order, inside one site as well as across several. It
proposes them as flows, and shows the steps of each.

```bash
seeress mine                      # proposals from your own activity; the evidence first
seeress mine --no-llm             # the evidence only
seeress mine --hours 168          # the last week
seeress proposal show NAME        # the evidence, and what the model thinks the task is
seeress proposal goal NAME "…"    # your own words for the goal. This approves it
seeress proposal compile NAME     # the agent writes the flow, on the personal door
seeress run NAME                  # the flow, with no model
seeress progress                  # what was proposed, compiled and run
seeress proposal dismiss NAME
```

The search for what recurs stops when it holds more than 2,000 sets of sites that come
back together, counted as each set is held. A mine then refuses and says to mine fewer
hours, as `--hours 168` does. A proposal that was kept is shown by `show` without its
paths and steps, and says why. When nothing is recorded, the mine says so and names
`seeress capture-status`, which tells why.

A task inside one site shows its steps:

```text
erp-example-com-4c2b9e7a   proposed
  sites:  erp.example.com
  seen:   on 4 days, in 4 sittings; first 2026-11-26T09:14:02, last 2026-11-30T09:20:11; usually at hour 9
  steps:  1. click  /orders  td[name="qty-#"]  ×12  other tab
          2. click  /report  input[name="line-#"]  ×12  other tab
          3. input  /report  input[name="line-#"]  text  ×12
          4. paste  /report  input[name="line-#"]  text  ×12
          5. click  /report  button[data-testid="save"]
```

A step is a click, an input, a submit, a select, a copy, a cut or a paste on one page.
The same step twice in a row is one step, and a round of two to six steps done three
times or more in a row is one round, with how many times it came. `other tab` says the
step was done in another tab than the step before it, in most sittings. A digit in the
name or the place of an element is `#`, so one row of a grid matches any other. The steps
are shown in the report of `mine` and are not remembered with the proposal. A task is one
proposal by its first fifty steps, and when it goes on the report says so.

What a page chose is shown as data: the page and the name of an element, and the pages
of a proposal on sites. A character that is neither printable ASCII, a letter nor a
digit is shown as its escape.

Three limits. A grid drawn as one element, as a spreadsheet in the browser may be,
shows every click as one click on the grid; a copy and a paste in it are steps of their
own. That has not been tried on a real spreadsheet. The steps of a task past its
fiftieth are not shown. And a task that grows after its proposal was dismissed comes
back under a new name, as a sequence of sites that grows does.

A proposal is evidence until you write its goal in your own words, and nothing is compiled
from a model's sentence. What reaches a model about the record is a site, an hour,
counts and the kinds of the steps, and `mine` asks a model on the same machine only,
through no proxy and following no redirect.

### The capture

A record of what a person does in a page, to be read by the miner and by nothing else. It
is built and tested on browsers that Seeress starts. It ran beside the older logger for
three days, from 2026-11-26. Since 2026-12-03 an agent of the system starts it.

```bash
seeress watch-start                # the agent of the system that starts the capture
seeress watch-stop                 # stop that agent
python -m seeress.capture          # record until it is stopped (Ctrl-C)
seeress capture-status             # recording since when, or down or refused since when and why
seeress capture-review             # each day the capture holds, and each day the older logger holds
seeress capture-forget --before 2026-11-01 --yes   # delete every day before that one
```

With no address, `python -m seeress.capture` reads where Chrome publishes its own for this
user. Where the system does not let it and the settings name a port, it asks the browser
its address there instead, which a browser answers when it was started with remote
debugging as a flag. So Chrome's remote debugging has to be on, and a second
connection to it may raise Chrome's approval sheet. It takes an address as its argument;
`--home` names another home, and `--seconds N` stops it after N seconds. It exits 0 when
it was stopped as it ran, and when it was stopped while it waited behind another
capture, before it recorded anything; and 1 when it was down, refused, or had failed, at
the end. On stderr it says how many events it wrote, and why the last capture ended.

Only one capture records for a home. A second waits until the first has ended, and records
nothing until then. A capture started on code from before there was a lock holds none, and
`watch-start` refuses while one is running, whatever its report says: `failed` included,
since a capture that has failed goes on and tries again. Nothing is changed, and it says
which process to stop. Stop that capture first, then run `watch-start` again.

`seeress watch-start` rewrites the agent, which starts the capture after a reboot and
whenever it ends. It answers with what the capture says of itself, and not with "running"
because the file was loaded. When a step cannot be run at all, it says what is true where
it stopped: whether anything was changed, which file is in the agent's place, and what is
loaded at the next sign-in. Since the update of 2026-12-02, on one machine (macOS
27.2.1), a capture the system started is not allowed to read where Chrome publishes its
address, where one started from a terminal is. It is `refused` then, and `capture-status`
names the ways out: three, or two once the port of the settings has given nothing. The
first is to let the agent's Python in: System Settings, Privacy & Security, Full Disk
Access. Seen on 2026-12-04: a capture refused for sixteen minutes was connected without a
restart, the same process, and it recorded: 52 events by 12:58, 6 of them navigations.
The grant is broad: it lets any script that interpreter runs read the whole disk; the
capture itself reads nothing else there. The second is to start the capture from a
terminal, which needs no setting. The third asks nothing of the system, and is for a
browser started with remote debugging as a flag: `port` under `[capture]`, the port it
listens on (the first line of the file where it publishes its address). The capture asks
the browser there for its address, on this machine, through no proxy and following no
redirect. The whole ask is bounded: at most 4 KiB is read, the status line and the headers
counted, and it is given up after two seconds. A browser answers in 592 bytes, in a few
hundredths of a second (2026-12-03). What answers is used only when it is the address a
browser gives of itself, as Chrome gives it: `ws://127.0.0.1`, the port asked in decimal,
and `/devtools/browser/` with an identifier in Chrome's shape (lower-case hex digits,
8-4-4-4-12), and nothing more. Seen on 2026-12-03: a Chrome 158 that Seeress started gave
on its port the address its file holds, and the capture, run as a process that was refused
the file, recorded through it. Not every Chrome gives it: on 2026-12-04 a person's own
Chrome 158, which switches remote debugging on in its own settings, answered 404 with an
empty body on that path and on every other that was tried, and the port gave nothing.
Once the port of the settings has given nothing, `capture-status` leaves it out and names
the two ways that remain.

While both records exist, the mine reads both and `capture-review` shows both: a line for
each day of the older logger too, with its events by kind, so that the two can be compared
day by day before one replaces the other. The two count different things. A navigation
leaves a line in both. A day of reading only, going from tab to tab with no page changing,
shows lines in the older logger's record and none in the capture's: it writes one for each
look at a tab, and the capture none. What can be compared is whether, in the hours and on
the sites the older logger shows, the capture holds lines.

One line of the record, `~/.seeress/watch/activity-YYYYMMDD.jsonl`, holds the site, the
path with no query and no fragment, the kind (`click`, `input`, `submit`, `select`,
`copy`, `cut`, `paste` or `navigate`), the tab and the second, and what was done, and
never what a field held:

- the element's tag;
- how the element is named on its page: the first of a `data-testid`, an `id` that has no
  digit in it, and a `name`. Digits become `#`. A value is cut at 200 characters, and never
  inside one. An element that none of the three names is told apart by its place in the
  page. No attribute that holds prose names an element: not `alt`, not `placeholder`, not
  `aria-label`;
- for an input, a copy, a cut or a paste, the kind of the field. A password, a one-time
  code and a card are named by their kind, and what was typed, copied, cut or pasted is
  never read;
- for a navigation, no element: the site, the path, the tab and the second only.

A page chooses the address of its tab and the name of its element, so both are bounded: a
path is cut at 2,048 characters, a tag at 100, and a site of more than 253 makes no event.
Whether the capture is recording is said in `~/.seeress/watch/capture-status.json`, which
the capture replaces whole and only it writes. A report whose process is gone, or whose
number another process has taken since, says that the capture is not running, with what it
last said. The files of the record are for the user alone, and its folder is made so: when
it is missing, and when it is there and open, as the older logger had left it.

What it does not do:

- Record outside the schedule in the settings, or past the cap: no tab may put 200 events
  in the record in one minute.
- Record in a private window, in a frame inside a page.
- Attach to a browser that carries the marker of Seeress's own. The marker is a cookie,
  told by its name and its site together: a page may name a cookie of its own as the marker
  is named, and that is no marker.
- Take what a script in the page did for a person's, with three named below.
- Record which tab is in front. A line is written for a click, an input, a submit, a
  select, a copy, a cut or a paste inside a page, and one for each page a tab goes to:
  the site and the path, with no query and no fragment. The older logger also writes a
  `focus` line for each look at a tab: that kind is in the event's schema for its record,
  which the mine and the review read while both records exist.
- Move or delete any file of the old logger. `capture-review` reads its files to count
  them by day, and the mine reads them while both records exist. Only `activity-*.jsonl`
  is the capture's, and only its files are deleted.

## Development

```bash
uv sync --frozen
uv run pytest                               # unit and contract tests: no browser, no network
uv run pytest -m e2e                        # a headless browser on a throwaway profile
                                            # six of them run the browser tool: see below
uv run python tools/egress_check.py         # what Seeress contacts, through its three doors
uv run ruff check && uv run ruff format --check
uv run mypy && uv run lint-imports
```

Six of the 77 browser tests run the browser tool, and its library asks `127.0.0.1:9222`,
then `:9223`, for a browser's version before it reads the address Seeress gave it. On a
machine where your Chrome has remote debugging on, your Chrome is asked for it (see the
known limits). Measured on 2026-12-03, each test alone under the recording hook: the
other 70 ask nothing there. The one added since asks only a port of a server the test
starts. The six are the three in `tests/e2e/test_bodies.py` that
call `bodies.ensure`, one in `tests/e2e/test_capture.py` and two in `tests/e2e/test_route.py`.

Four rules, each learned the hard way:

- **A unit test cannot start a process or open a socket.** `tests/conftest.py` refuses
  `subprocess.Popen`, `os.system` and a socket's `connect` and `connect_ex`, unless the
  test is marked `e2e`, or `git` for a test that may start git and nothing else. It is a
  guard against accidents, not a sandbox: `os.posix_spawn`, `pty.spawn`, `os.spawnv` and
  a socket's `bind` and `listen` pass under it. `tests/unit/test_the_guard.py` holds each
  refusal. Before that guard existed, a unit test patched the wrong function: the real
  browser tool ran, and the library's daemon attached to the user's Chrome (2026-11-24).
- **Never run the browser tool without an explicit browser address.** Given none, the
  library looks for a Chrome on this machine and drives it. On 2026-11-24 that attached a
  daemon to the user's own Chrome; a minute later remote debugging was switched off in that
  Chrome, and the activity logger fell silent.
- **Never delete or rebuild `.venv` in place while the activity logger runs.** The logger
  starts from it. Build beside it, then swap.
- **No test reaches the real home.** `tests/conftest.py` points `HOME`, `SEERESS_HOME` and
  `Path.home()` at a throwaway home for every test, the ones on a real browser included,
  and binds again the two paths that `seeress.watcher` fixes when it is imported. It
  gives the browser tool's library a home of its own before any test is imported. A module
  that fixed a path some other way at import would stand outside it: here too, a guard
  against accidents. On 2026-11-25 a test was found rewriting the LaunchAgent file of the
  activity logger on every run of the suite.

Every test has a limit of time, from the same file: 30 seconds, and 120 on a real browser.
A test still running after it fails, says which it is, and no test after it is started.
Before, a test that waited for something that never came was still running when the
runner was stopped, and nothing said which test it was: six rules of the capture, each
broken alone, did so. The jobs of CI have a limit too, half an hour each: a run that a
broken rule has left without the interpreter's lock cannot fail from inside.

### Publishing

The public repository holds the code. The planning and decision documents behind it are
kept out of it, so the complete record's own history is not for publication, and a plain
`git push` from it is refused by a hook. The tool below carries each new commit over
without the documents. A commit message is published as written.

```bash
uv run python tools/publish_public.py        # say what would be published
uv run python tools/publish_public.py --push
```

## Practical notes (learned building it)

- **First LLM call after idle ≈ 2–3 min** (19GB model cold-loads from
  ExternalSSD). Keep-alive keeps it warm ~5 min between steps.
- **Reboot before long sessions while swap is full** (`sysctl vm.swapusage` —
  macOS never shrinks swap; see the blackout runbook).
- **Real-Chrome attach (personal door), solved 2026-11-20:** tick "Allow remote
  debugging" once at `chrome://inspect/#remote-debugging`. Chrome 158 then hides
  auto-discovery and shows an approval sheet the browser-use `mac-approve` flow cannot
  pass, but it publishes its live WebSocket address in
  `~/Library/Application Support/Google/Chrome/DevToolsActivePort`. Seeress reads that
  file on every call and passes the address to the browser tool.
- **Helpers:** the prompt is generated from `seeress/browser_api.py`, which a contract
  test keeps equal to the library's own list and real signatures. The model is offered 17
  helpers plus `json`, `time` and `math`. Withheld from it, each with a reason: raw `cdp`,
  `capture_screenshot`, `upload_file`, `http_get`, the recording helpers, and the
  library's update and cloud-browser functions.
- **Telemetry is forced off in code**, together with both of the library's update checks,
  in the environment of every child process (`seeress/env.py`). It is never left to a
  command run by hand.
- After navigation, always `wait_for_load()` before reading (baked into the agent's
  system prompt).

## Known limits

- **Model-written code still runs with your privileges**, in a fresh process. It now gets
  an allow-listed environment and may use only the listed helpers and plain builtins.
  That is hardening, not a sandbox. Company mode will not run model-written code at all.
- **The browser tool looks for a local browser when it starts its daemon.** It asks
  `127.0.0.1:9222`, then `:9223`, for a browser's version before it reads the address Seeress
  gave it. If your Chrome has remote debugging on, it is asked. It is a read of a version
  string on this machine; the answer only decides whether a cloud browser would be offered,
  and Seeress never allows one. The egress check reports it under every door.
- **The client door's route is a default, not a decision.** A company that lists no sites
  has a browser with no route at all.
- **A browser body's own storage** (cookies, history) **and the activity record** are plain
  files, protected by the OS account and disk encryption, not yet by a vault. The capture
  writes its files for the user alone and makes the folder of the record so. The older
  logger's own files, the Seeress home itself and the folders of the browsers Seeress
  starts are made as every process makes them.
- **In attach mode the capture cannot tell the agent's tabs from yours.** Every run of the
  browser tool is noted, and those minutes are left out of the mine.
- **A port in the settings is trusted.** Where the capture asks the browser its address on
  that port, any browser of this machine listening there is taken for the person's own.
  The answer is used only when it is a browser's address of this machine on that port, so
  nothing else is connected to.
- **A page's own script can still make a submit or an input the browser marks as trusted**
  (`requestSubmit()`, and `execCommand('insertText')` on a focused field), and a script at
  the very top of a document can stop events before the capture hears any. The first two
  are recorded as a person's; of the third nothing is heard.
- **A page's own script can send its tab to another page**, by setting `location`, by
  `history.pushState` for another path, or by a redirect. The capture does not ask what
  started a navigation, and writes a line as for any page a tab goes to: the site and the
  path. The line says a tab went to a page and not who sent it, so a page can put a path
  of its own choosing in the record, as a link of its own can. A change of only the query
  or the fragment leaves no line.
- **Nothing bounds the size of one message from the browser.** A page that logs one very
  large line to its console makes the capture hold it in memory.
- **Attach mode is for personal and consultant use.** Chrome and Edge have an administrator
  policy that switches remote debugging off, and an open debugging port lets any local
  program drive a signed-in session. Company deployments need a browser driven from inside
  the app, with no port exposed.
- **The library is pinned at `browser-use` 1.0.6.** Version 1.0.8 is current on PyPI.
  Every control here was written against 1.0.6's source; an upgrade means reading it again.

## Roadmap

1. Foundations and security fixes
2. Capture and miner
3. Core restructure, routing by data class, encrypted vault
4. Electron shell
5. Enterprise readiness (Microsoft 365 connectors, Intune, marketplace)

The plans behind this, and the decisions under them, are not published.

## Layout

    seeress/cli.py          the command line; no logic of its own
    seeress/flows.py        create, list, run, schedule flows; compile a proposal
    seeress/agent.py        the loop: model ⇄ python ⇄ browser
    seeress/bodies.py       the browsers behind the two doors, and the marker between them
    seeress/mine.py          the work of `mine`: the record read, mined and reported
    seeress/brain.py        OpenAI-compatible chat client (stdlib only); endpoint choice
    seeress/browser_api.py  the helper table, the generated prompt, the name allow-list
    seeress/runner.py       runs one step of the browser tool and reports what came back
    seeress/env.py          the environment every child process gets
    seeress/egress.py       judges the record of what Seeress's processes contacted
    seeress/egress_hook.py  writes that record; installed only by the egress check
    seeress/config.py       profiles, settings file, domain matching
    seeress/miner.py        finds what repeats in the record: sittings, sequences of sites, gaps
    seeress/proposals.py    the flow and the proposal: what is suggested, what is compiled
    seeress/capture.py      the capture: its listener, the record it keeps, and the logger
    seeress/log.py         how Seeress speaks: one handler for the terminal, set once a process
    seeress/activity.py     reads the record into events; writes the capture's events and two notes
    seeress/errors.py       typed errors; each one exits 1
    seeress/watcher.py      the agent that starts the capture; the older logger and analysis
    contracts/              schemas of what crosses a boundary
    tools/egress_check.py   what Seeress contacts, through its three doors
    tools/publish_public.py carries the code over to the public repository
    tests/unit, tests/contract, tests/e2e
    bin/seeress-personal / bin/seeress-client   the two doors

## The older logger (a spike)

    ./bin/seeress-client watch-analyze          # mine: time/domain, repeated sequences + local-brain flow proposals
    ./bin/seeress-client watch-analyze --hours 24 --no-llm

Records tab events (CDP WebSocket) + focus stream (AppleScript) to
`~/.seeress/watch/spike-*.jsonl` — everything local, nothing leaves the machine.
It records only while Chrome's remote debugging is on. Each line holds the tab's address in
full and the page's title: Seeress reads only the site, the path and the second from it.
`watch-start` started it until 2026-12-03, and starts the capture since. Its loop is still
in `seeress/watcher.py`, and nothing starts it: `python -m seeress.watcher` starts the
capture. Its files stay where they are, and the mine and the review read them.
