from pathlib import Path
import subprocess
import unittest

from px_center.maintenance import (SEP, protected_name, SoftwareSources, codec_steps, flathub_steps, journal_cleanup, kernel_cleanup, latest_release, parse_firmware,
                                          parse_repositories, parse_unused, plain_text, removal_preview, repository_step, rpmfusion_step, unneeded_cleanup)


def done(stdout="", code=0, stderr=""):
    return lambda args: subprocess.CompletedProcess(args, code, stdout, stderr)


class FirmwareTests(unittest.TestCase):
    def test_updates_and_notes(self):
        text = '{"Devices":[{"Name":"UEFI dbx","DeviceId":"362301da643102b9f38477387e2193e57abaa590","Version":"20100507","Flags":["updatable","needs-reboot"],' \
               '"Releases":[{"Version":"20260402","Summary":"Forbidden signatures","Size":24629,"Description":"<p>This updates the list.</p><ul><li>One</li></ul>"}]},' \
               '{"Name":"Webcam","DeviceId":"x","Releases":[]}]}'
        updates = parse_firmware(text)
        self.assertEqual(len(updates), 1)
        self.assertEqual((updates[0].name, updates[0].current, updates[0].available, updates[0].needs_reboot), ("UEFI dbx", "20100507", "20260402", True))
        self.assertEqual(plain_text("<p>A &amp; B</p><ul><li>One</li></ul>"), "A & B\n• One")
        self.assertEqual(parse_firmware("not json"), [])


class CleanupTests(unittest.TestCase):
    def kernel_rows(self, *rows):
        return done("\n".join(SEP.join(row) for row in rows))

    def test_kernels_keep_running_newest_and_one_fallback(self):
        rows = [("kernel-core", f"7.2.{n}-200.fc44.x86_64", "100") for n in (9, 10, 11, 13)] + [("kernel-modules", "7.2.9-200.fc44.x86_64", "200")]
        item = kernel_cleanup(self.kernel_rows(*rows), running="7.2.13-200.fc44.x86_64")
        self.assertEqual(item.items, ("7.2.10-200.fc44.x86_64", "7.2.9-200.fc44.x86_64"))  # 13 running and newest, 11 kept as the fallback
        self.assertEqual(item.packages, ("kernel-core-7.2.10-200.fc44.x86_64", "kernel-core-7.2.9-200.fc44.x86_64", "kernel-modules-7.2.9-200.fc44.x86_64"))
        self.assertEqual(item.size, 400)
        self.assertEqual(item.steps[0].command[:4], ("pkexec", "dnf5", "remove", "--assumeyes"))

    def test_kernel_cleanup_ignores_packages_that_only_look_like_kernels(self):
        rows = [("kernel-core", "7.2.9-200.fc44.x86_64", "1"), ("kernel-core", "7.2.13-200.fc44.x86_64", "1"), ("kernel-core", "7.2.12-200.fc44.x86_64", "1"),
                ("kernel-srpm-macros", "1.0-28.fc44.noarch", "1"), ("kernel-rpm-macros", "211-1.fc44.noarch", "1"), ("kernelshark", "2.3-1.fc44.x86_64", "1"),
                ("kernel-headers", "7.2.4-200.fc44.x86_64", "1"), ("kernel-tools", "7.2.13-200.fc44.x86_64", "1"), ("kernel-doc", "7.2.13-200.fc44.noarch", "1")]
        item = kernel_cleanup(self.kernel_rows(*rows), running="7.2.13-200.fc44.x86_64")
        self.assertEqual(item.items, ("7.2.9-200.fc44.x86_64",))
        self.assertTrue(all(package.startswith("kernel-core-") for package in item.packages))

    def test_versions_not_install_order_decide_the_newest_and_debug_kernels_are_protected(self):
        rows = [("kernel-core", "7.2.9-200.fc44.x86_64", "1"), ("kernel-core", "7.2.10-200.fc44.x86_64", "1"), ("kernel-core", "7.2.13-200.fc44.x86_64", "1"),
                ("kernel-debug-core", "7.2.9-200.fc44.x86_64", "1")]
        item = kernel_cleanup(self.kernel_rows(*rows), running="7.2.9-200.fc44.x86_64+debug")
        self.assertIsNone(item)  # 9 running (debug), 13 newest by version, 10 the fallback: nothing to remove
        self.assertIsNone(kernel_cleanup(self.kernel_rows(rows[2]), running="7.2.13-200.fc44.x86_64"))  # one kernel only

    def test_unneeded_journal_and_flatpak(self):
        item = unneeded_cleanup(done(f"atkmm{SEP}1000\nclevis{SEP}2000\n"))
        self.assertEqual((item.items, item.size, item.steps[0].command), (("atkmm", "clevis"), 3000, ("pkexec", "dnf5", "remove", "--assumeyes", "atkmm", "clevis")))
        self.assertEqual(item.packages, ("atkmm", "clevis"))  # the exact names are previewed again before they are removed
        journal = journal_cleanup(done("Archived and active journals take up 845.6M in the file system.\n"))
        self.assertTrue(journal.estimate); self.assertGreater(journal.size, 600 * 1024 ** 2)
        self.assertIsNone(journal_cleanup(done("Archived and active journals take up 100.0M in the file system.")))
        self.assertEqual(parse_unused("These runtimes in installation 'system' are not used:\n\n        ID                                Branch    Op\n 1. [-] org.gnome.Platform               46        r\n"), [("org.gnome.Platform", "46")])
        self.assertEqual(parse_unused(" 1.   org.gnome.Platform   46   r\n 2.   org.kde.Platform  6.6  r\n"), [("org.gnome.Platform", "46"), ("org.kde.Platform", "6.6")])


