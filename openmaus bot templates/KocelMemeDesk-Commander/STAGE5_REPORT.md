# KocelMemeDesk Stage 5 — Read-only Live Dashboard Report

**PAPER ONLY. `LIVE_TRADING=LOCKED`. PAPER-ONLY CONTROLS. PROFIT IS NOT GUARANTEED.**

Effective: 2026-11-27 UTC.

## 1. Access

| Access | URL | Status |
|---|---|---|
| Localhost | `http://127.0.0.1:8765/` | HTTP 200 |
| LAN / phone on same Wi-Fi | `http://<host-lan-ip>:8765/` | HTTP 200 from the desk host; recheck `ipconfig` if the network changes |
| Public tunnel | Not shipped | No public URL is part of this template; see Limitations |

The dashboard runs on port **8765** instead of the trading backend's port. It is
bound to `0.0.0.0` and served by `uvicorn`.

## 2. Framework and rendering

- Backend: **FastAPI** + `uvicorn`, `kocelmemdesk/dashboard.py`.
- Frontend: **vanilla JavaScript ES module**, HTML and CSS in
  `kocelmemdesk/web/`; no React/Vite build step and no second app.
- Visuals: CSS `perspective`, 3D transforms, glass panels, animated glow, inline
  SVG connection lines and SVG charts drawn from backend series.
- Transport: JSON snapshot plus **Server-Sent Events**; the UI never polls a
  separate fake feed. The server only emits when a database/engine signature changes.

## 3. Components

The eight requested sections are present in the sidebar and implemented as
distinct views:

1. **Overview** — KPI cards, shared account ledger, risk strip, department
   health and latest cycle summary.
2. **3D Command Centre** — Commander hub, Scanner, Analyst, Risk Manager,
   Trader, animated real-message edges, agent telemetry, nine-step workflow
   track and structured message feed.
3. **Live Opportunities** — shared opportunity queue and qualified signals with
   token, price, liquidity, 5m volume/change, age, score, risk and stage filters.
4. **Open Positions** — engine positions with entry/current price, size, value,
   stop/target, unrealized P/L and stale-data flag.
5. **Trade History** — closed paper trades with gross P/L, fees, slippage and
   net P/L after costs.
6. **Analytics** — equity curve, cumulative realized P/L, daily P/L, win/loss,
   profit per trade, trade frequency, open positions over time, and agent
   activity/response time.
7. **Activity Logs** — Commander messages, decisions, engine events and system
   logs from shared storage, with type/search filters.
8. **Settings** — backend-editable desk limits and PAPER/LOCKED safety state, plus local
   sound/motion/compactness preferences.

## 4. All five agents connected

`dashboard.py` defines Commander, Scanner, Analyst, Risk Manager and Trader.
Agent status, task, token, last message and cycle are derived from
`workflow_messages`; no agent status is hard-coded as active. The 3D edges
light only when a corresponding message was recorded in the shared DB in the
last 30 seconds. The workflow track is the exact Stage 4 chain:

```text
COMMANDER → SCANNER → COMMANDER → ANALYST → COMMANDER → RISK MANAGER → COMMANDER → TRADER → COMMANDER → COMMANDER
```

## 5. Endpoints and streams

| Endpoint | Purpose | Mutation |
|---|---|---|
| `GET /` | Static single-page command centre | none |
| `GET /static/{path}` | CSS/JS assets | none |
| `GET /api/snapshot` | Full read-only desk snapshot | none |
| `GET /api/stream` | SSE `snapshot` events and keepalives | none |
| `POST /api/settings` | Persist user-editable desk settings in the shared backend | PAPER settings only; no safety fields |
| `POST /api/positions/stop-all` | Close all open paper positions through the shared PaperEngine | PAPER position closes only |

Snapshot reads use a SQLite `mode=ro` URI. The two POST routes call the shared `PaperEngine` for deliberate PAPER-only actions: stop-all closes open paper positions and settings persist shared backend values. No route calls `PaperEngine.open_position`, resets trade history or unlocks live trading.

## 6. Ledger-sourced balance and P/L

- Account values come from `PaperEngine.get_account_state()`; the browser does
  not compute equity, balance, fees or realized P/L.
- Open-position marks and unrealized P/L come from
  `PaperEngine.get_open_positions()`.
- Realized analytics come from `paper_trades` through the existing
  `analytics.performance_analytics`; unrealized P/L is reported separately and
  excluded from realized win rate/profit factor.
- Chart series are generated server-side from actual trades, positions and
  Commander messages. Empty history renders an explicit empty state.

At final selfcheck/status verification the shared ledger showed stage 4,
`PAPER`, `LOCKED`, 3 closed trades, 2 wins/1 loss, realized net
`−0.057642 USDT`, fees `0.014975 USDT`, slippage `0.074862 USDT`, zero open
positions and equity `99.942358 USDT`. These are live ledger values and change
as real cycles close trades.

## 7. Win/loss notifications

