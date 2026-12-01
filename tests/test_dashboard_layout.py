import unittest

from my_fedora_center.dashboard_insights import card_placements, tile_placements
from my_fedora_center.settings import CHOICES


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
        self.assertEqual(tile_placements(("cpu", "memory"), "wide"), [("cpu", 0, 0, 1, 1), ("memory", 1, 0, 1, 1)])
        self.assertEqual(tile_placements(("cpu", "memory", "battery"), "narrow")[-1], ("battery", 0, 1, 2, 1))
        self.assertEqual(tile_placements((), "wide"), [])


if __name__ == "__main__":
    unittest.main()
