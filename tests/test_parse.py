"""Deck-list parsing: the shapes Moxfield, MTGO, and Arena actually emit."""

import unittest

from parse_moxfield import parse


class TestCounts(unittest.TestCase):
    def test_plain_count(self):
        self.assertEqual(parse("1 Sol Ring"), [(1, "Sol Ring")])

    def test_x_suffix(self):
        self.assertEqual(parse("4x Lightning Bolt"), [(4, "Lightning Bolt")])

    def test_multi_digit(self):
        self.assertEqual(parse("12 Forest"), [(12, "Forest")])

    def test_count_is_an_int_not_a_string(self):
        (count, _), = parse("3 Brainstorm")
        self.assertIsInstance(count, int)


class TestDecorations(unittest.TestCase):
    def test_arena_set_and_collector_number(self):
        self.assertEqual(
            parse("1 Lightning Bolt (LEA) 161"), [(1, "Lightning Bolt")]
        )

    def test_arena_set_without_collector_number(self):
        self.assertEqual(parse("1 Lightning Bolt (LEA)"), [(1, "Lightning Bolt")])

    def test_moxfield_foil_flag(self):
        self.assertEqual(parse("1 Lightning Bolt *F*"), [(1, "Lightning Bolt")])

    def test_set_and_flag_together(self):
        self.assertEqual(
            parse("1 Lightning Bolt (LEA) 161 *F*"), [(1, "Lightning Bolt")]
        )

    def test_multiple_flags(self):
        self.assertEqual(parse("1 Lightning Bolt *F* *E*"), [(1, "Lightning Bolt")])

    def test_sideboard_prefix_is_stripped(self):
        self.assertEqual(parse("SB: 2 Counterspell"), [(2, "Counterspell")])

    def test_sideboard_prefix_is_case_insensitive(self):
        self.assertEqual(parse("sb: 2 Counterspell"), [(2, "Counterspell")])


class TestNamesThatLookLikeSyntax(unittest.TestCase):
    def test_split_card_is_not_a_comment(self):
        # "//" only starts a comment at the head of the line.
        self.assertEqual(parse("1 Fire // Ice"), [(1, "Fire // Ice")])

    def test_parenthetical_in_a_real_card_name_survives(self):
        # The (SET) group requires a single alphanumeric token, so a real
        # parenthetical with spaces in it is left on the name.
        self.assertEqual(
            parse("1 Erase (Not the Urza's Legacy One)"),
            [(1, "Erase (Not the Urza's Legacy One)")],
        )

    def test_comma_in_name(self):
        self.assertEqual(
            parse("1 Ayula, Queen Among Bears"), [(1, "Ayula, Queen Among Bears")]
        )

    def test_name_that_is_also_a_section_header_still_needs_a_count(self):
        # A bare "Deck" is a header; "1 Deck" is a card line.
        self.assertEqual(parse("1 Deck"), [(1, "Deck")])


class TestNoise(unittest.TestCase):
    def test_blank_lines_dropped(self):
        self.assertEqual(parse("\n\n1 Sol Ring\n\n"), [(1, "Sol Ring")])

    def test_slash_comment_dropped(self):
        self.assertEqual(parse("// a comment\n1 Sol Ring"), [(1, "Sol Ring")])

    def test_hash_comment_dropped(self):
        self.assertEqual(parse("# a comment\n1 Sol Ring"), [(1, "Sol Ring")])

    def test_section_headers_dropped(self):
        text = "Commander\nDeck\nSideboard:\nMAYBEBOARD\n1 Sol Ring"
        self.assertEqual(parse(text), [(1, "Sol Ring")])

    def test_empty_input(self):
        self.assertEqual(parse(""), [])

    def test_whitespace_only_input(self):
        self.assertEqual(parse("   \n\t\n"), [])


class TestUnparsed(unittest.TestCase):
    def test_unparsed_line_comes_back_with_a_none_count(self):
        self.assertEqual(parse("garbage line here"), [(None, "garbage line here")])

    def test_unparsed_keeps_the_stripped_raw_line(self):
        self.assertEqual(parse("   ???   "), [(None, "???")])

    def test_unparsed_is_not_silently_dropped(self):
        # The whole point of the (None, line) shape: a bad line is a miss, and
        # the caller has to be able to see it.
        self.assertEqual(len(parse("1 Sol Ring\nnonsense\n2 Brainstorm")), 3)

    def test_input_order_is_preserved_across_parsed_and_unparsed(self):
        text = "1 Sol Ring\nnonsense\n2 Brainstorm"
        self.assertEqual(
            parse(text),
            [(1, "Sol Ring"), (None, "nonsense"), (2, "Brainstorm")],
        )


if __name__ == "__main__":
    unittest.main()
