"""Finding software to install, and installing it after showing what that would do (GTK-free).

Three things are searched, all from sources already set up on this computer:
  * Flatpak apps, from the remotes that are set up (such as Flathub);
  * Fedora's apps, from the app catalogue Fedora ships (the one the Software app uses), so only real apps are listed;
  * one Fedora package, when exactly its name was typed (for tools without a window, such as "git").
A result is shown only when every word that was typed is in its name or its one-line description: the search tools'
own looser matching (hidden keywords, parts of longer words) is not passed on. Nothing is installed from anywhere
else, so everything keeps the signature checks of its source. Before an install, a preview answered "no" lists every
package that would come with it; an install that would remove or roll back something is refused.
"""
from __future__ import annotations

from dataclasses import dataclass
import gzip
import os
from pathlib import Path
import re
import subprocess
from typing import Callable
import xml.etree.ElementTree as ElementTree

from px_center import outside_changes
from px_center.update_installer import SAFE_NAME, Step, parse_transaction

QUERY = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,60}")      # what may be searched for: never an option, never shell syntax
REMOTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}")
RESULTS = 30                                                     # results shown; a search for one common word would otherwise list hundreds
MAX_WITH_IT = 80                                                 # more packages than this coming along is not reviewed in a dialog
CATALOGUES = (Path("/usr/share/swcatalog/xml"), Path("/var/cache/swcatalog/xml"), Path("/usr/share/app-info/xmls"), Path("/var/cache/app-info/xmls"))
# Flatpak ids that are parts of other apps (plug-ins, themes, building blocks), not apps to open.
FLATPAK_PARTS = (".plugin.", ".plugins.", ".extension.", ".bundledextension.", ".sdk.", ".platform.", ".baseapp.", ".locale.", ".debug.", ".sources.", ".docs.",
                 ".codecs.", ".addon.", ".addons.", ".gl.", ".compat.", ".gtk3theme.", ".kstyle.", ".platformtheme.", ".manual.", ".help.")
PRERELEASE = re.compile(r"\b(unstable|beta|dev|nightly|canary|snapshot|preview|testing)\b|\.(Devel|Dev|Beta|Nightly|Canary)$", re.IGNORECASE)
# Well-known programs that are not made for Linux, and what does similar work here. (words that mean it, its name, the apps to offer)
NOT_FOR_LINUX = (
    (("photoshop",), "Adobe Photoshop", ("GIMP", "Krita")),
    (("illustrator",), "Adobe Illustrator", ("Inkscape",)),
    (("coreldraw", "corel draw"), "CorelDRAW", ("Inkscape",)),
    (("premiere",), "Adobe Premiere", ("Kdenlive", "Shotcut")),
    (("final cut",), "Final Cut Pro", ("Kdenlive", "Shotcut")),
    (("after effects",), "Adobe After Effects", ("Natron", "Blender")),
    (("lightroom",), "Adobe Lightroom", ("darktable", "RawTherapee")),
    (("indesign",), "Adobe InDesign", ("Scribus",)),
    (("microsoft office", "ms office", "msoffice", "office 365", "microsoft word", "ms word", "microsoft excel", "ms excel", "powerpoint"), "Microsoft Office", ("LibreOffice", "ONLYOFFICE")),
    (("outlook",), "Microsoft Outlook", ("Thunderbird",)),
    (("notepad++", "notepad plus"), "Notepad++", ("Kate",)),
    (("winrar", "winzip"), "WinRAR and WinZip", ("PeaZip",)),
    (("itunes",), "iTunes", ("Rhythmbox",)),
    (("autocad",), "AutoCAD", ("FreeCAD", "LibreCAD")),
)

Run = Callable[[list[str]], subprocess.CompletedProcess]


def _run(arguments: list[str], timeout: int = 90) -> subprocess.CompletedProcess:
    outside_changes.hold_back(list(arguments))   # not started if it would only wait behind another program
    return subprocess.run(arguments, text=True, capture_output=True, timeout=timeout, check=False, env={**os.environ, "LC_ALL": "C.UTF-8"})


