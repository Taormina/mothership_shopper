#!/usr/bin/env python3
"""
Parse a Moxfield/MTGO/Arena plain-text deck export and emit
"<count> <name>" per line to stdout.

Usage:
    python3 parse_moxfield.py deck.txt
    python3 parse_moxfield.py < deck.txt
    pbpaste | python3 parse_moxfield.py
    python3 parse_moxfield.py deck.txt | python3 build_bookmarklet.py | pbcopy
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
    """Return (cards, unparsed).

    cards is a list of (count, name). unparsed is a list of the raw lines that
    matched nothing — the caller must surface these; they are misses, not noise.
    """
    out = []
    unparsed = []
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
            unparsed.append(line)
            continue
        count = int(m.group("count"))
        name = m.group("name").strip()
        out.append((count, name))
    return out, unparsed


def main():
    if len(sys.argv) > 1:
        with open(sys.argv[1]) as f:
            text = f.read()
    else:
        text = sys.stdin.read()
    cards, unparsed = parse(text)
    for count, name in cards:
        print(f"{count} {name}")
    for line in unparsed:
        print(f"# unparsed: {line!r}", file=sys.stderr)


if __name__ == "__main__":
    main()
