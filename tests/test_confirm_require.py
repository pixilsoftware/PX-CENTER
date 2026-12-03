"""A change that can leave a computer unusable runs only after the person ticks what it risks."""
import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from px_center import task_panel
from px_center.task_panel import BACKED_UP, KEEP_POWER, UNDO_RISK, confirm


class RequireTick(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Adw.init()
        cls.window = Gtk.Window(); cls.parent = Gtk.Box(); cls.window.set_child(cls.parent)

    def test_the_action_waits_for_the_tick(self):
        ran = []
        dialog = confirm(self.parent, "Restart and install now?", "Body", "Restart and Install", lambda: ran.append(1), destructive=True, require=BACKED_UP)
        self.assertFalse(dialog.get_response_enabled("go"))
        dialog.emit("response", "go"); self.assertEqual(ran, [])          # even if "go" is somehow sent, nothing runs
        dialog.tick.set_active(True); self.assertTrue(dialog.get_response_enabled("go"))
        dialog.emit("response", "go"); self.assertEqual(ran, [1])
        dialog.force_close()

    def test_without_require_it_is_as_before(self):
        ran = []
        dialog = confirm(self.parent, "Stop x?", "Body", "Stop", lambda: ran.append(1))
        self.assertTrue(dialog.get_response_enabled("go")); self.assertFalse(hasattr(dialog, "tick"))
        dialog.emit("response", "go"); self.assertEqual(ran, [1]); dialog.force_close()

    def test_the_risky_actions_ask_for_it(self):
        from pathlib import Path
        source = lambda name: (Path(task_panel.__file__).parent / name).read_text(encoding="utf-8")
        self.assertIn("require=KEEP_POWER", source("maintenance_view.py"))    # firmware
        self.assertIn("require=BACKED_UP", source("maintenance_view.py"))     # a new Fedora version
        self.assertIn("require=UNDO_RISK", source("updates_view.py"))         # undoing a package change
        for sentence in (BACKED_UP, KEEP_POWER, UNDO_RISK): self.assertIn("understand", sentence)


if __name__ == "__main__":
    unittest.main()