def _safe(run: Run, arguments: list[str]) -> subprocess.CompletedProcess | None:
    try: return run(arguments)
    except (OSError, subprocess.TimeoutExpired): return None


@dataclass(frozen=True)
class Candidate:
    kind: str            # "flatpak" or "rpm"
    id: str              # the Flatpak app id, or the package name
    name: str            # what to call it
    summary: str
    version: str = ""
    remote: str = ""     # Flatpak only: the remote it comes from
    scope: str = ""      # Flatpak only: "system" (for everyone on this computer) or "user"
    installed: bool = False
    app: bool = True     # False: a Fedora package that is not in the app catalogue (a tool or a part)
    subject: str = ""    # the subjects its maker filed it under (keywords and categories), for searches by what an app does

    @property
    def source(self) -> str:
        if self.kind == "flatpak": return f"Flatpak app from {self.remote.capitalize() if self.remote.islower() else self.remote}"
        return "App from Fedora's own packages" if self.app else "Fedora package: a tool or part, usually without a window of its own"


@dataclass(frozen=True)
class SearchResult:
    candidates: tuple[Candidate, ...] = ()
    note: str = ""       # what could not be searched, or that nothing matched


@dataclass(frozen=True)
class InstallPreview:
    lines: tuple[str, ...] = ()     # what installing would do, one line each
    size: str = ""                  # how much is downloaded, in the source's own words
    problem: str = ""               # why it is not offered; nothing is installed then
    warning: str = ""               # something else the install would cancel
    plan: tuple[tuple[str, str], ...] = ()   # what dnf said it would do, which the install is held to (exact_change); () for Flatpak


