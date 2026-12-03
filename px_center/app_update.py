"""Which version of PX-CENTER this is, and bringing it up to date.

Two ways it can be running, each with its own way to update:
- Installed from the package (the usual way): the newest release on GitHub is asked for, only when the person presses
  the button. Its package is downloaded, checked against the fingerprint GitHub publishes for it and against its own
  name and version, then installed the way every other package change here is: dnf is asked first what it would do
  (no password), the person is shown that, and the change runs only while it is still exactly that (exact_change).
- Run from a copy of the project folder (git): the folder's own remote is asked for new commits, and they are brought
  in only as a fast-forward, so nothing changed by hand in the folder is ever overwritten or merged.

A running app keeps its old code in memory: either way, it is used after the app is closed and opened again.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from px_center import __version__
from px_center.update_installer import Step, parse_transaction

REPOSITORY = "pixilsoftware/PX-CENTER"
LATEST = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
ASSET = "px-center.rpm"            # every release carries the package under this name too (the README links it)
PACKAGE = "px-center"
PROJECT = Path(__file__).resolve().parent.parent
MAX_PACKAGE = 50 * 1024 * 1024     # the package is about 1 MB; anything far larger is not it
AGENT = "px-center-update-check"   # a plain name: nothing about the person or the computer

Run = Callable[..., subprocess.CompletedProcess]


def _run(arguments: list[str], timeout: int = 60, cwd: Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(arguments, text=True, capture_output=True, timeout=timeout, cwd=cwd, env=env, stdin=subprocess.DEVNULL, check=False)


def parse_version(text: str) -> tuple[int, ...] | None:
    """(0, 5, 0) for "0.5.0" or "v0.5.0"; None for anything else (a test build, a name)."""
    match = re.fullmatch(r"v?(\d{1,4}(?:\.\d{1,4}){0,3})", (text or "").strip())
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def is_newer(candidate: str, current: str = __version__) -> bool:
    """True only when ``candidate`` is a later version than ``current``: never a step back, never a guess."""
    new, old = parse_version(candidate), parse_version(current)
    if new is None or old is None: return False
    width = max(len(new), len(old))
    return new + (0,) * (width - len(new)) > old + (0,) * (width - len(old))


def from_project_folder(project: Path = PROJECT) -> bool:
    """True when this copy runs from a git copy of the project, not from the installed package."""
    return (project / ".git").exists()


# ---- the installed package: GitHub releases ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Release:
    version: str        # "0.6.0"
    url: str            # the package's download address
    sha256: str         # the fingerprint GitHub publishes for that file
    size: int


def _fetch(url: str, limit: int, timeout: int = 20) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:   # https only: the addresses are fixed or GitHub's own
        data = response.read(limit + 1)
    if len(data) > limit: raise ValueError("larger than expected")
    return data


def latest_release(fetch: Callable[[str, int], bytes] = _fetch) -> Release | str:
    """The newest release, or a sentence saying why it could not be found."""
    try: data = json.loads(fetch(LATEST, 1024 * 1024))
    except (OSError, ValueError): return "GitHub could not be reached. Check the internet connection and try again."
    if not isinstance(data, dict): return "GitHub's answer could not be read."
    version = str(data.get("tag_name") or "").lstrip("v")
    if parse_version(version) is None or data.get("draft") or data.get("prerelease"): return "The newest release on GitHub has no version this app can read."
    for asset in data.get("assets") or ():
        if not isinstance(asset, dict) or asset.get("name") != ASSET: continue
        digest, url, size = str(asset.get("digest") or ""), str(asset.get("browser_download_url") or ""), asset.get("size")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest): return "The newest release does not say what its package should look like, so it is not installed from here."
        if not url.startswith(f"https://github.com/{REPOSITORY}/releases/download/"): return "The newest release's package is not where it should be, so it is not installed from here."
        if not isinstance(size, int) or not 0 < size <= MAX_PACKAGE: return "The newest release's package is not the size it should be, so it is not installed from here."
        return Release(version, url, digest.split(":", 1)[1], size)
    return "The newest release has no package for Fedora."


def update_folder() -> Path:
    """Where a downloaded package waits to be installed: in the person's own cache, readable only by them."""
    folder = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "px-center" / "update"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True); folder.chmod(0o700)
    return folder


def download(release: Release, folder: Path, fetch: Callable[[str, int], bytes] = _fetch, run: Run = _run) -> Path | str:
    """The release's package, saved and checked: GitHub's fingerprint, then the package's own name and version.
    Returns its path, or a sentence saying why it was not kept (the file is then deleted)."""
    target = folder / f"{PACKAGE}-{release.version}.noarch.rpm"
    try: data = fetch(release.url, MAX_PACKAGE)
    except (OSError, ValueError): return "The package could not be downloaded. Check the internet connection and try again."
    if len(data) != release.size or hashlib.sha256(data).hexdigest() != release.sha256:
        return "The downloaded package is not the one GitHub lists for this release, so it was not kept. Nothing was changed."
    target.write_bytes(data); target.chmod(0o600)
    try: answer = run(["rpm", "-qp", "--nosignature", "--qf", "%{NAME} %{VERSION}", "--", str(target)], timeout=30)
    except (OSError, subprocess.TimeoutExpired): answer = None
    if answer is None or answer.returncode != 0 or answer.stdout.strip() != f"{PACKAGE} {release.version}":
        target.unlink(missing_ok=True)
        return "The downloaded file is not the PX-CENTER package it should be, so it was not kept. Nothing was changed."
    return target


@dataclass(frozen=True)
class UpdatePreview:
    lines: tuple[str, ...] = ()
    size: str = ""
    problem: str = ""
    plan: tuple[tuple[str, str], ...] = ()


