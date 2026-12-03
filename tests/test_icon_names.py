import re
import unittest
from pathlib import Path

ADWAITA_SYMBOLIC = Path("/usr/share/icons/Adwaita/symbolic")
SOURCE_DIR = Path(__file__).resolve().parent.parent / "px_center"
OWN_ICONS = SOURCE_DIR / "icons"   # the app's own icons (Phosphor), found through the icon search path


def symbolic_icon_names() -> set[str]:
    names: set[str] = set()
    for path in SOURCE_DIR.glob("*.py"):
        names.update(re.findall(r'"([a-z0-9.-]+-symbolic)"', path.read_text(encoding="utf-8")))
    return names


@unittest.skipUnless(ADWAITA_SYMBOLIC.is_dir(), "Adwaita symbolic icon theme is not installed")
class IconNameTests(unittest.TestCase):
    def test_every_symbolic_icon_exists_in_adwaita(self):
        available = {path.stem for path in ADWAITA_SYMBOLIC.glob("*/*.svg")} | {path.stem for path in OWN_ICONS.glob("*.svg")}
        names = symbolic_icon_names()
        self.assertTrue(names, "no symbolic icon names found in source")
        missing = sorted(names - available)
        self.assertEqual(missing, [], "these icons render as blank placeholders: " + ", ".join(missing))


class OwnIconTests(unittest.TestCase):
    def test_every_menu_icon_has_an_outline_and_a_filled_form(self):
        from px_center.app import NAVIGATION_GROUPS
        for _group, entries in NAVIGATION_GROUPS:
            for page, icon in entries:
                for form in ("", "-fill"):
                    with self.subTest(page=page, form=form or "outline"):
                        self.assertTrue((OWN_ICONS / f"{icon}{form}-symbolic.svg").is_file())

    def test_the_icons_are_shapes_only(self):
        for path in OWN_ICONS.glob("*.svg"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(icon=path.name): self.assertNotRegex(text, r"(?i)script|href|on[a-z]+=|url\(")
        self.assertTrue((OWN_ICONS / "LICENSE-phosphor.txt").is_file())


if __name__ == "__main__":
    unittest.main()
