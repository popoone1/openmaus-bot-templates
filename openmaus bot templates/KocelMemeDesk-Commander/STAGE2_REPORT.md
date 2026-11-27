# KocelMemeDesk — Stage 2 Completion Report

**Status:** Stage 2 implemented and running in PAPER mode.
**Mode:** `PAPER` / `LIVE_TRADING=LOCKED`.
**Scope:** market intelligence and signal generation only. No full paper execution,
no orders, no wallet/key access, no signing, no live trading.
**Result label:** PAPER — simulated market intelligence; profit is not guaranteed.

## 1. Integrations implemented

Implemented a five-stage local pipeline in Python:

`DexScreener + Pump.fun discovery → normalization → screening → Analyst scoring → Risk Manager review → QUALIFIED PAPER SIGNAL`

The SQLite store preserves observations, snapshots, watchlist, signals, decisions,
source health, cycles and logs. The CLI supports `selfcheck`, `once`, `loop` and
`status`.

## 2. DexScreener status

**Operational.** Verified live HTTP 200 for:

- `token-boosts/top/v1`
- `token-boosts/latest/v1`
- `token-profiles/latest/v1`
- `latest/dex/search`
- `tokens/v1/solana/{mints}` batch market refresh

The initially attempted `latest/dex/tokens/v1/solana/{mints}` route returned 404 and
was corrected to the working `tokens/v1/solana/{mints}` endpoint.

## 3. Pump.fun status

**Operational via two official list views.**

- `https://frontend-api-v3.pump.fun/coins?sort=created_timestamp` — HTTP 200, newest launches.
- `https://frontend-api-v3.pump.fun/coins?sort=last_trade_timestamp` — HTTP 200, most recently traded coins.
- The legacy `/coins/latest` route returned HTTP 404 and is no longer queried.
- Pump.fun launch age comes from `created_timestamp`; launch origin is marked
  `official-api`. DexScreener `pumpswap` pairs are marked `pumpfun-origin-proxy` and
  never claimed as verified Pump.fun launches.

## 4. Jupiter status

**Operational as a quote/routing reference only.**

- `https://lite-api.jup.ag/swap/v1/quote` returned HTTP 200 for tested tokens.
- Each checked token receives a 5 USDC buy quote and a reverse USDC sell quote.
- Sell route is called verified only when the reverse quote returns an `outAmount`.
- No transaction is built, simulated on-chain, signed or submitted.

## 5. Scanner status

**Running.** A detached 60-second loop was started as PID `17036`, writing to
`logs/desk_loop.out` and `logs/desk_loop.err`. A separate accelerated two-cycle loop
test completed both cycles without halting. The Scanner enforces Solana-only scope,
freshness, dedupe by mint, cooldowns, watchlist refresh and expiry of stale signals.

## 6. Market data collected

Live verification cycles observed:

| Cycle | Discovery records | Tokens | Solana pairs | Errors | Qualified |
|---:|---:|---:|---:|---:|---:|
| 1 | 88 | 54 | 36 | 0 | 0 |
| 2 | 140 | 53 | 54 | 0 | 0 |
| 3 | 223 | 104 | 66 | 0 | 0 |
| 4 | 264 | 121 | 87 | 0 | 0 |
| 5 (loop test) | 269 | — | — | 0 | 0 |
| 6 (loop test) | 263 | — | — | 0 | 0 |

All records are persisted; no live screening candidate met the required thresholds
during these samples, so no fabricated signal was created.

## 7. Normalization

`TokenSnapshot` normalizes mint, symbol, name, chain, pair address, source, URL, DEX,
quote token, price, 1m/5m/1h/6h/24h changes, volume windows, buys/sells, liquidity,
market cap, FDV, launch/pair age, age source, freshness, risk flags, data flags,
Pump.fun origin and the original source record. Missing fields stay `null`.

## 8. Filters

Implemented and tested:

- Solana only
- age 3 minutes–24 hours
- liquidity ≥ $15,000
- 5-minute volume ≥ $5,000
- ≥3 buys in 5 minutes
- active quote/volume and fresh observation ≤120 seconds
- price present and positive
- route and mint-control flags attached to screening results
- duplicate active signals suppressed for 15 minutes
- buy/sell imbalance and missing-data flags recorded

Live rejection reasons were dominated by `VOLUME_M5_BELOW_MINIMUM`, with additional
`TOO_OLD`, `TOO_NEW`, `LIQUIDITY_BELOW_MINIMUM` and `INSUFFICIENT_BUYER_PARTICIPATION`.

## 9. Scoring

Analyst uses the required 100-point model:

| Component | Points |
|---|---:|
| Momentum | 25 |
| Volume surge | 25 |
| Buyer activity | 20 |
| Breakout / continuation | 15 |
| Execution quality | 15 |