- Bottom-right toasts are triggered only by newly observed closed trades in the
  shared ledger, including `PAPER_EXIT`-driven closes.
- A `Set` of trade IDs prevents duplicate toasts after refresh or SSE
  reconnect; historical trades seen on first load are seeded silently.
- Each toast shows symbol, net profit/loss, percentage, exit type and trade ID;
  it is dismissible with `×`, auto-hides, and clicking it opens Trade History.
- Persistent history is the Trade History table, not browser state. Sound mute,
  reduced motion and compact tables are local preferences only.

## 8. Verification evidence

### Backend and data

```text
py -m compileall -q kocelmemdesk tests
py -m unittest discover -s tests -v
Ran 53 tests in 418.682s — OK

py -m kocelmemdesk selfcheck
stage 4 · PAPER · LOCKED · paper_lock true · schema_version 4

py -m kocelmemdesk status
workflow: exact nine-stage chain
signal_counts: EXPIRED 10, REJECTED 51, RISK APPROVED 1
```

A direct snapshot check reported 5 agents, 421 workflow messages, 35
opportunities, 3 trades and 3 cycles. Local and LAN HTTP checks both returned
`HTTP 200`. The SSE endpoint produced a `snapshot` event with the same
signature as the JSON snapshot (captured in `evidence/stream_sample.txt`).

### Browser preview

The built-in browser opened `http://127.0.0.1:8765/`, reached `body.ready`, and
returned live text: equity `$101.30` at first capture, realized P/L `$1.30`,
current agent `Scanner`, `88 messages`, cycle `#82`, `schema 4 · stage 4`,
`PAPER`, and `LOCKED · NO LIVE ORDERS`. Later ledger values moved as real trades
closed, confirming the view was live rather than static.

Screenshots:

- `evidence/screenshot-1795781946982.png` — Overview
- `evidence/screenshot-1795781958189.png` — 3D Command Centre
- `evidence/dashboard_desktop_final.png` — final 1440×900 desktop render
- `evidence/dashboard_mobile_final.png` — final 390×844 full-page mobile render

A final headless Chrome viewport check at both sizes reported:

```text
desktop: innerWidth 1440, scrollWidth 1440, sidebar column, KPI 4 columns,
         5 agents, 8 nav items, PAPER / LOCKED, equity $99.94
mobile:  innerWidth 390,  scrollWidth 390,  sidebar row,    KPI 2 columns,
         5 agents, 8 nav items, PAPER / LOCKED, equity $99.94
```

`scrollWidth == innerWidth` on both viewports confirms no horizontal overflow.

### Read-only guarantee review

- Static UI has no order form, buy/sell button, reset button, account editor or
  live toggle; the only controls are navigation, filters, local display
  preferences, mute and toast dismissal.
- Backend route review shows read-only `GET` handlers plus two explicit PAPER-only POST controls; snapshot reads open SQLite read-only.
- No dashboard code imports `stage3.execute_approved_signals` or calls
  `PaperEngine.open_position`/`close_position`.

### Mobile layout

The stylesheet includes viewport meta, sticky horizontal navigation, single-column
breakpoints at 1120/860 px and compact KPI/scene/toast rules at 560 px. A real
390×844 Chrome render confirmed the mobile sidebar becomes a row, KPIs become
two columns, all five agents and eight nav items remain present, and there is no
horizontal overflow. The same assets are served to the phone URL; no separate
mobile data path exists.

### Named-agent verification

Stage 5 checks were assigned via `coordinate_bots` to each reachable specialist:

- Scanner — `7abab198-3172-46b3-b288-ea31e3f09f73`
- Analyst — `bdb64d9d-1601-4bed-9286-990064c7942f`
- Risk Manager — `2c3b9ca2-2410-4e8c-9606-1bd6a638a836`
- Trader — `e8c79e9d-fe3d-4b9f-8951-aa603feb8dc8`

Commander is the current coordinating agent, so it was not assigned to itself;
the Stage 4 Commander workflow is verified by the tests and selfcheck above.

## 9. Limitations

- Phone access over `http://<host-lan-ip>:8765/` requires the phone to reach the
  desk host on the same Wi-Fi/hotspot. Recheck `ipconfig` if the URL stops
  working. The server is bound to `0.0.0.0:8765`, and the LAN URL returned
  HTTP 200 from the desk host during verification. A port-specific Windows
  Firewall rule may require administrator permission, and the URL was not
  tested from the phone itself. Router port forwarding or a tunnel would be
  needed from outside the LAN.
- No working public URL was obtained and no public URL is shipped with this
  template. Tunnel attempts failed on this machine/network. No credentials or
  accounts were used.
- SSE rechecks the DB every 2 seconds and emits only on signature changes; it is
  near-real-time, not a market-data tick stream.
- Upstream market-data gaps remain visible as `null`/degraded rather than being
  filled with invented values.
- This is a paper desk monitor; it does not predict prices or guarantee profit.
