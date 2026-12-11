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


def test_interactive_claude_asks_instead_of_inheriting_the_users_mode(tmp_path):
    argv = m._backend_launch("prompt", str(tmp_path))
    assert argv[0] == "claude"
    i = argv.index("--permission-mode")
    assert argv[i + 1] == "default"


def test_interactive_opencode_asks_before_edit_shell_fetch_and_outside_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ENGINE", "opencode")
    perm = _opencode_config(m._backend_launch("prompt", str(tmp_path)))["permission"]
    for key in ("edit", "bash", "webfetch", "external_directory"):
        assert perm[key] == "ask", key
    assert "allow" not in perm.values()
