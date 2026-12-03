"""Security page: what is read, how it is judged, and the only changes offered (the firewall)."""
import subprocess
import tempfile
import unittest
from pathlib import Path


def runner(answers, calls=None):
    def run(arguments):
        if calls is not None: calls.append(arguments)
        for prefix, (code, text) in answers.items():
            if arguments[:len(prefix)] == list(prefix): return subprocess.CompletedProcess(arguments, code, text, "")
        raise FileNotFoundError(arguments[0])
    return run


class ReadingTests(unittest.TestCase):
    def test_accounts_are_people_only_and_administrators_are_marked(self):
        from px_center.security import read_accounts
        with tempfile.TemporaryDirectory() as folder:
            passwd, group = Path(folder) / "passwd", Path(folder) / "group"
            passwd.write_text("root:x:0:0:root:/root:/bin/bash\nsam:x:1000:1000:Sam Lee,,,:/home/sam:/bin/bash\nkid:x:1001:1001::/home/kid:/bin/bash\n"
                              "svc:x:1002:1002:Service:/var/svc:/usr/sbin/nologin\nnobody:x:65534:65534:Nobody:/:/sbin/nologin\nboss:x:1003:10:Boss:/home/boss:/bin/zsh\nbroken line\n")
            group.write_text("wheel:x:10:sam\nusers:x:100:kid\n")
            accounts = read_accounts(passwd, group, "kid")
            self.assertEqual([(a.name, a.label, a.administrator, a.current) for a in accounts],
                             [("kid", "kid (you)", False, True), ("boss", "Boss", True, False), ("sam", "Sam Lee", True, False)])   # boss is an administrator through his main group
            self.assertEqual(read_accounts(Path(folder) / "missing", group, "kid"), ())

    def test_the_firewall_is_read_and_its_absence_is_not_called_off(self):
        from px_center.security import ATTENTION, GOOD, UNKNOWN, Firewall, firewall_check, read_firewall
        on = runner({("firewall-cmd", "--state"): (0, "running"), ("systemctl", "is-enabled"): (0, "enabled"), ("firewall-cmd", "--get-default-zone"): (0, "FedoraWorkstation"),
                     ("firewall-cmd", "--zone=FedoraWorkstation", "--list-services"): (0, "dhcpv6-client samba-client ssh"), ("firewall-cmd", "--zone=FedoraWorkstation", "--list-ports"): (0, "1025-65535/udp 1025-65535/tcp")})
        firewall = read_firewall(on)
        self.assertEqual(firewall, Firewall(True, True, True, "FedoraWorkstation", ("dhcpv6-client", "samba-client", "ssh"), ("1025-65535/udp", "1025-65535/tcp")))
        check = firewall_check(firewall)
        self.assertEqual((check.state, check.headline, check.fix), (GOOD, "The firewall is on.", "")); self.assertIn("Ports 1025 and up are open", check.detail)   # said plainly, not hidden
        off = read_firewall(runner({("firewall-cmd", "--state"): (252, "not running"), ("systemctl", "is-enabled"): (1, "disabled")}))
        self.assertEqual((off.installed, off.running, off.at_startup), (True, False, False))
        self.assertEqual((firewall_check(off).state, firewall_check(off).fix), (ATTENTION, "firewall-on")); self.assertIn("not set to start", firewall_check(off).detail)
        absent = read_firewall(runner({}))
        self.assertFalse(absent.installed); self.assertEqual(firewall_check(absent).state, UNKNOWN)   # no firewalld: unknown, not "off"
        odd = read_firewall(runner({("firewall-cmd", "--state"): (0, "running"), ("systemctl", "is-enabled"): (0, "enabled"), ("firewall-cmd", "--get-default-zone"): (0, "zone; rm -rf /")}))
        self.assertEqual(odd.zone, "")

    def test_a_service_inside_an_open_range_is_not_offered_as_a_choice(self):
        from px_center.security import already_open, service_ports
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "ssh.xml").write_text('<service><short>SSH</short><port protocol="tcp" port="22"/></service>')
            (Path(folder) / "kdeconnect.xml").write_text('<service><port protocol="tcp" port="1714-1764"/><port protocol="udp" port="1714-1764"/></service>')
            (Path(folder) / "bad.xml").write_text("<service")
            folders = (Path(folder) / "none", Path(folder))
            self.assertEqual(service_ports("ssh", folders), ("22/tcp",)); self.assertEqual(service_ports("bad", folders), ()); self.assertEqual(service_ports("../etc/passwd", folders), ())
            wide = ("1025-65535/udp", "1025-65535/tcp")
            self.assertFalse(already_open(service_ports("ssh", folders), wide)); self.assertTrue(already_open(service_ports("kdeconnect", folders), wide))
            self.assertFalse(already_open(service_ports("kdeconnect", folders), ("1025-65535/tcp",)))   # only one of its two kinds of port is open
            self.assertFalse(already_open((), wide)); self.assertFalse(already_open(("22/tcp",), ()))

    def test_selinux_secure_boot_encryption_and_lock(self):
        from px_center.security import screen_lock, secure_boot, selinux_mode, system_encrypted
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); enforce, config = root / "enforce", root / "config"
            self.assertIsNone(selinux_mode(enforce, config))   # a system without SELinux: nothing to report
            config.write_text("SELINUX=disabled\n"); self.assertEqual(selinux_mode(enforce, config), "Disabled")
            enforce.write_text("0"); self.assertEqual(selinux_mode(enforce, config), "Permissive")
            enforce.write_text("1\n"); self.assertEqual(selinux_mode(enforce, config), "Enforcing")
            self.assertIsNone(secure_boot(root / "efi"))       # no EFI: it does not apply
            variables = root / "efi" / "efivars"; variables.mkdir(parents=True); self.assertIsNone(secure_boot(root / "efi"))
            (variables / "SecureBoot-8be4df61").write_bytes(bytes([6, 0, 0, 0, 0])); self.assertIs(secure_boot(root / "efi"), False)
            (variables / "SecureBoot-8be4df61").write_bytes(bytes([6, 0, 0, 0, 1])); self.assertIs(secure_boot(root / "efi"), True)
        plain = '{"blockdevices":[{"name":"nvme0n1","type":"disk","fstype":null,"mountpoints":[null],"children":[{"name":"nvme0n1p6","type":"part","fstype":"btrfs","mountpoints":["/home","/"]}]}]}'
        locked = '{"blockdevices":[{"name":"sda","type":"disk","children":[{"name":"sda3","type":"part","fstype":"crypto_LUKS","children":[{"name":"luks-1","type":"crypt","fstype":"btrfs","mountpoints":["/"]}]}]}]}'
        self.assertIs(system_encrypted(runner({("lsblk",): (0, plain)})), False); self.assertIs(system_encrypted(runner({("lsblk",): (0, locked)})), True)
        self.assertIsNone(system_encrypted(runner({("lsblk",): (0, "not json")}))); self.assertIsNone(system_encrypted(runner({})))
        self.assertEqual(screen_lock(runner({("gsettings", "get", "org.gnome.desktop.screensaver"): (0, "true"), ("gsettings", "get", "org.gnome.desktop.session"): (0, "uint32 300")})), (True, 300))
        self.assertIsNone(screen_lock(runner({})))   # not GNOME: no claim either way

    def test_the_overview_judges_each_reading_in_plain_words(self):
        from px_center.security import ATTENTION, GOOD, INFO, UNKNOWN, Account, Firewall, checks_from
        firewall = Firewall(True, True, True, "public", ("ssh",), ())
        accounts = (Account("sam", "Sam", True, True), Account("kid", "", False, False))
        checks = {check.key: check for check in checks_from(firewall, "Permissive", False, False, (False, 0), (3, "2026-11-17 at 16:47"), accounts)}
        self.assertEqual({key: check.state for key, check in checks.items()},
                         {"firewall": GOOD, "updates": ATTENTION, "selinux": ATTENTION, "lock": ATTENTION, "encryption": INFO, "secure-boot": INFO, "accounts": INFO})
        self.assertEqual(checks["updates"].headline, "3 security updates waiting."); self.assertEqual(checks["updates"].page, "updates")
        self.assertEqual(checks["accounts"].headline, "2 accounts, 1 of them administrator."); self.assertNotIn("Ports 1025", checks["firewall"].detail)
        calm = {check.key: check for check in checks_from(firewall, "Enforcing", True, True, (True, 300), (0, "today"), accounts)}
        self.assertTrue(all(check.state in (GOOD, INFO) for check in calm.values())); self.assertEqual(calm["lock"].headline, "The screen locks by itself after 5 minutes without use.")
        awake = {check.key: check for check in checks_from(firewall, "Enforcing", True, True, (True, 0), (0, "today"), accounts)}["lock"]
        self.assertEqual((awake.state, awake.headline), (INFO, "The screen never locks by itself while the computer is awake.")); self.assertIn("goes to sleep", awake.detail)   # a chosen setting: said, not nagged
        self.assertEqual(checks["lock"].headline, "The screen lock is turned off.")
        bare = {check.key: check for check in checks_from(Firewall(False), None, None, None, None, None, ())}
        self.assertEqual(set(bare), {"firewall", "updates"}); self.assertEqual(bare["updates"].state, UNKNOWN)   # what cannot be read is left out, never guessed


