#!/usr/bin/env python3
"""
Load a Magic: the Gathering deck list into a cart at mothershipatx.com.

    python3 cart.py < deck.txt > misses.txt
    pbpaste | python3 cart.py > misses.txt

stdin   deck list (Moxfield/MTGO/Arena plain text)
stdout  the miss list, as "<count> <name>" lines — paste straight into
        Card Kingdom or Manapool bulk entry
stderr  the cart URL and progress logging

The cart URL opens Shopify's checkout page with the deck already loaded. Nothing
is purchased; the buyer approves payment themselves. Their existing storefront
cart is untouched.
"""

import sys

from mothership import MothershipError, build_cart, misses, resolve_cards
from parse_moxfield import parse


def log(message):
    print(message, file=sys.stderr)


def main():
    cards, unparsed = parse(sys.stdin.read())

    if not cards and not unparsed:
        log("empty deck list on stdin")
        return 1

    log(f"resolving {len(cards)} cards")
    resolutions = resolve_cards(cards, log=log)

    try:
        cart = build_cart(resolutions, log=log)
    except MothershipError as exc:
        log(f"\ncart creation failed: {exc}")
        # Nothing made it into a cart, so the whole list is still outstanding.
        # Emit all of it — skips included. The run failed; hand back everything.
        for count, name in cards:
            print(f"{count} {name}")
        for line in unparsed:
            print(line)
        return 1

    all_misses = misses(resolutions)

    # stdout: the miss list, and nothing else.
    for resolution in all_misses:
        print(f"{resolution.count} {resolution.name}")
    for line in unparsed:
        print(line)

    # stderr: everything a human wants to read.
    log("")
    if cart.added:
        log(f"added {len(cart.added)} of {len(cards)} cards -- ${cart.total / 100:.2f} {cart.currency}")
    else:
        log("nothing could be added to a cart")

    if all_misses or unparsed:
        log(f"missed {len(all_misses) + len(unparsed)} (on stdout):")
        for resolution in all_misses:
            log(f"  {resolution.name} -- {resolution.status}: {resolution.detail}")
        for line in unparsed:
            log(f"  {line!r} -- could not parse")

    for message in cart.messages:
        log(f"store message: {message}")

    if cart.continue_url:
        log("")
        log(f"cart: {cart.continue_url}")
        if cart.expires_at:
            log(f"expires: {cart.expires_at}")
        if cart.cart_id:
            log(f"cart id: {cart.cart_id}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