class SourcesTests(unittest.TestCase):
    def test_repositories_are_grouped_and_debug_ones_hidden(self):
        repos = parse_repositories('[{"id":"updates","name":"Fedora 44 - Updates","is_enabled":true},{"id":"google-chrome","name":"Chrome","is_enabled":true},'
                                   '{"id":"rpmfusion-free","name":"RPM Fusion","is_enabled":false},{"id":"fedora-debuginfo","name":"debug","is_enabled":false}]')
        self.assertEqual([(repo.id, repo.group) for repo in repos], [("updates", "Fedora"), ("rpmfusion-free", "RPM Fusion"), ("google-chrome", "Third party")])
        self.assertEqual(repository_step(repos[1], True).command, ("pkexec", "dnf5", "config-manager", "setopt", "rpmfusion-free.enabled=1"))

    def test_rpmfusion_flathub_and_codecs(self):
        from pathlib import Path
        from px_center.verified_install import HELPER
        files = {"free": Path("/home/sam/.cache/px-center/update/rpmfusion/rpmfusion-free-release-44.noarch.rpm"),
                 "nonfree": Path("/home/sam/.cache/px-center/update/rpmfusion/rpmfusion-nonfree-release-44.noarch.rpm")}
        step = rpmfusion_step(44, files, (("install", "rpmfusion-free-release"), ("install", "rpmfusion-nonfree-release")))
        self.assertEqual(step.command[4], HELPER); self.assertIn("RPM-GPG-KEY-rpmfusion-nonfree-fedora-44", step.command[5])
        self.assertIn("--setopt=localpkg_gpgcheck=1", step.command); self.assertNotIn("https://mirrors.rpmfusion.org", " ".join(step.command))   # never installed straight from the network
        self.assertEqual(flathub_steps(SoftwareSources(flathub_system=True, flathub_filtered=True))[0].command[:4], ("flatpak", "remote-modify", "--system", "--no-filter"))
        self.assertEqual(flathub_steps(SoftwareSources(flathub_system=True)), [])
        command = codec_steps(SoftwareSources(gpu_vendors=("amd", "intel")))[0].command
        self.assertEqual(command[:4], ("pkexec", "dnf5", "do", "--assumeyes"))  # one transaction, one password
        self.assertIn("intel-media-driver", command); self.assertIn("mesa-va-drivers-freeworld", command); self.assertIn("ffmpeg", command)
        self.assertIn("@multimedia", command); self.assertIn("pipewire-codec-aptx", command); self.assertNotIn("--type=group", command)  # dnf5 do rejects the --type=group form

    def test_latest_release(self):
        self.assertEqual(latest_release('[{"version":"44","variant":"Workstation"},{"version":"45","variant":"Workstation"},{"version":"46 Beta"}]'), 45)
        self.assertIsNone(latest_release("oops"))


class RemovalTests(unittest.TestCase):
    def test_preview_lists_dependents_and_respects_refusals(self):
        text = ("Package Arch Version Repository Size\nRemoving:\n gimp x86_64 2:3.0-1.fc44 updates 80 MiB\nRemoving dependent packages:\n gimp-help noarch 3.0-1 updates 10 MiB\n"
                "Removing unused dependencies:\n babl x86_64 0.1-1 updates 2 MiB\n\nTransaction Summary:\n Removing: 3 packages\n\nAfter this operation, 92 MiB will be freed (install 0 B, remove 92 MiB).\nOperation aborted by the user.\n")
        preview = removal_preview("gimp-3.0-1.fc44.x86_64", done(text))
        self.assertEqual(preview.packages, ("gimp-3.0-1.fc44.x86_64", "gimp-help", "babl"))
        meta = ("Removing:\n libreoffice-writer x86_64 1:26.2-1.fc44 updates 30 MiB\nRemoving dependent packages:\n libreoffice x86_64 1:26.2-1.fc44 updates 1 MiB\n"
                "\nTransaction Summary:\n Removing: 2 packages\n")
        self.assertEqual(removal_preview("libreoffice-writer", done(meta)).packages, ("libreoffice-writer", "libreoffice"))  # the metapackage is shown, not hidden
        self.assertEqual(preview.freed, "92 MiB")
        self.assertIn("refuses", removal_preview("glibc", done("", 1, " - conflicting requests\n - problem with installed package")).problem)

    def test_packages_the_computer_needs_are_never_removed(self):
        """dnf protects only a few packages; the app refuses the rest itself, chosen directly or dragged along."""
        direct = "Removing:\n dracut x86_64 107-1.fc44 fedora 1 MiB\n\nTransaction Summary:\n Removing: 1 packages\n"
        self.assertIn("does not remove it", removal_preview("dracut", done(direct)).problem)
        dragged = ("Removing:\n some-tool x86_64 1.0-1.fc44 fedora 1 MiB\nRemoving dependent packages:\n NetworkManager-wifi x86_64 1:1.52-1.fc44 fedora 1 MiB\n"
                   "\nTransaction Summary:\n Removing: 2 packages\n")
        preview = removal_preview("some-tool", done(dragged))
        self.assertEqual(preview.packages, ()); self.assertIn("NetworkManager-wifi", preview.problem)
        for name in ("kernel-modules", "grub2-efi-x64", "systemd-resolved", "linux-firmware", "iwlwifi-mvm-firmware", "lvm2", "python3-gobject", "wpa_supplicant", "glibc"):
            self.assertTrue(protected_name(name), name)
        for name in ("gimp", "rpmfusion-free-release", "kernel-tools", "firefox"):
            self.assertFalse(protected_name(name), name)
        # Older kernels are the one reviewed exception: the cleanup keeps the running, newest and fallback kernels itself.
        kernels = "Removing:\n kernel-core x86_64 7.2.9-200.fc44 updates 80 MiB\n\nTransaction Summary:\n Removing: 1 packages\n"
        self.assertIn("does not remove it", removal_preview("kernel-core-7.2.9-200.fc44.x86_64", done(kernels)).problem)
        self.assertEqual(removal_preview("kernel-core-7.2.9-200.fc44.x86_64", done(kernels), allow=("kernel*",)).packages, ("kernel-core-7.2.9-200.fc44.x86_64",))

    def test_preview_fails_closed_on_anything_it_cannot_read_or_trust(self):
        # dnf says 3 packages go but only one row was understood (a table indented differently): refuse, never under-report.
        shifted = "Removing:\n gimp x86_64 3.0-1 updates 80 MiB\nRemoving dependent packages:\n    gnome-shell x86_64 50-1 fedora 1 MiB\n    gdm x86_64 50-1 fedora 1 MiB\n\nTransaction Summary:\n Removing: 3 packages\n"
        preview = removal_preview("gimp", done(shifted))
        self.assertEqual(preview.packages, ()); self.assertIn("could not be read reliably", preview.problem)
        calls = []
        def record(args): calls.append(args); return done("")(args)
        for bad in ("--installroot=/tmp/x", "-y", "a b", "", "name;rm"):
            self.assertIn("not a package name", removal_preview(bad, record).problem)
        self.assertEqual(calls, [])  # nothing option-like ever reaches dnf
        many = "Removing:\n base x86_64 1-1 fedora 1 MiB\nRemoving dependent packages:\n" + "".join(f" dep{i} x86_64 1-1 fedora 1 MiB\n" for i in range(31)) + "\nTransaction Summary:\n Removing: 32 packages\n"
        self.assertIn("too many to review", removal_preview("base", done(many)).problem)
        self.assertIn("not available", removal_preview("gimp", lambda args: (_ for _ in ()).throw(FileNotFoundError())).problem)


