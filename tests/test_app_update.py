import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from px_center import app_update as U
from px_center.exact_change import exact


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


PACKAGE = b"not really a package, but bytes with a known fingerprint"


def release_json(tag="v0.6.0", digest=None, url=None, size=None, name="px-center.rpm", **extra):
    return json.dumps({"tag_name": tag, "draft": False, "prerelease": False, **extra, "assets": [
        {"name": "px-center-0.6.0-1.fc45.noarch.rpm", "digest": "sha256:" + "0" * 64, "size": 1, "browser_download_url": "https://github.com/x/y"},
        {"name": name, "digest": digest or "sha256:" + hashlib.sha256(PACKAGE).hexdigest(), "size": len(PACKAGE) if size is None else size,
         "browser_download_url": url or "https://github.com/pixilsoftware/PX-CENTER/releases/download/v0.6.0/px-center.rpm"}]}).encode()


class Versions(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(U.parse_version("v0.5.0"), (0, 5, 0)); self.assertEqual(U.parse_version("1.2"), (1, 2))
        for text in ("", "latest", "0.5.0-rc1", "v", "1.2.3.4.5"): self.assertIsNone(U.parse_version(text))

    def test_only_a_later_version_is_newer(self):
        self.assertTrue(U.is_newer("0.6.0", "0.5.0")); self.assertTrue(U.is_newer("0.5.1", "0.5")); self.assertTrue(U.is_newer("0.10.0", "0.9.9"))
        self.assertFalse(U.is_newer("0.5.0", "0.5.0")); self.assertFalse(U.is_newer("0.5", "0.5.0")); self.assertFalse(U.is_newer("0.4.9", "0.5.0"))
        self.assertFalse(U.is_newer("nonsense", "0.5.0")); self.assertFalse(U.is_newer("0.6.0", "dev"))

    def test_project_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(U.from_project_folder(Path(folder)))
            (Path(folder) / ".git").mkdir(); self.assertTrue(U.from_project_folder(Path(folder)))


class Releases(unittest.TestCase):
    def test_reads_the_newest_release(self):
        asked = []
        release = U.latest_release(lambda url, limit: asked.append(url) or release_json())
        self.assertEqual(asked, [U.LATEST]); self.assertEqual(release.version, "0.6.0")
        self.assertEqual(release.sha256, hashlib.sha256(PACKAGE).hexdigest()); self.assertTrue(release.url.endswith("/px-center.rpm"))

    def test_refuses_what_it_cannot_trust(self):
        cases = {"no fingerprint": release_json(digest="md5:abc"), "elsewhere": release_json(url="https://example.com/px-center.rpm"),
                 "too large": release_json(size=U.MAX_PACKAGE + 1), "no package": release_json(name="other.rpm"),
                 "test build": release_json(tag="nightly"), "pre-release": release_json(prerelease=True), "not json": b"<html>"}
        for why, answer in cases.items():
            with self.subTest(why): self.assertIsInstance(U.latest_release(lambda url, limit, answer=answer: answer), str)
        def offline(url, limit): raise OSError("no network")
        self.assertIn("could not be reached", U.latest_release(offline))


class Download(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()); self.addCleanup(lambda: [p.unlink() for p in self.folder.iterdir()] and None)
        self.release = U.latest_release(lambda url, limit: release_json())

    def test_keeps_a_package_that_matches(self):
        path = U.download(self.release, self.folder, lambda url, limit: PACKAGE, lambda args, **kw: done("px-center 0.6.0"))
        self.assertEqual(path, self.folder / "px-center-0.6.0.noarch.rpm"); self.assertEqual(path.read_bytes(), PACKAGE)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_different_file_is_not_kept(self):
        self.assertIn("not the one GitHub lists", U.download(self.release, self.folder, lambda url, limit: PACKAGE + b"x", lambda args, **kw: done("px-center 0.6.0")))
        self.assertIn("not the PX-CENTER package", U.download(self.release, self.folder, lambda url, limit: PACKAGE, lambda args, **kw: done("evil 0.6.0")))
        self.assertIn("not the PX-CENTER package", U.download(self.release, self.folder, lambda url, limit: PACKAGE, lambda args, **kw: done("px-center 0.5.0")))
        self.assertEqual(list(self.folder.iterdir()), [])


UPGRADE = """Updating and loading repositories:
Repositories loaded.
Package                Arch    Version          Repository      Size
Upgrading:
 px-center             noarch  0:0.6.0-1.fc45   @commandline  4.2 MiB
   replacing px-center noarch  0.5.0-1.fc45     @System       4.1 MiB

Transaction Summary:
 Upgrading:          1 package
 Replacing:          1 package

After this operation, 100 KiB extra will be used (install 4.2 MiB, remove 4.1 MiB).
Operation aborted by the user.
"""


class Preview(unittest.TestCase):
    path = Path("/home/someone/.cache/px-center/update/px-center-0.6.0.noarch.rpm")

    def test_shows_the_upgrade_and_holds_the_change_to_it(self):
        asked = []
        preview = U.update_preview(self.path, lambda args, **kw: asked.append(args) or done(UPGRADE, 1))
        self.assertEqual(asked, [["dnf5", "install", "--refresh", "--assumeno", str(self.path)]])
        self.assertEqual(preview.problem, ""); self.assertEqual(preview.lines, ("Update px-center 0.6.0-1.fc45",))
        self.assertIn(("upgrade", "px-center"), preview.plan)
        step = U.update_step(self.path, "a" * 64, preview.plan)
        from px_center.verified_install import HELPER
        from px_center.exact_change import GUARD
        self.assertEqual(step.command[:4], ("pkexec", "/usr/bin/python3", "-I", "-c")); self.assertEqual(step.command[4], HELPER)
        self.assertIn(GUARD, step.command); self.assertEqual(step.command[-4:], ("dnf5", "install", "--assumeyes", "@FILES@"))
        self.assertIn('"sha256": "' + "a" * 64, step.command[5])

    def test_refuses_a_change_that_takes_something_away(self):
        text = UPGRADE.replace("Transaction Summary", "Removing:\n other  x86_64  1.0-1  @System  1 MiB\n\nTransaction Summary")
        self.assertIn("remove or roll back other", U.update_preview(self.path, lambda args, **kw: done(text, 1)).problem)
        self.assertIn("already installed", U.update_preview(self.path, lambda args, **kw: done("Package px-center-0.6.0 is already installed.", 0)).problem)
        self.assertIn("could not be read", U.update_preview(self.path, lambda args, **kw: done("Nothing to do.", 0)).problem)

    def test_the_step_takes_only_a_downloaded_package(self):
        for path in (Path("relative/px-center-0.6.0.noarch.rpm"), Path("/tmp/evil.rpm"), Path("/tmp/px-center-0.6.0.noarch.rpm; rm -rf ~")):
            with self.subTest(path=str(path)), self.assertRaises(ValueError): U.update_step(path, "a" * 64, (("upgrade", "px-center"),))
        good = Path("/home/someone/.cache/px-center/update/px-center-0.6.0.noarch.rpm")
        with self.assertRaises(ValueError): U.update_step(good, "", (("upgrade", "px-center"),))     # no fingerprint
        with self.assertRaises(ValueError): U.update_step(good, "a" * 64, ())                         # nothing shown


class ProjectFolder(unittest.TestCase):
    def fake(self, answers):
        calls = []
        def run(args, **kw):
            calls.append((args, kw)); return answers.get(args[1], done())
        return run, calls

    def test_counts_new_commits_without_ever_asking_for_a_password(self):
        run, calls = self.fake({"rev-parse": done("abc1234\n"), "rev-list": done("2\t5\n")})
        state = U.folder_state(Path("/p"), run)
        self.assertEqual((state.commit, state.ahead, state.behind, state.problem), ("abc1234", 2, 5, ""))
        for _args, kw in calls: self.assertEqual(kw["env"]["GIT_TERMINAL_PROMPT"], "0"); self.assertEqual(kw["cwd"], Path("/p"))
        self.assertIn(["git", "fetch", "--quiet"], [args for args, _kw in calls])

    def test_without_asking_the_remote_and_when_it_cannot_be_reached(self):
        run, calls = self.fake({"rev-parse": done("abc1234\n")})
        self.assertEqual(U.folder_state(Path("/p"), run, fetch=False).commit, "abc1234")
        self.assertNotIn("fetch", [args[1] for args, _kw in calls])
        run, _calls = self.fake({"rev-parse": done("abc1234\n"), "fetch": done(code=128, stderr="Authentication failed")})
        self.assertIn("could not be reached", U.folder_state(Path("/p"), run).problem)

    def test_pull_is_only_a_fast_forward(self):
        run, calls = self.fake({})
        self.assertEqual(U.pull(Path("/p"), run)[0], True); self.assertEqual(calls[0][0], ["git", "pull", "--ff-only", "--quiet"])
        run, _calls = self.fake({"pull": done(code=1, stderr="error: Your local changes to the following files would be overwritten by merge")})
        self.assertIn("changed by hand", U.pull(Path("/p"), run)[1])
        run, _calls = self.fake({"pull": done(code=128, stderr="fatal: Not possible to fast-forward, aborting.")})
        self.assertIn("its own commits", U.pull(Path("/p"), run)[1])


if __name__ == "__main__":
    unittest.main()
