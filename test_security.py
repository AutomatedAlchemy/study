"""Offline tests for the permission settings of the sessions main.py starts.

No konsole, claude or opencode is started and nothing goes over the network: the
tests build the argv and read the flags and the config it carries.
"""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def _load():
    spec = importlib.util.spec_from_file_location("study_main_security", HERE / "main.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


m = _load()


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("STUDY_REGISTRY", str(tmp_path / "registry.json"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.delenv("STUDY_ENGINE", raising=False)
    monkeypatch.setattr(m, "ENGINE", "claude")


def _opencode_config(argv):
    assert argv[0] == "env" and argv[1].startswith("OPENCODE_CONFIG_CONTENT=")
    return json.loads(argv[1].split("=", 1)[1])


def _oc_match(text, pattern):
    """opencode 2.5.1's pattern test, read from its binary: `*` and `?` are wildcards that
    cross `/` and spaces, a trailing ` *` also matches nothing, `\\` counts as `/`."""
    import re
    text, pattern = text.replace("\\", "/"), pattern.replace("\\", "/")
    rx = re.sub(r"[.+^${}()|[\]\\]", lambda x: "\\" + x.group(0), pattern)
    rx = rx.replace("*", ".*").replace("?", ".")
    if rx.endswith(" .*"):
        rx = rx[:-3] + "( .*)?"
    return re.fullmatch(rx, text, re.S) is not None


def _oc(rules, text):
    """opencode's action for one sub-command or resource: the last matching rule wins."""
    action = None
    for pattern, act in rules.items():
        if _oc_match(text, pattern):
            action = act
    return action


def _oc_split(command):
    out, cur, quote, i = [], "", None, 0
    while i < len(command):
        ch = command[i]
        if quote:
            cur += ch
            quote = None if ch == quote else quote
        elif ch in "\"'":
            quote, cur = ch, cur + ch
        elif ch == "\\" and i + 1 < len(command):
            cur, i = cur + command[i:i + 2], i + 1
        elif ch == "&" and (cur.endswith((">", "<")) or command.startswith("&>", i)):
            cur += ch
        elif command.startswith(("&&", "||"), i):
            out, cur, i = out + [cur], "", i + 1
        elif ch in ";|&":
            out, cur = out + [cur], ""
        else:
            cur += ch
        i += 1
    return [s.strip() for s in out + [cur] if s.strip()]


def _oc_command(perm, command, workdir):
    """How opencode 2.5.1 checks a shell command line, as tested live: per sub-command
    the bash rules on its raw text; a `cd` to one plain target is resolved against the
    session folder (no symlinks, no CDPATH) and checked as `<folder>/*` under
    external_directory when it lies outside the session folder."""
    import os
    worst = "allow"
    for sub in _oc_split(command):
        words = sub.split(" ")
        if (words[0] == "cd" and len(words) == 2 and words[1] != "-"
                and not any(c in words[1] for c in "$`{\"'\\<>~")):
            path = os.path.normpath(os.path.join(workdir, os.path.expanduser(words[1])))
            if path == workdir or path.startswith(workdir + "/"):
                continue
            action = _oc(perm["external_directory"], path + "/*") or "ask"
        else:
            action = _oc(perm["bash"], sub) or "ask"
        if action == "deny" or (action == "ask" and worst == "allow"):
            worst = action
    return worst


def test_interactive_claude_runs_in_auto_mode(tmp_path):
    argv = m._backend_launch("prompt", str(tmp_path))
    assert argv[0] == "claude"
    i = argv.index("--permission-mode")
    assert argv[i + 1] == "auto"


@pytest.fixture
def study(tmp_path, monkeypatch):
    """A home folder, a study root inside it and one course in the root."""
    home = tmp_path / "home"
    root = home / "Studium"
    course = root / "Lernloops" / "Chemie"
    course.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("STUDY_ROOT", str(root))
    return home, root, course


def test_edit_roots_are_the_study_root_and_the_session_folder_but_never_home(study, tmp_path):
    home, root, course = study
    assert m._edit_roots(str(course)) == [str(root)]
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    assert m._edit_roots(str(outside)) == [str(root), str(outside)]
    assert m.policy.edit_roots(None, str(home)) == []
    assert m.policy.edit_roots(str(home), str(home)) == []
    assert m.policy.edit_roots(str(tmp_path), "/") == []     # tmp_path holds home
    assert m.policy.edit_roots(None, str(course)) == [str(course)]


def test_interactive_opencode_allows_reads_and_root_edits_and_asks_for_the_rest(study, monkeypatch):
    home, root, course = study
    monkeypatch.setattr(m, "ENGINE", "opencode")
    perm = _opencode_config(m._backend_launch("prompt", str(course)))["permission"]
    assert perm["webfetch"] == "ask" and perm["websearch"] == "ask"
    edit = perm["edit"]
    keys = list(edit)
    # opencode matches files inside the session folder by their relative path
    assert keys[0] == "*" and edit["*"] == "allow"
    assert edit["/*"] == edit["../*"] == edit[".."] == "ask"
    assert edit[f"{root}/**"] == "allow" and keys.index(f"{root}/**") > keys.index("/*")
    for config in ("*/.claude/*", ".claude/*", "*/.git/*", ".git/*", "opencode.json*"):
        assert edit[config] == "ask" and keys.index(config) > keys.index(f"{root}/**")
    shell = perm["bash"]
    keys = list(shell)
    assert keys[0] == "*" and shell["*"] == "ask"
    assert shell["grep *"] == shell["ls"] == shell["tail *"] == "allow"
    assert shell[f"{m.policy.board_wait_command()} *"] == "allow"
    for name in ("python3 *", "curl *", "sed *", "find *", "sort *", "rm *"):
        assert name not in shell
    # last match wins: a redirect asks, the two stderr endings run, the secrets are refused
    assert _oc(shell, "cat notes.md 2>/dev/null") == _oc(shell, "ls 2>&1") == "allow"
    assert _oc(shell, f"cat {root}/x.md 2>/dev/null") == "allow"
    for text in ("head f > out", "cat f 2>/dev/null > x", "cat f 2>&1 >out",
                 f"cat {root}/x.md > out", f"cat {root}/x.md /etc/x 2>/dev/null"):
        assert _oc(shell, text) == "ask", text
    assert _oc(shell, "cat ~/.ssh/id_x") == _oc(shell, f"cat {root}/.ssh/x") == "deny"
    assert shell["*.ssh*"] == "deny" and keys.index("*.ssh*") > keys.index("*>*>*")
    assert perm["read"]["*.env*"] == "deny" and perm["read"]["*"] == "allow"


def test_opencode_in_the_home_folder_edits_nothing_unasked(study, monkeypatch):
    home, root, course = study
    monkeypatch.delenv("STUDY_ROOT")
    monkeypatch.setenv("STUDY_CONFIG_DIR", str(home / "cfg"))
    monkeypatch.setattr(m, "ENGINE", "opencode")
    perm = _opencode_config(m._backend_launch("prompt", str(home)))["permission"]
    assert "allow" not in perm["edit"].values()


def test_opencode_outside_every_root_asks_for_relative_paths_too(study, tmp_path):
    home, root, course = study
    perm = m.policy.opencode_permission([str(root)], str(tmp_path / "elsewhere"))
    assert perm["edit"]["*"] == "ask" and "/*" not in perm["edit"]
    assert perm["edit"][f"{root}/**"] == "allow"


WAIT = str(m.policy.BOARD_WAIT)


@pytest.mark.parametrize("command", [
    "grep -n 'x' f | head -20",
    "grep -n \"Datenanalyse\" ~/Notizen/Termine.md | head; ls Lernloops/Datenanalyse/; tail -40 todo.md",
    "cd Kurs && cat a.txt || echo fehlt",
    'grep "f(x) > 0" notes.md',
    "date +%F",
    f'python3 {WAIT} "https://board.probable.work/b/abc/wait?t=x"',
    "cat f 2>/dev/null",
    "ls -t Kurs/x/ 2>/dev/null | head",
    "grep -rn x . 2>&1 | head -5",
    "ls 2>/dev/null && tail -3 todo.md 2>&1",
    'grep " 2>/dev/null; rm x" f',
])
def test_read_only_command_lines_run_unasked(command, tmp_path):
    assert m.policy.shell_decision(command, [str(tmp_path)], str(tmp_path)) == "allow"


@pytest.mark.parametrize("command", [
    "head f > out.txt",
    "head f >out",
    "cat f > out 2>/dev/null",
    "cat f 2>/dev/null x",
    "cat f 2> /dev/null",
    "cat f 2>/tmp/x",
    "cat f >/dev/null 2>&1",
    "cat f 2>/dev/null & rm x",
    "cat f 2>&1 >out",
    "python3 x.py 2>/dev/null",
    "grep x f; rm g",
    "ls && touch y",
    "echo $(id)",
    "echo `id`",
    "echo $HOME",
    "X=1 ls",
    "ls &",
    "(ls)",
    "cat <(ls)",
    "ls a#b; rm x",
    "ls\nrm x",
    "python3 other.py",
    f"python3 {WAIT}",
    "sort -o x y",
    "sed -i s/a/b/ f",
    "find . -delete",
    "curl https://example.com",
    "{ ls; }",
    "ls 'unclosed",
])
def test_other_command_lines_ask(command):
    assert m.policy.shell_decision(command) == "ask"


@pytest.mark.parametrize("command", [
    "cat ~/.ssh/id_ed25519", "grep KEY .env", "head ~/.netrc",
    'cat "/run/user/1000/study/agy-0123456789abcdef/mcp_config.json"',
    "grep -a x ~/.local/share/opencode/opencode.db", "cat ~/.config/gh/hosts.yml",
    "cat ~/Downloads/client_secret_1.json", "cat ~/.example_env",
    "head -c 9 ~/.service_token", "cat ~/.example-token | wc -c",
    "cat ~/.config/app/api.key", "cat ~/.config/cloud/refresh_token",
    "cat ~/.config/x/svc.token 2>/dev/null", "cat .example_env",
    'head "x/svc.token"', "grep -c x ~/.config/cloud/refresh_token.json",
])
def test_secret_paths_are_refused(command):
    assert m.policy.shell_decision(command) == "deny"


@pytest.mark.parametrize("command", [
    "grep -n eos_token model.py", "cd ml_env", "ls 'local_env Übung'", "cat board_token",
])
def test_bare_words_ending_like_a_secret_file_ask_in_a_command(command):
    # the user can approve a search term; a refusal could not be approved
    assert m.policy.shell_decision(command) == "ask"


@pytest.mark.parametrize("command", [
    "cat notebooks/week06_local_atomic_envs.py", "grep -n tokenizer kapitel3.md",
    "ls Vorlesung/keynote_folien", "grep -c _env_ notizen.md",
    "grep -n self.tokenizer model.py", "head vocab.tokens",
])
def test_names_that_only_look_like_secrets_stay_readable(command):
    assert m.policy.shell_decision(command) == "allow"


@pytest.mark.parametrize("path, refused", [
    ("/home/u/.example_env", True), ("/home/u/.config/x/api.key", True),
    ("/home/u/.config/x/svc.token", True), ("/home/u/.example-token", True),
    ("/s/local_env Übung/x.py", False), ("/s/tokenizer.py", False), ("/s/vocab.tokens", False),
])
def test_secret_paths_go_by_the_path_end(path, refused):
    assert m.policy.has_secret(path) is refused
    call = {"toolCall": {"name": "view_file", "args": {"AbsolutePath": path}}}
    assert m.policy.agy_decision(call, []) == ("deny" if refused else "allow")


def test_opencode_refuses_secret_files_and_asks_for_secret_words(study, monkeypatch):
    _, root, course = study
    perm = m.policy.opencode_permission([str(root)], str(course))
    for key in ("read", "external_directory", "edit"):
        assert perm[key]["*_env"] == "deny" and perm[key]["*.token"] == "deny"
        assert perm[key]["*mcp_config*"] == "deny" and "*_env *" not in perm[key]
    shell = perm["bash"]
    assert shell["*_env"] == shell["*-token *"] == shell["*.key'*"] == "ask"
    assert shell["*/*_env"] == shell["* .*.token *"] == shell["*\".*.key\"*"] == "deny"
    assert shell["*mcp_config*"] == "deny"
    keys = list(shell)
    assert keys.index("*_env") > keys.index("*>*>*")
    assert keys.index("*/*_env") > keys.index("*.key'*")
    assert keys.index("*.ssh*") > keys.index("*/*_env")


def test_stderr_ending_counts_after_a_read_only_command_only():
    assert m.policy.shell_decision(f'python3 {WAIT} "https://b/wait?t=x" 2>&1') == "ask"
    assert m.policy.shell_decision("2>/dev/null") == "ask"
    assert m.policy.shell_decision("cat f\x00stderr") == "ask"


def _call(name, **args):
    return {"toolCall": {"id": "1", "name": name, "args": args}}


def test_agy_decisions_follow_the_same_list(study, tmp_path):
    home, root, course = study
    roots = [str(root)]
    d = m.policy.agy_decision
    assert d(_call("view_file", AbsolutePath=str(tmp_path / "x.md")), roots) == "allow"
    assert d(_call("list_dir", DirectoryPath=str(home)), roots) == "allow"
    assert d(_call("view_file", AbsolutePath=str(home / ".ssh" / "id_rsa")), roots) == "deny"
    assert d(_call("write_to_file", TargetFile=str(course / "todo.md"), CodeContent="x"), roots) == "allow"
    assert d(_call("replace_file_content", TargetFile=str(home / "x.md")), roots) == "ask"
    assert d(_call("write_to_file", TargetFile=str(course / ".claude" / "settings.json")), roots) == "ask"
    assert d(_call("write_to_file", TargetFile=str(course / "todo.md")), []) == "ask"
    assert d(_call("write_to_file"), roots) == "ask"                     # names no file
    assert d(_call("run_command", CommandLine="ls; tail todo.md"), roots) == "allow"
    assert d(_call("run_command", CommandLine="ls > x"), roots) == "ask"
    assert d(_call("mcp_tutor-board_append_blocks", blocks=[]), roots) == "allow"
    assert d(_call("search_web", query="x"), roots) == "ask"
    assert d(_call("read_url", Url="https://example.com"), roots) == "ask"
    assert d(_call("some_new_tool"), roots) == "ask"


def _hook(stdin, *roots):
    import subprocess
    import sys
    out = subprocess.run([sys.executable, str(HERE / "agy_hook.py"), *roots], input=stdin,
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0
    return json.loads(out.stdout)


def test_agy_hook_answers_json_and_asks_when_it_cannot_read_the_call(study):
    home, root, course = study
    call = json.dumps(_call("write_to_file", TargetFile=str(course / "todo.md")))
    assert _hook(call, str(root)) == {"decision": "allow"}
    assert _hook(call)["decision"] == "force_ask"           # auto mode runs a plain "ask"
    assert _hook("not json", str(root))["decision"] == "force_ask"
    assert _hook(json.dumps(_call("view_file", AbsolutePath="/x/.env")))["decision"] == "deny"


def test_agy_session_plugin_runs_the_hook_before_every_tool(study, monkeypatch):
    home, root, course = study
    monkeypatch.setattr(m, "ENGINE", "gemini")
    monkeypatch.setattr(m, "_agy_board_entry", lambda: None)
    argv = m._backend_launch("prompt", str(course))
    plugin = Path(argv[argv.index("--add-dir") + 1]) / ".agents" / "plugins" / "study"
    hooks = json.loads((plugin / "hooks.json").read_text())["study-gate"]["PreToolUse"]
    assert hooks[0]["matcher"] == "*"
    command = hooks[0]["hooks"][0]["command"]
    assert command.split()[1:] == [str(HERE / "agy_hook.py"), str(root)]


def test_board_wait_takes_only_the_boards_own_wait_url(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("study_board_wait", HERE / "board_wait.py")
    bw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bw)
    monkeypatch.delenv("STUDY_BOARD_MCP_URL", raising=False)
    ok = "https://board.probable.work/b/AbC_1-2/wait?t=x.y&timeout_s=3600"
    assert bw.check_url(ok) == ok
    for bad in ("http://board.probable.work/b/a/wait?t=x",
                "https://evil.example/b/a/wait?t=x",
                "https://u:@board.probable.work/b/a/wait?t=x",
                "https://board.probable.work/b/a/read?t=x",
                "https://board.probable.work/b/a/wait",
                "https://board.probable.work/b/a/wait?t=x&data=leak",
                "https://board.probable.work/b/../../mcp/wait?t=x"):
        with pytest.raises(ValueError):
            bw.check_url(bad)


def test_board_wait_exits_1_on_a_broken_stream(monkeypatch, capsys):
    import http.client, importlib.util
    spec = importlib.util.spec_from_file_location("study_board_wait2", HERE / "board_wait.py")
    bw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bw)
    monkeypatch.delenv("STUDY_BOARD_MCP_URL", raising=False)
    def broken(url):
        raise http.client.IncompleteRead(b"x")
    monkeypatch.setattr(bw, "wait_once", broken)
    url = "https://board.probable.work/b/AbC_1-2/wait?t=x.y&timeout_s=3600"
    assert bw.main(["board_wait.py", url]) == 1
    assert "IncompleteRead" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["cat /proc/self/environ", "cat /proc/1234/environ"])
def test_proc_environ_is_refused_in_both_engines(command):
    assert m.policy.shell_decision(command) == "deny"
    assert m.policy.has_secret("/proc/self/environ")
    call = {"toolCall": {"name": "view_file", "args": {"AbsolutePath": command.split()[1]}}}
    assert m.policy.agy_decision(call, []) == "deny"
    shell_call = {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}}
    assert m.policy.agy_decision(shell_call, []) == "deny"


@pytest.mark.parametrize("engine", ["opencode", "gemini"])
def test_engine_rule_puts_the_wait_helper_in_place_of_curl(engine, monkeypatch):
    monkeypatch.setattr(m, "ENGINE", engine)
    rule = m._board_engine_rule()
    assert m.policy.board_wait_command() in rule
    assert "statt der Curl-Schleife" in rule and "curl --" not in rule


# The bypasses below ran unasked before 2026-12-16: quotes and backslashes hid a secret
# name, a `cd` or a glob reached a secret without naming it, a recursive read found it.
ROOT = "/home/alice/Studium"
COURSE = ROOT + "/Lernloops/Chemie"


@pytest.fixture
def alice(monkeypatch):
    monkeypatch.setenv("HOME", "/home/alice")
    monkeypatch.delenv("CDPATH", raising=False)


HIDDEN_SECRETS = [
    'cat .e""nv', "cat /proc/self/'environ'", "cat ~/.example_e''nv", "cat .e\\nv",
    "cat /proc/self/envir\\on", "cat /proc/self/{environ,x}", "cat {.e,x}nv",
    'head -c 99 ~/.config/g"h"/hosts.yml', "date -f/proc/self/envir\\on",
    "wc --files0-from=/proc/self/envir\\on", 'grep -r x ~/.s"s"h', "cat .gemini/oauth_creds.json",
]

# /proc/self is a link to /proc/<pid>, so shell_decision refuses this (the link check
# follows the cd); opencode cannot follow it and asks.
PROC_LINK = "cd /proc/self && cat environ"

UNNAMED_SECRETS = [
    "cd ~/.config/gh && cat hosts.yml",
    "cd /home/alice/.docker && cat config.json", "cd && cat .e?v", "cd - && cat x",
    "cd .. && cd .. && cd .. && cat .e?v", "cd ../../.. && ls", "cd /tmp && cat a.txt || echo fehlt",
    "cd ~ && ls", "cd ~bob && ls", "cd -P /home/alice && ls",
    "cat /proc/self/env*", "cat /proc/self/envir?n", "head /proc/1/env[i]ron", "cat ~/.e?v",
    "cat ~/.config/gh/host*", "cat ../../../.e?v", 'cat ""/proc/self/env*', "cat {,x}/proc/self/env*",
    "ls /home/alice/*", "cat /home/alice/notes/*.md", "cat x{1..3}",
    "grep -r x {..,.}/{..,.}/{..,.}", "cat .{.,}/.{.,}/.{.,}/*", "cat {..,x}/{..,x}/{..,x}/*",
    "grep -r . /proc/self/", "grep -R x /home/alice", "grep --recursive x ~",
    "grep --rec x /home/alice", "grep -d recurse x /home/alice", "grep -r -f p.txt /home/alice",
    "diff -r /home/alice/a /home/alice/b", "grep -rn x ../../..",
    "printf -v CDPATH %s /home/alice/.config; cd gh && cat host*", "printf -v PATH x; cat notes.md",
]

STILL_UNASKED = [
    "grep -n Datenanalyse /home/alice/notes/termine.md", 'grep -n "Thema" notes.md',
    "head -20 /home/alice/notes/termine.md", "ls -la /home/alice/notes/", "ls *.md", "grep x *.md",
    "cat notes.md", "cat sub/*.md", f"cat {ROOT}/Lernloops/Physik/*.md", f"grep -rn x {ROOT}",
    "grep -rn x . 2>&1 | head -5", "grep -rn x", "cd sub && ls",
    f"cd {ROOT}/Lernloops/Physik && cat *.md", "cd ../Physik && cat x.md", "cd .. && ls",
    "cat ../Physik/x.md", "printf '%s\\n' a b", f"ls -l {ROOT}/x",
    f"cat '{ROOT}/Lernloops/Mathe [WS]/Blatt 1..3.pdf'",   # `..` inside a name stays free
]


@pytest.mark.parametrize("command", HIDDEN_SECRETS)
def test_a_secret_name_hidden_by_quotes_backslashes_or_braces_is_refused(command, alice):
    assert m.policy.shell_decision(command, [ROOT], COURSE) == "deny"


@pytest.mark.parametrize("command", UNNAMED_SECRETS)
def test_a_cd_glob_or_recursive_read_out_of_the_roots_asks(command, alice):
    assert m.policy.shell_decision(command, [ROOT], COURSE) == "ask"


@pytest.mark.parametrize("command", STILL_UNASKED)
def test_plain_reads_anywhere_and_globs_in_the_roots_still_run_unasked(command, alice):
    assert m.policy.shell_decision(command, [ROOT], COURSE) == "allow"


def test_diff_from_file_and_to_file_count_by_any_prefix(alice):
    """getopt takes `--from-f` for `--from-file`, with `=` or with the next word."""
    d = lambda c: m.policy.shell_decision(c, [ROOT], COURSE)
    for opt in ("--from-f", "--to-fi", "--from-file"):
        assert d(f"diff -r {opt}=/home/alice x") == "ask", opt
        assert d(f"diff -r {opt} /home/alice x") == "ask", opt
    assert d("diff -r --from-f=a b") == "allow"


def test_a_cd_counts_only_when_the_shell_cannot_take_cdpath(alice, monkeypatch):
    assert m.policy.shell_decision("cd sub && ls", [ROOT], COURSE) == "allow"
    monkeypatch.setenv("CDPATH", "/home/alice")
    assert m.policy.shell_decision("cd sub && ls", [ROOT], COURSE) == "ask"
    assert m.policy.shell_decision("CDPATH=/home/alice; cd sub", [ROOT], COURSE) == "ask"


def test_agy_asks_for_a_working_folder_or_search_folder_out_of_the_roots(study, tmp_path):
    home, root, course = study
    roots = [str(root)]
    d = m.policy.agy_decision
    run = lambda line, **kw: {**_call("run_command", CommandLine=line, **kw), "cwd": str(course)}
    assert d(run("ls *.md"), roots) == d(run('grep -n "Thema" notes.md'), roots) == "allow"
    assert d(run("ls *.md", Cwd=str(home)), roots) == "ask"
    assert d(run("ls *.md", Cwd=str(root / "Lernloops")), roots) == "allow"
    assert d(run("cat .e?v", Cwd=".."), roots) == "allow"           # still in the root
    assert d(run("cat x", Cwd=7), roots) == "ask"
    notes = tmp_path / "notes.md"
    notes.write_text("x")
    search = lambda **kw: {**_call("grep_search", Query="x", **kw), "cwd": str(course)}
    assert d(search(SearchPath=str(home)), roots) == "ask"
    assert d(search(SearchPath=str(root)), roots) == d(search(), roots) == "allow"
    assert d(search(SearchPath=str(notes)), roots) == "allow"        # one file, by name
    assert d({**_call("grep_search", Query="x"), "cwd": str(home)}, roots) == "ask"


def test_agy_refuses_a_secret_in_any_working_folder(study):
    """A `Cwd` out of the roots turns an allow into ask; a refusal stays a refusal."""
    home, root, course = study
    roots = [str(root)]
    d = m.policy.agy_decision
    run = lambda line, **kw: {**_call("run_command", CommandLine=line, **kw), "cwd": str(course)}
    for cwd in ("/tmp", str(home), 7):
        assert d(run("cat ~/.ssh/id_rsa", Cwd=cwd), roots) == "deny", cwd
        assert d(run("ls", Cwd=cwd), roots) == "ask", cwd
    assert d(run("ls", Cwd=str(root)), roots) == "allow"


def test_a_symlink_to_a_secret_is_refused_by_its_target(tmp_path):
    secret = tmp_path / "home" / ".example_env"
    secret.parent.mkdir()
    secret.write_text("x")
    (tmp_path / "notes").symlink_to(secret)
    assert m.policy.shell_decision("cat notes", [str(tmp_path)], str(tmp_path)) == "deny"


@pytest.mark.parametrize("command", [
    'cat eos_token .e""nv', 'cat environ .e""nv', 'cat $HOME/x .e""nv',
    'cat x > y; cat .e""nv', "cat `x` {.e,x}nv",
])
def test_an_ask_earlier_in_the_line_does_not_hide_a_secret(command):
    assert m.policy.shell_decision(command) == "deny"


def test_a_link_to_a_secret_is_refused_after_a_sub_command_that_asks(tmp_path):
    secret = tmp_path / "home" / ".example_env"
    secret.parent.mkdir()
    secret.write_text("x")
    (tmp_path / "notes").symlink_to(secret)
    for command in ("cat $X notes", "rm -v x; cat notes"):
        assert m.policy.shell_decision(command, [str(tmp_path)], str(tmp_path)) == "deny"


def test_a_link_to_a_secret_is_refused_after_a_cd(tmp_path):
    secret = tmp_path / "home" / ".example_env"
    secret.parent.mkdir()
    secret.write_text("x")
    root, out = tmp_path / "root", tmp_path / "out"
    (root / "sub").mkdir(parents=True)
    out.mkdir()
    (root / "sub" / "notes").symlink_to(secret)
    (out / "notes").symlink_to(secret)
    for command in ("cd sub && cat notes", "rm x; cd sub; cat notes",
                    "cd -P sub; cat notes", f"cd {out} && cat notes", "pushd sub; cat notes"):
        assert m.policy.shell_decision(command, [str(root)], str(root)) == "deny", command
    assert m.policy.shell_decision("cd sub && cat other", [str(root)], str(root)) == "allow"
    if Path("/proc/self/environ").exists():      # the link /proc/self -> /proc/<pid>
        assert m.policy.shell_decision(PROC_LINK, [str(root)], str(root)) == "deny"


def _opencode_alice():
    return m.policy.opencode_permission([ROOT], COURSE)


# opencode reads `\` as `/` and cannot see a glob, so these read inside the session
# folder unasked; bash 5.2 and later never match `..` with `.*`.
IN_FOLDER = {"cat .e\\nv", "cat .*/.e?v", "ls -d .*"}


@pytest.mark.parametrize("command", sorted(set(HIDDEN_SECRETS + UNNAMED_SECRETS) - IN_FOLDER) + [
    "cat .\\./.\\./.\\./.e\\nv", "cat .\\\n./.\\\n./x", "date -uRf/home/alice/x",
    "cd /home/alice/notes 2>/dev/null && cat x", "if cd /home/alice; then cat .e?v; fi",
    "cat\t/proc/self/env*", "head -n 9</proc/self/envi*", f"cat {ROOT}/x /proc/self/env* 2>/dev/null",
    f"cat /proc/self/env* {ROOT}/x", f"cat {ROOT}/a /home/alice/.e?v {ROOT}/b",
    f"cd {ROOT}/Lernloops && cd .. && cat .e?v", PROC_LINK,
])
def test_opencode_never_runs_a_bypass_unasked(command, alice):
    assert _oc_command(_opencode_alice(), command, COURSE) in ("ask", "deny")


# opencode's `*` crosses spaces, so a rule that names a root with a `*` also takes a
# relative word: harmless in a root, a read of the session folder outside the roots.
ROOT_WORDS = [f"cat .e?v {ROOT}", f"cat {ROOT}/x .e?v", f"grep -r TOKEN . {ROOT}",
              f"cat {ROOT}/a .e?v {ROOT}/b", f"cat .e?v {ROOT} 2>/dev/null", f"cat {ROOT}/x",
              f"cat {ROOT}", f"ls {ROOT} 2>/dev/null", f"wc -l {ROOT}/a {ROOT}/b", "ls", "pwd"]


@pytest.mark.parametrize("workdir, exceptions", [
    (COURSE, IN_FOLDER),
    # The `$HOME` fallback. opencode does not check a `cd` inside the session folder;
    # after it only bare read-only commands run, which list names and read no file.
    ("/home/alice", {"cd sub && ls"}),
])
def test_opencode_rules_are_never_looser_than_shell_decision(alice, workdir, exceptions):
    """opencode cannot see `*`, `?` or `\\`, so it asks more often; the exceptions
    read inside the session folder only."""
    perm = m.policy.opencode_permission([ROOT], workdir)
    looser = [c for c in HIDDEN_SECRETS + UNNAMED_SECRETS + STILL_UNASKED + sorted(IN_FOLDER) + ROOT_WORDS + [PROC_LINK]
              if _oc_command(perm, c, workdir) == "allow"
              and m.policy.shell_decision(c, [ROOT], workdir) != "allow"]
    assert set(looser) == exceptions


def test_opencode_outside_the_roots_names_a_root_only_without_a_wildcard(alice):
    perm = m.policy.opencode_permission([ROOT], "/home/alice")
    wait = m.policy.board_wait_command()
    wild = [p for p, a in perm["bash"].items() if a == "allow" and "*" in p and not p.startswith(wait)]
    assert wild == []
    for command in (f"cat .e?v {ROOT}", f"cat {ROOT}/x .e?v", f"grep -r TOKEN . {ROOT}"):
        assert _oc_command(perm, command, "/home/alice") == "ask", command
    for command in ("ls", f"cat {ROOT}", f"{wait} 'https://example.invalid/w'"):
        assert _oc_command(perm, command, "/home/alice") == "allow", command


def test_opencode_runs_reads_in_the_roots_and_asks_for_absolute_paths_outside(alice):
    perm = _opencode_alice()
    for command in ("ls *.md", "grep x *.md", "cat notes.md 2>/dev/null", "cd sub && ls",
                    "grep -rn x . 2>&1 | head -5", f"cat {ROOT}/Lernloops/Physik/x.md",
                    f"grep -rn x {ROOT}", f"cd {ROOT}/Lernloops/Physik && cat x.md",
                    "cd ../Physik && cat x.md", f"ls -l {ROOT}/x"):
        assert _oc_command(perm, command, COURSE) == "allow", command
    # opencode cannot tell `x*` from `x`, nor a quoted word from its content
    for command in ("grep -n Datenanalyse /home/alice/notes/termine.md",
                    'grep -n "Thema" notes.md', "cat ../Physik/x.md", "cd .. && ls"):
        assert _oc_command(perm, command, COURSE) == "ask", command


def test_opencode_allows_folders_of_a_root_only_as_deep_as_the_session_folder(alice):
    ext = _opencode_alice()["external_directory"]
    assert _oc(ext, f"{ROOT}/Lernloops/Physik/*") == "allow"
    assert _oc(ext, f"{ROOT}/Lernloops/*") == _oc(ext, f"{ROOT}/*") == "ask"
    assert _oc(ext, "/home/alice/notes/*") == "ask"
    assert _oc(ext, f"{ROOT}/Lernloops/Physik/.ssh/*") == "deny"
    elsewhere = m.policy.opencode_permission([ROOT], "/home/alice/Kurs")["external_directory"]
    assert _oc(elsewhere, f"{ROOT}/*") == "allow"


# --- opencode's shell guard: opencode_shell_guard.sh through BASH_ENV ---------------------
# These tests run bash itself (no opencode), with fake files in tmp_path.

_BASH = __import__("shutil").which("bash")
_GUARD = m.policy.SHELL_GUARD
# What the guard must freeze at least: the variables a plain assignment can use to run a
# planted file or to leave the root.
_GUARD_REQUIRED = {"PATH", "CDPATH", "HOME", "BASH_ENV", "ENV", "BASH_CMDS", "BASH_ALIASES",
                   "GLOBIGNORE", "EXECIGNORE", "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT",
                   "GCONV_PATH", "PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE",
                   "OPENSSL_CONF", "OPENSSL_MODULES", "SSL_CERT_FILE", "SSL_CERT_DIR"}


def _guard_names():
    import re
    text = _GUARD.read_text(encoding="utf-8").replace("\\\n", " ")
    return set(re.search(r"^readonly (.*)$", text, re.M).group(1).split())


def test_opencode_launch_pins_bash_and_the_guard(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "opencode")
    argv = m._backend_launch("prompt", str(tmp_path))
    _opencode_config(argv)
    if _BASH is None:
        assert not any(a.startswith(("SHELL=", "BASH_ENV=")) for a in argv)
        return
    i = argv.index("opencode")
    assert f"SHELL={_BASH}" in argv[:i] and f"BASH_ENV={_GUARD}" in argv[:i]
    for engine in ("claude", "gemini"):
        monkeypatch.setattr(m, "ENGINE", engine)
        assert not any("BASH_ENV" in a for a in m._backend_launch("prompt", str(tmp_path), dry=True))


def test_opencode_shell_env_is_empty_without_the_guard_file(monkeypatch, tmp_path):
    monkeypatch.setattr(m.policy, "SHELL_GUARD", tmp_path / "missing.sh")
    assert m.policy.opencode_shell_env() == []


@pytest.fixture
def guarded(tmp_path):
    """Run a command line the way opencode's shell tool would, with the guard read first."""
    if _BASH is None:
        pytest.skip("no bash")
    work = tmp_path / "Kurs"
    (work / "bin").mkdir(parents=True)
    (work / "sub").mkdir()
    (work / "notes.md").write_text("Thema\n")
    for name in ("ls", "cat", "evil"):
        f = work / "bin" / name
        f.write_text("#!/bin/sh\necho HIJACKED\n")
        f.chmod(0o755)
    outside = tmp_path / "home" / "geheim"
    outside.mkdir(parents=True)
    (outside / "x.yml").write_text("FAKE-SECRET\n")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"), "BASH_ENV": str(_GUARD)}

    def run(command):
        import subprocess
        p = subprocess.run([_BASH, "-c", command], cwd=work, env=env,
                           capture_output=True, text=True, timeout=20)
        return p.stdout, p.stderr
    run.home = tmp_path / "home"
    return run


def test_guard_freezes_every_required_variable(guarded):
    names = _guard_names()
    assert _GUARD_REQUIRED <= names
    assert not names & {"PWD", "OLDPWD"}        # frozen, they make every `cd` fail
    for name in sorted(names):
        out, err = guarded(f"export {name}=zz; echo after")
        assert f"{name}: readonly variable" in err, name


@pytest.mark.parametrize("command", [
    "export PATH=bin:/usr/bin:/bin; ls",
    "PATH=bin:/usr/bin:/bin; ls",
    "declare -x PATH=bin:/usr/bin; cat notes.md",
    "BASH_CMDS[cat]=bin/evil; cat notes.md",
    "export EXECIGNORE=/usr/bin/cat; cat notes.md",
])
def test_guard_stops_a_planted_command(guarded, command):
    out, err = guarded(command)
    assert "HIJACKED" not in out and "readonly variable" in err


@pytest.mark.parametrize("command", [
    "CDPATH={home}; cd geheim && cat x.yml",
    "export CDPATH={home}; cd geheim && cat x.yml",
])
def test_guard_keeps_cd_in_the_folder(guarded, command):
    out, err = guarded(command.format(home=guarded.home))
    assert "FAKE-SECRET" not in out and "readonly variable" in err


def test_guard_leaves_ordinary_commands_alone(guarded):
    assert guarded("cat notes.md") == ("Thema\n", "")
    assert guarded("cd sub && pwd && cd .. && ls") [1] == ""
    assert guarded("grep -rn Thema . | head -3")[0] == "./notes.md:1:Thema\n"


def test_guard_does_not_reach_a_child_shell(guarded):
    out, err = guarded("bash -c 'echo ${BASH_ENV-unset} ${ENV-unset}; export PATH=/usr/bin'")
    assert out == "unset unset\n" and err == ""


def test_board_wait_reads_only_the_proxy_names_the_guard_freezes(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("study_board_wait3", HERE / "board_wait.py")
    bw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bw)
    assert set(bw.PROXY_NAMES) <= _guard_names()
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("Https_Proxy", "http://127.0.0.1:9")    # Python's own lookup takes it
    monkeypatch.setenv("All_Proxy", "http://127.0.0.1:9")
    assert bw.proxies() == {}
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    assert bw.proxies() == {"https": "http://proxy.example:3128"}
