"""Offline tests for the night jobs: switches, status files and the menu page."""
import collections
import curses
import json
import os
import subprocess
import sys
import time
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


def test_a_step_can_leave_one_line_for_the_page(env, monkeypatch):
    def sh(name, script):
        return {"name": name, "befehl": ["/bin/sh", "-c", script], "timeout_s": 5}
    setup(env, schritte=[sh("karten", 'printf "12 Quiz,\\t8 Spiele\\033[0m\\nzweite Zeile" > "$STUDY_STEP_RESULT"'),
                         sh("lang", 'printf "%0200d" 7 > "$STUDY_STEP_RESULT"'),
                         sh("kaputt", 'echo "2 Quellen gescheitert" > "$STUDY_STEP_RESULT"; exit 1'),
                         sh("stumm", 'test -n "$STUDY_STEP_RESULT"')])
    assert run(monkeypatch, "--engine", "claude", "--wochenvorbereitung", "morgen") == 0
    steps = {s["name"]: s for s in nachtjobs.read_status(env / "state", "morgen")["schritte"]}
    assert steps["karten"]["ergebnis"] == "12 Quiz, 8 Spiele [0m"          # one line, no control characters
    assert len(steps["lang"]["ergebnis"]) == nachtjobs.RESULT_MAX
    assert steps["kaputt"]["status"] == "fehler" and steps["kaputt"]["ergebnis"] == "2 Quellen gescheitert"
    assert steps["stumm"]["status"] == "ok" and "ergebnis" not in steps["stumm"]
    text = "\n".join(nachtjobs.lines(nachtjobs.page(m._jobs_config(m._load_registry())[0], m._wv_now())))
    assert "FEHLER (Exit 1) · 2 Quellen gescheitert" in text


def test_the_note_of_a_step_names_the_time_only_when_it_took_any():
    note = nachtjobs.step_note
    assert note({"status": "ok", "sekunden": 0, "ergebnis": "keine Vorlesung"}) == "ok · keine Vorlesung"
    assert note({"status": "ok", "sekunden": 107, "ergebnis": "12 Quiz, 8 Spiele"}) == "ok, 107 s · 12 Quiz, 8 Spiele"
    assert note({"status": "ok", "sekunden": 0}) == "ok, 0 s"               # a step that leaves no line
    assert note({"status": "fehler", "grund": "Zeitlimit"}) == "FEHLER (Zeitlimit)"
    assert note({"status": "aus"}) == note({}) == ""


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


# ---- the own schedule ------------------------------------------------------
SAT, SUN = datetime(2026, 12, 19), datetime(2026, 12, 20)


def at(day, hour, minute=0):
    return day.replace(hour=hour, minute=minute)


def world(tmp_path, jobs=None, me=True):
    """A config whose runner is this host, and the arguments of tick/wait."""
    section = registry(tmp_path, jobs=jobs or {}, state_dir=str(tmp_path / "state"), runner={
        "id": nachtjobs.machine_id() if me else "other", "name": "pc"})[wv.REGISTRY_KEY]
    return (lambda: wv.load_config({wv.REGISTRY_KEY: section})), section, tmp_path / "local", tmp_path / "lock"


def ticks(load, folder, lock, now, rc=0):
    ran = []
    nachtjobs.tick(load, folder, lock, lambda phase, fh: ran.append(phase) or rc, lambda: now)
    return ran


def test_a_tick_starts_what_is_due_once_a_day_and_in_order(tmp_path):
    load, _, folder, lock = world(tmp_path)
    assert ticks(load, folder, lock, at(SAT, 4, 55)) == []
    assert ticks(load, folder, lock, at(SAT, 5)) == ["woche", "morgen"]
    assert ticks(load, folder, lock, at(SAT, 5, 5)) == []
    assert ticks(load, folder, lock, at(SUN, 5), rc=1) == ["morgen"]
    assert ticks(load, folder, lock, at(SUN, 5, 5)) == []             # a failed run is not repeated
    assert ticks(load, folder, lock, at(SUN, 23)) == ["abend"]        # caught up on the same day
    assert ticks(load, folder, lock, at(SUN + timedelta(days=1), 4)) == []
    assert ticks(load, folder, lock, at(SUN + timedelta(days=1), 8)) == ["morgen", "beginn"]


def test_times_switches_and_the_runner_decide(tmp_path):
    load, section, folder, lock = world(tmp_path, {"abend": {"zeit": "18:00"}, "morgen": {"an": False}})
    assert ticks(load, folder, lock, at(SUN, 18)) == ["abend"]
    section["runner"]["id"] = "other"
    assert ticks(load, folder, lock, at(SUN + timedelta(days=1), 19)) == []


