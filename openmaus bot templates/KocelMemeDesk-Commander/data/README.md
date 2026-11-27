# Shared ledger

The SQLite database is created here on first run by `Storage.initialize()`. It is
deliberately not shipped with the template: a new import starts with a fresh virtual
account and no traded history.

Only the shared `PaperEngine` writes to `paper_account`, `paper_positions`,
`paper_trades` and `engine_events`. The dashboard opens the same database read-only.
Never copy a live ledger into this folder when importing, and never edit these
tables by hand.
