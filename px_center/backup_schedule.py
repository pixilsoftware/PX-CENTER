"""Turns the automatic backup on and off: a user timer that looks once an hour (GTK-free).

Only this app's own two unit files in the user's systemd folder are written; nothing needs a password."""
from __future__ import annotations

from px_center.private_files import open_private, private_folder, write_private

import os
from pathlib import Path
import subprocess
from typing import Callable

from px_center.activity_recorder import python_command

SERVICE = "px-center-backup.service"
TIMER = "px-center-backup.timer"
Runner = Callable[[list[str]], subprocess.CompletedProcess]


def service_text(project_root: Path) -> str:
    """Runs once and ends. Low priority, so a backup never slows down what the person is doing."""
    return ("[Unit]\nDescription=PX-CENTER automatic backup\n\n[Service]\nType=oneshot\nWorkingDirectory=" + str(project_root)
            + "\nExecStart=" + python_command() + " -m px_center.backup_job\nNice=10\nIOSchedulingClass=idle\n")


def timer_text() -> str:
    """Once an hour, and once shortly after signing in when an hour was missed while the computer was off."""
    return ("[Unit]\nDescription=PX-CENTER automatic backup: checks every hour whether one is due\n\n[Timer]\nOnCalendar=hourly\nPersistent=true\n"
            "RandomizedDelaySec=5min\nUnit=" + SERVICE + "\n\n[Install]\nWantedBy=timers.target\n")


class BackupSchedule:
    def __init__(self, project_root: Path | None = None, config_home: Path | None = None,
                 runner: Runner = lambda args: subprocess.run(args, text=True, capture_output=True, timeout=15, check=False)) -> None:
        self.project_root = project_root or Path(__file__).resolve().parents[1]
        self.config_home = config_home or Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        self.runner = runner

    @property
    def folder(self) -> Path:
        return self.config_home / "systemd" / "user"

    def _expected(self) -> dict[Path, str]:
        return {self.folder / SERVICE: service_text(self.project_root), self.folder / TIMER: timer_text()}

    def _run(self, *arguments: str) -> bool:
        try: return self.runner(["systemctl", "--user", *arguments]).returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return False

    def install(self) -> None:
        private_folder(self.folder)
        for path, text in self._expected().items(): path.write_text(text, encoding="utf-8"); path.chmod(0o600)

    def enable(self) -> bool:
        """True when the timer is really on afterwards."""
        try: self.install()
        except OSError: return False
        return self._run("daemon-reload") and self._run("enable", "--now", TIMER) and self.enabled()

    def disable(self) -> bool:
        """True when the timer is really off afterwards; its files are removed."""
        present = any(path.exists() for path in self._expected())
        if present: self._run("disable", "--now", TIMER)
        for path in self._expected():
            try: path.unlink()
            except FileNotFoundError: pass
            except OSError: return False
        if present: self._run("daemon-reload")
        return not self.enabled()

    def enabled(self) -> bool:
        try:
            result = self.runner(["systemctl", "--user", "is-enabled", TIMER])
            return result.returncode == 0 and result.stdout.strip() == "enabled"
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return False

    def repair(self) -> bool:
        """Installed files that point at an old folder or Python are rewritten; True if they were."""
        try:
            if all(not path.exists() or path.read_text(encoding="utf-8") == text for path, text in self._expected().items()): return False
            if not all(path.exists() for path in self._expected()): return False   # half installed: left for enable() to settle
            self.install()
        except OSError: return False
        self._run("daemon-reload"); return True