# ---- what counts as a match ------------------------------------------------------------------------------
def words_of(text: str) -> list[str]:
    """The words of a name or description, lower case; CamelCase and dotted ids are also split into their parts."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [word for word in re.split(r"[^a-z0-9+]+", spaced.lower()) if word] + [word for word in re.split(r"[^a-z0-9+]+", text.lower()) if word]


KEYWORD = 4   # found through a keyword its maker gave it that is exactly a typed word ("WhatsApp" on an app whose name and description never say it)
SUBJECT = 5   # the fit of a result found only loosely through the subjects it is filed under; shown only when nothing fits better
KEYWORDS_END = "\x1f"   # in a subject string: the maker's keywords come before this mark, the broad categories after it


def relevance(query: str, name: str, summary: str, identifier: str = "", subject: str = "") -> int | None:
    """How well a result fits what was typed, lower is better, or None when it does not fit at all.
    Every typed word must begin a word of the name or the one-line description. subject holds the subjects the app's
    own maker filed it under ("photo editor" for an image app): a fit found only there is the weakest, SUBJECT."""
    wanted = [word for word in re.split(r"[^a-z0-9+]+", query.lower()) if word]
    if not wanted: return None
    in_name = words_of(name) + words_of(identifier.rsplit(".", 1)[-1]); in_summary = words_of(summary)
    if not all(any(word.startswith(part) for word in in_name + in_summary) for part in wanted):
        keywords = words_of(subject.partition(KEYWORDS_END)[0]) if KEYWORDS_END in subject else []
        # A typed word that is exactly one of the maker's own keywords is a real fit (the name it is known for); a broad category never is.
        if keywords and all(part in keywords or any(word.startswith(part) for word in in_name + in_summary) for part in wanted): return KEYWORD
        filed = words_of(subject.replace(KEYWORDS_END, " "))
        return SUBJECT if filed and all(any(word.startswith(part) for word in in_name + in_summary + filed) for part in wanted) else None
    plain = " ".join(query.lower().split())
    if plain == name.lower(): return 0                                                                    # exactly its name
    if name.lower().startswith(plain) or plain in (identifier.lower(), identifier.lower().rsplit(".", 1)[-1]): return 1   # its name starts with it
    if all(any(word.startswith(part) for word in in_name) for part in wanted): return 2                  # every word is in its name
    return 3                                                                                              # found through its description


def rank(candidates: list[Candidate], query: str) -> list[Candidate]:
    """What the person most likely meant first: a closer name, finished versions before test versions, apps before packages."""
    def order(item: Candidate) -> tuple:
        fit = relevance(query, item.name, item.summary, item.id, item.subject)
        return (9 if fit is None else fit, bool(PRERELEASE.search(item.name) or PRERELEASE.search(item.id)), not item.app, item.kind != "flatpak", item.name.lower())
    return sorted(candidates, key=order)


# ---- the three sources -----------------------------------------------------------------------------------
def flatpak_remotes(run: Run = _run) -> dict[str, str]:
    """Remote name -> where it is set up. A remote set up for the whole computer is preferred, as the Software app does."""
    result = _safe(run, ["flatpak", "remotes", "--columns=name,options"])
    remotes: dict[str, str] = {}
    for line in (result.stdout if result and result.returncode == 0 else "").splitlines():
        name, _tab, options = line.partition("\t")
        name = name.strip()
        if not REMOTE.fullmatch(name): continue
        scope = "user" if "user" in options.split(",") else "system"
        if remotes.get(name) != "system": remotes[name] = scope
    return remotes


def search_flatpak(query: str, run: Run = _run, remotes: dict[str, str] | None = None, installed: frozenset[str] = frozenset()) -> list[Candidate]:
    remotes = flatpak_remotes(run) if remotes is None else remotes
    if not remotes: return []
    result = _safe(run, ["flatpak", "search", "--columns=application,name,description,version,remotes", query])
    found: dict[str, Candidate] = {}
    for line in (result.stdout if result and result.returncode == 0 else "").splitlines():
        fields = [field.strip() for field in line.split("\t")]
        if len(fields) < 5 or not SAFE_NAME.fullmatch(fields[0]) or any(part in f".{fields[0].lower()}." for part in FLATPAK_PARTS): continue
        if relevance(query, fields[1] or fields[0], fields[2], fields[0]) is None: continue   # Flatpak's own matching is looser; only real matches are shown
        offered = [remote for remote in fields[4].split(",") if remote in remotes]
        if not offered: continue
        remote = "flathub" if "flathub" in offered else offered[0]   # the same app from two remotes is listed once
        key = fields[0].lower()
        if key not in found or remote == "flathub":
            found[key] = Candidate("flatpak", fields[0], fields[1] or fields[0], fields[2], fields[3], remote, remotes[remote], fields[0] in installed)
    return list(found.values())


_components: dict[str, tuple[int, tuple]] = {}   # catalogue file -> (when it last changed, what was read from it)


def components(path: Path) -> tuple[tuple[str, str, str, str, str, str], ...]:
    """(app id, package, Flatpak ref, name, one-line description, subjects) of every app in one catalogue file.
    Read once and kept; read again only when the file changes. An unreadable file gives nothing."""
    try: changed = path.stat().st_mtime_ns
    except OSError: return ()
    kept = _components.get(str(path))
    if kept is not None and kept[0] == changed: return kept[1]
    found = []
    try:
        stream = gzip.open(path, "rb") if path.name.endswith(".gz") else open(path, "rb")
        with stream:
            for _event, element in ElementTree.iterparse(stream, events=("end",)):
                if element.tag != "component": continue
                if element.get("type") in ("desktop", "desktop-application"):
                    plain = lambda tag: next((item.text or "" for item in element.findall(tag) if not item.attrib), "").strip()   # the untranslated text
                    reference = next((item.text or "" for item in element.findall("bundle") if item.get("type") == "flatpak"), "").strip()
                    subject = (" ".join((item.text or "") for item in element.findall("keywords/keyword") if not item.attrib) + KEYWORDS_END
                               + " ".join((item.text or "") for item in element.findall("categories/category") if not item.attrib))
                    name = plain("name")
                    if name: found.append(((element.findtext("id") or "").strip().removesuffix(".desktop"), (element.findtext("pkgname") or "").strip(), reference, name, plain("summary"), subject))
                element.clear()   # these files are large: keep only what was taken from them
    except (OSError, ElementTree.ParseError, EOFError):
        found = []   # an unreadable catalogue gives nothing rather than half a list
    _components[str(path)] = (changed, tuple(found))
    return _components[str(path)][1]


def fedora_apps(folders: tuple[Path, ...] = CATALOGUES) -> tuple[tuple[str, str, str, str], ...]:
    """(package, name, one-line description, subjects) of every app in the catalogues Fedora and the other software
    sources installed on this computer. Without a catalogue (another distribution) it is empty."""
    apps: dict[str, tuple[str, str, str, str]] = {}
    for folder in folders:
        try: files = sorted(path for path in folder.iterdir() if path.name.endswith((".xml", ".xml.gz")))
        except OSError: continue
        for path in files:
            for _identifier, package, _reference, name, summary, subject in components(path):
                if SAFE_NAME.fullmatch(package): apps.setdefault(package, (package, name, summary, subject))
    return tuple(apps.values())


def flatpak_catalogue_file(remote: str, bases: tuple[Path, ...] | None = None) -> Path | None:
    """The app catalogue Flatpak keeps for one remote, where it has downloaded one."""
    bases = bases if bases is not None else (Path("/var/lib/flatpak"), Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "flatpak")
    for base in bases:
        folder = base / "appstream" / remote / os.uname().machine
        for path in (folder / "active" / "appstream.xml.gz", folder / "appstream.xml.gz", folder / "active" / "appstream.xml", folder / "appstream.xml"):
            if path.is_file(): return path
    return None


def flatpak_apps(remotes: dict[str, str], bases: tuple[Path, ...] | None = None) -> tuple[tuple[str, str, str, str, str], ...]:
    """(app id, name, one-line description, subjects, remote) of every app in the catalogues Flatpak keeps for the
    remotes that are set up. A remote without a downloaded catalogue gives nothing here; the flatpak tool is asked for it."""
    apps: dict[str, tuple[str, str, str, str, str]] = {}
    for remote in sorted(remotes, key=lambda name: name != "flathub"):   # the same app from two remotes: Flathub's entry is kept
        path = flatpak_catalogue_file(remote, bases)
        for identifier, _package, reference, app_name, summary, subject in components(path) if path else ():
            app_id = reference.split("/")[1] if reference.startswith("app/") and reference.count("/") >= 3 else identifier
            if SAFE_NAME.fullmatch(app_id) and not any(part in f".{app_id.lower()}." for part in FLATPAK_PARTS): apps.setdefault(app_id.lower(), (app_id, app_name, summary, subject, remote))
    return tuple(apps.values())


def search_fedora_apps(query: str, installed: frozenset[str] = frozenset(), apps: tuple[tuple[str, str, str, str], ...] | None = None) -> list[Candidate]:
    """Fedora's own apps that fit, from the app catalogue: real apps only, with the names people know them by."""
    return [Candidate("rpm", package, name, summary, installed=package in installed, subject=subject)
            for package, name, summary, subject in (fedora_apps() if apps is None else apps) if relevance(query, name, summary, package, subject) is not None]


