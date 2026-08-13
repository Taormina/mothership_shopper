"""Name matching, variant ranking, and which printing wins.

Payload shapes here mirror what search_catalog actually returns: price as
integer minor units under `price.amount`, availability under
`availability.available`, condition and finish in the variant title, rarity in
the product tags.
"""

import unittest
from unittest.mock import patch

from mothership import (
    RARITY_ORDER,
    Resolution,
    candidates_for,
    condition_rank,
    is_foil,
    normalize,
    rarity_rank,
    resolve_card,
)


def variant(vid, title, amount, available=True):
    return {
        "id": vid,
        "title": title,
        "price": {"amount": amount, "currency": "USD"},
        "availability": {"available": available},
    }


def product(title, variants, tags=None):
    return {"title": title, "tags": tags or [], "variants": variants}


def best(name, products):
    """The candidate resolve_card would pick."""
    candidates = candidates_for(name, products)
    return min(candidates, key=lambda c: c.sort_key)


class TestNormalize(unittest.TestCase):
    def test_strips_set_brackets(self):
        self.assertEqual(normalize("Counterspell [Strixhaven Mystical Archive]"), "counterspell")

    def test_strips_collector_number_parens(self):
        self.assertEqual(normalize("Sol Ring (250) [Warhammer 40,000]"), "sol ring")

    def test_strips_stacked_parens(self):
        self.assertEqual(normalize("Sol Ring (0213) (213) (MSC)"), "sol ring")

    def test_lowercases_so_store_typos_still_match(self):
        # The catalog really does contain "Sol RIng [Foundations]".
        self.assertEqual(normalize("Sol RIng [Foundations]"), "sol ring")

    def test_collapses_interior_whitespace(self):
        self.assertEqual(normalize("Sol   Ring"), "sol ring")

    def test_keeps_commas_and_apostrophes(self):
        self.assertEqual(
            normalize("Ayula, Queen Among Bears [Modern Horizons]"),
            "ayula, queen among bears",
        )

    def test_plain_name_is_unchanged_but_lowered(self):
        self.assertEqual(normalize("Lightning Bolt"), "lightning bolt")


class TestConditionRank(unittest.TestCase):
    def test_orders_best_to_worst(self):
        ranks = [
            condition_rank(t)
            for t in ["Near Mint", "Lightly Played", "Moderately Played",
                      "Heavily Played", "Damaged"]
        ]
        self.assertEqual(ranks, sorted(ranks))
        self.assertEqual(ranks, [0, 1, 2, 3, 4])

    def test_is_case_insensitive(self):
        self.assertEqual(condition_rank("NEAR MINT"), 0)

    def test_matches_as_a_substring(self):
        self.assertEqual(condition_rank("Near Mint - Foil"), 0)

    def test_unknown_condition_sorts_last(self):
        self.assertEqual(condition_rank("Graded 9.5"), 5)
        self.assertGreater(condition_rank("Graded 9.5"), condition_rank("Damaged"))


class TestIsFoil(unittest.TestCase):
    def test_matches_the_no_dash_form(self):
        self.assertTrue(is_foil("Near Mint Foil"))

    def test_matches_the_dashed_form(self):
        # 481 of 750 sampled products use this one.
        self.assertTrue(is_foil("Near Mint - Foil"))

    def test_is_case_insensitive(self):
        self.assertTrue(is_foil("near mint foil"))

    def test_non_foil_is_false(self):
        self.assertFalse(is_foil("Near Mint"))
        self.assertFalse(is_foil("Damaged"))


class TestRarityRank(unittest.TestCase):
    def test_orders_best_to_worst(self):
        ranks = [rarity_rank([r]) for r in RARITY_ORDER]
        self.assertEqual(ranks, [0, 1, 2, 3])

    def test_is_case_insensitive(self):
        self.assertEqual(rarity_rank(["Mythic"]), 3)

    def test_finds_rarity_among_the_many_other_tags(self):
        tags = ["Alliances", "Aura", "Commander", "Common", "Normal", "White"]
        self.assertEqual(rarity_rank(tags), 0)

    def test_missing_rarity_sorts_last(self):
        self.assertEqual(rarity_rank(["Commander", "Green"]), 4)

    def test_tolerates_no_tags(self):
        self.assertEqual(rarity_rank(None), 4)
        self.assertEqual(rarity_rank([]), 4)


