#!/usr/bin/env python3
"""
Parse a Moxfield/MTGO/Arena plain-text deck export into (count, name) pairs.

Usage:
    python3 parse_moxfield.py deck.txt
    python3 parse_moxfield.py < deck.txt
    pbpaste | python3 parse_moxfield.py
"""

import re
import sys

# Lines exactly equal to one of these (case-insensitive, with optional ":") are headers.
SECTION_HEADERS = {
    "commander", "commanders", "companion", "deck", "mainboard", "main",
    "sideboard", "side", "maybeboard", "maybe", "tokens", "considering",
    "signature spells", "signature spell",
}

# Matches "N Card Name" or "Nx Card Name", with optional trailing
# Arena-style "(SET) 123" and Moxfield-style flag tokens like "*F*" or "*E*".
LINE_RE = re.compile(
    r"""^
    (?P<count>\d+)x?\s+              # quantity
    (?P<name>.+?)                    # card name (lazy)
    (?:\s+\([A-Za-z0-9]+\)(?:\s+\d+\S*)?)?   # optional (SET) [NUM]
    (?:\s+\*[^*]+\*)*                # optional *F*, *E*, etc.
    \s*$
    """,
    re.VERBOSE,
)


def parse(text):
    """Return a list of (count, name) in input order.

    A line that matches nothing comes back as (None, raw_line). That is a miss,
    not noise — the caller must surface it — and there is no trustworthy count
    to report, so None stands in rather than a fabricated 1.
    """
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("//") or line.startswith("#"):
            continue
        # Moxfield sometimes prefixes sideboard lines with "SB:"
        if line.lower().startswith("sb:"):
            line = line[3:].strip()
        # Section headers
        bare = line.rstrip(":").strip().lower()
        if bare in SECTION_HEADERS:
            continue
        m = LINE_RE.match(line)
        if not m:
            out.append((None, line))
            continue
        out.append((int(m.group("count")), m.group("name").strip()))
    return out


def main():
    if len(sys.argv) > 1:
        with open(sys.argv[1]) as f:
            text = f.read()
    else:
        text = sys.stdin.read()
    for count, name in parse(text):
        if count is None:
            print(f"# unparsed: {name!r}", file=sys.stderr)
        else:
            print(f"{count} {name}")


if __name__ == "__main__":
    main()
