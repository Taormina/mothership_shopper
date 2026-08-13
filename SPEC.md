# Mothership cart loader — implementation spec (v1)

## Objective

Read a Magic: the Gathering deck list on stdin. Put every card into a cart at
`mothershipatx.com` via the store's published commerce API. Return a cart the
buyer can open in a browser, plus a list of the cards that did not make it.

Target: macOS, current Python, `requests` acceptable.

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

### Verified on 2026-08-13

`tools/list` requires **no authentication and no agent profile**. Plain curl
returns all 13 tool schemas. Confirm this still holds and read the live schemas
rather than trusting the summary below.

| Tool | Required args | Role here |
|---|---|---|
| `search_catalog` | `meta`, `catalog` | find cards by name |
| `lookup_catalog` | `meta`, `catalog` | batch lookup by identifier |
| `get_product` | `meta`, `catalog` | full detail for one product |
| `create_cart` | `meta`, `cart` | build the cart |
| `update_cart` | `meta`, `cart`, `id` | add to existing cart |
| `get_cart` | `meta`, `id` | verify contents |
| everything else | — | **do not call** |

`create_cart` takes `cart.line_items[]`, each `{quantity, item: {id}}` where
`item.id` is a product variant ID.

`search_catalog` takes `catalog.query`, plus optional `filters.available`
(defaults true), `filters.price.{min,max}`, `pagination.{cursor,limit}`, and
`context.{address_country, currency, language}`.

Prices are integer minor units paired with a currency code:
`{"amount": 600, "currency": "USD"}` is $6.00.

---

## Prerequisite: host a UCP platform profile

Every `tools/call` requires:

```json
"meta": {"ucp-agent": {"profile": "https://<your-host>/ucp-profile.json"}}
```

The store fetches and validates that URL. Two failure modes were observed live,
which pin down what the validator actually checks:

| Profile served | Response |
|---|---|
| URL with no UCP document | `-32001 profile_unreachable` |
| Valid UCP JSON as `text/plain` | `-32001 profile_malformed: Invalid content type` |

So: **publicly fetchable over HTTPS, `Content-Type: application/json`, valid UCP
platform-profile structure.** No API key, no OAuth, no per-user identity. The
tool itself is the "platform" — publish one static file at one stable URL and
every install points at it.

Per UCP Profile Requirements → Hosting, also comply with:

- no 3xx redirects on the profile URL
- `Cache-Control: public, max-age=60` or greater
- never `private`, `no-store`, or `no-cache`
- stable URL, no per-session or per-transaction content

(Missing `Cache-Control` did not itself trigger rejection in testing — the
request failed earlier, on content-type. Comply anyway; the spec requires it and
enforcement may tighten.)

This profile got as far as the content-type check and is a reasonable starting
structure:

```json
{"ucp":{"version":"2026-04-08",
 "services":{"dev.ucp.shopping":[{"version":"2026-04-08",
   "spec":"https://ucp.dev/2026-04-08/specification/overview","transport":"mcp",
   "schema":"https://ucp.dev/2026-04-08/services/shopping/mcp.openrpc.json"}]},
 "capabilities":{
   "dev.ucp.shopping.cart":[{"version":"2026-04-08",
     "spec":"https://ucp.dev/2026-04-08/specification/cart",
     "schema":"https://ucp.dev/2026-04-08/schemas/shopping/cart.json"}],
   "dev.ucp.shopping.catalog.search":[{"version":"2026-04-08",
     "spec":"https://ucp.dev/2026-04-08/specification/catalog",
     "schema":"https://ucp.dev/2026-04-08/schemas/shopping/catalog_search.json"}]}}}
```

Model it against the store's own live profile at
`https://mothershipatx.com/.well-known/ucp` and the normative structure at
`https://ucp.dev/2026-04-08/specification/overview/`.

**Caveat:** the UCP spec says businesses MAY maintain allowlists of pre-approved
platforms and "retain full control over their access policies." A structurally
correct profile is necessary but may not be sufficient. If calls still fail with
`-32001` after the profile validates, Shopify is gating unknown platforms —
report that and stop rather than working around it.

---

## Open questions — answer these before writing the implementation

Testing stopped at the profile-hosting step. These three are unresolved and each
can change the design.

**1. Does the cart hand off to a browser?**
The buyer needs a cart they can open and pay from. This is the entire point of
the tool. Unknown what `create_cart` returns and whether it includes a URL that
transfers the cart into the buyer's own browser session. Call `create_cart` with
one cheap variant, inspect the full response for a cart URL / `continue_url` /
permalink, open it, confirm the item is there.

If no such URL exists, stop and report. Do not build around it.

**2. Is it additive?**
Non-destructive is a hard requirement — buyers may have unrelated items in the
cart already. Test against a pre-populated cart.

