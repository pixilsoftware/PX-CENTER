from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]  # tests run from any folder


class DesignBacklogTests(unittest.TestCase):
    def test_approved_design_direction_is_recorded(self):
        source = (ROOT / "docs/FINAL_UI_UX_BACKLOG.md").read_text(encoding="utf-8")
        for phrase in ("Apple Human Interface", "Liquid Glass", "monochrome", "visualization", "explicit authorization"):
            self.assertIn(phrase, source)