class PowerTests(unittest.TestCase):
    """Firmware installs and restarts that install updates must not start on a low battery."""

    def supply(self, folder, name, **files):
        path = Path(folder, name); path.mkdir()
        for key, value in files.items(): (path / key).write_text(value + "\n")

    def test_blocks_only_on_battery_below_the_minimum(self):
        import tempfile
        from px_center.maintenance import power_problem
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(power_problem(Path(folder)), "")  # a desktop: no battery at all
            self.supply(folder, "AC", type="Mains", online="0"); self.supply(folder, "BAT0", type="Battery", capacity="30")
            self.assertIn("running on battery at 30%", power_problem(Path(folder)))
            (Path(folder) / "BAT0" / "capacity").write_text("80\n"); self.assertEqual(power_problem(Path(folder)), "")
            (Path(folder) / "BAT0" / "capacity").write_text("10\n"); (Path(folder) / "AC" / "online").write_text("1\n")
            self.assertEqual(power_problem(Path(folder)), "")  # plugged in: allowed whatever the charge
        self.assertEqual(power_problem(Path("/nonexistent")), "")


class UndoChangeTests(unittest.TestCase):
    """Undoing a recorded package change: looked at first, refused when it is unsafe or no longer possible."""

    SMALL = ("Updating and loading repositories:\nRepositories loaded.\nPackage                    Arch   Version Repository        Size\nRemoving:\n"
             " rpmfusion-free-release    noarch 0:44-3  @commandline   5.6 KiB\n rpmfusion-nonfree-release noarch 0:44-3  @commandline   5.8 KiB\n\n"
             "Transaction Summary:\n Removing:           2 packages\n\nAfter this operation, 11 KiB will be freed (install 0 B, remove 11 KiB).\n"
             "Warning: A pending offline transaction initiated by the following command will be invalidated: /usr/sbin/dnf5 system-upgrade download\nOperation aborted by the user.\n")

    def run_text(self, text, calls=None):
        import subprocess
        def run(arguments):
            if calls is not None: calls.append(arguments)
            return subprocess.CompletedProcess(arguments, 0, text, "")
        return run

    def test_a_small_change_is_previewed_exactly_and_never_run_by_the_preview(self):
        from px_center.maintenance import undo_preview, undo_step, undo_summary
        calls = []
        preview = undo_preview(44, self.run_text(self.SMALL, calls))
        self.assertEqual(calls, [["dnf5", "--refresh", "history", "undo", "44", "--assumeno"]])   # answered "no": nothing changes while looking; fresh lists, as the check reads
        self.assertEqual(preview.actions, (("Remove", "rpmfusion-free-release", "44-3"), ("Remove", "rpmfusion-nonfree-release", "44-3"))); self.assertEqual(preview.problem, "")
        self.assertIn("waiting for a restart would be cancelled", preview.warning)
        self.assertEqual(undo_summary(preview), "• Remove rpmfusion-free-release\n• Remove rpmfusion-nonfree-release")
        self.assertEqual(undo_step(44).command, ("pkexec", "dnf5", "history", "undo", "44", "--assumeyes"))
        for odd in (0, -3, "44; reboot", True, None):
            with self.assertRaises(ValueError): undo_step(odd)
            self.assertIn("cannot be undone", undo_preview(odd, self.run_text(self.SMALL, calls)).problem)
        self.assertEqual(len(calls), 1)   # an odd number never reaches dnf

    def test_changes_that_cannot_or_must_not_be_undone_are_refused_in_plain_words(self):
        from px_center.maintenance import undo_preview
        gone = "Repositories loaded.\nFailed to resolve the transaction:\nCannot perform Install action, no match for: libdnf5-5.4.6.0-1.fc44.x86_64.\n"
        self.assertIn("no longer offer", undo_preview(47, self.run_text(gone)).problem)
        table = lambda rows, summary: "Package Arch Version Repository Size\n" + rows + "\nTransaction Summary:\n" + summary + "\nOperation aborted by the user.\n"
        risky = table("Removing:\n NetworkManager-wifi x86_64 1:1.52-1.fc44 fedora 300 KiB\n nano x86_64 8.3-1.fc44 fedora 2 MiB\n", " Removing: 2 packages\n")
        problem = undo_preview(5, self.run_text(risky)).problem
        self.assertIn("NetworkManager-wifi", problem); self.assertIn("does not do that", problem)
        rollback = table("Downgrading:\n kernel-core x86_64 7.2.0-100.fc44 updates 80 MiB\n", " Downgrading: 1 package\n")
        self.assertIn("kernel-core", undo_preview(6, self.run_text(rollback)).problem)                      # rolling a kernel back is refused too
        miscount = table("Removing:\n nano x86_64 8.3-1.fc44 fedora 2 MiB\n", " Removing: 3 packages\n")
        self.assertIn("could not be read reliably", undo_preview(7, self.run_text(miscount)).problem)       # dnf's count must match what was understood
        self.assertIn("change nothing", undo_preview(8, self.run_text("Repositories loaded.\nNothing to do.\n")).problem)
        self.assertIn("no longer in the history", undo_preview(99999, self.run_text("Repositories loaded.\\nNo matching transaction ID found, exactly one required.\\n")).problem)
        noisy = ">>> repomd.xml GPG signature verification error: Signing key not found\\n" + self.SMALL   # another repository's warning must not be mistaken for a missing change
        self.assertEqual(len(undo_preview(44, self.run_text(noisy)).actions), 2)
        many = table("Installing:\n" + "".join(f" pkg{n} noarch 1-1 fedora 1 KiB\n" for n in range(70)), " Installing: 70 packages\n")
        self.assertIn("too many", undo_preview(9, self.run_text(many)).problem)
        def missing(arguments): raise FileNotFoundError("dnf5")
        self.assertIn("not available", undo_preview(10, missing).problem)
        fine = table("Installing:\n nano x86_64 8.3-1.fc44 fedora 2 MiB\nDowngrading:\n htop x86_64 3.3.0-1.fc44 fedora 400 KiB\n", " Installing: 1 package\n Downgrading: 1 package\n")
        self.assertEqual(undo_preview(11, self.run_text(fine)).actions, (("Install again", "nano", "8.3-1.fc44"), ("Go back to", "htop", "3.3.0-1.fc44")))

    def test_history_rows_carry_the_number_undo_needs(self):
        from px_center.update_installer import parse_history
        entries = parse_history('[{"id": 46, "command_line": "/usr/sbin/dnf5 remove --assumeyes nano", "start_time": 1794866596, "status": "Ok", "altered_count": 1},'
                                ' {"command_line": "dnf5 install x", "start_time": 1794866500, "status": "Ok"}]')
        self.assertEqual([(entry.id, entry.summary) for entry in entries], [(46, "Removed nano"), (0, "Installed x")])


