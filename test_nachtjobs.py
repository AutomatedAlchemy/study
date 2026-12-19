"""Offline tests for the night jobs: switches, status files and the menu page."""
import collections
import curses
import json
import sys
from datetime import datetime, timedelta

import pytest

import nachtjobs
from test_study import MockCursesScreen
from test_wochenvorbereitung import env, m, registry, wv  # noqa: F401  (env is a fixture)

STEPS = [{"name": "prep", "befehl": ["true"], "timeout_s": 5, "zaehlt": True},
         {"name": "clips", "befehl": ["false"], "timeout_s": 5}]


def section(env):
    return json.loads((env / "registry.json").read_text(encoding="utf-8"))[wv.REGISTRY_KEY]


def setup(env, **extra):
    (env / "registry.json").write_text(json.dumps({**registry(env, **extra), "migrated": True}), encoding="utf-8")


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["study", *args])
    return m._main()


def test_everything_is_on_without_switches_and_broken_ones_stop_the_run(tmp_path):
    cfg = wv.load_config(registry(tmp_path, schritte=STEPS))
    assert cfg.aus == frozenset() and all(s.an for s in cfg.schritte)
    cfg = wv.load_config(registry(tmp_path, jobs={"abend": {"an": "off"}, "woche": {}, "morgen": {"an": True}}))
    assert cfg.aus == {"abend"}
    for bad in (["abend"], {"abend": "off"}):
        with pytest.raises(wv.ConfigError):
            wv.load_config(registry(tmp_path, jobs=bad))


def test_the_switch_changes_nothing_but_its_own_field(env, monkeypatch):
    setup(env, schritte=STEPS)
    before = section(env)
    assert run(monkeypatch, "--set-wochenvorbereitung", "job:abend", "off") == 0
    assert run(monkeypatch, "--set-wochenvorbereitung", "schritt:clips", "off") == 0
    after = section(env)
    assert after.pop("jobs") == {"abend": {"an": False}}
    assert after["schritte"][1].pop("an") is False and after == before
    assert run(monkeypatch, "--set-wochenvorbereitung", "job:mittag", "on") == 1
    assert run(monkeypatch, "--set-wochenvorbereitung", "schritt:fehlt", "on") == 1


def test_a_job_switched_off_does_nothing(env, monkeypatch, capsys):
    setup(env, schritte=STEPS, jobs={"morgen": {"an": False}})
    monkeypatch.setattr(m, "_wv_run_steps", lambda *a, **k: pytest.fail("job is off"))
    assert run(monkeypatch, "--engine", "claude", "--wochenvorbereitung", "morgen") == 0
    assert not (env / "state").exists()
    monkeypatch.setattr(m, "_wv_run_steps", lambda *a, **k: 0)
    assert run(monkeypatch, "--engine", "claude", "--wochenvorbereitung", "morgen", "--dry-run") == 0
    assert "ausgeschaltet" in capsys.readouterr().out


def test_steps_report_their_result_and_a_step_switched_off_is_left_out(env, monkeypatch):
    setup(env, schritte=STEPS + [{"name": "aus", "befehl": ["true"], "timeout_s": 5, "an": False}])
    assert run(monkeypatch, "--engine", "claude", "--wochenvorbereitung", "morgen") == 0
    status = nachtjobs.read_status(env / "state", "morgen")
    assert [(s["name"], s["status"]) for s in status["schritte"]] == [("prep", "ok"), ("clips", "fehler"), ("aus", "aus")]
    assert status["status"] == "ok" and status["start"] == "2026-11-21T07:00:00"     # clips does not count
    text = "\n".join(nachtjobs.lines(nachtjobs.page(m._jobs_config(m._load_registry())[0], m._wv_now())))
    assert "☑ Schritt prep           ok" in text and "☑ Schritt clips          FEHLER" in text
    assert "☐ Schritt aus" in text


