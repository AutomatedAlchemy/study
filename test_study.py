"""Offline tests for study (studyclaude + openstudy) — no konsole/claude/opencode launch, no network.

Every test asserts a behaviour that would break something real: the registry
state machine, the CLI routing, the launch argv, the parsers that read foreign
files, and the SSoT boundary. Wording of prompts is deliberately not pinned.

Loads main.py under a unique module name (repo runs pytest in prepend-import
mode with no __init__.py, so a bare `import main` would collide with siblings).
"""
import curses
import datetime
import io
import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
MAIN = HERE / "main.py"
TEMPLATE = (HERE / "templates" / "LERNLOOP_TEMPLATE.md").read_text(encoding="utf-8")


def _load():
    spec = importlib.util.spec_from_file_location("study_main", MAIN)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


m = _load()
_REAL_MIGRATE_SHORTCUTS = m._migrate_shortcuts
_REAL_POPEN = subprocess.Popen


@pytest.fixture(autouse=True)
def spawns(monkeypatch, tmp_path):
    """No test may open a real konsole or exec a real claude. execvpe is
    recorded (tests inspect the argv); a Popen fails the test unless it opted
    in with ``spawns["allow_popen"] = True``. Also isolates the registry."""
    rec = {"exec": [], "popen": [], "cwd": None}
    monkeypatch.setenv("STUDY_REGISTRY", str(tmp_path / "registry.json"))
    monkeypatch.setattr(m, "ENGINE", "claude")
    monkeypatch.setattr(m, "_CLI_ENGINE", None)
    monkeypatch.setattr(m, "_START_EFFORT", None)
    monkeypatch.setattr(m, "_START_ULTRACODE", False)
    monkeypatch.setattr(m, "_detect_backends", lambda: {"opencode": True, "claude": True, "gemini": True})
    monkeypatch.setattr(m, "_migrate_shortcuts", lambda: None)     # never touches the real shortcuts
    monkeypatch.setattr(m, "_WARNED", set())
    monkeypatch.setenv("STUDY_ROOT", str(tmp_path))
    monkeypatch.setenv("STUDY_CONFIG_DIR", str(tmp_path / "cfg"))
    for prefix in ("STUDYCLAUDE_", "OPENSTUDY_"):
        monkeypatch.delenv(prefix + "ROOT", raising=False)
    monkeypatch.delenv("STUDY_ENGINE", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.delenv("STUDY_DEFAULT_WORKSPACE", raising=False)
    monkeypatch.delenv("STUDY_MEDIUM", raising=False)
    monkeypatch.delenv("STUDY_EXAMS", raising=False)
    for prefix in m._ENV_PREFIXES:                          # a host's real feed must not leak in
        monkeypatch.delenv(prefix + "FEED_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_TIER_OVERRIDE", "max")
    monkeypatch.setattr(m.os, "chdir", lambda d: rec.update(cwd=d))
    monkeypatch.setattr(m.os, "execvpe", lambda prog, argv, env: rec["exec"].append(argv))
    monkeypatch.setattr(m.subprocess, "Popen", lambda cmd, **k: rec["popen"].append(cmd))
    yield rec
    assert not rec["popen"] or rec.get("allow_popen"), f"real spawn attempted: {rec['popen']}"


def _courses(tmp_path, *names):
    out = []
    for n in names:
        ws = tmp_path / n; ws.mkdir()
        out.append(str(ws))
    return out


# ---- guards --------------------------------------------------------------

def test_no_personal_paths_and_no_builtin_default(find_private):
    """A fresh clone must not know anyone's study folders."""
    assert find_private(MAIN.read_text(encoding="utf-8")) == []
    assert m._resolve_workspace(None) is None
    data = m._ensure_default(m._load_registry())
    assert data["workspaces"] == [] and data["default"] is None
    assert m._menu_rows([]) == [m._ADD_SENTINEL]


def test_board_template_carries_no_mcp_manual():
    """The board template says what the loop wants on the board, never how the
    MCP tools behave: the server sends that itself on every connection, and a
    copy here can only be older. See CLAUDE.md § The medium switch."""
    text = (HERE / "templates" / "media" / "board.md").read_text(encoding="utf-8")
    for manual in (
        "kinds",                          # wake-kind lists (0.22.0 removed the parameter)
        "curl",                           # how wait_url / request_upload are driven
        "await_event",                    # the fallback tool's name and cost
        "submissions_you_have_not_read",  # list_tabs field names
        "Großbuchstaben",                 # label rendering (fixed in the web app)
        "kontoweit",                      # select_board semantics, stated by the server
        "nimmt keine PDFs",               # upload rules, stated by request_upload
    ):
        assert manual not in text, f"MCP usage leaked into media/board.md: {manual}"
    assert "Bedienung des Boards" in text


def test_advertise_answers_before_heavy_imports(monkeypatch, capsys):
    """The installer polls --advertise with a 5s timeout; it is answered at
    import time, before argparse, and must be the installer's JSON shape."""
    monkeypatch.setattr(sys, "argv", ["openstudy", "--advertise"])
    with pytest.raises(SystemExit) as e:
        _load()
    assert e.value.code == 0
    meta = json.loads(capsys.readouterr().out)[0]
    assert meta["alias"] == "openstudy" and meta["capability"] == "agent"
    assert "skill_name" not in meta   # an agent you talk to, not a skill


# ---- registry ------------------------------------------------------------

def test_registry_state_machine(tmp_path, monkeypatch):
    a, b = _courses(tmp_path, "A", "B")
    m._register_workspace(a)
    assert m._load_registry()["default"] is None            # registering never claims it
    assert m._ensure_default(m._load_registry())["default"] == m._BEGLEITER_SENTINEL
    m._register_workspace(b); m._register_workspace(b)
    assert m._load_registry()["workspaces"].count(b) == 1   # idempotent
    data = m._load_registry(); data["default"] = None
    assert m._ensure_default(data)["default"] == m._BEGLEITER_SENTINEL   # unset → Begleiter
    m._set_default(b)
    assert m._load_registry()["default"] == b
    for literal, sentinel in (("quickie", m._QUICKIE_SENTINEL),
                              ("begleiter", m._BEGLEITER_SENTINEL)):
        m._set_default(literal)
        data = m._load_registry()
        assert data["default"] == sentinel and sentinel not in data["workspaces"]
        assert m._resolve_workspace(None) == a               # scripts never see a sentinel
    monkeypatch.setenv("STUDY_DEFAULT_WORKSPACE", b)
    assert m._resolve_workspace(None) == b                   # env wins
    monkeypatch.delenv("STUDY_DEFAULT_WORKSPACE")
    m._set_default(a)
    assert m._unregister_workspace(a) and not m._unregister_workspace(a)
    assert m._ensure_default(m._load_registry())["default"] == m._BEGLEITER_SENTINEL   # falls back
    assert m._menu_rows([a, b]) == [m._BEGLEITER_SENTINEL, m._QUICKIE_SENTINEL,
                                    m._CUSTOM_SENTINEL, m._GAERTNER_SENTINEL, a, b, m._ADD_SENTINEL]
    assert m._menu_rows([a], ["Nachbereitung"]) == [
        m._BEGLEITER_SENTINEL, m._QUICKIE_SENTINEL, m._CUSTOM_SENTINEL, m._GAERTNER_SENTINEL,
        m._SAVED_PREFIX + "Nachbereitung", a, m._ADD_SENTINEL]
    # saved modes: named, optional course, same name replaces, a rename keeps the row
    data = {"workspaces": [a]}
    m._save_mode(data, "Tag", "Bereite den Tag vor")
    m._save_mode(data, "Sim", "30 min Klausursimulation", a)
    m._save_mode(data, "Tag", "Bereite den Tag neu vor")
    assert [x["name"] for x in m._saved_modes(data)] == ["Tag", "Sim"]
    assert m._find_mode(data, "Tag")["text"] == "Bereite den Tag neu vor"
    m._save_mode(data, "Morgen", "Bereite den Tag neu vor", replaces="Tag")
    assert [x["name"] for x in m._saved_modes(data)] == ["Morgen", "Sim"]
    sim = m._find_mode(data, "Sim")
    assert m._mode_course(data, sim) == a and m._mode_label(data, sim).endswith(Path(a).name)
    data["workspaces"] = []                                   # course gone → all courses
    assert m._mode_course(data, sim) is None and m._mode_label(data, sim) == "Sim"
    m._delete_mode(data, "Sim")
    assert [x["name"] for x in m._saved_modes(data)] == ["Morgen"]
    assert m._saved_modes({"saved_modes": ["alt", {"name": "", "text": "x"}]}) == []
    # a registry from before saved modes: the remembered Aufträge become modes, once
    old = {"custom_modes": ["Nachbereitung der Vorlesung", " ", "Nachbereitung der Vorlesung"]}
    assert [(x["name"], x["text"]) for x in m._saved_modes(old)] == [("Nachbereitung der Vorlesung",) * 2]
    m._delete_mode(old, "Nachbereitung der Vorlesung")
    assert m._saved_modes(old) == [] and old["saved_modes"] == []      # deleted stays deleted
    # a daily mode is due until it is reported done that day; editing keeps both fields
    assert m._due_mode(data, "2026-11-18") is None
    assert m._set_mode_field(data, "Morgen", daily=True) and not m._set_mode_field(data, "fehlt", daily=True)
    assert m._due_mode(data, "2026-11-18")["name"] == "Morgen"
    m._set_mode_field(data, "Morgen", done="2026-11-18")
    assert m._due_mode(data, "2026-11-18") is None
    assert m._due_mode(data, "2026-11-19")["name"] == "Morgen"
    assert m._mode_label(data, m._find_mode(data, "Morgen"), "2026-11-18").endswith("heute erledigt ✓")
    m._save_mode(data, "Früh", "neuer Text", replaces="Morgen")
    assert m._find_mode(data, "Früh")["daily"] and m._find_mode(data, "Früh")["done"] == "2026-11-18"
    assert "--mode-done 'Früh'" in m.opening_message_custom("x", [a], daily="Früh")
    assert "--mode-done" not in m.opening_message_custom("x", [a])

    # the Quickie row: streak, else total with the date of the last one
    assert m._quickie_suffix({}) == ""
    assert m._quickie_suffix({"quickies": {"last": "2026-10-11", "streak": 4, "total": 38}}) \
        == "   · 38 Quickies, zuletzt 11.10."
    assert m._quickie_suffix({"quickies": {"last": "kaputt", "total": 1}}) == "   · 1 Quickie"
    assert "<auftrag>\nNachbereitung\n</auftrag>" in m.opening_message_custom("Nachbereitung", [a])
    # a default that is neither a course nor a known sentinel (retired sentinel
    # from another host, unregistered course) counts as unset — in the menu and
    # for scripts
    for retired in ("__RETIRED__", "__TUTOR__", "__META__"):
        assert (m._ensure_default({"workspaces": [b], "default": retired})["default"]
                == m._BEGLEITER_SENTINEL)
        data = m._load_registry(); data["default"] = retired; m._save_registry(data)
        assert m._resolve_workspace(None) == b
    assert "unverändert" in m._set_default("tutor")          # never registers <cwd>/tutor
    assert m._load_registry()["workspaces"] == [b]


def test_archive_moves_the_course_beside_it_and_never_overwrites(tmp_path):
    kurs = tmp_path / "Kurse" / "Analysis"
    (kurs / "sub").mkdir(parents=True)
    (kurs / "todo.md").write_text("x", encoding="utf-8")
    dest = m._archive_workspace(str(kurs))
    assert dest == tmp_path / "Kurse" / "_archiv" / "Analysis"
    assert (dest / "todo.md").is_file() and not kurs.exists()
    kurs.mkdir()                                   # same name again: gets a date suffix
    assert m._archive_target(str(kurs), "2026-09-23").name == "Analysis-2026-09-23"
    (tmp_path / "Kurse" / "_archiv" / "Analysis-2026-09-23").mkdir()
    assert m._archive_target(str(kurs), "2026-09-23").name == "Analysis-2026-09-23-2"
    inner = kurs / "Teil"                          # a registered course inside blocks the move
    inner.mkdir()
    with pytest.raises(OSError):
        m._archive_workspace(str(kurs), [str(kurs), str(inner)])
    assert kurs.is_dir()
    with pytest.raises(OSError):
        m._archive_workspace(str(tmp_path / "fehlt"))

def test_medium_choice_precedence(monkeypatch):
    assert m._current_medium() == "xournalpp"
    m._set_medium("board")
    assert m._current_medium() == "board"                    # registry
    monkeypatch.setenv("STUDY_MEDIUM", "xournalpp")
    assert m._current_medium() == "xournalpp"                # env wins
    monkeypatch.setenv("STUDY_MEDIUM", "garbage")
    assert m._current_medium() == "xournalpp"                # junk falls back
    for medium in m._MEDIA:
        assert (HERE / "templates" / "media" / f"{medium}.md").is_file()


def test_model_picker_and_registry_tolerance():
    assert m._current_model() == m.DEFAULT_MODEL             # fresh registry
    m._set_model("sonnet")
    assert m._current_model() == "sonnet"
    assert m._model_label("opus") == "Opus"
    models = m._available_models()
    assert set(m._ANTHROPIC_MODELS) <= set(models)
    assert "auto" not in models                              # removed 2026-09-16
    # a model this build does not know (an old registry) falls back, never crashes
    m._set_model("deepseek-ai/DeepSeek-V4-Flash-0731")
    assert m._current_model() == m.DEFAULT_MODEL
    assert m._OPENCODE_MODEL_IDS.keys() == {"opus", "sonnet", "haiku", "gemini", "carbon"}


def test_quickie_streak_arithmetic():
    data = {"workspaces": []}
    assert m._record_quickie(data, "2026-08-24") == (1, 1)
    assert m._record_quickie(data, "2026-08-24") == (1, 2)   # same day: no streak bump
    assert m._record_quickie(data, "2026-08-25") == (2, 3)
    assert m._quickie_stats(data, "2026-08-26") == (2, 3)    # yesterday still counts
    assert m._quickie_stats(data, "2026-08-28") == (0, 3)    # lapsed
    assert m._record_quickie(data, "2026-08-28") == (1, 4)   # restarts
    assert m._quickie_stats({"quickies": {"last": "garbage"}}) == (0, 0)


# ---- CLI routing and launching ------------------------------------------

def test_cli_routes(tmp_path, monkeypatch, spawns):
    a, b = _courses(tmp_path, "A", "B")
    m._register_workspace(a); m._register_workspace(b)
    called = []
    for name in ("run_menu", "launch", "do_add", "_launch_quickie",
                 "_launch_gaertner", "_launch_begleiter"):
        monkeypatch.setattr(m, name, lambda *x, _n=name, **k: called.append(_n) or 0)
    cases = {
        (): "run_menu",
        (a,): "launch",
        ("--add",): "do_add",
        ("--begleiter",): "_launch_begleiter",
        ("--print-prompt", "--begleiter"): None,
        ("--quickie",): "_launch_quickie",
        ("--print-prompt", "--quickie"): None,
        ("--gaertner",): "_launch_gaertner",
        ("--gaertner", a): "_launch_gaertner",
        ("--print-prompt", "--gaertner"): None,
        ("--dry-run",): None,           # inspection flags: no menu, no launch
        ("--print-prompt",): None,
        ("--register", str(tmp_path / "Neu")): None,
    }
    for argv, expect in cases.items():
        called.clear()
        monkeypatch.setattr(sys, "argv", ["studyclaude", *argv])
        assert m.main() == 0, argv
        assert called == ([expect] if expect else []), argv
    assert (tmp_path / "Neu" / "CLAUDE.md").is_file()       # --register scaffolded
    assert str(tmp_path / "Neu") in m._load_registry()["workspaces"]


def test_launches_exec_one_interactive_session(tmp_path, monkeypatch, spawns):
    """Course and Quickie both exec ONE interactive claude (no -p)
    on the tier model at medium effort, in the right directory — and an
    inline launch never falls through into the konsole spawn (it once opened
    three real windows from this suite)."""
    a, b = _courses(tmp_path, "Physik", "Spanisch")
    m.launch(a, inline=True)
    data = {"workspaces": [a]}
    m._launch_quickie(data, inline=True)
    data["workspaces"].append(b)
    m._launch_quickie(data, inline=True)
    assert len(spawns["exec"]) == 3
    for argv in spawns["exec"]:
        assert argv[0] == "claude" and "-p" not in argv
        assert argv[argv.index("--model") + 1] == "opus"
        assert argv[argv.index("--effort") + 1] == "medium"
    assert m._load_registry()["quickies"]["total"] == 2      # launches are counted
    m._set_model("sonnet")                                   # the pin is what launches
    argv = m._build_argv(a)
    assert argv[argv.index("--model") + 1] == "sonnet"
    m._set_model(m.DEFAULT_MODEL)
    # cwd: course → itself; multi-course quickie / Begleiter → common root; sole quickie → course
    spawns["exec"].clear()
    cwds = []
    for call in (lambda: m.launch(a, inline=True),
                 lambda: m._launch_quickie({"workspaces": [a, b]}, inline=True),
                 lambda: m._launch_quickie({"workspaces": [a]}, inline=True),
                 lambda: m._launch_begleiter({"workspaces": [a, b]}, inline=True)):
        call(); cwds.append(spawns["cwd"])
    assert cwds == [a, str(tmp_path), a, str(tmp_path)]
    assert "-p" not in spawns["exec"][-1]
    # the desktop-icon route (inline=False) spawns konsole with the same argv
    spawns["allow_popen"] = True
    m.launch(a)
    assert spawns["popen"][-1][:2] == ["konsole", "--workdir"] and "claude" in spawns["popen"][-1]


def test_gaertner_sees_every_course_and_keeps_no_state(tmp_path, spawns):
    """The Gärtner starts at the common root with every course's dossier, names
    the focus, and neither registers a focus path nor counts anything."""
    a, b, loose = _courses(tmp_path, "Physik", "Spanisch", "Alt")
    m._register_workspace(a); m._register_workspace(b)
    m._launch_gaertner(m._load_registry(), [b, loose], inline=True)
    assert len(spawns["exec"]) == 1 and spawns["cwd"] == str(tmp_path)
    opening = spawns["exec"][0][-1]
    assert "-p" not in spawns["exec"][0] and a in opening and loose in opening
    assert opening.index(b) < opening.index("<dossiers>")      # b is named as the focus
    assert m.opening_message_gaertner([a, b], []).count(a) == 1  # no focus, no focus list
    reg = m._load_registry()
    assert loose not in reg["workspaces"] and "quickies" not in reg


def test_gaertner_effort_is_its_own_and_ultracode_is_for_one_start(tmp_path, monkeypatch, spawns, capsys):
    """The Gärtner takes its own effort when one is picked, else the Effort row's; `--effort`
    wins for one start. ultracode shares the one --settings with the hidden board connector
    (Claude Code reads only the last), keeps the effort, and is never stored."""
    a, = _courses(tmp_path, "Physik")
    m._register_workspace(a)
    flag = lambda argv, name: argv[argv.index(name) + 1]
    def start(*argv):
        monkeypatch.setattr(sys, "argv", ["openstudy", *argv])
        assert m.main() == 0
        return spawns["popen"][-1]
    spawns["allow_popen"] = True
    m._set_effort("low")
    assert flag(start("--gaertner"), "--effort") == "low"
    data = m._load_registry()
    data["gaertner_effort"] = "xhigh"
    m._save_registry(data)
    plain = start("--gaertner")
    assert flag(plain, "--effort") == "xhigh" and "ultracode" not in flag(plain, "--settings")
    assert flag(start(a), "--effort") == "low"                  # the courses keep the row's
    argv = start("--gaertner", "--effort", "medium", "--ultracode")
    assert argv.count("--settings") == argv.count("--effort") == 1
    assert flag(argv, "--effort") == "medium"
    settings = json.loads(flag(argv, "--settings"))
    assert settings["ultracode"] is True and settings["deniedMcpServers"]
    assert "agent()" in flag(argv, "--append-system-prompt")    # workflow agents: never on opus
    assert "agent()" not in flag(plain, "--append-system-prompt")
    assert json.loads(flag(start(a, "--ultracode"), "--settings"))["ultracode"] is True
    stored = json.loads(m._registry_path().read_text(encoding="utf-8"))
    assert stored["engines"]["claude"]["gaertner_effort"] == "xhigh"    # per backend
    assert "ultracode" not in json.dumps(stored)
    capsys.readouterr()
    start("--list")
    assert "Effort: low (Gärtner: xhigh)" in capsys.readouterr().out
    # the other backends have no ultracode: a hint, and the start goes on without it
    monkeypatch.setattr(m, "ENGINE", "opencode")
    argv = start("--gaertner", "--ultracode")
    assert "ultracode" not in " ".join(argv).lower()
    assert "nur mit dem Backend Claude Code" in "".join(capsys.readouterr())
    # the menu offers both, so the flags are refused there
    monkeypatch.setattr(sys, "argv", ["openstudy", "--ultracode"])
    with pytest.raises(SystemExit):
        m.main()


# ---- prompts: orient, never re-encode the procedure ----------------------

def test_prompts_orient_without_reencoding_the_procedure(tmp_path, monkeypatch):
    """The SSoT boundary: every prompt points at the workspace CLAUDE.md and
    carries the launcher-owned bits (date, active medium's mechanics — only
    that one's), but no sheet names and no Häppchen file list."""
    a, b = _courses(tmp_path, "Physik", "Spanisch")
    Path(a, "todo.md").write_text("Fortschritt: 2/30 Häppchen\n", encoding="utf-8")
    monkeypatch.setenv("STUDY_MEDIUM", "board")
    texts = {
        "course": m._assemble_prompt(a) + m.opening_message(a),
        "quickie": m._assemble_quickie_prompt([a, b]) + m.opening_message_quickie([a, b], 3, 7),
        "quickie-solo": m._assemble_quickie_prompt([a]) + m.opening_message_quickie([a], 0, 1),
        "gaertner": m._assemble_gaertner_prompt() + m.opening_message_gaertner([a, b], [b]),
        "begleiter": m._assemble_begleiter_prompt() + m.opening_message_begleiter([a, b]),
    }
    for name, text in texts.items():
        assert "CLAUDE.md" in text and "Heute:" in text, name
        assert "Bedienung des Boards" in text and ".xopp" not in text, name   # active medium only
        for forbidden in ("cheatsheet", "basics.pdf", "haeppchen_"):
            assert forbidden not in text, (name, forbidden)
        assert "Fortschritt: x/y Häppchen" in text, name    # the menu reads that line
        assert "model: sonnet" in text and "model: opus" not in text, name   # subagents
    # the Kursübersicht: the launcher only says "build it first" and names the
    # template the section is copied from — the content stays in the course CLAUDE.md
    template_path = str(m.TEMPLATE_DIR / "LERNLOOP_TEMPLATE.md")
    assert "Kursübersicht" in texts["course"] and template_path in texts["course"]
    assert "Kursübersicht" in texts["begleiter"] and "Übersicht: fehlt" in texts["begleiter"]
    assert template_path not in texts["quickie"]              # never the Quickie's job
    Path(a, "todo.md").write_text("Fortschritt: 2/30 Häppchen\nÜbersicht: bestätigt 2026-09-02\n",
                                  encoding="utf-8")
    assert template_path not in m.opening_message(a)         # confirmed: no nudge
    assert "Übersicht: bestätigt 2026-09-02" in m.opening_message_begleiter([a, b])
    assert "Kursübersicht" in m.opening_message_onboard()
    assert "Bedienung des Boards" in m._assemble_onboard_prompt()   # builds it in the medium
    # the Blatt-Finder: the launcher names the tool, the step itself is the
    # course CLAUDE.md's and the tool's --help
    finder = m.TEMPLATE_DIR / "tools" / "blatt_finder.py"
    assert finder.is_file() and "blatt_finder.py" in TEMPLATE
    assert str(finder) in texts["course"] and str(finder) in texts["begleiter"]
    assert str(finder) not in texts["quickie"]
    # the Visualisierung row: the launcher asks for it while it is missing,
    # what a level means is the medium file's (here the board's)
    assert "„Visualisierung“" in texts["course"] and "„Visualisierung“" in texts["begleiter"]
    for name in ("course", "begleiter"):                     # the pointer in _LOOP_BRIEF
        assert "entscheidest du beim Bauen" in texts[name], name
    assert "„Visualisierung“" not in texts["quickie"]
    assert "Visualisierung: fehlt" in texts["begleiter"]
    assert "Bild zu jedem Inhalts-Tab" in texts["course"]
    Path(a, "CLAUDE.md").write_text("| **Visualisierung** | viel |\n", encoding="utf-8")
    assert "„Visualisierung“" not in m.opening_message(a)    # set: no nudge …
    assert "entscheidest du beim Bauen" in m.opening_message(a)   # … but the pointer stays
    assert a in texts["course"]
    assert (a in texts["begleiter"] and b in texts["begleiter"]
            and "2/30" in texts["begleiter"])                # dossiers
    assert a in texts["quickie"] and b in texts["quickie"]
    assert b not in texts["quickie-solo"]                    # one course: no pick
    assert a in texts["gaertner"] and "2/30" in texts["gaertner"]         # every dossier
    assert "--unregister" in texts["gaertner"] and "registry.json" not in texts["gaertner"]
    monkeypatch.setenv("STUDY_MEDIUM", "xournalpp")
    assert ".xopp" in m._assemble_prompt(a) and "get_canvas" not in m._assemble_prompt(a)


def test_blatt_finder_marks_exactly_the_mapped_spans(tmp_path):
    """The finder's promise: a question highlights the mapped text and nothing
    else, a snippet that cuts a formula or left the sheet is refused, and the
    page builds without KaTeX."""
    spec = importlib.util.spec_from_file_location(
        "study_blatt_finder", HERE / "templates" / "tools" / "blatt_finder.py")
    bf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bf)
    sheet = tmp_path / "blatt.md"
    sheet.write_text("**Leitung**\n- Ohm $U = RI$; Leistung $P = UI$ ==nicht $I^2$ vergessen==\n"
                     "- Drude: freies Elektronengas\n", encoding="utf-8")
    lines = sheet.read_text(encoding="utf-8").split("\n")
    data = [
        {"nr": 1, "frage": "Ohmsches Gesetz?", "abdeckung": "voll", "hinweis": "U = RI ablesen.",
         "treffer": [{"zeile": 2, "text": "Ohm $U = RI$"}]},
        {"nr": 2, "frage": "Postulate?", "abdeckung": "keine", "hinweis": "Steht nicht drauf.", "treffer": []},
    ]
    assert bf.check(lines, data) == []
    cut = [dict(data[0], treffer=[{"zeile": 2, "text": "Ohm $U = R"}])]
    gone = [dict(data[0], treffer=[{"zeile": 3, "text": "Ohm $U = RI$"}])]
    assert "zerschneidet" in bf.check(lines, cut)[0]
    assert "enthält nicht" in bf.check(lines, gone)[0]          # strict: the named line
    out = tmp_path / "finder.html"
    stats = bf.build(str(sheet), gone + data[1:], str(out), "Test", katex_dir=False)
    assert stats["voll"] == 1 and stats["keine"] == 1           # build follows a moved line
    page = out.read_text(encoding="utf-8")
    q = json.loads(page.split("const Q = ", 1)[1].split(";\n", 1)[0])
    assert len(q[0]["segs"]) == 1 and q[1]["segs"] == []
    marked = page.split(f'data-s="{q[0]["segs"][0]}">', 1)[1].split("</span>", 1)[0]
    assert marked.startswith("Ohm ") and "Leistung" not in marked
    with pytest.raises(SystemExit):                              # snippet left the sheet
        bf.build(str(sheet), [dict(data[0], treffer=[{"zeile": 2, "text": "Hall"}])], str(out), katex_dir=False)


