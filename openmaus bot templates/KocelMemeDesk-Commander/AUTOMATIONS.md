# Automations Tab — 5-minute Commander-led desk cycle

Create one schedule automation on the Automations tab with these exact settings:

| Field | Value |
| --- | --- |
| Name | `KocelMemeDesk 5-minute Commander-led desk cycle` |
| Schedule | Every 5 minutes |
| Time zone | `Atlantic/Reykjavik` (Greenwich Mean time) |
| While busy | Skip overlapping scheduled occurrences |
| On startup | Also runs once each time OpenMausBot starts |
| Run limit | 5 minutes |
| Continuity | Each run starts fresh |

Instructions for the run:

```text
Run exactly one KocelMemeDesk Commander-led Stage 4 PAPER desk cycle now.

Work only from <workspace root>.

Run this one command and nothing else: py -m kocelmemdesk stage4-once

The command is the full handoff chain and must never be bypassed. It always starts with Commander instructing Scanner to scan, then Scanner reports to Commander, Commander routes to Analyst, Analyst reports to Commander, Commander forwards only eligible candidates to Risk Manager, Risk Manager returns its final veto, Commander forwards only fresh RISK APPROVED signals to Trader, Trader executes through the one shared PaperEngine, and Commander closes the cycle. If all bots reject, no trade is created and none is reported.

The mode and live_trading fields in the command output are the safety check: if mode is not PAPER or live_trading is not LOCKED, stop and report the exact output. Never place a live order, unlock live trading, edit the database/ledger/config/code, create a second engine, or invent a trade.

Report one short line only: cycle, PAPER/LOCKED, screened, analyst verdicts, risk verdicts, entries_opened (or 'no trade - all rejected'), open positions and equity.
```

Do not add a separate Scanner automation. A separate Scanner routine bypasses the Commander handoff chain and is deliberately left disabled. The `stage4-once` command is the only cycle authority; the dashboard reports what the shared ledger actually contains and exposes only PAPER-only controls.

The dashboard shows `NO TRADE · all bots rejected` when the cycle's `entries_opened` is zero. Historical closed trades remain in Trade History because they are real ledger records, but no new trade is invented or displayed as current when every bot rejects.
