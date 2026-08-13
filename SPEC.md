# Mothership cart loader — implementation spec

## Objective

Read a Magic: the Gathering deck list on stdin. Put every card into a cart at
`mothershipatx.com` via the store's published commerce API. Return a cart the
buyer can open in a browser, plus a list of the cards that did not make it.

Target: macOS, current Python. Stdlib only — no third-party dependencies.

**Never touch checkout, payment, or order placement.** The MCP endpoint exposes
`create_checkout` / `update_checkout` / `complete_checkout`. Do not call them.
Do not call `cancel_cart` or `cancel_checkout`. The deliverable stops at a
populated cart.

### v1 scope, and what comes later

v1 is a command-line tool. A Flask web interface for other Mothership customers
is a later version and is **not** in scope here.

But do not architect it shut. Keep card resolution and cart construction in
importable functions that take a list of `(count, name)` and return structured
results. Confine stdin/stdout handling to a thin CLI layer. No module-level
state, no `print()` from inside resolution logic, no `sys.exit()` below the CLI
boundary, and nothing in the library mutates its arguments.

---

## Route: UCP over MCP. Not HTML scraping.

The store publishes machine-readable agent instructions at
`https://mothershipatx.com/agents.md` and implements the Universal Commerce
Protocol. Use it. It is a real API contract with schemas; the alternative is DOM
selectors that break on a theme update.

**Endpoint:** `POST https://mothershipatx.com/api/ucp/mcp`
**Headers:** `Content-Type: application/json`,
`Accept: application/json, text/event-stream`
**Payload:** JSON-RPC 2.0

`tools/list` requires no authentication and no agent profile. Plain curl returns
all 13 tool schemas — use it to re-check argument shapes rather than guessing.

| Tool | Required args | Role here |
|---|---|---|
| `search_catalog` | `meta`, `catalog` | find cards by name — **the only name-based lookup** |
| `create_cart` | `meta`, `cart` | build the cart, one call for the whole deck |
| `get_cart` | `meta`, `id` | verify contents |
| `lookup_catalog` | `meta`, `catalog` | **not usable here** — takes product and variant GIDs only, max 10 per request. There is no batch name lookup anywhere in the API |
| `get_product` | `meta`, `catalog` | **not needed** — search returns full variant detail inline |
| everything else | — | **do not call** |

`create_cart` takes `cart.line_items[]`, each `{quantity, item: {id}}` where
`item.id` is a product variant GID (`gid://shopify/ProductVariant/…`).

Prices are integer minor units paired with a currency code:
`{"amount": 600, "currency": "USD"}` is $6.00.

### Agent profile: use Shopify's hosted fixture. Do not host anything.

Every `tools/call` requires a profile URI:

```json
"meta": {"ucp-agent": {"profile": "https://shopify.dev/ucp/agent-profiles/2026-04-08/valid-with-capabilities.json"}}
```

The store fetches that URL, validates it, and negotiates capabilities against
it. This is not authentication — there is no key, no OAuth, no per-user
identity. It is a capability handshake, and UCP is explicitly designed for
"permissionless onboarding." No allowlist gating was observed.

The one standing risk: `valid-with-capabilities.json` is a Shopify *test
fixture*, so it could be changed or withdrawn. If it ever stops validating, the
fix is to self-host a minimal profile declaring `dev.ucp.shopping.cart`,
`.catalog.search`, and `.catalog.lookup` — any public HTTPS host that serves
`application/json` with `Cache-Control: public, max-age≥60` and no redirects.