def search_flatpak_catalogue(query: str, remotes: dict[str, str], installed: frozenset[str] = frozenset(), apps=None) -> list[Candidate]:
    """Flatpak apps that fit, from the catalogues of the remotes that are set up."""
    return [Candidate("flatpak", app_id, name, summary, remote=remote, scope=remotes[remote], installed=app_id in installed, subject=subject)
            for app_id, name, summary, subject, remote in (flatpak_apps(remotes) if apps is None else apps)
            if remote in remotes and relevance(query, name, summary, app_id, subject) is not None]


def exact_package(query: str, run: Run = _run, installed: frozenset[str] = frozenset()) -> Candidate | None:
    """The Fedora package with exactly this name, for tools that are not apps with a window (for example "git").
    The list already on this computer is used; when there is none yet, Fedora's servers are asked once."""
    if not SAFE_NAME.fullmatch(query): return None
    result = _safe(run, ["dnf5", "-q", "--cacheonly", "search", query])
    if result is None or result.returncode != 0: result = _safe(run, ["dnf5", "-q", "search", query])
    for line in (result.stdout if result and result.returncode == 0 else "").splitlines():
        if not line.startswith(" ") or "\t" not in line: continue
        package, _tab, summary = line.strip().partition("\t")
        name, _dot, architecture = package.rpartition(".")
        if name.lower() == query.lower() and architecture != "i686" and SAFE_NAME.fullmatch(name):
            return Candidate("rpm", name, name, summary.strip(), installed=name in installed, app=False)
    return None


