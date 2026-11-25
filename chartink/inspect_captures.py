#!/usr/bin/env python3
"""Print saved browser captures; optional text search supports the JAYKAY audit."""

import sqlite3
import sys
from pathlib import Path


DATABASE = Path(__file__).resolve().parent / "captures.sqlite3"
query = " ".join(sys.argv[1:]).upper()

with sqlite3.connect(DATABASE) as connection:
    captures = connection.execute(
        "SELECT id, received_at_utc, page_title, page_url, page_text FROM page_captures ORDER BY id"
    ).fetchall()

for capture_id, received_at, title, url, page_text in captures:
    text = page_text.upper()
    if query and query not in text:
        continue
    print(f"\nCAPTURE #{capture_id} | {received_at}\n{title}\n{url}")
    if query:
        lines = [line for line in page_text.splitlines() if query in line.upper()]
        print("\n".join(lines[:80]) or "Search term not found in visible text.")
    else:
        print(page_text[:2000])
