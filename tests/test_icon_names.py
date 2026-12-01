import re
import unittest
from pathlib import Path

ADWAITA_SYMBOLIC = Path("/usr/share/icons/Adwaita/symbolic")
SOURCE_DIR = Path(__file__).resolve().parent.parent / "my_fedora_center"


def symbolic_icon_names() -> set[str]:
    names: set[str] = set()
    for path in SOURCE_DIR.glob("*.py"):
        names.update(re.findall(r'"([a-z0-9.-]+-symbolic)"', path.read_text(encoding="utf-8")))
    return names


@unittest.skipUnless(ADWAITA_SYMBOLIC.is_dir(), "Adwaita symbolic icon theme is not installed")
class IconNameTests(unittest.TestCase):
    def test_every_symbolic_icon_exists_in_adwaita(self):
        available = {path.stem for path in ADWAITA_SYMBOLIC.glob("*/*.svg")}
        names = symbolic_icon_names()
        self.assertTrue(names, "no symbolic icon names found in source")
        missing = sorted(names - available)
        self.assertEqual(missing, [], "these icons render as blank placeholders: " + ", ".join(missing))


if __name__ == "__main__":
    unittest.main()