def test_catchall_rule_only_with_a_marked_registered_course(tmp_path):
    """The maths-gap rule reaches every session once a registered course
    carries the inbox file — found through the registry, never by a path."""
    a, b = _courses(tmp_path, "Physik", "Mathe")
    for ws in (a, b):
        m._register_workspace(ws)
    assert "<mathe_luecken>" not in m._prompt_common()          # nobody marked
    Path(b, m.CATCHALL_INBOX).write_text("# Lücken-Eingang\n", encoding="utf-8")
    assert m._catchall_workspace() == b
    for text in (m._assemble_prompt(a), m._assemble_begleiter_prompt(), m._assemble_gaertner_prompt()):
        assert "<mathe_luecken>" in text and str(Path(b, m.CATCHALL_INBOX)) in text
    m._unregister_workspace(b)
    assert "<mathe_luecken>" not in m._prompt_common()          # unregistered: silent


def test_feed_cards_rule_only_with_a_feed_folder_present(tmp_path, monkeypatch):
    """Every session learns about the scroller feed's quiz cards once a feed
    folder is set and exists on this host; the path never comes from main.py."""
    (a,) = _courses(tmp_path, "Physik")
    m._register_workspace(a)
    assert "<feed_lernkarten>" not in m._prompt_common()        # nothing set
    feed = tmp_path / "Feed"
    assert m._set_feed(str(feed)) == str(feed)
    assert "<feed_lernkarten>" not in m._prompt_common()        # set, but missing here
    feed.mkdir()
    for text in (m._assemble_prompt(a), m._assemble_begleiter_prompt(), m._assemble_gaertner_prompt()):
        assert "<feed_lernkarten>" in text
        assert str(feed / m.FEED_CARDS_DIR) in text and str(m.FEED_CONTRACT) in text
        assert "Du schreibst keine Karten" in text and "1–2 Karten" not in text  # live sessions write none
    assert m.FEED_CONTRACT.is_file()
    assert m._set_feed("none") is None
    assert "<feed_lernkarten>" not in m._prompt_common()        # turned off
    monkeypatch.setenv("STUDY_FEED_DIR", str(feed))
    assert "<feed_lernkarten>" in m._prompt_common()            # env alone is enough


def test_scaffold_never_overwrites_and_teaches_the_conventions(tmp_path):
    ws = tmp_path / "NeuesFach"; ws.mkdir()
    (ws / "todo.md").write_text("KEEP ME", encoding="utf-8")
    m._scaffold_workspace(str(ws))
    assert (ws / "CLAUDE.md").is_file() and (ws / "fehlermuster.md").is_file()
    assert (ws / "Personalisierte_Übungen").is_dir()
    assert (ws / "todo.md").read_text(encoding="utf-8") == "KEEP ME"
    fresh = tmp_path / "Leer"; fresh.mkdir()
    m._scaffold_workspace(str(fresh))
    assert "Fortschritt: 0/?" in (fresh / "todo.md").read_text(encoding="utf-8")
    assert m.course_overview(str(fresh)) is None              # placeholder does not count
    assert "Fortschritt: x/y Häppchen" in TEMPLATE
    assert "Kursübersicht" in TEMPLATE and "Übersicht: bestätigt" in TEMPLATE
    # the medium is the launcher's: the template points at the system prompt
    # and carries no per-medium mechanics
    assert "Systemprompt" in TEMPLATE
    assert "get_canvas" not in TEMPLATE and "xournalpp <datei>" not in TEMPLATE


def test_course_overview_parses_never_judges(tmp_path):
    """The Übersicht line is bookkeeping the workspace session writes once the
    user has confirmed the overview in the medium; the launcher reads it and
    fails into silence like the Fortschritt line."""
    (a,) = _courses(tmp_path, "Physik")
    todo = Path(a, "todo.md")
    assert m.course_overview(str(tmp_path / "weg")) is None   # no file
    todo.write_text("Fortschritt: 1/9 Häppchen\n", encoding="utf-8")
    assert m.course_overview(a) is None                       # no line
    todo.write_text("Übersicht: fehlt  *(…)*\n", encoding="utf-8")
    assert m.course_overview(a) is None                       # the scaffolded placeholder
    assert m._overview_suffix(a) == "   · ohne Übersicht"
    assert "Übersicht: fehlt" in m._course_dossier(a)
    todo.write_text("Übersicht: gebaut 2026-01-04, Bestätigung ausstehend (Board x, Tab 0)\n", encoding="utf-8")
    assert m.course_overview(a) is None and m.course_overview_built(a)   # built ≠ confirmed
    assert m._overview_suffix(a) == "   · Übersicht unbestätigt"
    assert "Kursübersicht" in m.opening_message(a)              # still nudged: confirm, not build
    todo.write_text("**Uebersicht: bestätigt 2026-01-05**\n", encoding="utf-8")
    assert m.course_overview(a) == "2026-01-05"
    assert m._overview_suffix(a) == ""
    assert "Übersicht: bestätigt 2026-01-05" in m._course_dossier(a)


def test_visual_level_parses_never_judges(tmp_path):
    """The Visualisierung row is the course's; the launcher reads the level
    from the Eckdaten table and fails into silence. The stamped placeholder
    and a prose mention do not count."""
    (a,) = _courses(tmp_path, "Physik")
    claude = Path(a, "CLAUDE.md")
    assert m.course_visual_level(str(tmp_path / "weg")) is None   # no file
    m._scaffold_workspace(str(tmp_path / "Neu"))
    assert m.course_visual_level(str(tmp_path / "Neu")) is None   # template placeholder
    claude.write_text("Visualisierung: viel wäre schön\n", encoding="utf-8")
    assert m.course_visual_level(a) is None                       # prose, not the row
    assert "Visualisierung: fehlt" in m._course_dossier(a)
    claude.write_text("| **Fach** | Physik |\n| **Visualisierung** | Mittel; Optik viel |\n",
                      encoding="utf-8")
    assert m.course_visual_level(a) == "mittel"
    assert "Visualisierung: mittel" in m._course_dossier(a)


# ---- parsers of files the launcher does not own --------------------------

def test_course_progress_parses_or_stays_silent(tmp_path):
    ws = tmp_path / "Kurs"; ws.mkdir()
    todo = ws / "todo.md"
    todo.write_text("# todo\n\n**Fortschritt:** 7/24 Häppchen (Stand 2026-08-20)\n", encoding="utf-8")
    assert m.course_progress(str(ws)) == (7, 24)
    assert "7/24 Häppchen" in m._progress_suffix(str(ws))
    todo.write_text("Fortschritt: 20/20 Häppchen\n", encoding="utf-8")
    assert "bereit" in m._progress_suffix(str(ws))
    todo.write_text("Fortschritt: 0/? Häppchen\n", encoding="utf-8")   # scaffold placeholder
    assert m.course_progress(str(ws)) is None and m._progress_suffix(str(ws)) == ""
    assert m.course_progress(str(tmp_path / "missing")) is None


