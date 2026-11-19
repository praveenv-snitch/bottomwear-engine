"""Extract a TROUSERS frozen snapshot -- a thin shim over extract_snapshot.py.

Superseded by `extract_snapshot.py`, which does the same thing for any registered
category. This file is kept, and kept as a shim rather than a copy, because the trousers
command is documented in HOW_TO_RUN_TROUSERS.md and referenced from BOTTOMWEAR/STATE.md;
deleting it would break both, and duplicating the logic would mean the next fix lands in
only one of them.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py extract_trousers_snapshot.py          # unchanged behaviour
    & $py extract_snapshot.py TROUSERS          # the same run, general tool
    & $py extract_snapshot.py JEANS             # what this file could never do
"""
from __future__ import annotations

import sys

from extract_snapshot import main

if __name__ == "__main__":
    # Any flags the caller passed are forwarded; the category is pinned.
    sys.exit(main(["TROUSERS"] + [a for a in sys.argv[1:] if a.startswith("--")]))