INSTALL_RECORDS = (Path("/usr/lib/sysimage/rpm/rpmdb.sqlite"), Path("/var/lib/rpm/rpmdb.sqlite"), Path("/var/lib/flatpak/app"))
_installed: tuple[tuple, tuple[frozenset[str], frozenset[str]]] | None = None


def installed_names(run: Run = _run, records: tuple[Path, ...] | None = None) -> tuple[frozenset[str], frozenset[str]]:
    """(installed package names, installed Flatpak app ids), to mark what is already there. Listing every package takes
    over a second, so the answer is kept until the system's own records of what is installed change."""
    global _installed
    records = (*INSTALL_RECORDS, Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "flatpak" / "app") if records is None else records
    stamp = []
    for path in records:
        try: stamp.append(path.stat().st_mtime_ns)
        except OSError: stamp.append(None)
    if run is _run and any(stamp) and _installed is not None and _installed[0] == tuple(stamp): return _installed[1]
    packages = _safe(run, ["rpm", "-qa", "--qf", "%{NAME}\n"]); apps = _safe(run, ["flatpak", "list", "--columns=application"])
    def lines(result) -> frozenset[str]: return frozenset(line.strip() for line in (result.stdout if result and result.returncode == 0 else "").splitlines() if line.strip())
    names = lines(packages), lines(apps)
    if run is _run: _installed = (tuple(stamp), names)
    return names


def find_all(query: str, run: Run, packages: frozenset[str], apps: frozenset[str], remotes: dict[str, str], catalogue, flatpak_catalogue=None) -> list[Candidate]:
    """Everything that fits, best first: Flatpak apps, Fedora's apps, and the package with exactly this name if it is neither.
    Results found only through the subjects they are filed under are kept only when nothing fits by name or description."""
    from_catalogue = search_flatpak_catalogue(query, remotes, apps, flatpak_catalogue)
    known = {item.id.lower() for item in from_catalogue}
    # A remote whose catalogue has not been downloaded is searched through the flatpak tool instead; its looser matches are filtered the same way.
    covered = {entry[4] for entry in flatpak_catalogue} if flatpak_catalogue is not None else {remote for remote in remotes if flatpak_catalogue_file(remote)}
    through_tool = search_flatpak(query, run, {remote: scope for remote, scope in remotes.items() if remote not in covered}, apps) if set(remotes) - covered else []
    found = from_catalogue + [item for item in through_tool if item.id.lower() not in known] + search_fedora_apps(query, packages, catalogue)
    direct = [item for item in found if relevance(query, item.name, item.summary, item.id, item.subject) != SUBJECT]
    found = direct or found
    if " " not in query and not any(item.kind == "rpm" and item.id.lower() == query.lower() for item in found):
        package = exact_package(query, run, packages)
        if package is not None: found.append(package)
    return rank(one_of_each(found), query)


def one_of_each(candidates: list[Candidate]) -> list[Candidate]:
    """The same app offered both as a Flatpak app and as a Fedora app is listed once: the copy that is installed,
    or else the Flatpak app (the app maker's own complete build). Different apps that share a name are all kept."""
    chosen: dict[str, Candidate] = {}
    for item in candidates:
        other = chosen.get(item.name.lower())
        if other is None or other.kind == item.kind:
            if other is None: chosen[item.name.lower()] = item
            continue
        if item.installed and not other.installed or (item.kind == "flatpak" and not other.installed): chosen[item.name.lower()] = item
    kept = set(map(id, chosen.values()))
    twins = {item.name.lower() for item in candidates if id(item) not in kept and chosen[item.name.lower()].kind != item.kind}
    return [item for item in candidates if id(item) in kept or item.name.lower() not in twins]


