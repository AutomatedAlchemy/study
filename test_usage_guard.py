"""Offline tests for usage_guard: no request leaves the machine."""
import importlib.util
import json
import os
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("study_usage_guard", HERE / "usage_guard.py")
ug = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ug)


def _creds(tmp_path, monkeypatch, **oauth):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    path = tmp_path / ".credentials.json"
    path.write_text(json.dumps({"claudeAiOauth": oauth, "other": 1}))
    os.chmod(path, 0o600)
    return path


def test_peak_counts_session_and_weekly_but_not_a_model_scoped_limit():
    usage = {"limits": [{"kind": "session", "percent": 12},
                        {"kind": "weekly_all", "percent": 91},
                        {"kind": "weekly_scoped", "percent": 100}]}
    assert ug.peak_percent(usage) == 91


def test_peak_falls_back_to_the_window_fields():
    usage = {"five_hour": {"utilization": 30.0}, "seven_day": {"utilization": 88.5}}
    assert ug.peak_percent(usage) == 88.5
    assert ug.peak_percent({}) is None


def test_weekly_percent_reads_the_weekly_all_limit():
    usage = {"limits": [{"kind": "session", "percent": 12},
                        {"kind": "weekly_all", "percent": 91},
                        {"kind": "weekly_scoped", "percent": 100}]}
    assert ug.weekly_percent(usage) == 91


def test_weekly_percent_falls_back_to_seven_day():
    assert ug.weekly_percent({"five_hour": {"utilization": 30.0}, "seven_day": {"utilization": 88.5}}) == 88.5
    # a limits list without weekly_all does not hide the seven_day field
    usage = {"limits": [{"kind": "session", "percent": 12}], "seven_day": {"utilization": 40}}
    assert ug.weekly_percent(usage) == 40.0


def test_weekly_percent_ignores_other_limits_and_missing_fields():
    assert ug.weekly_percent({"limits": [{"kind": "session", "percent": 12},
                                         {"kind": "weekly_scoped", "percent": 100}]}) is None
    assert ug.weekly_percent({"limits": [{"kind": "weekly_all"}, "junk"]}) is None
    assert ug.weekly_percent({"seven_day": {}, "five_hour": {"utilization": 30}}) is None
    assert ug.weekly_percent({"seven_day": None}) is None
    assert ug.weekly_percent({}) is None


def test_a_valid_token_is_used_without_a_refresh(tmp_path, monkeypatch):
    _creds(tmp_path, monkeypatch, accessToken="a1", refreshToken="r1", expiresAt=10_000_000)
    monkeypatch.setattr(ug, "_post_json", lambda *a: (_ for _ in ()).throw(AssertionError("refresh")))
    assert ug.access_token(now_ms=1_000) == "a1"


def test_an_expired_token_is_refreshed_and_written_back(tmp_path, monkeypatch):
    path = _creds(tmp_path, monkeypatch, accessToken="old", refreshToken="r1",
                  expiresAt=500, scopes=["user:inference", "user:profile"])
    sent = {}

    def post(url, payload):
        sent.update(url=url, payload=payload)
        return {"access_token": "new", "refresh_token": "r2", "expires_in": 3600}

    monkeypatch.setattr(ug, "_post_json", post)
    assert ug.access_token(now_ms=1_000) == "new"
    assert sent["payload"] == {"grant_type": "refresh_token", "refresh_token": "r1",
                               "client_id": ug.CLIENT_ID, "scope": "user:inference user:profile"}
    saved = json.loads(path.read_text())
    assert saved["other"] == 1
    assert saved["claudeAiOauth"]["accessToken"] == "new"
    assert saved["claudeAiOauth"]["refreshToken"] == "r2"
    assert saved["claudeAiOauth"]["expiresAt"] == 1_000 + 3_600_000
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_a_failed_refresh_leaves_the_file_alone(tmp_path, monkeypatch):
    path = _creds(tmp_path, monkeypatch, accessToken="old", refreshToken="r1", expiresAt=500)
    before = path.read_text()
    monkeypatch.setattr(ug, "_post_json", lambda *a: (_ for _ in ()).throw(OSError("offline")))
    assert ug.access_token(now_ms=1_000) is None
    assert ug.current_percent() is None
    assert path.read_text() == before


def test_no_credentials_means_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert ug.current_percent() is None


def test_no_refresh_when_the_credentials_cannot_be_written_back(tmp_path, monkeypatch):
    path = _creds(tmp_path, monkeypatch, accessToken="old", refreshToken="r1", expiresAt=500)
    before = path.read_text()
    monkeypatch.setattr(ug, "_writable", lambda p: False)
    monkeypatch.setattr(ug, "_post_json", lambda *a: (_ for _ in ()).throw(AssertionError("refresh")))
    assert ug.access_token(now_ms=1_000) is None
    assert path.read_text() == before