def test_course_progress_takes_the_last_line_and_ignores_prose(tmp_path):
    """Both todo.md shapes are legal: one maintained line, or a per-session log
    that appends one. The last line wins — the first one is the course's opening
    number. A prose mention inside a bullet is not a bookkeeping line."""
    ws = tmp_path / "Kurs"; ws.mkdir()
    todo = ws / "todo.md"
    todo.write_text(
        "# todo\n\n## Stand 2026-08-01\n**Fortschritt: 11/25 Häppchen**\n\n"
        "## Stand 2026-09-07\n- Levels unverändert, Fortschritt bleibt 22/28.\n"
        "**Fortschritt: 23/29 Häppchen**\n",
        encoding="utf-8")
    assert m.course_progress(str(ws)) == (23, 29)
    # the indented prose line alone is no bookkeeping line at all
    todo.write_text("# todo\n- kein Häppchen, Fortschritt bleibt 6/26.\n", encoding="utf-8")
    assert m.course_progress(str(ws)) is None


def test_dossier_extracts_facts_and_drops_missing_pieces(tmp_path):
    ws = tmp_path / "Physik"; ws.mkdir()
    (ws / "CLAUDE.md").write_text(
        "## Themenkarte\n\n| # | Thema | Falle |\n|---|---|---|\n"
        "| 1 | Coulomb | Vorzeichen |\n| 2 | Gauß | Symmetrie |\n\n## Sonst\n",
        encoding="utf-8")
    (ws / "todo.md").write_text(
        "# todo\nFortschritt: 2/26 Häppchen\n\n## Stand\n"
        "- 2026-08-13 — Workspace angelegt.\n- 2026-08-20 — **H01** neu ausgeliefert.\n"
        "- Altklausur 27.07.10 durchgesehen\n",   # dotted date without a 4-digit year: not a log line
        encoding="utf-8")
    (ws / "fehlermuster.md").write_text(
        "# Fehlermuster\n\n> Nach JEDEM Review …\n\n- Vorzeichen bei Feldrichtung vergessen\n",
        encoding="utf-8")
    ex = ws / "Personalisierte_Übungen"; ex.mkdir()
    for name in ("haeppchen_01.tex", "haeppchen_01.pdf", "haeppchen_01_reviewt.png",
                 "haeppchen_02.tex", "rechenblatt_01.xopp"):
        (ex / name).touch()
    assert m._themenkarte_size(str(ws)) == 2
    assert m._haeppchen_counts(str(ws)) == (2, 1)
    assert m._top_fehlermuster(str(ws)) == "Vorzeichen bei Feldrichtung vergessen"
    # the ranked shape: the first body row of the Aktive-Muster table wins, header
    # and separator rows are skipped, and the scaffolded empty table yields None
    (ws / "fehlermuster.md").write_text(
        "# Fehlermuster\n\n## Aktive Muster\n\n| # | Muster | Belege | Stand |\n|---|---|---|---|\n"
        "| 6 | Präfix in die falsche Richtung | 9 | offen |\n| 1 | SI vor dem Einsetzen | 1 | repariert |\n\n"
        "## Belege\n\n- irgendein alter Bullet\n", encoding="utf-8")
    assert m._top_fehlermuster(str(ws)) == "Präfix in die falsche Richtung"
    (ws / "fehlermuster.md").write_text(
        "# Fehlermuster\n\n## Aktive Muster\n\n| # | Muster | Belege | Stand |\n|---|---|---|---|\n\n## Belege\n",
        encoding="utf-8")
    assert m._top_fehlermuster(str(ws)) is None
    (ws / "fehlermuster.md").write_text(
        "# Fehlermuster\n\n> Nach JEDEM Review …\n\n- Vorzeichen bei Feldrichtung vergessen\n",
        encoding="utf-8")
    assert "H01 neu ausgeliefert" in m._todo_stand(str(ws))
    dossier = m._course_dossier(str(ws))
    for expected in ("2/26 Häppchen", "2 Themen", "2 Häppchen, 1 reviewt", "Vorzeichen", "H01"):
        assert expected in dossier
    bare = tmp_path / "Leer"; bare.mkdir()
    dossier = m._course_dossier(str(bare))
    assert "unbekannt" in dossier
    for absent in ("Themenkarte", "Übungsdateien", "Top-Fehlermuster", "Zuletzt"):
        assert absent not in dossier


_EXAM_TABLE = """# Prüfungen

| Prüf-Nr | Fach | Form | ECTS | Termin | Prüfer |
|---|---|---|---:|---|---|
| 57561 | ML in Materialwissenschaften | **schriftlich** — Mail 23.07. | 7,5 | **Fr 31.07. 09:00** (90 min) | Pelz |
| 57121 | Math für Data Science 2 | Klausur | 8 | ~~Mo 20.07.~~ **nicht bestanden** | Kronz |
| 50641 | Math. Grundlagen ML | mündlich | 5 | **abgelegt Fr 24.07. — bestanden 1,7** | Pelz |
| 12345 | Lineare Algebra I | Klausur | 2,5 | **Mi 16.09. 09:00** | Musterfrau |
| 23456 | Thermodynamik | Klausur | 5 | **Fr 25.09.** | Mustermann |
| 34567 | Analysis | Klausur | 5 | **Mo 12.01. 08:00** | Mustermann |

| Modul-Nr | Modul | ECTS | Note |
|---|---|---:|---|
| 65711 | Mathematik für Data Science 1 | 10 | 3,0 |
"""


def test_wochenplan_reaches_the_course_pick(tmp_path):
    """No wochenplan.md next to the registry means no block; with one, the
    multi-course Quickie gets it verbatim with today's weekday."""
    a, b = str(tmp_path / "A"), str(tmp_path / "B")
    for ws in (a, b):
        Path(ws).mkdir()
    assert m._wochenplan_block() == ""
    (tmp_path / "wochenplan.md").write_text("Mo–Fr: A\nSa–So: B\n", encoding="utf-8")
    block = m._wochenplan_block(now=datetime.datetime(2026, 10, 3, 7, 0))
    assert block.startswith("Heute ist Samstag, 03.10.2026.")
    assert "<wochenplan>\nMo–Fr: A\nSa–So: B\n</wochenplan>" in block
    assert "<wochenplan>" in m.opening_message_quickie([a, b], 1, 2)
    assert "<wochenplan>" not in m.opening_message_quickie([a], 1, 2)  # one course: no pick


def test_begleiter_starts_from_the_clock_and_the_profile_tab(tmp_path):
    """The Begleiter's opening carries the launch time in German whatever the
    locale, points at the profile tab on the board (the profile is never in
    the repo), sees every dossier, and gets the Wochenplan for free time only —
    the course pick is one of its options, not its first job."""
    a, b = _courses(tmp_path, "Physik", "Spanisch")
    now = datetime.datetime(2026, 10, 19, 14, 5)
    text = m.opening_message_begleiter([a, b], now=now)
    assert "Montag, 19.10.2026, 14:05 Uhr" in text
    assert f"Tab „{m.PROFILE_TAB}“ auf einem meiner Boards" in text
    assert a in text and b in text and "<dossiers>" in text
    assert "<wochenplan>" not in text
    (tmp_path / "wochenplan.md").write_text("Mo–Fr: Physik\n", encoding="utf-8")
    text = m.opening_message_begleiter([a, b], now=now)
    assert "<wochenplan>\nMo–Fr: Physik\n</wochenplan>" in text
    assert "Wähle den Kurs nach meinem Wochenplan" not in text
    assert "`date`" in m._assemble_begleiter_prompt()      # the opening's time goes stale


def test_exam_table_parsing(tmp_path, monkeypatch):
    """Future rows only, soonest first, weekday re-derived, bare dates roll
    into next year, settled rows (~~, abgelegt) and tables without a date
    column are ignored — and no configured file means no banner, no error."""
    assert m.upcoming_exams() == []
    assert "keine Klausurtabelle konfiguriert" in m._exam_prompt_lines()
    f = tmp_path / "Pruefungen.md"
    f.write_text(_EXAM_TABLE, encoding="utf-8")
    monkeypatch.setenv("STUDY_EXAMS", str(f))
    rows = m.upcoming_exams(now=datetime.datetime(2026, 8, 13, 10, 0))
    assert [r[2] for r in rows] == ["Lineare Algebra I", "Thermodynamik", "Analysis"]
    assert rows[0][:2] == (34, "Mi 16.09. 09:00")
    assert rows[1][1] == "Fr 25.09."                          # no time in the cell
    assert rows[2][1] == "Di 12.01. 08:00" and rows[2][0] > 100   # January = next year
    f.write_text("| Fach | Termin |\n|---|---|\n| X | garbage |\n", encoding="utf-8")
    assert m.upcoming_exams() == []                           # fail into silence
    assert m._exam_prompt_lines() == f"- kein kommender Termin mit Datum in {f}"


class MockCursesScreen:
    """Mock curses standard screen for simulating terminal input and rendering."""

    def __init__(
        self,
        simulated_key_sequence: list[int],
        simulated_terminal_dimensions: tuple[int, int] = (24, 80),
    ) -> None:
        """Initialize mock curses screen with simulated input keys and geometry.

        Args:
            simulated_key_sequence: Queue of key codes to return on getch() calls.
            simulated_terminal_dimensions: Simulated (height, width) screen dimensions.
        """
        self._key_sequence: list[int] = list(simulated_key_sequence)
        self._terminal_dimensions: tuple[int, int] = simulated_terminal_dimensions
        self.rendered_lines: list[tuple[int, int, str, int]] = []
        self.erased: bool = False
        self.refreshed: bool = False
        self.timeout_delay: int | None = None

    def erase(self) -> None:
        """Simulate screen erase."""
        self.erased = True

    def refresh(self) -> None:
        """Simulate screen refresh."""
        self.refreshed = True

    def getmaxyx(self) -> tuple[int, int]:
        """Simulate returning terminal dimensions.

        Returns:
            Tuple of (height, width).
        """
        return self._terminal_dimensions

    def addstr(self, y: int, x: int, text: str, attr: int = 0) -> None:
        """Record rendered text line.

        Args:
            y: Vertical row coordinate.
            x: Horizontal column coordinate.
            text: Text to display.
            attr: Display attributes bitmask.
        """
        self.rendered_lines.append((y, x, text, attr))

    def getch(self) -> int:
        """Return next key code from the simulated queue.

        Returns:
            Integer key code, or -1 if queue is exhausted.
        """
        if self._key_sequence:
            return self._key_sequence.pop(0)
        return -1

    def timeout(self, delay: int) -> None:
        """Record timeout setting.

        Args:
            delay: Delay in milliseconds, or -1 for blocking.
        """
        self.timeout_delay = delay


def test_model_selection_menu_navigation_and_selection():
    """Verify navigating down to next model and selecting with Enter key."""
    palette: dict[str, int] = {"title": 0, "path": 0, "foot": 0, "tutor": 0, "star": 0}
    models: list[str] = ["opus", "sonnet", "fable"]
    # Start at 'opus', press KEY_DOWN, then Enter (10)
    screen = MockCursesScreen([curses.KEY_DOWN, 10])
    selected_model = m._model_selection_menu(screen, palette, models, "opus")
    assert selected_model == "sonnet"


def test_model_selection_menu_wraps_around_with_up_arrow():
    """Verify up arrow from top of list wraps around to the last model."""
    palette: dict[str, int] = {"title": 0, "path": 0, "foot": 0, "tutor": 0, "star": 0}
    models: list[str] = ["opus", "sonnet", "fable"]
    # Start at 'opus' (index 0), press KEY_UP, then Enter (13)
    screen = MockCursesScreen([curses.KEY_UP, 13])
    selected_model = m._model_selection_menu(screen, palette, models, "opus")
    assert selected_model == "fable"


def test_model_selection_menu_cancellation_preserves_current_model():
    """Verify cancellation via Esc, Backspace, Left arrow, or q preserves current model."""
    palette: dict[str, int] = {"title": 0, "path": 0, "foot": 0, "tutor": 0, "star": 0}
    models: list[str] = ["opus", "sonnet", "fable"]

    # Cancel with Escape (27)
    esc_screen = MockCursesScreen([curses.KEY_DOWN, 27])
    assert m._model_selection_menu(esc_screen, palette, models, "opus") == "opus"

    # Cancel with Backspace (127)
    bs_screen = MockCursesScreen([curses.KEY_DOWN, 127])
    assert m._model_selection_menu(bs_screen, palette, models, "opus") == "opus"

    # Cancel with Left Arrow (curses.KEY_LEFT)
    left_screen = MockCursesScreen([curses.KEY_DOWN, curses.KEY_LEFT])
    assert m._model_selection_menu(left_screen, palette, models, "opus") == "opus"

    # Cancel with 'q'
    q_screen = MockCursesScreen([curses.KEY_DOWN, ord("q")])
    assert m._model_selection_menu(q_screen, palette, models, "opus") == "opus"


def test_model_selection_menu_empty_list():
    """Verify empty model list returns current model immediately."""
    palette: dict[str, int] = {"title": 0, "path": 0, "foot": 0, "tutor": 0, "star": 0}
    screen = MockCursesScreen([10])
    assert m._model_selection_menu(screen, palette, [], "opus") == "opus"


def test_model_selection_menu_scrolling_on_compact_terminal():
    """Verify scrolling logic and indicators on a terminal smaller than model count."""
    palette: dict[str, int] = {"title": 0, "path": 0, "foot": 0, "tutor": 0, "star": 0}
    models: list[str] = [f"model_{idx}" for idx in range(20)]
    # Start at model_15 on a 10-line terminal, press Enter
    screen = MockCursesScreen([10], simulated_terminal_dimensions=(10, 80))
    selected = m._model_selection_menu(screen, palette, models, "model_15")
    assert selected == "model_15"
    # Upper scroll indicator should have been drawn
    has_upper_indicator = any("weitere Modelle oben" in text for _, _, text, _ in screen.rendered_lines)
    assert has_upper_indicator



def test_menu_countdown_survives_a_window_resize(monkeypatch, tmp_path):
    """A resize (Konsole maximising right after the autostart) is no keypress:
    the countdown still starts the default. Before the fix it read the `q`."""
    import collections
    monkeypatch.setattr(curses, "curs_set", lambda _: None)
    monkeypatch.setattr(m, "_init_colors", lambda: collections.defaultdict(int))
    monkeypatch.setattr(m, "_available_models", lambda: ["opus"])
    monkeypatch.setattr(m, "_exam_banner_lines", lambda: [])
    clock = iter([0.0, 0.0])
    monkeypatch.setattr(m.time, "monotonic", lambda: next(clock, 11.0))
    data = {"workspaces": [str(tmp_path)], "default": m._BEGLEITER_SENTINEL}
    screen = MockCursesScreen([curses.KEY_RESIZE, ord("q")])
    assert m._menu_loop(screen, data) == ("begleiter", None)


def test_menu_shows_the_default_for_a_model_the_engine_does_not_know(monkeypatch, tmp_path):
    import collections
    monkeypatch.setattr(curses, "curs_set", lambda _: None)
    monkeypatch.setattr(m, "_init_colors", lambda: collections.defaultdict(int))
    monkeypatch.setattr(m, "_available_models", lambda: ["standard"])
    monkeypatch.setattr(m, "_exam_banner_lines", lambda: [])
    monkeypatch.setattr(m, "ENGINE", "opencode")
    data = {"workspaces": [str(tmp_path)], "default": m._BEGLEITER_SENTINEL, "model": "fable"}
    screen = MockCursesScreen([ord("q")])
    m._menu_loop(screen, data)
    shown = " ".join(str(r[2]) for r in screen.rendered_lines)
    assert m._model_label(m._default_model()) in shown and "Fable" not in shown


# --- one tool, two engines -------------------------------------------------------

def test_advertise_lists_the_one_command(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["study", "--advertise"])
    with pytest.raises(SystemExit):
        _load()
    entries = json.loads(capsys.readouterr().out)
    assert [e["alias"] for e in entries] == ["openstudy"]
    (entry,) = entries
    assert entry["name"] == "openstudy" and entry["desktop_file"] == "openstudy.desktop"
    assert "args" not in entry                  # the backend is the menu's, not the icon's
    assert entry["default_autostart"] and "Icon" in entry["tags"]


def test_opencode_launch_argv(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "opencode")
    ws = _courses(tmp_path, "a")[0]
    argv = m._build_argv(ws)
    assert argv[0] == "env" and "opencode" in argv and "--standalone" in argv
    assert "-p" not in argv and "run" not in argv
    assert "-m" not in argv
    assert "--prompt" in argv
    cfg = json.loads(argv[1].split("=", 1)[1])
    assert cfg["model"]["model"] == "gemini-helium"      # fresh: Gemini Helium
    assert len(cfg["instructions"]) == 1 and Path(cfg["instructions"][0]).is_file()


