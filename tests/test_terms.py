import tempfile
import unittest
from datetime import date
from pathlib import Path

from px_center import __version__, terms
from px_center.settings import load_settings, update_settings


class Terms(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "settings.json"

    def test_not_accepted_until_recorded(self):
        self.assertFalse(terms.accepted(load_settings(self.path)))
        update_settings(self.path, terms_accepted=terms.record(date(2026, 12, 3)))
        saved = load_settings(self.path)
        self.assertEqual(saved.terms_accepted, f"{terms.TERMS_VERSION} {__version__} 2026-12-03")
        self.assertTrue(terms.accepted(saved))

    def test_changed_terms_are_asked_again(self):
        update_settings(self.path, terms_accepted="0 0.5.0 2026-12-01")
        self.assertFalse(terms.accepted(load_settings(self.path)))

    def test_a_bad_value_is_not_kept(self):
        self.path.write_text('{"terms_accepted": 5}')
        self.assertEqual(load_settings(self.path).terms_accepted, "")
        self.path.write_text('{"terms_accepted": "%s"}' % ("1" * 200))
        self.assertEqual(load_settings(self.path).terms_accepted, "")

    def test_the_words_cover_warranty_risk_liability_and_affiliation(self):
        text = " ".join(f"{title} {words}" for title, words in terms.TERMS)
        for needed in ('"as is"', "without warranty", "own risk", "not liable",
                       "not affiliated", "Fedora Project", "Red Hat", "GNOME Foundation", "Cloudflare", "Back up"):
            self.assertIn(needed, text + " " + terms.AGREE)

    def test_the_readme_says_the_same(self):
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
        for _title, words in terms.TERMS: self.assertIn(words, readme)


if __name__ == "__main__":
    unittest.main()
