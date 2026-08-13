"""Cart construction, reconciliation against what the store took, and reporting.

create_cart is never called for real here — every response is a hand-built
payload in the shape SPEC.md documents.
"""

import unittest
from unittest.mock import patch

from mothership import (
    Candidate,
    Resolution,
    build_cart,
    misses,
    resolve_cards,
)


def picked(name, variant_id, count=1, price=100):
    candidate = Candidate(
        variant_id=variant_id,
        product_title=name,
        variant_title="Near Mint",
        price=price,
        foil=False,
        condition_rank=0,
        rarity_rank=0,
    )
    return Resolution(count, name, "picked", pick=candidate)


def cart_response(accepted, **overrides):
    """accepted: [(variant_id, quantity)] the store says it took."""
    payload = {
        "id": "gid://shopify/Cart/abc",
        "continue_url": "https://example.myshopify.com/cart/c/abc?key=1",
        "expires_at": "2026-09-12T16:37:44Z",
        "currency": "USD",
        "totals": [
            {"type": "subtotal", "amount": 325},
            {"type": "total", "amount": 325},
        ],
        "line_items": [
            {
                "id": f"gid://shopify/CartLine/{i}",
                "item": {"id": variant_id},
                "quantity": quantity,
            }
            for i, (variant_id, quantity) in enumerate(accepted)
        ],
        "messages": [],
    }
    payload.update(overrides)
    return payload


class TestNothingToBuy(unittest.TestCase):
    def test_no_picks_makes_no_call(self):
        resolutions = [Resolution(1, "Plains", "skipped")]
        with patch("mothership.mcp_call") as call:
            cart = build_cart(resolutions)
        call.assert_not_called()
        self.assertEqual(cart.cart_id, "")
        self.assertEqual(cart.added, [])

    def test_no_picks_still_hands_back_every_input_line(self):
        resolutions = [
            Resolution(1, "Plains", "skipped"),
            Resolution(1, "Black Lotus", "no-match"),
        ]
        with patch("mothership.mcp_call"):
            cart = build_cart(resolutions)
        self.assertEqual(cart.resolutions, resolutions)


class TestRequestShape(unittest.TestCase):
    def test_sends_one_line_item_per_pick(self):
        resolutions = [picked("Sol Ring", "v1", count=2), picked("Brainstorm", "v2")]
        response = cart_response([("v1", 2), ("v2", 1)])
        with patch("mothership.mcp_call", return_value=response) as call:
            build_cart(resolutions)
        self.assertEqual(call.call_count, 1)
        tool, arguments = call.call_args[0]
        self.assertEqual(tool, "create_cart")
        self.assertEqual(
            arguments["cart"]["line_items"],
            [
                {"quantity": 2, "item": {"id": "v1"}},
                {"quantity": 1, "item": {"id": "v2"}},
            ],
        )

    def test_one_call_for_the_whole_deck(self):
        resolutions = [picked(f"Card {i}", f"v{i}") for i in range(20)]
        response = cart_response([(f"v{i}", 1) for i in range(20)])
        with patch("mothership.mcp_call", return_value=response) as call:
            build_cart(resolutions)
        self.assertEqual(call.call_count, 1)


