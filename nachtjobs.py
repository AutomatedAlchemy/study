"""The unattended jobs as the menu shows them: one status file per job and the text of the jobs page.

The jobs are the phases of the Wochenvorbereitung (wochenvorbereitung.py). Two kinds of files, two writers:
the menu writes only the switches (registry section `wochenvorbereitung`), the host that runs the jobs writes
only `<state_dir>/jobs/<phase>.json`. Both are synced, so the page works on every host and neither side
overwrites the other. Pure stdlib, no curses.
"""
import json
import platform
from datetime import datetime, timedelta
from pathlib import Path

import wochenvorbereitung as wv

JOBS = {                       # phase: (name, when; the timers own the exact time)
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
    """The rows of the jobs page as (key for `wv.set_value`, on, text). Steps and extras stand under their job."""
    rows = []
    for phase, (name, cadence) in JOBS.items():
        status, on = read_status(cfg.state_dir, phase), phase not in cfg.aus
        rows.append((f"job:{phase}", on,
                     f"{name:<7} {cadence:<22} {outcome(phase, status, now, on)}"))
        rows += [(key, getattr(cfg, key), f"    {label}") for key, label in EXTRAS.get(phase, ())]
        if phase == "morgen":
            last = {s.get("name"): s for s in (status or {}).get("schritte") or []}
            for step in cfg.schritte:
                done = last.get(step.name) or {}
                note = {"ok": f"ok, {done.get('sekunden', 0)} s", "fehler": f"FEHLER ({done.get('grund', '')})"
                        }.get(done.get("status"), "")
                rows.append((f"schritt:{step.name}", step.an, f"    Schritt {step.name:<14} {note}".rstrip()))
    return rows


def lines(rows) -> list:
    """Page rows with their check boxes, indentation before the box."""
    out = []
    for _, on, text in rows:
        body = text.lstrip()
        out.append(" " * (len(text) - len(body)) + ("☑ " if on else "☐ ") + body)
    return out


def runner(cfg: "wv.Config", now: datetime) -> str:
    """Which host reported last, and when."""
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
    return text + (f" · prüfen: {', '.join(bad)}" if bad else "")
