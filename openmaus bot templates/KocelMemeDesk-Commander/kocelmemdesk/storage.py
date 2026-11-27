from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .models import Signal


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cycles (
    cycle INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL,
    chain TEXT NOT NULL,
    mint TEXT NOT NULL,
    pair_address TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_observations_mint ON observations(mint, observed_at);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    chain TEXT NOT NULL,
    mint TEXT NOT NULL,
    pair_address TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshots_mint ON snapshots(mint, observed_at);
CREATE TABLE IF NOT EXISTS watchlist (
    mint TEXT PRIMARY KEY,
    pair_address TEXT,
    rank INTEGER,
    status TEXT NOT NULL,
    added_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    cooldown_until TEXT,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS signals (
    signal_id TEXT PRIMARY KEY,
    mint TEXT NOT NULL,
    pair_address TEXT,
    chain TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    qualified INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_signals_mint_status ON signals(mint, status, created_at);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    verdict TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_decisions_signal ON decisions(signal_id, created_at);
CREATE TABLE IF NOT EXISTS source_health (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle INTEGER NOT NULL,
    source TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    ok INTEGER NOT NULL,
    status_code INTEGER,
    latency_ms INTEGER,
    error TEXT,
    record_count INTEGER,
    observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    context TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_account (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    day TEXT NOT NULL,
    initial_capital_usdt REAL NOT NULL,
    equity_usdt REAL NOT NULL,
    available_balance_usdt REAL NOT NULL,
    reserved_capital_usdt REAL NOT NULL,
    deployed_capital_usdt REAL NOT NULL,
    unrealized_pnl_usdt REAL NOT NULL,
    realized_pnl_usdt REAL NOT NULL,
    realized_daily_usdt REAL NOT NULL,
    fees_usdt REAL NOT NULL,
    fees_daily_usdt REAL NOT NULL,
    slippage_usdt REAL NOT NULL,
    open_position_count INTEGER NOT NULL,
    closed_position_count INTEGER NOT NULL,
    operational_halt INTEGER NOT NULL DEFAULT 0,
    emergency_shutdown INTEGER NOT NULL DEFAULT 0,
    shutdown_reason TEXT,
    shutdown_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_positions (
    position_id TEXT PRIMARY KEY,
    trade_id TEXT NOT NULL UNIQUE,
    signal_id TEXT NOT NULL,
    mint TEXT NOT NULL,
    symbol TEXT,
    chain TEXT NOT NULL,
    status TEXT NOT NULL,
    entry_price REAL NOT NULL,
    quantity REAL NOT NULL,
    notional_usdt REAL NOT NULL,
    entry_time TEXT NOT NULL,
    stop_price REAL NOT NULL,
    target_price REAL NOT NULL,
    target_reason TEXT,
    stop_pct REAL NOT NULL,
    current_price_usd REAL,
    current_value_usd REAL,
    unrealized_net_usdt REAL,
    estimated_exit_cost_usdt REAL,
    liquidity_usd REAL,
    entry_liquidity_usd REAL,
    entry_change_m5_pct REAL,
    trail_active INTEGER NOT NULL DEFAULT 0,
    trail_peak_price REAL,
    trail_stop_price REAL,
    last_data_at TEXT,
    data_stale INTEGER NOT NULL DEFAULT 0,
    entry_score REAL,
    entry_rationale TEXT,
    risk_approval TEXT,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_paper_positions_mint ON paper_positions(mint, status);
CREATE TABLE IF NOT EXISTS paper_trades (
    trade_id TEXT PRIMARY KEY,
    signal_id TEXT NOT NULL,
    mint TEXT NOT NULL,
    symbol TEXT,
    name TEXT,
    pair_address TEXT,
    chain TEXT NOT NULL,
    status TEXT NOT NULL,
    entry_price REAL,
    exit_price REAL,
    quantity REAL,
    position_size_usdt REAL NOT NULL,
    entry_time TEXT NOT NULL,
    exit_time TEXT,
    entry_fees_usdt REAL NOT NULL DEFAULT 0,
    exit_fees_usdt REAL NOT NULL DEFAULT 0,
    fees_usdt REAL NOT NULL DEFAULT 0,
    entry_slippage_usdt REAL NOT NULL DEFAULT 0,
    exit_slippage_usdt REAL NOT NULL DEFAULT 0,
    slippage_usdt REAL NOT NULL DEFAULT 0,
    gross_pnl_usdt REAL NOT NULL DEFAULT 0,
    net_pnl_usdt REAL NOT NULL DEFAULT 0,
    entry_score REAL,
    entry_trigger TEXT,
    risk_approval TEXT,
    stop_loss REAL,
    profit_target REAL,
    exit_type TEXT,
    exit_reason TEXT,
    duration_seconds INTEGER,
    payload TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_paper_trades_active_signal
    ON paper_trades(signal_id) WHERE status IN ('PENDING', 'OPEN', 'PARTIALLY_CLOSED');
CREATE INDEX IF NOT EXISTS idx_paper_trades_mint_status ON paper_trades(mint, status, exit_time);
CREATE TABLE IF NOT EXISTS engine_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    component TEXT NOT NULL,
    event TEXT NOT NULL,
    message TEXT NOT NULL,
    signal_id TEXT,
    trade_id TEXT,
    position_id TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_engine_events_ts ON engine_events(ts, component);
-- Stage 4 Commander workflow: one shared opportunity queue and one full
-- communication trail. These tables are in the same single database.
CREATE TABLE IF NOT EXISTS opportunities (
    opportunity_id TEXT PRIMARY KEY,
    cycle INTEGER NOT NULL,
    session_id TEXT NOT NULL,
    signal_id TEXT,
    mint TEXT NOT NULL,
    symbol TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_opportunities_cycle ON opportunities(cycle, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_opportunities_signal_cycle
    ON opportunities(cycle, signal_id) WHERE signal_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS workflow_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    opportunity_id TEXT,
    cycle INTEGER NOT NULL,
    session_id TEXT NOT NULL,
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL,
    message_type TEXT NOT NULL,
    status TEXT NOT NULL,
    ts TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workflow_messages_opportunity ON workflow_messages(opportunity_id, id);
CREATE INDEX IF NOT EXISTS idx_workflow_messages_cycle ON workflow_messages(cycle, id);
"""


class Storage:
    """Small, durable SQLite store with history and safe error handling."""

    def __init__(self, db_path: str, busy_timeout_seconds: float = 5.0):
        self.db_path = Path(db_path)
        self.busy_timeout_ms = int(busy_timeout_seconds * 1000)

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            conn.execute(
                "INSERT INTO meta(key,value,updated_at) VALUES(?,?,datetime('now')) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=datetime('now')",
                ("schema_version", "4"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO meta(key,value,updated_at) VALUES(?,?,datetime('now'))",
                ("mode", "PAPER"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO meta(key,value,updated_at) VALUES(?,?,datetime('now'))",
                ("live_trading", "LOCKED"),
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=self.busy_timeout_ms)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _retry(self, operation, *args, **kwargs):
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                return operation(*args, **kwargs)
            except sqlite3.Error as exc:
                last_error = exc
                time.sleep(0.1 * (attempt + 1))
        raise last_error if last_error else RuntimeError("storage operation failed")

    def next_cycle(self) -> int:
        def work() -> int:
            with self._connect() as conn:
                row = conn.execute("SELECT COALESCE(MAX(cycle),0)+1 AS n FROM cycles").fetchone()
                return int(row["n"])
        return self._retry(work)

    def set_state(self, key: str, value: Any) -> None:
        def work() -> None:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO meta(key,value,updated_at) VALUES(?,?,datetime('now')) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=datetime('now')",
                    (key, json.dumps(value, default=str)),
                )
        self._retry(work)

    def get_state(self, key: str, default: Any = None) -> Any:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return row["value"]

    def save_observation(self, observed_at: str, source: str, snapshot: Dict[str, Any]) -> None:
        def work() -> None:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO observations(observed_at,source,chain,mint,pair_address,payload) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        observed_at,
                        source,
                        snapshot.get("chain"),
                        snapshot.get("mint"),
                        snapshot.get("pair_address"),
                        json.dumps(snapshot, default=str),
                    ),
                )
        self._retry(work)

    def save_snapshot(self, cycle: int, snapshot: Dict[str, Any]) -> None:
        def work() -> None:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO snapshots(cycle,observed_at,chain,mint,pair_address,payload) VALUES(?,?,?,?,?,?)",
                    (
                        cycle,
                        snapshot.get("observed_at"),
                        snapshot.get("chain"),
                        snapshot.get("mint"),
                        snapshot.get("pair_address"),
                        json.dumps(snapshot, default=str),
                    ),
                )
        self._retry(work)

    def recent_snapshots(self, mint: str, limit: int = 12) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload FROM snapshots WHERE mint=? ORDER BY id DESC LIMIT ?",
                (mint, limit),
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def upsert_watchlist(self, items: List[Dict[str, Any]], now: str) -> None:
        def work() -> None:
            with self._connect() as conn:
                for rank, item in enumerate(items, start=1):
                    conn.execute(
                        "INSERT INTO watchlist(mint,pair_address,rank,status,added_at,last_seen_at,cooldown_until,payload) "
                        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(mint) DO UPDATE SET "
                        "pair_address=excluded.pair_address, rank=excluded.rank, status=excluded.status, "
                        "last_seen_at=excluded.last_seen_at, payload=excluded.payload",
                        (
                            item.get("mint"),
                            item.get("pair_address"),
                            rank,
                            item.get("status", "WATCH"),
                            item.get("added_at", now),
                            now,
                            item.get("cooldown_until"),
                            json.dumps(item, default=str),
                        ),
                    )
        self._retry(work)

    def watchlist(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload FROM watchlist ORDER BY rank ASC LIMIT ?", (limit,)
            ).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def active_signal(self, mint: str, cooldown_seconds: int, now: str) -> Optional[Signal]:
        from datetime import timedelta

        from .models import parse_iso, utcnow

        now_dt = parse_iso(now) or utcnow()
        cutoff = (now_dt - timedelta(seconds=cooldown_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
        active = ("DISCOVERED", "ANALYZING", "WATCH", "BUY CANDIDATE", "RISK APPROVED")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload FROM signals WHERE mint=? AND status IN (?,?,?,?,?) "
                "AND created_at>=? ORDER BY created_at DESC LIMIT 1",
                (mint, *active, cutoff),
            ).fetchone()
        return Signal.from_dict(json.loads(row["payload"])) if row else None

    def create_signal(self, signal: Signal) -> None:
        def work() -> None:
            with self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO signals(signal_id,mint,pair_address,chain,status,created_at,updated_at,"
                    "expires_at,qualified,payload) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        signal.signal_id,
                        signal.mint,
                        signal.pair_address,
                        signal.chain,
                        signal.status,
                        signal.created_at,
                        signal.updated_at,
                        signal.expires_at,
                        1 if signal.qualified_paper_signal else 0,
                        json.dumps(signal.to_dict(), default=str),
                    ),
                )
        self._retry(work)

    def update_signal(self, signal: Signal) -> None:
        signal.updated_at = signal.updated_at or signal.created_at
        self.create_signal(signal)

    def get_signal(self, signal_id: str) -> Optional[Signal]:
        with self._connect() as conn:
            row = conn.execute("SELECT payload FROM signals WHERE signal_id=?", (signal_id,)).fetchone()
        return Signal.from_dict(json.loads(row["payload"])) if row else None

    def save_decision(self, signal_id: str, stage: str, verdict: str, payload: Dict[str, Any], now: str) -> None:
        def work() -> None:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO decisions(signal_id,stage,verdict,created_at,payload) VALUES(?,?,?,?,?)",
                    (signal_id, stage, verdict, now, json.dumps(payload, default=str)),
                )
        self._retry(work)

    def expire_stale_signals(self, now: str) -> int:
        from .models import parse_iso, utcnow

        now_dt = parse_iso(now) or utcnow()
        active = ("DISCOVERED", "ANALYZING", "WATCH", "BUY CANDIDATE", "RISK APPROVED")
        expired = 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT signal_id,payload FROM signals WHERE status IN (?,?,?,?,?)",
                active,
            ).fetchall()
            for row in rows:
                signal = Signal.from_dict(json.loads(row["payload"]))
                expiry = parse_iso(signal.expires_at)
                if expiry and expiry <= now_dt:
                    signal.status = "EXPIRED"
                    signal.reason = "signal expired on stale data or elapsed TTL"
                    signal.updated_at = now
                    conn.execute(
                        "UPDATE signals SET status=?,updated_at=?,payload=? WHERE signal_id=?",
                        (
                            signal.status,
                            now,
                            json.dumps(signal.to_dict(), default=str),
                            signal.signal_id,
                        ),
                    )
                    expired += 1
        return expired

    def signal_counts(self) -> Dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT status,COUNT(*) AS n FROM signals GROUP BY status").fetchall()
        return {row["status"]: int(row["n"]) for row in rows}

    def save_source_status(self, cycle: int, statuses: List[Any]) -> None:
        def work() -> None:
            with self._connect() as conn:
                for status in statuses:
                    payload = status.to_dict() if hasattr(status, "to_dict") else dict(status)
                    conn.execute(
                        "INSERT INTO source_health(cycle,source,endpoint,ok,status_code,latency_ms,error,"
                        "record_count,observed_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (
                            cycle,
                            payload.get("source"),
                            payload.get("endpoint"),
                            1 if payload.get("ok") else 0,
                            payload.get("status_code"),
                            payload.get("latency_ms"),
                            payload.get("error"),
                            payload.get("record_count", 0),
                            payload.get("observed_at"),
                        ),
                    )
        self._retry(work)

    def save_cycle(self, report: Dict[str, Any]) -> None:
        def work() -> None:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO cycles(cycle,session_id,started_at,completed_at,duration_ms,summary) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(cycle) DO UPDATE SET "
                    "session_id=excluded.session_id,completed_at=excluded.completed_at,"
                    "duration_ms=excluded.duration_ms,summary=excluded.summary",
                    (
                        report["cycle"],
                        report["session_id"],
                        report["started_at"],
                        report["completed_at"],
                        report["duration_ms"],
                        json.dumps(report, default=str),
                    ),
                )
        self._retry(work)

    def log(self, level: str, message: str, context: Optional[Dict[str, Any]] = None) -> None:
        def work() -> None:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO logs(ts,level,message,context) VALUES(datetime('now'),?,?,?)",
                    (level, message, json.dumps(context or {}, default=str)),
                )
        self._retry(work)

    def recent_cycles(self, limit: int = 10) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT summary FROM cycles ORDER BY cycle DESC LIMIT ?", (limit,)
            ).fetchall()
        return [json.loads(row["summary"]) for row in rows]

    def latest_snapshot(self, mint: str) -> Optional[Dict[str, Any]]:
        """Most recent persisted market snapshot for a mint, or None."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload FROM snapshots WHERE mint=? ORDER BY id DESC LIMIT 1", (mint,)
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def qualified_unconsumed_signals(self, limit: int = 20) -> List[Signal]:
        """Risk-approved signals that have no entry attempt in the shared ledger."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT s.payload FROM signals s "
                "WHERE s.qualified=1 AND s.status='RISK APPROVED' "
                "AND NOT EXISTS (SELECT 1 FROM paper_trades t WHERE t.signal_id=s.signal_id) "
                "ORDER BY s.created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [Signal.from_dict(json.loads(row["payload"])) for row in rows]

    def decision_rows(self, signal_id: str) -> List[Dict[str, Any]]:
        """Shared handoff/decision trail for one signal."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT stage,verdict,created_at,payload FROM decisions "
                "WHERE signal_id=? ORDER BY id ASC",
                (signal_id,),
            ).fetchall()
        return [
            {
                "stage": row["stage"],
                "verdict": row["verdict"],
                "created_at": row["created_at"],
                "payload": json.loads(row["payload"]),
            }
            for row in rows
        ]

    # ------------------------------------------------------------------
    # Stage 4 Commander workflow: shared queue and communication history
    # ------------------------------------------------------------------
    def create_opportunity(self, opportunity: Dict[str, Any]) -> None:
        def work() -> None:
            with self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO opportunities(opportunity_id,cycle,session_id,signal_id,mint,symbol,"
                    "status,created_at,updated_at,payload) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        opportunity["opportunity_id"],
                        opportunity["cycle"],
                        opportunity["session_id"],
                        opportunity.get("signal_id"),
                        opportunity["mint"],
                        opportunity.get("symbol"),
                        opportunity["status"],
                        opportunity["created_at"],
                        opportunity.get("updated_at") or opportunity["created_at"],
                        json.dumps(opportunity.get("payload") or {}, default=str),
                    ),
                )
        self._retry(work)

    def update_opportunity(self, opportunity_id: str, updates: Dict[str, Any], now: str) -> None:
        def work() -> None:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT payload FROM opportunities WHERE opportunity_id=?", (opportunity_id,)
                ).fetchone()
                if not row:
                    return
                try:
                    payload = json.loads(row["payload"])
                except json.JSONDecodeError:
                    payload = {}
                for key, value in updates.items():
                    if key == "payload" and isinstance(value, dict):
                        payload.update(value)
                    elif key not in {"opportunity_id", "cycle", "session_id", "mint", "signal_id", "created_at"}:
                        payload[key] = value
                columns = [key for key in updates if key in {"status", "symbol", "updated_at"}]
                assignments = ",".join(f"{key}=?" for key in columns) or "updated_at=?"
                values = [updates.get(key, now) for key in columns] or [now]
                conn.execute(
                    f"UPDATE opportunities SET {assignments},payload=? WHERE opportunity_id=?",
                    (*values, json.dumps(payload, default=str), opportunity_id),
                )
        self._retry(work)

    def get_opportunity(self, opportunity_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM opportunities WHERE opportunity_id=?", (opportunity_id,)
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        try:
            item["payload"] = json.loads(item["payload"])
        except json.JSONDecodeError:
            item["payload"] = {}
        return item

    def opportunities(
        self, status: Optional[str] = None, cycle: Optional[int] = None, limit: int = 100
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if status is not None:
            clauses.append("status=?")
            params.append(status)
        if cycle is not None:
            clauses.append("cycle=?")
            params.append(cycle)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM opportunities{where} ORDER BY cycle ASC, created_at ASC LIMIT ?",
                (*params, limit),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["payload"] = json.loads(item["payload"])
            except json.JSONDecodeError:
                item["payload"] = {}
            result.append(item)
        return result

    def save_workflow_message(self, message: Dict[str, Any]) -> int:
        def work() -> int:
            with self._connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO workflow_messages(opportunity_id,cycle,session_id,sender,recipient,"
                    "message_type,status,ts,payload) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        message.get("opportunity_id"),
                        message["cycle"],
                        message["session_id"],
                        message["sender"],
                        message["recipient"],
                        message["message_type"],
                        message.get("status", "OK"),
                        message.get("ts") or message["payload"].get("timestamp"),
                        json.dumps(message["payload"], default=str),
                    ),
                )
                return int(cursor.lastrowid or 0)
        return self._retry(work)

    def workflow_messages(
        self, opportunity_id: Optional[str] = None, cycle: Optional[int] = None, limit: int = 200
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if opportunity_id is not None:
            clauses.append("opportunity_id=?")
            params.append(opportunity_id)
        if cycle is not None:
            clauses.append("cycle=?")
            params.append(cycle)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            # Take the newest N first, then restore chronological order for callers.
            # ASC LIMIT alone returned the oldest messages and left the dashboard
            # showing stale agents while newer cycles were already running.
            rows = conn.execute(
                f"SELECT * FROM (SELECT * FROM workflow_messages{where} ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                (*params, limit),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["payload"] = json.loads(item["payload"])
            except json.JSONDecodeError:
                item["payload"] = {}
            result.append(item)
        return result

    def workflow_summary(self) -> Dict[str, Any]:
        with self._connect() as conn:
            status_rows = conn.execute(
                "SELECT status,COUNT(*) AS n FROM opportunities GROUP BY status"
            ).fetchall()
            message_count = conn.execute("SELECT COUNT(*) AS n FROM workflow_messages").fetchone()["n"]
            last_messages = conn.execute(
                "SELECT sender,recipient,message_type,status,ts FROM workflow_messages "
                "ORDER BY id DESC LIMIT 10"
            ).fetchall()
        return {
            "opportunities_by_status": {row["status"]: int(row["n"]) for row in status_rows},
            "message_count": int(message_count),
            "recent_messages": [dict(row) for row in reversed(last_messages)],
        }