class FirewallChangeTests(unittest.TestCase):
    def test_only_listed_connections_can_be_changed_and_the_commands_are_exact(self):
        from px_center.security import OTHER_SERVICES, SERVICES, firewall_on_step, firewall_steps
        allow = firewall_steps("FedoraWorkstation", "ssh", True)
        self.assertEqual([step.command for step in allow], [("pkexec", "/usr/bin/sh", "-c", "/usr/bin/firewall-cmd --zone=FedoraWorkstation --add-service=ssh && "
                                                                                      "/usr/bin/firewall-cmd --permanent --zone=FedoraWorkstation --add-service=ssh")])
        self.assertTrue(allow[0].stop_on_failure); self.assertNotIn("--reload", allow[0].command[3])   # a reload would drop other programs' rules
        self.assertEqual(firewall_steps("public", "samba", False)[0].command[3], "/usr/bin/firewall-cmd --zone=public --remove-service=samba && /usr/bin/firewall-cmd --permanent --zone=public --remove-service=samba")
        for zone, service in (("public", "dhcpv6-client"), ("public", "--panic-on"), ("zone; reboot", "ssh"), ("", "ssh"), ("public", "anything")):
            with self.assertRaises(ValueError): firewall_steps(zone, service, False)
        self.assertFalse(set(SERVICES) & set(OTHER_SERVICES)); self.assertIn("dhcpv6-client", OTHER_SERVICES)   # the connection that keeps the computer online is never offered
        self.assertEqual(firewall_on_step().command, ("pkexec", "systemctl", "enable", "--now", "firewalld.service"))

    def test_the_confirmation_says_what_changes(self):
        from px_center.security_view import change_text
        self.assertIn("log in to this computer from another one", change_text("ssh", True)); self.assertIn("until you block it again", change_text("ssh", True))
        self.assertIn("you will lose that connection", change_text("ssh", False)); self.assertNotIn("lose that connection", change_text("samba", False))


if __name__ == "__main__":
    unittest.main()
