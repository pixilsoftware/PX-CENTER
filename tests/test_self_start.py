import tempfile
import unittest
from pathlib import Path

from px_center import BETA_NOTE, self_start, setup_check
from px_center.app import account_role

LAUNCHER = """[Desktop Entry]
Type=Application
Name=PX-CENTER
Exec=px-center
Icon=io.github.pixilsoftware.PXCenter
"""


class OpenAtLogin(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp()); self.config, self.data = root / "config", root / "data"
        (self.data / "applications").mkdir(parents=True); (self.data / "applications" / f"{self_start.APP_ID}.desktop").write_text(LAUNCHER)

    def test_on_and_off_again(self):
        self.assertFalse(self_start.is_on(self.config))
        self.assertTrue(self_start.turn_on(self.config, [self.data])); self.assertTrue(self_start.is_on(self.config))
        self.assertIn("Exec=px-center", self_start.entry(self.config).read_text())
        self.assertTrue(self_start.turn_on(self.config, [self.data]))   # twice is fine
        self.assertTrue(self_start.turn_off(self.config)); self.assertFalse(self_start.entry(self.config).exists())

    def test_an_entry_the_person_made_is_left_alone(self):
        path = self_start.entry(self.config); path.parent.mkdir(parents=True); path.write_text(LAUNCHER + "Hidden=true\n")
        self.assertFalse(self_start.turn_on(self.config, [self.data]))   # theirs, switched off: stays as they set it
        self_start.turn_off(self.config); self.assertTrue(path.exists())

    def test_without_a_launcher_nothing_is_written(self):
        self.assertFalse(self_start.turn_on(self.config, [Path(tempfile.mkdtemp())])); self.assertFalse(self_start.entry(self.config).exists())


class FirstRun(unittest.TestCase):
    def gaps(self, **kw):
        nothing = dict(power_locked=lambda: False, journal=lambda: False, leftovers=lambda: {"extension": None, "units": []},
                       extension=type("E", (), {"status": lambda self: type("S", (), {"can_start": False})()})())
        return [gap.key for gap in setup_check.find_gaps(**nothing, **kw)]

    def test_opening_at_login_is_suggested_only_when_asked_and_not_already_on(self):
        self.assertEqual(self.gaps(), [])
        self.assertEqual(self.gaps(offer_login=True, opens_at_login=lambda: False), ["login"])
        self.assertEqual(self.gaps(offer_login=True, opens_at_login=lambda: True), [])


class Words(unittest.TestCase):
    def test_account_role(self):
        names = {1: "someone", 10: "wheel", 20: "adm"}
        self.assertEqual(account_role(lambda: [1, 10], names.__getitem__), "Administrator")
        self.assertEqual(account_role(lambda: [1, 20, 99], names.__getitem__), "Standard account")

    def test_the_beta_note_says_who_is_not_responsible(self):
        self.assertIn("beta", BETA_NOTE); self.assertIn("not responsible", BETA_NOTE)


if __name__ == "__main__":
    unittest.main()