def update_preview(path: Path, run: Run = _run) -> UpdatePreview:
    """What installing the downloaded package would do, asked as the person and answered "no", so nothing changes."""
    try: answer = run(["dnf5", "install", "--refresh", "--assumeno", str(path)], timeout=180)
    except (OSError, subprocess.TimeoutExpired): return UpdatePreview(problem="Fedora's package tool (dnf5) is not available or took too long. Nothing was changed.")
    text = (answer.stdout or "") + (answer.stderr or "")
    if "is already installed" in text and "Upgrading:" not in text: return UpdatePreview(problem="This version is already installed.")
    if "Failed to resolve the transaction" in text or "Problem:" in text: return UpdatePreview(problem="It cannot be installed right now: it conflicts with something that is installed. Nothing was changed.")
    rows = parse_transaction(text)
    lost = [package for action, package, _version in rows if action.startswith(("Removing", "Downgrading"))]
    if lost: return UpdatePreview(problem=f"Updating would remove or roll back {', '.join(dict.fromkeys(lost[:4]))}, so it is not done from here. Nothing was changed.")
    if not any(package == PACKAGE and action.startswith(("Upgrading", "Installing")) for action, package, _version in rows):
        return UpdatePreview(problem="What updating would do could not be read reliably, so nothing was changed.")
    lines = tuple(f"{'Update' if action.startswith('Upgrading') else 'Install'} {package} {version.removeprefix('0:')}" for action, package, version in rows if action.startswith(("Upgrading", "Installing")))
    size = re.search(r"([\d.]+ \w+) extra will be used", text)
    from px_center.exact_change import plan_of
    return UpdatePreview(lines, f"{size.group(1)} more on the drive" if size else "", plan=plan_of(text))


def update_step(path: Path, sha256: str, plan: tuple[tuple[str, str], ...]) -> Step:
    """The administrator step that installs the downloaded package. The administrator copies it where the person cannot
    change it, checks the copy's fingerprint against GitHub's again, and installs that copy, held to the shown plan
    (verified_install, exact_change). Raises ValueError for any other file, fingerprint or an empty plan."""
    if not re.fullmatch(rf"{PACKAGE}-\d{{1,4}}(\.\d{{1,4}}){{0,3}}\.noarch\.rpm", path.name) or not path.is_absolute(): raise ValueError("not a downloaded PX-CENTER package")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""): raise ValueError("no fingerprint to check the package against")
    if not plan: raise ValueError("nothing was shown to hold the update to")
    from px_center.exact_change import GUARD
    from px_center.verified_install import verified_step
    install = ("/usr/bin/python3", "-I", "-c", GUARD, json.dumps([list(row) for row in plan]), "--", "dnf5", "install", "--assumeyes", "@FILES@")
    return verified_step("Update PX-CENTER", [{"path": str(path), "name": PACKAGE, "sha256": sha256}], install, done="Updated.")


# ---- a copy of the project folder: git --------------------------------------------------------------------------------
def _git_env() -> dict:
    """git that never stops to ask for a name or password: it fails instead, and says so."""
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false", "SSH_ASKPASS": "/bin/false", "LC_ALL": "C"}


@dataclass(frozen=True)
class FolderState:
    commit: str = ""
    branch: str = ""
    behind: int = 0     # new commits on the remote
    ahead: int = 0      # commits here that the remote does not have
    problem: str = ""


def folder_state(project: Path = PROJECT, run: Run = _run, fetch: bool = True) -> FolderState:
    """The folder's commit and branch, and (after asking its remote) how many new commits wait there."""
    def git(*arguments: str, timeout: int = 20):
        try: return run(["git", *arguments], timeout=timeout, cwd=project, env=_git_env())
        except (OSError, subprocess.TimeoutExpired): return None
    head, branch = git("rev-parse", "--short", "HEAD"), git("rev-parse", "--abbrev-ref", "HEAD")
    if head is None or head.returncode != 0: return FolderState(problem="git is not available, so the project folder cannot be checked.")
    state = FolderState(head.stdout.strip(), branch.stdout.strip() if branch and branch.returncode == 0 else "")
    if not fetch: return state
    fetched = git("fetch", "--quiet", timeout=40)
    if fetched is None or fetched.returncode != 0: return FolderState(state.commit, state.branch, problem="The project's repository could not be reached. Check the internet connection and that this computer may read it.")
    counts = git("rev-list", "--left-right", "--count", "HEAD...@{upstream}")
    if counts is None or counts.returncode != 0 or not re.fullmatch(r"\d+\s+\d+", counts.stdout.strip()):
        return FolderState(state.commit, state.branch, problem="This branch does not follow one on the repository, so there is nothing to bring in.")
    ahead, behind = (int(number) for number in counts.stdout.split())
    return FolderState(state.commit, state.branch, behind, ahead)


def pull(project: Path = PROJECT, run: Run = _run) -> tuple[bool, str]:
    """Bring in the remote's new commits, only as a fast-forward. (done, what happened, in a sentence)."""
    try: answer = run(["git", "pull", "--ff-only", "--quiet"], timeout=90, cwd=project, env=_git_env())
    except (OSError, subprocess.TimeoutExpired): return False, "git took too long or is not available. Nothing was changed."
    if answer.returncode == 0: return True, "The new changes are in the project folder."
    text = (answer.stderr or "") + (answer.stdout or "")
    if "would be overwritten" in text: return False, "Files changed by hand in the project folder would be overwritten, so nothing was brought in."
    if "Not possible to fast-forward" in text or "diverge" in text: return False, "The project folder has its own commits that the repository does not, so nothing was brought in. Combine them by hand."
    return False, "The changes could not be brought in. Nothing was changed."
