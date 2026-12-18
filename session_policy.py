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
bare word may be a search term. Words are checked again after quote removal and brace
expansion. A command that may reach a secret without naming it asks: a glob or brace
word that may point outside the roots, a `cd` out of them, a recursive `grep` or `diff`
of a folder outside, `printf -v`. Claude Code gets the same from its auto mode and is not configured here.

opencode takes these as pattern rules (`opencode_permission`), last match wins. Tested
on opencode 2.5.1 against a fake model (2026-12-16): it checks a shell command per
sub-command (`;`, `|`, `&&`, newline, `$()`, backticks, subshells, `X=1 cmd`), but a
redirect stays part of the sub-command's text, so the `*>*` rule asks for it. The
two stderr endings are allowed after it, and `*>*>*` asks again for a second redirect.
It matches the raw text with `\\` read as `/`, so it cannot see a glob, quote removal or
a backslash: it asks for absolute paths outside the roots and for quotes. A `cd` it
resolves goes to `external_directory` instead. It never checks a bare `X=1` or `export`.
agy gets the same decisions from its PreToolUse hook agy_hook.py, which calls
`agy_decision` and sends "ask" as `force_ask`. The session runs in agy's auto mode,
because agy 1.5.31/1.5.32 still prompts in default mode after the hook allowed a call
(tested 2026-12-16, print mode and the interactive window).
"""
from __future__ import annotations

import fnmatch
import os
import re
import shlex
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOARD_WAIT = HERE / "board_wait.py"
SHELL_GUARD = HERE / "opencode_shell_guard.sh"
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


def opencode_shell_env() -> list[str]:
    """`env` arguments that make opencode's shell tool read SHELL_GUARD before each command.

    opencode runs a command through `$SHELL` when that is a POSIX shell and only bash
    reads BASH_ENV, so SHELL is pinned to bash. Without bash or the file: no arguments.
    """
    bash = shutil.which("bash")
    if not bash or not SHELL_GUARD.is_file():
        return []
    return [f"SHELL={bash}", f"BASH_ENV={SHELL_GUARD}"]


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
    # A marker that starts with `/` also asks at the start of a word (`cat environ`).
    word_ask = {f"* {m[1:]}*": "ask" for m in SECRET_MARKERS if m.startswith("/")}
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
    # opencode checks a `cd` target, and a file or folder of its read, grep, glob and
    # edit tools outside the session folder, here as `<folder>/*`. It resolves every
    # `cd` of a command line against the session folder, so `cd ../x; cd ../../y` could
    # climb out of a root while each check stays inside. A root that holds the session
    # folder therefore allows only folders at least as deep as the session folder.
    outside: dict = {"*": "ask"}
    for root in roots:
        depth = 0
        if inside and _under(real, root) and real != root:
            depth = len(os.path.relpath(real, root).split(os.sep))
        outside[root + "/*" * (depth + 1)] = "allow"
    outside.update(path_deny)
    # opencode matches the raw text of each sub-command. A pattern cannot tell `*` or `?`
    # from other characters and reads `\` as `/`, so a glob is invisible. So every
    # absolute word asks unless it lies in a root (`* /*`), and quotes, `~`, `..`, `[`,
    # `{`, `<`, `$`, a tab and any `cd` the scanner hands over as text ask. Each pattern
    # holds once in a dict, so a repeated rule gets a spare `*`.
    shell: dict = {"*": "ask"}
    for name in READ_ONLY_COMMANDS:
        shell[name] = "allow"
        if inside:
            shell[f"{name} *"] = "allow"
    shell[f"{board_wait_command()} *"] = "allow"
    shell["* /*"] = "ask"             # an absolute word, allowed again below in a root
    # A `*` here also matches relative words (`cat .e?v <root>`), which shell_decision
    # asks for when the session folder lies outside the roots. There only the exact
    # forms stay.
    in_root = (lambda name, root: (f"{name} {root}", f"{name} {root} *", f"{name} {root}/*",
               f"{name} * {root}", f"{name} * {root} *", f"{name} * {root}/*")
               if inside else (f"{name} {root}",))
    for root in roots:
        for name in READ_ONLY_COMMANDS:
            for form in in_root(name, root):
                shell[form] = "allow"
    shell["* /* /*"] = "ask"
    for ra in roots if inside else ():
        for rb in roots:
            for name in READ_ONLY_COMMANDS:
                shell[f"{name} {ra}/* {rb}/*"] = "allow"
                shell[f"{name} * {ra}/* {rb}/*"] = "allow"
    shell["* /* /* /*"] = "ask"
    shell["*>*"] = "ask"              # the rules above also match a redirect
    for name in READ_ONLY_COMMANDS:   # a trailing stderr redirect only
        for end in STDERR_ENDINGS:
            shell[f"{name} {end}"] = "allow"
            if inside:
                shell[f"{name} * {end}"] = "allow"
    shell["* /*>*"] = "ask"
    for root in roots:
        for name in READ_ONLY_COMMANDS:
            for end in STDERR_ENDINGS:
                for form in in_root(name, root):
                    if not form.endswith(" *"):
                        shell[f"{form} {end}"] = "allow"
    shell["* /* /*>*"] = "ask"
    shell["*>*>*"] = "ask"            # a second redirect in front of the ending
    # `\` reads as `/`, so `.\.` (bash: `..`) shows as `./.`; a backslash before a
    # newline joins two lines in bash. An absolute path glued to an option (`=/x`,
    # `-f/x`) has no space before its `/`; `date -f` prints the lines of the file it
    # reads. `printf -v` sets a variable such as PATH or CDPATH.
    for mark in ("\"", "'", "~", "..", "./.", "=/", "[", "{", "<", "$", "`", "\t", "\n"):
        shell[f"*{mark}*"] = "ask"
    for form in ("* -?/*", "date *f/*", "printf *-v*"):
        shell[form] = "ask"
    wait = board_wait_command()
    shell[f"{wait} **"] = "allow"      # its URL stands in quotes
    for mark in (">", "<", "$", "`", "\n"):
        shell[f"{wait} *{mark}*"] = "ask"
    # opencode hands a `cd` over as text only when it cannot resolve the target (none,
    # `-`, `$x`, a brace or a redirect after it); `cd *` above is the allow's own key.
    shell["cd*"] = "ask"
    shell.update(shell_ask)
    shell.update(shell_deny)
    shell.update(word_ask)
    shell.update(deny)
    return {
        "read": {"*": "allow", **path_deny},
        "edit": edit,
        "bash": shell,
        "external_directory": outside,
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
_STDERR_MARK = "\x00stderr"   # stands in for a dropped ending; a line with NUL asks
                              # before its sub-commands are read
_STDERR_END = re.compile(
    r"(?<=\S) (?:" + "|".join(map(re.escape, STDERR_ENDINGS)) + r")(?=\s*(?:$|;|\|\||\||&&))")


def _brace_words(word: str, limit: int = 64) -> list[str] | None:
    """The words bash makes of `word` by brace expansion (`a{b,c}` -> `ab`, `ac`);
    `[word]` without one, None for a sequence (`{1..3}`) or more than `limit` words."""
    i = 0
    while i < len(word):
        if word[i] != "{":
            i += 1
            continue
        depth, commas, end = 0, [], -1
        for j in range(i, len(word)):
            if word[j] == "{":
                depth += 1
            elif word[j] == "}":
                depth -= 1
                if depth == 0:
                    end = j
                    break
            elif word[j] == "," and depth == 1:
                commas.append(j)
        if end < 0 or not commas:
            if end > 0 and ".." in word[i:end]:
                return None
            i += 1          # a lone `{` or `{x}` stays as it is
            continue
        out: list[str] = []
        for a, b in zip([i] + commas, commas + [end]):
            more = _brace_words(word[:i] + word[a + 1:b] + word[end + 1:], limit)
            if more is None:
                return None
            out.extend(more)
            if len(out) > limit:
                return None
        return out
    return [word]


def _secret_word(word: str) -> str | None:
    """"deny" or "ask" for one shell word after quote removal, None when it is fine."""
    if any(m in word for m in SECRET_MARKERS):
        return "deny"
    path_like = "/" in word or word.startswith((".", "~"))
    if word.endswith(SECRET_ENDINGS):
        return "deny" if path_like else "ask"
    if any(m in "/" + word for m in SECRET_MARKERS):
        # `environ`, `.gemini/x`: a marker that starts with `/`, here at the word start
        return "deny" if "/" in word else "ask"
    return None


def _in_roots(path: str, roots: list[str]) -> bool:
    return any(_under(path, r) for r in roots)


def _outside(word: str, cwds: set[str], roots: list[str]) -> bool:
    """True when a glob, brace or recursive word may reach outside the roots: an
    absolute or `~` path not under a root, `..`, a part that can match `..` (`.*`),
    or a relative path while one possible working folder lies outside."""
    if ".." in word.split("/"):
        return True
    if word.startswith("~"):
        if word != "~" and not word.startswith("~/"):
            return True     # ~user, ~+, ~-
        word = os.path.expanduser("~") + word[1:]
    parts = word.split("/")
    fixed: list[str] = []
    for part in parts:
        if any(ch in part for ch in "*?[{"):
            break
        fixed.append(part)
    for part in parts[len(fixed):]:
        if part[:1] in (".", "[") and fnmatch.fnmatchcase("..", part):
            return True     # some shells let `.*` match `..`
    prefix = "/".join(fixed)
    if word.startswith("/"):
        bases = [prefix or "/"]
    else:
        bases = [os.path.join(c, prefix) for c in cwds]
    return not all(_in_roots(os.path.realpath(b), roots) for b in bases)


_RECURSE = {"grep": ("rRd", "efmABCDd", ("recursive", "dereference-recursive", "directories")),
            "diff": ("r", "xXSIFLDCUW", ("recursive",))}
_ARG_LONG = {"regexp", "file", "max-count", "after-context", "before-context", "context",
             "devices", "directories", "label", "include", "exclude", "exclude-from",
             "exclude-dir", "binary-files", "group-separator", "exclude-from", "ignore-matching-lines",
             "show-function-line", "label", "unidirectional-new-file", "starting-file"}


def _recursive_paths(seg: list[str]) -> list[str] | None:
    """The folders a recursive `grep` or `diff` reads (`.` without one); None when the
    command does not recurse. Long options count by any prefix (`--rec`), as getopt
    takes them, and `-d`/`--directories` in any form counts as recursive."""
    rule = _RECURSE.get(seg[0])
    if rule is None:
        return None
    short_rec, short_arg, long_rec = rule
    recursive, explicit, done = False, False, False
    words: list[str] = []
    args = seg[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if done or a == "-" or not a.startswith("-"):
            words.append(a)
        elif a == "--":
            done = True
        elif a.startswith("--"):
            opt, _, value = a[2:].partition("=")
            if any(x.startswith(opt) for x in long_rec):
                recursive = True
            if any(x.startswith(opt) for x in ("regexp", "file")) and seg[0] == "grep":
                explicit = True
            fromto = (seg[0] == "diff" and bool(opt)
                      and any(x.startswith(opt) for x in ("from-file", "to-file")))
            if fromto:
                words.append(value if "=" in a else (args[i + 1] if i + 1 < len(args) else ""))
            if "=" not in a and (fromto or opt in _ARG_LONG):
                i += 1
        else:
            for k, ch in enumerate(a[1:]):
                if ch in short_rec:
                    recursive = True
                if ch in short_arg:
                    if seg[0] == "grep" and ch in "ef":
                        explicit = True
                    if k == len(a) - 2:
                        i += 1      # the value is the next word
                    break
        i += 1
    if not recursive:
        return None
    if seg[0] == "grep" and not explicit:
        words = words[1:]           # the pattern
    return words or ["."]


def _cd_targets(seg: list[str], cwds: set[str]) -> set[str] | None:
    """Where a `cd` from `cwds` may lead, or None when that cannot be known: no target,
    `-`, a glob or brace, `~user`, or CDPATH."""
    args = seg[1:]
    while args and re.fullmatch(r"-[LPe@]+", args[0]):
        args = args[1:]
    if args[:1] == ["--"]:
        args = args[1:]
    if len(args) != 1 or args[0] in ("", "-") or any(ch in args[0] for ch in "*?[{"):
        return None
    target = args[0]
    if target.startswith("~"):
        if target != "~" and not target.startswith("~/"):
            return None
        target = os.path.expanduser("~") + target[1:]
    elif not target.startswith("/") and os.environ.get("CDPATH"):
        return None
    found = set()
    for c in cwds:
        joined = os.path.join(c, target)
        found.update({os.path.normpath(joined), os.path.realpath(joined)})
    return found


def _cd(seg: list[str], cwds: set[str], roots: list[str]) -> bool:
    """Check a `cd` against the roots and add where it may lead to `cwds`; False when
    it asks: a target `_cd_targets` cannot know, or a target outside."""
    found = _cd_targets(seg, cwds)
    if found is None or not all(
            _in_roots(p, roots) and _in_roots(os.path.realpath(p), roots) for p in found):
        return False
    cwds.update(found)  # the cd may fail or run in a pipe, so the old folders stay
    return True


def _segment(seg: list[str], cwds: set[str], roots: list[str]) -> str:
    """"allow" or "ask" for one read-only sub-command (secrets are checked before)."""
    if seg[0] == "cd":
        return "allow" if _cd(seg, cwds, roots) else "ask"
    for tok in seg[1:]:
        words = _brace_words(tok)
        if words is None:
            return "ask"
        globbed = len(words) > 1 or words != [tok]
        for word in words:
            if (globbed or any(ch in word for ch in "*?[")) and _outside(word, cwds, roots):
                return "ask"
    paths = _recursive_paths(seg)
    if paths and any(_outside(p, cwds, roots) or not _in_roots(
            os.path.realpath(p if p.startswith("/") else os.path.join(c, os.path.expanduser(p))),
            roots) for p in paths for c in cwds):
        return "ask"
    return "allow"


def _symlink_secret(seg: list[str], cwds: set[str]) -> bool:
    """True when a word names an existing link whose target looks like a secret."""
    for tok in seg[1:]:
        if tok.startswith("-") or any(ch in tok for ch in "*?[{"):
            continue
        for c in cwds:
            path = os.path.join(c, os.path.expanduser(tok))
            if os.path.lexists(path):
                real = os.path.realpath(path)
                if real != os.path.abspath(path) and has_secret(real):
                    return True
    return False


def _links_to_secret(segments: list[list[str]], cwds: set[str]) -> bool:
    """True when a sub-command names a link to a secret. Follows each `cd` and `pushd`
    wherever it may lead, inside the roots or not, so neither a `cd` nor an ask earlier
    in the line hides the refusal."""
    seen = set(cwds)
    for seg in segments:
        if not seg:
            continue
        if _symlink_secret(seg, seen):
            return True
        if seg[0] in ("cd", "pushd"):
            seen.update(_cd_targets(seg, seen) or ())
    return False


def shell_decision(command: str, roots: list[str] | None = None,
                   cwd: str | None = None) -> str:
    """"allow", "ask" or "deny" for one shell command line run in `cwd` (default: this
    process's folder); `roots` from `edit_roots`. Every sub-command must be a read-only
    command or board_wait.py, with no redirect (a trailing `2>/dev/null` or `2>&1`
    excepted), substitution, background job or variable expansion.

    Secrets are checked in the raw text and in each word after quote removal and brace
    expansion, so `.e""nv` and `{.e,x}nv` count as `.env`. Reads may go anywhere, but
    a glob or brace word, a `cd` and a recursive `grep`/`diff` ask when they may reach
    outside the roots: a secret file then has no name in the command."""
    if any(m in command for m in SECRET_MARKERS):
        return "deny"
    words = [w for w in _SHELL_WORD.findall(command) if w.endswith(SECRET_ENDINGS)]
    if any("/" in w or w.startswith((".", "~")) for w in words):
        return "deny"           # a path to a file that looks like a secret
    # An "ask" waits until every word has been checked for "deny" below, so a bare
    # word or a `$` earlier in the line cannot turn a later `.e""nv` into "ask".
    ask = bool(words)           # a bare word: a file in this folder or a search term
    if "\x00" in command:
        ask = True
    # Anything the shell expands or that starts another command or writes a file.
    if any(ch in command for ch in ("`", "$", "\n", "\r")):
        ask = True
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
    punct = set(";|&()<>")
    for tok in tokens:
        if tok == _STDERR_MARK or (tok and set(tok) <= punct):
            continue
        words = _brace_words(tok)
        for word in words or [tok]:
            found = _secret_word(word)
            if found == "deny":
                return "deny"
            if found:
                ask = True
    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok in _SEPARATORS:
            segments.append([])
        elif set(tok) <= punct:
            ask = True          # redirects, subshells, `&`, `;;`, `|&` and the like
        else:
            segments[-1].append(tok)
    roots = [os.path.realpath(r) for r in roots or [] if r]
    cwds = {os.path.realpath(cwd or os.getcwd())}
    if _links_to_secret(segments, cwds):
        return "deny"           # a link to a secret, in any sub-command, also after a cd
    if ask:
        return "ask"
    wait = str(BOARD_WAIT)
    decision = "allow"
    for seg in segments:
        if seg and seg[-1] == _STDERR_MARK:
            seg = seg[:-1]
            if not seg or seg[0] not in READ_ONLY_COMMANDS:
                return "ask"    # the ending counts after a read-only command only
        if not seg or _STDERR_MARK in seg:
            return "ask"
        if "=" in seg[0]:
            return "ask"        # VAR=value cmd
        if seg[0] == "printf" and any(w.startswith("-v") for w in seg[1:]):
            return "ask"        # `printf -v PATH x` sets a variable
        if seg[0] in READ_ONLY_COMMANDS:
            if _segment(seg, cwds, roots) == "ask":
                decision = "ask"
            continue
        if seg[:2] == ["python3", wait] and len(seg) >= 3:
            continue
        return "ask"
    return decision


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
        if not isinstance(command, str):
            return "ask"
        session = os.path.realpath(str(call.get("cwd") or os.getcwd()))
        run_in = args.get("Cwd")
        outside = False
        if isinstance(run_in, str):
            run_in = os.path.realpath(os.path.join(session, os.path.expanduser(run_in)))
            outside = run_in != session and not _in_roots(run_in, roots)
        elif run_in is not None:
            run_in, outside = None, True
        # A `Cwd` out of the roots is like a `cd` there: an allow becomes ask, and a
        # deny stays a deny.
        decision = shell_decision(command, roots, run_in or session)
        return "ask" if outside and decision == "allow" else decision
    if name in AGY_READ or name in AGY_WRITE:
        paths = _paths(args, cwd)
        if paths is None:
            return "ask"
        if any(has_secret(p) for p in paths):
            return "deny"
        if name == "grep_search":
            # it searches a folder recursively; outside the roots a secret has no name
            where = paths or [os.path.realpath(cwd)]
            if any(not os.path.isfile(p) and not _in_roots(p, roots) for p in where):
                return "ask"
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
