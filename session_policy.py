"""What an interactive opencode or agy study session may do without asking.

The sessions read StudOn material, which is untrusted. So they run without a prompt
only what cannot change anything or send anything away:

- reading files, and the read-only commands in READ_ONLY_COMMANDS, also chained
  with `;`, `|`, `&&` or `||`;
- edits under the user's study root (STUDY_ROOT or `--set-root`) and under the
  session's own folder, but never in the home folder itself or above it
  (`edit_roots`), and never in a file an agent harness or git loads as
  configuration (CONFIG_MARKERS): those ask;
- the Tutor Board tools and board_wait.py, the fixed command that waits for the user
  on the board.

Everything else asks: other commands, redirects (`>`) other than a trailing
`2>/dev/null` or `2>&1` on a read-only command, command substitution, web fetch and
search, writes outside the root. Paths that look like secrets (SECRET_MARKERS
anywhere, SECRET_ENDINGS at the end) are refused. In a shell command a word with a
SECRET_ENDING is refused when it looks like a path and asks when it is bare, because a
bare word may be a search term. Claude Code gets the same from its auto mode and is not configured here.

opencode takes these as pattern rules (`opencode_permission`), last match wins. Tested
on opencode 2.5.1 against a fake model (2026-12-16): it checks a shell command per
sub-command (`;`, `|`, `&&`, newline, `$()`, backticks, subshells, `X=1 cmd`), but a
redirect stays part of the sub-command's text, so the `*>*` rule asks for it. The
two stderr endings are allowed after it, and `*>*>*` asks again for a second redirect.
agy gets the same decisions from its PreToolUse hook agy_hook.py, which calls
`agy_decision` and sends "ask" as `force_ask`. The session runs in agy's auto mode,
because agy 1.5.31/1.5.32 still prompts in default mode after the hook allowed a call
(tested 2026-12-16, print mode and the interactive window).
"""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOARD_WAIT = HERE / "board_wait.py"
BOARD_MCP_NAME = "tutor-board"
BOARD_MCP_URL = "https://board.probable.work/mcp"
ENV_PREFIXES = ("STUDY_", "STUDYCLAUDE_", "OPENSTUDY_")

# Commands that only read and print. Left out on purpose: sed and awk (they can write
# and run commands), find (-exec, -delete), sort and uniq (write an output file),
# tree (-o), pdftotext and file (write files), anything that fetches.
READ_ONLY_COMMANDS = (
    "basename", "cat", "cd", "cut", "date", "diff", "dirname", "du", "echo", "grep",
    "head", "ls", "nl", "printf", "pwd", "realpath", "stat", "tail", "tr", "wc",
)

# A path or command that contains one of these is refused: keys, env files, tokens of
# the engines themselves (agy's mcp_config.json carries the board's bearer token).
SECRET_MARKERS = (
    ".ssh", ".env", ".gnupg", ".netrc", "credential", "id_rsa", "id_ed25519", ".pem",
    "/.gemini/", "opencode/auth", "opencode.db", "opencode/service.json", "mcp_config",
    "client_secret", "refresh_token", "/auth.json", "/gh/hosts", "/.docker/config",
    "/environ",
)

# A path that ends in one of these is refused too (`~/.example_env`,
# `~/.example-token`, `api.key`, `svc.token`). Only at the end of a path, so
# `tokenizer.py` and `local_atomic_envs.py` stay readable. In a shell command a word that
# looks like a path (`~/.example_env`, `x/api.key`, `.board_token`) is refused too; a
# bare word may be a search term (`grep eos_token model.py`), so it asks.
SECRET_ENDINGS = ("_env", "_token", "-token", ".token", ".key")
_SHELL_WORD = re.compile(r"[^\s'\"`;|&()<>]+")


# A file whose path contains one of these is configuration that a harness or git runs or
# obeys on a later start (hooks, plugins, settings, the course list). An edit there asks,
# also under the study root.
CONFIG_MARKERS = (
    "/.claude/", "/.opencode/", "/opencode.json", "/.agents/", "/.agent/", "/_agents/",
    "/_agent/", "/.gemini/", "/.git/", "/.vscode/", "/.envrc", "/.study/",
)


def env(name: str, default: str | None = None) -> str | None:
    """``STUDY_<name>``, else the old ``STUDYCLAUDE_<name>`` / ``OPENSTUDY_<name>``."""
    for prefix in ENV_PREFIXES:
        value = os.environ.get(prefix + name)
        if value:
            return value
    return default


def board_mcp_url() -> str:
    return env("BOARD_MCP_URL") or BOARD_MCP_URL


