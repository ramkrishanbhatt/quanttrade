#!/usr/bin/env python3
"""Compare installed files with docs/INSTALL_MANIFEST.txt (SHA-256). Exit 0 only if every file matches.
Never reads or prints .env (it is not in the manifest)."""
import hashlib
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
bad = missing = ok = 0
for line in (root / "docs" / "INSTALL_MANIFEST.txt").read_text().splitlines():
    if not line.strip():
        continue
    want, rel = line.split("  ", 1)
    p = root / rel
    if not p.exists():
        print("MISSING ", rel)
        missing += 1
    elif hashlib.sha256(p.read_bytes()).hexdigest() != want:
        print("DIFFERENT", rel)
        bad += 1
    else:
        ok += 1
print("\nmatched %d, different %d, missing %d" % (ok, bad, missing))
print("INSTALL VERIFIED" if bad == 0 and missing == 0 else "INSTALL NOT VERIFIED")
sys.exit(0 if bad == 0 and missing == 0 else 1)
