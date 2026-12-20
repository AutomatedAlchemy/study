"""The unattended jobs: one status file per job, the text of the jobs page, and the own schedule.

The jobs are the phases of the Wochenvorbereitung (wochenvorbereitung.py). Two kinds of files, two writers:
the menu writes only the switches (registry section `wochenvorbereitung`), the host that runs the jobs writes
only `<state_dir>/jobs/<phase>.json`. Both are synced, so the page works on every host and neither side
overwrites the other. Pure stdlib, no curses.

The own schedule: cron starts `--jobs-tick` every five minutes on one host (registry `runner`), and the tick starts
the phases that are due, one after the other. What ran today is kept in a local file of that host (`Slots`).
"""
import hashlib
import json
import os
import platform
import signal
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

import wochenvorbereitung as wv

JOBS = {                       # phase: (name, when; used while timers start the phases and own the time)
    "woche": ("Woche", "samstags"),
    "morgen": ("Morgen", "täglich früh"),
    "beginn": ("Beginn", "Mo–Fr zu den Terminen"),
    "abend": ("Abend", "täglich abends"),
}
EXTRAS = {                     # phase: switches of the registry section that belong to it
    "woche": (("vorschau", "Wochenvorschau als Bild"),),
    "morgen": (("spiele", "Spielkarten zu den Terminen"), ("muster", "Karten zu Fehlermustern"),
               ("frei", "Wiederholungs-Tab an Tagen ohne Termin")),
}
RUNNING_MAX = timedelta(hours=4, minutes=10)     # the units stop a run after 4 h
OVERDUE = {"woche": timedelta(days=7, hours=12), "morgen": timedelta(hours=30), "abend": timedelta(hours=30)}
RESULT_ENV = "STUDY_STEP_RESULT"                 # a step may write one line for the page into the file this names
RESULT_MAX = 60


def read_result(path) -> str:
    """The line a step left for the page: the first one, printable characters only, cut to RESULT_MAX. Empty when
    the step left none."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            line = fh.readline(1000)
    except OSError:
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in line).split())[:RESULT_MAX].rstrip()


def step_note(done: dict) -> str:
    """What the page says about a step's last run: the state, the time when it took any, the line the step left."""
    if done.get("status") == "fehler":
        parts = [f"FEHLER ({done.get('grund', '')})"]
    elif done.get("status") == "ok":
        told, secs = done.get("ergebnis"), done.get("sekunden", 0)
        parts = ["ok" if told and not secs else f"ok, {secs} s"]
    else:
        return ""
    return " · ".join(parts + [str(done["ergebnis"])] if done.get("ergebnis") else parts)


def status_path(state_dir, phase: str) -> Path:
    return Path(state_dir) / "jobs" / f"{phase}.json"


def read_status(state_dir, phase: str) -> "dict | None":
    """The last report of a job; None when there is none or the file is unreadable (the page is only a view)."""
    try:
        data = json.loads(status_path(state_dir, phase).read_text(encoding="utf-8"))
        datetime.fromisoformat(data["start"])
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


class Report:
    """What one run reports. `open` names the place, `running` says that work has begun, `close` writes the
    result. Without `open` (dry run, a forced appointment, no usable config) nothing is written. A status file
    that cannot be written never fails the run."""

    def __init__(self, phase: str):
        self.phase, self.state_dir, self.start = phase, None, None
        self.schritte: list = []
        self.termine = self.uebersprungen = self.gescheitert = 0
        self.grund = ""

    def open(self, state_dir, now: datetime) -> None:
        self.state_dir, self.start = state_dir, now

    def items(self, items) -> None:
        self.termine += len(items)
        self.uebersprungen += sum(1 for i in items if i.get("aktion") == "uebersprungen")

    def _write(self, status: str, **extra) -> None:
        if self.state_dir is None:
            return
        try:
            wv.write_state(status_path(self.state_dir, self.phase), {
                "job": self.phase, "status": status, "start": self.start.isoformat(timespec="seconds"),
                "rechner": platform.node(), "termine": self.termine, "uebersprungen": self.uebersprungen,
                "gescheitert": self.gescheitert, "schritte": self.schritte, "grund": self.grund, **extra})
        except OSError:
            pass

    def running(self) -> None:
        self._write("laeuft")

    def close(self, rc: int, end: datetime) -> None:
        if self.state_dir is None:
            return
        status = "fehler" if rc else "ok" if self.termine or self.schritte else "nichts"
        if self.phase == "beginn" and status == "nichts":
            # Every five minutes: one "nothing to do" per day is enough, and it never hides a run or an error of that day.
            last = read_status(self.state_dir, self.phase)
            if last and last["start"][:10] == self.start.date().isoformat():
                return
        self._write(status, ende=end.isoformat(timespec="seconds"), exit=rc)