def board_wait_command() -> str:
    """The command prefix a session runs to wait for the user on the board."""
    return f"python3 {shlex.quote(str(BOARD_WAIT))}"


def has_secret(path: str) -> bool:
    """True for a path that looks like a secret file."""
    return any(m in path for m in SECRET_MARKERS) or path.endswith(SECRET_ENDINGS)


def is_config(path: str) -> bool:
    return any(m in path for m in CONFIG_MARKERS)


def edit_roots(study_root: str | None, workdir: str) -> list[str]:
    """The folders a session may edit without asking: the study root and the
    session's folder, each left out when it is the home folder, a folder above it
    or `/`, and the folder left out when it lies inside the root."""
    home = os.path.realpath(os.path.expanduser("~"))
    roots: list[str] = []
    for candidate in (study_root, workdir):
        if not candidate:
            continue
        root = os.path.realpath(os.path.expanduser(candidate))
        if root == "/" or home == root or home.startswith(root.rstrip("/") + "/"):
            continue
        if not any(_under(root, r) for r in roots):
            roots.append(root)
    return roots


# --- opencode -------------------------------------------------------------------

def opencode_permission(roots: list[str], workdir: str | None = None) -> dict:
    """The `permission` block of an interactive opencode session started in `workdir`;
    `roots` from `edit_roots`, empty for no edits without asking.

    Key names as opencode 2.5.1 parses them: `bash` is its `shell` action, `edit`
    also covers write and patch. Each value is a pattern map, last match wins, so
    the secret denies come last. opencode matches an edit against the path relative
    to the session folder when the file lies inside it (or inside the git repo around
    it, then as `../…`) and against the absolute path otherwise (tested on 2.5.1). So
    a session folder inside a root allows relative paths, and `/…` and `../…` paths
    ask unless they lie under a root.
    """
    deny = {f"*{m}*": "deny" for m in SECRET_MARKERS}
    path_deny = {**deny, **{f"*{end}": "deny" for end in SECRET_ENDINGS}}
    # In a shell command an ending may be a search term, so it asks there.
    # opencode's `*` crosses spaces, so a `/` anywhere before the word refuses it there.
    shell_ask, shell_deny = {}, {}
    for end in SECRET_ENDINGS:
        for after in ("", " *", "\"*", "'*"):
            shell_ask[f"*{end}{after}"] = "ask"
            for before in ("/", " .", "\".", "'."):
                shell_deny[f"*{before}*{end}{after}"] = "deny"
    real = os.path.realpath(workdir) if workdir else ""
    inside = bool(real) and any(_under(real, os.path.realpath(r)) for r in roots)
    edit: dict = {"*": "allow" if inside else "ask"}
    if inside:
        edit.update({"/*": "ask", "..": "ask", "../*": "ask"})
    if roots:
        edit.update({f"{root}/**": "allow" for root in roots})
        edit.update({f"*{m}*": "ask" for m in CONFIG_MARKERS})
        edit.update({f"{m[1:]}*": "ask" for m in CONFIG_MARKERS})
    edit.update(path_deny)
    shell: dict = {"*": "ask"}
    for name in READ_ONLY_COMMANDS:
        shell[name] = "allow"
        shell[f"{name} *"] = "allow"
    shell[f"{board_wait_command()} *"] = "allow"
    shell["*>*"] = "ask"
    for name in READ_ONLY_COMMANDS:   # a trailing stderr redirect only
        for end in STDERR_ENDINGS:
            shell[f"{name} {end}"] = "allow"
            shell[f"{name} * {end}"] = "allow"
    shell["*>*>*"] = "ask"            # a second redirect in front of the ending
    shell.update(shell_ask)
    shell.update(shell_deny)
    shell.update(deny)
    return {
        "read": {"*": "allow", **path_deny},
        "edit": edit,
        "bash": shell,
        "external_directory": {"*": "allow", **path_deny},
        "webfetch": "ask",
        "websearch": "ask",
    }


# --- agy --------------------------------------------------------------------------

AGY_READ = {"read_file", "view_file", "list_dir", "grep_search", "find_by_name"}
AGY_WRITE = {"write_file", "edit_file", "write_to_file", "replace_file_content",
             "multi_replace_file_content"}
AGY_SHELL = {"run_command"}
# Bookkeeping that changes nothing outside agy.
AGY_QUIET = {"update_steps", "finish"}

_SEPARATORS = {";", "|", "&&", "||"}