def not_for_linux(query: str) -> tuple[str, tuple[str, ...]] | None:
    """(the program's name, apps that do similar work) when the search is for a well-known program that is not made for Linux."""
    wanted = f" {' '.join(query.lower().split())} "
    for words, name, similar in NOT_FOR_LINUX:
        if any(f" {word} " in wanted or (len(word) > 6 and word in wanted) for word in words): return name, similar
    return None


def search(query: str, run: Run = _run, catalogue=None, flatpak_catalogue=None) -> SearchResult:
    query = " ".join(query.split())
    if not QUERY.fullmatch(query): return SearchResult(note="Type a name or a word, using letters and numbers.")
    if len(query) < 2: return SearchResult(note="Type at least two letters.")
    packages, apps = installed_names(run)
    remotes = flatpak_remotes(run)
    known = not_for_linux(query)
    if known:   # a program that is not made for Linux: say so, and offer what does similar work instead of near-miss results
        name, similar = known
        offered = []
        for app in similar:
            best = [item for item in find_all(app, run, packages, apps, remotes, catalogue, flatpak_catalogue) if relevance(app, item.name, item.summary, item.id) in (0, 1) and item.app]
            if best: offered.append(best[0])
        if offered:
            return SearchResult(tuple(offered), f"{name} is not made for Linux. {'These do' if len(offered) > 1 else 'This does'} similar work and can be installed: "
                                f"{', '.join(item.name for item in offered)}.")
        return SearchResult((), f"{name} is not made for Linux, and the apps that do similar work ({', '.join(similar)}) were not found in the software sources that are turned on.")
    found = find_all(query, run, packages, apps, remotes, catalogue, flatpak_catalogue)
    if not found: return SearchResult(note=f"Nothing called “{query}” was found in the software sources that are turned on. Check the spelling, or try one word of its name.")
    by_subject = all(relevance(query, item.name, item.summary, item.id, item.subject) == SUBJECT for item in found)
    note = f"No app has “{query}” in its name or description. These are the apps their makers filed under it." if by_subject else ""
    if len(found) > RESULTS: note = (note + " " if note else "") + f"Showing {RESULTS} of {len(found)}; type more to narrow it down."
    return SearchResult(tuple(found[:RESULTS]), note)


# ---- installing ------------------------------------------------------------------------------------------
def rpm_install_preview(name: str, run: Run = _run) -> InstallPreview:
    """What 'dnf5 install' would do, answered "no" so nothing changes (no password needed)."""
    if not isinstance(name, str) or not SAFE_NAME.fullmatch(name): return InstallPreview(problem="This is not a package name that can be installed safely from here.")
    result = _safe(run, ["dnf5", "install", "--refresh", "--assumeno", name])   # the same fresh lists the administrator's check reads (exact_change)
    if result is None: return InstallPreview(problem="Fedora's package tool (dnf5) is not available or took too long, so this could not be checked. Nothing was changed.")
    text = (result.stdout or "") + (result.stderr or "")
    if "is already installed" in text and "Installing:" not in text: return InstallPreview(problem="It is already installed.")
    if "No match for argument" in text: return InstallPreview(problem="It is not offered by the software sources that are turned on.")
    if "Failed to resolve the transaction" in text or "Problem:" in text:
        return InstallPreview(problem="It cannot be installed right now: it conflicts with something that is installed. Nothing was changed.")
    rows = parse_transaction(text)
    lost = [package for action, package, _version in rows if action.startswith(("Removing", "Downgrading"))]
    if lost:
        return InstallPreview(problem=f"Installing it would remove or roll back {', '.join(dict.fromkeys(lost[:4]))}{' and more' if len(set(lost)) > 4 else ''}. "
                                      "PX-CENTER does not install software at the cost of what is already there.")
    coming = [(action, package, version) for action, package, version in rows if action.startswith(("Installing", "Upgrading", "Reinstalling"))]
    if not coming: return InstallPreview(problem="There is nothing to install.")
    # dnf's own counts must match the rows that were understood; if its table ever changes shape, refuse rather than under-report.
    counted = sum(int(number) for _action, number in re.findall(r"^\s*(Installing|Upgrading|Reinstalling):\s+(\d+)\s+package", text, re.M))
    if counted and counted != len(coming): return InstallPreview(problem="What installing it would do could not be read reliably, so nothing was changed.")
    if len(coming) > MAX_WITH_IT: return InstallPreview(problem=f"It would bring {len(coming)} packages with it, too many to review safely here. Nothing was changed.")
    chosen = [f"Install {package} {version}" for action, package, version in coming if action == "Installing"]
    others = [package for action, package, _version in coming if action != "Installing"]
    lines = chosen + ([f"Also {len(others)} other package{'s' if len(others) != 1 else ''} it needs: {', '.join(others[:8])}{' and more' if len(others) > 8 else ''}"] if others else [])
    size = re.search(r"Need to download ([\d.]+ \w+)", text); extra = re.search(r"([\d.]+ \w+) extra will be used", text)
    text_size = (f"{size.group(1)} to download" if size else "") + (f", {extra.group(1)} on the drive afterwards" if extra else "")
    warning = "A Fedora upgrade or update that is prepared and waiting for a restart would be cancelled by this." if "pending offline transaction" in text else ""
    from px_center.exact_change import plan_of
    return InstallPreview(tuple(lines), text_size.lstrip(", "), warning=warning, plan=plan_of(text))