def test_a_busy_lock_leaves_the_start_due(tmp_path):
    load, _, folder, lock = world(tmp_path)
    with nachtjobs.take_lock(lock):
        assert ticks(load, folder, lock, at(SUN, 5)) == []
    assert ticks(load, folder, lock, at(SUN, 5, 5)) == ["morgen"]


def test_a_switch_counts_until_the_phase_starts(tmp_path):
    load, section, folder, lock = world(tmp_path)
    ran = []

    def phase_run(phase, fh):
        ran.append(phase)
        section["jobs"] = {"morgen": {"an": False}}
        return 0
    nachtjobs.tick(load, folder, lock, phase_run, lambda: at(SAT, 5))
    assert ran == ["woche"]


def test_the_timeout_ends_the_whole_group_and_the_child_holds_the_lock(tmp_path):
    lock_path, mark = tmp_path / "lock", tmp_path / "mark"
    lock = nachtjobs.take_lock(lock_path)
    argv = ["timeout", "9", "sh", "-c", f"(sleep 1; touch {mark}) & wait"]
    assert nachtjobs.run_phase(argv, dict(os.environ), lock, timeout=0.3) == 124
    proc = subprocess.Popen(["sleep", "1"], pass_fds=[lock.fileno()])
    lock.close()
    assert nachtjobs.take_lock(lock_path) is None
    proc.wait()
    nachtjobs.take_lock(lock_path).close()
    time.sleep(0.3)
    assert not mark.exists()


def waiting(load, phases, folder, lock, start, events=()):
    """Run `wait` on a fake clock; `events` are (minute, action)."""
    said, state, todo = [], {"now": start}, list(events)

    def sleep(seconds):
        state["now"] += timedelta(seconds=seconds)
        while todo and state["now"] >= start + timedelta(minutes=todo[0][0]):
            todo.pop(0)[1]()
    return nachtjobs.wait(load, phases, folder, lock, lambda: state["now"], sleep, said.append), said


def test_wait_outlasts_the_start_and_reports_the_result(tmp_path):
    load, section, folder, lock = world(tmp_path)
    slots, held = nachtjobs.Slots(folder), []

    def begin():
        held.append(nachtjobs.take_lock(lock))
        slots.set("morgen", SUN.date(), "laeuft")

    def end(status):
        slots.set("morgen", SUN.date(), status)
        held.pop().close()
    assert waiting(load, ["woche", "morgen"], folder, lock, at(SUN, 5), [(1, begin), (50, lambda: end("ok"))]) == \
        (0, ["woche: heute nicht geplant", "morgen: fertig"])
    slots.set("morgen", SAT.date(), "ok")
    section["jobs"] = {"morgen": {"zeit": "05:30"}}          # a start still ahead is waited for
    assert waiting(load, ["morgen"], folder, lock, at(SUN, 5), [(1, begin), (9, lambda: end("fehler"))]) == \
        (1, ["morgen: gescheitert"])


def test_wait_never_hangs(tmp_path):
    load, section, folder, lock = world(tmp_path)
    assert waiting(load, ["morgen"], folder, lock, at(SUN, 5)) == (1, ["morgen: der Taktgeber läuft nicht"])
    assert waiting(load, ["abend"], folder, lock, at(SUN, 5)) == (0, ["abend: erst um 20:15 geplant, nicht gewartet"])
    nachtjobs.Slots(folder).set("morgen", SUN.date(), "laeuft")
    assert waiting(load, ["morgen"], folder, lock, at(SUN, 5)) == (1, ["morgen: abgebrochen"])
    with nachtjobs.take_lock(lock):
        assert waiting(load, ["morgen"], folder, lock, at(SUN, 5))[0] == 1
    section["jobs"] = {"woche": {"an": False}}
    assert waiting(load, ["woche"], folder, lock, at(SAT, 5)) == (0, ["woche: heute nicht geplant"])
    section["runner"] = {}
    assert waiting(load, ["morgen"], folder, lock, at(SUN, 5))[0] == 1


