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
    # last match wins: the redirect rule after every allow, the secret denies at the end
    allows = [i for i, k in enumerate(keys) if shell[k] == "allow"]
    endings = [i for i, k in enumerate(keys) if k.endswith(("2>/dev/null", "2>&1"))]
    assert shell["cat * 2>/dev/null"] == shell["ls 2>&1"] == "allow"
    assert keys.index("*>*") > max(set(allows) - set(endings)) and shell["*>*"] == "ask"
    assert min(endings) > keys.index("*>*") and shell["*>*"] == "ask"
    assert keys.index("*>*>*") > max(endings) and shell["*>*>*"] == "ask"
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
    "cd /tmp && cat a.txt || echo fehlt",
    'grep "f(x) > 0" notes.md',
    "date +%F",
    f'python3 {WAIT} "https://board.probable.work/b/abc/wait?t=x"',
    "cat f 2>/dev/null",
    "ls -t Kurs/x/ 2>/dev/null | head",
    "grep -rn x . 2>&1 | head -5",
    "ls 2>/dev/null && tail -3 todo.md 2>&1",
    'grep " 2>/dev/null; rm x" f',
])
def test_read_only_command_lines_run_unasked(command):
    assert m.policy.shell_decision(command) == "allow"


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
