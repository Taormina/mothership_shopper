#!/usr/bin/env python3
"""
Generate a bookmarklet for adding MTG cards to cart on mothershipatx.com.

Two modes, auto-selected by stdin:

  SINGLE-CARD MODE (no stdin):
      python3 build_bookmarklet.py
      python3 build_bookmarklet.py | pbcopy
    Emits a bookmarklet you click while on a search results page; it adds the
    best variant of the currently-searched card to your cart.

  BULK MODE (stdin has data):
      python3 parse_moxfield.py deck.txt | python3 build_bookmarklet.py | pbcopy
      cat deck.txt | python3 build_bookmarklet.py | pbcopy
    Reads "<count> <name>" lines from stdin and emits a bookmarklet with that
    card list baked in. Click from any mothershipatx.com page; it processes
    every card sequentially.
"""

import json
import re
import sys

# ============================================================
# CONFIG
# ============================================================

# Conditions in preference order (best first). Substring-matched against
# variant titles, case-insensitive. Anything not matching ranks last.
CONDITION_ORDER = [
    "near mint",
    "lightly played",
    "moderately played",
    "heavily played",
    "damaged",
]

# Rarity tags in preference order (best first). Tiebreaker when price and
# condition are equal. Mothership tags each product with one rarity word.
RARITY_ORDER = ["common", "uncommon", "rare", "mythic"]

# Title-normalization toggles for the name match.
# Strips "[Set Name]" and "(Borderless)" etc. before comparing.
STRIP_BRACKETS = True
STRIP_PARENS = True

# How many copies to add when a winner is picked (single-card mode only).
# In bulk mode, quantities come from the input lines.
QUANTITY = 1

# DRY_RUN logs what would be added but does NOT call /cart/add.js.
DRY_RUN = False

# VERBOSE logs the full variant tables to the console (single-card mode).
VERBOSE = True


# ============================================================
# JS TEMPLATES
# ============================================================

JS_SINGLE = r"""
(async () => {
  try {
    const CONDITION_ORDER = __CONDITION_ORDER__;
    const RARITY_ORDER    = __RARITY_ORDER__;
    const STRIP_BRACKETS  = __STRIP_BRACKETS__;
    const STRIP_PARENS    = __STRIP_PARENS__;
    const QUANTITY        = __QUANTITY__;
    const DRY_RUN         = __DRY_RUN__;
    const VERBOSE         = __VERBOSE__;

    const q = new URLSearchParams(location.search).get('q') || '';
    const target = decodeURIComponent(q.replace(/\+/g, ' ')).trim().toLowerCase();
    if (!target) { alert('No search query in URL'); return; }

    const norm = s => {
      let t = s;
      if (STRIP_BRACKETS) t = t.replace(/\s*\[[^\]]*\]\s*/g, '');
      if (STRIP_PARENS)   t = t.replace(/\s*\([^)]*\)\s*/g, '');
      return t.trim().toLowerCase();
    };

    const cards = [...document.querySelectorAll('#product-grid li.grid__item')];
    const urls = [];
    for (const c of cards) {
      const a = c.querySelector('.card__heading a');
      if (!a) continue;
      if (norm(a.textContent) === target) {
        urls.push(a.getAttribute('href').split('?')[0]);
      }
    }
    if (!urls.length) { alert('No exact name match for "' + target + '"'); return; }
    console.log('[cart-script] matched printings:', urls.length);

    const products = await Promise.all(urls.map(u =>
      fetch(u + '.js', { headers: { Accept: 'application/json' } }).then(r => r.json())
    ));

    const cond = t => {
      const s = t.toLowerCase();
      for (let i = 0; i < CONDITION_ORDER.length; i++) {
        if (s.includes(CONDITION_ORDER[i])) return i;
      }
      return CONDITION_ORDER.length;
    };

    const rarityRank = tags => {
      const set = new Set((tags || []).map(x => x.toLowerCase()));
      for (let i = 0; i < RARITY_ORDER.length; i++) {
        if (set.has(RARITY_ORDER[i])) return i;
      }
      return RARITY_ORDER.length;
    };

    const all = [];
    for (const p of products) {
      const rr = rarityRank(p.tags);
      const rname = RARITY_ORDER[rr] || '?';
      for (const v of p.variants) {
        all.push({
          productTitle: p.title,
          variantTitle: v.title,
          price: v.price,
          available: v.available,
          id: v.id,
          cRank: cond(v.title),
          rRank: rr,
          rarity: rname,
        });
      }
    }

    if (VERBOSE) {
      console.log('[cart-script] all variants across printings:');
      console.table(all.map(v => ({
        product: v.productTitle, variant: v.variantTitle,
        price: '$' + (v.price/100).toFixed(2), available: v.available,
        cond: v.cRank, rarity: v.rarity,
      })));
    }

    const avail = all.filter(v => v.available);
    if (!avail.length) {
      alert('No available variants across ' + urls.length + ' printing(s)');
      return;
    }

    avail.sort((a, b) => a.price - b.price || a.cRank - b.cRank || a.rRank - b.rRank);

    if (VERBOSE) {
      console.log('[cart-script] ranked available:');
      console.table(avail.map(v => ({
        product: v.productTitle, variant: v.variantTitle,
        price: '$' + (v.price/100).toFixed(2),
        cond: v.cRank, rarity: v.rarity,
      })));
    }

    const pick = avail[0];
    const summary = pick.productTitle + ' (' + pick.variantTitle + ') $' +
                    (pick.price/100).toFixed(2) + ' [' + pick.rarity + ']';
    console.log('[cart-script] picked:', summary);

    if (DRY_RUN) {
      alert('DRY RUN - would add: ' + summary);
      return;
    }

    const ar = await fetch('/cart/add.js', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ items: [{ id: pick.id, quantity: QUANTITY }] }),
    });
    if (!ar.ok) {
      const e = await ar.text();
      alert('Add to cart failed: ' + ar.status + ' ' + e);
      return;
    }
    alert('Added: ' + summary);
  } catch (e) {
    console.error('[cart-script] error:', e);
    alert('Error: ' + e.message);
  }
})();
"""

