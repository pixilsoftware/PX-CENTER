"""Install Fedora and Flatpak updates the person chose, with their administrator password.

Fedora packages are installed by ``dnf5 upgrade`` through ``pkexec`` (GNOME asks for the password);
Flatpak applications by ``flatpak update``. Output goes to a log file rather than a pipe, and each
step runs in its own session, so closing the window cannot break a transaction half way.
"""
from __future__ import annotations

from px_center.private_files import open_private, private_folder, write_private

from dataclasses import dataclass, field, replace
from datetime import datetime
import json
import os
import re
from pathlib import Path
import signal
import subprocess
import threading
import time
from typing import Callable

from px_center.network_usage import state_directory

# pkexec exit codes: the password dialog was dismissed, or authorisation was refused / no agent.
PKEXEC_DISMISSED, PKEXEC_REFUSED = 126, 127
# pkexec looks up a bare program name ("dnf5") along PATH. A user's PATH starts with ~/.local/bin, where any program can drop a
# file called dnf5 that would then run as administrator, so every step runs with the system folders only.
SYSTEM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+~^:-]*")   # package names and Flatpak ids; never an option such as "--installroot=…"
# Packages whose new version runs only after a restart: the list dnf's needs-restarting uses, plus
# microcode. An update counts only when it was installed after the computer last started.
CORE_PACKAGES = ("kernel", "kernel-core", "kernel-rt", "glibc", "linux-firmware", "systemd", "systemd-udev", "udev", "dbus", "dbus-broker",
                 "dbus-daemon", "openssl-libs", "gnutls", "microcode_ctl", "amd-ucode-firmware", "intel-ucode-firmware", "xorg-x11-server-Xorg")


@dataclass(frozen=True)
class InstallPlan:
    """What to install. ``None`` means every available update from that source; () means none."""
    fedora: tuple[str, ...] | None = ()
    flatpak: tuple[str, ...] | None = ()
    offline: bool = False   # Fedora packages are prepared now and installed during the next restart
    containers: tuple[str, ...] = ()   # "container:package" for apps that live in a container; always named, never "all"

    @property
    def empty(self) -> bool:
        return self.fedora == () and self.flatpak == () and not self.containers


@dataclass(frozen=True)
class Step:
    label: str
    command: tuple[str, ...]
    stop_on_failure: bool = False   # later steps depend on this one
    done: str = "Done."             # what success means, in words


@dataclass
class StepResult:
    label: str
    ok: bool
    message: str
    untouched: bool = False   # failed before anything could change (no password, not started), so "nothing was changed" is a fact


@dataclass
class InstallResult:
    steps: list[StepResult] = field(default_factory=list)
    restart_recommended: bool = False
    restart_packages: tuple[str, ...] = ()   # core packages installed since the computer started
    changes: list[tuple[str, str, str]] = field(default_factory=list)   # (action, package, version) dnf5 reported
    log_path: Path | None = None
    stopped: bool = False     # the person stopped it (only possible for steps that are safe to stop)

    @property
    def ok(self) -> bool:
        return bool(self.steps) and all(step.ok for step in self.steps)


# ---- what is running, written down --------------------------------------------------------------
# A step runs in its own session and so outlives the window: after the app is closed and opened again, this record is
# how it knows that a change it started earlier is still at work, and refuses to start another on top of it.
RECORD_NAME = "change-running.json"
# An administrator step runs as a short-lived system service, outside the person's session: logging out, or the desktop
# failing, would otherwise end it half way through a transaction (everything in a session is stopped with it). The
# password window asks for systemd-run, which starts the step and waits for it, passing its output and exit code on.
UNIT_PREFIX = "px-center-step-"
SYSTEMD_RUN = "/usr/bin/systemd-run"