# Endings a read-only sub-command may carry (owner, 2026-12-16): they only drop or merge
# the error output. Exactly these spellings, with one space before them, as opencode's
# patterns match them.
STDERR_ENDINGS = ("2>/dev/null", "2>&1")
_STDERR_MARK = "\x00stderr"   # stands in for a dropped ending; NUL never reaches here
_STDERR_END = re.compile(
    r"(?<=\S) (?:" + "|".join(map(re.escape, STDERR_ENDINGS)) + r")(?=\s*(?:$|;|\|\||\||&&))")


def shell_decision(command: str) -> str:
    """"allow", "ask" or "deny" for one shell command line, the way the opencode
    rules decide it: every sub-command must be a read-only command or board_wait.py,
    with no redirect (a trailing `2>/dev/null` or `2>&1` excepted), substitution,
    background job or variable expansion."""
    if any(m in command for m in SECRET_MARKERS):
        return "deny"
    words = [w for w in _SHELL_WORD.findall(command) if w.endswith(SECRET_ENDINGS)]
    if any("/" in w or w.startswith((".", "~")) for w in words):
        return "deny"           # a path to a file that looks like a secret
    if words:
        return "ask"            # a bare word: a file in this folder or a search term
    if "\x00" in command:
        return "ask"
    # Anything the shell expands or that starts another command or writes a file.
    if any(ch in command for ch in ("`", "$", "\n", "\r")):
        return "ask"
    # A trailing `2>/dev/null` or `2>&1` before a separator or the end is dropped; any
    # other `>` stays and asks below. The endings hold no quote, so dropping one inside
    # a quoted string changes only that string.
    command = _STDERR_END.sub(" " + _STDERR_MARK, command)
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";|&()<>")
        lexer.whitespace_split = True
        lexer.commenters = ""   # bash reads `a#b; rm x` as two commands, shlex as one
        tokens = list(lexer)
    except ValueError:
        return "ask"
    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok in _SEPARATORS:
            segments.append([])
        elif set(tok) <= set(";|&()<>"):
            return "ask"        # redirects, subshells, `&`, `;;`, `|&` and the like
        else:
            segments[-1].append(tok)
    wait = str(BOARD_WAIT)
    for seg in segments:
        if seg and seg[-1] == _STDERR_MARK:
            seg = seg[:-1]
            if not seg or seg[0] not in READ_ONLY_COMMANDS:
                return "ask"    # the ending counts after a read-only command only
        if not seg or _STDERR_MARK in seg:
            return "ask"
        if "=" in seg[0]:
            return "ask"        # VAR=value cmd
        if seg[0] in READ_ONLY_COMMANDS:
            continue
        if seg[:2] == ["python3", wait] and len(seg) >= 3:
            continue
        return "ask"
    return "allow"


def _paths(args: dict, cwd: str) -> list[str] | None:
    """The path arguments of an agy file tool, resolved; None when one is not a path."""
    found = []
    for key, value in args.items():
        k = key.lower()
        if "content" in k or not ("path" in k or "file" in k or k in ("directory", "dir")):
            continue
        for v in value if isinstance(value, list) else [value]:
            if v is None or isinstance(v, (bool, int, float)):
                continue
            if not isinstance(v, str) or "://" in v:
                return None
            found.append(os.path.realpath(os.path.join(cwd, os.path.expanduser(v))))
    return found


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def agy_decision(call: dict, roots: list[str]) -> str:
    """"allow", "ask" or "deny" for one agy tool call (the hook's stdin JSON);
    `roots` from `edit_roots`, empty for no writes without asking."""
    tool = call.get("toolCall") or call
    name = str(tool.get("name") or "")
    args = tool.get("args") or {}
    if not isinstance(args, dict):
        return "ask"
    roots = [os.path.realpath(r) for r in roots if r]
    cwd = str(call.get("cwd") or args.get("Cwd") or os.getcwd())
    if name in AGY_SHELL:
        command = args.get("CommandLine")
        return shell_decision(command) if isinstance(command, str) else "ask"
    if name in AGY_READ or name in AGY_WRITE:
        paths = _paths(args, cwd)
        if paths is None:
            return "ask"
        if any(has_secret(p) for p in paths):
            return "deny"
        if name in AGY_READ:
            return "allow"
        if not paths or any(is_config(p) for p in paths):
            return "ask"
        return "allow" if all(any(_under(p, r) for r in roots) for p in paths) else "ask"
    if name in AGY_QUIET:
        return "allow"
    if BOARD_MCP_NAME in name or BOARD_MCP_NAME.replace("-", "_") in name:
        return "allow"
    return "ask"