def test_a_crash_is_reported_and_still_raised(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaputt")
    monkeypatch.setattr(m, "_wv_plans", boom)
    with pytest.raises(RuntimeError):
        run(monkeypatch, "--engine", "claude", "--wochenvorbereitung", "abend")
    status = nachtjobs.read_status(env / "state", "abend")
    assert status["status"] == "fehler" and status["grund"] == "RuntimeError"


def test_beginn_writes_one_idle_report_a_day_and_hides_nothing(tmp_path):
    now = datetime(2026, 11, 23, 8, 0)
    def idle(at):
        r = nachtjobs.Report("beginn")
        r.open(tmp_path, at)
        r.close(0, at)
        return nachtjobs.read_status(tmp_path, "beginn")
    assert idle(now)["start"] == idle(now + timedelta(minutes=5))["start"]
    failed = nachtjobs.Report("beginn")
    failed.open(tmp_path, now + timedelta(minutes=10))
    failed.close(1, now + timedelta(minutes=11))
    assert idle(now + timedelta(minutes=15))["status"] == "fehler"
    assert idle(now + timedelta(days=1))["status"] == "nichts"


def test_an_unwritable_status_never_fails_the_run(tmp_path):
    (tmp_path / "jobs").write_text("im Weg")
    r = nachtjobs.Report("abend")
    r.open(tmp_path, datetime(2026, 11, 23, 20, 15))
    r.running()
    r.close(0, datetime(2026, 11, 23, 20, 16))


def test_outcome_texts():
    now = datetime(2026, 11, 24, 12, 0)
    def text(phase="abend", start=datetime(2026, 11, 23, 20, 15), **f):
        return nachtjobs.outcome(phase, {"start": start.isoformat(), **f}, now)
    assert nachtjobs.outcome("abend", None, now) == "noch kein Lauf gemeldet"
    assert text(status="ok", termine=1) == "ok gestern 20:15 · 1 Termin"
    assert text(status="ok", termine=3, uebersprungen=1) == "ok gestern 20:15 · 3 Termine, 1 übersprungen"
    assert text(status="nichts", grund="kein Beleg") == "ok gestern 20:15 · kein Beleg"
    assert text(status="nichts", start=datetime(2026, 11, 20, 20, 15)).endswith("überfällig")
    assert nachtjobs.outcome("abend", {"start": "2026-11-20T20:15:00", "status": "nichts"}, now, on=False) == \
        "ok Fr 20.11. 20:15 · nichts zu tun"
    assert text(status="laeuft", start=now - timedelta(hours=1)) == "läuft seit heute 11:00"
    assert text(status="laeuft", start=now - timedelta(hours=5)) == "abgebrochen, Start heute 07:00"
    assert text(status="fehler", grund="1 gescheitert", schritte=[{"name": "prep", "status": "fehler"}]) == \
        "FEHLER gestern 20:15 · 1 gescheitert · Schritt gescheitert: prep"


def test_a_menu_left_open_does_not_undo_a_switch_from_elsewhere(env, monkeypatch):
    menu = m._load_registry()
    assert run(monkeypatch, "--set-wochenvorbereitung", "job:abend", "off") == 0
    menu["default"] = m._QUICKIE_SENTINEL
    m._save_registry(menu)
    assert section(env)["jobs"] == {"abend": {"an": False}}
    assert "_wv_loaded" not in json.loads((env / "registry.json").read_text(encoding="utf-8"))


def test_every_row_of_the_page_can_be_switched_both_ways(env):
    setup(env, schritte=STEPS)
    data = m._load_registry()
    def rows():
        return {key: on for key, on, _ in nachtjobs.page(m._jobs_config(data)[0], m._wv_now())}
    start = rows()
    assert len(start) == 10
    for key, on in start.items():
        m._jobs_switch(data, key, not on)
        assert rows() == {**start, key: not on}
        m._jobs_switch(data, key, on)
        assert rows() == start


@pytest.mark.parametrize("loop", ["_menu_loop_tui", "_menu_loop"])
def test_the_page_switches_from_both_menus(env, monkeypatch, loop):
    setup(env, schritte=STEPS)
    monkeypatch.setattr(curses, "curs_set", lambda _: None)
    monkeypatch.setattr(m, "_init_colors", lambda: collections.defaultdict(int))
    monkeypatch.setattr(m, "_available_models", lambda full=False: ["opus"])
    monkeypatch.setattr(m, "_exam_banner_lines", lambda: [])
    monkeypatch.setattr(m, "_detect_backends", lambda: {"opencode": True, "claude": True, "gemini": False})
    monkeypatch.setattr(m.time, "monotonic", lambda: 0.0)
    data = m._ensure_default(m._load_registry())
    down, up, enter, esc = curses.KEY_DOWN, curses.KEY_UP, 10, 27
    # rows: woche, vorschau, morgen, spiele, muster, frei, prep, clips, beginn, abend
    keys = [ord("n"), up, enter, up, up, enter, *[up] * 4, enter, esc, ord("q")]
    assert getattr(m, loop)(MockCursesScreen(keys, (40, 120)), data) == ("quit", None)
    got = section(env)
    assert got["jobs"] == {"abend": {"an": False}}
    assert got["schritte"][1]["an"] is False and "an" not in got["schritte"][0]
    assert wv.load_config({wv.REGISTRY_KEY: got}).spiele is True
    m._save_registry(data)                  # what run_menu does after the loop
    assert section(env) == got


def test_the_page_without_a_setup_gives_a_hint(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDY_REGISTRY", str(tmp_path / "registry.json"))
    assert "nicht eingerichtet" in m._jobs_page(None, None, {})
