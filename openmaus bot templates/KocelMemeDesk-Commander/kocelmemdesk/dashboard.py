"""Stage 5 live dashboard for the shared KocelMemeDesk desk.

Reads come from the existing Stage 1-4 SQLite ledger and Commander workflow.
The two deliberate PAPER controls (stop all positions and backend settings)
run through the one shared PaperEngine and never place live orders or start a
second engine. The shared PaperEngine remains the only source of account,
position and analytics figures.
"""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import LIVE_TRADING, MODE, STAGE
from .commander import WORKFLOW
from .config import Config
from .engine import PaperEngine
from .models import iso, parse_iso, utcnow
from .storage import Storage

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = Path(__file__).resolve().parent / "web"

AGENTS = [
    {"key": "COMMANDER", "name": "KocelMemeDesk Commander", "short": "Commander", "role": "Chief of Staff", "color": "#a855f7"},
    {"key": "SCANNER", "name": "KocelMemeDesk Scanner", "short": "Scanner", "role": "Discovery", "color": "#38bdf8"},
    {"key": "ANALYST", "name": "KocelMemeDesk Analyst", "short": "Analyst", "role": "100-point scoring", "color": "#818cf8"},
    {"key": "RISK_MANAGER", "name": "KocelMemeDesk Risk Manager", "short": "Risk Manager", "role": "Final veto", "color": "#f472b6"},
    {"key": "TRADER", "name": "KocelMemeDesk Trader", "short": "Trader", "role": "Paper execution", "color": "#22d3ee"},
]
ACTIVE_STATUS = {
    "COMMANDER": "WORKING",
    "SCANNER": "WORKING",
    "ANALYST": "ANALYZING",
    "RISK_MANAGER": "APPROVING",
    "TRADER": "EXECUTING",
}
OPPORTUNITY_LABELS = {
    "DISCOVERED": "DISCOVERED",
    "ANALYST_APPROVED": "UNDER ANALYSIS",
    "WATCH": "UNDER ANALYSIS",
    "ANALYST_REJECTED": "REJECTED",
    "RISK_APPROVED": "APPROVED",
    "RISK_REJECTED": "REJECTED",
    "EXECUTED": "PAPER TRADE OPEN",
    "ENTRY_REJECTED": "REJECTED",
    "COMPLETED": "COMPLETED",
    "EXPIRED": "EXPIRED",
}


class SettingsUpdate(BaseModel):
    """Only the user-editable desk settings; safety fields cannot be posted."""

    starting_capital_usdt: Optional[float] = None
    scan_interval_seconds: Optional[int] = None
    score_threshold: Optional[int] = None
    standard_position_usdt: Optional[float] = None
    max_deployed_usdt: Optional[float] = None
    reserve_usdt: Optional[float] = None

    model_config = ConfigDict(extra="forbid")