Source: [Agent profiles and UCP negotiation](https://shopify.dev/docs/agents/profiles).

---

## Behavior

### I/O

- **Input:** deck list on stdin. `cat deck.txt |` or `pbpaste |`. A file path
  argument must not be the primary interface.
- **stdout:** the miss list, as `1 Card Name` lines — pasteable directly into
  Card Kingdom or Manapool bulk entry.
- **stderr:** the cart URL and progress logging.

`python3 cart.py < deck.txt > misses.txt` captures the miss list and still
prints the cart URL to the terminal.

### Resolution: one `search_catalog` call per card

`search_catalog` returns complete variant detail inline — price, availability,
condition, foil, and rarity all arrive in the search response. No second hop.

So: one search call per card, then **one** `create_cart` call for the whole
deck. That is the request budget.

#### Search behavior and payload size

**Search is semantic, not lexical.** It returns loosely related cards and will
omit an exact name entirely. Measured against the live store:

| Query | Products | Exact matches | Payload |
|---|---|---|---|
| `Alpine Grizzly` | 1 | 1 | 13 KB |
| `Balduvian Bears` | 5 | 0 | 33 KB |
| `Ayula, Queen Among Bears` | 5 | 0 | 49 KB |
| `Sol Ring` | 33 | 2 | 302 KB |

Asking for "Ayula, Queen Among Bears" returns *Uril, the Miststalker* and *Fire
Lord Azula*. Asking for "Balduvian Bears" returns *Balduvian Barbarians* and
*Balduvian Hydra*. **This is why exact normalized title matching is mandatory**
— you cannot trust position or relevance rank to mean anything.

`has_next_page` was `false` on every query measured. **Use `limit: 50` and take
one page.** Raising the limit only pulls more unrelated cards; the search
relevance decides the outcome long before the limit does. Budget roughly
10–50 KB per card, ~300 KB for a heavily reprinted one — a 100-card deck moves
single-digit MB, a few tens of MB at worst.

#### No retries, no second opinions

`filters.available` defaults to true, which drops sold-out products wholesale.
A card the store stocks but is out of every printing of therefore looks
identical to one they never carried. Verified: the store carries six printings
of Ayula and two of Balduvian Bears, all sold out, and none appear in a UCP
search.

**That is fine. Do not chase the difference.** Both mean the buyer cannot get it
here, which is the only fact the miss list encodes. Distinguishing them costs a
second search per miss and buys nothing.

One search per card. One page. Declare the miss and move on.

### Selection

Find every product in the search result whose **normalized title exactly equals
the normalized card name**. Normalize by stripping `[Set Name]` brackets and
`(Borderless)`-style parens, collapsing whitespace, trimming, lowercasing.

Store titles look like `Sol Ring (250) [Warhammer 40,000]`,
`Sol Ring (0213) (213) (MSC)`, `Counterspell [Strixhaven Mystical Archive]`.
Normalization handles all of these. The catalog contains typos
(`Sol RIng [Foundations]`) — lowercasing rescues that one, but exact matching is
brittle to store-side spelling errors. Accept that.

Flatten variants across all matched printings, discard unavailable, sort
ascending by:

1. **price** — `variant.price.amount`, always dominant
2. **foil** — foil preferred; breaks exact price ties only
3. **condition** — `["near mint", "lightly played", "moderately played",
   "heavily played", "damaged"]`, substring-matched case-insensitively; no match
   sorts last. No condition floor: Damaged is fine if it wins on price.
4. **rarity** — `["common", "uncommon", "rare", "mythic"]`; no match sorts last.

Take the first.

#### Where the sort fields live

| Field | Source | Notes |
|---|---|---|
| price | `variant.price.amount` | integer minor units |
| availability | `variant.availability.available` | boolean |
| condition | `variant.title` | substring match |
| foil | `variant.title` | substring `"foil"` |
| rarity | `product.tags` | `Common` / `Uncommon` / `Rare` / `Mythic` |

**Foil is a product-level split**, not a variant option — the store lists foil
and non-foil printings as separate products, each carrying all five conditions.
It then surfaces the finish redundantly, and the variant title format is **not
consistent**:

- `Sol Ring [Commander 2020]` → variants `Near Mint` … `Damaged`, tag `Normal`
- `Sol RIng [Foundations]` → variants `Near Mint Foil` … , tag `Foil`
- 481 of 750 sampled products → `Near Mint - Foil` (with a dash)

Match the substring `"foil"` in `variant.title`, case-insensitively. Do not
match the literal `"Near Mint Foil"` — it is only one of two forms in the
catalog. The product tag `Foil`/`Normal` is a less reliable secondary signal
(101 tagged `Foil` in a sample where 481 products had foil variants).

Rarity survives into UCP: `product.tags` carries exactly the `RARITY_ORDER`
vocabulary.

Because foil is a product-level split and foil printings are near-universally
priced above their non-foil twins, the foil tiebreak at rank 2 will almost never
fire. Keep it; it costs nothing.

### Quantity

Use the count from the parsed input, as one line item. **Do not build
split-across-variants logic.** If the winning variant cannot fill the count, the
card is a miss. In practice this is a singleton format and counts are ~always 1.

### Misses

Mandatory output. A card is a miss if:

- `no-match` — nothing available under that exact name. Sold out and never
  carried are the same outcome; do not distinguish them
- `error` — the search failed, or the cart rejected the line
- `unparsed` — the input line failed to parse. A bad parse is a miss, not noise,
  and must not be silently dropped

stdout carries `<count> <name>`, undifferentiated — it exists to be pasted into
Card Kingdom or Manapool. The exception is `unparsed`, which is echoed as the
raw line: there is no trustworthy count to print, and inventing `1` would
fabricate data. It will fail a bulk-entry paste, which is the correct signal.

**If `create_cart` fails, the entire deck goes to stdout** — skipped basics
included. Nothing was bought, so the whole list is still outstanding, and the
buyer gets it all back rather than a list quietly missing the lands.

#### Reconciling what the store took

`create_cart` returns the lines it accepted. Shopify **merges duplicate lines**,
so accepted quantity is a pool per variant, not a per-line answer — two input
lines can land on the same variant (the same card in the mainboard and the
sideboard). Draw from that pool in input order. A line that cannot be filled
takes nothing, leaving the stock for a later line that fits. Two lines must
never both bank the same copies.

### Skip list

Skip the five basic lands — Plains, Island, Swamp, Mountain, Forest. Exact names
only; do not generalize to snow-covered or other variants. Not reported as
misses, and not counted in the "added N of M" denominator.

Do not filter by deck section. Sideboard, maybeboard, considering — if a name
comes down the pipe, it goes in the cart.

---

## Browser handoff

`create_cart` returns a `continue_url`. Response shape:

```
id           gid://shopify/Cart/hWNFc79V8g2V7IxHAjL5ikRl?key=…
continue_url https://mothership-books-and-games-tx.myshopify.com/cart/c/…?key=…
expires_at   2026-09-12T16:37:44Z          (30 days)
currency     USD
totals       [{type: subtotal, amount: 325}, {type: total, amount: 325}]
line_items   [{id: gid://shopify/CartLine/…, item: {id, title, price, image_url}, quantity, totals}]
messages     []
```

Two things follow, and both matter:

**1. It lands on checkout, not `/cart`.** Following `continue_url` 302s three
times to `https://mothershipatx.com/checkouts/cn/<token>`. We never call
`create_checkout`; this is where Shopify's own handoff URL goes. Buyer approval
for payment is still required and still happens in their browser. But do not
describe this to a buyer as "your cart is ready" — they will be looking at a
checkout page.

**2. It does not touch the buyer's existing storefront cart.** Verified: after
following `continue_url` with a cookie jar, `/cart.js` still reported
`item_count: 0`. The agent cart is a separate server-side object with its own
ID. Nothing pre-existing is clobbered.

If landing on checkout ever becomes a real UX problem, every variant in a search
response also carries `checkout_url`, a classic Shopify cart permalink
(`/cart/<variant_id>:<qty>`) that accepts comma-separated items and lands on
`/cart`. It is a worse contract — no server-side cart object, no totals, no
per-line validation, no way to verify the result short of loading the page — so
prefer `create_cart` unless that specific problem shows up.

---

## Being a good citizen

Mothership is a small local game store, not a hyperscaler. The MCP endpoint is
rate-limited per IP and `agents.md` says to back off on 429.

- **Sequential, never concurrent.** One search at a time, with a delay between
  calls that actually happened — basics and unparsed lines owe the store nothing.
- **Real backoff** on 429 and 5xx — exponential, capped attempts, honoring
  `Retry-After` when it is longer than our own wait. A 4xx is the store's
  considered answer; do not retry it.
- **Do not paginate, do not retry a search.** Exactly one per card, `limit: 50`.
- **Do not re-run against production to test.** The test suite is entirely
  offline. Adding a live call to it is a bug.
- **One `create_cart` per run.** Never one per card.
- **Clean up test carts.** Abandoned carts are real rows in their store. `cart.py`
  prints the cart id so a test run can be cancelled out of band.

No 429 has been observed, but validation has only ever been a few dozen calls.
Assume a 100-card deck will find the limit.

---

## Code

**`cart.py`** — the CLI. Reads stdin, writes the miss list to stdout and
everything human-readable to stderr. Thin: parse, resolve, build, report.

**`mothership.py`** — the library. `resolve_cards()` takes `[(count, name)]` and
returns frozen `Resolution` objects; `build_cart()` takes those and returns a
`CartResult`. No printing, no `sys.exit`, no module-level mutable state, and no
mutation of its arguments — `build_cart` reports through `CartResult.resolutions`
(same order, rejected picks swapped for new `error` entries) rather than
rewriting the caller's list, so it is safe to call twice. Progress goes through
an optional `log` callable so the caller picks the destination. This is the
layer the future Flask app imports.

It does **not** implement `cancel_cart`. Cancelling test carts is a maintenance
chore, done out of band; the tool itself has no business deleting carts.

**`parse_moxfield.py`** — reads a Moxfield/MTGO/Arena plain-text export. Handles
section headers, `Nx` syntax, Arena `(SET) 123` suffixes, Moxfield `*F*` flags,
`SB:` prefixes, `//` and `#` comments. `parse()` returns a single ordered list of
`(count, name)`; a line that matched nothing comes back as `(None, raw_line)` so
it can become an `unparsed` miss in input order.

**`decks/`** — sample deck lists for manual runs.

## Tests

`python3 -m unittest discover` from the repo root. Stdlib `unittest`, no
dependencies, and **no network** — every response is a hand-built payload in the
shapes documented above.

- `tests/test_parse.py` — deck-list syntax, including names that look like
  syntax (`Fire // Ice`) and the unparsed passthrough
- `tests/test_selection.py` — normalization, condition/foil/rarity ranking,
  candidate filtering, and the four-term sort
- `tests/test_cart.py` — reconciliation, the shared-variant pool, and the
  guarantee that `build_cart` leaves its input alone
- `tests/test_transport.py` — response unwrapping, malformed-payload handling,
  and backoff
- `tests/test_cli.py` — the stdout/stderr split, exit codes, and that no tool
  beyond `search_catalog` and `create_cart` is ever called

---

## Out of scope

Not requested. Do not build:

- checkout, payment, or anything past cart population
- the Flask web interface (later version)
- splitting an order across multiple variants
- inventory count lookups
- price ceilings, budget caps, or comparison against any reference price source
- dry-run mode
- clearing or mutating pre-existing cart contents
- pagination past the first search page
- a fallback path — UCP is open and works; there is nothing to fall back from