class InstallSoftwareTests(unittest.TestCase):
    """Searching the configured sources and installing from them, after a preview that changes nothing."""

    FLATPAK = ("org.videolan.VLC.Plugin.bdj\tBluray plugin for VLC\tProvides menus.\t\tflathub\norg.videolan.vlc\tVLC\tVLC media player\t3.0.24\tfedora\n"
               "org.videolan.VLC\tVLC\tVLC media player, the open-source multimedia player\t3.0.22\tfedora,flathub\norg.kde.Sdk\tKDE Sdk\tTools\t6\tflathub\n"
               "com.other.App\tOther\tFrom a remote that is not set up\t1\telsewhere\n")
    DNF = ("Matched fields: name (exact)\n vlc.x86_64\tThe cross-platform open-source multimedia framework, player and server\nMatched fields: name, summary\n"
           " libvlcpp-devel.noarch\tDevelopment files for libvlcpp\n phonon-qt6-backend-vlc.i686\tVLC backend\n phonon-qt6-backend-vlc.x86_64\tVLC backend for PhononQt6\n"
           " python3-vlc.noarch\tVLC Media Player binding for Python\n vlc-cli.x86_64\tVLC media player command line interface\n")
    INSTALL = ("Repositories loaded.\nPackage     Arch   Version         Repository      Size\nInstalling:\n htop       x86_64 0:3.4.1-3.fc44  fedora     464.3 KiB\n"
               "Installing dependencies:\n hwloc-libs x86_64 0:2.14.0-1.fc44 updates      2.9 MiB\n\nTransaction Summary:\n Installing:         2 packages\n\n"
               "Total size of inbound packages is 2 MiB. Need to download 2 MiB.\nAfter this operation, 3 MiB extra will be used (install 3 MiB, remove 0 B).\n"
               "Warning: A pending offline transaction initiated by the following command will be invalidated: /usr/sbin/dnf5 system-upgrade download\nOperation aborted by the user.\n")
    INFO = ("VLC - VLC media player\n\n            ID: org.videolan.VLC\n           Ref: app/org.videolan.VLC/x86_64/stable\n       Version: 3.0.24\n"
            " Download Size: 57.9 MB\nInstalled Size: 149.6 MB\n       Runtime: org.kde.Platform/x86_64/5.15-25.08\n")

    def runner(self, calls=None, install=None, info_code=0):
        import subprocess
        def run(arguments):
            if calls is not None: calls.append(arguments)
            answers = {("flatpak", "remotes"): "fedora\tsystem,oci\nflathub\tsystem\nflathub\tuser\n", ("flatpak", "search"): self.FLATPAK, ("dnf5", "-q"): self.DNF,
                       ("rpm", "-qa"): "vlc-cli\nbash\n", ("flatpak", "list"): "org.gnome.Calculator\n", ("dnf5", "install"): install or self.INSTALL, ("flatpak", "remote-info"): self.INFO}
            code = info_code if arguments[:2] == ["flatpak", "remote-info"] else 0
            return subprocess.CompletedProcess(arguments, code, answers.get(tuple(arguments[:2]), ""), "")
        return run

    CATALOGUE = (("vlc", "VLC", "VLC media player, the open-source multimedia player", "Video Player"), ("kdenlive", "Kdenlive", "Video editor", "AudioVideo"),
                 ("gnome-calculator", "Calculator", "Perform calculations", "Utility"), ("krita", "Krita", "Digital Painting, Creative Freedom", "Graphics photo editor paint"))

    def test_only_real_matches_are_listed_and_the_same_app_once(self):
        from px_center.software_install import flatpak_remotes, relevance, search
        self.assertEqual(flatpak_remotes(self.runner()), {"fedora": "system", "flathub": "system"})   # set up for the whole computer wins over the per-user copy
        result = search(" vlc ", self.runner(), self.CATALOGUE, ())
        self.assertEqual([(item.kind, item.id) for item in result.candidates], [("flatpak", "org.videolan.VLC")])   # plug-ins, the SDK and a remote that is not set up are left out;
        first = result.candidates[0]                                                                                # the Fedora copy of the same app is not a second row
        self.assertEqual((first.remote, first.scope, first.source), ("flathub", "system", "Flatpak app from Flathub"))
        # what counts as a match: every typed word begins a word of the name or the one-line description
        self.assertEqual([relevance("htop", "htop", "Process viewer", "htop"), relevance("htop", "Beat And Match To Pass", "Beat them all", "org.dupot.beatmatchtopass")], [0, None])
        self.assertEqual([relevance("video editor", "Kdenlive", "Video editor", "kdenlive"), relevance("chrome", "Web", "Browse the web", "org.gnome.Epiphany")], [3, None])
        self.assertEqual([relevance("libre", "LibreOffice", "Suite", "org.libreoffice.LibreOffice"), relevance("office", "Bluefish", "Code editor", "nl.openoffice.bluefish")], [1, None])
        calls = []
        for odd in ("--installroot=/", "vlc; reboot", "$(id)", "", "x"): self.assertEqual(search(odd, self.runner(calls), (), ()).candidates, ())
        self.assertEqual(calls, [])   # an odd search never reaches a command
        self.assertIn("Nothing called", search("zzzz", lambda arguments: __import__("subprocess").CompletedProcess(arguments, 0, "", ""), (), ()).note)

    def test_fedora_apps_come_from_the_catalogue_and_a_tool_only_by_its_exact_name(self):
        import subprocess
        from px_center.software_install import one_of_each, search, Candidate
        def run(arguments):
            text = {("rpm", "-qa"): "gnome-calculator\n", ("dnf5", "-q"): " git.x86_64\tFast Version Control System\n git-gui.noarch\tGit GUI tool\n libgit2.x86_64\tC library\n"}.get(tuple(arguments[:2]), "")
            return subprocess.CompletedProcess(arguments, 0, text, "")
        editors = search("video editor", run, self.CATALOGUE, ())
        self.assertEqual([(item.id, item.app, item.source) for item in editors.candidates], [("kdenlive", True, "App from Fedora's own packages")])
        calculator = search("calculator", run, self.CATALOGUE, ()).candidates[0]
        self.assertEqual((calculator.id, calculator.installed), ("gnome-calculator", True))
        tool = search("git", run, self.CATALOGUE, ())
        self.assertEqual([(item.id, item.app) for item in tool.candidates], [("git", False)])   # git-gui and libgit2 only mention it: not offered for "git"
        self.assertIn("a tool or part", tool.candidates[0].source)
        flat, rpm = Candidate("flatpak", "org.x.App", "Paint", "Draw", remote="flathub", scope="system"), Candidate("rpm", "paint", "Paint", "Draw")
        self.assertEqual(one_of_each([rpm, flat]), [flat]); self.assertEqual(one_of_each([flat, Candidate("rpm", "paint", "Paint", "Draw", installed=True)])[0].kind, "rpm")
        other = Candidate("flatpak", "org.y.App", "Paint", "Another app with the same name", remote="flathub", scope="system")
        self.assertEqual(one_of_each([flat, other]), [flat, other])   # two different apps that share a name are both kept

    def test_a_search_by_what_an_app_does_uses_the_subjects_only_when_no_name_fits(self):
        import subprocess
        from px_center.software_install import SUBJECT, relevance, search
        quiet = lambda arguments: subprocess.CompletedProcess(arguments, 0, "flathub\tsystem\n" if arguments[:2] == ["flatpak", "remotes"] else "", "")
        flat = (("org.gimp.GIMP", "GNU Image Manipulation Program", "High-end image creation", "photo editor Graphics", "flathub"), ("org.x.Viewer", "Photo Editor Lite", "Edit photos", "", "flathub"))
        self.assertEqual(relevance("photo editor", "Krita", "Digital Painting", "krita", "Graphics photo editor paint"), SUBJECT)
        self.assertIsNone(relevance("photo editor", "Krita", "Digital Painting", "krita", "Graphics paint"))
        named = search("photo editor", quiet, self.CATALOGUE, flat)
        self.assertEqual([item.name for item in named.candidates], ["Photo Editor Lite"]); self.assertEqual(named.note, "")   # an app with the words in its name: nothing found by subject is added
        by_subject = search("photo editor", quiet, self.CATALOGUE, flat[:1])
        self.assertEqual(sorted(item.name for item in by_subject.candidates), ["GNU Image Manipulation Program", "Krita"])
        self.assertIn("filed under it", by_subject.note)

    def test_the_catalogue_file_is_read_for_apps_only(self):
        import gzip, os, tempfile
        from pathlib import Path
        from px_center import software_install
        with tempfile.TemporaryDirectory() as folder:
            xml = ('<?xml version="1.0"?><components><component type="desktop"><id>a.desktop</id><pkgname>gimp</pkgname><name>GNU Image Manipulation Program</name>'
                   '<name xml:lang="ar">ignored</name><summary>Create images</summary><keywords><keyword>photo editor</keyword></keywords><categories><category>Graphics</category></categories></component><component type="addon"><pkgname>gimp-plugin</pkgname><name>Plugin</name></component>'
                   '<component type="desktop-application"><pkgname>--bad</pkgname><name>Odd</name></component></components>')
            with gzip.open(Path(folder) / "fedora.xml.gz", "wt", encoding="utf-8") as stream: stream.write(xml)
            (Path(folder) / "broken.xml").write_text("<components><component")
            self.assertEqual(software_install.fedora_apps((Path(folder), Path(folder) / "missing")), (("gimp", "GNU Image Manipulation Program", "Create images", "photo editor\x1fGraphics"),))
            active = Path(folder) / "appstream" / "flathub" / os.uname().machine / "active"; active.mkdir(parents=True)
            flat = ('<components><component type="desktop-application"><id>org.kde.krita</id><name>Krita</name><summary>Digital Painting</summary><bundle type="flatpak">app/org.kde.krita/x86_64/stable</bundle>'
                    '<categories><category>Graphics</category></categories></component><component type="desktop"><id>org.x.App.Plugin.y</id><name>A plug-in</name><bundle type="flatpak">app/org.x.App.Plugin.y/x86_64/stable</bundle></component></components>')
            with gzip.open(active / "appstream.xml.gz", "wt", encoding="utf-8") as stream: stream.write(flat)
            self.assertEqual(software_install.flatpak_apps({"flathub": "system", "other": "user"}, (Path(folder),)), (("org.kde.krita", "Krita", "Digital Painting", "\x1fGraphics", "flathub"),))
            plain = Path(folder) / "appstream" / "fedora" / os.uname().machine; plain.mkdir(parents=True)   # some remotes keep their catalogue one folder up
            with gzip.open(plain / "appstream.xml.gz", "wt", encoding="utf-8") as stream: stream.write(flat)
            self.assertEqual(software_install.flatpak_catalogue_file("fedora", (Path(folder),)), plain / "appstream.xml.gz"); self.assertIsNone(software_install.flatpak_catalogue_file("other", (Path(folder),)))

    def test_a_program_that_is_not_made_for_linux_gets_what_does_similar_work(self):
        import subprocess
        from px_center.software_install import not_for_linux, search
        self.assertEqual(not_for_linux("Adobe  Photoshop"), ("Adobe Photoshop", ("GIMP", "Krita"))); self.assertEqual(not_for_linux("ms word")[0], "Microsoft Office")
        self.assertIsNone(not_for_linux("gimp")); self.assertIsNone(not_for_linux("wordpress")); self.assertIsNone(not_for_linux("premier league"))   # only the whole name counts
        def run(arguments):
            if arguments[:2] == ["flatpak", "remotes"]: text = "flathub\tsystem\n"
            elif arguments[:2] == ["flatpak", "search"]:
                text = {"GIMP": "org.gimp.GIMP\tGNU Image Manipulation Program\tImage editor\t3.2\tflathub\norg.gimp.GIMP.Manual\tGIMP User Manual\tManual\t3\tflathub\n"}.get(arguments[-1], "")
            elif arguments[:2] == ["dnf5", "-q"]: text = " texlive-graphicxpsd.noarch\tAdobe Photoshop Data format (PSD) support for graphicx package\n"
            else: text = ""
            return subprocess.CompletedProcess(arguments, 0, text, "")
        result = search("adobe photoshop", run, self.CATALOGUE, ())
        self.assertEqual([(item.kind, item.id) for item in result.candidates], [("flatpak", "org.gimp.GIMP"), ("rpm", "krita")])   # nothing that merely mentions Photoshop is offered
        self.assertIn("Adobe Photoshop is not made for Linux", result.note); self.assertIn("do similar work", result.note)
        empty = search("autocad", lambda arguments: subprocess.CompletedProcess(arguments, 0, "", ""), (), ())
        self.assertEqual(empty.candidates, ()); self.assertIn("were not found", empty.note)

    def test_install_is_previewed_exactly_and_refused_when_it_costs_something(self):
        from px_center.software_install import Candidate, install_preview, install_step, rpm_install_preview
        calls = []
        preview = rpm_install_preview("htop", self.runner(calls))
        self.assertEqual(calls, [["dnf5", "install", "--refresh", "--assumeno", "htop"]])   # answered "no": looking changes nothing; fresh lists, as the check reads
        self.assertEqual(preview.lines, ("Install htop 3.4.1-3.fc44", "Also 1 other package it needs: hwloc-libs")); self.assertEqual(preview.size, "2 MiB to download, 3 MiB on the drive afterwards")
        self.assertIn("waiting for a restart would be cancelled", preview.warning); self.assertEqual(preview.problem, "")
        table = lambda rows, summary: "Package Arch Version Repository Size\n" + rows + "\nTransaction Summary:\n" + summary + "\nOperation aborted by the user.\n"
        costly = table("Installing:\n newthing x86_64 1-1 fedora 1 MiB\nRemoving:\n pipewire x86_64 1.4-1 fedora 1 MiB\n", " Installing: 1 package\n Removing: 1 package\n")
        self.assertIn("would remove or roll back pipewire", rpm_install_preview("newthing", self.runner(install=costly)).problem)
        miscount = table("Installing:\n newthing x86_64 1-1 fedora 1 MiB\n", " Installing: 4 packages\n")
        self.assertIn("could not be read reliably", rpm_install_preview("newthing", self.runner(install=miscount)).problem)
        self.assertEqual(rpm_install_preview("bash", self.runner(install='Package "bash-5.3.9-3.fc44.x86_64" is already installed.\n\nNothing to do.\n')).problem, "It is already installed.")
        self.assertIn("not offered", rpm_install_preview("nosuch", self.runner(install="No match for argument: nosuch\n")).problem)
        self.assertIn("conflicts", rpm_install_preview("x", self.runner(install="Failed to resolve the transaction:\nProblem: conflicting requests\n")).problem)
        self.assertIn("can be installed safely", rpm_install_preview("--assumeyes", self.runner(calls)).problem); self.assertEqual(len(calls), 1)
        app = Candidate("flatpak", "org.videolan.VLC", "VLC", "player", "3.0.22", "flathub", "system")
        seen = []
        info = install_preview(app, self.runner(seen))
        self.assertEqual(seen, [["flatpak", "remote-info", "--system", "flathub", "org.videolan.VLC"]])
        self.assertEqual(info.lines[0], "Install VLC 3.0.24"); self.assertEqual(info.size, "57.9 MB to download, 149.6 MB on the drive afterwards")
        self.assertIn("could not be read from the remote", install_preview(app, self.runner(info_code=1)).problem)
        self.assertEqual(install_step(app).command, ("flatpak", "install", "--system", "--noninteractive", "--assumeyes", "flathub", "org.videolan.VLC"))
        self.assertEqual(install_step(Candidate("rpm", "htop", "htop", "")).command, ("pkexec", "dnf5", "install", "--assumeyes", "htop"))
        for odd in (Candidate("rpm", "--nogpgcheck", "x", ""), Candidate("flatpak", "org.x.App", "x", "", remote="hub; rm", scope="system"), Candidate("flatpak", "org.x.App", "x", "", remote="flathub", scope="root"),
                    Candidate("script", "thing", "x", "")):
            with self.assertRaises(ValueError): install_step(odd)