class TestReconciliation(unittest.TestCase):
    def test_everything_accepted(self):
        resolutions = [picked("Sol Ring", "v1"), picked("Brainstorm", "v2")]
        response = cart_response([("v1", 1), ("v2", 1)])
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual(len(cart.added), 2)
        self.assertEqual(cart.rejected, [])
        self.assertEqual(misses(cart.resolutions), [])

    def test_a_dropped_line_becomes_an_error_miss(self):
        resolutions = [picked("Sol Ring", "v1"), picked("Black Lotus", "v2")]
        response = cart_response([("v1", 1)])  # v2 never came back
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual([r.name for r in cart.added], ["Sol Ring"])
        self.assertEqual([r.name for r in cart.rejected], ["Black Lotus"])
        self.assertEqual(cart.rejected[0].status, "error")
        self.assertEqual(cart.rejected[0].detail, "rejected by cart")
        self.assertEqual([r.name for r in misses(cart.resolutions)], ["Black Lotus"])

    def test_a_partial_fill_is_a_miss_not_a_partial_win(self):
        # No split-across-variants logic: if the winner cannot fill the count,
        # the card is a miss.
        resolutions = [picked("Sol Ring", "v1", count=4)]
        response = cart_response([("v1", 1)])
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual(cart.added, [])
        self.assertEqual(cart.rejected[0].detail, "cart accepted 1 of 4")

    def test_an_overfill_still_counts_as_added(self):
        resolutions = [picked("Sol Ring", "v1", count=1)]
        response = cart_response([("v1", 2)])
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual(len(cart.added), 1)

    def test_non_picked_lines_pass_through_untouched(self):
        resolutions = [
            Resolution(1, "Plains", "skipped"),
            picked("Sol Ring", "v1"),
            Resolution(1, "Black Lotus", "no-match"),
            Resolution(0, "garbage", "unparsed"),
        ]
        response = cart_response([("v1", 1)])
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual(
            [r.status for r in cart.resolutions],
            ["skipped", "picked", "no-match", "unparsed"],
        )

    def test_reconciled_list_keeps_input_order(self):
        resolutions = [picked(f"Card {i}", f"v{i}") for i in range(5)]
        response = cart_response([("v0", 1), ("v3", 1)])  # arbitrary store order
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual(
            [r.name for r in cart.resolutions],
            ["Card 0", "Card 1", "Card 2", "Card 3", "Card 4"],
        )


class TestSharedVariant(unittest.TestCase):
    """Two input lines can land on the same variant — the same card in the
    mainboard and the sideboard, say. Shopify merges those into one line, so
    accepted quantity is a pool, not a per-line answer."""

    def test_two_lines_cannot_both_bank_the_same_single_copy(self):
        resolutions = [picked("Sol Ring", "v1"), picked("Sol Ring", "v1")]
        response = cart_response([("v1", 1)])  # store only had one
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual(len(cart.added), 1)
        self.assertEqual(len(cart.rejected), 1)
        self.assertEqual(len(misses(cart.resolutions)), 1)

    def test_both_lines_win_when_the_store_has_enough(self):
        resolutions = [picked("Sol Ring", "v1"), picked("Sol Ring", "v1")]
        response = cart_response([("v1", 2)])
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual(len(cart.added), 2)
        self.assertEqual(cart.rejected, [])

    def test_a_line_that_cannot_be_filled_leaves_the_stock_for_one_that_can(self):
        # Line one wants 3 and cannot be filled, so it takes nothing; line two
        # wants 1 and the copy is still there for it.
        resolutions = [picked("Sol Ring", "v1", count=3), picked("Sol Ring", "v1", count=1)]
        response = cart_response([("v1", 1)])
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual([r.count for r in cart.added], [1])
        self.assertEqual([r.count for r in cart.rejected], [3])

    def test_three_lines_draw_down_the_pool_in_order(self):
        resolutions = [picked("Sol Ring", "v1") for _ in range(3)]
        response = cart_response([("v1", 2)])
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual(len(cart.added), 2)
        self.assertEqual(len(cart.rejected), 1)
        # The line left out is the last one, not an arbitrary one.
        self.assertEqual(cart.resolutions[2].status, "error")


class TestDoesNotMutateItsInput(unittest.TestCase):
    def test_the_callers_resolutions_are_left_alone(self):
        original = picked("Sol Ring", "v1")
        resolutions = [original]
        response = cart_response([])  # rejected
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart(resolutions)
        self.assertEqual(cart.rejected[0].status, "error")
        self.assertEqual(original.status, "picked")
        self.assertEqual(resolutions, [original])

    def test_building_twice_gives_the_same_answer(self):
        resolutions = [picked("Sol Ring", "v1"), picked("Black Lotus", "v2")]
        response = cart_response([("v1", 1)])
        with patch("mothership.mcp_call", return_value=response):
            first = build_cart(resolutions)
            second = build_cart(resolutions)
        self.assertEqual(
            [r.status for r in first.resolutions],
            [r.status for r in second.resolutions],
        )
        self.assertEqual(len(second.added), 1)