def _oc_model(ws):
    return json.loads(m._build_argv(ws)[1].split("=", 1)[1]).get("model")


def test_opencode_takes_an_alias_or_any_provider_model_id(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "opencode")
    ws = _courses(tmp_path, "a")[0]
    m._set_model("opus")
    assert _oc_model(ws) == {"providerID": "anthropic", "model": "claude-opus-5-5", "variant": "medium"}
    m._set_model("gemini")
    assert _oc_model(ws) == {"providerID": "google", "model": "gemini-helium", "variant": "medium"}
    m._set_effort("max")
    assert _oc_model(ws) == {"providerID": "google", "model": "gemini-helium", "variant": "xhigh"}
    m._set_effort("medium")
    m._set_model("fable")                                     # fable is not offered under opencode
    assert m._current_model() == m.OPENCODE_STANDARD
    m._set_model("standard")
    assert m._current_model() == m.OPENCODE_STANDARD and _oc_model(ws) is None
    m._set_model("opencode/some-model-free")                 # no effort variant for foreign ids
    assert _oc_model(ws) == {"providerID": "opencode", "model": "some-model-free"}
    m._set_model("lmstudio/qwen/qwen3-8b")                   # the model part may hold a slash
    assert _oc_model(ws) == {"providerID": "lmstudio", "model": "qwen/qwen3-8b"}
    m._set_model("not a model")
    assert m._current_model() == m.OPENCODE_STANDARD


def test_opencode_model_lists(monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "opencode")
    monkeypatch.setattr(m, "_opencode_models", lambda: [
        "anthropic/claude-opus-5-5", "google/gemini-helium",
        "openai/gpt-5", "opencode/a-free", "opencode/big"])
    aliases = ["gemini", "carbon", "haiku", "sonnet", "opus"]
    assert m._available_models() == [*aliases, "standard", "opencode/a-free"]
    full = m._available_models(full=True)
    assert full[:6] == [*aliases, "standard"]
    assert "fable" not in full
    assert {"openai/gpt-5", "opencode/big"} <= set(full)
    assert "anthropic/claude-opus-5-5" not in full and "google/gemini-helium" not in full
    assert m._model_label("standard") == "opencode-Standard"
    assert m._model_label("gemini") == "Gemini Helium" and m._model_label("carbon") == "Gemini 4 Carbon"
    # the aliases are offered even when opencode lists none of them
    monkeypatch.setattr(m, "_opencode_models", lambda: [])
    assert m._available_models()[:5] == aliases
    monkeypatch.setattr(m, "ENGINE", "claude")
    assert m._available_models() == list(m._ANTHROPIC_MODELS)
    assert "fable" in m._available_models() and "gemini" not in m._available_models()


def test_add_and_remove_a_model(monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "opencode")
    monkeypatch.setattr(m, "_opencode_models", lambda: [])
    with pytest.raises(ValueError):
        m._add_model("not a model")
    m._add_model("openai/gpt-5")
    assert m._current_model() == "openai/gpt-5"
    assert "openai/gpt-5" in m._available_models()
    m._add_model("openai/gpt-5")                              # no duplicate
    assert m._extra_models() == ["openai/gpt-5"]
    assert m._remove_model("openai/gpt-5") and not m._remove_model("openai/gpt-5")
    assert "openai/gpt-5" not in m._available_models()
    assert m._current_model() == m.OPENCODE_STANDARD


def test_add_model_asks_opencode_for_its_list_once(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(m, "_opencode_models", lambda: calls.append(1) or ["openai/gpt-5"])
    monkeypatch.setattr(sys, "argv", ["study", "--engine", "opencode", "--add-model", "openai/other"])
    assert m.main() == 0
    assert len(calls) == 1
    assert "listet openai/other nicht" in capsys.readouterr().out


def test_only_a_new_registry_starts_on_gemini(monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "opencode")
    assert m._current_model() == m.OPENCODE_DEFAULT_MODEL     # no registry yet
    on_disk = json.loads(m._registry_path().read_text(encoding="utf-8"))
    assert on_disk["engines"]["opencode"]["model"] == "gemini"
    m._registry_path().write_text(json.dumps({"workspaces": [], "migrated": True}), encoding="utf-8")
    assert m._current_model() == m.OPENCODE_STANDARD          # an existing one keeps the user's opencode config


def test_a_fresh_registry_with_a_shared_course_list_does_not_start_on_gemini(tmp_path):
    shared = _write(tmp_path / "courses.json", {"workspaces": ["/c"]})
    m._migrate_legacy({}, {"courses": shared})
    assert "opencode" not in json.loads(m._registry_path().read_text()).get("engines", {})


def test_opencode_gets_the_course_claude_md_as_instructions(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "opencode")
    ws = _courses(tmp_path, "a")[0]
    (Path(ws) / "CLAUDE.md").write_text("# kurs\n", encoding="utf-8")
    cfg = json.loads(m._build_argv(ws)[1].split("=", 1)[1])
    assert str(Path(ws) / "CLAUDE.md") in cfg["instructions"]


def test_claude_launch_keeps_the_opening_message_positional(tmp_path):
    ws = _courses(tmp_path, "a")[0]
    argv = m._build_argv(ws)
    assert argv[0] == "claude" and "--append-system-prompt" in argv and "--prompt" not in argv


@pytest.mark.parametrize("engine, expected, forbidden", [
    ("claude", "model: sonnet", "Task-Tool"),
    ("opencode", "Task-Tool", "model: sonnet"),
])
def test_the_subagent_rule_follows_the_engine(monkeypatch, engine, expected, forbidden):
    monkeypatch.setattr(m, "ENGINE", engine)
    text = m._prompt_common()
    assert expected in text and forbidden not in text and "model: opus" not in text


def test_the_command_name_is_openstudy_for_every_engine(monkeypatch):
    for engine in m.ENGINES:
        monkeypatch.setattr(m, "ENGINE", engine)
        assert m._command_name() == "openstudy"


def test_advertise_keeps_the_kit_protocol(monkeypatch):
    # The probe a cli-tools-kit installer runs: JSON only, within its time limit.
    # It starts main.py itself, so the real Popen is put back for it.
    testing = pytest.importorskip("cli_tools_kit.testing")
    monkeypatch.setattr(m.subprocess, "Popen", _REAL_POPEN)
    testing.assert_advertises(str(Path(m.__file__).resolve()))


def test_engine_flag_selects_the_engine(tmp_path, monkeypatch, capsys):
    a = _courses(tmp_path, "a")[0]
    m._register_workspace(a)
    monkeypatch.setattr(sys, "argv", ["study", "--engine", "opencode", "--dry-run", a])
    assert m.main() == 0
    assert "opencode" in capsys.readouterr().out
    assert m.ENGINE == "opencode"


def test_model_and_effort_are_kept_per_engine_and_the_medium_is_shared(monkeypatch):
    m._set_model("sonnet"); m._set_effort("high"); m._set_medium("board")
    monkeypatch.setattr(m, "ENGINE", "opencode")
    assert (m._current_model(), m._current_effort(), m._current_medium()) == ("gemini", "medium", "board")
    m._set_model("gemini")
    monkeypatch.setattr(m, "ENGINE", "gemini")
    assert m._current_medium() == "board"
    monkeypatch.setattr(m, "ENGINE", "claude")
    assert (m._current_model(), m._current_effort(), m._current_medium()) == ("sonnet", "high", "board")
    on_disk = json.loads(m._registry_path().read_text(encoding="utf-8"))
    assert on_disk["engines"]["claude"] == {"model": "sonnet", "effort": "high"}
    assert on_disk["engines"]["opencode"] == {"model": "gemini"}
    assert on_disk["medium"] == "board" and not {"model", "effort"} & set(on_disk)


def test_a_medium_kept_per_engine_becomes_the_shared_one(monkeypatch):
    _write(m._registry_path(), {"migrated": True, "workspaces": [], "engines": {
        "claude": {"model": "opus", "medium": "xournalpp"}, "opencode": {"medium": "board"}}})
    monkeypatch.setattr(m, "ENGINE", "opencode")
    data = m._load_registry()
    assert data["medium"] == "board"                # the active backend's medium wins
    m._save_registry(data)
    on_disk = json.loads(m._registry_path().read_text(encoding="utf-8"))
    assert on_disk["medium"] == "board"
    assert all("medium" not in v for v in on_disk["engines"].values())
    monkeypatch.setattr(m, "ENGINE", "gemini")
    assert m._current_medium() == "board"


def test_courses_and_the_default_are_shared_between_engines(tmp_path, monkeypatch):
    a, b = _courses(tmp_path, "a", "b")
    m._register_workspace(a); m._register_workspace(b, make_default=True)
    monkeypatch.setattr(m, "ENGINE", "opencode")
    data = m._load_registry()
    assert data["workspaces"] == [a, b] and data["default"] == b


# --- environment: STUDY_* first, the old prefixes as fallbacks -----------------

def test_env_prefers_study_then_the_old_names(monkeypatch):
    for prefix in ("STUDY_", "STUDYCLAUDE_", "OPENSTUDY_"):
        monkeypatch.delenv(prefix + "ROOT", raising=False)
    assert m._env("ROOT", "dflt") == "dflt"
    monkeypatch.setenv("OPENSTUDY_ROOT", "/o")
    assert m._env("ROOT") == "/o"
    monkeypatch.setenv("STUDYCLAUDE_ROOT", "/c")
    assert m._env("ROOT") == "/c"
    monkeypatch.setenv("STUDY_ROOT", "/s")
    assert m._env("ROOT") == "/s"


def test_study_engine_sets_the_default_engine(monkeypatch):
    monkeypatch.setenv("STUDY_ENGINE", "opencode")
    assert m._initial_engine() == "opencode"
    monkeypatch.setenv("STUDY_ENGINE", "bogus")              # junk counts as unset
    monkeypatch.setattr(m, "_has_opencode", lambda: True)
    assert m._initial_engine() == "opencode"                 # the default
    monkeypatch.delenv("STUDY_ENGINE")
    monkeypatch.setattr(m, "_has_opencode", lambda: False)
    monkeypatch.setattr(m.shutil, "which", lambda name: "/bin/claude" if name == "claude" else None)
    assert m._initial_engine() == "claude"                   # only Claude Code installed


# --- migration of the two old layouts, once ----------------------------------------

def _write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_the_old_studyclaude_registry_is_read(tmp_path):
    _write(m._registry_path(), {"workspaces": ["/a"], "default": "/a", "model": "sonnet",
                                "effort": "high", "medium": "board", "quickies": {"streak": 4}})
    data = m._load_registry()
    assert data["workspaces"] == ["/a"] and data["default"] == "/a"
    assert (data["model"], data["effort"], data["medium"]) == ("sonnet", "high", "board")
    assert data["quickies"] == {"streak": 4}
    assert json.loads(m._registry_path().read_text())["engines"]["claude"]["model"] == "sonnet"


def test_the_old_openstudy_registry_is_read(tmp_path):
    old = _write(tmp_path / "old" / "registry.json",
                 {"workspaces": ["/b"], "default": None, "model": "fable", "effort": "low"})
    m._migrate_legacy({"workspaces": ["/a"]}, {"openstudy": old})
    data = json.loads(m._registry_path().read_text())
    assert data["workspaces"] == ["/a", "/b"]
    assert data["engines"]["opencode"] == {"model": "fable", "effort": "low"}


def test_the_shared_courses_file_is_read(tmp_path):
    shared = _write(tmp_path / "courses.json", {"workspaces": ["/c", "/a"]})
    m._migrate_legacy({"workspaces": ["/a"]}, {"courses": shared})
    assert json.loads(m._registry_path().read_text())["workspaces"] == ["/a", "/c"]


def test_every_old_source_together_and_a_missing_one_is_fine(tmp_path):
    shared = _write(tmp_path / "courses.json", {"workspaces": ["/c"]})
    old = _write(tmp_path / "old.json", {"workspaces": ["/b"], "model": "sonnet"})
    m._migrate_legacy({"workspaces": ["/a"]}, {"courses": shared, "openstudy": old})
    assert json.loads(m._registry_path().read_text())["workspaces"] == ["/a", "/c", "/b"]
    m._registry_path().unlink()
    m._migrate_legacy({"workspaces": ["/a"]}, {"courses": shared, "openstudy": tmp_path / "none.json"})
    assert json.loads(m._registry_path().read_text())["workspaces"] == ["/a", "/c"]


def test_migration_runs_once_so_a_removed_course_stays_removed(tmp_path):
    shared = _write(tmp_path / "courses.json", {"workspaces": ["/a", "/b"]})
    data = m._migrate_legacy({}, {"courses": shared})
    data["workspaces"].remove("/a")
    m._save_registry(data)
    again = m._migrate_legacy(m._load_registry(), {"courses": shared})
    assert again["workspaces"] == ["/b"]


def test_a_redirected_registry_never_reads_the_real_sources(monkeypatch):
    monkeypatch.setenv("STUDY_COURSES", "/nonexistent/courses.json")
    assert m._legacy_sources() == {}


def test_the_default_registry_looks_in_the_old_places(monkeypatch):
    monkeypatch.delenv("STUDY_REGISTRY", raising=False)
    for prefix in ("STUDYCLAUDE_", "OPENSTUDY_"):
        monkeypatch.delenv(prefix + "REGISTRY", raising=False)
    sources = m._legacy_sources()
    assert sources["courses"].name == "study-courses.json"
    assert sources["openstudy"].parts[-3:] == ("openstudy", "data", "registry.json")


# --- installer: two commands from one script, engine in the per-workspace icon ----

class _Recorder:
    calls = []

    def __init__(self, script_path, metadata):
        self.meta = metadata

    def install(self):
        _Recorder.calls.append(("install", self.meta))

    def remove(self):
        _Recorder.calls.append(("remove", self.meta))


@pytest.fixture
def installer(monkeypatch):
    import cli_tools_kit
    _Recorder.calls = []
    monkeypatch.setattr(cli_tools_kit, "ToolInstaller", _Recorder)
    return _Recorder


def test_install_writes_the_one_command(installer):
    assert m._do_install_remove(remove=False) == 0
    (meta,) = [meta for _, meta in installer.calls]
    assert meta.alias == "openstudy" and meta.desktop_file == "openstudy.desktop" and not meta.args


def test_install_gives_the_command_the_course_tree_icon(installer, tmp_path):
    m._save_registry({"default": None, "workspaces": []})
    assert m._do_install_remove(remove=False) == 0
    assert [x.icon for _, x in installer.calls] == [str(tmp_path / "icon.svg")]


def test_remove_removes_the_one_command(installer):
    assert m._do_install_remove(remove=True) == 0
    assert [(verb, x.alias) for verb, x in installer.calls] == [("remove", "openstudy")]


@pytest.mark.parametrize("engine", ["claude", "opencode", "gemini"])
def test_a_workspace_icon_uses_the_one_command_and_no_engine(installer, tmp_path, monkeypatch, engine):
    monkeypatch.setattr(m, "ENGINE", engine)
    ws = _courses(tmp_path, "Mathe 1")[0]
    assert m._do_install_remove(remove=False, workspace=ws) == 0
    (verb, meta), = installer.calls
    assert meta.args == [ws]
    assert meta.alias == "openstudy_mathe_1" and meta.desktop_file == "openstudy_mathe_1.desktop"


# --- an unreadable registry is never overwritten ------------------------------------

def test_an_unreadable_registry_is_kept_and_not_migrated(tmp_path, capsys):
    reg = m._registry_path()
    reg.write_text('{"workspaces": ["/a", "/b"', encoding="utf-8")        # half-synced
    data = m._load_registry()
    assert data["workspaces"] == []
    m._save_registry(data)                                                  # what run_menu does
    assert reg.read_text(encoding="utf-8") == '{"workspaces": ["/a", "/b"'   # not replaced
    backup = reg.with_name(reg.name + ".unreadable")
    assert backup.read_text(encoding="utf-8") == '{"workspaces": ["/a", "/b"'
    assert "nicht lesbar" in capsys.readouterr().err


def test_an_existing_backup_of_an_unreadable_registry_is_not_overwritten(tmp_path):
    reg = m._registry_path()
    reg.write_text("{", encoding="utf-8")
    m._load_registry()
    reg.write_text("{{", encoding="utf-8")
    m._load_registry()
    assert reg.with_name(reg.name + ".unreadable").read_text(encoding="utf-8") == "{"


def test_a_missing_registry_is_a_fresh_install_not_an_error(tmp_path, capsys):
    assert not m._registry_path().exists()
    assert m._load_registry()["workspaces"] == []
    assert "nicht lesbar" not in capsys.readouterr().err


# --- the gemini engine (agy) ------------------------------------------------------------

def _agy_argv(tmp_path, monkeypatch, with_md=True):
    monkeypatch.setattr(m, "ENGINE", "gemini")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    ws = _courses(tmp_path, "a")[0]
    if with_md:
        (Path(ws) / "CLAUDE.md").write_text("course rules", encoding="utf-8")
    return ws, m._backend_launch("PROMPT TEXT", ws)


def test_gemini_launch_argv(tmp_path, monkeypatch):
    ws, argv = _agy_argv(tmp_path, monkeypatch)
    assert argv[0] == "agy"
    assert "-p" not in argv and "--print" not in argv      # interactive session
    assert json.loads(argv[argv.index("--settings") + 1]) == {"agentMode": "auto"}
    assert argv[argv.index("--model") + 1] == "gemini-helium"   # fresh registry
    assert argv[argv.index("--effort") + 1] == "medium"
    sess = Path(argv[argv.index("--add-dir") + 1])
    plugin = sess / ".agents" / "plugins" / "study"
    assert json.loads((plugin / "plugin.json").read_text())["name"] == "study"
    assert (plugin / "rules" / "AGENTS.md").read_text() == "PROMPT TEXT"
    mcp = json.loads((plugin / "mcp_config.json").read_text())
    assert m.BOARD_MCP_NAME not in mcp["mcpServers"]          # no board link on this host
    assert (sess / "GEMINI.md").read_text() == "course rules"
    assert (sess.parent.stat().st_mode & 0o077) == 0


def _board_env(tmp_path, monkeypatch, link="https://example.invalid/L1NK", token="T0KEN-abc"):
    """A Wochenvorbereitung env file with a fake link and a mocked token trade."""
    env = tmp_path / "wv.env"
    env.write_text(f"BOARD_LINK={link}\n", encoding="utf-8")
    env.chmod(0o600)
    m._save_registry({"workspaces": [], "default": None,
                      "wochenvorbereitung": {"env_file": str(env)}})
    class Calls(list):
        timeouts = []
    calls = Calls()
    timeouts = calls.timeouts
    def fake(l, timeout=60):
        calls.append(l)
        timeouts.append(timeout)
        return token
    monkeypatch.setattr(m, "_fetch_bearer", fake)
    return env, calls


def test_agy_board_fetch_uses_a_short_timeout(tmp_path, monkeypatch):
    _, calls = _board_env(tmp_path, monkeypatch)
    _agy_argv(tmp_path, monkeypatch)
    assert calls.timeouts == [m._AGY_BEARER_TIMEOUT] and m._AGY_BEARER_TIMEOUT <= 10
    import inspect
    assert inspect.signature(m._fetch_bearer).parameters["timeout"].default == 60


def test_agy_board_gets_a_bearer_header_in_a_private_file(tmp_path, monkeypatch, capsys):
    _board_env(tmp_path, monkeypatch)
    ws, argv = _agy_argv(tmp_path, monkeypatch)
    cfg = Path(argv[argv.index("--add-dir") + 1]) / ".agents" / "plugins" / "study" / "mcp_config.json"
    entry = json.loads(cfg.read_text())["mcpServers"][m.BOARD_MCP_NAME]
    assert entry["headers"] == {"Authorization": "Bearer T0KEN-abc"}
    assert entry["url"] == m._board_mcp_url()
    assert (cfg.stat().st_mode & 0o777) == 0o600
    out = capsys.readouterr()
    assert "T0KEN" not in out.out + out.err and "L1NK" not in out.out + out.err
    assert "T0KEN" not in " ".join(argv)


def test_agy_board_config_is_rewritten_at_every_launch(tmp_path, monkeypatch):
    env, calls = _board_env(tmp_path, monkeypatch)
    ws, argv = _agy_argv(tmp_path, monkeypatch)
    cfg = Path(argv[argv.index("--add-dir") + 1]) / ".agents" / "plugins" / "study" / "mcp_config.json"
    monkeypatch.setattr(m, "_fetch_bearer", lambda l, timeout=60: "SECOND-TOKEN")
    argv2 = m._backend_launch("PROMPT TEXT", ws)
    assert argv2[argv2.index("--add-dir") + 1] == argv[argv.index("--add-dir") + 1]   # same folder
    assert "SECOND-TOKEN" in cfg.read_text() and "T0KEN-abc" not in cfg.read_text()
    assert (cfg.stat().st_mode & 0o777) == 0o600
    assert calls == ["https://example.invalid/L1NK"]


@pytest.mark.parametrize("case", ["no_file", "no_key", "open_mode", "fetch_fails"])
def test_agy_without_a_usable_link_leaves_the_board_out(tmp_path, monkeypatch, capsys, case):
    env, _ = _board_env(tmp_path, monkeypatch)
    if case == "no_file":
        env.unlink()
    elif case == "no_key":
        env.write_text("OTHER=1\n", encoding="utf-8")
    elif case == "open_mode":
        env.chmod(0o644)
    else:
        def boom(link, timeout=60):
            raise OSError(f"cannot reach {link}")
        monkeypatch.setattr(m, "_fetch_bearer", boom)
    ws, argv = _agy_argv(tmp_path, monkeypatch)        # still starts
    cfg = Path(argv[argv.index("--add-dir") + 1]) / ".agents" / "plugins" / "study" / "mcp_config.json"
    assert json.loads(cfg.read_text()) == {"mcpServers": {}}
    out = capsys.readouterr()
    assert out.out.count("Tutor Board ist unter agy aus") == 1 and "BOARD_LINK" in out.out
    assert "L1NK" not in out.out + out.err


def _agy_files(base):
    return {p: p.read_text(encoding="utf-8", errors="replace") for p in Path(base).rglob("*")
            if p.is_file() and not p.is_symlink()}


@pytest.mark.parametrize("extra", [[], ["--auftrag", "Nur Aufgabe 3"], ["--new-mode"]])
def test_agy_dry_run_fetches_no_token_and_writes_none(tmp_path, monkeypatch, capsys, extra):
    """`--dry-run` under agy: no network for the board, no token on disk, and the
    output says the board entry is left out."""
    _, calls = _board_env(tmp_path, monkeypatch)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    ws = _courses(tmp_path, "a")[0]
    m._register_workspace(ws)
    monkeypatch.setattr(sys, "argv", ["study", "--engine", "gemini", "--dry-run", *extra, ws])
    assert m.main() == 0
    assert calls == []
    assert not any("T0KEN" in text for text in _agy_files(m._prompt_dir()).values())
    out = capsys.readouterr().out
    assert "agy" in out and "Tutor-Board-Eintrag" in out
    assert "Tutor Board ist unter agy aus" not in out


@pytest.mark.parametrize("flags", [["--begleiter"], ["--quickie"], ["--gaertner"], ["--add"]])
def test_agy_dry_run_of_the_session_modes_launches_nothing(tmp_path, monkeypatch, capsys, flags):
    """`--dry-run` with --begleiter, --quickie, --gaertner or --add only shows the
    launch: no token, no exec, no konsole, no Quickie counted."""
    _, calls = _board_env(tmp_path, monkeypatch)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    ws = _courses(tmp_path, "a")[0]
    m._register_workspace(ws)
    seeded = m._load_registry()
    seeded["quickies"] = {"last": "2020-01-01", "streak": 3, "total": 7}
    m._save_registry(seeded)
    before = m._load_registry()
    def fail(*a, **k):
        raise AssertionError("a dry run must not start a session")
    monkeypatch.setattr(m, "_fetch_bearer", fail)
    monkeypatch.setattr(m, "_exec_or_konsole", fail)
    monkeypatch.setattr(m.os, "execvpe", fail)
    monkeypatch.setattr(m.subprocess, "Popen", fail)
    monkeypatch.setattr(sys, "argv", ["study", "--engine", "gemini", "--dry-run", *flags])
    assert m.main() == 0
    assert calls == []
    assert not any("T0KEN" in text for text in _agy_files(m._prompt_dir()).values())
    out = capsys.readouterr().out
    assert "konsole --workdir" in out and "Tutor-Board-Eintrag" in out
    assert m._load_registry()["quickies"] == before["quickies"] == {"last": "2020-01-01", "streak": 3, "total": 7}


def test_agy_dry_run_leaves_a_running_session_s_board_config_alone(tmp_path, monkeypatch, capsys):
    _, calls = _board_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m, "ENGINE", "gemini")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    ws = _courses(tmp_path, "a")[0]
    m._register_workspace(ws)
    argv = m._build_argv(ws)                                # a real launch: token in the file
    cfg = Path(argv[argv.index("--add-dir") + 1]) / ".agents" / "plugins" / "study" / "mcp_config.json"
    before = cfg.read_text(encoding="utf-8")
    assert "T0KEN-abc" in before
    monkeypatch.setattr(sys, "argv", ["study", "--engine", "gemini", "--dry-run", ws])
    assert m.main() == 0
    assert [d.name for d in m._prompt_dir().glob("agy-*")] == [cfg.parents[3].name]   # same folder
    assert cfg.read_text(encoding="utf-8") == before and calls == ["https://example.invalid/L1NK"]