class TestCandidatesFor(unittest.TestCase):
    def test_matches_across_multiple_printings(self):
        products = [
            product("Sol Ring [Commander 2020]", [variant("v1", "Near Mint", 200)]),
            product("Sol Ring [Foundations]", [variant("v2", "Near Mint", 300)]),
        ]
        self.assertEqual(len(candidates_for("Sol Ring", products)), 2)

    def test_ignores_products_whose_name_is_merely_similar(self):
        # Search is semantic: asking for Balduvian Bears really does return
        # Balduvian Barbarians. Only an exact normalized title counts.
        products = [
            product("Balduvian Barbarians [Ninth Edition]", [variant("v1", "Near Mint", 25)]),
            product("Balduvian Hydra [Ice Age]", [variant("v2", "Near Mint", 50)]),
        ]
        self.assertEqual(candidates_for("Balduvian Bears", products), [])

    def test_drops_unavailable_variants(self):
        products = [
            product("Sol Ring", [
                variant("v1", "Near Mint", 200, available=False),
                variant("v2", "Damaged", 400, available=True),
            ])
        ]
        picked = candidates_for("Sol Ring", products)
        self.assertEqual([c.variant_id for c in picked], ["v2"])

    def test_drops_variants_with_no_price(self):
        bad = {"id": "v1", "title": "Near Mint", "availability": {"available": True}}
        self.assertEqual(candidates_for("Sol Ring", [product("Sol Ring", [bad])]), [])

    def test_drops_variants_with_no_id(self):
        bad = {
            "title": "Near Mint",
            "price": {"amount": 100},
            "availability": {"available": True},
        }
        self.assertEqual(candidates_for("Sol Ring", [product("Sol Ring", [bad])]), [])

    def test_tolerates_a_product_with_no_variants(self):
        self.assertEqual(candidates_for("Sol Ring", [{"title": "Sol Ring"}]), [])

    def test_tolerates_no_products(self):
        self.assertEqual(candidates_for("Sol Ring", []), [])
        self.assertEqual(candidates_for("Sol Ring", None), [])

    def test_carries_the_product_level_rarity_onto_every_variant(self):
        products = [
            product("Sol Ring", [variant("v1", "Near Mint", 200)], tags=["Uncommon"])
        ]
        self.assertEqual(candidates_for("Sol Ring", products)[0].rarity, "uncommon")


class TestSortOrder(unittest.TestCase):
    def test_price_beats_condition(self):
        # No condition floor: Damaged wins if it is cheaper.
        products = [
            product("Sol Ring", [
                variant("nm", "Near Mint", 500),
                variant("dmg", "Damaged", 100),
            ])
        ]
        self.assertEqual(best("Sol Ring", products).variant_id, "dmg")

    def test_foil_breaks_an_exact_price_tie(self):
        products = [
            product("Sol Ring [Commander 2020]", [variant("plain", "Near Mint", 200)]),
            product("Sol Ring [Foundations]", [variant("shiny", "Near Mint Foil", 200)]),
        ]
        self.assertEqual(best("Sol Ring", products).variant_id, "shiny")

    def test_foil_does_not_beat_a_lower_price(self):
        products = [
            product("Sol Ring [Commander 2020]", [variant("plain", "Near Mint", 199)]),
            product("Sol Ring [Foundations]", [variant("shiny", "Near Mint Foil", 200)]),
        ]
        self.assertEqual(best("Sol Ring", products).variant_id, "plain")

    def test_condition_breaks_a_price_and_foil_tie(self):
        products = [
            product("Sol Ring", [
                variant("played", "Heavily Played", 200),
                variant("mint", "Near Mint", 200),
            ])
        ]
        self.assertEqual(best("Sol Ring", products).variant_id, "mint")

    def test_rarity_breaks_everything_else(self):
        products = [
            product("Sol Ring [A]", [variant("mythic", "Near Mint", 200)], tags=["Mythic"]),
            product("Sol Ring [B]", [variant("common", "Near Mint", 200)], tags=["Common"]),
        ]
        self.assertEqual(best("Sol Ring", products).variant_id, "common")

    def test_untagged_rarity_loses_to_a_tagged_one(self):
        products = [
            product("Sol Ring [A]", [variant("untagged", "Near Mint", 200)], tags=[]),
            product("Sol Ring [B]", [variant("mythic", "Near Mint", 200)], tags=["Mythic"]),
        ]
        self.assertEqual(best("Sol Ring", products).variant_id, "mythic")


