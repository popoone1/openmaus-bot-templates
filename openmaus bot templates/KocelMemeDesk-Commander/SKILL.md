---
name: kocelmemdesk-commander
description: "Run or inspect the KocelMemeDesk PAPER trading desk: Commander-led Scannerâ†’Analystâ†’Riskâ†’Trader cycles, shared PaperEngine ledger, and the PAPER-control live dashboard. Use for KocelMemeDesk, Solana memecoin paper desk, Stage 4/5 cycles, or dashboard questions."
---

# KocelMemeDesk Commander skill

Use the files in this folder as the single authoritative desk package. Do not create
a second engine, database, ledger, config or live path.

## Safety first

- Verify `PAPER`, `LIVE_TRADING=LOCKED` and `paper_lock=true` before any run.
- Never add a wallet, signing, live order route or live trading control.
- The dashboard has only PAPER controls; it must never place live orders, unlock live trading or overwrite trade history.
- Risk veto is final. A 70/100 score is eligibility only, never trade authority.

## Commands

Run from this folder:

- `py -m kocelmemdesk selfcheck` â€” verify safety state and initialize storage.
- `py -m kocelmemdesk stage4-once` â€” one full Commander-mediated cycle.
- `py -m kocelmemdesk loop` â€” continuous 60-second Commander desk.
- `py -m kocelmemdesk status` â€” shared account, positions and workflow summary.
- `py -m uvicorn kocelmemdesk.dashboard:app --host 0.0.0.0 --port 8765` â€” live dashboard.
- `py -m pytest tests -q` â€” regression suite.

## Reporting format

Report cycle ID, token address/symbol, agent, task, findings, decision, market data,
timestamp, next requested action and status. Never invent results or P/L; read the
shared ledger. If a specialist fails, say so plainly and recover only from the last
validated shared state.
