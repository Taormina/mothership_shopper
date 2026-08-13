#!/usr/bin/env python3
"""
Resolve MTG card names against the Mothership ATX catalog and build a cart.

Library layer: no printing, no sys.exit, no module-level mutable state, and
nothing here mutates its arguments. The CLI lives in cart.py. Progress is
reported through an optional `log` callable so the caller decides where it goes.

Route is UCP over MCP against https://mothershipatx.com/api/ucp/mcp. See SPEC.md
for why, and for the observed shape of every response this parses.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace

# ============================================================
# CONFIG
# ============================================================

UCP_ENDPOINT = "https://mothershipatx.com/api/ucp/mcp"

# Shopify hosts this profile for exactly this purpose. We host nothing.
AGENT_PROFILE = (
    "https://shopify.dev/ucp/agent-profiles/2026-04-08/valid-with-capabilities.json"
)

# One page, no pagination. Raising this only pulls unrelated cards off a small
# store's servers; search relevance decides the outcome long before the limit.
SEARCH_LIMIT = 50

# Buyer context, for correct pricing and availability.
CONTEXT = {"address_country": "US", "currency": "USD", "language": "en"}

# Conditions in preference order (best first). Substring-matched against variant
# titles, case-insensitively. Anything not matching ranks last.
CONDITION_ORDER = [
    "near mint",
    "lightly played",
    "moderately played",
    "heavily played",
    "damaged",
]

# Rarity in preference order (best first). Read from product tags.
RARITY_ORDER = ["common", "uncommon", "rare", "mythic"]

# Skipped silently, never reported as misses. Exact names only — snow-covered
# and other variants are real cards and go in the cart.
BASIC_LANDS = {"plains", "island", "swamp", "mountain", "forest"}

# Politeness. This is a small local game store on a rate-limited endpoint.
REQUEST_DELAY = 0.5
MAX_RETRIES = 5
INITIAL_BACKOFF = 2.0
TIMEOUT = 90

_STRIP_BRACKETS = re.compile(r"\s*\[[^\]]*\]\s*")
_STRIP_PARENS = re.compile(r"\s*\([^)]*\)\s*")

# Statuses that never made a network call, so they owe the store no delay.
_OFFLINE_STATUSES = ("skipped", "unparsed")


# ============================================================
# RESULT TYPES
# ============================================================


@dataclass(frozen=True)
class Candidate:
    """One purchasable variant, ranked for the sort."""

    variant_id: str
    product_title: str
    variant_title: str
    price: int  # integer minor units
    foil: bool
    condition_rank: int
    rarity_rank: int

    @property
    def sort_key(self) -> tuple[int, int, int, int]:
        # price dominant; foil breaks exact price ties; then condition; then rarity.
        return (
            self.price,
            0 if self.foil else 1,
            self.condition_rank,
            self.rarity_rank,
        )

    @property
    def rarity(self) -> str:
        if self.rarity_rank < len(RARITY_ORDER):
            return RARITY_ORDER[self.rarity_rank]
        return "?"

    def describe(self) -> str:
        finish = " Foil" if self.foil else ""
        return (
            f"{self.product_title} ({self.variant_title}){finish} "
            f"${self.price / 100:.2f} [{self.rarity}]"
        )


@dataclass(frozen=True)
class Resolution:
    """What happened to one input line.

    Frozen on purpose: build_cart reconciles by building new Resolutions rather
    than rewriting the caller's, so resolving and building stay independent.
    """

    count: int
    name: str
    status: str  # picked | skipped | unparsed | no-match | error
    pick: Candidate | None = None
    detail: str = ""

    @property
    def is_miss(self) -> bool:
        return self.status not in ("picked", "skipped")

    @property
    def miss_line(self) -> str:
        """The stdout form, for pasting into another store's bulk entry.

        An unparsed line echoes raw: there is no trustworthy count, and inventing
        a 1 would fabricate data. It will fail a bulk paste, which is the signal.
        """
        if self.status == "unparsed":
            return self.name
        return f"{self.count} {self.name}"


@dataclass
class CartResult:
    """A populated cart, plus every input line reconciled against what it took."""

    cart_id: str = ""
    continue_url: str = ""
    expires_at: str = ""
    total: int = 0
    currency: str = "USD"
    messages: list = field(default_factory=list)
    # Every resolution passed in, in input order. Picks the store would not take
    # are replaced here with new `error` Resolutions. This is the list to report.
    resolutions: list[Resolution] = field(default_factory=list)
    added: list[Resolution] = field(default_factory=list)
    rejected: list[Resolution] = field(default_factory=list)


class MothershipError(RuntimeError):
    """An MCP call failed in a way the caller must decide about."""


# ============================================================
# NORMALIZATION AND RANKING
# ============================================================


def normalize(title: str) -> str:
    """Strip '[Set Name]' and '(Borderless)' decorations for exact-name matching."""
    t = _STRIP_BRACKETS.sub(" ", title)
    t = _STRIP_PARENS.sub(" ", t)
    return " ".join(t.split()).strip().lower()


def condition_rank(variant_title: str) -> int:
    s = variant_title.lower()
    for i, cond in enumerate(CONDITION_ORDER):
        if cond in s:
            return i
    return len(CONDITION_ORDER)


def rarity_rank(tags) -> int:
    lowered = {str(t).lower() for t in (tags or [])}
    for i, rarity in enumerate(RARITY_ORDER):
        if rarity in lowered:
            return i
    return len(RARITY_ORDER)


def is_foil(variant_title: str) -> bool:
    """Foil appears as both 'Near Mint Foil' and 'Near Mint - Foil'. Match the word."""
    return "foil" in variant_title.lower()


# ============================================================
# MCP TRANSPORT
# ============================================================


def _extract_payload(raw: str):
    """Unwrap JSON-RPC -> MCP content -> the JSON document the tool actually returned."""
    # Accept header allows text/event-stream; the store answers with plain JSON,
    # but tolerate an SSE frame rather than crashing if that ever changes.
    text = raw.strip()
    if text.startswith("event:") or text.startswith("data:"):
        for line in text.splitlines():
            if line.startswith("data:"):
                text = line[5:].strip()
                break

    envelope = json.loads(text)
    if not isinstance(envelope, dict):
        raise MothershipError(f"MCP envelope was not an object: {type(envelope).__name__}")

    if "error" in envelope:
        err = envelope["error"] or {}
        data = err.get("data") or {}
        raise MothershipError(
            f"{err.get('message', 'MCP error')}: "
            f"{data.get('code', '')} {data.get('content', '')}".strip()
        )

    content = (envelope.get("result") or {}).get("content") or []
    if not content:
        raise MothershipError("MCP result carried no content")

    block = content[0]
    if not isinstance(block, dict) or "text" not in block:
        raise MothershipError(f"MCP content block carried no text: {block!r}")

    # A JSONDecodeError here propagates to mcp_call, which retries it — a
    # truncated body is worth another attempt.
    return json.loads(block["text"])


def mcp_call(tool: str, arguments: dict, *, log=None) -> dict:
    """POST a tools/call and return the tool's decoded payload. Backs off on 429."""
    arguments = {"meta": {"ucp-agent": {"profile": AGENT_PROFILE}}, **arguments}
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
    ).encode("utf-8")

    backoff = INITIAL_BACKOFF
    last_error = None

    for attempt in range(MAX_RETRIES + 1):
        request = urllib.request.Request(
            UCP_ENDPOINT,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return _extract_payload(response.read().decode("utf-8"))

        except urllib.error.HTTPError as exc:
            last_error = exc
            retryable = exc.code == 429 or exc.code >= 500
            if not retryable or attempt == MAX_RETRIES:
                raise MothershipError(f"{tool}: HTTP {exc.code}") from exc
            wait = backoff
            header = exc.headers.get("Retry-After") if exc.headers else None
            if header:
                try:
                    wait = max(wait, float(header))
                except ValueError:
                    pass  # Retry-After may be an HTTP-date; our backoff stands.
            if log:
                log(f"  rate limited (HTTP {exc.code}), waiting {wait:.0f}s")
            time.sleep(wait)
            backoff *= 2

        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt == MAX_RETRIES:
                raise MothershipError(f"{tool}: {exc}") from exc
            if log:
                log(f"  network error ({exc}), retrying in {backoff:.0f}s")
            time.sleep(backoff)
            backoff *= 2

    raise MothershipError(f"{tool}: exhausted retries ({last_error})")


# ============================================================
# RESOLUTION
# ============================================================


def candidates_for(name: str, products) -> list[Candidate]:
    """Flatten every available variant across printings whose title exactly matches."""
    target = normalize(name)
    out = []
    for product in products or []:
        if normalize(product.get("title", "")) != target:
            continue
        rank = rarity_rank(product.get("tags"))
        for variant in product.get("variants") or []:
            if not (variant.get("availability") or {}).get("available"):
                continue
            variant_id = variant.get("id")
            price = (variant.get("price") or {}).get("amount")
            # A variant we cannot name a price or an id for is not purchasable.
            if not variant_id or price is None:
                continue
            title = variant.get("title", "")
            out.append(
                Candidate(
                    variant_id=variant_id,
                    product_title=product.get("title", ""),
                    variant_title=title,
                    price=price,
                    foil=is_foil(title),
                    condition_rank=condition_rank(title),
                    rarity_rank=rank,
                )
            )
    return out


def resolve_card(count: int | None, name: str, *, log=None) -> Resolution:
    """One search, one winner. Never raises; failures come back as a Resolution.

    A `count` of None means the input line did not parse — `name` is the raw
    line. That is a miss, not noise, and it never touches the network.
    """
    if count is None:
        return Resolution(0, name, "unparsed", detail="could not parse")

    if name.strip().lower() in BASIC_LANDS:
        return Resolution(count, name, "skipped", detail="basic land")

    try:
        payload = mcp_call(
            "search_catalog",
            {
                "catalog": {
                    "query": name,
                    "pagination": {"limit": SEARCH_LIMIT},
                    "context": CONTEXT,
                }
            },
            log=log,
        )
    except MothershipError as exc:
        return Resolution(count, name, "error", detail=str(exc))

    candidates = candidates_for(name, payload.get("products") or [])
    if not candidates:
        # Sold out and never carried are the same outcome: you can't buy it here.
        # Don't spend a second request telling them apart.
        return Resolution(count, name, "no-match", detail="nothing available")

    return Resolution(
        count, name, "picked", pick=min(candidates, key=lambda c: c.sort_key)
    )


def resolve_cards(cards, *, log=None, delay: float = REQUEST_DELAY) -> list[Resolution]:
    """Resolve (count, name) pairs sequentially. Sequential is deliberate.

    A pair of (None, raw_line) is an unparsed input line. See resolve_card.
    """
    resolutions = []
    total = len(cards)
    for index, (count, name) in enumerate(cards, start=1):
        resolution = resolve_card(count, name, log=log)
        resolutions.append(resolution)

        if log:
            if resolution.status == "picked":
                log(f"[{index}/{total}] {name} x{count} -> {resolution.pick.describe()}")
            elif resolution.status == "skipped":
                log(f"[{index}/{total}] {name} -- skipped ({resolution.detail})")
            elif resolution.status == "unparsed":
                log(f"[{index}/{total}] {name!r} -- could not parse")
            else:
                log(
                    f"[{index}/{total}] {name} x{count} "
                    f"-- {resolution.status}: {resolution.detail}"
                )

        # Only pace calls we actually made. A deck of basics owes no delay.
        if delay and index < total and resolution.status not in _OFFLINE_STATUSES:
            time.sleep(delay)
    return resolutions


# ============================================================
# CART CONSTRUCTION
# ============================================================


def build_cart(resolutions, *, log=None) -> CartResult:
    """One create_cart call for the whole deck. Anything the store drops becomes a miss.

    Does not mutate the resolutions it is given. Read `CartResult.resolutions`
    for the reconciled list — same order, with rejected picks swapped for new
    `error` Resolutions.
    """
    resolutions = list(resolutions)
    picked = [r for r in resolutions if r.status == "picked"]
    if not picked:
        return CartResult(resolutions=resolutions)

    line_items = [
        {"quantity": r.count, "item": {"id": r.pick.variant_id}} for r in picked
    ]
    if log:
        log(f"creating cart with {len(line_items)} line items")

    payload = mcp_call(
        "create_cart", {"cart": {"line_items": line_items, "context": CONTEXT}}, log=log
    )

    # What the store actually took, per variant. Shopify merges duplicate lines,
    # so this is a pool each resolution draws from — not a per-line answer.
    pool = {}
    for line in payload.get("line_items") or []:
        variant_id = (line.get("item") or {}).get("id")
        if variant_id:
            pool[variant_id] = pool.get(variant_id, 0) + (line.get("quantity") or 0)

    # Draw in input order. A line that cannot be filled takes nothing, leaving
    # the stock for a later line that fits — two lines on one variant must not
    # both bank the same copies.
    reconciled, added, rejected = [], [], []
    for resolution in resolutions:
        if resolution.status != "picked":
            reconciled.append(resolution)
            continue

        variant_id = resolution.pick.variant_id
        available = pool.get(variant_id, 0)
        if available >= resolution.count:
            pool[variant_id] = available - resolution.count
            reconciled.append(resolution)
            added.append(resolution)
        else:
            miss = replace(
                resolution,
                status="error",
                detail=(
                    f"cart accepted {available} of {resolution.count}"
                    if available
                    else "rejected by cart"
                ),
            )
            reconciled.append(miss)
            rejected.append(miss)

    totals = {t.get("type"): t.get("amount") for t in payload.get("totals") or []}

    return CartResult(
        cart_id=payload.get("id", ""),
        continue_url=payload.get("continue_url", ""),
        expires_at=payload.get("expires_at", ""),
        total=totals.get("total", 0),
        currency=payload.get("currency", "USD"),
        messages=payload.get("messages") or [],
        resolutions=reconciled,
        added=added,
        rejected=rejected,
    )


def misses(resolutions) -> list[Resolution]:
    """Everything the buyer still needs to source elsewhere, in input order."""
    return [r for r in resolutions if r.is_miss]