def when(moment: datetime, now: datetime) -> str:
    days = (now.date() - moment.date()).days
    day = {0: "heute", 1: "gestern"}.get(days) or f"{'Mo Di Mi Do Fr Sa So'.split()[moment.weekday()]} {moment:%d.%m.}"
    return f"{day} {moment:%H:%M}"


def outcome(phase: str, status: "dict | None", now: datetime, on: bool = True) -> str:
    """The last run of a job in a few words; a job that is off is never overdue."""
    if status is None:
        return "noch kein Lauf gemeldet"
    start = datetime.fromisoformat(status["start"])
    kind, at = status.get("status"), when(start, now)
    if kind == "laeuft":
        return f"läuft seit {at}" if now - start < RUNNING_MAX else f"abgebrochen, Start {at}"
    n, skipped = status.get("termine") or 0, status.get("uebersprungen") or 0
    parts = []
    if kind == "fehler":
        parts.append(status.get("grund") or "siehe Log")
    elif kind == "nichts":
        parts.append(status.get("grund") or "nichts zu tun")
    if n:
        parts.append(f"{n} Termin{'' if n == 1 else 'e'}" + (f", {skipped} übersprungen" if skipped else ""))
    steps = [s["name"] for s in status.get("schritte") or [] if s.get("status") == "fehler"]
    if steps:
        parts.append("Schritt gescheitert: " + ", ".join(steps))
    late = OVERDUE.get(phase)
    if on and late and now - start > late:
        parts.append("überfällig")
    word = {"fehler": "FEHLER", "nichts": "ok"}.get(kind, "ok")
    return " · ".join([f"{word} {at}", *parts])


def page(cfg: "wv.Config", now: datetime) -> list:
    """The rows of the jobs page as (key for `wv.set_value`, on, text); a row without a switch has on = None. Steps and extras stand under their job."""
    rows = []
    for phase, (name, cadence) in JOBS.items():
        status, on = read_status(cfg.state_dir, phase), phase not in cfg.aus
        if cfg.runner and phase in cfg.zeiten:
            cadence = ("samstags " if phase == "woche" else "täglich ") + cfg.zeiten[phase]
        rows.append((f"job:{phase}", on,
                     f"{name:<7} {cadence:<22} {outcome(phase, status, now, on)}"))
        if cfg.runner and phase in cfg.zeiten:
            rows.append((f"zeit:{phase}", None, f"    Uhrzeit {cfg.zeiten[phase]} ändern …"))
        rows += [(key, getattr(cfg, key), f"    {label}") for key, label in EXTRAS.get(phase, ())]
        if phase == "morgen":
            last = {s.get("name"): s for s in (status or {}).get("schritte") or []}
            for step in cfg.schritte:
                note = step_note(last.get(step.name) or {})
                rows.append((f"schritt:{step.name}", step.an, f"    Schritt {step.name:<14} {note}".rstrip()))
    return rows


def lines(rows) -> list:
    """Page rows with their check boxes, indentation before the box."""
    out = []
    for _, on, text in rows:
        body = text.lstrip()
        out.append(" " * (len(text) - len(body)) + ("  " if on is None else "☑ " if on else "☐ ") + body)
    return out


def runner(cfg: "wv.Config", now: datetime) -> str:
    """The host of the own schedule and whether it is alive; with timers, which host reported last, and when."""
    if cfg.runner:
        beat, name = heartbeat(cfg), cfg.runner.get("name") or "?"
        if beat is None:
            return f"Taktgeber {name}: noch nicht gemeldet"
        return f"Taktgeber {name}: " + (f"steht, zuletzt {when(beat, now)}" if now - beat > STALE else "läuft")
    seen = [s for s in (read_status(cfg.state_dir, p) for p in JOBS) if s]
    if not seen:
        return "noch kein Rechner gemeldet"
    last = max(seen, key=lambda s: s["start"])
    return f"zuletzt {when(datetime.fromisoformat(last['start']), now)} auf {last.get('rechner') or '?'}"