class TestDescribe(unittest.TestCase):
    def test_renders_price_as_dollars(self):
        products = [product("Sol Ring", [variant("v1", "Near Mint", 1750)], tags=["Rare"])]
        self.assertEqual(
            best("Sol Ring", products).describe(),
            "Sol Ring (Near Mint) $17.50 [rare]",
        )

    def test_marks_foil(self):
        products = [product("Sol Ring", [variant("v1", "Near Mint - Foil", 600)])]
        self.assertIn("Foil", best("Sol Ring", products).describe())

    def test_unknown_rarity_renders_as_a_question_mark(self):
        products = [product("Sol Ring", [variant("v1", "Near Mint", 25)], tags=[])]
        self.assertIn("[?]", best("Sol Ring", products).describe())


class TestResolveCardOffline(unittest.TestCase):
    """Paths that must never touch the network."""

    def test_basic_lands_are_skipped(self):
        for land in ["Plains", "Island", "Swamp", "Mountain", "Forest"]:
            with self.subTest(land=land), patch("mothership.mcp_call") as call:
                resolution = resolve_card(10, land)
                self.assertEqual(resolution.status, "skipped")
                call.assert_not_called()

    def test_basic_land_match_is_case_insensitive(self):
        self.assertEqual(resolve_card(1, "forest").status, "skipped")

    def test_a_skipped_basic_is_not_a_miss(self):
        self.assertFalse(resolve_card(1, "Island").is_miss)

    def test_snow_covered_basics_are_real_cards(self):
        with patch("mothership.mcp_call", return_value={"products": []}) as call:
            resolution = resolve_card(1, "Snow-Covered Plains")
            self.assertEqual(resolution.status, "no-match")
            call.assert_called_once()

    def test_a_none_count_is_an_unparsed_miss(self):
        with patch("mothership.mcp_call") as call:
            resolution = resolve_card(None, "garbage line here")
            self.assertEqual(resolution.status, "unparsed")
            self.assertTrue(resolution.is_miss)
            call.assert_not_called()


class TestResolveCardSearch(unittest.TestCase):
    def test_picks_the_cheapest_available_printing(self):
        payload = {"products": [
            product("Sol Ring [A]", [variant("cheap", "Damaged", 100)]),
            product("Sol Ring [B]", [variant("dear", "Near Mint", 900)]),
        ]}
        with patch("mothership.mcp_call", return_value=payload):
            resolution = resolve_card(1, "Sol Ring")
        self.assertEqual(resolution.status, "picked")
        self.assertEqual(resolution.pick.variant_id, "cheap")
        self.assertFalse(resolution.is_miss)

    def test_no_exact_match_is_a_no_match_miss(self):
        payload = {"products": [product("Sol Talisman", [variant("v1", "Near Mint", 100)])]}
        with patch("mothership.mcp_call", return_value=payload):
            resolution = resolve_card(1, "Sol Ring")
        self.assertEqual(resolution.status, "no-match")
        self.assertTrue(resolution.is_miss)

    def test_everything_sold_out_is_also_just_a_no_match(self):
        # Deliberately indistinguishable from "never carried": both mean the
        # buyer cannot get it here, and telling them apart costs a request.
        payload = {"products": [
            product("Sol Ring", [variant("v1", "Near Mint", 100, available=False)])
        ]}
        with patch("mothership.mcp_call", return_value=payload):
            self.assertEqual(resolve_card(1, "Sol Ring").status, "no-match")

    def test_an_empty_response_is_a_no_match(self):
        with patch("mothership.mcp_call", return_value={}):
            self.assertEqual(resolve_card(1, "Sol Ring").status, "no-match")

    def test_a_search_failure_becomes_an_error_miss_not_an_exception(self):
        from mothership import MothershipError

        with patch("mothership.mcp_call", side_effect=MothershipError("HTTP 500")):
            resolution = resolve_card(1, "Sol Ring")
        self.assertEqual(resolution.status, "error")
        self.assertIn("HTTP 500", resolution.detail)
        self.assertTrue(resolution.is_miss)

    def test_the_count_survives_onto_the_resolution(self):
        with patch("mothership.mcp_call", return_value={"products": []}):
            self.assertEqual(resolve_card(4, "Lightning Bolt").count, 4)

    def test_search_asks_for_one_page_of_fifty(self):
        with patch("mothership.mcp_call", return_value={"products": []}) as call:
            resolve_card(1, "Sol Ring")
        _, arguments = call.call_args[0]
        self.assertEqual(arguments["catalog"]["pagination"], {"limit": 50})
        self.assertEqual(arguments["catalog"]["query"], "Sol Ring")


class TestResolutionIsFrozen(unittest.TestCase):
    def test_a_resolution_cannot_be_rewritten_in_place(self):
        resolution = Resolution(1, "Sol Ring", "picked")
        with self.assertRaises(Exception):
            resolution.status = "error"


if __name__ == "__main__":
    unittest.main()