app = FastAPI(title="KocelMemeDesk Stage 5 Command Dashboard", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


def _loads(value: Any, default: Any = None) -> Any:
    if default is None:
        default = {}
    if isinstance(value, (dict, list)):
        return value
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return default


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


SETTING_RANGES = {
    "scan_interval_seconds": (5, 3600),
    "score_threshold": (1, 100),
    "virtual_capital_usdt": (1.0, 1_000_000.0),
    "standard_position_usdt": (0.01, 10_000.0),
    "max_deployed_usdt": (0.01, 10_000.0),
    "reserve_usdt": (0.0, 10_000.0),
}
SETTING_META_KEYS = {
    "scan_interval_seconds": "config.scan_interval_seconds",
    "score_threshold": "config.score_threshold",
    "virtual_capital_usdt": "config.virtual_capital_usdt",
    "standard_position_usdt": "config.standard_position_usdt",
    "max_deployed_usdt": "config.max_deployed_usdt",
    "reserve_usdt": "config.reserve_usdt",
}


def _validate_settings(
    config: Config, current: Dict[str, Any], updates: Dict[str, Any]
) -> Tuple[Dict[str, Any], Optional[str]]:
    proposed = dict(current)
    for key, raw in updates.items():
        if key == "starting_capital_usdt":
            value = _num(raw, -1.0)
            if value <= 0 or not math.isfinite(value):
                return {}, "Starting capital must be a positive number."
            proposed["virtual_capital_usdt"] = value
            continue
        if key not in SETTING_RANGES:
            return {}, f"Setting {key} is not editable here."
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return {}, f"Setting {key} must be a number."
        if not math.isfinite(value):
            return {}, f"Setting {key} must be finite."
        low, high = SETTING_RANGES[key]
        if value < low or value > high:
            label = key.replace("_", " ")
            return {}, f"{label.title()} must be between {low} and {high}."
        proposed[key] = int(value) if key in {"scan_interval_seconds", "score_threshold"} else value

    if proposed["score_threshold"] < config.watch_score_floor:
        return {}, f"Score eligibility cannot be below the watch floor ({config.watch_score_floor}/100)."
    if proposed["standard_position_usdt"] > proposed["max_deployed_usdt"]:
        return {}, "Standard position cannot exceed max deployed."
    if proposed["max_deployed_usdt"] + proposed["reserve_usdt"] > proposed["virtual_capital_usdt"] + 1e-6:
        return {}, "Max deployed plus reserve cannot exceed starting capital."
    return proposed, None


def _age_seconds(ts: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    parsed = parse_iso(ts)
    if parsed is None:
        return None
    now = now or datetime.now(timezone.utc)
    return round(max(0.0, (now - parsed).total_seconds()), 1)


def _read_rows(config: Config, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    """Strict read-only access to the one shared database."""
    path = Path(config.db_path).resolve()
    uri = "file:" + urllib.parse.quote(path.as_posix(), safe="/:") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _summary_for(message: Dict[str, Any]) -> str:
    payload = _loads(message.get("payload"))
    parts = []
    if payload.get("decision"):
        parts.append(str(payload["decision"]))
    if payload.get("status"):
        parts.append(str(payload["status"]))
    findings = payload.get("findings")
    if isinstance(findings, dict):
        if findings.get("error"):
            parts.append(str(findings["error"]))
        elif findings.get("reason"):
            parts.append(str(findings["reason"]))
        elif findings.get("reason"):
            parts.append(str(findings["reason"]))
    if not parts and message.get("message_type"):
        parts.append(str(message["message_type"]))
    return " · ".join(parts) or "no detail"


def _agent_states(messages: List[Dict[str, Any]], now: datetime) -> List[Dict[str, Any]]:
    states: List[Dict[str, Any]] = []
    for agent in AGENTS:
        key = agent["key"]
        relevant = [m for m in messages if m.get("sender") == key or m.get("recipient") == key]
        last = relevant[-1] if relevant else None
        last_instruction = next(
            (m for m in reversed(relevant) if m.get("recipient") == key and m.get("message_type") == "INSTRUCTION"),
            None,
        )
        response = None
        if last_instruction:
            response = next(
                (
                    m
                    for m in messages
                    if m.get("id", 0) > last_instruction.get("id", 0)
                    and m.get("sender") == key
                    and m.get("message_type") == "RESPONSE"
                ),
                None,
            )
        if last_instruction and response is None:
            status = ACTIVE_STATUS[key]
        elif response is not None and response.get("status") in {"FAILED", "REJECTED"}:
            status = "ERROR"
        elif last is not None and last.get("status") in {"FAILED", "REJECTED"}:
            status = "ERROR"
        elif last is not None:
            status = "COMPLETED"
        else:
            status = "IDLE"
        focus = last_instruction or last or {}
        payload = _loads(focus.get("payload"))
        states.append(
            {
                **agent,
                "status": status,
                "task": payload.get("task_assigned") or "No task assigned",
                "token": payload.get("token_symbol") or payload.get("token_address") or "—",
                "last_activity": last.get("ts") if last else None,
                "last_activity_age_seconds": _age_seconds(last.get("ts") if last else None, now),
                "last_message": _summary_for(last) if last else "No message yet",
                "cycle": last.get("cycle") if last else None,
            }
        )
    return states


def _chart_series(
    account: Dict[str, Any],
    trades: List[Dict[str, Any]],
    positions: List[Dict[str, Any]],
    messages: List[Dict[str, Any]],
) -> Dict[str, Any]:
    closed = sorted(
        [t for t in trades if t.get("status") == "CLOSED" and t.get("exit_time")],
        key=lambda t: str(t.get("exit_time")),
    )
    initial = _num(account.get("initial_capital_usdt"), 100.0)

    equity: List[Dict[str, Any]] = []
    cumulative: List[Dict[str, Any]] = []
    profit_per_trade: List[Dict[str, Any]] = []
    running = 0.0
    first_ts = str(closed[0].get("exit_time")) if closed else account.get("updated_at")
    equity.append({"t": first_ts, "v": round(initial, 6)})
    cumulative.append({"t": first_ts, "v": 0.0})
    for trade in closed:
        pnl = _num(trade.get("net_pnl_usdt"))
        running += pnl
        ts = str(trade.get("exit_time"))
        equity.append({"t": ts, "v": round(initial + running, 6)})
        cumulative.append({"t": ts, "v": round(running, 6)})
        profit_per_trade.append(
            {
                "t": ts,
                "symbol": trade.get("symbol") or "—",
                "pnl": round(pnl, 6),
                "trade_id": trade.get("trade_id"),
            }
        )

    daily: Dict[str, float] = {}
    frequency: Dict[str, int] = {}
    for trade in closed:
        day = str(trade.get("exit_time"))[:10]
        daily[day] = daily.get(day, 0.0) + _num(trade.get("net_pnl_usdt"))
        hour = str(trade.get("entry_time"))[:13]
        frequency[hour] = frequency.get(hour, 0) + 1
    daily_series = [{"t": day, "v": round(daily[day], 6)} for day in sorted(daily)]
    frequency_series = [{"t": hour, "v": frequency[hour]} for hour in sorted(frequency)]

    wins = sum(1 for t in closed if _num(t.get("net_pnl_usdt")) > 0)
    losses = sum(1 for t in closed if _num(t.get("net_pnl_usdt")) < 0)

    position_events: List[Tuple[str, int]] = []
    for trade in trades:
        if trade.get("entry_time"):
            position_events.append((str(trade["entry_time"]), 1))
        if trade.get("status") == "CLOSED" and trade.get("exit_time"):
            position_events.append((str(trade["exit_time"]), -1))
    position_events.sort(key=lambda item: item[0])
    open_over_time = []
    level = 0
    for ts, delta in position_events:
        level += delta
        open_over_time.append({"t": ts, "v": max(0, level)})
    for pos in positions:
        if not any(item["t"] == pos.get("entry_time") for item in open_over_time):
            open_over_time.append({"t": pos.get("entry_time"), "v": _num(account.get("open_position_count"))})

    activity_counts: Dict[str, int] = {agent["key"]: 0 for agent in AGENTS}
    response_times: Dict[str, List[float]] = {agent["key"]: [] for agent in AGENTS}
    by_cycle: Dict[int, List[Dict[str, Any]]] = {}
    for message in messages:
        key = message.get("sender")
        if key in activity_counts:
            activity_counts[key] += 1
        by_cycle.setdefault(int(message.get("cycle") or 0), []).append(message)
    for cycle_messages in by_cycle.values():
        ordered = sorted(cycle_messages, key=lambda m: m.get("id", 0))
        for agent in AGENTS:
            key = agent["key"]
            instructions = [m for m in ordered if m.get("recipient") == key and m.get("message_type") == "INSTRUCTION"]
            for instruction in instructions:
                match = next(
                    (
                        m
                        for m in ordered
                        if m.get("id", 0) > instruction.get("id", 0)
                        and m.get("sender") == key
                        and m.get("message_type") == "RESPONSE"
                    ),
                    None,
                )
                if match:
                    seconds = _age_seconds(instruction.get("ts"))
                    end = parse_iso(match.get("ts"))
                    start = parse_iso(instruction.get("ts"))
                    if start and end:
                        response_times[key].append(round(max(0.0, (end - start).total_seconds()), 2))
                    elif seconds is not None:
                        response_times[key].append(seconds)
    agent_activity = [
        {
            "agent": key,
            "messages": count,
            "avg_response_seconds": round(sum(response_times[key]) / len(response_times[key]), 2)
            if response_times[key]
            else None,
        }
        for key, count in activity_counts.items()
    ]

    return {
        "equity_curve": equity,
        "cumulative_realized_pnl": cumulative,
        "daily_pnl": daily_series,
        "win_loss": {"wins": wins, "losses": losses},
        "profit_per_trade": profit_per_trade,
        "trade_frequency": frequency_series,
        "open_positions_over_time": open_over_time,
        "agent_activity": agent_activity,
    }


def _health_panel(config: Config, account: Dict[str, Any], engine_health: Dict[str, Any]) -> Dict[str, Any]:
    try:
        source_rows = _read_rows(
            config,
            "SELECT source,endpoint,ok,status_code,latency_ms,error,record_count,observed_at "
            "FROM source_health WHERE id IN (SELECT MAX(id) FROM source_health GROUP BY source) "
            "ORDER BY source",
        )
    except sqlite3.Error:
        source_rows = []
    fresh_cutoff = datetime.now(timezone.utc) - timedelta(seconds=config.source_freshness_seconds)
    fresh_rows = []
    for row in source_rows:
        observed = parse_iso(row.get("observed_at"))
        if observed is not None and observed >= fresh_cutoff:
            fresh_rows.append(row)
    source_rows = fresh_rows
    sources = []
    for row in source_rows:
        sources.append(
            {
                "source": row.get("source"),
                "endpoint": row.get("endpoint"),
                "ok": bool(row.get("ok")),
                "status_code": row.get("status_code"),
                "latency_ms": row.get("latency_ms"),
                "error": row.get("error"),
                "observed_at": row.get("observed_at"),
            }
        )
    by_source = {item["source"]: item for item in sources}

    def group(*names: str) -> Dict[str, Any]:
        rows = [by_source[name] for name in names if name in by_source]
        # These groups are redundant source sets. One healthy fresh source is
        # enough for the group to work; individual failures stay visible in
        # the sources list instead of masking an otherwise working feed.
        ok = any(row["ok"] for row in rows) if rows else None
        newest = max((row["observed_at"] or "" for row in rows), default=None)
        return {"status": "OK" if ok else ("DEGRADED" if ok is False else "UNKNOWN"), "last_seen": newest, "sources": rows}

    db_path = Path(config.db_path).resolve()
    database = {
        "status": "OK" if db_path.exists() else "MISSING",
        "path": str(db_path),
        "bytes": db_path.stat().st_size if db_path.exists() else 0,
        "updated_at": account.get("updated_at"),
    }
    return {
        "commander": "OK" if engine_health.get("paper_lock") else "DEGRADED",
        "engine": "OK" if engine_health.get("paper_lock") and not engine_health.get("emergency_shutdown") else "DEGRADED",
        "database": database,
        "market_data": group(*[row["source"] for row in sources]),
        "dexscreener": group(*[row["source"] for row in sources if str(row["source"]).startswith("dexscreener")]),
        "pumpfun": group(*[row["source"] for row in sources if str(row["source"]).startswith("pumpfun")]),
        "jupiter": group(*[row["source"] for row in sources if str(row["source"]).startswith("jupiter")]),
        "sources": sources,
        "last_successful_scan": next(
            (row["completed_at"] for row in _safe_cycles(config) if not _loads(row.get("summary")).get("errors")),
            None,
        ),
        "last_successful_trade": next(
            (t.get("exit_time") for t in _safe_trades(config) if t.get("status") == "CLOSED" and _num(t.get("net_pnl_usdt")) > 0),
            None,
        ),
        "last_backend_update": account.get("updated_at"),
        "uptime_seconds": _age_seconds(_safe_first_cycle(config)),
    }


def _safe_cycles(config: Config) -> List[Dict[str, Any]]:
    try:
        return _read_rows(config, "SELECT cycle,started_at,completed_at,duration_ms,summary FROM cycles ORDER BY cycle DESC LIMIT 100")
    except sqlite3.Error:
        return []


def _safe_trades(config: Config) -> List[Dict[str, Any]]:
    try:
        return _read_rows(config, "SELECT * FROM paper_trades ORDER BY entry_time DESC LIMIT 500")
    except sqlite3.Error:
        return []


def _safe_first_cycle(config: Config) -> Optional[str]:
    try:
        rows = _read_rows(config, "SELECT started_at FROM cycles ORDER BY cycle ASC LIMIT 1")
        return rows[0].get("started_at") if rows else None
    except sqlite3.Error:
        return None


def _safe_signals(config: Config) -> List[Dict[str, Any]]:
    try:
        rows = _read_rows(
            config,
            "SELECT * FROM signals ORDER BY created_at DESC LIMIT 120",
        )
    except sqlite3.Error:
        return []
    result = []
    for row in rows:
        item = dict(row)
        item["payload"] = _loads(item.get("payload"))
        result.append(item)
    return result


def build_snapshot() -> Dict[str, Any]:
    config = Config.from_env(ROOT)
    storage = Storage(config.db_path)
    engine = PaperEngine(config, storage)
    now = datetime.now(timezone.utc)

    account = engine.get_account_state()
    positions = engine.get_open_positions()
    trades = engine.get_trade_history(limit=500)
    engine_events = engine.get_engine_events(limit=300)
    engine_health = engine.get_system_health()
    analytics = engine.get_analytics()
    cycles = storage.recent_cycles(limit=100)

    try:
        messages = storage.workflow_messages(limit=2000)
    except sqlite3.Error:
        messages = []
    try:
        opportunities = storage.opportunities(limit=1000)
    except sqlite3.Error:
        opportunities = []
    try:
        workflow_summary = storage.workflow_summary()
    except sqlite3.Error:
        workflow_summary = {"opportunities_by_status": {}, "message_count": 0, "recent_messages": []}

    try:
        decisions = [
            {
                **row,
                "payload": _loads(row.get("payload")),
            }
            for row in reversed(
                _read_rows(
                    config,
                    "SELECT id,signal_id,stage,verdict,created_at,payload FROM decisions ORDER BY id DESC LIMIT 500",
                )
            )
        ]
    except sqlite3.Error:
        decisions = []
    try:
        logs = list(reversed(_read_rows(config, "SELECT id,ts,level,message,context FROM logs ORDER BY id DESC LIMIT 300")))
    except sqlite3.Error:
        logs = []

    meta_rows = _read_rows(config, "SELECT key,value FROM meta")
    meta = {row["key"]: _loads(row["value"], row["value"]) for row in meta_rows}

    for opportunity in opportunities:
        raw_status = opportunity.get("status")
        opportunity["display_status"] = OPPORTUNITY_LABELS.get(raw_status, str(raw_status or "UNKNOWN"))
    for message in messages:
        message["summary"] = _summary_for(message)

    series = _chart_series(account, trades, positions, messages)
    agent_states = _agent_states(messages, now)
    max_drawdown_pct = 0.0
    peak = -1e18
    for point in series["equity_curve"]:
        peak = max(peak, _num(point.get("v")))
        if peak > 0:
            max_drawdown_pct = max(max_drawdown_pct, (peak - _num(point.get("v"))) / peak * 100.0)

    initial = _num(account.get("initial_capital_usdt"), 100.0)
    equity = _num(account.get("equity_usdt"), initial)
    account_view = {
        **account,
        "initial_capital_usdt": round(initial, 6),
        "equity_usdt": round(equity, 6),
        "total_return_pct": round((equity - initial) / initial * 100.0, 6) if initial else 0.0,
        "maximum_drawdown_pct": round(max_drawdown_pct, 6),
    }

    edges = [
        {
            "id": message.get("id"),
            "from": message.get("sender"),
            "to": message.get("recipient"),
            "type": message.get("message_type"),
            "status": message.get("status"),
            "ts": message.get("ts"),
            "token": (_loads(message.get("payload")) or {}).get("token_symbol"),
            "summary": message.get("summary"),
        }
        for message in messages[-80:]
    ]

    signature = "|".join(
        [
            str(meta.get("schema_version")),
            str(meta.get("stage")),
            str(account.get("updated_at")),
            str(len(trades)),
            str(max((t.get("exit_time") or "" for t in trades), default="")),
            str(len(positions)),
            str(max((p.get("updated_at") or "" for p in positions), default="")),
            str(len(messages)),
            str(max((m.get("id") or 0 for m in messages), default=0)),
            str(len(opportunities)),
            str(max((o.get("updated_at") or "" for o in opportunities), default="")),
            str(max((c.get("cycle") or 0 for c in cycles), default=0)),
            "|".join(
                str(getattr(config, key))
                for key in (
                    "scan_interval_seconds", "score_threshold", "virtual_capital_usdt",
                    "standard_position_usdt", "max_deployed_usdt", "reserve_usdt",
                )
            ),
        ]
    )

    return {
        "signature": signature,
        "server_time": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "runtime": {
            "stage": int(meta.get("stage", STAGE) or STAGE),
            "mode": str(meta.get("mode", MODE) or MODE),
            "live_trading": str(meta.get("live_trading", LIVE_TRADING) or LIVE_TRADING),
            "schema_version": str(meta.get("schema_version", "")),
            "session_id": meta.get("session_id"),
            "paper_lock": bool(meta.get("mode", MODE) == MODE and meta.get("live_trading", LIVE_TRADING) == LIVE_TRADING),
            "scan_interval_seconds": config.scan_interval_seconds,
            "score_threshold": config.score_threshold,
            "virtual_capital_usdt": config.virtual_capital_usdt,
            "standard_position_usdt": config.standard_position_usdt,
            "max_open_positions": config.max_open_positions,
            "max_deployed_usdt": config.max_deployed_usdt,
            "reserve_usdt": config.reserve_usdt,
            "max_risk_per_trade_usdt": config.max_risk_per_trade_usdt,
            "operational_daily_loss_usdt": config.operational_daily_loss_usdt,
            "hard_daily_loss_usdt": config.hard_daily_loss_usdt,
            "workflow": list(WORKFLOW),
        },
        "account": account_view,
        "positions": positions,
        "trades": trades,
        "opportunities": opportunities,
        "signals": _safe_signals(config),
        "workflow_messages": messages,
        "workflow_summary": workflow_summary,
        "decisions": decisions,
        "engine_events": engine_events,
        "logs": logs,
        "cycles": cycles,
        "agents": agent_states,
        "edges": edges,
        "analytics": analytics,
        "series": series,
        "health": _health_panel(config, account, engine_health),
    }


@app.get("/", response_class=FileResponse)
async def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html", media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/api/snapshot")
async def snapshot() -> JSONResponse:
    try:
        payload = await asyncio.to_thread(build_snapshot)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})
    except Exception as exc:  # pragma: no cover - surfaced to the UI as an error state
        return JSONResponse({"error": f"{type(exc).__name__}: {exc}"}, status_code=500)