def test_stale_agy_session_folders_go_after_a_day(tmp_path, monkeypatch):
    import os, time
    base = m._prompt_dir()
    old, fresh, foreign = base / ("agy-" + "a" * 16), base / ("agy-" + "b" * 16), base / "agy-mine"
    for d in (old, fresh, foreign):
        d.mkdir()
    past = time.time() - 25 * 3600
    for d in (old, foreign):
        os.utime(d, (past, past))
    m._prompt_dir()
    assert not old.exists() and fresh.exists() and foreign.exists()


def test_gemini_launch_without_course_md_has_no_gemini_md(tmp_path, monkeypatch):
    _, argv = _agy_argv(tmp_path, monkeypatch, with_md=False)
    assert not (Path(argv[argv.index("--add-dir") + 1]) / "GEMINI.md").exists()


def test_gemini_models_and_effort(tmp_path, monkeypatch):
    ws, _ = _agy_argv(tmp_path, monkeypatch)
    def argv():
        return m._backend_launch("p", ws)
    m._set_model("neon"); m._set_effort("max")               # an old registry: neon is Helium now
    assert m._current_model() == "gemini"
    a = argv()
    assert a[a.index("--model") + 1] == "gemini-helium" and a[a.index("--effort") + 1] == "xhigh"
    m._set_effort("low")
    assert argv()[argv().index("--effort") + 1] == "low"
    m._set_model("standard")                                 # agy's own settings decide
    a = argv()
    assert "--model" not in a and "--effort" not in a and "--settings" in a
    m._set_model("gemini-4-carbon")                          # a raw id: model only
    a = argv()
    assert a[a.index("--model") + 1] == "gemini-4-carbon" and "--effort" not in a
    m._set_model("fable")                                    # not offered under gemini
    assert m._current_model() == m.AGY_DEFAULT_MODEL


def test_gemini_budget_helper_moves_the_model(tmp_path, monkeypatch):
    ws, _ = _agy_argv(tmp_path, monkeypatch)
    helper = tmp_path / "budget.py"
    helper.write_text("def pick(model, effort):\n"
                      "    return ('cheap-low', 'low') if model.startswith('gemini') else (model, effort)\n")
    monkeypatch.setenv("STUDY_AGY_BUDGET_HELPER", str(helper))
    m._set_model("gemini"); m._set_effort("xhigh")
    a = m._backend_launch("p", ws)
    assert a[a.index("--model") + 1] == "cheap-low" and a[a.index("--effort") + 1] == "low"
    m._set_model("standard")                                 # agy's own model counts as Gemini
    a = m._backend_launch("p", ws)
    assert a[a.index("--model") + 1] == "cheap-low"
    helper.write_text("def pick(model, effort):\n    raise OSError('offline')\n")
    a = m._backend_launch("p", ws)                           # a failing helper changes nothing
    assert "--model" not in a


def test_gemini_opening_message_uses_dash_i(monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "gemini")
    assert m._opening_args("hallo") == ["-i", "hallo"]


def test_gemini_model_list_and_add_model(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "gemini")
    assert m._available_models() == ["gemini", "carbon", "standard"]
    assert m._model_label("standard") == "agy-Standard"
    assert m._add_model("gemini-helium-high") == "gemini-helium-high"
    assert m._available_models()[-1] == "gemini-helium-high"
    assert m._current_model() == "gemini-helium-high"
    assert m._add_model("gemini-helium") == "gemini-helium"  # a built-in id is not listed twice
    assert m._extra_models() == ["gemini-helium-high"]
    with pytest.raises(ValueError):
        m._add_model("nodashes")
    with pytest.raises(ValueError):
        m._add_model("not a model")


def test_gemini_command_name_and_default_engine(monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "gemini")
    assert m._command_name() == "openstudy"
    monkeypatch.delenv("STUDY_ENGINE", raising=False)
    monkeypatch.setattr(m, "_has_opencode", lambda: False)
    monkeypatch.setattr(m, "_has_claude", lambda: False)
    monkeypatch.setattr(m, "_has_agy", lambda: True)
    assert m._initial_engine() == "gemini"
    monkeypatch.setenv("STUDY_ENGINE", "gemini")
    monkeypatch.setattr(m, "_has_opencode", lambda: True)
    assert m._initial_engine() == "gemini"


# --- the opencode prompt directory ----------------------------------------------------

def test_the_prompt_dir_is_private_and_stale_files_go(tmp_path, monkeypatch):
    import os, time
    run = tmp_path / "run"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    base = m._prompt_dir()
    assert base == run / "study" and (base.stat().st_mode & 0o077) == 0
    old, new = base / "prompt-old.md", base / "prompt-new.md"
    old.write_text("x"); new.write_text("y")
    past = time.time() - m._PROMPT_KEEP_SECONDS - 60
    os.utime(old, (past, past))
    m._prompt_dir()
    assert not old.exists() and new.exists()


def test_a_prompt_dir_that_is_not_ours_is_not_used(tmp_path, monkeypatch):
    run = tmp_path / "run"
    (run / "study").mkdir(parents=True, mode=0o755)
    (run / "study").chmod(0o755)                    # open to other users
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    base = m._prompt_dir()
    assert base != run / "study" and (base.stat().st_mode & 0o077) == 0


def test_a_symlinked_prompt_dir_is_not_used(tmp_path, monkeypatch):
    run = tmp_path / "run"; run.mkdir()
    elsewhere = tmp_path / "elsewhere"; elsewhere.mkdir(mode=0o700)
    (run / "study").symlink_to(elsewhere)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    assert m._prompt_dir() != run / "study"


def test_an_unreadable_source_postpones_the_migration(tmp_path, capsys):
    shared = _write(tmp_path / "courses.json", {"workspaces": ["/c"]})
    broken = tmp_path / "broken.json"; broken.write_text("{", encoding="utf-8")   # mid-sync
    data = m._migrate_legacy({"workspaces": ["/a"], "model": "sonnet"},
                             {"courses": shared, "openstudy": broken})
    assert "migrated" not in data and data["workspaces"] == ["/a"] and data["model"] == "sonnet"
    assert not m._registry_path().exists()                  # nothing written, no marker
    assert "nicht lesbar" in capsys.readouterr().err
    broken.write_text(json.dumps({"workspaces": ["/b"]}), encoding="utf-8")   # sync finished
    data = m._migrate_legacy({"workspaces": ["/a"], "model": "sonnet"},
                             {"courses": shared, "openstudy": broken})
    assert data["workspaces"] == ["/a", "/c", "/b"] and data["migrated"]


def test_saving_before_the_migration_ran_does_not_set_the_marker(tmp_path):
    m._save_registry({"workspaces": ["/a"], "default": None})
    assert "migrated" not in json.loads(m._registry_path().read_text())


def test_a_warning_is_printed_once_per_run(tmp_path, capsys):
    m._registry_path().write_text("{", encoding="utf-8")
    for _ in range(3):
        m._load_registry()
    assert capsys.readouterr().err.count("nicht lesbar") == 1


@pytest.mark.parametrize("engine", ["claude", "opencode"])
def test_a_postponed_migration_loses_no_settings(tmp_path, monkeypatch, engine):
    monkeypatch.setattr(m, "ENGINE", engine)
    broken = tmp_path / "broken.json"; broken.write_text("{", encoding="utf-8")
    _write(m._registry_path(), {"workspaces": ["/a"], "model": "sonnet", "effort": "high",
                                "medium": "board"})
    monkeypatch.setattr(m, "_legacy_sources", lambda: {"openstudy": broken})
    data = m._load_registry()                       # postponed
    if engine == "claude":
        assert (data["model"], data["medium"]) == ("sonnet", "board")
    else:
        assert "model" not in data                  # not claude's setting to show
        data["model"] = "fable"
    m._save_registry(data)                          # what run_menu does right after loading
    on_disk = json.loads(m._registry_path().read_text())
    assert (on_disk["model"], on_disk["effort"], on_disk["medium"]) == ("sonnet", "high", "board")
    assert "migrated" not in on_disk
    broken.write_text(json.dumps({"workspaces": []}), encoding="utf-8")     # the sync finished
    monkeypatch.setattr(m, "ENGINE", "claude")
    data = m._load_registry()
    assert (data["model"], data["effort"], data["medium"]) == ("sonnet", "high", "board")
    if engine == "opencode":
        monkeypatch.setattr(m, "ENGINE", "opencode")
        assert m._load_registry()["model"] == "fable"


def test_the_registry_is_saved_again_once_it_is_readable(tmp_path):
    reg = m._registry_path()
    reg.write_text("{", encoding="utf-8")
    m._save_registry(m._load_registry())
    assert reg.read_text(encoding="utf-8") == "{"
    reg.write_text(json.dumps({"workspaces": ["/a"]}), encoding="utf-8")    # repaired
    data = m._load_registry()
    data["default"] = "/a"
    m._save_registry(data)
    assert m._load_registry()["default"] == "/a"