def summary(cfg: "wv.Config", now: datetime) -> str:
    """The value of the menu's jobs row."""
    on = [p for p in JOBS if p not in cfg.aus]
    text = f"{len(on)} von {len(JOBS)} an"
    bad = [JOBS[p][0] for p in on if any(w in outcome(p, read_status(cfg.state_dir, p), now)
                                         for w in ("FEHLER", "abgebrochen", "überfällig"))]
    if cfg.runner and now - (heartbeat(cfg) or datetime.min) > STALE:
        text += " · Taktgeber steht"
    return text + (f" · prüfen: {', '.join(bad)}" if bad else "")


# ----------------------------------------------------------------------------
# the own schedule
# ----------------------------------------------------------------------------
TICK_MINUTES = 5
BEAT_EVERY = timedelta(minutes=30)      # the synced sign of life; every tick would sync a file all day
STALE = timedelta(minutes=90)
RUN_TIMEOUT_S, KILL_GRACE_S = 14400, 60
WAIT_MAX = timedelta(hours=4)
ORDER = ("woche", "morgen", "abend", "beginn")      # `woche` before `morgen`: both may be due at the same time


def machine_id(path: str = "/etc/machine-id") -> str:
    """A short id of this host that a new host name does not change (hashed, the registry is synced)."""
    try:
        raw = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        raw = platform.node()
    return hashlib.sha256(("study-jobs:" + raw).encode()).hexdigest()[:12]


def _beat_path(cfg: "wv.Config") -> Path:
    return Path(cfg.state_dir) / "jobs" / "takt.json"