def outside_session(command: tuple[str, ...], unit: str) -> tuple[str, ...]:
    """The command that runs an administrator step as the system service ``unit``; any other step is returned as it is."""
    if command[:1] != ("pkexec",) or len(command) < 2: return command
    return ("pkexec", SYSTEMD_RUN, f"--unit={unit}", "--wait", "--pipe", "--collect", "--quiet", "--service-type=exec",
            "--setenv=LC_ALL=C.UTF-8", f"--setenv=PATH={SYSTEM_PATH}", "--", *command[1:])


def unit_active(unit: str, run: Callable[[list[str]], subprocess.CompletedProcess] | None = None) -> bool:
    """True while the step's system service is starting or at work."""
    try:
        done = (run or (lambda arguments: subprocess.run(arguments, text=True, capture_output=True, timeout=5, check=False)))(
            ["systemctl", "is-active", "--", f"{unit}.service"])
    except (OSError, subprocess.SubprocessError): return False
    return done is not None and done.stdout.strip() in ("active", "activating", "reloading", "deactivating")


@dataclass(frozen=True)
class RunningChange:
    title: str            # the task ("Installing updates")
    step: str             # the step of it that is running ("Fedora packages")
    pid: int
    started: datetime
    unit: str = ""        # the system service an administrator step runs as; it outlives the process that started it

    @property
    def text(self) -> str:
        return f"{self.title} ({self.step}), started at {self.started:%H:%M} and still running"


def process_start(pid: int, proc: Path = Path("/proc")) -> str | None:
    """When a process started, as the kernel counts it; None when there is no such process. Together with the number this
    names one process for good: a number alone is given to a new process sooner or later."""
    try: text = (proc / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError): return None
    fields = text.rpartition(")")[2].split()   # the name in brackets may itself hold spaces and brackets
    return fields[19] if len(fields) > 19 and fields[0] != "Z" else None   # a finished process waiting to be collected is not running


def write_running(directory: Path, title: str, step: str, pid: int, proc: Path = Path("/proc"), unit: str = "") -> None:
    """Never stops a step: a record that cannot be written only means a reopened app knows less."""
    try:
        write_private(directory / RECORD_NAME, json.dumps({"title": title, "step": step, "pid": pid, "start": process_start(pid, proc), "unit": unit,
                                                           "at": datetime.now().isoformat(timespec="seconds")}))
    except (OSError, TypeError): pass


def clear_running(directory: Path) -> None:
    try: (directory / RECORD_NAME).unlink()
    except OSError: pass


def running_change(directory: Path, proc: Path = Path("/proc"), active: Callable[[str], bool] = unit_active) -> RunningChange | None:
    """The change that is still running from earlier, if there is one. A record whose process has ended is removed; for an
    administrator step that is its system service, which goes on after a log-out has ended the process that started it."""
    path = directory / RECORD_NAME
    try: data = json.loads(path.read_text(encoding="utf-8"))
    except OSError: return None
    except ValueError: clear_running(directory); return None
    try:
        pid = data["pid"]; start = data["start"]; started = datetime.fromisoformat(data["at"])
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not isinstance(start, str): raise ValueError
        unit = data.get("unit") or ""
        if not isinstance(unit, str) or (unit and not re.fullmatch(re.escape(UNIT_PREFIX) + r"[0-9-]+", unit)): raise ValueError
        change = RunningChange(str(data["title"]), str(data["step"]), pid, started, unit)
    except (KeyError, TypeError, ValueError): clear_running(directory); return None
    if process_start(pid, proc) == start: return change
    if unit and active(unit): return change   # the step goes on as a service although what started it is gone
    clear_running(directory); return None   # ended, or its number now belongs to something else


def stoppable(step: Step | None) -> bool:
    """Only a Flatpak step can be stopped: it runs as the user (an administrator step cannot be signalled by the app, and a
    package transaction must not be cut short), and Flatpak puts an app in place only once it is complete."""
    return step is not None and step.command[:1] == ("flatpak",)


