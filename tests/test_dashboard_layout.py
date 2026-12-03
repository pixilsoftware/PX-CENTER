import unittest

from px_center.dashboard_insights import card_placements, tile_placements
from px_center.settings import CHOICES


def covered(placements):
    cells = {}
    for name, column, row, width, height in placements:
        for c in range(column, column + width):
            for r in range(row, row + height):
                assert (c, r) not in cells, f"{name} overlaps {cells[(c, r)]}"
                cells[(c, r)] = name
    return cells


class LayoutTests(unittest.TestCase):
    def test_default_wide_layout_keeps_the_panel_beside_the_cards(self):
        placements = {p[0]: p[1:] for p in card_placements(CHOICES["dashboard_cards"], "wide")}
        self.assertEqual(placements["activity"], (0, 0, 2, 1))
        self.assertEqual(placements["panel"], (2, 0, 1, 5))
        self.assertEqual(placements["wifi"], (1, 2, 1, 1))

    def test_every_subset_and_order_fills_rows_without_holes_or_overlaps(self):
        from itertools import combinations, permutations
        names = CHOICES["dashboard_cards"]
        for size in range(1, len(names) + 1):
            for subset in combinations(names, size):
                for order in list(permutations(subset))[:6]:
                    for layout, columns in (("wide", 3), ("medium", 2), ("narrow", 1)):
                        with self.subTest(order=order, layout=layout):
                            placements = card_placements(order, layout)
                            self.assertEqual(sorted(p[0] for p in placements), sorted(order))
                            cells = covered(placements)
                            rows = max(r for _c, r in cells) + 1
                            self.assertEqual(len(cells), rows * columns)  # a full rectangle: no gaps

    def test_order_is_respected(self):
        placements = card_placements(("wifi", "memory"), "narrow")
        self.assertEqual([p[0] for p in placements], ["wifi", "memory"])

    def test_tiles(self):
        rows = lambda placed: [[name for name, _c, row, _w, _h in placed if row == r] for r in sorted({row for _n, _c, row, _w, _h in placed})]
        five = ("cpu", "memory", "storage", "battery", "network"); seven = five + ("temperature", "gpu")
        self.assertEqual(rows(tile_placements(five, "wide")), [list(five)])
        self.assertEqual(rows(tile_placements(seven, "wide")), [list(seven[:4]), list(seven[4:])])
        self.assertEqual(rows(tile_placements(five, "compact")), [list(five[:3]), list(five[3:])])
        self.assertEqual(rows(tile_placements(seven, "compact")), [list(seven[:3]), list(seven[3:5]), list(seven[5:])])
        self.assertEqual(rows(tile_placements(("cpu", "memory", "battery"), "narrow")), [["cpu", "memory"], ["battery"]])
        self.assertEqual(tile_placements((), "wide"), [])
        for layout in ("wide", "medium", "compact", "narrow"):   # every row fills the width with tiles of one size
            for row in rows(tile_placements(seven, layout)):
                spans = {w for n, _c, _r, w, _h in tile_placements(seven, layout) if n in row}
                self.assertEqual(len(spans), 1); self.assertEqual(spans.pop() * len(row), 60)

    def test_compact_tiles_split_into_even_rows(self):
        five = ("cpu", "memory", "storage", "battery", "network")
        placed = tile_placements(five, "compact")
        self.assertEqual([row for _n, _c, row, _w, _h in placed], [0, 0, 0, 1, 1])
        covered(placed)
        self.assertEqual([r for _n, _c, r, _w, _h in tile_placements(five[:4], "compact")], [0, 0, 1, 1])
        self.assertEqual(card_placements(("panel", "activity"), "compact"), card_placements(("panel", "activity"), "medium"))

if __name__ == "__main__":
    unittest.main()
