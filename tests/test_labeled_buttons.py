from pathlib import Path
import re
import unittest

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

ROOT = Path(__file__).resolve().parents[1]
# Gtk.Button(label=..., icon_name=...) shows only the icon: icon_name replaces the label child.
LABEL_DROPPING_BUTTON = re.compile(r"Gtk\.Button\(label=[^)]*icon_name=")


class LabeledButtonTests(unittest.TestCase):
    def test_page_views_do_not_build_buttons_that_drop_their_label(self):
        offenders = [path.name for path in (ROOT / "my_fedora_center").glob("*_view.py") if LABEL_DROPPING_BUTTON.search(path.read_text(encoding="utf-8"))]
        self.assertEqual(offenders, [])

    @unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
    def test_labeled_button_keeps_icon_and_text_after_relabel(self):
        from my_fedora_center.design_system import LabeledButton
        button = LabeledButton("Check Startup", "media-playback-start-symbolic")
        button.set_label("Checking startup…")
        self.assertEqual(button.get_label(), "Checking startup…")
        self.assertEqual(button.get_child().get_icon_name(), "media-playback-start-symbolic")


if __name__ == "__main__":
    unittest.main()
