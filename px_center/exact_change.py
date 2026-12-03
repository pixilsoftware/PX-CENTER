"""Run a package change only while it is still exactly what the person agreed to.

The confirmation window shows what dnf said it would do, asked as the person ("--assumeno", no password). The change
itself runs later, as the administrator, and dnf works it out again: the software sources may have changed in between,
or something else installed or removed packages, so it could do more than was shown (remove one more package, bring
another in). "Try Again" after a failure would run it again without asking at all.

So the administrator step does not run dnf straight away. It first asks dnf the same question, as the administrator,
and compares the answer with what was shown: the same packages, each with the same kind of change (installed,
upgraded, removed, downgraded). Any difference stops it before anything changes, and says what differs. When they
match, dnf runs with the package lists it has just used ("metadata_expire=never"), so it works out the same answer.
The check and the preview before it both refresh the software lists (except for a removal, which depends only on what
is installed): they read different copies, the person's and the administrator's, which could otherwise be hours apart
and disagree every time, so that checking again would never help.

dnf's own "replay" of a stored transaction was not used: it installs the stored packages without checking their
signatures (seen on Fedora 45 with dnf5 5.4), which the normal path does check.

Offline updates (installed during a restart) are not covered: they are prepared by dnf for the next start.
"""
from __future__ import annotations

import inspect
import json
from dataclasses import replace

from px_center.update_installer import Step, parse_transaction

CHANGED = 86   # the guard's exit code: what dnf would do now is not what was shown, and nothing was changed
SHOWN = "PX-CENTER: compare with what was shown"   # how the guard appears in the log, instead of its code
KINDS = {"Installing": "install", "Upgrading": "upgrade", "Removing": "remove", "Downgrading": "downgrade", "Reinstalling": "reinstall", "Replacing": "replace"}


def plan_of(text: str) -> tuple[tuple[str, str], ...]:
    """What dnf's table says it would do: (kind of change, package name), each once, in a fixed order. Versions are left
    out: a newer build of a package that was shown is the same change, and the person's cache and the administrator's
    may be a few hours apart."""
    return tuple(sorted({(KINDS.get(action.split()[0], action.split()[0].lower()), package) for action, package, _version in parse_transaction(text)}))


# The guard is a fixed program, run as the administrator by "python3 -I -c": the list that was shown and dnf's command
# are its arguments, never part of its text. It reads dnf's table with the same code the app uses.
GUARD = "\n".join((
    "import json, os, re, subprocess, sys",
    inspect.getsource(parse_transaction),
    f"KINDS = {KINDS!r}",
    "shown = sorted(tuple(row) for row in json.loads(sys.argv[1])); command = sys.argv[3:]",
    "print('PX-CENTER: checking that this still does what was shown…', flush=True)",
    # The person's preview and this check read different copies of the software lists (theirs and the administrator's),
    # so both ask the servers first, except for a removal, which depends only on what is installed.
    "check = [command[0]] + ([] if command[1:2] == ['remove'] else ['--refresh']) + [('--assumeno' if word == '--assumeyes' else word) for word in command[1:]]",
    "answer = subprocess.run(check, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True).stdout",
    "now = sorted({(KINDS.get(a.split()[0], a.split()[0].lower()), p) for a, p, _v in parse_transaction(answer)})",
    "if not now or now != shown:",
    "    print('PX-CENTER: what this would change now is not what was shown, so nothing was changed.')",
    "    for kind, name in now:",
    "        if (kind, name) not in shown: print(f'  now it would also {kind} {name}')",
    "    for kind, name in shown:",
    "        if (kind, name) not in now: print(f'  it would no longer {kind} {name}')",
    "    if not now: print(answer[-1500:])",
    f"    sys.exit({CHANGED})",
    "sys.stdout.flush()",
    "os.execvp(command[0], [command[0], '--setopt=metadata_expire=never'] + command[1:])",
))


def exact(step: Step, plan: tuple[tuple[str, str], ...]) -> Step:
    """The same administrator dnf step, run only if dnf would still do exactly ``plan``. Raises ValueError for a step
    that is not one, or for an empty plan (there is nothing to hold it to)."""
    if step.command[:2] != ("pkexec", "dnf5") or "--assumeyes" not in step.command: raise ValueError("not an administrator dnf step")
    if not plan: raise ValueError("nothing was shown to hold the change to")
    return replace(step, command=("pkexec", "/usr/bin/python3", "-I", "-c", GUARD, json.dumps([list(row) for row in plan]), "--", *step.command[1:]))


def shown_command(command: tuple[str, ...] | list[str]) -> str:
    """The command as the log and the progress card show it: the guard by name, not its program text."""
    from px_center.verified_install import HELPER
    names = {GUARD: f"'{SHOWN}'", HELPER: "'PX-CENTER: check the downloaded files'"}
    return " ".join(names.get(word, word) for word in command)