if __name__ == "__main__":
    unittest.main()


class CodecPreviewTests(unittest.TestCase):
    """The codec step may swap packages, so it is only offered when dnf's own answer shows nothing unexpected going away."""
    SOURCES = SoftwareSources(gpu_vendors=("intel", "amd"))
    HEAD = "Updating and loading repositories:\nRepositories loaded.\n\nPackage              Arch   Version         Repository                  Size\n"
    FRESH = HEAD + ("Installing:\n ffmpeg               x86_64 0:8.1.3-1.fc44  rpmfusion-free           2.4 MiB\n   replacing ffmpeg-free x86_64 0:8.1.3-1.fc44 fedora              2.3 MiB\n"
                    " intel-media-driver   x86_64 0:26.1.5-1.fc44 rpmfusion-nonfree       33.0 MiB\n   replacing libva-intel-media-driver x86_64 0:26.1.5-1.fc44 fedora 30.0 MiB\n"
                    " mesa-va-drivers-freeworld x86_64 0:26.2.6-1.fc44 rpmfusion-free      100.0 KiB\n   replacing mesa-va-drivers x86_64 0:26.2.6-1.fc44 fedora         90.0 KiB\n"
                    "Installing dependencies:\n libavcodec-freeworld x86_64 0:8.1.3-1.fc44  rpmfusion-free           9.0 MiB\n   replacing libavcodec-free x86_64 0:8.1.3-1.fc44 fedora          8.0 MiB\n"
                    " x264-libs            x86_64 0:0.165-1.fc44  rpmfusion-free           2.0 MiB\nUpgrading groups:\n Multimedia                                                                 \n\n"
                    "Transaction Summary:\n Installing:         5 packages\n Replacing:          4 packages\n\nTotal size of inbound packages is 46 MiB. Need to download 46 MiB.\n"
                    "After this operation, 6 MiB extra will be used (install 46 MiB, remove 40 MiB).\nOperation aborted by the user.\n")

    def preview(self, text):
        from px_center.maintenance import codec_preview
        seen = []
        def run(arguments): seen.append(arguments); return subprocess.CompletedProcess(arguments, 1, text, "")
        result = codec_preview(self.SOURCES, run); self.command = seen[0]
        return result

    def test_the_check_is_the_real_step_answered_no_and_without_a_password(self):
        preview = self.preview(self.FRESH); real = codec_steps(self.SOURCES)[0].command
        expected = [part for part in ("--assumeno" if part == "--assumeyes" else part for part in real) if part != "pkexec"]; expected.insert(1, "--refresh")
        self.assertEqual(self.command, expected)
        self.assertIn("--allowerasing", self.command); self.assertNotIn("--assumeyes", self.command); self.assertNotIn("pkexec", self.command)
        self.assertEqual(preview.problem, ""); self.assertEqual(len(preview.installs), 5)
        self.assertEqual(preview.replaced, ("ffmpeg-free", "libva-intel-media-driver", "mesa-va-drivers", "libavcodec-free"))
        self.assertEqual(preview.size, "46 MiB to download, 6 MiB more on the drive")
        self.assertIn("5 packages will be installed or updated", preview.summary); self.assertIn("4 of Fedora's own media packages give way", preview.summary); self.assertTrue(preview.summary.endswith("Nothing else is removed."))

    def test_this_computers_real_answer_is_read(self):
        text = self.HEAD + ("Package \"ffmpeg-8.1.3-1.fc44.x86_64\" is already installed.\n\nInstalling:\n pipewire-codec-aptx x86_64 0:1.6.11-1.fc44 rpmfusion-free-updates  52.9 KiB\n"
                            "Installing dependencies:\n libfreeaptx         x86_64 0:0.2.2-3.fc44  rpmfusion-free          53.1 KiB\nUpgrading groups:\n Multimedia                                                                 \n\n"
                            "Transaction Summary:\n Installing:         2 packages\n\nTotal size of inbound packages is 61 KiB. Need to download 61 KiB.\nAfter this operation, 106 KiB extra will be used (install 106 KiB, remove 0 B).\n"
                            "Warning: A pending offline transaction initiated by the following command will be invalidated: /usr/sbin/dnf5 system-upgrade download --releasever=45 --assumeyes\n")
        preview = self.preview(text)
        self.assertEqual((preview.installs, preview.replaced, preview.problem), (("pipewire-codec-aptx", "libfreeaptx"), (), ""))
        self.assertIn("would be cancelled", preview.warning); self.assertEqual(preview.summary, "2 packages will be installed or updated (61 KiB to download, 106 KiB more on the drive). Nothing else is removed.")

    def test_anything_unexpected_going_away_stops_it(self):
        unexpected = self.FRESH.replace("Transaction Summary:\n", "Removing dependent packages:\n vlc                  x86_64 0:3.0.21-1.fc44 fedora                  10.0 MiB\n\nTransaction Summary:\n Removing:           1 package\n")
        self.assertIn("would also remove vlc", self.preview(unexpected).problem)
        needed = self.FRESH.replace("Transaction Summary:\n", "Removing dependent packages:\n NetworkManager       x86_64 1:1.52-1.fc44 fedora                  10.0 MiB\n\nTransaction Summary:\n Removing:           1 package\n")
        self.assertIn("NetworkManager", self.preview(needed).problem); self.assertIn("needs to start", self.preview(needed).problem)
        rolled = self.FRESH.replace("Transaction Summary:\n", "Downgrading:\n mesa-libGL           x86_64 0:26.1.0-1.fc44 fedora                  1.0 MiB\n\nTransaction Summary:\n Downgrading:        1 package\n")
        self.assertIn("mesa-libGL", self.preview(rolled).problem)

    def test_an_answer_that_does_not_add_up_is_refused(self):
        self.assertIn("could not be read reliably", self.preview(self.FRESH.replace("Replacing:          4 packages", "Replacing:          5 packages")).problem)
        self.assertIn("could not be read reliably", self.preview(self.FRESH.replace("Installing:         5 packages", "Installing:         9 packages")).problem)
        self.assertIn("could not be read", self.preview("something nobody expected").problem)

    def test_nothing_to_do_conflicts_and_no_network_are_said_plainly(self):
        from px_center.maintenance import codec_preview
        self.assertTrue(self.preview(self.HEAD + "Nothing to do.\n").nothing)
        self.assertIn("conflict", self.preview(self.HEAD + "Failed to resolve the transaction:\nProblem: conflicting requests\n").problem)
        self.assertIn("RPM Fusion is on", self.preview("No match for argument: ffmpeg\n").problem)
        self.assertIn("could not be reached", self.preview("Failed to download metadata (metalink): Curl error (6): Could not resolve host\n").problem)
        def missing(_arguments): raise FileNotFoundError("dnf5")
        self.assertIn("not available", codec_preview(self.SOURCES, missing).problem)

    def test_sections_that_are_not_packages_are_not_counted_as_packages(self):
        from px_center.update_installer import parse_transaction
        text = "Installing:\n one x86_64 0:1-1 fedora 1 KiB\nUpgrading groups:\n Sound and Video tools here                 \nTransaction Summary:\n Installing: 1 package\n"
        self.assertEqual(parse_transaction(text), [("Installing", "one", "1-1")])


