# KocelMemeDesk Commander — Stage 4/5 PAPER desk template

Portable template for OpenMausBot, Grok, or another AI bot. It contains the real
KocelMemeDesk system: Stage 4 Commander coordination, the shared Stage 1–3
pipeline, one PAPER engine, one SQLite ledger, and the Stage 5 read-only live
dashboard. No live trading path, no wallet, no signing, no secrets and no trade
history are included.

**PAPER ONLY. `LIVE_TRADING=LOCKED`. PROFIT IS NOT GUARANTEED.**

## What this template does

- Runs the exact Commander-mediated cycle:
  `COMMANDER → SCANNER → COMMANDER → ANALYST → COMMANDER → RISK MANAGER → COMMANDER → TRADER → COMMANDER`
- Keeps Commander as the single coordinator; specialists never message each other.
- Keeps the Risk Manager veto final; Commander cannot override a rejection.
- Uses one shared `PaperEngine` and one shared SQLite database for all money state.
- Serves a read-only live dashboard on port 8765 with SSE and JSON snapshot.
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
| Score eligibility threshold | 60/100 (eligibility only, never trade authority) |
| Risk per trade | 0.50 USDT |
| Operational / hard daily loss limit | 5 / 10 USDT |
| Averaging down | Prohibited |

## Repository layout

```text
openmaus bot templates/
└── KocelMemeDesk-Commander/
    ├── README.md                 this guide
    ├── BOT_TEMPLATE.md           copy-paste system prompt for Grok / any bot
    ├── SOUL.md                   OpenMausBot standing instructions
    ├── SKILL.md                  OpenMausBot skill manifest
    ├── TEMPLATE_METADATA.json    machine-readable template details
    ├── requirements.txt          Python dependencies
    ├── .gitignore
    ├── close_all_paper_positions.py
    ├── kocelmemdesk/             the shared desk package
    │   └── web/                  dashboard HTML/CSS/JS
    ├── tests/                    Stage 2/3/4 regression suites
    ├── data/README.md            ledger is created on first run
    └── logs/.gitkeep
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

- The dashboard is read-only: only GET routes; it cannot place, close or edit trades.
- The shared database is the single source of truth; refreshing the dashboard never
  resets the account.
- Changing starting capital must be a deliberate backend/session action, never a
  silent reset of an active account.
- Do not add a wallet, signing key, live order route or separate ledger. Doing so
  breaks the template's safety contract.

## Verification

Run `py -m pytest tests -q` before using the loop. The shipped suites cover the
Stage 2 pipeline, Stage 3 shared execution and Stage 4 Commander workflow.
