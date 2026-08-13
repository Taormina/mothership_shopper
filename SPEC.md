# Mothership cart loader — implementation spec (v2)

## Objective

Read a Magic: the Gathering deck list on stdin. Put every card into a cart at
`mothershipatx.com` via the store's published commerce API. Return a cart the
buyer can open in a browser, plus a list of the cards that did not make it.

Target: macOS, current Python, `requests` acceptable.

**Never touch checkout, payment, or order placement.** The MCP endpoint exposes
`create_checkout` / `update_checkout` / `complete_checkout`. Do not call them.
Do not call `cancel_cart` or `cancel_checkout`. The deliverable stops at a
populated cart.

Note the wrinkle documented under [Browser handoff](#browser-handoff): we never
call a checkout tool, but the URL Shopify hands back for the buyer is a checkout
page. That is Shopify's handoff design, not a checkout call on our part. The
buyer still approves payment themselves.

### v1 scope, and what comes later

v1 is a command-line tool. A Flask web interface for other Mothership customers
is a later version and is **not** in scope here.

But do not architect it shut. Keep card resolution and cart construction in
importable functions that take a list of `(count, name)` and return structured
results. Confine stdin/stdout handling to a thin CLI layer. No module-level
state, no `print()` from inside resolution logic, no `sys.exit()` below the CLI
boundary.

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

### Verified end-to-end on 2026-08-13

The full path — search, select, build cart, get a browser URL — was exercised
live against the production store. It works. Everything below is observed
behavior, not inference.

`tools/list` requires no authentication and no agent profile. Plain curl returns
all 13 tool schemas.

| Tool | Required args | Role here |
|---|---|---|
| `search_catalog` | `meta`, `catalog` | find cards by name — **the only name-based lookup** |
| `create_cart` | `meta`, `cart` | build the cart, one call for the whole deck |
| `get_cart` | `meta`, `id` | verify contents |
| `lookup_catalog` | `meta`, `catalog` | **not usable here** — see below |
| `get_product` | `meta`, `catalog` | **not needed** — search returns full variant detail |
| everything else | — | **do not call** |

`create_cart` takes `cart.line_items[]`, each `{quantity, item: {id}}` where
`item.id` is a product variant GID (`gid://shopify/ProductVariant/…`).

Prices are integer minor units paired with a currency code:
`{"amount": 600, "currency": "USD"}` is $6.00.

---

## Agent profile: use Shopify's hosted fixture. Do not host anything.

Every `tools/call` requires a profile URI:

```json
"meta": {"ucp-agent": {"profile": "https://shopify.dev/ucp/agent-profiles/2026-04-08/valid-with-capabilities.json"}}
```

The store fetches that URL, validates it, and negotiates capabilities against
it. This is not authentication — there is no key, no OAuth, no per-user
identity. It is a capability handshake, and UCP is explicitly designed for
"permissionless onboarding."

**Shopify hosts public profile fixtures for exactly this purpose.** Use
`valid-with-capabilities.json` above: it declares `dev.ucp.shopping.cart`,
`.catalog.search`, and `.catalog.lookup`, which covers everything this tool
needs. It is served over HTTPS as `application/json` with
`Cache-Control: public, max-age=3600` and no redirects — fully compliant with
UCP's profile hosting rules.

Confirmed working against `mothershipatx.com`: `search_catalog` and
`create_cart` both return `status: "success"` with this profile. **No allowlist
gating was observed.** The v1 warning about businesses maintaining pre-approved
platform registries did not materialize here.

Source: [Agent profiles and UCP negotiation](https://shopify.dev/docs/agents/profiles)
and [Define your agent profile](https://shopify.dev/docs/agents/get-started/profile).

### The validator ladder, for debugging

Observed error responses, in the order the store checks them:

| Profile sent | Response |
|---|---|
| absent, or `ucp-agent` empty | `-32001 invalid_profile_url` — "Missing profile uri" |
| URL on an unreachable host | `-32001 profile_unreachable` — "Network error" |
| valid UCP JSON as `text/plain` | `-32001 profile_malformed` — "Invalid content type" |
| JSON, right content-type, no `ucp.version` | `-32001 version_unsupported` — "Missing ucp version" |

### If you ever do want your own profile

`ucp-profile.json` in this repo is a minimal, structurally valid platform
profile declaring only the three capabilities this tool uses. It is **not
required** and is not currently used.

The only reason to adopt it: `valid-with-capabilities.json` is a Shopify test
fixture, so it carries a standing risk of being changed or withdrawn, and it
declares capabilities we don't use (checkout, order, fulfillment). Self-hosting
removes that dependency at the cost of needing a public HTTPS host that serves
`application/json` with `Cache-Control: public, max-age≥60` and no redirects.
Not worth doing for v1.

---

## Behavior

### I/O

- **Input:** deck list on stdin. `cat deck.txt |` or `pbpaste |`. A file path
  argument must not be the primary interface.
- **stdout:** the miss list, as `1 Card Name` lines — pasteable directly into
  Card Kingdom or Manapool bulk entry. This gets piped to a file.
- **stderr:** the cart URL and progress logging.

`python3 cart.py < deck.txt > misses.txt` writes the miss file and still prints
the cart URL to the terminal. This holds; no better alternative was found.

### Resolution: one `search_catalog` call per card

**`lookup_catalog` cannot be used to resolve names.** It accepts product and
variant GIDs only, max 10 per request. There is no batch name lookup anywhere in
the API. The v1 assumption that it could batch the deck was wrong.

**`get_product` is not needed.** `search_catalog` already returns complete
variant detail inline — price, availability, condition, foil, and rarity all
arrive in the search response. No second hop.

So: one search call per card, then **one** `create_cart` call for the whole
deck. That is the request budget.

#### Pagination and payload size

`pagination.limit` defaults to 10. Observed behavior on "Lightning Bolt":

| limit | payload | exact-name matches |
|---|---|---|
| 50 | 845 KB | 6 |
| 100 | 1.6 MB | 6 |
| 250 | timed out (>45 s) | — |

Exact-name matches usually **saturate well before the limit** — relevance
ranking puts them first, and raising the limit past ~50 only adds unrelated
cards (Lightning Bolt → Negate, Spell Snare, etc.). `has_next_page` stays true
regardless; do not page until exhausted, you will download the catalog.

**Use `limit: 50` and take one page.** Budget ~500–850 KB per card; a 100-card
deck moves ~50–85 MB. That is a lot of bandwidth to pull from a small store —
see [Being a good citizen](#being-a-good-citizen).

#### No retries, no second opinions

`filters.available` defaults to true, which drops sold-out products wholesale. A
card the store stocks but is out of every printing of therefore looks identical
to one they never carried.

**That is fine. Do not chase the difference.** Both mean the buyer cannot get it
here, which is the only fact the miss list encodes. Distinguishing them costs a
second search per miss and buys nothing.

One search per card. One page. Declare the miss and move on.

### Selection

Find every product in the search result whose **normalized title exactly equals
the normalized card name**. Normalize by stripping `[Set Name]` brackets and
`(Borderless)`-style parens, trimming, lowercasing.

Store titles look like `Sol Ring (250) [Warhammer 40,000]`,
`Sol Ring (0213) (213) (MSC)`, `Counterspell [Strixhaven Mystical Archive]`.
Normalization handles all of these. Note the catalog contains typos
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

#### Where the sort fields actually live

The v1 spec was wrong about foil. Corrected, all confirmed in the UCP response:

| Field | Source | Notes |
|---|---|---|
| price | `variant.price.amount` | integer minor units |
| availability | `variant.availability.available` | boolean |
| condition | `variant.title` | substring match |
| foil | `variant.title` | substring `"foil"` |
| rarity | `product.tags` | `Common` / `Uncommon` / `Rare` / `Mythic` |

**Foil is a product-level split**, not a variant option — the store lists foil
and non-foil printings as separate products, each carrying all five conditions.
It then surfaces the finish redundantly in three places, and the variant title
format is **not consistent**:

- `Sol Ring [Commander 2020]` → variants `Near Mint` … `Damaged`, tag `Normal`
- `Sol RIng [Foundations]` → variants `Near Mint Foil` … , tag `Foil`
- 481 of 750 sampled products → `Near Mint - Foil` (with a dash)

Match the substring `"foil"` in `variant.title`, case-insensitively. Do not
match the literal `"Near Mint Foil"` — it is only one of two forms in the
catalog. The product tag `Foil`/`Normal` is a less reliable secondary signal
(101 tagged `Foil` in a sample where 481 products had foil variants).

**Rarity survives into UCP.** `product.tags` carries exactly the `RARITY_ORDER`
vocabulary. Keep rarity in the sort. (`variant.description.html` also contains
a `Rarity: Uncommon` string as a fallback, but the tag is cleaner.)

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
- `unparsed` — **the input line failed to parse.** A bad parse counts as a miss
  and must not be silently dropped to stderr the way `parse_moxfield.py` used to

stdout carries `<count> <name>`, undifferentiated — it exists to be pasted into
Card Kingdom or Manapool. The exception is `unparsed`, which is echoed as the
raw line: there is no trustworthy count to print, and inventing `1` would
fabricate data. It will fail a bulk-entry paste, which is the correct signal.

**If `create_cart` fails, the entire deck goes to stdout** — skipped basics
included. Nothing was bought, so the whole list is still outstanding, and the
buyer gets it all back rather than a list quietly missing the lands.

### Skip list

Skip the five basic lands — Plains, Island, Swamp, Mountain, Forest. Exact names
only; do not generalize to snow-covered or other variants. Not reported as
misses.

Do not filter by deck section. Sideboard, maybeboard, considering — if a name
comes down the pipe, it goes in the cart.

---

## Browser handoff

**Confirmed working.** `create_cart` returns a `continue_url`. Full response
shape:

```
id           gid://shopify/Cart/hWNFc79V8g2V7IxHAjL5ikRl?key=…
continue_url https://mothership-books-and-games-tx.myshopify.com/cart/c/…?key=…
expires_at   2026-09-12T16:37:44Z          (30 days)
currency     USD
totals       [{type: subtotal, amount: 325}, {type: total, amount: 325}]
line_items   [{id: gid://shopify/CartLine/…, item: {id, title, price, image_url}, quantity, totals}]
messages     []
```

Opening `continue_url` in a browser was verified to carry the items: it 302s
three times and lands on `https://mothershipatx.com/checkouts/cn/<token>` —
`<title>Checkout - Mothership ATX</title>` — with the correct item and price
rendered.

Two things follow, and both matter:

**1. It lands on checkout, not `/cart`.** We never call `create_checkout`; this
is where Shopify's own handoff URL goes. Buyer approval for payment is still
required and still happens in their browser. But do not describe this to a buyer
as "your cart is ready" — they will be looking at a checkout page.

**2. It does not touch the buyer's existing storefront cart.** Verified: after
following `continue_url` with a cookie jar, `/cart.js` still reported
`item_count: 0`. The agent cart is a separate server-side object with its own
ID. Nothing pre-existing is clobbered, which is all the non-destructive
requirement ever needed to mean.

### The permalink alternative

Every variant in a search response also carries `checkout_url`, a classic
Shopify cart permalink (`/cart/<variant_id>:<qty>`). That form accepts
comma-separated items, so a whole deck fits in one URL, and it lands on `/cart`
rather than checkout.

**Prefer `create_cart` anyway.** It is the better contract: a real server-side
cart object with an ID, computed totals, per-line validation `messages`, and an
explicit `expires_at`. The permalink is a URL you construct and hope about — no
confirmation that a variant resolved, no totals, no way to verify the result
short of loading the page.

Keep the permalink in your back pocket for exactly one scenario: if landing the
buyer on checkout instead of a cart page turns out to be a real UX problem. It
is a legitimate mechanism — it is the same request a human clicking "add to
cart" makes, at a store whose purpose is taking orders. It just isn't the
cleaner tool, and we have the cleaner tool.

---

## Being a good citizen

Mothership is a small local game store, not a hyperscaler. The MCP endpoint is
rate-limited per IP and `agents.md` says to back off on 429.

- **Sequential, never concurrent.** One search at a time.
- **Real backoff** on 429 — exponential, with a ceiling, and honor `Retry-After`
  if present.
- **Do not paginate, do not retry.** Exactly one search per card, `limit: 50`.
  See the payload table above; the bandwidth is nontrivial and it is theirs,
  not ours.
- **Do not re-run against production to test.** Cache a search response to disk
  and develop the selection logic against the fixture. The catalog is not going
  to change under you mid-afternoon.
- **One `create_cart` per run.** Never one per card.
- **Clean up test carts.** Abandoned carts are real rows in their store. Print
  the cart id (`cart.py` does) so a test run can be cancelled afterward.

No 429 was hit during validation, but validation was a few dozen calls, not a
few hundred. Assume a 100-card deck will find the limit.

---

## Code

**`cart.py`** — the CLI. Reads stdin, writes the miss list to stdout and
everything human-readable to stderr. Thin: parse, resolve, build, report.

**`mothership.py`** — the library. `resolve_cards()` takes `[(count, name)]` and
returns `Resolution` objects; `build_cart()` takes those and returns a
`CartResult`. No printing, no `sys.exit`, no module-level mutable state —
progress goes through an optional `log` callable so the caller picks the
destination. This is the layer the future Flask app imports.

It does **not** implement `cancel_cart`. Cancelling test carts is a maintenance
chore, done out of band; the tool itself has no business deleting carts.

**`parse_moxfield.py`** — reads a Moxfield/MTGO/Arena plain-text export. Handles
section headers, `Nx` syntax, Arena `(SET) 123` suffixes, Moxfield `*F*` flags,
`SB:` prefixes, `//` and `#` comments. Kept as-is except for the one required
change: `parse()` now returns `(cards, unparsed)` instead of printing skipped
lines to stderr, so bad lines can become misses.

**`build_bookmarklet.py`** — the v0 solution, superseded. Generates a bookmarklet
that scrapes `/search?q=` with `DOMParser` and POSTs to `/cart/add.js`. It still
works, but it depends on theme-specific DOM selectors
(`#product-grid li.grid__item`, `.card__heading a`) that break whenever the store
changes themes, and the store publishes a real API with schemas instead.

Its `CONDITION_ORDER` / `RARITY_ORDER` / normalization config was validated
against the live catalog and carried over intact. Its sort had no foil term; the
port adds one. Its single-card mode is dead and was not ported.

**`ucp-profile.json`** — unused. See
[If you ever do want your own profile](#if-you-ever-do-want-your-own-profile).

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

## Still unknown

Nothing blocking. One thing to watch during implementation:

**Rate limits.** No 429 observed in a few dozen calls. A 100-card deck is ~100
sequential searches and ~50–85 MB. Find the ceiling, back off properly.