# --- the course list file (courses.py) -----------------------------------------------

import courses as cl  # noqa: E402


def _list_file(tmp_path):
    return cl.file_path(tmp_path)


def test_courses_are_stored_beside_the_courses_and_not_in_the_registry(tmp_path):
    a, b = _courses(tmp_path, "a", "b")
    m._register_workspace(a); m._register_workspace(b)
    assert [c["path"] for c in json.loads(_list_file(tmp_path).read_text())["courses"]] == ["a", "b"]
    assert json.loads(m._registry_path().read_text())["workspaces"] == []
    assert m._load_registry()["workspaces"] == [str(Path(a).resolve()), str(Path(b).resolve())]


def test_an_old_registry_moves_its_courses_into_the_file_once(tmp_path):
    a, b = _courses(tmp_path, "a", "b")
    _write(m._registry_path(), {"workspaces": [a, b], "default": b, "migrated": True,
                                "engines": {"claude": {"model": "sonnet"}}})
    data = m._load_registry()
    assert data["workspaces"] == [a, b] and data["default"] == b and data["model"] == "sonnet"
    on_disk = json.loads(m._registry_path().read_text())
    assert on_disk["workspaces"] == [] and on_disk["engines"]["claude"]["model"] == "sonnet"
    assert on_disk["default"] == cl.make_id("b")                   # stored as an id
    assert m._registry_path().with_name("registry.json.pre-courses").exists()
    # once: a course removed afterwards is not brought back by the old list
    data["workspaces"].remove(a)
    m._save_registry(data)
    assert m._load_registry()["workspaces"] == [b]


def test_the_root_is_guessed_once_for_an_existing_install(tmp_path, monkeypatch):
    monkeypatch.delenv("STUDY_ROOT")
    sub = tmp_path / "Studium"; (sub / "S" / "a").mkdir(parents=True); (sub / "L" / "b").mkdir(parents=True)
    _write(m._registry_path(), {"workspaces": [str(sub / "S" / "a"), str(sub / "L" / "b")],
                                "migrated": True})
    m._load_registry()
    assert cl.read_root(None) == str(sub.resolve())
    assert [c["path"] for c in json.loads(cl.file_path(sub).read_text())["courses"]] == ["S/a", "L/b"]