def flatpak_install_preview(candidate: Candidate, run: Run = _run) -> InstallPreview:
    """What installing a Flatpak app means, from its remote's own description (asks the remote; changes nothing)."""
    if not SAFE_NAME.fullmatch(candidate.id) or not REMOTE.fullmatch(candidate.remote) or candidate.scope not in ("system", "user"):
        return InstallPreview(problem="This is not an app that can be installed safely from here.")
    result = _safe(run, ["flatpak", "remote-info", f"--{candidate.scope}", candidate.remote, candidate.id])
    if result is None: return InstallPreview(problem="Flatpak is not available or took too long, so this could not be checked. Nothing was changed.")
    text = result.stdout or ""
    if result.returncode != 0 or "Ref:" not in text:
        return InstallPreview(problem="Its details could not be read from the remote. Check the internet connection and try again. Nothing was changed.")
    def field(label: str) -> str:
        match = re.search(rf"^\s*{label}:\s*(.+)$", text, re.M); return match.group(1).strip() if match else ""
    lines = [f"Install {candidate.name}" + (f" {field('Version')}" if field("Version") else "")]
    if field("Runtime"): lines.append("Also the shared parts it runs on, if they are not installed yet (downloaded once, used by other apps too)")
    size = (f"{field('Download Size')} to download" if field("Download Size") else "") + (f", {field('Installed Size')} on the drive afterwards" if field("Installed Size") else "")
    return InstallPreview(tuple(lines), size.lstrip(", "))


def install_preview(candidate: Candidate, run: Run = _run) -> InstallPreview:
    return flatpak_install_preview(candidate, run) if candidate.kind == "flatpak" else rpm_install_preview(candidate.id, run)


def install_step(candidate: Candidate) -> Step:
    """The one command that installs it. Raises ValueError for anything that is not a plain name."""
    if not SAFE_NAME.fullmatch(candidate.id): raise ValueError("not a name that can be installed")
    if candidate.kind == "flatpak":
        if not REMOTE.fullmatch(candidate.remote) or candidate.scope not in ("system", "user"): raise ValueError("not a Flatpak source")
        return Step(f"Install {candidate.name}", ("flatpak", "install", f"--{candidate.scope}", "--noninteractive", "--assumeyes", candidate.remote, candidate.id), done="Installed.")
    if candidate.kind != "rpm": raise ValueError("unknown kind of software")
    return Step(f"Install {candidate.id}", ("pkexec", "dnf5", "install", "--assumeyes", candidate.id), done="Installed.")