@app.get("/api/settings")
async def get_settings() -> JSONResponse:
    try:
        config = Config.from_env(ROOT)
        return JSONResponse(
            {
                "ok": True,
                "settings": {
                    "starting_capital_usdt": config.virtual_capital_usdt,
                    "scan_interval_seconds": config.scan_interval_seconds,
                    "score_threshold": config.score_threshold,
                    "standard_position_usdt": config.standard_position_usdt,
                    "max_deployed_usdt": config.max_deployed_usdt,
                    "reserve_usdt": config.reserve_usdt,
                },
                "safety": {
                    "mode": MODE,
                    "live_trading": LIVE_TRADING,
                    "paper_lock": True,
                    "capital_change_requires_flat_desk": True,
                },
            },
            headers={"Cache-Control": "no-store"},
        )
    except Exception as exc:  # pragma: no cover - surfaced to the UI
        return JSONResponse({"ok": False, "reason": str(exc)}, status_code=500)


@app.post("/api/settings")
async def update_settings(payload: SettingsUpdate) -> JSONResponse:
    def work() -> JSONResponse:
        config = Config.from_env(ROOT)
        engine = PaperEngine(config, Storage(config.db_path))
        current = {
            "scan_interval_seconds": config.scan_interval_seconds,
            "score_threshold": config.score_threshold,
            "virtual_capital_usdt": config.virtual_capital_usdt,
            "standard_position_usdt": config.standard_position_usdt,
            "max_deployed_usdt": config.max_deployed_usdt,
            "reserve_usdt": config.reserve_usdt,
        }
        updates = payload.model_dump(exclude_none=True)
        if not updates:
            return JSONResponse({"ok": False, "reason": "No settings supplied."}, status_code=400)
        proposed, error = _validate_settings(config, current, updates)
        if error:
            return JSONResponse({"ok": False, "reason": error}, status_code=400)

        changing_capital = "starting_capital_usdt" in updates
        if changing_capital:
            state = engine.get_account_state()
            if state["open_position_count"] or state.get("pending_entry_count", 0):
                return JSONResponse(
                    {
                        "ok": False,
                        "reason": "Stop all positions first; starting capital can only change on a flat desk.",
                    },
                    status_code=409,
                )

        def apply(conn: sqlite3.Connection) -> Dict[str, Any]:
            changes: Dict[str, Any] = {}
            for key, value in proposed.items():
                meta_key = SETTING_META_KEYS[key]
                if current.get(key) != value:
                    changes[key] = {"from": current.get(key), "to": value}
                conn.execute(
                    "INSERT INTO meta(key,value,updated_at) VALUES(?,?,datetime('now')) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    (meta_key, str(value)),
                )
            if changing_capital:
                conn.execute(
                    "UPDATE paper_account SET initial_capital_usdt=?,updated_at=? WHERE id=1",
                    (round(proposed["virtual_capital_usdt"], 6), iso(utcnow())),
                )
            fresh = engine._recompute_account(conn)
            engine._event(
                conn,
                "INFO",
                "Commander",
                "BACKEND_SETTINGS_UPDATED",
                "user updated backend desk settings through the dashboard",
                {"changes": changes, "source": "dashboard", "paper_lock": True},
            )
            return {
                "ok": True,
                "settings": {
                    "starting_capital_usdt": fresh["initial_capital_usdt"],
                    "scan_interval_seconds": proposed["scan_interval_seconds"],
                    "score_threshold": proposed["score_threshold"],
                    "standard_position_usdt": proposed["standard_position_usdt"],
                    "max_deployed_usdt": proposed["max_deployed_usdt"],
                    "reserve_usdt": proposed["reserve_usdt"],
                },
                "account": fresh,
            }

        return JSONResponse(engine._run_tx(apply, recompute=False), headers={"Cache-Control": "no-store"})

    try:
        return await asyncio.to_thread(work)
    except Exception as exc:  # pragma: no cover - surfaced to the UI
        return JSONResponse({"ok": False, "reason": f"{type(exc).__name__}: {exc}"}, status_code=500)


