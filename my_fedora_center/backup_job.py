"""The automatic backup: started by its timer once an hour, it backs up only when one is due and the backup drive
is connected. It never asks anything; what it did is written down for the Backup page, and a problem is shown as
a desktop notification."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
import signal
from typing import Callable

from my_fedora_center import backup
from my_fedora_center.backup import Job, Record


def run_once(home: Path | None = None, config_path: Path | None = None, record_path: Path | None = None, notify: Callable[[str, str], object] | None = None,
             now: Callable[[], datetime] = datetime.now, job: Job | None = None, machine: str | None = None) -> str:
    """One look: "not due", "skipped" (the drive is away), "done", "stopped" or "failed"."""
    home = home or Path.home(); config = backup.load_config(config_path, home); record = backup.load_record(record_path)
    if not backup.due(config, record, now()): return "not due"
    def note(ok: bool, message: str) -> None:
        latest = backup.load_record(record_path)   # the backup itself may have just written the time of its success
        backup.save_record(replace(latest, auto_at=now().replace(microsecond=0), auto_ok=ok, auto_message=message), record_path)
    place = backup.check_destination(config.destination, home, config.sources)
    if not place.path.is_dir():   # the usual case with an external drive: say nothing, the reminder covers a backup that gets old
        note(False, "The backup drive was not connected."); return "skipped"
    job = job or Job()
    plan = backup.plan_backup(config, home, job, machine)
    if job.cancelled: return "stopped"
    if not plan.ok:
        note(False, plan.problem)
        if notify: notify("The automatic backup could not run", plan.problem)
        return "failed"
    outcome = backup.run_backup(config, home, job, machine=machine, now=now)
    if outcome.cancelled: note(False, "It was stopped before it finished (the computer was shut down or signed out). The next one carries on."); return "stopped"
    if outcome.ok and outcome.version is not None and record_path is not None: backup.note_success(config.destination, outcome.version.created, record_path)
    note(outcome.ok, outcome.message)
    if notify and (not outcome.ok or (outcome.version is not None and not outcome.version.complete)):
        notify("The automatic backup needs a look" if outcome.ok else "The automatic backup did not finish", outcome.message)
    return "done" if outcome.ok else "failed"


def main() -> int:
    from my_fedora_center.usage_tracker import notify
    job = Job()
    for number in (signal.SIGTERM, signal.SIGINT): signal.signal(number, lambda *_args: job.cancel())
    return 0 if run_once(notify=notify, job=job) != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