def heartbeat(cfg: "wv.Config") -> "datetime | None":
    try:
        return datetime.fromisoformat(json.loads(_beat_path(cfg).read_text(encoding="utf-8"))["zeit"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def beat(cfg: "wv.Config", now: datetime) -> None:
    last = heartbeat(cfg)
    if last is None or not timedelta(0) <= now - last < BEAT_EVERY:
        wv.write_state(_beat_path(cfg), {"rechner": platform.node(), "zeit": now.isoformat(timespec="seconds")})


class Slots:
    """What the schedule started on which day, in a local file of the runner. Written only under the job lock."""

    def __init__(self, folder):
        self.path, self.tick = Path(folder) / "jobs.json", Path(folder) / "jobs-takt"

    def read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, phase: str, day) -> "str | None":
        """`laeuft`, `ok` or `fehler` for that day, None when the phase was not started on it."""
        slot = self.read().get(phase) or {}
        return slot.get("status") if slot.get("tag") == day.isoformat() else None

    def set(self, phase: str, day, status: str) -> None:
        wv.write_state(self.path, {**self.read(), phase: {"tag": day.isoformat(), "status": status}})


def scheduled(cfg: "wv.Config", phase: str, day) -> "datetime | None":
    """When the phase starts on that day; None when it is off or does not run on it."""
    if phase in cfg.aus or (phase == "woche" and day.weekday() != 5):
        return None
    return datetime.combine(day, datetime.strptime(cfg.zeiten[phase], "%H:%M").time())


def is_due(cfg: "wv.Config", slots: Slots, phase: str, now: datetime) -> bool:
    """A missed start is caught up on the same day, never later: the phases work on "today". A started phase
    is not started again that day, failed or not."""
    if phase == "beginn":
        return phase not in cfg.aus and now.weekday() < 5 and 7 <= now.hour < 21
    at = scheduled(cfg, phase, now.date())
    return at is not None and now >= at and slots.get(phase, now.date()) is None


def take_lock(path):
    """The lock file object, or None when another run holds it. One lock for all phases: a run selects its board
    on the shared link, so two runs at once could write to each other's board."""
    import fcntl
    fh = open(path, "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def run_phase(argv: list, env: dict, lock, timeout: float = RUN_TIMEOUT_S) -> int:
    """Run one phase in its own session and end the whole session at the timeout (a step under `timeout` has its own
    process group). The child holds the lock too, so it stays taken when the tick is killed."""
    proc = subprocess.Popen(argv, env=env, cwd=os.path.expanduser("~"), stdin=subprocess.DEVNULL, start_new_session=True,
                            pass_fds=[lock.fileno()])
    try:
        return proc.wait(timeout)
    except subprocess.TimeoutExpired:
        _signal_session(proc.pid, signal.SIGTERM)
        end = time.monotonic() + KILL_GRACE_S
        while proc.poll() is None and time.monotonic() < end:
            time.sleep(0.1)
        _signal_session(proc.pid, signal.SIGKILL)
        proc.wait()
        return 124


def _signal_session(sid: int, sig: int) -> None:
    for pid in [int(p) for p in os.listdir("/proc") if p.isdigit()]:
        try:
            if os.getsid(pid) == sid:
                os.kill(pid, sig)
        except OSError:
            pass


def tick(load, folder, lock_path, run, clock=datetime.now) -> int:
    """One tick: start what is due, one phase after the other. `load()` gives the config, `run(phase, lock)` an exit
    code. The config is read again before each phase, so a switch counts up to the last moment."""
    cfg, slots = load(), Slots(folder)
    if cfg.runner.get("id") != machine_id():
        return 0
    slots.path.parent.mkdir(parents=True, exist_ok=True)
    slots.tick.touch()
    beat(cfg, clock())
    if not any(is_due(cfg, slots, p, clock()) for p in ORDER):
        return 0
    lock = take_lock(lock_path)
    if lock is None:
        return 0                    # still due at the next tick
    failed = 0
    with lock:
        for phase in ORDER:
            cfg, now = load(), clock()
            if not is_due(cfg, slots, phase, now):
                continue
            if phase != "beginn":
                slots.set(phase, now.date(), "laeuft")
            rc = run(phase, lock)
            if phase != "beginn":
                slots.set(phase, now.date(), "fehler" if rc else "ok")
            failed += bool(rc)
    return 1 if failed else 0


def wait(load, phases, folder, lock_path, clock=datetime.now, sleep=time.sleep, say=print) -> int:
    """Return when today's starts of `phases` are over, for a job that needs their results. It asks for the start of
    the day, not for a running process: both jobs may begin in the same minute. `WAIT_MAX` counts for each phase. 0 = all over or not planned,
    1 = one failed, the schedule does not run here, or the time is up."""
    slots, rc, day = Slots(folder), 0, clock().date()
    for phase in phases:
        begin = clock()
        while True:
            cfg, now = load(), clock()
            if cfg.runner.get("id") != machine_id():
                say("Der Zeitplan läuft nicht auf diesem Rechner.")
                return 1
            at, status = scheduled(cfg, phase, day), slots.get(phase, day)
            if status in ("ok", "fehler"):
                rc = rc or int(status == "fehler")
                say(f"{phase}: {'fertig' if status == 'ok' else 'gescheitert'}")
                break
            if status is None and at is None:
                say(f"{phase}: heute nicht geplant")
                break
            if status is None and at - now > WAIT_MAX:
                say(f"{phase}: erst um {at:%H:%M} geplant, nicht gewartet")
                break
            if status == "laeuft":
                lock = take_lock(lock_path)
                if lock is not None:            # nobody works on it any more
                    lock.close()
                    if slots.get(phase, day) == "laeuft":
                        say(f"{phase}: abgebrochen")
                        rc = 1
                        break
                    continue
            else:
                try:
                    last = datetime.fromtimestamp(slots.tick.stat().st_mtime)
                except OSError:
                    last = begin
                if now - max(last, begin) > timedelta(minutes=3 * TICK_MINUTES) and not _busy(lock_path):
                    say(f"{phase}: der Taktgeber läuft nicht")
                    return 1
            if now - begin > WAIT_MAX:
                say(f"{phase}: nach {WAIT_MAX} nicht fertig")
                return 1
            sleep(15)
    return rc


def _busy(lock_path) -> bool:
    lock = take_lock(lock_path)
    if lock is None:
        return True
    lock.close()
    return False


def cron_line(python: str, main_py: str, log: str) -> str:
    import shlex
    return (f"*/{TICK_MINUTES} * * * * umask 077; {shlex.quote(python)} {shlex.quote(main_py)} --jobs-tick "
            f">> {shlex.quote(log)} 2>&1")
