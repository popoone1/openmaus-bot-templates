# KocelMemeDesk Commander â€” Stage 4/5 PAPER desk template

Portable template for OpenMausBot, Grok, or another AI bot. It contains the real
KocelMemeDesk system: Stage 4 Commander coordination, the shared Stage 1â€“3
pipeline, one PAPER engine, one SQLite ledger, and the Stage 5 read-only live
dashboard. No live trading path, no wallet, no signing, no secrets and no trade
history are included.

**PAPER ONLY. `LIVE_TRADING=LOCKED`. PROFIT IS NOT GUARANTEED.**

## What this template does

- Runs the exact Commander-mediated cycle:
  `COMMANDER â†’ SCANNER â†’ COMMANDER â†’ ANALYST â†’ COMMANDER â†’ RISK MANAGER â†’ COMMANDER â†’ TRADER â†’ COMMANDER`
- Keeps Commander as the single coordinator; specialists never message each other.
- Keeps the Risk Manager veto final; Commander cannot override a rejection.
- Uses one shared `PaperEngine` and one shared SQLite database for all money state.
- Serves a PAPER-control live dashboard on port 8765 with SSE and JSON snapshot.
- Starts with a fresh 100 USDT virtual account; no positions or trades are shipped.

## Operating limits baked into the code

| Setting | Value |
|---|---|
| Chain | Solana |
| Mode | PAPER |
| Live trading | LOCKED / disabled |
| Virtual starting capital | 100 USDT |
| Standard position | 5 USDT (adjustable downward only) |
| Maximum simultaneous positions | 10 |
| Maximum deployed capital | 50 USDT |
| Reserve | 50 USDT |
| Scan cycle | 60 seconds |
| Score eligibility threshold | 70/100 (eligibility only, never trade authority) |
| Risk per trade | 0.50 USDT |
| Operational / hard daily loss limit | 5 / 10 USDT |
| Averaging down | Prohibited |

## Live sources and small-profit mode

- DexScreener discovery, search and batch market refresh are checked every cycle.
- Pump.fun uses the two working `frontend-api-v3.pump.fun/coins` views
  (`created_timestamp` and `last_trade_timestamp`). The old `/coins/latest` route
  is no longer queried.
- Dashboard source groups are judged only from the last 300 seconds of observations.
  Redundant healthy sources keep a group `OK`; individual failures remain visible
  in the source list. No historical failure can keep a healthy group `DEGRADED`.
- Screening accepts tokens at least 60 seconds old (up to 48 hours), with at least
  10,000 USDT liquidity, 2,000 USDT 5-minute volume and 2 5-minute buys.
  Moves above 15% in 5 minutes are rejected as `DO_NOT_CHASE`.
- Targets are 3.0â€“4.5% and are always raised above modeled round-trip slippage and
  fees. Stops stay tight (1.2â€“1.8%), trailing exits activate at 1.5%, and time exits
  occur after 10 minutes. These are PAPER rules, not profit guarantees.

## Repository layout

```text
openmaus bot templates/
â””â”€â”€ KocelMemeDesk-Commander/
    â”œâ”€â”€ README.md                 this guide
    â”œâ”€â”€ BOT_TEMPLATE.md           copy-paste system prompt for Grok / any bot
    â”œâ”€â”€ SOUL.md                   OpenMausBot standing instructions
    â”œâ”€â”€ SKILL.md                  OpenMausBot skill manifest
    â”œâ”€â”€ TEMPLATE_METADATA.json    machine-readable template details
    â”œâ”€â”€ requirements.txt          Python dependencies
    â”œâ”€â”€ .gitignore
    â”œâ”€â”€ close_all_paper_positions.py
    â”œâ”€â”€ kocelmemdesk/             the shared desk package
    â”‚   â””â”€â”€ web/                  dashboard HTML/CSS/JS
    â”œâ”€â”€ tests/                    Stage 2/3/4 regression suites
    â”œâ”€â”€ data/README.md            ledger is created on first run
    â””â”€â”€ logs/.gitkeep
```

## Import into OpenMausBot

1. Create a bot and paste `SOUL.md` into its standing instructions.
2. Copy this folder into that bot's workspace. Put `SKILL.md` in the bot's
   `skills/kocelmemdesk-commander/` folder so the skill is discoverable by keyword.
3. Install dependencies: `py -m pip install -r requirements.txt`.
4. From this folder, run `py -m kocelmemdesk selfcheck`. Confirm
   `mode=PAPER`, `live_trading=LOCKED` and `paper_lock=true`.
5. Start the desk: `py -m kocelmemdesk loop`.
6. Start the dashboard: `py -m uvicorn kocelmemdesk.dashboard:app --host 0.0.0.0 --port 8765`.
7. Open `http://127.0.0.1:8765/`. For phone access, use the host's LAN IPv4 address
   with the same port, on the same Wi-Fi/hotspot.

## Import into Grok or another AI bot

1. Set `BOT_TEMPLATE.md` as the bot's system/custom instructions.
2. Give the bot the `kocelmemdesk/` package, `tests/`, and this README.
3. Have it run the same install, selfcheck, loop and dashboard commands above.
4. Ask it to report cycle ID, token, agent, findings, decision, market data,
   timestamp, next requested action and status, exactly as the template requires.

## Safe operation

- The dashboard exposes only deliberate PAPER controls: stop all open positions and backend desk settings. It cannot place live orders, unlock live trading or edit trade history.
- The shared database is the single source of truth; refreshing the dashboard never
  resets the account.
- Changing starting capital must be a deliberate backend/session action, never a
  silent reset of an active account.
- Do not add a wallet, signing key, live order route or separate ledger. Doing so
  breaks the template's safety contract.

## Verification

Run `py -m pytest tests -q` before using the loop. The shipped suites cover the
Stage 2 pipeline, Stage 3 shared execution and Stage 4 Commander workflow.
