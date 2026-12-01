"""Cards side by side: how many columns a width gets, and that no line is left with a hole."""
import unittest

from my_fedora_center.design_system import card_columns, card_lines


class CardColumnTests(unittest.TestCase):
    def test_as_many_columns_as_fit_at_the_least_width_and_never_more_than_asked(self):
        self.assertEqual(card_columns(1600, 2, most=2, least_width=340, spacing=16), 2)
        self.assertEqual(card_columns(696, 2, most=2, least_width=340, spacing=16), 2)   # exactly two cards and one gap
        self.assertEqual(card_columns(695, 2, most=2, least_width=340, spacing=16), 1)
        self.assertEqual(card_columns(3000, 4, most=4, least_width=200, spacing=16), 4)
        self.assertEqual(card_columns(3000, 3, most=4, least_width=200, spacing=16), 3)  # no more columns than cards
        self.assertEqual(card_columns(700, 4, most=4, least_width=200, spacing=16), 2)   # room for three, but three and one would orphan a card: two and two

    def test_a_very_narrow_or_empty_row_still_has_one_column(self):
        self.assertEqual(card_columns(0, 3, most=3, least_width=340, spacing=16), 1)
        self.assertEqual(card_columns(-5, 3, most=3, least_width=340, spacing=16), 1)
        self.assertEqual(card_columns(800, 0, most=3, least_width=340, spacing=16), 1)

    def test_every_card_is_placed_and_a_short_last_line_shares_the_full_width(self):
        self.assertEqual(card_lines(4, 4), [4])
        self.assertEqual(card_lines(4, 3), [3, 1])   # the one left over takes the whole line, not a third of it
        self.assertEqual(card_lines(5, 2), [2, 2, 1])
        self.assertEqual(card_lines(3, 1), [1, 1, 1])
        for cards in range(1, 9):
            for columns in range(1, 5): self.assertEqual(sum(card_lines(cards, columns)), cards)


if __name__ == "__main__":
    unittest.main()