JS_BULK = r"""
(async () => {
  try {
    const CARDS           = __CARDS__;
    const CONDITION_ORDER = __CONDITION_ORDER__;
    const RARITY_ORDER    = __RARITY_ORDER__;
    const STRIP_BRACKETS  = __STRIP_BRACKETS__;
    const STRIP_PARENS    = __STRIP_PARENS__;
    const DRY_RUN         = __DRY_RUN__;

    const norm = s => {
      let t = s;
      if (STRIP_BRACKETS) t = t.replace(/\s*\[[^\]]*\]\s*/g, '');
      if (STRIP_PARENS)   t = t.replace(/\s*\([^)]*\)\s*/g, '');
      return t.trim().toLowerCase();
    };

    const cond = t => {
      const s = t.toLowerCase();
      for (let i = 0; i < CONDITION_ORDER.length; i++) {
        if (s.includes(CONDITION_ORDER[i])) return i;
      }
      return CONDITION_ORDER.length;
    };

    const rarityRank = tags => {
      const set = new Set((tags || []).map(x => x.toLowerCase()));
      for (let i = 0; i < RARITY_ORDER.length; i++) {
        if (set.has(RARITY_ORDER[i])) return i;
      }
      return RARITY_ORDER.length;
    };

    const results = [];
    let idx = 0;
    for (const card of CARDS) {
      idx++;
      const name = card.name;
      const quantity = card.quantity || 1;
      const target = norm(name);
      console.log('[cart-script] (' + idx + '/' + CARDS.length + ') ' + name + ' x' + quantity);

      try {
        const html = await fetch('/search?q=' + encodeURIComponent(name)).then(r => r.text());
        const doc = new DOMParser().parseFromString(html, 'text/html');
        const cardEls = [...doc.querySelectorAll('#product-grid li.grid__item')];

        const urls = [];
        for (const c of cardEls) {
          const a = c.querySelector('.card__heading a');
          if (!a) continue;
          if (norm(a.textContent) === target) {
            urls.push(new URL(a.getAttribute('href'), location.origin).pathname);
          }
        }

        if (!urls.length) {
          results.push({ name: name, qty: quantity, status: 'no-match' });
          continue;
        }

        const products = await Promise.all(urls.map(u =>
          fetch(u + '.js', { headers: { Accept: 'application/json' } }).then(r => r.json())
        ));

        const all = [];
        for (const p of products) {
          const rr = rarityRank(p.tags);
          const rname = RARITY_ORDER[rr] || '?';
          for (const v of p.variants) {
            all.push({
              productTitle: p.title,
              variantTitle: v.title,
              price: v.price,
              available: v.available,
              id: v.id,
              cRank: cond(v.title),
              rRank: rr,
              rarity: rname,
            });
          }
        }

        const avail = all.filter(v => v.available);
        if (!avail.length) {
          results.push({ name: name, qty: quantity, status: 'sold-out' });
          continue;
        }

        avail.sort((a, b) => a.price - b.price || a.cRank - b.cRank || a.rRank - b.rRank);
        const pick = avail[0];
        const picked = pick.productTitle + ' (' + pick.variantTitle + ')';
        const priceStr = '$' + (pick.price/100).toFixed(2);

        if (DRY_RUN) {
          results.push({ name: name, qty: quantity, status: 'dry-run', picked: picked, price: priceStr, rarity: pick.rarity });
          continue;
        }

        const ar = await fetch('/cart/add.js', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify({ items: [{ id: pick.id, quantity: quantity }] }),
        });

        if (ar.ok) {
          results.push({ name: name, qty: quantity, status: 'added', picked: picked, price: priceStr, rarity: pick.rarity });
        } else {
          const errTxt = await ar.text();
          results.push({ name: name, qty: quantity, status: 'failed', error: ar.status + ' ' + errTxt.slice(0, 200) });
        }
      } catch (e) {
        results.push({ name: name, qty: quantity, status: 'error', error: e.message });
      }
    }

    console.log('[cart-script] === SUMMARY ===');
    console.table(results);

    const counts = {};
    for (const r of results) counts[r.status] = (counts[r.status] || 0) + 1;
    const summary = Object.entries(counts).map(([k, v]) => v + ' ' + k).join(', ');
    alert('Done: ' + summary + '. See console for details.');
  } catch (e) {
    console.error('[cart-script] error:', e);
    alert('Error: ' + e.message);
  }
})();
"""


