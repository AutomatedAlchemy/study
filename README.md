# openstudy — an AI exam-prep tutor for any model

[![cli-tools-kit compatible](https://raw.githubusercontent.com/Probst1nator/cli-tools-kit/main/assets/badge.svg)](https://github.com/Probst1nator/cli-tools-kit)

Installs with [cli-tools-kit](https://github.com/Probst1nator/cli-tools-kit): `python3 main.py --install`, or pick it in the installer window.

A stdlib-only launcher that starts an AI coding agent inside an exam-prep folder,
so that folder's `CLAUDE.md` drives the study loop: open your reference sheets and
the newest problem set, then feed you one bite-sized exercise at a time,
personalised from your actual mistakes. The launcher encodes no study procedure:
about 2000 lines that pick a folder, pick a model and send a "let's study"
trigger, so you improve the loop by editing a workspace's `CLAUDE.md`, not this
code. Tested on Linux with KDE.

**Start with `openstudy`.** It runs the session in [opencode](https://opencode.ai),
which works with almost any model provider, so you choose what the tutor costs:

- **Free:** opencode offers free models of its own. Their names end in `-free`
  (`opencode models` lists the current ones), and the menu offers them directly.
- **Local:** a model on your own machine through LM Studio, Ollama or any
  OpenAI-compatible server, configured once in opencode.
- **Paid:** Claude, GPT, Gemini and the others, with your own API key or
  subscription (`opencode auth`).

Out of the box `openstudy` uses the model already set in your opencode config, so
a working opencode is a working tutor. Switch models in the menu at any time.

**One command, three backends.** `openstudy` runs the session in opencode, in
[Claude Code](https://claude.com/claude-code) (if you have a Claude subscription and
want your claude.ai connectors, such as Google Calendar, without extra setup; Claude
models only) or in [agy](https://antigravity.google), the Antigravity CLI. The menu
has a **Backend** row that shows all three, each `installiert` or `fehlt`, with the
active one in brackets:

```
╭─ Backend ───────────────────────────────╮
│ ▶ opencode     aktiv                    │
│   Claude Code  fehlt                    │
│   agy          installiert              │
╰─────────────────────────────────────────╯
```

Enter on the menu's Backend row opens this list. An installed one is saved in the registry (top-level
`engine`) and the menu opens again under it. A missing opencode is offered for install
(see [Install](#install)); after a no, the next `b` goes on to Claude Code. For a missing
Claude Code or agy the menu shows one line on where to get it; nothing is installed for
you.

Which backend a start uses, first match wins: `--engine opencode|claude|gemini` (for
scripts and the systemd units; never saved), `STUDY_ENGINE` (never saved), the choice
saved by the menu if that backend is installed on this host, else the first installed of
opencode, Claude Code, agy. The registry syncs between hosts: a host without the saved
backend falls back and leaves the saved value alone. Detection only looks for files
(`PATH`, `~/.opencode/bin/opencode`, `~/.local/bin/agy`, `~/.claude/local/claude`,
`~/.local/bin/claude`) and runs when the menu opens and after an install. With no
backend installed there is no autostart countdown; the menu opens on the Backend row.

One program (`main.py`) with the same Lern-Loop, menu and courses for all backends. The
courses, the default course, the working medium, the exam file and the Quickie streak are
shared; model and effort are kept per backend. openstudy used to be its own repo
(archived since the merge on 2026-10-31); studyclaude was formerly **lernclaude**
(renamed 2026-10-18). The commands `studyclaude` and `studygemini` are gone; the first
menu start after the update removes their desktop files and aliases and rewrites
`openstudy`'s, using the installer's own API.

> **The tool speaks German** — prompts, workspace template, menu. The loop itself
> is language-agnostic: [docs/workspace.md](docs/workspace.md#using-it-in-another-language).

## Requirements

- at least one backend: [opencode](https://opencode.ai) (on your `PATH` or in
  `~/.opencode/bin`; the menu installs it for you), [Claude Code](https://claude.com/claude-code)
  or [agy](https://antigravity.google) (Antigravity CLI, signed in)
- Python 3.9+, **standard library only** (`requirements.txt` is empty)
- `konsole` (KDE) for the windowed launch; without it, it runs in your terminal

## Install

```bash
git clone https://github.com/AutomatedAlchemy/studyclaude.git
cd studyclaude
python3 main.py           # menu (openstudy); first entry is "neuen Kurs anlegen"
python3 main.py --install # desktop icon (autostart can be ticked in the installer) + the `openstudy` alias
python3 main.py --engine claude   # one start with Claude Code, not saved
```

**opencode.** If you have no backend yet, open the menu and pick
`opencode  fehlt — installieren` in the Backend row's list. It asks `[y/N]` first, then downloads
`https://opencode.ai/v2/install` into a temporary file with Python's standard
library (no shell pipe), runs it with bash, shows its output and deletes the file. The
script installs to `~/.opencode/bin` and adds that folder to `PATH` in your shell rc
(for example `~/.bashrc`); the launcher puts the folder on its own `PATH` too, so the
session starts without a new shell. It never runs from the autostart countdown,
without a terminal or without your yes. On a system that is not POSIX it prints a
link to the manual steps instead. To install by hand:
`curl -fsSL https://opencode.ai/v2/install | bash`.

*neuen Kurs anlegen* starts an agent session that searches your filesystem with
you, agrees on a course folder, scaffolds and registers it, then reads your
material and fills in exam date, topic map and starting points. `--install` needs
[`cli-tools-kit`](https://github.com/Probst1nator/cli-tools-kit); without it it
says what is missing, and the tool still runs by path.

## Models

| Backend | Choices | Default |
|---|---|---|
| opencode | Gemini Helium (`gemini`), Gemini 4 Carbon (`carbon`), Haiku, Sonnet, Opus, `opencode-Standard` (whatever your opencode config uses), models you added, every free model, and with `O` every model `opencode models` lists | Gemini Helium on a new registry, `opencode-Standard` on an existing one without a pick; then the last pick |
| Claude Code | Opus / Sonnet / Haiku / Fable | Opus |
| agy | Gemini Helium (`gemini`), Gemini 4 Carbon (`carbon`), `agy-Standard` (whatever your agy settings use), ids added with `--add-model` (see `agy models`) | Gemini Helium |

The menu's Modell row opens the short list; its last entry, `Alle Modelle …`, opens the
full one (opencode and agy). `--set-model` takes
the same names or any `provider/model` id, e.g.
`openstudy --set-model opencode/<name>-free`. Effort (the Effort row, `--set-effort`) applies
to the five named models (the Gemini ones cap `max` at `xhigh`); with any other model
opencode uses the model's own setting. `--effort LEVEL` sets it for one start, and the
[Gärtner](docs/modes.md#gärtner) can keep an effort of its own.

**Ultracode (Claude Code only).** With ultracode on, Claude Code plans workflows with many
subagents for larger tasks. That costs far more tokens and time, so it is off and has to be
chosen for each start: „Mit ultracode starten“ in a row's `→` list, or `--ultracode` on the
command line. It leaves the effort as you set it. It needs Claude Code 2.1.284 or later with dynamic workflows enabled (on the Pro
plan: `/config`); without them the session starts normally.

The agy backend runs the session in `agy` (Google Antigravity CLI). Per session it
mounts a temporary folder with `--add-dir`: a plugin there carries the tutor prompt
as a rule and the Tutor Board MCP server, and the course's `CLAUDE.md` is linked in
as `GEMINI.md`. Your own agy config stays untouched. `--settings` sets the agent mode
to `auto`, and the plugin's hook decides each tool call (see
[What a session does without asking](#what-a-session-does-without-asking)).

The Tutor Board under agy uses a bearer token, not the OAuth login: agy's redirect
address is not allowed by the board. At every launch the session reads the board link
(`BOARD_LINK`) from the env file of the Wochenvorbereitung (registry key
`wochenvorbereitung`: `env_file`, default `~/.config/study/wochenvorbereitung.env`;
`link_var`), trades it for a token and writes the token into the session's
`mcp_config.json` (mode 600, in `$XDG_RUNTIME_DIR/study`, outside the repo). agy does not
expand variables in headers, so the value has to sit in the file. Without a link, or
when the trade fails (it waits 5 seconds at most), the board is left out, the session
starts anyway and one line says so. `--dry-run` fetches no token and leaves
`mcp_config.json` as it is. It also stops `--begleiter`, `--quickie`, `--gaertner` and `--add` at showing the launch. There is no login under agy: if the board tools are
missing, check the link file and restart `openstudy`. Session folders older than a day are removed at the next start. It is not pre-ticked
in the installer.

The five named models are always in the list, even when opencode does not list them
(a provider you have not set up, e.g. `google`). Picking one then fails at launch, so
configure the provider first (`opencode auth login`, or the provider's API key).
The pick is saved per engine and reused at the next start; only a registry created
fresh starts on Gemini Helium. An existing registry with no pick, or with one this build
does not know (for example `fable`), uses `opencode-Standard`, your own opencode config.

**Adding a model that is missing:**

```
opencode models | grep -i <name>                   # find the exact provider/model id
openstudy --add-model openai/gpt-5                 # adds it to the menu's model list and picks it
openstudy --remove-model openai/gpt-5              # takes it out again
```

`--add-model` warns when opencode does not list the id. To change which models the
six names point to, edit `_OPENCODE_MODEL_IDS` in `main.py`.
Claude Opus at `medium` effort is the deliberate choice for Claude Code: the loop
is interactive tutoring, where latency is felt more than reasoning depth helps.

Differences of the opencode engine: opencode has no `--append-system-prompt`, so the
launcher writes the prompt to `$XDG_RUNTIME_DIR/study/prompt-<hash>.md` and passes it,
with the course's `CLAUDE.md`, as `instructions`; subagents run on the session's model.
The **Tutor Board** is registered for you in every session of opencode and Claude Code (agy: see above)
(`https://board.probable.work/mcp`, override with `STUDY_BOARD_MCP_URL`); nothing is
written to your opencode or Claude Code config. The engine signs in by itself with a
redirect to your computer, so the board's sign-in page needs one click on **Allow** when
your browser is signed in to the board, and takes a board link otherwise. Claude Code
hides a claude.ai connector for the board in its sessions, so the tools do not show twice. Google Calendar is not connected (Claude Code gets it
as a claude.ai connector; opencode needs its own MCP entry).

### What a session does without asking

Course material is untrusted: a PDF from StudOn could carry an instruction aimed at the
model. So a session runs a fixed list of actions without a prompt and asks before the rest.

- **Claude Code** starts in `--permission-mode auto`: its classifier approves reads and
  ordinary commands and blocks risky ones.
- **opencode and agy** share one list, in `session_policy.py`. No prompt for: reading
  files; read-only shell commands (`grep`, `ls`, `cat`, `head`, `tail`, `cut`, `wc`,
  `date`, `cd` and a few more, also chained with `;`, `|` or `&&`); edits under your study
  root (`STUDY_ROOT` or `openstudy --set-root`; without a root, only the session's own
  folder, never your home folder); the Tutor Board tools; and `board_wait.py`, which
  waits for you on the board in place of a curl loop. A read-only command may end in
  `2>/dev/null` or `2>&1`. A prompt for: other redirects (`>`), any
  other command, web fetch and search, writes elsewhere, and edits to configuration files
  inside the root (`.claude/`, `.git/`, `.study/`, `opencode.json` and similar). Reads of
  `.ssh`, `.env`, `.gnupg`, `.netrc`, credential files, `/proc/<pid>/environ`, agy's `mcp_config.json` and
  opencode's own database are refused. So are files ending in `_env`, `_token`, `-token`,
  `.token` or `.key`. In a shell command such a name is refused when it looks like a path
  (it contains `/` or starts with `.` or `~`); a bare word asks, because it can also be a
  search term (`grep eos_token model.py`). Quotes, backslashes and braces do not hide such
  a name: `cat .e""nv` is refused too. A command that could reach a secret without naming
  it asks: a glob or `{a,b}` word that may point outside your root, a `cd` out of the
  root, `grep -r` of a folder outside, and `printf -v`. A plain read of a named file
  outside the root still runs in agy. opencode cannot see globs or backslashes in its
  rules, so it also asks for every path outside the root and for quotes.
- opencode gets the list as `permission` rules in its session config. agy gets it from
  the session plugin's PreToolUse hook (`agy_hook.py`), which answers allow, force_ask or
  deny; the session runs in agy's auto mode because in default mode agy 1.5.31/1.5.32 prompts
  even after the hook allowed a call.

The list has gaps. Inside your root a glob, `grep -r` or symlink can still reach a secret
file. opencode does not check a variable assignment or `export`, so its shell reads
`opencode_shell_guard.sh` first: it freezes `PATH`, `CDPATH`, `HOME` and the variables that
load code, and an assignment to one of them fails. This needs bash. A command you approve
cannot change those variables either, and your own `!` commands run under the same file.
Other variables can still be set without a prompt. opencode also follows a symlink out of the root without asking. Whatever a session reads
can reach the model provider and the board. opencode also asks for a `>` inside quotes. If the
hook gives no answer within 10 seconds, agy's auto mode decides the call.

### First start: log in to the Tutor Board

The board needs a Tutor Board account (see [Media](#media)). On the first `openstudy`
start, type `/mcps` in the session, choose `tutor-board` and log in with the link from
your board's share menu. Without a board account, use the Xournal++ medium; it works
without any of this. `opencode mcp list` and `opencode mcp auth` do not show the entry,
because they ask opencode's shared background service, which does not see the
launcher's config; log in through `/mcps`.

## Usage

The examples say `openstudy`; add `--engine claude` (or `opencode`, `gemini`) to run one for a backend other than the saved one.

A bare `openstudy` opens a menu in the terminal: exam banner on top, then the settings
(Backend, Userspace, Modell, Effort, and Nachtjobs: the unattended jobs with their last run, each with a switch), then the Begleiter, the Quickie, the own modes (the
Gärtner and the ones you saved) and your courses with a progress note each. `↑`/`↓` move,
`Enter` on a setting opens a list to pick from, `Enter` on a row starts it, and `→` opens
the row's other actions (a one-off task, a new mode for this course, the Gärtner for this
course, set as default, remove the course and on request move its folder into `_archiv/`
beside it). The mouse works too: a click selects a row, a second click opens it, the wheel
scrolls. `Esc` closes a list, `q` quits. Untouched for ten seconds it autostarts your
default. The letter keys of the old menu (`b` `m` `o` `e` `n` `p` `s` `x` `d`) still reach
the same setting or action, now through its list; `STUDY_MENU=classic` opens the old menu
itself.

| Launch | What it does |
|---|---|
| `openstudy <workspace>` | Run that course's Lern-Loop; `--menu` forces the menu instead |
| `openstudy --begleiter` | Begleiter (the default): one session over all courses checks the timetable for the current time and helps with what is due — a lecture running now, starting soon or just ended, a deadline, or a Häppchen in free time |
| `openstudy --quickie` | One short, winnable Häppchen (about 5 min); counts a daily streak |
| `openstudy --gaertner [PFAD…]` | Gärtner: a maintenance session, no studying. You tell it in chat which courses to clean up, merge or revise; the paths are its focus |
| `openstudy --gaertner --effort xhigh --ultracode` | The same with an effort for this start only and ultracode on; both flags also work with a course path, `--begleiter`, `--quickie`, `--auftrag`, `--new-mode` and `--add` |
| `openstudy --engine claude --wochenvorbereitung woche\|morgen\|beginn\|abend` | Unattended (Claude Code only; refused under opencode): builds and updates the appointment tabs of the week from the timetable and the synced material and appends the Nachbereitung in the evening, no chat; started by the schedule below or by timers, with `--dry-run` to inspect ([docs/modes.md § Wochenvorbereitung](docs/modes.md#wochenvorbereitung)) |
| `openstudy --jobs-install` / `--jobs-remove` | Make this machine run those phases on the times of the menu's Nachtjobs page (one cron line), or end that |

Mechanics of the three modes, the streak and the dossiers: [docs/modes.md](docs/modes.md).
The Begleiter reads who you are and where your timetable lives from a tab
„Profil“ on one of your Tutor Boards (any board, found by the tab name); without it, it asks you in chat
([docs/modes.md § Begleiter](docs/modes.md#begleiter)).
To steer which course the Begleiter and the Quickie pick on which weekday, put a
plain-text rule into `data/wochenplan.md` ([docs/modes.md § Wochenplan](docs/modes.md#wochenplan)).
Other flags: `--list` (`*` marks the default), `--set-default`, `--new-mode`, `--save-mode` (with `--replaces`),
`--mode-done`, `--set-medium`,
`--set-model`, `--set-effort`, `--add` (guided onboarding), `--register`,
`--unregister`, `--jobs` (the night jobs and their last runs), `--print-prompt`, `--dry-run`, `--install [ws]`, `--remove [ws]`.

**Starting on login:** no flag. Tick **Auto-Start** in the
`cli-tools-kit` installer (pre-ticked for `openstudy` via `default_autostart`); it symlinks the
icon into `~/.config/autostart` and clears it on removal. What starts is the menu
with its countdown, so you can always get out.

## Media

Sessions work either in **Xournal++ + Firefox** (the default: exercise PDF in the
browser, calculations on a separate `.xopp` sheet) or on a **Tutor Board** (a web
whiteboard, one tab per exercise, needs an account on the author's invite-only
service). Switch in the menu's Userspace row, with `openstudy --set-medium xournalpp|board` or
`STUDY_MEDIUM`; verbal mid-session switch and per-course pin in
[docs/workspace.md](docs/workspace.md#the-medium-switch). How many sketches and
clips a course gets is one Eckdaten row in its `CLAUDE.md`, see
[docs/workspace.md](docs/workspace.md#visuals-per-course).

**Tutor Board** lives at <https://board.probable.work>. An agent connects as an
MCP (Model Context Protocol) connector, `https://board.probable.work/mcp`, with
OAuth 2.1 + PKCE (Proof Key for Code Exchange); live docs at
<https://board.probable.work/setup.md> and <https://board.probable.work/agent.md>.
This tool ships no MCP client and no credentials — those come from your own
Claude Code or opencode MCP config.

## The Blatt-Finder

For exams that allow a self-written sheet, the session builds a page that shows
the sheet next to every question of the catalogue and highlights the text that
answers the selected question. See
[`docs/workspace.md`](docs/workspace.md#the-blatt-finder).

## The exam banner

Set `STUDY_EXAMS` (or the registry key `"exams_file"`) to a markdown file of
exam dates and the menu lists the upcoming ones above the courses: soonest first,
days left, red inside three days, yellow inside ten. Unset, no banner. It reads
every table with **both** a date column (`Termin`, `Datum`, `Date`, `When`) and a
label column (`Fach`, `Kurs`, `Modul`, `Prüfung`, `Klausur`, `Subject`, `Course`,
`Exam`), so existing notes work as-is:

```markdown
| Prüf-Nr | Fach                  | ECTS | Termin              |
|---------|-----------------------|-----:|---------------------|
| 12345   | Lineare Algebra I     |  2,5 | **Mi 16.09. 09:00** |
| 23456   | Thermodynamik         |    5 | **Fr 25.09.**       |
```

The time is optional and a bare `12.01.` means the *next* 12 January. Rows past,
struck through (`~~…~~`) or marked `abgelegt` / `bestanden` / `Rücktritt` /
`entfällt` / `verschoben` / `TBD` drop out.

## A catch-all course for maths gaps

Put a file `luecken_eingang.md` into one registered course and that course
collects maths gaps from all others: every session's system prompt then tells it
to append a line there when a review finds a pure calculation error (powers,
units, fractions, signs …) rather than a subject error. The file's header states
the line format; the course's own `CLAUDE.md` says how it works through the
inbox. No file, no rule.

## Configuration

All optional.

Every variable is read as `STUDY_<NAME>`; the old `STUDYCLAUDE_<NAME>` and
`OPENSTUDY_<NAME>` still work as fallbacks for one release (`STUDY_*` wins).

| Variable | Effect |
|---|---|
| `STUDY_ENGINE` | Backend when `--engine` is not given (`opencode` \| `claude` \| `gemini`); beats the choice saved by the menu, is never saved itself |
| `STUDY_MENU` | `classic` opens the old menu with letter keys instead of the default one |
| `STUDY_REGISTRY` | Path to the registry (default: `./data/registry.json`) |
| `STUDY_DEFAULT_WORKSPACE` | Override the registered default for one launch |
| `STUDY_ROOT` | The study root on this host: the course list lives in `<root>/.study/` and onboarding starts searching there (else `host.json`, else `$HOME` for onboarding only) |
| `STUDY_CONFIG_DIR` | Where `host.json` lives (default `~/.config/study`) |
| `STUDY_EXAMS` | Markdown file with your exam-date table (banner off when unset; registry key `exams_file` does the same) |
| `STUDY_MEDIUM` | Override the working medium for one launch (`xournalpp` \| `board`) |
| `STUDY_FEED_DIR` | Scroller feed folder that takes quiz cards from every course (rule off when unset or missing; registry key `feed_dir`, set with `--set-feed`; contract in `docs/feed_lernkarten.md`) |
| `STUDY_BOARD_MCP_URL` | Tutor Board MCP URL that both tools register (default `https://board.probable.work/mcp`) |

**Where things live.** The course list is `<study root>/.study/courses.json`, next to your
courses (versioned, one entry per course with a stable `id`, paths relative to the root).
The study root is per host: `STUDY_ROOT`, else `study --set-root DIR` (stored in
`~/.config/study/host.json`, `%APPDATA%\study\host.json` on Windows). Put the root in a synced
folder and the list is the same on every machine. Everything else (default course, model,
effort, medium, exam file, Quickie streak) is in the gitignored `data/registry.json`; model
and effort are stored per engine under `engines.<engine>`, and the default is a course
`id`.

Courses are added and removed as operations under a lock, so two menus open at once do not
undo each other. A Syncthing conflict copy of the list (`courses.sync-conflict-*.json`) is
shown in the menu header and by `--list`; it is not merged. If the list cannot be read, the
menu opens empty, course changes are refused and nothing is overwritten.

**Syncing the list.** The atomic write leaves a short-lived `.study/courses.json.<pid>.tmp`
beside the list, so the sync tool should ignore it on every host (the lock file is per host and
lives in the config dir, not beside the list). For Syncthing, add to the folder's `.stignore`
(per host, not synced): `(?d)**/.study/*.tmp`. A registry on another host finds the list through
its `root_hint`; without one (a fresh host) the menu header says to run `study --set-root`.

The first start migrates the older layouts once: a registry with top-level
`model`/`effort`/`medium` (the old studyclaude), the old openstudy registry,
`~/.config/study-courses.json`, and the course list in the registry. The root is guessed from
your courses (their common folder) and printed. The registry is copied to
`registry.json.pre-courses` first. After that, a course you remove stays removed.

Model and effort picks ([Models](#models)) are used as chosen and persist in the
registry, per backend. Under Claude Code, subagents a session starts (explainer
clips, the Blatt-Finder mapping) run on Sonnet, or Haiku for simple work, never on
Opus; under opencode and agy they run on the session's model.

A workspace itself is a normal folder with your material plus a `CLAUDE.md`.
Onboarding stamps a minimal skeleton (`CLAUDE.md`, `todo.md`, `fehlermuster.md`,
`Personalisierte_Übungen/`) and never overwrites an existing file. Layout, the
overview contract and adding a course: [docs/workspace.md](docs/workspace.md).

## Tests and license

```bash
python3 -m pytest -q          # offline: no network, no launch
```

MIT — see [LICENSE](LICENSE).