class KeywordSearchTests(unittest.TestCase):
    """An app is found by the name its maker says it is for, even when its own name and description never say it."""
    def test_a_makers_exact_keyword_counts_but_a_broad_category_or_part_of_a_keyword_does_not(self):
        from px_center.software_install import KEYWORD, KEYWORDS_END, SUBJECT, relevance
        zapzap = ("ZapZap", "Desktop client for web messaging", "com.rtosta.zapzap", "WhatsApp Chat ZapZap" + KEYWORDS_END + "Chat InstantMessaging Network")
        self.assertEqual(relevance("whatsapp", *zapzap), KEYWORD); self.assertEqual(relevance("WhatsApp client", *zapzap), KEYWORD)   # one word from a keyword, one from the description
        self.assertEqual(relevance("what", *zapzap), SUBJECT)             # only part of a keyword: the weak, last-resort fit
        self.assertEqual(relevance("whats app", *zapzap), KEYWORD)        # typed as two words: the keyword is read both ways
        self.assertEqual(relevance("network", *zapzap), SUBJECT)          # a category, not a keyword
        self.assertIsNone(relevance("telegram", *zapzap)); self.assertEqual(relevance("zapzap", *zapzap), 0)
        self.assertLess(relevance("whatsapp", "Whatsie", "Feature-rich WhatsApp Web client", "com.ktechpit.whatsie", ""), KEYWORD)   # named in its description: ranked first
        self.assertEqual(relevance("photo", "GIMP", "Create images", "gimp", "photo editor Graphics"), SUBJECT)                        # a subject string without the mark keeps working
