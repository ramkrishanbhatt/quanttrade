# Rule-improvement proposals (never auto-applied)

One JSON file per proposal, e.g. `2026-10-20_native_v1_daily_cap.json`:

```json
{"status": "PROPOSED", "title": "Cap native_v1 at 8 new entries per day",
 "parent_config": "native_v1@<hash>", "change": {"selection.max_new_entries_per_day": 8},
 "evidence": "Rule Lab sessions ..., n=..., limitations ...", "author": "you", "date": "2026-10-20"}
```

Activating a proposal is a manual edit of `rules/*.json`. That creates a new config hash and a new ledger namespace;
old results are never relabelled. Review gate: >= 10 comparable sessions; walk-forward: >= 18.
