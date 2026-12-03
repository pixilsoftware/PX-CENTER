"""Installing package files that came from the internet, so that what is installed is exactly what was checked.

A file downloaded into the person's own folder can be changed by any program they run, between the moment it is
checked and the moment the administrator installs it. So the check happens again inside the administrator step, on a
copy the person cannot touch:

1. Each file is copied (links refused) into a new folder only the administrator can open.
2. The copy is checked: its fingerprint (sha256) when one is known, and its signature against a key file that came with
   Fedora when one is given (RPM Fusion's keys are shipped by Fedora's own signed package distribution-gpg-keys). The
   signature is checked against that key alone, in a keyring of its own, so no other key on the computer counts.
3. Its package name must be the expected one.
4. Only then are the keys added to the computer's keyring (so later updates from that source are checked against them)
   and the copies installed, through the exact-change check when a plan was shown.

The helper is a fixed program run by "python3 -I -c"; everything about the files comes in as its arguments.
"""
from __future__ import annotations

import json
from pathlib import Path

from px_center.update_installer import Step

REFUSED = 87   # the helper's exit code: a file is not what it should be, and nothing was installed

HELPER = r'''
import hashlib, json, os, shutil, subprocess, sys, tempfile
spec = json.loads(sys.argv[1]); command = sys.argv[3:]
def stop(why):
    print("PX-CENTER: " + why + " Nothing was installed.", flush=True); sys.exit(87)
folder = tempfile.mkdtemp(prefix="px-center-verified-", dir="/var/tmp")   # 0700, owned by whoever runs this (the administrator)
try:
    copies = []
    for item in spec["files"]:
        try: source = os.open(item["path"], os.O_RDONLY | os.O_NOFOLLOW)
        except OSError: stop("A downloaded file could not be opened, or it is a link.")
        target = os.path.join(folder, os.path.basename(item["path"]))
        with os.fdopen(source, "rb") as reading, open(target, "wb") as writing: shutil.copyfileobj(reading, writing)
        with open(target, "rb") as copied: digest = hashlib.sha256(copied.read()).hexdigest()
        if item.get("sha256") and digest != item["sha256"]: stop("A downloaded file changed after it was checked.")
        if item.get("key"):
            keyring = tempfile.mkdtemp(dir=folder)
            if subprocess.run(["/usr/bin/rpmkeys", "--dbpath", keyring, "--import", item["key"]], capture_output=True).returncode != 0:
                stop("The signing key could not be read.")
            checked = subprocess.run(["/usr/bin/rpmkeys", "--dbpath", keyring, "--checksig", "--", target], capture_output=True, text=True)
            if checked.returncode != 0 or "signatures OK" not in checked.stdout: stop("A downloaded package is not signed by the key Fedora ships for it.")
        name = subprocess.run(["/usr/bin/rpm", "-qp", "--nosignature", "--qf", "%{NAME}", "--", target], capture_output=True, text=True)
        if name.returncode != 0 or name.stdout.strip() != item["name"]: stop("A downloaded file is not the package it should be.")
        copies.append(target)
    for key in spec.get("import", []):
        if subprocess.run(["/usr/bin/rpm", "--import", key]).returncode != 0: stop("A signing key could not be added.")
    print("PX-CENTER: the files are the ones that were checked.", flush=True)
    at = command.index("@FILES@")
    sys.exit(subprocess.run(command[:at] + copies + command[at + 1:]).returncode)
finally:
    shutil.rmtree(folder, ignore_errors=True)
'''


def verified_step(label: str, files: list[dict], install: tuple[str, ...], keys: tuple[str, ...] = (), done: str = "Installed.") -> Step:
    """An administrator step that installs ``files`` only as checked copies. Each file: {"path": absolute path, "name":
    package name, "sha256": optional, "key": optional key file}. ``install`` is the command, with "@FILES@" where the
    copies go (for example the exact-change guard around "dnf5 install --assumeyes @FILES@")."""
    if install.count("@FILES@") != 1: raise ValueError("the install command must say once where the files go")
    for item in files:
        if not Path(item["path"]).is_absolute() or not item.get("name"): raise ValueError("each file needs an absolute path and a package name")
        if not item.get("sha256") and not item.get("key"): raise ValueError("each file needs a fingerprint or a key to be checked against")
    spec = json.dumps({"files": files, "import": list(keys)})
    return Step(label, ("pkexec", "/usr/bin/python3", "-I", "-c", HELPER, spec, "--", *install), stop_on_failure=True, done=done)
