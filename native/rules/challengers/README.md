# Auto-loaded paper challengers

Every `*.json` in this folder is loaded at app start as its own paper ledger (`QTN_RULES_CHALLENGERS`, default this
folder; set it empty to load none). A file placed here is therefore an ACTIVATION and needs the owner's explicit approval.

Candidates waiting for review live in `../staging/` (never auto-loaded). Activate an approved one by copying it here
unchanged (its config hash must match `docs/research/2026-10-22/EXPERIMENT_REGISTRY.json`), then start a new app session.
Deactivate by moving it back to `../staging/`; ledgers are never deleted.
