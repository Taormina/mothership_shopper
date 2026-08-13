"""The CLI's I/O contract: misses on stdout, everything human-readable on stderr.

These drive cart.main() through the real library with only mcp_call patched, so
the stdin -> stdout/stderr split is exercised end to end without a socket.
"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import cart


def search_hit(name, variant_id="v1", amount=100):
    return {
        "products": [
            {
                "title": f"{name} [Some Set]",
                "tags": ["Common"],
                "variants": [
                    {
                        "id": variant_id,
                        "title": "Near Mint",
                        "price": {"amount": amount, "currency": "USD"},
                        "availability": {"available": True},
                    }
                ],
            }
        ]
    }


def cart_ok(accepted):
    return {
        "id": "gid://shopify/Cart/abc",
        "continue_url": "https://example.myshopify.com/cart/c/abc?key=1",
        "expires_at": "2026-09-12T16:37:44Z",
        "currency": "USD",
        "totals": [{"type": "total", "amount": 100}],
        "line_items": [
            {"item": {"id": variant_id}, "quantity": quantity}
            for variant_id, quantity in accepted
        ],
        "messages": [],
    }


def run(deck, responses):
    """Run cart.main() over `deck`, answering each mcp_call from `responses`.

    Returns (exit_code, stdout, stderr).
    """
    queue = list(responses)

    def fake_call(tool, arguments, **kwargs):
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    out, err = io.StringIO(), io.StringIO()
    with patch("mothership.mcp_call", side_effect=fake_call), \
         patch("mothership.time.sleep"), \
         patch("sys.stdin", io.StringIO(deck)), \
         redirect_stdout(out), redirect_stderr(err):
        code = cart.main()
    return code, out.getvalue(), err.getvalue()


class TestHappyPath(unittest.TestCase):
    def test_stdout_carries_only_misses(self):
        deck = "1 Sol Ring\n1 Black Lotus\n"
        code, out, err = run(deck, [
            search_hit("Sol Ring"),
            {"products": []},               # Black Lotus: nothing available
            cart_ok([("v1", 1)]),
        ])
        self.assertEqual(code, 0)
        self.assertEqual(out, "1 Black Lotus\n")

    def test_the_cart_url_goes_to_stderr_never_stdout(self):
        code, out, err = run("1 Sol Ring\n", [search_hit("Sol Ring"), cart_ok([("v1", 1)])])
        self.assertIn("https://example.myshopify.com/cart/c/abc?key=1", err)
        self.assertNotIn("http", out)

    def test_reports_the_cart_id_so_a_test_run_can_be_cleaned_up(self):
        _, _, err = run("1 Sol Ring\n", [search_hit("Sol Ring"), cart_ok([("v1", 1)])])
        self.assertIn("gid://shopify/Cart/abc", err)
        self.assertIn("2026-09-12T16:37:44Z", err)

    def test_a_fully_resolved_deck_writes_nothing_to_stdout(self):
        code, out, _ = run("1 Sol Ring\n", [search_hit("Sol Ring"), cart_ok([("v1", 1)])])
        self.assertEqual(out, "")
        self.assertEqual(code, 0)

    def test_store_messages_are_surfaced(self):
        response = cart_ok([("v1", 1)])
        response["messages"] = [{"text": "Only 1 left"}]
        _, _, err = run("1 Sol Ring\n", [search_hit("Sol Ring"), response])
        self.assertIn("Only 1 left", err)


class TestBasicLands(unittest.TestCase):
    def test_basics_are_not_searched_and_not_missed(self):
        deck = "1 Sol Ring\n10 Forest\n8 Island\n"
        code, out, err = run(deck, [search_hit("Sol Ring"), cart_ok([("v1", 1)])])
        self.assertEqual(out, "")
        self.assertIn("skipped 2 basic lands", err)

    def test_basics_are_left_out_of_the_added_denominator(self):
        deck = "1 Sol Ring\n10 Forest\n"
        _, _, err = run(deck, [search_hit("Sol Ring"), cart_ok([("v1", 1)])])
        self.assertIn("added 1 of 1 cards", err)


class TestUnparsed(unittest.TestCase):
    def test_an_unparsed_line_echoes_raw_on_stdout(self):
        deck = "1 Sol Ring\nwhat even is this\n"
        code, out, _ = run(deck, [search_hit("Sol Ring"), cart_ok([("v1", 1)])])
        self.assertEqual(out, "what even is this\n")

    def test_unparsed_lines_hold_their_place_in_input_order(self):
        deck = "1 Black Lotus\nnonsense\n1 Mox Pearl\n"
        _, out, _ = run(deck, [
            {"products": []},
            {"products": []},
        ])
        self.assertEqual(out, "1 Black Lotus\nnonsense\n1 Mox Pearl\n")

    def test_an_unparsed_line_is_reported_as_a_miss_on_stderr(self):
        _, _, err = run("what even is this\n", [])
        self.assertIn("missed 1", err)


class TestFailurePaths(unittest.TestCase):
    def test_empty_stdin_exits_nonzero(self):
        code, out, err = run("", [])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("empty deck list", err)

    def test_whitespace_only_stdin_is_empty(self):
        code, _, _ = run("\n\n   \n", [])
        self.assertEqual(code, 1)

    def test_a_failed_search_becomes_a_miss_not_a_crash(self):
        from mothership import MothershipError

        deck = "1 Sol Ring\n1 Black Lotus\n"
        code, out, err = run(deck, [
            search_hit("Sol Ring"),
            MothershipError("search_catalog: HTTP 500"),
            cart_ok([("v1", 1)]),
        ])
        self.assertEqual(code, 0)
        self.assertEqual(out, "1 Black Lotus\n")
        self.assertIn("HTTP 500", err)

    def test_a_failed_cart_returns_the_entire_deck_basics_included(self):
        from mothership import MothershipError

        deck = "1 Sol Ring\n10 Forest\n1 Black Lotus\nnonsense\n"
        code, out, err = run(deck, [
            search_hit("Sol Ring"),
            {"products": []},
            MothershipError("create_cart: HTTP 500"),
        ])
        self.assertEqual(code, 1)
        # Nothing was bought, so nothing is off the buyer's list.
        self.assertEqual(out, "1 Sol Ring\n10 Forest\n1 Black Lotus\nnonsense\n")
        self.assertIn("cart creation failed", err)

    def test_a_deck_of_nothing_but_misses_still_exits_zero(self):
        code, out, err = run("1 Black Lotus\n", [{"products": []}])
        self.assertEqual(code, 0)
        self.assertEqual(out, "1 Black Lotus\n")
        self.assertIn("nothing could be added", err)


class TestNeverCallsForbiddenTools(unittest.TestCase):
    def test_only_search_catalog_and_create_cart_are_ever_called(self):
        deck = "1 Sol Ring\n1 Black Lotus\n10 Forest\n"
        called = []

        def fake_call(tool, arguments, **kwargs):
            called.append(tool)
            if tool == "search_catalog":
                return search_hit("Sol Ring") if "Sol" in json.dumps(arguments) else {"products": []}
            return cart_ok([("v1", 1)])

        with patch("mothership.mcp_call", side_effect=fake_call), \
             patch("mothership.time.sleep"), \
             patch("sys.stdin", io.StringIO(deck)), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            cart.main()

        self.assertEqual(called, ["search_catalog", "search_catalog", "create_cart"])
        self.assertNotIn("create_checkout", called)
        self.assertNotIn("cancel_cart", called)

    def test_one_create_cart_for_the_whole_deck(self):
        deck = "".join(f"1 Card {i}\n" for i in range(10))
        responses = [search_hit(f"Card {i}", variant_id=f"v{i}") for i in range(10)]
        responses.append(cart_ok([(f"v{i}", 1) for i in range(10)]))
        called = []

        def fake_call(tool, arguments, **kwargs):
            called.append(tool)
            return responses.pop(0)

        with patch("mothership.mcp_call", side_effect=fake_call), \
             patch("mothership.time.sleep"), \
             patch("sys.stdin", io.StringIO(deck)), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            cart.main()

        self.assertEqual(called.count("create_cart"), 1)


if __name__ == "__main__":
    unittest.main()