**3. Does the catalog carry the data the sort needs?**
The selection logic needs, per variant: price, availability, condition, foil,
rarity. On the HTML storefront condition and foil come from the variant title
(`"Near Mint Foil"`) and rarity from the product's `tags` array. Unknown whether
`search_catalog` exposes variant-level detail or whether a second hop through
`get_product` / `lookup_catalog` is needed, and whether Shopify tags survive
into UCP. This determines request volume for the whole run.

If rarity is not exposed, drop it from the sort and say so. Do not substitute a
proxy for it.

---

## Behavior

### I/O

- **Input:** deck list on stdin. `cat deck.txt |` or `pbpaste |`. A file path
  argument must not be the primary interface.
- **stdout:** the miss list, as `1 Card Name` lines — pasteable directly into
  Card Kingdom or Manapool bulk entry. This gets piped to a file.
- **stderr:** the cart URL and progress logging.

`python3 cart.py < deck.txt > misses.txt` writes the miss file and still prints
the cart URL to the terminal. Propose an alternative if you have a better one;
do not silently pick one.

### Selection

Find every catalog entry whose **normalized title exactly equals the normalized
card name**. Normalize by stripping `[Set Name]` brackets and
`(Borderless)`-style parens, trimming, lowercasing.

Flatten variants across all matched printings, discard unavailable, sort
ascending by:

1. **price** — always dominant
2. **foil** — foil preferred; breaks exact price ties only
3. **condition** — `["near mint", "lightly played", "moderately played",
   "heavily played", "damaged"]`, substring-matched case-insensitively; no match
   sorts last. No condition floor: Damaged is fine if it wins on price.
4. **rarity** — `["common", "uncommon", "rare", "mythic"]`; no match sorts last.

Take the first.

### Quantity

Use the count from the parsed input, as one line item. **Do not build
split-across-variants logic.** If the winning variant cannot fill the count, the
card is a miss. In practice this is a singleton format and counts are ~always 1.

### Misses

Mandatory output. A card is a miss if:

- no exact name match
- all matched variants unavailable
- the add failed for any reason
- **the input line failed to parse** — a bad parse counts as a miss and must not
  be silently dropped to stderr the way `parse_moxfield.py` currently does

### Skip list

Skip the five basic lands — Plains, Island, Swamp, Mountain, Forest. Exact names
only; do not generalize to snow-covered or other variants. Not reported as
misses.

Do not filter by deck section. Sideboard, maybeboard, considering — if a name
comes down the pipe, it goes in the cart.

### Rate limiting

`agents.md`: *"The MCP endpoint is rate-limited per IP. Back off on 429
responses."* Implement real backoff. Sequential beats concurrent. This is a
small local game store.

Batch wherever the API allows: `lookup_catalog` accepts multiple identifiers and
`create_cart` accepts an array of line items, so the deck should be **one** cart
call, not one per card.

---

## Existing code

**`parse_moxfield.py`** — reads a Moxfield/MTGO/Arena plain-text export, emits
`<count> <name>` lines. Handles section headers, `Nx` syntax, Arena `(SET) 123`
suffixes, Moxfield `*F*` flags, `SB:` prefixes, `//` and `#` comments. Verified
working. **Keep it**, either as a separate script or folded in. One change
required: unparseable lines currently go to stderr and vanish; they must become
misses.

**`build_bookmarklet.py`** — the v0 solution. Generates a bookmarklet that
scrapes `/search?q=` with `DOMParser` and POSTs to `/cart/add.js`. Works today.

**Not the v1 route.** It depends on theme-specific DOM selectors
(`#product-grid li.grid__item`, `.card__heading a`) that break whenever the
store changes themes, and the store publishes a real API with schemas instead.
Prefer the contract.

Useful as reference only:

- the `CONDITION_ORDER` / `RARITY_ORDER` / `STRIP_BRACKETS` / `STRIP_PARENS`
  config block — source of truth for the sort, except foil, which is new
- the exact-match normalization logic

It also contains a single-card mode that runs on a search results page. Dead. Do
not port it.

---

## Fallback

If UCP turns out to be closed — profile rejected, unknown platforms gated, or no
browser handoff — the fallback is browser-side: resolve variant IDs through the
read-only endpoints `agents.md` lists as open (`GET /search?q={query}&type=product`,
`GET /products/{handle}.json`), then emit JS the buyer runs in their own browser
to POST `/cart/add.js` in their own session.

Note on robots.txt: it disallows `/cart/` for automated clients, which is why a
Python process must not POST there. It does not govern a person clicking a
bookmarklet in their own browser — that is a customer using the storefront. The
fallback is legitimate; it is simply less durable than the API.

Report before adopting it. Do not fall back silently because UCP is more work.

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

## Report before coding

1. Whether the hosted profile is accepted by the store.
2. What `create_cart` returns and whether it hands off to a browser.
3. Whether UCP catalog responses carry price / availability / condition / foil /
   rarity per variant.

If any fails, say so and stop.
