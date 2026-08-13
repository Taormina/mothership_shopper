# mothership

Pipe a Magic deck list in, get back a cart at [mothershipatx.com](https://mothershipatx.com)
with everything they stock, and a list of what they don't so you can buy it
somewhere else.

Python 3, standard library only. Nothing to install.

## Run it

```
python3 cart.py < deck.txt > misses.txt
pbpaste | python3 cart.py > misses.txt
```

**stdout** is the miss list and nothing else — `1 Card Name` per line, formatted
to paste straight into Card Kingdom or Manapool bulk entry. That's why you
redirect it to a file.

**stderr** is everything you actually want to read: per-card progress, what it
picked, and the cart URL at the end. It stays on your terminal.

```
$ python3 cart.py < decks/bears.txt > misses.txt
resolving 6 lines
[1/6] Alpine Grizzly x1 -> Alpine Grizzly [Khans of Tarkir] (Near Mint) $0.25 [common]
[2/6] Argoth, Sanctum of Nature x1 -- no-match: nothing available
[3/6] Ashcoat Bear x1 -> Ashcoat Bear [Time Spiral] (Near Mint) $0.50 [common]
[4/6] Ayula, Queen Among Bears x1 -- no-match: nothing available
[5/6] Ayula's Influence x1 -- no-match: nothing available
[6/6] Balduvian Bears x1 -- no-match: nothing available
creating cart with 2 line items

added 2 of 6 cards -- $0.75 USD
missed 4 (on stdout):
  ...

cart: https://mothership-books-and-games-tx.myshopify.com/cart/c/hWNFc...
expires: 2026-09-12T20:50:46Z
cart id: gid://shopify/Cart/hWNFc...?key=fa96e0f9...
```

## Deck list format

Whatever Moxfield, MTGO, or Arena hands you. It copes with `4x Lightning Bolt`,
Arena's `(LEA) 161` suffixes, Moxfield's `*F*` flags, `SB:` prefixes, section
headers, and `//` or `#` comments.

Section headers are ignored, not obeyed — sideboard, maybeboard, and considering
all go in the cart. If a line comes down the pipe, it gets bought.

A line it can't parse is echoed back on stdout verbatim rather than guessed at.
It'll fail a bulk paste, which is the point: you'll notice.

## What it picks

Cheapest available printing, full stop. Ties break toward foil, then better
condition, then lower rarity. **There's no condition floor** — if the Damaged
copy is cheapest, that's what goes in the cart. Check the log if you care.

Basic lands are skipped. Snow-covered ones aren't.

## The cart URL

It opens Shopify's **checkout page**, not a cart page. That's just where
Shopify's handoff URL goes — nothing is purchased, and you approve payment
yourself like normal. Your existing storefront cart is untouched; this is a
separate cart object.

The cart lives 30 days. If you're testing and want to clean up after yourself,
the printed cart id can be cancelled out of band:

```
python3 -c "
import mothership as m
CART = 'gid://shopify/Cart/…?key=…'   # paste the full id, ?key= included
print(m.mcp_call('cancel_cart', {'id': CART})['ucp']['status'])
"
```

## Be nice to the store

Mothership is a small local game store. The tool searches one card at a time
with a delay between calls and backs off on rate limits — that's deliberate.
Don't parallelize it, and don't loop it over a hundred decks.

## Tests

```
python3 -m unittest discover
```

All offline — no network, no dependencies. If you're changing the selection or
reconciliation logic, these are the guardrails.

## Layout

| | |
|---|---|
| `cart.py` | the CLI — stdin in, misses out, cart URL on stderr |
| `mothership.py` | the library — resolution and cart building, importable |
| `parse_moxfield.py` | deck list parsing |
| `decks/` | sample lists |
| `SPEC.md` | why any of it works this way |