class TestCartFields(unittest.TestCase):
    def test_extracts_the_handoff_fields(self):
        with patch("mothership.mcp_call", return_value=cart_response([("v1", 1)])):
            cart = build_cart([picked("Sol Ring", "v1")])
        self.assertEqual(cart.cart_id, "gid://shopify/Cart/abc")
        self.assertEqual(cart.continue_url, "https://example.myshopify.com/cart/c/abc?key=1")
        self.assertEqual(cart.expires_at, "2026-09-12T16:37:44Z")
        self.assertEqual(cart.currency, "USD")

    def test_reads_total_not_subtotal(self):
        response = cart_response(
            [("v1", 1)],
            totals=[{"type": "subtotal", "amount": 100}, {"type": "total", "amount": 175}],
        )
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart([picked("Sol Ring", "v1")])
        self.assertEqual(cart.total, 175)

    def test_missing_totals_are_zero_not_a_crash(self):
        response = cart_response([("v1", 1)], totals=[])
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart([picked("Sol Ring", "v1")])
        self.assertEqual(cart.total, 0)

    def test_store_messages_are_carried_through(self):
        response = cart_response([("v1", 1)], messages=[{"text": "Only 1 left"}])
        with patch("mothership.mcp_call", return_value=response):
            cart = build_cart([picked("Sol Ring", "v1")])
        self.assertEqual(cart.messages, [{"text": "Only 1 left"}])

    def test_tolerates_a_response_with_nothing_in_it(self):
        with patch("mothership.mcp_call", return_value={}):
            cart = build_cart([picked("Sol Ring", "v1")])
        self.assertEqual(cart.cart_id, "")
        self.assertEqual(cart.currency, "USD")
        self.assertEqual(len(cart.rejected), 1)


class TestMissReporting(unittest.TestCase):
    def test_misses_skips_picked_and_skipped(self):
        resolutions = [
            picked("Sol Ring", "v1"),
            Resolution(1, "Plains", "skipped"),
            Resolution(1, "Black Lotus", "no-match"),
            Resolution(2, "Brainstorm", "error"),
            Resolution(0, "garbage", "unparsed"),
        ]
        self.assertEqual(
            [r.name for r in misses(resolutions)],
            ["Black Lotus", "Brainstorm", "garbage"],
        )

    def test_miss_line_is_bulk_entry_format(self):
        self.assertEqual(Resolution(1, "Sol Ring", "no-match").miss_line, "1 Sol Ring")
        self.assertEqual(Resolution(4, "Brainstorm", "error").miss_line, "4 Brainstorm")

    def test_an_unparsed_line_echoes_raw_with_no_invented_count(self):
        # A fabricated "1" would be data we do not have. The raw line fails a
        # bulk paste, which is the correct signal.
        resolution = Resolution(0, "some garbage line", "unparsed")
        self.assertEqual(resolution.miss_line, "some garbage line")
        self.assertNotIn("0 ", resolution.miss_line)


class TestResolveCards(unittest.TestCase):
    def test_returns_one_resolution_per_input_line_in_order(self):
        cards = [(1, "Plains"), (None, "garbage"), (1, "Island")]
        with patch("mothership.mcp_call") as call:
            resolutions = resolve_cards(cards, delay=0)
        self.assertEqual([r.status for r in resolutions], ["skipped", "unparsed", "skipped"])
        call.assert_not_called()

    def test_does_not_pace_lines_that_made_no_request(self):
        cards = [(1, "Plains"), (None, "garbage"), (1, "Forest")]
        with patch("mothership.time.sleep") as sleep:
            resolve_cards(cards, delay=0.5)
        sleep.assert_not_called()

    def test_paces_between_real_searches(self):
        cards = [(1, "Sol Ring"), (1, "Brainstorm")]
        with patch("mothership.mcp_call", return_value={"products": []}), \
             patch("mothership.time.sleep") as sleep:
            resolve_cards(cards, delay=0.5)
        sleep.assert_called_once_with(0.5)

    def test_never_sleeps_after_the_last_card(self):
        with patch("mothership.mcp_call", return_value={"products": []}), \
             patch("mothership.time.sleep") as sleep:
            resolve_cards([(1, "Sol Ring")], delay=0.5)
        sleep.assert_not_called()

    def test_empty_input(self):
        self.assertEqual(resolve_cards([], delay=0), [])


if __name__ == "__main__":
    unittest.main()