def test_the_page_shows_times_and_a_dead_schedule(tmp_path):
    load, section, folder, lock = world(tmp_path, {"abend": {"zeit": "19:30"}})
    now = at(SUN, 12)
    assert nachtjobs.runner(load(), now) == "Taktgeber pc: noch nicht gemeldet"
    nachtjobs.beat(load(), now)
    assert nachtjobs.runner(load(), now) == "Taktgeber pc: läuft"
    assert "Taktgeber steht" not in nachtjobs.summary(load(), now)
    assert "Taktgeber steht" in nachtjobs.summary(load(), now + timedelta(hours=2))
    rows = {key: (on, text) for key, on, text in nachtjobs.page(load(), now)}
    assert rows["zeit:abend"] == (None, "    Uhrzeit 19:30 ändern …") and "täglich 19:30" in rows["job:abend"][1]
    assert "zeit:beginn" not in rows
    section["runner"] = {}
    assert not any(key.startswith("zeit:") for key, _, _ in nachtjobs.page(load(), now))


def test_a_time_is_checked_and_set_from_the_page(env, monkeypatch):
    setup(env, runner={"id": nachtjobs.machine_id(), "name": "pc"}, jobs={"abend": {"an": False}})
    monkeypatch.setattr(m, "_text_input", lambda *a, **k: "7.30")
    picks = iter([next(i for i, r in enumerate(nachtjobs.page(m._jobs_load(), m._wv_now())) if r[0] == "zeit:abend"), None])
    monkeypatch.setattr(m, "_tui_pick", lambda *a, **k: next(picks))
    assert m._jobs_page(None, None, m._load_registry()) == ""
    assert section(env)["jobs"] == {"abend": {"an": False, "zeit": "07:30"}}
    assert run(monkeypatch, "--set-wochenvorbereitung", "zeit:abend", "25:00") == 1
    assert run(monkeypatch, "--set-wochenvorbereitung", "zeit:beginn", "08:00") == 1


def test_the_list_is_drawn_on_a_clean_screen_after_a_time_entry(env, monkeypatch):
    setup(env, runner={"id": nachtjobs.machine_id(), "name": "pc"})
    calls = []

    class Screen:
        def erase(self):
            calls.append("erase")
    at = next(i for i, r in enumerate(nachtjobs.page(m._jobs_load(), m._wv_now())) if r[0] == "zeit:abend")
    picks = iter([at, None])
    monkeypatch.setattr(m, "_text_input", lambda *a, **k: calls.append("entry"))      # Esc
    monkeypatch.setattr(m, "_tui_pick", lambda *a, **k: calls.append("list") or next(picks))
    assert m._jobs_page(Screen(), None, m._load_registry()) == ""
    assert calls == ["list", "entry", "erase", "list"]


def test_the_state_folder_ignores_xdg_state_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "elsewhere"))      # cron does not know it
    assert m._jobs_folder() == tmp_path / ".local" / "state" / "study"


def test_install_sets_the_runner_and_skips_what_ran_today(env, tmp_path, monkeypatch, capsys):
    setup(env)
    monkeypatch.setenv("STUDY_WV_NOW", "2026-12-20T14:00:00")
    lines = []

    class Cron:
        def install(self, new):
            lines[:] = new

        def remove(self):
            lines.clear()
    monkeypatch.setattr(m, "_cron_installer", Cron)
    assert run(monkeypatch, "--jobs-install") == 0
    assert section(env)["runner"]["id"] == nachtjobs.machine_id()
    assert lines[0].startswith("*/5 * * * * umask 077; ") and "--jobs-tick >>" in lines[0]
    started = []
    monkeypatch.setattr(m, "_jobs_run", lambda phase, lock: started.append(phase) or 0)
    assert run(monkeypatch, "--jobs-tick") == 0 and started == []
    monkeypatch.setenv("STUDY_WV_NOW", "2026-12-20T20:15:00")
    assert run(monkeypatch, "--jobs-tick") == 0 and started == ["abend"]
    assert run(monkeypatch, "--jobs-remove") == 0
    assert "runner" not in section(env) and lines == []
    monkeypatch.setattr(m, "_cron_installer", lambda: None)
    capsys.readouterr()
    assert run(monkeypatch, "--jobs-install") == 1 and "crontab -e" in capsys.readouterr().out


def test_a_phase_from_cron_gets_the_engine_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    conf = tmp_path / ".config" / "study"
    conf.mkdir(parents=True)
    (conf / "engine.env").write_text('# note\nSTUDY_ADVISOR="some-model"\n', encoding="utf-8")
    (tmp_path / ".local" / "bin").mkdir(parents=True)
    env_ = m._jobs_env()
    assert env_["STUDY_ADVISOR"] == "some-model" and env_["XDG_RUNTIME_DIR"]
    assert str(tmp_path / ".local" / "bin") in env_["PATH"].split(os.pathsep)
    assert "/usr/local/bin" in env_["PATH"].split(os.pathsep)