def test_adding_a_course_without_a_root_names_the_setting(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("STUDY_ROOT")
    a = _courses(tmp_path, "a")[0]
    monkeypatch.setattr(sys, "argv", ["study", "--register", a])
    assert m.main() == 1
    err = capsys.readouterr().err
    assert "STUDY_ROOT" in err and "--set-root" in err
    assert not cl.file_path(tmp_path).exists()


def test_set_root_then_a_course_can_be_added(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("STUDY_ROOT")
    a = _courses(tmp_path, "a")[0]
    monkeypatch.setattr(sys, "argv", ["study", "--set-root", str(tmp_path)])
    assert m.main() == 0
    m._register_workspace(a)
    assert [c["path"] for c in json.loads(cl.file_path(tmp_path).read_text())["courses"]] == ["a"]


def test_the_default_is_stored_as_an_id_and_follows_a_moved_course(tmp_path):
    a, b = _courses(tmp_path, "a", "b")
    m._register_workspace(a); m._register_workspace(b, make_default=True)
    assert json.loads(m._registry_path().read_text())["default"] == cl.make_id("b")
    doc = json.loads(cl.file_path(tmp_path).read_text())
    doc["courses"][1]["path"] = "b_renamed"                         # moved by hand
    cl.file_path(tmp_path).write_text(json.dumps(doc))
    assert m._load_registry()["default"] == str((tmp_path / "b_renamed").resolve())


def test_a_stale_session_cannot_bring_back_a_removed_course(tmp_path):
    a, b, c = _courses(tmp_path, "a", "b", "c")
    for ws in (a, b):
        m._register_workspace(ws)
    stale = m._load_registry()                       # a menu opened an hour ago
    m._unregister_workspace(a)                       # removed elsewhere meanwhile
    m._register_workspace(c)                         # and another added
    stale["default"] = b
    m._save_registry(stale)                          # the stale menu saves a setting
    assert [Path(w).name for w in m._load_registry()["workspaces"]] == ["b", "c"]


def test_a_session_applies_only_its_own_changes(tmp_path):
    a, b, c = _courses(tmp_path, "a", "b", "c")
    m._register_workspace(a)
    mine = m._load_registry()
    m._register_workspace(b)                         # a sibling adds while my menu is open
    mine["workspaces"].append(str(Path(c).resolve()))
    m._save_registry(mine)
    assert [Path(w).name for w in m._load_registry()["workspaces"]] == ["a", "b", "c"]


def test_an_unreadable_list_blocks_course_edits_but_not_settings(tmp_path, capsys):
    a, b = _courses(tmp_path, "a", "b")
    m._register_workspace(a)
    cl.file_path(tmp_path).write_text('{"version": 1, "courses": [', encoding="utf-8")
    data = m._load_registry()
    assert data["workspaces"] == [] and "nicht lesbar" in capsys.readouterr().err
    data["model"] = "sonnet"
    m._save_registry(data)                           # settings still save
    assert json.loads(m._registry_path().read_text())["engines"]["claude"]["model"] == "sonnet"
    data["workspaces"].append(str(Path(b).resolve()))
    with pytest.raises(cl.CoursesError):
        m._save_registry(data)
    assert cl.file_path(tmp_path).read_text(encoding="utf-8") == '{"version": 1, "courses": ['


def test_a_conflict_copy_is_shown_in_the_menu_header_and_by_list(tmp_path, capsys, monkeypatch):
    a = _courses(tmp_path, "a")[0]
    m._register_workspace(a)
    assert m._conflict_banner_lines() == []
    conflict = cl.file_path(tmp_path).parent / "courses.sync-conflict-20261031-181500-ABCDEFG.json"
    conflict.write_text("{}", encoding="utf-8")
    (text, severity), = m._conflict_banner_lines()
    assert "Sync-Konflikt" in text and conflict.name in text and severity == "hot"
    monkeypatch.setattr(sys, "argv", ["study", "--list"])
    assert m.main() == 0
    assert conflict.name in capsys.readouterr().out
    assert [Path(w).name for w in m._load_registry()["workspaces"]] == ["a"]   # not merged


def test_the_material_root_is_the_study_root(tmp_path, monkeypatch):
    assert m._material_root() == str(tmp_path)
    monkeypatch.delenv("STUDY_ROOT")
    assert m._material_root() == str(Path.home())


def test_comparing_courses_ignores_the_spelling_of_the_path(tmp_path):
    a = _courses(tmp_path, "a")[0]
    m._register_workspace(a)
    m._register_workspace(str(Path(a) / ".." / "a"))
    assert len(m._load_registry()["workspaces"]) == 1
    assert m._unregister_workspace(a + "/")
    assert m._load_registry()["workspaces"] == []


def test_the_default_keeps_the_id_the_file_already_has(tmp_path):
    a = _courses(tmp_path, "a")[0]
    cl.apply(tmp_path, add=[{"id": "chost-a", "name": "a", "path": "a"}])   # written by another host
    m._register_workspace(a, make_default=True)                         # same path: add is a no-op
    assert json.loads(m._registry_path().read_text())["default"] == "chost-a"
    assert m._load_registry()["default"] == str(Path(a).resolve())


def test_the_move_of_an_old_list_keeps_existing_ids_for_the_default(tmp_path):
    a = _courses(tmp_path, "a")[0]
    cl.apply(tmp_path, add=[{"id": "chost-a", "name": "a", "path": "a"}])
    _write(m._registry_path(), {"workspaces": [a], "default": a, "migrated": True})
    assert m._load_registry()["default"] == str(Path(a).resolve())
    assert json.loads(m._registry_path().read_text())["default"] == "chost-a"


def test_a_second_host_finds_the_list_through_the_registry_hint(tmp_path, monkeypatch, capsys):
    a = _courses(tmp_path, "a")[0]
    m._register_workspace(a)                                    # the first host
    hint = json.loads(m._registry_path().read_text())["root_hint"]
    assert hint == m._tilde(str(tmp_path))
    monkeypatch.delenv("STUDY_ROOT")
    monkeypatch.setenv("STUDY_CONFIG_DIR", str(tmp_path / "other-host"))   # no host.json there
    monkeypatch.setattr(m, "_tilde", lambda p: p)
    data = m._load_registry()
    assert data["workspaces"] == [str(Path(a).resolve())]
    assert cl.read_root(None) == str(tmp_path)
    assert "Registry-Hinweis" in capsys.readouterr().err


def test_a_host_without_a_root_says_so_instead_of_showing_an_empty_menu(tmp_path, monkeypatch, capsys):
    a = _courses(tmp_path, "a")[0]
    m._register_workspace(a)
    monkeypatch.delenv("STUDY_ROOT")
    monkeypatch.setenv("STUDY_CONFIG_DIR", str(tmp_path / "other-host"))
    raw = json.loads(m._registry_path().read_text()); raw["root_hint"] = "~/nowhere/Studium"
    m._registry_path().write_text(json.dumps(raw))
    data = m._load_registry()
    assert data["workspaces"] == []
    (text, severity), = m._course_error_lines(data)
    assert "STUDY_ROOT" in text and "--set-root" in text and severity == "hot"
    monkeypatch.setattr(sys, "argv", ["study", "--list"])
    assert m.main() == 0
    assert "--set-root" in capsys.readouterr().out


def test_set_root_updates_the_hint_other_hosts_use(tmp_path, monkeypatch):
    a = _courses(tmp_path, "a")[0]
    m._register_workspace(a)
    elsewhere = tmp_path / "elsewhere"; elsewhere.mkdir()
    monkeypatch.setattr(sys, "argv", ["study", "--set-root", str(elsewhere)])
    assert m.main() == 0
    assert json.loads(m._registry_path().read_text())["root_hint"] == m._tilde(str(elsewhere.resolve()))


def test_the_first_move_records_the_hint(tmp_path):
    a = _courses(tmp_path, "a")[0]
    _write(m._registry_path(), {"workspaces": [a], "migrated": True})
    m._load_registry()
    assert json.loads(m._registry_path().read_text())["root_hint"] == m._tilde(str(tmp_path))


def test_opencode_registers_the_tutor_board_mcp(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "opencode")
    ws = _courses(tmp_path, "a")[0]
    cfg = json.loads(m._build_argv(ws)[1].split("=", 1)[1])
    entry = cfg["mcp"]["servers"][m.BOARD_MCP_NAME]
    assert entry == {"type": "remote", "url": m.BOARD_MCP_URL}   # no "enabled", OAuth not disabled
    monkeypatch.setenv("STUDY_BOARD_MCP_URL", "https://example.invalid/mcp")
    cfg = json.loads(m._build_argv(ws)[1].split("=", 1)[1])
    assert cfg["mcp"]["servers"][m.BOARD_MCP_NAME]["url"] == "https://example.invalid/mcp"


def test_claude_launch_has_its_own_board_entry_and_no_opencode_board_text(tmp_path, monkeypatch):
    """Claude Code gets the board as its own MCP entry (one-click sign-in over a
    redirect to this computer) and hides the claude.ai connector of the same
    service, but never an address equal to the entry's own."""
    monkeypatch.setattr(m, "ENGINE", "claude")
    monkeypatch.setenv("STUDY_MEDIUM", "board")
    ws = _courses(tmp_path, "a")[0]
    argv = m._build_argv(ws)
    assert argv[0] == "claude"
    entry = json.loads(argv[argv.index("--mcp-config") + 1])
    assert entry == {"mcpServers": {m.BOARD_MCP_NAME: {"type": "http", "url": m.BOARD_MCP_URL}}}
    hidden = json.loads(argv[argv.index("--settings") + 1])["deniedMcpServers"]
    assert hidden == [{"serverUrl": "https://beta.probable.work/mcp"}]
    # both flags take several values: a flag follows each, so neither eats the opening message
    assert argv[argv.index("--mcp-config") + 2].startswith("--")
    assert argv[argv.index("--settings") + 2].startswith("--")
    monkeypatch.setenv("STUDY_BOARD_MCP_URL", "https://beta.probable.work/mcp")
    args = m._claude_board_args()
    assert json.loads(args[args.index("--settings") + 1])["deniedMcpServers"] == [
        {"serverUrl": "https://board.probable.work/mcp"}]
    monkeypatch.delenv("STUDY_BOARD_MCP_URL")
    assert "/mcps" not in m._assemble_begleiter_prompt()
    assert "/mcps" not in m.opening_message_begleiter([ws])


def test_claude_puts_the_board_login_hint_first(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "claude")
    monkeypatch.setenv("STUDY_MEDIUM", "board")
    ws = _courses(tmp_path, "a")[0]
    hint = m._board_login_hint()
    assert "/mcp," in hint and m.BOARD_MCP_NAME in hint and "Allow" in hint and "warten" in hint
    assert "claude.ai" not in hint
    assert "erste Zeile" in m._assemble_begleiter_prompt()
    assert hint in m._assemble_begleiter_prompt()
    assert hint in m.opening_message_begleiter([ws])


def test_opencode_tells_the_user_to_log_in_via_mcps(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "opencode")
    monkeypatch.setenv("STUDY_MEDIUM", "board")
    ws = _courses(tmp_path, "a")[0]
    opening = m.opening_message_begleiter([ws])
    assert "/mcps" in opening and "Teilen-Menü" in opening
    assert "nie den Board-Link im Chat" in opening
    prompt = m._assemble_begleiter_prompt()
    assert "wait_url" in prompt and "renew" in prompt and "keinen eigenen Shell-Client" in prompt
    monkeypatch.setenv("STUDY_MEDIUM", "xournalpp")
    assert "wait_url" not in m._assemble_begleiter_prompt()


def test_board_template_has_the_review_wait_and_key_rules():
    text = (HERE / "templates" / "media" / "board.md").read_text(encoding="utf-8")
    assert "endet kein Turn ohne laufenden Wait" in text
    assert "im Board-Chat gar nichts" in text
    assert "nur Felder\n  mit Schlüssel" in text or "zählt nur Felder" in text
    assert "ganze** Aufgabe fehlerfrei" in text and "ersten Satz" in text
    assert "Freitext-Antworten" in text and "ohne Schlüssel" in text


def test_media_prefer_original_figures_and_night_runs_only_name_them():
    """User 2026-12-20: figures from the course material come before own sketches.
    The cutting steps need a shell, so the unattended prompt must not carry them: its
    model names file, page and box, and the script cuts."""
    import wochenvorbereitung as wv
    board = (HERE / "templates" / "media" / "board.md").read_text(encoding="utf-8")
    xournal = (HERE / "templates" / "media" / "xournalpp.md").read_text(encoding="utf-8")
    assert "Erste Wahl für das stehende Bild" in board and "## Originalbild ausschneiden" in board
    assert "erste Wahl ist eine Abbildung aus dem Kursmaterial" in xournal
    prompt = wv.build_system_prompt(board)
    assert "Erste Wahl für das stehende Bild" in prompt and "Original offen" in prompt
    assert "pdftoppm" not in prompt and '"abbildungen"' in prompt and "Bild-Id aus dem Auftrag" in prompt


# ---- launcher icon --------------------------------------------------------
def test_refresh_icon_writes_next_to_the_registry_and_counts_courses(tmp_path):
    ws = tmp_path / "kurs"
    ws.mkdir()
    (ws / "todo.md").write_text("Fortschritt: 9/20 Häppchen\n", encoding="utf-8")
    m._save_registry({"default": None, "workspaces": [str(ws)]})
    path = m.refresh_icon()
    assert path == tmp_path / "icon.svg" and path.exists()
    assert path.read_text(encoding="utf-8").count('r="6" fill=') == 1


def test_refresh_icon_never_raises(monkeypatch):
    monkeypatch.setattr(m.course_icon, "write_icon", lambda *a, **k: 1 / 0)
    assert m.refresh_icon() is None


def test_a_course_name_other_than_its_folder_is_the_menu_label(tmp_path):
    a, b = _courses(tmp_path, "AMW_I", "Chemie")
    cl.apply(tmp_path, add=[{"id": "c1", "name": "AMW I – Polymere, Metalle", "path": "AMW_I"},
                            {"id": "c2", "name": "Chemie", "path": "Chemie"}])
    data = m._load_registry()
    assert m._course_label(data, a) == "AMW I – Polymere, Metalle   (AMW_I)"
    assert m._course_label(data, b) == b                    # same as the folder: path as before
    m._save_registry(data)
    assert "_course_labels" not in json.loads(m._registry_path().read_text())


def test_daily_mode_launch_and_done(tmp_path, monkeypatch, spawns, capsys):
    """A due daily mode gets the done command in its opening message and is not
    autostarted again right after the launch; `--mode-done` closes it for the day."""
    (a,) = _courses(tmp_path, "Physik")
    data = m._load_registry()
    data["workspaces"].append(a)
    m._save_mode(data, "Tag", "Bereite den Tag vor")
    m._set_mode_field(data, "Tag", daily=True)
    m._save_registry(data)
    assert m._due_mode(m._load_registry())["name"] == "Tag"
    m._launch_custom(data, "Bereite den Tag vor", None, inline=True, mode="Tag")
    assert "--mode-done Tag" in " ".join(spawns["exec"][-1])
    data = m._load_registry()
    tag = m._find_mode(data, "Tag")
    assert m._mode_due(tag) and m._mode_running(tag) and m._due_mode(data) is None
    later = datetime.datetime.now() + datetime.timedelta(minutes=m._MODE_RUNNING_MIN + 1)
    assert m._due_mode(data, now=later)["name"] == "Tag"       # cut off: due again
    m._launch_custom(data, "nur heute anders", None, inline=True)       # one-off: no command
    assert "--mode-done" not in " ".join(spawns["exec"][-1])
    monkeypatch.setattr(sys, "argv", ["studyclaude", "--mode-done", "fehlt"])
    assert m.main() == 1
    monkeypatch.setattr(sys, "argv", ["studyclaude", "--mode-done", "Tag"])
    assert m.main() == 0
    data = m._load_registry()
    assert not m._mode_due(m._find_mode(data, "Tag")) and m._due_mode(data, now=later) is None
    m._launch_custom(data, "Bereite den Tag vor", None, inline=True, mode="Tag")
    assert "--mode-done" not in " ".join(spawns["exec"][-1])   # done today: plain Auftrag


def test_mode_builder_asks_first_and_the_session_saves(tmp_path, monkeypatch, spawns, capsys):
    """A mode is created in a session that asks, not typed into the menu: the user
    answers one open question first, proposals and pick-lists come after it; the
    opening carries that interview and the save command, no Auftrag;
    `--save-mode` takes the instruction from stdin and keeps a replaced mode's
    daily state; `s` on a saved row revises that mode."""
    a, b = _courses(tmp_path, "Physik", "Chemie")
    data = m._load_registry()
    data["workspaces"] += [a, b]
    m._save_mode(data, "Tag", "Bereite den Tag vor")
    m._set_mode_field(data, "Tag", daily=True)
    m._save_registry(data)
    opening = m.opening_message_mode_builder(data)
    assert "<auftrag>" not in opening
    step1, step2 = opening.split("\n2. ")[0], opening.split("\n2. ")[1].split("\n3. ")[0]
    assert "frag mich als normalen Text im Chat" in step1 and "Schlag hier noch nichts vor" in step1
    assert "Vorschläge" not in step1 and "Geh von meiner Antwort aus" in step2
    assert "Vorschläge" in step2 and "Antworten zur Auswahl" in step2
    assert "--save-mode 'NAME' <<'ANLEITUNG'" in opening and "„Tag“ (alle Kurse)" in opening
    assert f"### Physik — {a}" in opening                    # the path a course mode needs
    bound = m.opening_message_mode_builder(data, a)
    assert f"--save-mode 'NAME' {a} <<'ANLEITUNG'" in bound
    assert f"### Physik — {a}" in bound and "### Chemie" not in bound   # this course's state only
    revise = m.opening_message_mode_builder(data, revise="Tag")
    assert "Ich will den Modus „Tag“ ändern" in revise and "--save-mode 'NAME' --replaces Tag <<" in revise
    assert "Schlag hier noch nichts vor" in revise.split("\n2. ")[0]
    assert "legt der User einen eigenen Modus an" in m._assemble_custom_prompt(building=True)
    assert "<auftrag>" in m._assemble_custom_prompt()
    m._launch_mode_builder(data, None, inline=True)
    assert "--save-mode" in " ".join(spawns["exec"][-1])
    m._launch_mode_builder(data, a, inline=True)
    assert spawns["cwd"] == a

    def save(argv, stdin):
        monkeypatch.setattr(sys, "argv", ["studyclaude", "--save-mode", *argv])
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        return m.main()
    assert save(["Sim"], "") == 1 and save(["  "], "Text") == 1
    assert save(["Sim", str(tmp_path / "fehlt")], "Text") == 1
    assert m._find_mode(m._load_registry(), "Sim") is None
    assert save(["Sim", a], "Ziel: 30 min Klausursimulation.\n1. Aufgaben wählen.\n") == 0
    assert save(["Sim", "--replaces", "Tag"], "Text") == 1       # a rename never swallows another mode
    assert m._find_mode(m._load_registry(), "Tag")["text"] == "Bereite den Tag vor"
    assert save(["Morgen", "--replaces", "Tag"], "Neu: bereite die Tabs für heute vor.") == 0
    assert "„Morgen“ ersetzt" in capsys.readouterr().out
    data = m._load_registry()
    sim, tag = m._find_mode(data, "Sim"), m._find_mode(data, "Morgen")
    assert m._mode_course(data, sim) == a and sim["text"].endswith("1. Aufgaben wählen.")
    assert tag["text"].startswith("Neu:") and tag["daily"] and tag["course"] is None
    assert [x["name"] for x in m._saved_modes(data)] == ["Morgen", "Sim"]   # renamed in place

    # --dry-run shows the launch and starts nothing, for the builder and for an Auftrag
    launched = len(spawns["exec"])
    for flags in (["--new-mode"], ["--auftrag", "Nachbereitung"]):
        monkeypatch.setattr(sys, "argv", ["studyclaude", *flags, "--dry-run"])
        assert m.main() == 0 and "konsole --workdir" in capsys.readouterr().out
    assert len(spawns["exec"]) == launched and not spawns["popen"]

    # the menu: the mode row and `s` start the builder, nothing is typed
    import collections
    monkeypatch.setattr(curses, "curs_set", lambda _: None)
    monkeypatch.setattr(m, "_init_colors", lambda: collections.defaultdict(int))
    monkeypatch.setattr(m, "_available_models", lambda: ["opus"])
    monkeypatch.setattr(m, "_exam_banner_lines", lambda: [])
    monkeypatch.setattr(m.time, "monotonic", lambda: 0.0)
    menu = {"workspaces": [a], "default": m._BEGLEITER_SENTINEL, "saved_modes": [sim]}
    down = curses.KEY_DOWN
    def keys(*seq):
        return m._menu_loop(MockCursesScreen(list(seq)), menu)
    assert keys(down, down, 10) == ("mode_new", (None, None))
    assert keys(*[down] * 4, ord("s")) == ("mode_new", (a, "Sim"))        # the ↳ row: revise
    assert keys(*[down] * 5, ord("s")) == ("mode_new", (a, None))         # the course row
    # the Gärtner is a ↳ row: Enter starts it, Space marks its focus, `d` and `g` do nothing on it
    assert keys(*[down] * 3, ord("d"), ord("g"), 10) == ("gaertner", [])
    assert keys(*[down] * 3, 32, down, down, 32, 10) == ("gaertner", [a])
    assert keys(*[down] * 3, 32, 27, ord("q")) == ("quit", None)
    assert menu["default"] == m._BEGLEITER_SENTINEL



@pytest.mark.parametrize("loop", ["_menu_loop", "_menu_loop_tui"])
def test_a_new_default_leaves_no_start_mark_on_the_old_one(tmp_path, monkeypatch, loop):
    import collections
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    monkeypatch.setattr(curses, "curs_set", lambda _: None)
    monkeypatch.setattr(m, "_init_colors", lambda: collections.defaultdict(int))
    monkeypatch.setattr(m, "_available_models", lambda full=False: ["opus", "sonnet"])
    monkeypatch.setattr(m, "_exam_banner_lines", lambda: [])
    monkeypatch.setattr(m, "_detect_backends", lambda: {"opencode": True, "claude": True, "gemini": False})
    monkeypatch.setattr(m, "ENGINE", "claude")
    monkeypatch.setattr(m.time, "monotonic", lambda: 0.0)
    menu = {"workspaces": [a, b], "default": a, "saved_modes": []}
    screen = MockCursesScreen([curses.KEY_DOWN, ord("d"), 27, ord("q"), ord("q")], (60, 120))
    getattr(m, loop)(screen, menu)
    assert menu["default"] == b
    text = [line for _, _, line, _ in screen.rendered_lines]
    assert any("★ Standard" in line for line in text)
    assert not any("startet heute zuerst" in line for line in text)


def test_tui_menu_gives_the_same_results_without_letter_keys(tmp_path, monkeypatch):
    import collections
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    monkeypatch.setattr(curses, "curs_set", lambda _: None)
    monkeypatch.setattr(m, "_init_colors", lambda: collections.defaultdict(int))
    monkeypatch.setattr(m, "_available_models", lambda full=False: ["opus", "sonnet"])
    monkeypatch.setattr(m, "_exam_banner_lines", lambda: [])
    monkeypatch.setattr(m, "_detect_backends", lambda: {"opencode": True, "claude": True, "gemini": False})
    monkeypatch.setattr(m, "ENGINE", "claude")
    monkeypatch.setattr(m.time, "monotonic", lambda: 0.0)
    menu = {"workspaces": [a, b], "default": a, "saved_modes": []}
    up, down, right, enter, esc = curses.KEY_UP, curses.KEY_DOWN, curses.KEY_RIGHT, 10, 27
    def keys(*seq):          # q at the end: a miscounted sequence quits instead of hanging
        return m._menu_loop_tui(MockCursesScreen(list(seq) + [esc, esc, ord("q")], (60, 120)), menu)
    # focus starts on the default course: Enter starts it, → lists the other actions
    assert keys(enter) == ("launch", a)
    assert keys(down, enter) == ("launch", b)
    assert keys(right, down, down, down, enter, down, down, enter) == ("gaertner", [a])
    assert keys(right, down, down, enter) == ("mode_new", (a, None))
    # the setting rows above the list open a list to pick from
    to_backend = [up] * 9          # Begleiter, Quickie, Eigener Modus, Gärtner, then five settings
    assert keys(*to_backend, enter, up, enter) == ("engine", "opencode")
    assert keys(*to_backend, enter, down, enter) == ("quit", None)   # agy is missing: a hint
    assert keys(*to_backend, down, enter, down, enter) == ("quit", None)
    assert menu["medium"] == "board"
    # the Gärtner is a row among the own modes: Enter starts it, there is no key for it
    assert keys(up, enter) == ("gaertner", []) and menu["_ultracode"] is False
    assert keys(ord("g"), enter) == ("launch", a)
    # its → list: start, the checklist for the focus, its own effort (the list starts at
    # "wie in den Einstellungen"), the start with ultracode
    assert [v for _, v in m._tui_row_actions(menu, m._GAERTNER_SENTINEL, a)] == [
        "start", "gaertner", "effort", "ultracode"]
    assert keys(up, right, down, enter, down, 32, down, enter) == ("gaertner", [b])
    assert keys(up, right, down, enter, 32, *[down] * 3, enter) == ("gaertner", [a])
    assert menu["_ultracode"] is True
    assert keys(up, right, down, down, down, enter) == ("gaertner", []) and menu["_ultracode"] is True
    assert keys(up, right, down, down, enter, *[down] * 4, enter, enter) == ("gaertner", [])
    assert menu["gaertner_effort"] == "xhigh" and "effort" not in menu and menu["_ultracode"] is False
    assert keys(up, right, down, down, enter, *[up] * 4, enter) == ("quit", None)
    assert menu["gaertner_effort"] is None
    assert keys(up, ord("d")) == ("quit", None) and menu["default"] == a      # never the default
    assert keys(down, down, down, enter) == ("quit", None)
    # the mouse: rows 10-16 are Begleiter, Quickie, Eigener Modus, Gärtner, a, b, add; 3-7 the settings
    events = []
    monkeypatch.setattr(curses, "getmouse", lambda: events.pop(0))
    click = lambda y: (0, 4, y, 0, curses.BUTTON1_PRESSED)
    wheel_down = (0, 4, 12, 0, getattr(curses, "BUTTON5_PRESSED", 0) or 0x200000)
    if getattr(curses, "BUTTON5_PRESSED", 0):
        events[:] = [wheel_down]
        assert keys(curses.KEY_MOUSE, enter) == ("launch", b)
    events[:] = [click(15), click(15)]                   # first click moves, the second opens
    assert keys(curses.KEY_MOUSE, curses.KEY_MOUSE) == ("launch", b)
    events[:] = [click(3), click(3), (0, 90, 40, 0, curses.BUTTON1_PRESSED), click(10), click(10)]
    assert keys(*[curses.KEY_MOUSE] * 5) == ("begleiter", None)    # a click outside closes the list
    assert [v for _, v in m._tui_row_actions(menu, a, a)] == [
        "start", "once", "mode_new", "gaertner", "ultracode", "delete"]
    assert keys(right, *[down] * 4, enter) == ("launch", a) and menu["_ultracode"] is True
    monkeypatch.setattr(m, "ENGINE", "opencode")               # only Claude Code has it
    assert "ultracode" not in [v for _, v in m._tui_row_actions(menu, a, a)]
    assert keys(up, right, down, down, enter, down, enter, enter) == ("gaertner", [])
    assert menu["gaertner_effort"] == "low" and menu["_ultracode"] is False
    assert "default" in [v for _, v in m._tui_row_actions(menu, b, a)]



def test_the_tui_menu_autostarts_like_the_old_one(monkeypatch, tmp_path):
    """Untouched for ten seconds the default menu starts the due mode, else the default;
    a resize does not count as a key, any key or click cancels, and with no backend
    there is no countdown."""
    def expired():      # the clock reads 0 at the start and 11 s later
        clock = iter([0.0, 0.0])
        monkeypatch.setattr(m.time, "monotonic", lambda: next(clock, 11.0))
    def run(keys, installed=ALL, mode=False):
        _menu(monkeypatch, tmp_path, [ord("q")], installed)  # the same stubs as the old loop's tests
        data = {"workspaces": [str(tmp_path)], "default": str(tmp_path)}
        if mode:
            m._save_mode(data, "Tag", "Bereite den Tag vor")
            m._set_mode_field(data, "Tag", daily=True)
        expired()
        return m._menu_loop_tui(MockCursesScreen(list(keys) + [27, ord("q")]), data)
    assert run([-1, curses.KEY_RESIZE, -1]) == ("launch", str(tmp_path))
    assert run([-1], mode=True) == ("custom", ("Bereite den Tag vor", None, "Tag"))
    assert run([curses.KEY_DOWN]) == ("quit", None)                 # a key cancels
    monkeypatch.setattr(m, "_tui_mouse", lambda: (0, 0, "down"))
    assert run([curses.KEY_MOUSE]) == ("quit", None)                # so does the wheel
    assert run([-1], installed={"opencode": False, "claude": False, "gemini": False}) == ("quit", None)

def test_the_tui_menu_is_the_default_and_classic_opens_the_old_one(monkeypatch):
    import curses as real_curses
    used = []
    monkeypatch.setattr(m, "_needs_konsole_reexec", lambda: False)
    monkeypatch.setattr(m, "_migrate_shortcuts", lambda: None)
    monkeypatch.setattr(real_curses, "wrapper", lambda loop, data: used.append(loop) or ("quit", None))
    monkeypatch.delenv("STUDY_MENU", raising=False)
    assert m.run_menu() == 0
    monkeypatch.setenv("STUDY_MENU", "classic")
    assert m.run_menu() == 0
    assert used == [m._menu_loop_tui, m._menu_loop]

def test_wv_run_steps_order_failures_and_dry_run(tmp_path, monkeypatch, capsys):
    import wochenvorbereitung as wv
    prog = tmp_path / "prog"; prog.write_text("#!/bin/sh\n"); prog.chmod(0o755)
    steps = [wv.Step("prep", [str(prog), "--date", "{datum}"], 2700, True),
             wv.Step("spiele", [str(prog)], 900),
             wv.Step("weg", [str(tmp_path / "missing")], 60, True)]
    cfg = type("C", (), {"schritte": steps})()
    logged, calls = [], []
    monkeypatch.setattr(m, "_wv_log", logged.append)

    def run(argv, **kw):
        calls.append(argv)
        return type("R", (), {"returncode": 3 if len(calls) == 1 else 124})()
    now = datetime.datetime(2026, 11, 30, 5, 0)
    assert m._wv_run_steps(cfg, now, dry_run=False, run=run) == 2     # prep counts, spiele not, weg missing counts
    assert [c[4:] for c in calls] == [["--date", "2026-11-30"], []]
    assert logged[0].startswith("schritt prep: Exit 3") and "Zeitlimit" in logged[1] and "zählt nicht" in logged[1]
    assert "fehlt, übersprungen" in logged[2]
    calls.clear()
    assert m._wv_run_steps(cfg, now, dry_run=True, run=run) == 0 and not calls
    assert "Schritt prep (geplant, 2700 s, zählt)" in capsys.readouterr().out


# --- one command, the backend is the menu's choice -----------------------------------

def _backends(monkeypatch, **have):
    """Which backends 'are installed': opencode, claude, gemini (default: none)."""
    monkeypatch.setattr(m, "_has_opencode", lambda: have.get("opencode", False))
    monkeypatch.setattr(m, "_has_claude", lambda: have.get("claude", False))
    monkeypatch.setattr(m, "_has_agy", lambda: have.get("gemini", False))


def test_has_claude_finds_the_known_install_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(m.shutil, "which", lambda name: None)
    assert not m._has_claude()
    for rel in (".claude/local/claude", ".local/bin/claude"):
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("")
        assert m._has_claude()
        f.unlink()


def test_backend_precedence_env_then_saved_then_detection(monkeypatch):
    _backends(monkeypatch, opencode=True, claude=True, gemini=True)
    assert m._initial_engine() == "opencode"                       # detection order
    m._save_registry({"workspaces": [], "default": None, "engine": "gemini"})
    assert m._initial_engine() == "gemini"                         # the saved choice
    monkeypatch.setenv("STUDY_ENGINE", "claude")
    assert m._initial_engine() == "claude"                         # the env wins over it
    monkeypatch.setenv("STUDY_ENGINE", "bogus")
    assert m._initial_engine() == "gemini"                         # junk counts as unset


def test_a_saved_backend_this_host_lacks_falls_back_and_stays_saved(monkeypatch):
    m._save_registry({"workspaces": [], "default": None, "engine": "gemini"})
    _backends(monkeypatch, claude=True)                            # no agy here
    assert m._initial_engine() == "claude"
    assert m._saved_engine() == "gemini"                           # not overwritten
    _backends(monkeypatch)
    assert m._initial_engine() == "opencode"                       # nothing at all: the install target


def test_the_engine_flag_and_the_env_never_write_the_choice(monkeypatch):
    _backends(monkeypatch, opencode=True, claude=True)
    m._save_registry({"workspaces": [], "default": None, "engine": "opencode"})
    monkeypatch.setattr(sys, "argv", ["openstudy", "--engine", "claude", "--list"])
    assert m.main() == 0 and m.ENGINE == "claude" and m._CLI_ENGINE == "claude"
    monkeypatch.setenv("STUDY_ENGINE", "claude")
    monkeypatch.setattr(sys, "argv", ["openstudy", "--list"])
    assert m.main() == 0
    assert m._saved_engine() == "opencode"


def test_the_backend_row_marks_the_active_and_the_missing():
    row = m._backend_row("opencode", {"opencode": True, "claude": False, "gemini": True})
    assert row == "[opencode: installiert]  Claude Code: fehlt  agy: installiert"
    assert m._backend_row("gemini", {})  == "opencode: fehlt  Claude Code: fehlt  [agy: fehlt]"


def _menu(monkeypatch, tmp_path, keys, installed, engine="opencode", default=None):
    import collections
    monkeypatch.setattr(curses, "curs_set", lambda _: None)
    monkeypatch.setattr(m, "_init_colors", lambda: collections.defaultdict(int))
    monkeypatch.setattr(m, "_available_models", lambda: ["standard"])
    monkeypatch.setattr(m, "_exam_banner_lines", lambda: [])
    monkeypatch.setattr(m, "_detect_backends", lambda: dict(installed))
    monkeypatch.setattr(m, "ENGINE", engine)
    data = {"workspaces": [str(tmp_path)], "default": default or str(tmp_path)}
    screen = MockCursesScreen(list(keys))
    result = m._menu_loop(screen, data)
    return result, [str(r[2]) for r in screen.rendered_lines]


ALL = {"opencode": True, "claude": True, "gemini": True}


def test_the_menu_shows_the_backend_row(monkeypatch, tmp_path):
    _, shown = _menu(monkeypatch, tmp_path, [ord("q")],
                     {"opencode": True, "claude": False, "gemini": True})
    assert any("Backend:" in t for t in shown)
    assert "[opencode: installiert]  Claude Code: fehlt  agy: installiert" in shown
    assert any("b = wechseln" in t for t in shown)


def test_b_switches_to_an_installed_backend(monkeypatch, tmp_path):
    assert _menu(monkeypatch, tmp_path, [ord("b")], ALL)[0] == ("engine", "claude")
    assert _menu(monkeypatch, tmp_path, [ord("b")], ALL, engine="claude")[0] == ("engine", "gemini")
    assert _menu(monkeypatch, tmp_path, [ord("b")], ALL, engine="gemini")[0] == ("engine", "opencode")
    # a missing one is passed over: opencode -> (claude missing) -> agy
    inst = {"opencode": True, "claude": False, "gemini": True}
    assert _menu(monkeypatch, tmp_path, [ord("b"), ord("b")], inst)[0] == ("engine", "gemini")


def test_b_on_a_missing_claude_or_agy_shows_one_hint_and_goes_on(monkeypatch, tmp_path):
    inst = {"opencode": True, "claude": False, "gemini": False}
    result, shown = _menu(monkeypatch, tmp_path, [ord("b"), ord("q")], inst)
    assert result == ("quit", None)
    assert any("Claude Code fehlt" in t and "https://" in t for t in shown)
    result, shown = _menu(monkeypatch, tmp_path, [ord("b"), ord("b"), ord("q")], inst)
    assert any("agy fehlt" in t for t in shown)


def test_b_on_a_missing_opencode_offers_the_install(monkeypatch, tmp_path):
    inst = {"opencode": False, "claude": True, "gemini": True}
    assert _menu(monkeypatch, tmp_path, [ord("b")], inst, engine="gemini")[0] == ("install_opencode", None)


def test_the_first_b_with_nothing_installed_offers_the_opencode_install(monkeypatch, tmp_path):
    nothing = {"opencode": False, "claude": False, "gemini": False}
    assert _menu(monkeypatch, tmp_path, [ord("b")], nothing)[0] == ("install_opencode", None)


def test_the_launch_env_carries_the_claude_local_folder(monkeypatch, tmp_path):
    (tmp_path / ".claude" / "local").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin")
    assert str(tmp_path / ".claude" / "local") in m._launch_env()["PATH"].split(m.os.pathsep)


def test_the_agy_board_hint_names_no_login(monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "gemini")
    for text in (m._board_login_hint(), m._board_engine_rule()):
        assert "ohne Anmeldung" in text and "neu" in text
        assert "melde dich an" not in text and "tippe /mcp" not in text
    assert "per /mcp" in m._board_engine_rule() and "keine Anmeldung" in m._board_engine_rule()


def test_no_backend_means_no_countdown_and_a_hint(monkeypatch, tmp_path):
    def expired():      # the clock reads 0 at the start and 11 s later: the countdown has run out
        clock = iter([0.0, 0.0])
        monkeypatch.setattr(m.time, "monotonic", lambda: next(clock, 11.0))
    nothing = {"opencode": False, "claude": False, "gemini": False}
    expired()
    result, shown = _menu(monkeypatch, tmp_path, [-1, ord("q")], nothing)
    assert result == ("quit", None)                                  # not ("launch", ...)
    assert any("Kein Backend" in t for t in shown) and not any("Autostart" in t for t in shown)
    expired()
    result, _ = _menu(monkeypatch, tmp_path, [-1, ord("q")], ALL)    # with a backend it does start
    assert result == ("launch", str(tmp_path))


def test_the_menu_switch_is_saved_and_the_menu_opens_again(monkeypatch, tmp_path):
    seen = []
    actions = iter([("engine", "claude"), ("quit", None)])
    def fake_wrapper(fn, data):
        seen.append(m.ENGINE)
        return next(actions)
    monkeypatch.setattr(curses, "wrapper", fake_wrapper)
    monkeypatch.setattr(m, "ENGINE", "opencode")
    monkeypatch.setattr(m, "_needs_konsole_reexec", lambda: False)
    assert m.run_menu() == 0
    assert seen == ["opencode", "claude"] and m._saved_engine() == "claude"


def test_the_konsole_reexec_passes_engine_only_when_given(monkeypatch, spawns):
    spawns["allow_popen"] = True
    monkeypatch.setattr(m, "_needs_konsole_reexec", lambda: True)
    m.run_menu()
    assert "--engine" not in spawns["popen"][-1] and spawns["popen"][-1][-1] == "--menu"
    monkeypatch.setattr(m, "_CLI_ENGINE", "gemini")
    m.run_menu()
    assert spawns["popen"][-1][-3:] == ["--engine", "gemini", "--menu"]


# --- the opencode install ------------------------------------------------------------

class _Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


@pytest.fixture
def opencode_install(monkeypatch, tmp_path):
    """A tty, a fake download and a recorded bash: nothing leaves the machine."""
    import urllib.request
    rec = {"urls": [], "runs": [], "script": None}
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(m.os, "name", "posix")
    monkeypatch.setattr(m.shutil, "which", lambda name: "/usr/bin/bash" if name == "bash" else None)
    monkeypatch.setattr(m.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(m.sys.stdout, "isatty", lambda: True, raising=False)
    def fake_open(url, timeout=None):
        rec["urls"].append(url)
        return _Resp(b"#!/bin/bash\necho hi\n")
    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    def fake_run(cmd, **kw):
        rec["runs"].append(cmd)
        rec["script"] = (cmd[1], Path(cmd[1]).read_bytes())
        binary = tmp_path / ".opencode" / "bin" / "opencode"          # what the script would leave
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text("")
        return types.SimpleNamespace(returncode=0)
    monkeypatch.setattr(m.subprocess, "run", fake_run)
    monkeypatch.setattr(m, "_has_opencode", lambda: (tmp_path / ".opencode" / "bin" / "opencode").exists())
    monkeypatch.setenv("PATH", "/usr/bin")
    return rec


def test_the_opencode_install_needs_the_yes(opencode_install):
    assert m._install_opencode(ask=lambda q: "") is False
    assert m._install_opencode(ask=lambda q: "n") is False
    assert opencode_install["urls"] == [] and opencode_install["runs"] == []


def test_the_opencode_install_runs_the_downloaded_script_with_bash(opencode_install, tmp_path):
    asked = []
    assert m._install_opencode(ask=lambda q: asked.append(q) or "y") is True
    assert opencode_install["urls"] == ["https://opencode.ai/v2/install"]
    (cmd,) = opencode_install["runs"]
    assert cmd[0] == "bash" and "shell" not in " ".join(cmd)
    assert opencode_install["script"][1] == b"#!/bin/bash\necho hi\n"
    assert not Path(cmd[1]).exists()                                  # the temp file is gone
    assert "~/.opencode/bin" in asked[0] and "PATH" in asked[0] and "[y/N]" in asked[0]
    # the launch finds it without a new shell
    assert str(tmp_path / ".opencode" / "bin") in m.os.environ["PATH"].split(m.os.pathsep)


def test_ctrl_d_at_the_opencode_question_means_no(opencode_install):
    def eof(q):
        raise EOFError
    assert m._install_opencode(ask=eof) is False
    assert opencode_install["urls"] == [] and opencode_install["runs"] == []


def test_a_broken_opencode_download_is_reported_not_raised(opencode_install, monkeypatch, capsys):
    import http.client
    import urllib.request
    def broken(url, timeout=None):
        raise http.client.IncompleteRead(b"#!/bin/ba")
    monkeypatch.setattr(urllib.request, "urlopen", broken)
    monkeypatch.setattr(m.sys.stdout, "isatty", lambda: True, raising=False)   # capsys swapped stdout
    assert m._install_opencode(ask=lambda q: "y") is False
    assert "IncompleteRead" in capsys.readouterr().out and opencode_install["runs"] == []


def test_the_opencode_install_never_runs_without_a_terminal(opencode_install, monkeypatch, capsys):
    monkeypatch.setattr(m.sys.stdin, "isatty", lambda: False, raising=False)
    assert m._install_opencode(ask=lambda q: "y") is False
    assert opencode_install["urls"] == [] and opencode_install["runs"] == []


def test_the_opencode_install_prints_a_hint_off_posix(opencode_install, monkeypatch, capsys):
    monkeypatch.setattr(m.os, "name", "nt")
    assert m._install_opencode(ask=lambda q: "y") is False
    assert "opencode.ai" in capsys.readouterr().out and opencode_install["runs"] == []


def test_after_the_install_the_menu_switches_to_opencode(monkeypatch, tmp_path):
    actions = iter([("install_opencode", None), ("quit", None)])
    monkeypatch.setattr(curses, "wrapper", lambda fn, data: next(actions))
    monkeypatch.setattr(m, "_needs_konsole_reexec", lambda: False)
    monkeypatch.setattr(m, "_install_opencode", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: "")
    monkeypatch.setattr(m, "ENGINE", "claude")
    assert m.run_menu() == 0
    assert m.ENGINE == "opencode" and m._saved_engine() == "opencode"


def test_after_a_declined_install_b_goes_on_to_claude(monkeypatch, tmp_path):
    """claude and agy installed, opencode missing, agy active: `b` offers the install,
    the user says no, the next `b` switches to Claude Code instead of offering it again."""
    import collections
    monkeypatch.setattr(curses, "curs_set", lambda _: None)
    monkeypatch.setattr(m, "_init_colors", lambda: collections.defaultdict(int))
    monkeypatch.setattr(m, "_available_models", lambda: ["standard"])
    monkeypatch.setattr(m, "_exam_banner_lines", lambda: [])
    monkeypatch.setattr(m, "_detect_backends",
                        lambda: {"opencode": False, "claude": True, "gemini": True})
    monkeypatch.setattr(m, "_needs_konsole_reexec", lambda: False)
    monkeypatch.setattr(m, "_install_opencode", lambda: False)        # declined
    monkeypatch.setattr("builtins.input", lambda *a: "")
    monkeypatch.setattr(m, "ENGINE", "gemini")
    monkeypatch.setenv("STUDY_MENU", "classic")
    m._register_workspace(_courses(tmp_path, "a")[0])
    keys = iter([[ord("b")], [ord("b"), ord("q")], [ord("q")], [ord("q")]])
    actions = []
    def fake_wrapper(fn, data):
        actions.append(fn(MockCursesScreen(next(keys)), data))
        return actions[-1]
    monkeypatch.setattr(curses, "wrapper", fake_wrapper)
    assert m.run_menu() == 0
    assert actions[:2] == [("install_opencode", None), ("engine", "claude")]
    assert m._saved_engine() == "claude"


# --- one-time cleanup of the old shortcuts -------------------------------------------

def _install_entry(home, entry, script, **over):
    from cli_tools_kit import ToolInstaller, ToolMetadata
    meta = m._tool_metadata(ToolMetadata, entry, **over)
    ToolInstaller(script_path=str(script), metadata=meta).install()


@pytest.fixture
def old_shortcuts(tmp_path, monkeypatch):
    """A host as the three-command layout left it, in a temporary HOME."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("TOOLS_INSTALLER_IDENTITY", raising=False)
    # the kit calls update-desktop-database after each write; the autouse fixture fakes Popen
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0))
    me = Path(m.__file__).resolve()
    for key, entry in m._RETIRED_ENTRIES.items():
        _install_entry(home, entry, me)
    _install_entry(home, m.ENTRIES["openstudy"], me, args=m._OLD_OPENSTUDY_ARGS)
    auto = home / ".config" / "autostart"
    auto.mkdir(parents=True)
    (auto / "studyclaude.desktop").symlink_to(home / ".local/share/applications/studyclaude.desktop")
    aliases = home / ".tools_aliases"
    aliases.write_text(aliases.read_text() + "alias other='echo other'\n")
    return home, me


def _state(home):
    apps = home / ".local" / "share" / "applications"
    return (sorted(p.name for p in apps.glob("*.desktop")),
            (home / ".tools_aliases").read_text())


def test_migration_removes_the_old_commands_and_refreshes_openstudy(old_shortcuts, capsys):
    home, me = old_shortcuts
    capsys.readouterr()
    _REAL_MIGRATE_SHORTCUTS()
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 1 and "openstudy" in out
    desktops, aliases = _state(home)
    assert desktops == ["openstudy.desktop"]
    assert "alias studyclaude" not in aliases and "alias studygemini" not in aliases
    assert "alias other='echo other'" in aliases                       # nothing else is touched
    assert "alias openstudy=" in aliases and "--engine" not in aliases
    exec_line = next(l for l in (home / ".local/share/applications/openstudy.desktop").read_text().splitlines()
                     if l.startswith("Exec="))
    assert str(me) in exec_line and "--engine" not in exec_line
    assert not (home / ".config/autostart/studyclaude.desktop").is_symlink()


def test_migration_is_idempotent_and_quiet(old_shortcuts, capsys):
    home, _ = old_shortcuts
    _REAL_MIGRATE_SHORTCUTS()
    before = _state(home)
    capsys.readouterr()
    _REAL_MIGRATE_SHORTCUTS()
    assert capsys.readouterr().out == "" and _state(home) == before


def test_migration_leaves_shortcuts_of_another_checkout_alone(old_shortcuts, tmp_path, capsys):
    home, _ = old_shortcuts
    elsewhere = tmp_path / "other" / "main.py"
    elsewhere.parent.mkdir()
    elsewhere.write_text("")
    from cli_tools_kit import ToolInstaller, ToolMetadata
    # studygemini now belongs to a different main.py
    ToolInstaller(script_path=str(elsewhere), metadata=m._tool_metadata(
        ToolMetadata, m._RETIRED_ENTRIES["studygemini"])).install()
    _REAL_MIGRATE_SHORTCUTS()
    desktops, aliases = _state(home)
    assert "studygemini.desktop" in desktops and "alias studygemini=" in aliases
    assert "studyclaude.desktop" not in desktops


def test_migration_is_silent_without_shortcuts_or_without_the_kit(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    _REAL_MIGRATE_SHORTCUTS()
    assert capsys.readouterr().out == "" and not (tmp_path / ".tools_aliases").exists()
    monkeypatch.setattr(m, "_kit", lambda: None)
    _REAL_MIGRATE_SHORTCUTS()
    assert capsys.readouterr().out == ""