STOPPED_MESSAGE = "Stopped. A Flatpak app is only put in place once it is complete, so nothing is left half done."
PASSWORD_WAIT_SECONDS = 45     # no output yet from an administrator step for this long: it is waiting for the password
STALL_SECONDS = 300            # no new output for this long while running: say so, and say whether it can be stopped
KILL_AFTER_SECONDS = 10        # a stopped step that ignores the polite request is ended for good


def stall_text(quiet_seconds: float, step: Step | None, saw_output: bool, waiting_for_lock: bool = False, in_transaction: bool = False) -> str | None:
    """What to say when a running step has gone quiet; None while there is nothing worth saying.
    A quiet step is never ended by the app: this only tells the person what is probably going on and what they can do."""
    if step is None: return None
    if step.command[:1] == ("pkexec",) and not saw_output:
        return ("Waiting for your password. Look for the password window; it may be behind this one. Closing it cancels this step and changes nothing."
                if quiet_seconds >= PASSWORD_WAIT_SECONDS else None)
    if quiet_seconds < STALL_SECONDS: return None
    minutes = int(quiet_seconds // 60)
    if waiting_for_lock: why = "Another package manager is still at work (for example the Software app updating in the background). This carries on by itself when it finishes."
    elif in_transaction: why = "Some packages take several minutes to set up, a new kernel for example."
    else: why = "A slow server or a very large download can cause this."
    end = "You can stop it with the Stop button." if stoppable(step) else "It is still running and cannot be stopped safely from here: keep the computer on."
    return f"Nothing new for {minutes} minutes. {why} {end}"


def steps_for(plan: InstallPlan) -> list[Step]:
    steps = []
    if plan.fedora != ():
        names = tuple(name for name in dict.fromkeys(plan.fedora) if SAFE_NAME.fullmatch(name)) if plan.fedora is not None else ()
        if plan.fedora and not names: return steps_for(replace(plan, fedora=()))  # every chosen name was unusable: install none, never "all"
        if plan.offline:
            steps.append(Step("Fedora packages", ("pkexec", "dnf5", "upgrade", "--offline", "--assumeyes", *names),
                              done="Prepared: they are installed during the next restart."))
        else:
            steps.append(Step("Fedora packages", ("pkexec", "dnf5", "upgrade", "--assumeyes", *names), done="Installed."))
    if plan.flatpak != ():
        ids = tuple(name for name in dict.fromkeys(plan.flatpak) if SAFE_NAME.fullmatch(name)) if plan.flatpak is not None else ()
        if plan.flatpak and not ids: return steps
        steps.append(Step("Flatpak applications", ("flatpak", "update", "--noninteractive", "--assumeyes", *ids), done="Installed."))
    return steps + container_steps(plan.containers)


def container_steps(keys: tuple[str, ...]) -> list[Step]:
    """One step per container: its own package tool upgrades only the named apps (no password: it stays inside the container)."""
    from px_center.container_apps import upgrade_commands
    return [Step(f"Apps in the container {container}", command, done="Installed. Close and reopen the app to use the new version.") for container, command in upgrade_commands(keys)]


def _shown(command) -> list[str]:
    """The command as the log and the progress card show it (the guard that compares with what was shown, by name)."""
    from px_center.exact_change import shown_command
    return shown_command(command).split(" ")


def explain(step: Step, code: int, tail: str) -> StepResult:
    if code == 0: return StepResult(step.label, True, step.done)
    from px_center.exact_change import CHANGED, SHOWN
    if code == CHANGED and SHOWN in " ".join(_shown(step.command)):
        return StepResult(step.label, False, "Nothing was changed: what this would do now is not what you were shown, because the software sources or "
                          "the installed packages changed in the meantime. Check it again to see what it would do now; “Show output” lists the difference.", True)
    if step.command[0] == "pkexec" and code == PKEXEC_DISMISSED: return StepResult(step.label, False, "The password dialog was closed, so nothing was changed.", True)
    if step.command[0] == "pkexec" and code == PKEXEC_REFUSED:
        return StepResult(step.label, False, "Permission was not given, so nothing was changed. Try again with the password you use to log in; on a shared computer, ask its administrator.", True)
    last = next((line.strip() for line in reversed(tail.splitlines()) if line.strip()), "")
    plain = plain_error(tail)
    return StepResult(step.label, False, (plain + " " if plain else "It did not finish. Choose Try Again; if it fails again, “Show output” has what the system reported. ")
                      + (f"Last line: {last} (code {code})" if last else f"(code {code})"))


def boot_time(stat: Path = Path("/proc/stat")) -> float | None:
    try:
        for line in stat.read_text(encoding="utf-8").splitlines():
            if line.startswith("btime "): return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def updated_since_boot(booted: float | None = None, run: Callable[[list[str]], subprocess.CompletedProcess] | None = None) -> tuple[str, ...]:
    """Core packages installed after the computer last started, read from the local RPM database.

    Unlike asking dnf5 needs-restarting, this needs no repository cache, so it cannot mistake an
    error for "restart needed"."""
    booted = boot_time() if booted is None else booted
    if booted is None: return ()
    try:
        result = (run or (lambda args: subprocess.run(args, text=True, capture_output=True, timeout=30, check=False)))(
            ["rpm", "-q", "--qf", "%{NAME} %{INSTALLTIME}\n", *CORE_PACKAGES])
    except (OSError, subprocess.TimeoutExpired):
        return ()
    names = []
    for line in (result.stdout or "").splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[1].isdigit() and int(fields[1]) > booted and fields[0] not in names: names.append(fields[0])
    return tuple(names)


class UpdateInstaller:
    def __init__(self, log_directory: Path | None = None, spawn: Callable[..., subprocess.Popen] = subprocess.Popen,
                 restart_check: Callable[[], tuple[str, ...]] = updated_since_boot, poll_seconds: float = 0.3) -> None:
        self.log_directory = log_directory or state_directory(); self.spawn = spawn
        self.restart_check = restart_check; self.poll_seconds = poll_seconds
        self._guard = threading.Lock(); self._process = None; self._step: Step | None = None; self._stop_at: float | None = None

    def stop(self) -> bool:
        """Ends the running step if it is one that is safe to stop; True when it was asked to stop."""
        with self._guard:
            if self._process is None or not stoppable(self._step) or self._process.poll() is not None: return False
            if self._stop_at is None: self._stop_at = time.monotonic()
            self._signal(signal.SIGTERM); return True

    def _signal(self, number: int) -> None:
        """The step runs in its own session, so the whole group goes (a helper it started included)."""
        process = self._process
        try: os.killpg(process.pid, number)
        except (AttributeError, TypeError, ProcessLookupError, PermissionError, OSError):
            try: process.terminate() if number == signal.SIGTERM else process.kill()
            except (OSError, AttributeError): pass

    def install(self, plan: InstallPlan, on_line: Callable[[str], None], on_step: Callable[[int, str], None] = lambda _index, _label: None) -> InstallResult:
        """Run each step in order, passing output lines as they appear. Blocks; call from a thread."""
        return self.run(steps_for(plan), on_line, on_step, "update-install.log", "update install")

    def run(self, steps: list[Step], on_line: Callable[[str], None], on_step: Callable[[int, str], None] = lambda _index, _label: None,
            log_name: str = "task.log", title: str = "task") -> InstallResult:
        """Any privileged or long task: same log file, same safety (own session, output to a file)."""
        private_folder(self.log_directory)
        log_path = self.log_directory / log_name
        result = InstallResult(log_path=log_path)
        with open_private(log_path) as header:   # private from the moment it exists: it holds the whole output of each change
            header.write(f"PX-CENTER {title}, {datetime.now():%Y-%m-%d %H:%M:%S}\n")
        fedora_changed = False
        password_refused = False
        with self._guard: self._stop_at = None
        for index, step in enumerate(steps):
            if result.stopped:
                result.steps.append(StepResult(step.label, False, "Skipped: you stopped the task.", True)); continue
            if password_refused and step.command[0] == "pkexec":
                result.steps.append(StepResult(step.label, False, "Skipped: the password was not given.", True)); continue
            on_step(index, step.label); on_line(f"$ {' '.join(_shown(step.command))}")
            start = log_path.stat().st_size
            unit = f"{UNIT_PREFIX}{datetime.now():%Y%m%d%H%M%S}-{os.getpid()}-{index}" if step.command[:1] == ("pkexec",) else ""
            command = outside_session(step.command, unit)
            with open_private(log_path, "a") as log:
                log.write(f"\n$ {' '.join(_shown(command))}\n"); log.flush()
                try:
                    process = self.spawn(list(command), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                                         env={**os.environ, "LC_ALL": "C.UTF-8", "PATH": SYSTEM_PATH})
                except FileNotFoundError:
                    result.steps.append(StepResult(step.label, False, f"{step.command[0]} is not installed on this computer, so this step could not run.", True)); continue
                except OSError as error:
                    result.steps.append(StepResult(step.label, False, f"This step could not be started ({error.strerror or error}).", True)); continue
            with self._guard: self._process, self._step = process, step
            if isinstance(getattr(process, "pid", None), int): write_running(self.log_directory, "Installing updates" if title == "update install" else title[:1].upper() + title[1:], step.label, process.pid, unit=unit)
            code = self._follow(process, log_path, start, on_line)
            clear_running(self.log_directory)   # only once the step has really ended; an error above leaves the record, because the step may still run
            with self._guard: stopped = self._stop_at is not None and code != 0; self._process = self._step = None
            tail = log_path.read_text(encoding="utf-8", errors="replace")[start:][-2000:]
            outcome = StepResult(step.label, False, STOPPED_MESSAGE) if stopped else explain(step, code, tail); result.steps.append(outcome)
            if stopped: result.stopped = True
            if outcome.ok and (step.command[1:2] == ("dnf5",) or "dnf5" in step.command[6:8]) and "--offline" not in step.command:   # on this computer, held or not
                result.changes += parse_transaction(log_path.read_text(encoding="utf-8", errors="replace")[start:]); fedora_changed = True
            on_line(f"→ {step.label}: {outcome.message}")
            if step.command[0] == "pkexec" and code in (PKEXEC_DISMISSED, PKEXEC_REFUSED):
                password_refused = True  # do not ask again; steps that need no password (Flatpak) still run
            if not outcome.ok and step.stop_on_failure: break
        if fedora_changed:
            result.restart_packages = self.restart_check(); result.restart_recommended = bool(result.restart_packages)
        return result

    def _follow(self, process, log_path: Path, offset: int, on_line: Callable[[str], None]) -> int:
        """Pass new log lines on until the process ends, then return its exit code."""
        position = offset; pending = ""
        while True:
            finished = process.poll() is not None
            with open(log_path, encoding="utf-8", errors="replace") as log:
                log.seek(position); chunk = log.read(); position = log.tell()
            pending += chunk
            *lines, pending = pending.replace("\r", "\n").split("\n")
            for line in lines:
                if line.strip() and not line.startswith("$ "): on_line(line.rstrip())
            if finished:
                if pending.strip(): on_line(pending.rstrip())
                return process.returncode
            with self._guard:
                if self._stop_at is not None and time.monotonic() - self._stop_at >= KILL_AFTER_SECONDS: self._signal(signal.SIGKILL)
            time.sleep(self.poll_seconds)


# ---- reading dnf5 and Flatpak output (pure, tested) ---------------------------------------------
_COUNTER = re.compile(r"^\[(\d+)/(\d+)\]\s+(.*)$")
_NEVRA_NAME = re.compile(r"^(.+?)-(?:\d+:)?\d")
TRANSACTION_VERBS = {"Verify": "Checking packages", "Prepare": "Preparing", "Upgrading": "Installing update", "Installing": "Installing",
                     "Removing": "Removing old version", "Downgrading": "Installing", "Reinstalling": "Reinstalling", "Cleanup": "Cleaning up"}


def package_name(text: str) -> str:
    """'bind-libs-32:9.18.51^gi' → 'bind-libs' (dnf5 truncates the version in progress lines)."""
    match = _NEVRA_NAME.match(text.strip())
    return match.group(1) if match else text.strip()


@dataclass
class ProgressTracker:
    """Turns output lines into a fraction and a plain sentence. Downloads fill the first half of a
    dnf5 step and the transaction the second; several steps share the bar equally."""
    steps: int = 1
    step: int = 0
    phase: str = "start"
    fraction: float = 0.0
    text: str = "Starting…"
    installing: bool = False   # this transaction installs something, so "Removing" lines are old versions going
    parts: int = 0             # Flatpak pieces (the app, its runtime, translations) handled so far in this step

    def start_step(self, index: int) -> None:
        self.step = index; self.phase = "start"; self.fraction = index / self.steps; self.parts = 0

    def _set(self, within: float, text: str) -> None:
        self.fraction = max(self.fraction, (self.step + max(0.0, min(1.0, within))) / self.steps); self.text = text

    def feed(self, line: str) -> None:
        stripped = line.strip()
        if stripped.startswith("Updating and loading repositories"): self._set(0.02, "Reading package information…")
        elif stripped.startswith("Total size of inbound packages"):
            need = re.search(r"Need to download ([\d.]+ \w+)", stripped)
            self._set(0.05, f"Downloading {need.group(1)}…" if need else "Downloading…")
        elif stripped == "Running transaction": self.phase = "transaction"; self._set(0.5, "Applying changes…")
        elif stripped.startswith("Waiting for") or "lock" in stripped.lower() and "waiting" in stripped.lower():
            self.text = "Waiting for another package manager to finish…"
        elif stripped == "Complete!" or stripped.startswith("Changes complete") or stripped == "Updates complete.": self._set(1.0, "Done.")
        else:
            match = _COUNTER.match(stripped)
            if match:
                done, total, rest = int(match.group(1)), max(1, int(match.group(2))), match.group(3)
                if self.phase == "transaction":
                    verb, _space, target = rest.partition(" ")
                    if verb in ("Upgrading", "Installing", "Downgrading", "Reinstalling"): self.installing = True
                    words = TRANSACTION_VERBS.get(verb, verb) if verb != "Removing" or self.installing else "Removing"
                    name = package_name(target.split("  ")[0]) if target and verb not in ("Verify", "Prepare", "Cleanup") else ""
                    self._set(0.5 + 0.5 * done / total, f"{words} — {done} of {total}" + (f": {name}" if name else ""))
                elif not rest.startswith("Total"):
                    self._set(0.05 + 0.45 * done / total, f"Downloading {done} of {total}: {package_name(rest.split('  ')[0])}")
            elif re.match(r"(Installing|Updating|Uninstalling) (app|runtime)/", stripped):
                # Flatpak names each piece as it starts it but never says how many there are, so the count is shown and no percentage is invented.
                verb, reference = stripped.split(" ", 1); self.parts += 1
                name = reference.split("/")[1] if reference.count("/") >= 1 else reference
                kind = "the app itself" if reference.startswith("app/") else "translations" if name.endswith(".Locale") else "a part it needs"
                self.text = f"{verb} part {self.parts}: {kind} ({name})"
            else:
                flatpak = re.search(r"Updating (\d+)/(\d+)", stripped)
                if flatpak: self._set(int(flatpak.group(1)) / max(1, int(flatpak.group(2))), f"Updating app {flatpak.group(1)} of {flatpak.group(2)}…")


def parse_transaction(text: str) -> list[tuple[str, str, str]]:
    """(action, package, new version) from the table dnf5 prints before it starts, without the
    'replacing' lines that only name the old versions."""
    rows, action = [], None
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.endswith(":") and stripped[:-1] in ("Upgrading", "Installing", "Installing dependencies", "Installing weak dependencies", "Removing", "Downgrading", "Reinstalling",
                                                        "Removing dependent packages", "Removing unused dependencies", "Replacing"):
            action = stripped[:-1]; continue
        if stripped.startswith("Transaction Summary"): action = None; continue
        if stripped.endswith(":") and not line.startswith(" "): action = None; continue   # another kind of section ("Upgrading groups:"): its lines are not packages
        if action and line.startswith(" ") and not line.startswith("   ") and not stripped.startswith("replacing"):
            fields = stripped.split()
            if len(fields) >= 3: rows.append((action, fields[0], re.sub(r"^\d+:", "", fields[2])))
    return rows


DNF_ERRORS = (
    (("No space left", "Not enough free space"), "There is not enough free disk space. Free some space on the Storage page and try again."),
    (("Could not resolve host", "Curl error", "Cannot download", "Failed to download"), "The update servers could not be reached. Check the connection and try again."),
    (("Waiting for process", "is locked", "lock file"), "Another package manager is running (for example GNOME Software). Try again when it has finished."),
    (("Problem:", "conflicting requests", "nothing provides"), "Some of these packages conflict with each other right now. This is usually fixed within a day or two: try again later."),
    (("No match for argument",), "Some chosen updates are no longer available; refresh the list and try again."),
    (("GPG check FAILED", "signature", "not signed"), "A package failed its signature check, so nothing was installed. Try again later; do not install it another way."),
)


def plain_error(tail: str) -> str | None:
    for needles, message in DNF_ERRORS:
        if any(needle in tail for needle in needles): return message
    return None


@dataclass(frozen=True)
class HistoryEntry:
    when: datetime
    summary: str
    changed: int
    ok: bool
    id: int = 0     # dnf's own number for the change, which undoing it needs


def describe_command(command: str) -> str:
    """'/usr/bin/dnf5 upgrade --assumeyes bind-libs' → 'Updated bind-libs'."""
    words = [word for word in command.split() if not word.startswith("-")]
    if not words: return "Package change"
    tool = Path(words[0]).name
    if tool in ("dnf5daemon-server", "packagekitd"): return "Software app or automatic update"
    verbs = {"upgrade": "Updated", "update": "Updated", "install": "Installed", "remove": "Removed", "erase": "Removed", "autoremove": "Removed unused packages",
             "downgrade": "Downgraded", "reinstall": "Reinstalled", "distro-sync": "Synchronised with the repositories", "system-upgrade": "Upgraded Fedora"}
    verb = verbs.get(words[1] if len(words) > 1 else "", "Changed")
    targets = [Path(word).name for word in words[2:]]
    if not targets: return "Updated everything" if verb == "Updated" else verb
    return f"{verb} {', '.join(targets[:3])}" + (f" and {len(targets) - 3} more" if len(targets) > 3 else "")


def parse_history(text: str, limit: int = 8) -> list[HistoryEntry]:
    try: records = json.loads(text or "[]")
    except json.JSONDecodeError: return []
    entries = []
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or "start_time" not in record: continue
        entries.append(HistoryEntry(datetime.fromtimestamp(int(record["start_time"])), describe_command(str(record.get("command_line", ""))),
                                    int(record.get("altered_count", 0) or 0), str(record.get("status", "Ok")) == "Ok",
                                    int(record["id"]) if isinstance(record.get("id"), int) and record["id"] > 0 else 0))
    entries.sort(key=lambda entry: entry.when, reverse=True)
    return entries[:limit]


def read_history(run: Callable[[list[str]], subprocess.CompletedProcess] | None = None) -> list[HistoryEntry]:
    """Recent package transactions from dnf5's local history (no network, no administrator rights)."""
    try:
        result = (run or (lambda args: subprocess.run(args, text=True, capture_output=True, timeout=60, check=False)))(["dnf5", "-q", "history", "list", "--json"])
    except (OSError, subprocess.TimeoutExpired):
        return []
    return parse_history(result.stdout if result.returncode == 0 else "")


# ---- what installing chosen Fedora updates would do ---------------------------------------------------------------------
@dataclass(frozen=True)
class UpgradePreview:
    plan: tuple[tuple[str, str], ...] = ()       # (kind, package), what the install is held to (exact_change)
    lines: tuple[str, ...] = ()                  # "Update firefox 147.0-1.fc44", for the confirmation
    taken_away: tuple[str, ...] = ()             # packages it would remove or roll back
    problem: str = ""


def upgrade_preview(names: tuple[str, ...], offline: bool = False, run: Callable[..., subprocess.CompletedProcess] | None = None) -> UpgradePreview:
    """What "dnf5 upgrade NAMES" would do now, asked as the person and answered "no", so nothing changes and no password
    is needed. The install that follows is held to exactly this (exact_change)."""
    from px_center.exact_change import plan_of
    names = tuple(name for name in dict.fromkeys(names) if SAFE_NAME.fullmatch(name))
    if not names: return UpgradePreview(problem="None of the chosen updates can be installed from here.")
    command = ["dnf5", "upgrade", "--refresh", "--assumeno", *(["--offline"] if offline else []), *names]   # SAFE_NAME: no name starts with "-"
    try:
        answer = (run or subprocess.run)(command, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL, check=False,
                                         env={**os.environ, "LC_ALL": "C.UTF-8", "PATH": SYSTEM_PATH})
    except (OSError, subprocess.TimeoutExpired): return UpgradePreview(problem="Fedora's package tool (dnf5) did not answer in time. Nothing was changed.")
    text = (answer.stdout or "") + (answer.stderr or "")
    rows = parse_transaction(text)
    plan = plan_of(text)
    if not plan:
        known = next((why for words, why in DNF_ERRORS if any(word in text for word in words)), "")
        return UpgradePreview(problem=known or "These updates are already installed, or what installing them would do could not be read. Check again.")
    labels = {"Upgrading": "Update", "Installing": "Add", "Installing dependencies": "Add", "Installing weak dependencies": "Add",
              "Removing": "Remove", "Removing dependent packages": "Remove", "Removing unused dependencies": "Remove",
              "Downgrading": "Roll back", "Reinstalling": "Reinstall", "Replacing": "Replace"}
    lines = tuple(f"{labels.get(action, action)} {package} {version}" for action, package, version in rows)
    taken = tuple(dict.fromkeys(package for action, package, _version in rows if action.startswith(("Removing", "Downgrading"))))
    return UpgradePreview(plan, lines, taken)


def plan_preview(command: list[str], run: Callable[..., subprocess.CompletedProcess] | None = None) -> tuple[tuple[str, str], ...]:
    """What a dnf command would change, asked as the person with "--assumeno" (no password, nothing changes): the plan an
    administrator step is then held to (exact_change). Empty when it could not be read."""
    from px_center.exact_change import plan_of
    if "--assumeno" not in command or command[:1] != ["dnf5"]: raise ValueError("a preview is a dnf5 command answered no")
    try:
        answer = (run or subprocess.run)(command, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL, check=False,
                                         env={**os.environ, "LC_ALL": "C.UTF-8", "PATH": SYSTEM_PATH})
    except (OSError, subprocess.TimeoutExpired): return ()
    return plan_of((answer.stdout or "") + (answer.stderr or ""))
