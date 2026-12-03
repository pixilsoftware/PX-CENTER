"""The app's own folders and files are readable only by the person, from the moment they exist.

`mkdir(mode=0o700, exist_ok=True)` does nothing to a folder that is already there (another part of the app may have made
it first, with the default 0755), and a file written then chmodded is readable by others for a moment, long enough for
another account to open it and keep reading. These helpers close both gaps: the folder is tightened every time, and a
file is created already private.
"""
from __future__ import annotations

import os
from pathlib import Path


def private_folder(path: Path) -> Path:
    """Make the folder (and its parents) and make sure only the person can enter it, even if it was already there."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try: path.chmod(0o700)
    except PermissionError: pass   # not ours (a shared folder someone else made): nothing to tighten here
    return path


def open_private(path: Path, mode: str = "w"):
    """A file opened for writing ("w", "wb") or appending ("a"), created with only the person able to read it. An existing
    file is tightened too. Links are not followed, so the file cannot be redirected somewhere else."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_APPEND if mode.startswith("a") else os.O_TRUNC)
    descriptor = os.open(path, flags, 0o600)
    try: os.fchmod(descriptor, 0o600)
    except OSError: os.close(descriptor); raise
    return os.fdopen(descriptor, mode) if "b" in mode else os.fdopen(descriptor, mode, encoding="utf-8")


def write_private(path: Path, text: str) -> None:
    """Replace the file's contents in one step (a reader sees the old or the new, never half), private from the start."""
    private_folder(path.parent)
    temporary = path.with_name(path.name + ".tmp")
    with open_private(temporary) as handle: handle.write(text)
    os.replace(temporary, path)
