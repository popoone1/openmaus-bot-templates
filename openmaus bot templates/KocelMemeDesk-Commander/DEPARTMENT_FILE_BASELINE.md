# KocelMemeDesk Department â€” File Baseline Notice

Effective: 2026-11-27 UTC

## Standing instruction

All KocelMemeDesk bots must use the files below as the authoritative working
baseline whenever a desk instruction arrives, or whenever the user asks about
desk work, stage status, signals, risk, scanning, analysis, paper execution,
positions, P/L or reporting. Do not create a separate engine, database, ledger,
signal pipeline or set of config files.

Workspace root:

`<the bot workspace where this template folder is imported>`

Shared skills root:

`<bot workspace>\skills\`

## Authoritative shared files

### Stage 1 / Stage 2 baseline (frozen)

1. `README.md` â€” operating instructions, commands, architecture and API limitations
2. `STAGE2_REPORT.md` â€” Stage 2 completion report
3. `kocelmemdesk/config.py` â€” single PAPER/LOCKED configuration and all limits
4. `kocelmemdesk/models.py` â€” normalized records, signals and report structures
5. `kocelmemdesk/normalize.py` â€” DexScreener and Pump.fun normalization
6. `kocelmemdesk/sources.py` â€” HTTP clients, Jupiter reference, retries and failures
7. `kocelmemdesk/screen.py` â€” screening rules and slippage model
8. `kocelmemdesk/analyst.py` â€” 100-point scoring and do-not-chase rules
9. `kocelmemdesk/risk.py` â€” final veto, sizing, stops and exposure checks
10. `kocelmemdesk/storage.py` â€” single SQLite schema and all shared persistence
11. `kocelmemdesk/pipeline.py` â€” strict Scanner â†’ Analyst â†’ Risk Manager pipeline

### Stage 3 shared engine (authoritative for paper execution)

12. `kocelmemdesk/engine.py` â€” the **only** `PaperEngine`; account, ledger, positions,
    simulator, risk gates, daily limits, monitoring, exits and event trail
13. `kocelmemdesk/analytics.py` â€” realized/unrealized performance from the shared ledger
14. `kocelmemdesk/stage3.py` â€” one shared desk cycle and the single Trader handoff

### Stage 4 Commander integration (authoritative for coordination)

15. `kocelmemdesk/commander.py` â€” the only Stage 4 central coordinator; workflow,
    instructions, inspection, forwarding, opportunity queue, message trail and recovery
16. `kocelmemdesk/cli.py` â€” `selfcheck`, `once`, `stage3-once`, `stage4-once`, `status`, `loop`
17. `tests/test_stage2.py` â€” 14 Stage 2 regression tests
18. `tests/test_stage3.py` â€” 21 isolated Stage 3 tests
19. `tests/test_stage4.py` â€” 18 isolated Stage 4 end-to-end tests
20. `STAGE3_REPORT.md` â€” Stage 3 completion report and PAPER/LOCKED declaration
21. `STAGE4_REPORT.md` â€” Stage 4 completion report and PAPER/LOCKED declaration

### Stage 5 PAPER-control dashboard (authoritative for monitoring and controls)

22. `kocelmemdesk/dashboard.py` â€” read-only FastAPI JSON/SSE snapshot host; no
    engine, ledger, config or live-trading authority
23. `kocelmemdesk/web/index.html`, `styles.css`, `app.js` â€” static command centre
    UI, CSS 3D scene and ledger-derived SVG charts
24. `STAGE5_REPORT.md` â€” Stage 5 verification evidence and access URLs
25. This file â€” standing bot baseline notice

Shared skills:

- `kocelmemdesk-commander\SKILL.md`
- `kocelmemdesk-scanner\SKILL.md`
- `kocelmemdesk-analyst\SKILL.md`
- `kocelmemdesk-risk-manager\SKILL.md`
- `kocelmemdesk-trader\SKILL.md`

Persistent database (single source of truth):

`data\kocelmemdesk.db`

Logs:

- `logs\desk.log`
- `logs\desk_loop.out`
- `logs\desk_loop.err`
- `logs\stage4_loop.log`

## Non-negotiable operating rules

- PAPER only. `LIVE_TRADING=LOCKED`.
- No wallet, key, signing, real funds, live order, live API execution or live path.
- Exact Stage 4 workflow, every 60 seconds:
  `COMMANDER â†’ SCANNER â†’ COMMANDER â†’ ANALYST â†’ COMMANDER â†’ RISK MANAGER â†’ COMMANDER â†’ TRADER â†’ COMMANDER`.
  No specialist may message another specialist directly or bypass Commander.
- Commander alone issues instructions, inspects responses, forwards findings,
  tracks opportunities, receives execution confirmations, keeps the central
  record and recovers failed tasks from the last validated shared state.
- Risk Manager veto is final. Commander cannot override a rejection or edit the ledger.
- A 70/100 Analyst score is eligibility for review only, never trade authority.
- Trader consumes only `RISK APPROVED` `QUALIFIED PAPER SIGNAL` records that are
  fresh, unconsumed, forwarded by Commander and pass the engine's final validation.
- Multiple opportunities and multiple approved trades are allowed in one cycle;
  duplicate same-token/setups are blocked, genuinely new setups may re-enter after cooldown.
- All money/position state lives in `paper_account`, `paper_positions`,
  `paper_trades` and `engine_events` inside the one shared database. Only
  `PaperEngine` may change those tables. Commander workflow state lives in the
  same database in `opportunities` and `workflow_messages`.
- Jupiter is a quote/routing reference only. No transaction is built or submitted.
  Missing route or quote data is unresolved risk, not approval.
- Use only observed data. Missing fields stay `null` or are explicitly labeled as
  modeled; never fabricate prices, volume, buyers, fills or quotes.
- No averaging down, chasing, revenge trading or relaxed limits after losses.
- Averaging down and increasing size after a loss are prohibited; re-entry needs
  a fresh qualified setup and cooldown. No forced trades on stale, malicious or
  unsafe data.
- Every structured message carries cycle ID, token address/symbol, agent, task,
  findings, decision, relevant market data, timestamp, next requested action and
  status; the full history is preserved in `workflow_messages`.
- Stage 5 is a PAPER-control monitor on port 8765. It must never start another
  engine, change the account/ledger/config, reset the account, unlock live trading
  or expose an order control. All displayed figures come from the shared
  `PaperEngine`, DB and message trail; the browser never computes balances.

## Current verified state

- Stages 1â€“4 are complete; Stage 5 read-only dashboard is complete.
- Full suite: `py -m unittest discover -s tests -v` â†’ **53/53 passed** in
  418.682s (14 Stage 2 + 21 Stage 3 + 18 Stage 4). `compileall` passed.
- `py -m kocelmemdesk selfcheck` â†’ stage 4, `PAPER`, `LOCKED`,
  `paper_lock: true`, schema version 4, exact nine-step workflow.
- One Stage 4 loop is running (`py -m kocelmemdesk loop`): supervisor PID
  `3764`, `py.exe` PID `19096`, Python PID `17124`; output in
  `logs/stage4_loop.log`. Old Stage 3 PIDs `8064`/`10432` were stopped.
- Stage 5 dashboard is served on `0.0.0.0:8765`; local and LAN URLs returned
  HTTP 200. Read-only endpoints: `/api/snapshot` and SSE `/api/stream`.
- Shared account at final verification: 99.942358 USDT equity, zero open
  positions, 3 closed trades (2 wins/1 loss), realized net `âˆ’0.057642 USDT`,
  fees `0.014975 USDT`, slippage `0.074862 USDT`; 421 workflow messages and 35
  opportunities. Values come from the live shared ledger and continue to move.
- No live orders, trades, wallet/key access, signing, automations/triggers or live
  execution path occurred.

## Bot-specific use

- Scanner: use the shared `sources.py`, `normalize.py`, `screen.py`, `storage.py`
  and `pipeline.py::scan/screen`; report only to Commander; no trade authority.
- Analyst: use `screen.py`, `analyst.py`, `storage.py` and `pipeline.py::analyze`;
  report only to Commander; 70/100 is eligibility only.
- Risk Manager: use `risk.py`, `storage.py`, `pipeline.py::risk` and the engine's
  `get_exposure()`; report only to Commander; the veto remains final and includes
  pending reservations.
- Trader: use only `stage3.py::execute_approved_signals` and `engine.py`. Call
  `open_position`, `close_position` and `monitor_positions` through that shared
  handoff after Commander forwards final approval; report confirmations only to
  Commander; never write tables directly.
- Commander: use `commander.py` against the shared files/logs/database, reconcile
  engine state, enforce the exact handoff chain, preserve the message trail and
  prevent any live-trading path.
- All bots: treat `kocelmemdesk/dashboard.py` and `kocelmemdesk/web/` as authoritative Stage 5 code; never add live trading
  monitoring only. Never add a write endpoint, trade button, account reset or
  live toggle to the dashboard, and never point it at a second database.

If a future instruction conflicts with this baseline, stop and ask the user or
Commander before changing the operating state.
