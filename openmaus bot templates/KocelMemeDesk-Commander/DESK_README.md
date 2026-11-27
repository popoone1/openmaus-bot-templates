# KocelMemeDesk â€” Stage 4 Commander-Coordinated PAPER Desk

**PAPER ONLY. LIVE TRADING IS LOCKED/DISABLED. PROFIT IS NOT GUARANTEED.**

Stage 4 makes Commander the single central coordinator over the Stage 1â€“3
system. Stage 1 agents/skills, Stage 2 market intelligence, the single SQLite
database, the shared configuration, the Jupiter quote/routing reference, the one
`PaperEngine`, all scripts and all infrastructure are reused. There is no second
engine, no isolated database, no duplicate signal pipeline and no live path.

## Run

```powershell
py -m kocelmemdesk selfcheck
py -m kocelmemdesk once                 # Stage 2 intelligence cycle only
py -m kocelmemdesk stage4-once          # one full Commander-mediated Stage 4 cycle
py -m kocelmemdesk status
py -m kocelmemdesk loop                 # continuous 60-second Stage 4 Commander desk
py -m uvicorn kocelmemdesk.dashboard:app --host 0.0.0.0 --port 8765
```

The Stage 5 dashboard is PAPER-control-only and serves on
`http://127.0.0.1:8765/` and the LAN IPv4 address shown by `ipconfig` on the
host. Recheck `ipconfig` if the network changes. It does not start another
engine, change the account, reset the paper ledger or expose any trade control.

`loop` uses a 60-second cadence by default. `KMD_SCAN_INTERVAL_SECONDS` can
shorten the interval for testing only. `--stage2-only` and `--cycles N` are
bounded test options and do not create a separate engine. The authoritative
database is the existing SQLite file at `data/kocelmemdesk.db`.

## Exact Stage 4 handoff workflow

```text
COMMANDER â†’ SCANNER â†’ COMMANDER â†’ ANALYST â†’ COMMANDER â†’ RISK MANAGER
          â†’ COMMANDER â†’ TRADER â†’ COMMANDER
```

Commander alone issues each instruction, inspects the response, forwards the
findings to the next specialist, tracks the shared opportunity queue, receives
execution confirmations and maintains the central record. A specialist never
sends work directly to another specialist and never authorises a trade. A
failed task is recorded, logged and recovered by Commander from the last
validated shared state; no safety gate is relaxed during recovery.

- `Stage2Pipeline` remains the single discovery/analysis/risk pipeline. Its
  stages are individually addressable so Commander can mediate every handoff.
- `Stage3Desk.execute_approved_signals` remains the single Trader handoff.
- `PaperEngine` is the only portfolio-changing interface. Risk Manager veto is
  final; Commander cannot override a rejection or edit the ledger.
- Every report is a structured message with cycle ID, token address/symbol,
  agent, task assigned, findings, decision, relevant market data, timestamp,
  next requested action and status. The full trail is kept in
  `workflow_messages` in the same database.

## Authoritative shared files

- `kocelmemdesk/config.py` â€” PAPER/LOCKED configuration and frozen risk limits
- `kocelmemdesk/models.py` â€” normalized records, signals, envelopes, agent messages
- `kocelmemdesk/normalize.py` â€” DexScreener and Pump.fun normalization
- `kocelmemdesk/sources.py` â€” API clients, Jupiter reference, retries and failures
- `kocelmemdesk/screen.py` â€” screening rules and conservative slippage model
- `kocelmemdesk/analyst.py` â€” 100-point scoring and do-not-chase rules
- `kocelmemdesk/risk.py` â€” final veto, sizing, stops and exposure checks
- `kocelmemdesk/storage.py` â€” one SQLite schema, shared queue and message trail
- `kocelmemdesk/engine.py` â€” shared PAPER account, ledger, positions and simulator
- `kocelmemdesk/analytics.py` â€” realized/unrealized performance from the shared ledger
- `kocelmemdesk/pipeline.py` â€” strict, Commander-addressable Stage 2 stages
- `kocelmemdesk/stage3.py` â€” single Trader handoff and shared cycle
- `kocelmemdesk/commander.py` â€” Stage 4 central coordinator and workflow ledger
- `kocelmemdesk/cli.py` â€” operational commands
- `tests/test_stage2.py`, `tests/test_stage3.py`, `tests/test_stage4.py` â€” verification suites
- `DEPARTMENT_FILE_BASELINE.md` â€” standing bot instruction
- `STAGE2_REPORT.md`, `STAGE3_REPORT.md`, `STAGE4_REPORT.md` â€” stage completion records

Shared skills root:

`<bot workspace>\skills\`

## Account and execution state

The shared database holds:

- `paper_account` â€” virtual capital, equity, available/reserved/deployed balances,
  realized/unrealized P/L, fees, slippage, position counts and halt state
- `paper_positions` â€” open/closed simulated positions, entry price, quantity,
  stop/target, trailing state, last observation and stale-data flag
- `paper_trades` â€” complete trade journal with entry/exit, fees, slippage, P/L,
  risk approval, exit type and reason
- `engine_events` â€” shared engine event trail, mirrored into `logs`
- `opportunities` â€” one shared opportunity queue with unique opportunity IDs
- `workflow_messages` â€” the full structured Commander handoff history

No agent may write the money tables directly. `PaperEngine` uses
`BEGIN IMMEDIATE` transactions, revalidates inside the transaction that reserves
capital, and counts pending reservations toward the position/deployment caps.

## Initial operating limits

| Setting | Value |
|---|---:|
| Virtual capital | 100 USDT |
| Standard position | 5 USDT, downward only |
| Max simultaneous positions | 10, pending included |
| Max deployed capital | 50 USDT, pending included |
| Reserve | 50 USDT |
| Max risk per trade | 0.50 USDT |
| Scan interval | 60 seconds |
| Entry score eligibility | 70 / 100 (eligibility only, not approval) |
| Minimum token age | 3 minutes |
| Maximum token age | 24 hours |
| Minimum liquidity | 15,000 USDT |
| Minimum 5-minute volume | 5,000 USDT |
| Chain | Solana only |
| Style | Active / aggressive |
| Averaging down | Disabled |
| Increase size after loss | Disabled |
| Operational daily loss | 5 USDT â†’ stop new entries |
| Hard daily loss | 10 USDT â†’ emergency shutdown |
| Live trading | LOCKED / DISABLED |

The 70/100 threshold makes a candidate eligible for Analyst â†’ Risk review. It
never bypasses the Risk Manager veto or Commander authorisation.

## Execution model

- A fresh Jupiter 5 USDC buy quote and reverse sell quote are checked before entry.
  Quotes are routing/price-impact references only; no transaction is built or sent.
- If current Jupiter data is unavailable, the entry is not approved by the desk.
- Fills use observed price plus a conservative fee/slippage model; quoted price
  impact is used when available.
- Simulated latency, failed routes and partial fills are modeled and recorded.
- Exits use stop-loss, adaptive profit target, trailing stop, time exit, momentum
  deterioration, liquidity deterioration or emergency policy.
- Re-entry requires a fresh qualified setup after cooldown. Duplicate open or
  pending mint exposure is blocked; genuinely new setups are allowed.
- Stale position data defers exits instead of inventing a price.

## Daily loss and emergency policy

- `daily_pnl = realized daily P/L + unrealized P/L` from the shared engine.
- At **-5 USDT**, new entries halt and agents are alerted; open positions remain
  managed normally.
- At **-10 USDT**, pending entries are cancelled, open positions are closed under
  the central emergency policy, the reason is recorded, and agents are alerted.
- No averaging down, no increasing size to recover losses, no forced trades on
  stale, malicious or unsafe data.

## Sources and honest data rules

- DexScreener: boosts top/latest, token profiles, search, batch market refresh.
- Pump.fun: two official `GET /coins` views (newest launches and most recently
  traded coins). The legacy `/coins/latest` route returned HTTP 404 and is no
  longer queried.
- Jupiter Lite: quote/routing reference only. No transaction is built or submitted.
- Solana RPC: mint authority/freeze checks when available.
- Missing fields remain `null`; no price, volume, buyer count, quote or fill is
  invented. Conservative models are explicitly labeled.
- DexScreener does not expose 1-minute change or unique buyers; Pump.fun launch
  records lack 5-minute volume/change/buyer counts.
- Holder concentration, tax and transfer-restriction data are not invented.

## Testing

```powershell
py -m unittest discover -s tests -v
```

All tests use temporary SQLite files and separate accounts/fixtures only; the
main paper account and `data/kocelmemdesk.db` are never reset by tests. The
suite covers 14 Stage 2 tests, 21 Stage 3 tests and 18 Stage 4 end-to-end tests.
Final verified run: `Ran 53 tests in 418.682s â€” OK`.

## Roadmap

1. Stage 1 â€” agents and skills (complete)
2. Stage 2 â€” market intelligence (complete, frozen baseline)
3. Stage 3 â€” shared engine, paper execution, positions and risk (complete)
4. Stage 4 â€” Commander integration, continuous PAPER trading (complete)
5. Stage 5 â€” read-only real-time command dashboard (complete)

See `STAGE4_REPORT.md` and `STAGE5_REPORT.md` for verified completion evidence
and the PAPER/LOCKED declaration.