Score ≥70 is eligibility for Risk review only. Critical flags override the score.
A do-not-chase rule rejects vertical moves >25% in 5 minutes or prices >8% above the
observed range high.

## 10. Signal generation

Signals have structured records and the required statuses:

`DISCOVERED`, `ANALYZING`, `WATCH`, `REJECTED`, `BUY CANDIDATE`, `RISK APPROVED`,
`RISK REJECTED`, `EXPIRED`.

Each signal stores snapshot, screen result, analyst breakdown, risk decision,
timestamps, expiry and qualification flag. Unit tests verified generated signals,
status transitions and dedupe.

## 11. Risk Manager handoff

Only `BUY CANDIDATE` signals reach Risk Manager review. Risk applies:

- final veto
- liquidity and route checks
- mint authority/freeze checks
- position size ≤5 USDT, downward only
- max risk ≤0.50 USDT
- deployed cap 50 USDT, reserve 50 USDT
- max 10 positions
- duplicate-token block
- daily loss gates at 5 USDT and 10 USDT
- volatility-adjusted stops and short adaptive targets

Approved records become `QUALIFIED PAPER SIGNAL`; rejection is final.

## 12. Database/storage

SQLite at `data/kocelmemdesk.db` with WAL, busy timeout and retry handling. Tables:
`meta`, `cycles`, `observations`, `snapshots`, `watchlist`, `signals`, `decisions`,
`source_health`, `logs`. Historical records are append-only where appropriate and
not overwritten by later cycles.

## 13. Continuous scanning

`py -m kocelmemdesk loop` runs a 60-second cycle, sleeps only the remainder of the
interval, logs failures and continues. The detached loop PID was `17036` at report
time. Accelerated test cycles completed in 17.975s and 15.734s with zero errors.

## 14. API limitations

- DexScreener does not expose 1-minute change or unique buyers; both are `null`.
- Pump.fun `/coins` supplies launch metadata and limited market cap/liquidity fields,
  not 5-minute volume, price change, buyer counts or unique buyers.
- Pump.fun `/coins/latest` returned 404; both working `/coins` views are used instead.
- Jupiter quotes are routing references, not guaranteed fills.
- Solana RPC cannot cheaply provide holder concentration here; mint authority and
  freeze authority are checked, holder concentration remains unavailable.
- No holder-concentration, tax or transfer-restriction data is invented.

## 15. Failures and recovery

- Per-host request throttling, 8-second timeouts, two retries and exponential backoff.
- HTTP 429/5xx retry handling; 4xx failures are recorded, not fatal.
- Stage-by-stage exception isolation: one failed source or decision does not stop the loop.
- SQLite retries and transactional rollback.
- PAPER lock is verified every cycle; stored drift is logged and forced back to safe values.
- Corrected the bad DexScreener market URL after live 404 detection.
- Removed a failing dRPC fallback after its free-plan HTTP 400 response.

## 16. Testing

- 14 unit tests passed (`py -m unittest discover -s tests -v`).
- Tests cover normalization, missing fields, screening thresholds, age rejection,
  scoring breakdown, critical overrides, sizing, risk veto, route failure, persistence,
  expiry, strict stage order and dedupe.
- Live API cycles 1–6 completed with zero pipeline errors.
- Accelerated loop test completed two consecutive cycles without halt.

## 17. Files/components

- `kocelmemdesk/config.py` — PAPER-locked configuration and thresholds
- `kocelmemdesk/models.py` — normalized records, signals, cycle reports, envelopes
- `kocelmemdesk/normalize.py` — DexScreener and Pump.fun normalization
- `kocelmemdesk/sources.py` — HTTP client, DexScreener, Pump.fun, Jupiter, Solana RPC
- `kocelmemdesk/screen.py` — screening rules and conservative slippage model
- `kocelmemdesk/analyst.py` — 100-point scoring, breakout/pullback, do-not-chase
- `kocelmemdesk/risk.py` — final veto, sizing, stops, exposure and daily limits
- `kocelmemdesk/storage.py` — SQLite persistence and history
- `kocelmemdesk/pipeline.py` — strict Scanner → Analyst → Risk flow and loop
- `kocelmemdesk/cli.py` — operational commands
- `tests/test_stage2.py` — Stage 2 test suite
- `README.md` — operating instructions and limitations

## 18. Stage 3 handoff

Stage 2 remains frozen and authoritative for discovery, normalization, screening,
scoring and Risk Manager handoff. Stage 3 was subsequently authorized and completed
in `kocelmemdesk/engine.py`, `kocelmemdesk/stage3.py` and `kocelmemdesk/analytics.py`.
It consumes only fresh, unconsumed `RISK APPROVED` `QUALIFIED PAPER SIGNAL` records
from Stage 2 and routes all paper execution through the one shared `PaperEngine`.
See `STAGE3_REPORT.md` for the 22 completion items and final PAPER/LOCKED declaration.
No live execution path was added.