# ============================================================
# BUILD
# ============================================================

def minify(js: str) -> str:
    """Strip // line comments and collapse whitespace into a one-liner.
    Safe for these templates: no // in string literals, regex \\s is
    backslash+s (not whitespace bytes) so it survives."""
    js = re.sub(r"//[^\n]*", "", js)
    js = re.sub(r"\s+", " ", js)
    return js.strip()


def common_subs():
    return {
        "__CONDITION_ORDER__": json.dumps(CONDITION_ORDER),
        "__RARITY_ORDER__":    json.dumps(RARITY_ORDER),
        "__STRIP_BRACKETS__":  "true" if STRIP_BRACKETS else "false",
        "__STRIP_PARENS__":    "true" if STRIP_PARENS else "false",
        "__DRY_RUN__":         "true" if DRY_RUN else "false",
    }


def build_single() -> str:
    subs = common_subs()
    subs["__QUANTITY__"] = str(QUANTITY)
    subs["__VERBOSE__"] = "true" if VERBOSE else "false"
    js = JS_SINGLE
    for k, v in subs.items():
        js = js.replace(k, v)
    return "javascript:" + minify(js)


def build_bulk(cards) -> str:
    """cards: list of (count, name) tuples."""
    subs = common_subs()
    subs["__CARDS__"] = json.dumps(
        [{"quantity": q, "name": n} for q, n in cards]
    )
    js = JS_BULK
    for k, v in subs.items():
        js = js.replace(k, v)
    return "javascript:" + minify(js)


def parse_stdin(text: str):
    """Read '<count> <name>' lines (output of parse_moxfield.py)."""
    out = []
    line_re = re.compile(r"^(\d+)\s+(.+?)\s*$")
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = line_re.match(line)
        if not m:
            print(f"# build_bookmarklet: skipped {raw!r}", file=sys.stderr)
            continue
        out.append((int(m.group(1)), m.group(2)))
    return out


def main():
    if not sys.stdin.isatty():
        text = sys.stdin.read()
        cards = parse_stdin(text)
        if cards:
            print(build_bulk(cards))
            print(f"# bulk bookmarklet: {len(cards)} cards", file=sys.stderr)
            return
    print(build_single())


if __name__ == "__main__":
    main()