def test_a_failed_write_back_warns_on_stderr_and_still_returns_the_token(tmp_path, monkeypatch, capsys):
    path = _creds(tmp_path, monkeypatch, accessToken="old", refreshToken="r1", expiresAt=500)
    monkeypatch.setattr(ug, "_post_json", lambda *a: {"access_token": "new", "refresh_token": "r2",
                                                      "expires_in": 3600})
    monkeypatch.setattr(ug, "_write_credentials", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    assert ug.access_token(now_ms=1_000) == "new"
    err = capsys.readouterr().err
    assert str(path) in err and "login" in err and "disk full" in err


def test_write_credentials_works_without_fchmod_and_cleans_up_on_failure(tmp_path, monkeypatch):
    target = tmp_path / ".credentials.json"
    monkeypatch.delattr(ug.os, "fchmod")                       # Windows has none
    ug._write_credentials(target, {"a": 1})
    assert json.loads(target.read_text()) == {"a": 1}
    monkeypatch.undo()
    monkeypatch.setattr(ug.os, "fchmod", lambda *a: (_ for _ in ()).throw(OSError("denied")))
    with pytest.raises(OSError):
        ug._write_credentials(target, {"a": 2})
    assert json.loads(target.read_text()) == {"a": 1} and not list(tmp_path.glob(".credentials.*.tmp"))


def test_unreadable_file_at_write_back_warns_but_a_rotation_by_others_does_not(tmp_path, monkeypatch, capsys):
    path = _creds(tmp_path, monkeypatch, accessToken="old", refreshToken="r1", expiresAt=500)

    def post(url, payload):
        path.write_text("{not json")                           # half-written at this moment
        return {"access_token": "new", "refresh_token": "r2", "expires_in": 3600}

    monkeypatch.setattr(ug, "_post_json", post)
    assert ug.access_token(now_ms=1_000) == "new"
    err = capsys.readouterr().err
    assert str(path) in err and "login" in err and "cannot be read" in err
    assert path.read_text() == "{not json"
    other = _creds(tmp_path, monkeypatch, accessToken="old", refreshToken="r1", expiresAt=500)
    assert ug._save_refreshed(other, "r0", {"accessToken": "x"}) is False   # rotated by another process
    assert capsys.readouterr().err == ""


def test_writable_checks_file_and_directory(tmp_path):
    f = tmp_path / ".credentials.json"
    f.write_text("{}")
    assert ug._writable(f)
    assert not ug._writable(tmp_path / "missing" / ".credentials.json")


def test_write_back_rereads_the_file_and_changes_only_the_token_fields(tmp_path, monkeypatch):
    """Claude Code may write the file while the refresh request runs (MCP logins, other
    keys). The write-back starts from the file as it is then, not from the first read."""
    path = _creds(tmp_path, monkeypatch, accessToken="old", refreshToken="r1", expiresAt=500,
                  subscriptionType="pro")

    def post(url, payload):
        data = json.loads(path.read_text())
        data["mcpOAuth"] = {"server": "MARKER"}
        data["claudeAiOauth"]["subscriptionType"] = "max"
        path.write_text(json.dumps(data))
        return {"access_token": "new", "refresh_token": "r2", "expires_in": 3600}

    monkeypatch.setattr(ug, "_post_json", post)
    assert ug.access_token(now_ms=1_000) == "new"
    saved = json.loads(path.read_text())
    assert saved["mcpOAuth"] == {"server": "MARKER"} and saved["other"] == 1
    assert saved["claudeAiOauth"] == {"accessToken": "new", "refreshToken": "r2",
                                      "expiresAt": 1_000 + 3_600_000, "subscriptionType": "max"}
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_no_write_when_another_process_rotated_the_refresh_token(tmp_path, monkeypatch):
    path = _creds(tmp_path, monkeypatch, accessToken="old", refreshToken="r1", expiresAt=500)

    def post(url, payload):
        data = json.loads(path.read_text())
        data["claudeAiOauth"].update(accessToken="theirs", refreshToken="r-theirs", expiresAt=9_999_999)
        path.write_text(json.dumps(data))
        return {"access_token": "new", "refresh_token": "r2", "expires_in": 3600}

    monkeypatch.setattr(ug, "_post_json", post)
    assert ug.access_token(now_ms=1_000) == "new"
    assert json.loads(path.read_text())["claudeAiOauth"]["refreshToken"] == "r-theirs"


def test_the_refresh_holds_a_lock_on_a_sidecar_file(tmp_path, monkeypatch):
    import fcntl
    _creds(tmp_path, monkeypatch, accessToken="old", refreshToken="r1", expiresAt=500)
    seen = {}

    def post(url, payload):
        lock = tmp_path / ".credentials.json.study-lock"
        seen["exists"] = lock.exists()
        with open(lock, "a") as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen["held"] = False
            except BlockingIOError:
                seen["held"] = True
        return {"access_token": "new", "refresh_token": "r2", "expires_in": 3600}

    monkeypatch.setattr(ug, "_post_json", post)
    assert ug.access_token(now_ms=1_000) == "new"
    assert seen == {"exists": True, "held": True}


def test_a_refresh_done_by_another_launcher_under_the_lock_is_reused(tmp_path, monkeypatch):
    path = _creds(tmp_path, monkeypatch, accessToken="old", refreshToken="r1", expiresAt=500)
    real_read = ug._read_oauth
    calls = []

    def read(p):
        calls.append(p)
        if len(calls) == 2:                       # the re-read under the lock
            data = json.loads(path.read_text())
            data["claudeAiOauth"].update(accessToken="fresh", expiresAt=10_000_000)
            path.write_text(json.dumps(data))
        return real_read(p)

    monkeypatch.setattr(ug, "_read_oauth", read)
    monkeypatch.setattr(ug, "_post_json", lambda *a: (_ for _ in ()).throw(AssertionError("refresh")))
    assert ug.access_token(now_ms=1_000) == "fresh"