@app.post("/api/positions/stop-all")
async def stop_all_positions() -> JSONResponse:
    def work() -> JSONResponse:
        config = Config.from_env(ROOT)
        engine = PaperEngine(config, Storage(config.db_path))
        result = engine.close_all_positions()
        return JSONResponse(result, status_code=200 if result.get("ok") else 207)

    try:
        return await asyncio.to_thread(work)
    except Exception as exc:  # pragma: no cover - surfaced to the UI
        return JSONResponse({"ok": False, "reason": f"{type(exc).__name__}: {exc}"}, status_code=500)


@app.get("/api/stream")
async def stream(request: Request) -> StreamingResponse:
    async def generator():
        last_signature: Optional[str] = None
        idle_cycles = 0
        while True:
            if await request.is_disconnected():
                break
            try:
                payload = await asyncio.to_thread(build_snapshot)
                signature = payload["signature"]
                if signature != last_signature:
                    yield (
                        f"id: {signature}\n"
                        "event: snapshot\n"
                        f"data: {json.dumps(payload, default=str, separators=(',', ':'))}\n\n"
                    )
                    last_signature = signature
                    idle_cycles = 0
                else:
                    idle_cycles += 1
                    if idle_cycles >= 3:
                        yield ": keepalive\n\n"
                        idle_cycles = 0
            except Exception as exc:
                yield (
                    "event: error\ndata: "
                    + json.dumps({"error": f"{type(exc).__name__}: {exc}"}, separators=(",", ":"))
                    + "\n\n"
                )
            await asyncio.sleep(2)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run("kocelmemdesk.dashboard:app", host="0.0.0.0", port=8765, log_level="info")
