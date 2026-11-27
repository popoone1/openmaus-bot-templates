from __future__ import annotations

import json
import math
import random
import sqlite3
import threading
import time
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import LIVE_TRADING, MODE
from .config import Config
from .models import Signal, iso, new_id, parse_iso, utcnow
from .screen import estimate_slippage_pct
from .storage import Storage

TRADE_COLUMNS = (
    "trade_id", "signal_id", "mint", "symbol", "name", "pair_address", "chain",
    "status", "entry_price", "exit_price", "quantity", "position_size_usdt",
    "entry_time", "exit_time", "entry_fees_usdt", "exit_fees_usdt", "fees_usdt",
    "entry_slippage_usdt", "exit_slippage_usdt", "slippage_usdt", "gross_pnl_usdt",
    "net_pnl_usdt", "entry_score", "entry_trigger", "risk_approval", "stop_loss",
    "profit_target", "exit_type", "exit_reason", "duration_seconds", "payload",
)

POSITION_COLUMNS = (
    "position_id", "trade_id", "signal_id", "mint", "symbol", "chain", "status",
    "entry_price", "quantity", "notional_usdt", "entry_time", "stop_price",
    "target_price", "target_reason", "stop_pct", "current_price_usd",
    "current_value_usd", "unrealized_net_usdt", "estimated_exit_cost_usdt",
    "liquidity_usd", "entry_liquidity_usd", "entry_change_m5_pct", "trail_active",
    "trail_peak_price", "trail_stop_price", "last_data_at", "data_stale",
    "entry_score", "entry_rationale", "risk_approval", "payload", "updated_at",
)


class PaperEngineError(RuntimeError):
    """Raised only for shared-engine invariant failures."""


def _num(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if value is None or value == "":
            return default
        number = float(value)
        if not math.isfinite(number):
            return default
        return number
    except (TypeError, ValueError):
        return default


def _signal_dict(signal: Any) -> Dict[str, Any]:
    if isinstance(signal, Signal):
        return signal.to_dict()
    if isinstance(signal, dict):
        return dict(signal)
    if hasattr(signal, "to_dict"):
        return dict(signal.to_dict())
    raise TypeError("signal must be a Signal or dict")


def _json(value: Any) -> str:
    return json.dumps(value, default=str, sort_keys=True)


class PaperEngine:
    """One shared, transaction-safe PAPER execution engine.

    Every portfolio-changing action goes through this class and the single
    SQLite database. There is no wallet, signing, transaction submission or
    live-order path anywhere in this module.
    """

    def __init__(self, config: Config, storage: Optional[Storage] = None):
        if MODE != "PAPER" or LIVE_TRADING != "LOCKED":
            raise PaperEngineError("PaperEngine requires PAPER mode and LIVE_TRADING=LOCKED")
        self.config = config
        self.storage = storage or Storage(config.db_path)
        self._lock = threading.RLock()
        self._emergency_closing = False
        self.storage.initialize()
        self.get_account_state()

    # ------------------------------------------------------------------
    # Transaction and state helpers
    # ------------------------------------------------------------------
    def _run_tx(self, fn: Callable[[sqlite3.Connection], Any], recompute: bool = True) -> Any:
        last_error: Optional[Exception] = None
        for attempt in range(4):
            try:
                with self._lock:
                    with self.storage._connect() as conn:
                        conn.execute("BEGIN IMMEDIATE")
                        result = fn(conn)
                        if recompute:
                            self._recompute_account(conn)
                        return result
            except sqlite3.OperationalError as exc:
                message = str(exc).lower()
                if "locked" not in message and "busy" not in message:
                    raise
                last_error = exc
                time.sleep(0.05 * (attempt + 1))
        raise PaperEngineError(f"shared database remained busy: {last_error}")

    def _event(
        self,
        conn: sqlite3.Connection,
        level: str,
        component: str,
        event: str,
        message: str,
        context: Optional[Dict[str, Any]] = None,
        signal_id: Optional[str] = None,
        trade_id: Optional[str] = None,
        position_id: Optional[str] = None,
    ) -> None:
        ts = iso(utcnow())
        payload = _json(context or {})
        conn.execute(
            "INSERT INTO logs(ts,level,message,context) VALUES(?,?,?,?)",
            (ts, level, f"[{component}] {message}", payload),
        )
        conn.execute(
            "INSERT INTO engine_events(ts,level,component,event,message,signal_id,trade_id,position_id,payload) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (ts, level, component, event, message, signal_id, trade_id, position_id, payload),
        )

    def _recompute_account(self, conn: sqlite3.Connection) -> Dict[str, Any]:
        now_dt = utcnow()
        today = now_dt.strftime("%Y-%m-%d")
        row = conn.execute("SELECT * FROM paper_account WHERE id=1").fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO paper_account(id,day,initial_capital_usdt,equity_usdt,available_balance_usdt,"
                "reserved_capital_usdt,deployed_capital_usdt,unrealized_pnl_usdt,realized_pnl_usdt,"
                "realized_daily_usdt,fees_usdt,fees_daily_usdt,slippage_usdt,open_position_count,"
                "closed_position_count,operational_halt,emergency_shutdown,updated_at) "
                "VALUES(1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    today, self.config.virtual_capital_usdt, self.config.virtual_capital_usdt,
                    self.config.virtual_capital_usdt, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
                    0.0, 0, 0, 0, 0, iso(now_dt),
                ),
            )
            row = conn.execute("SELECT * FROM paper_account WHERE id=1").fetchone()

        if row["day"] != today:
            conn.execute(
                "UPDATE paper_account SET day=?,realized_daily_usdt=0,fees_daily_usdt=0,"
                "operational_halt=0,emergency_shutdown=0,shutdown_reason=NULL,shutdown_at=NULL WHERE id=1",
                (today,),
            )
            self._event(conn, "INFO", "Commander", "NEW_TRADING_DAY", "daily counters reset on new UTC day", {"day": today})
            row = conn.execute("SELECT * FROM paper_account WHERE id=1").fetchone()

        trades = conn.execute(
            "SELECT status,position_size_usdt,net_pnl_usdt,fees_usdt,slippage_usdt,exit_time "
            "FROM paper_trades"
        ).fetchall()
        closed = [t for t in trades if t["status"] == "CLOSED"]
        realized = sum(_num(t["net_pnl_usdt"], 0.0) or 0.0 for t in closed)
        fees = sum(_num(t["fees_usdt"], 0.0) or 0.0 for t in trades)
        slippage = sum(_num(t["slippage_usdt"], 0.0) or 0.0 for t in trades)
        realized_daily = sum(
            _num(t["net_pnl_usdt"], 0.0) or 0.0
            for t in closed
            if t["exit_time"] and str(t["exit_time"])[:10] == today
        )
        fees_daily = sum(
            _num(t["fees_usdt"], 0.0) or 0.0
            for t in trades
            if t["exit_time"] and str(t["exit_time"])[:10] == today
        )
        pending = [t for t in trades if t["status"] == "PENDING"]
        reserved = sum(_num(t["position_size_usdt"], 0.0) or 0.0 for t in pending)

        positions = conn.execute(
            "SELECT notional_usdt,unrealized_net_usdt FROM paper_positions WHERE status='OPEN'"
        ).fetchall()
        deployed = sum(_num(p["notional_usdt"], 0.0) or 0.0 for p in positions)
        unrealized = sum(_num(p["unrealized_net_usdt"], 0.0) or 0.0 for p in positions)
        initial = _num(row["initial_capital_usdt"], self.config.virtual_capital_usdt) or 0.0
        available = initial + realized - deployed - reserved
        equity = initial + realized + unrealized
        daily_pnl = realized_daily + unrealized

        operational = daily_pnl <= -abs(self.config.operational_daily_loss_usdt)
        hard = daily_pnl <= -abs(self.config.hard_daily_loss_usdt)
        shutdown_reason = row["shutdown_reason"]
        shutdown_at = row["shutdown_at"]
        if hard and not row["emergency_shutdown"]:
            shutdown_reason = "hard daily loss limit reached"
            shutdown_at = iso(now_dt)
            key = f"hard_shutdown_event_{today}"
            if conn.execute("SELECT 1 FROM meta WHERE key=?", (key,)).fetchone() is None:
                conn.execute(
                    "INSERT OR IGNORE INTO meta(key,value,updated_at) VALUES(?,?,datetime('now'))",
                    (key, "recorded"),
                )
                self._event(
                    conn, "ALERT", "RiskManager", "HARD_DAILY_LOSS",
                    "hard daily loss limit reached; emergency shutdown and agent notification",
                    {"daily_pnl_usdt": round(daily_pnl, 4), "hard_limit_usdt": self.config.hard_daily_loss_usdt},
                )
        elif operational and not hard and not row["operational_halt"]:
            key = f"operational_halt_event_{today}"
            if conn.execute("SELECT 1 FROM meta WHERE key=?", (key,)).fetchone() is None:
                conn.execute(
                    "INSERT OR IGNORE INTO meta(key,value,updated_at) VALUES(?,?,datetime('now'))",
                    (key, "recorded"),
                )
                self._event(
                    conn, "ALERT", "RiskManager", "OPERATIONAL_DAILY_LOSS",
                    "operational daily loss limit reached; new entries halted and agents notified",
                    {"daily_pnl_usdt": round(daily_pnl, 4), "limit_usdt": self.config.operational_daily_loss_usdt},
                )

        conn.execute(
            "UPDATE paper_account SET equity_usdt=?,available_balance_usdt=?,reserved_capital_usdt=?,"
            "deployed_capital_usdt=?,unrealized_pnl_usdt=?,realized_pnl_usdt=?,realized_daily_usdt=?,"
            "fees_usdt=?,fees_daily_usdt=?,slippage_usdt=?,open_position_count=?,closed_position_count=?,"
            "operational_halt=?,emergency_shutdown=?,shutdown_reason=?,shutdown_at=?,updated_at=? WHERE id=1",
            (
                round(equity, 6), round(available, 6), round(reserved, 6), round(deployed, 6),
                round(unrealized, 6), round(realized, 6), round(realized_daily, 6), round(fees, 6),
                round(fees_daily, 6), round(slippage, 6), len(positions), len(closed),
                1 if operational else 0, 1 if hard else 0,
                shutdown_reason if hard else (None if not operational else "operational daily loss limit"),
                shutdown_at if hard else None, iso(now_dt),
            ),
        )
        fresh = conn.execute("SELECT * FROM paper_account WHERE id=1").fetchone()
        return {
            "mode": MODE,
            "live_trading": LIVE_TRADING,
            "day": today,
            "initial_capital_usdt": round(initial, 6),
            "equity_usdt": round(_num(fresh["equity_usdt"], 0.0) or 0.0, 6),
            "available_balance_usdt": round(_num(fresh["available_balance_usdt"], 0.0) or 0.0, 6),
            "reserved_capital_usdt": round(_num(fresh["reserved_capital_usdt"], 0.0) or 0.0, 6),
            "deployed_capital_usdt": round(_num(fresh["deployed_capital_usdt"], 0.0) or 0.0, 6),
            "unrealized_pnl_usdt": round(_num(fresh["unrealized_pnl_usdt"], 0.0) or 0.0, 6),
            "realized_pnl_usdt": round(_num(fresh["realized_pnl_usdt"], 0.0) or 0.0, 6),
            "daily_pnl_usdt": round(daily_pnl, 6),
            "realized_daily_usdt": round(realized_daily, 6),
            "fees_usdt": round(fees, 6),
            "fees_daily_usdt": round(fees_daily, 6),
            "slippage_usdt": round(slippage, 6),
            "open_position_count": int(fresh["open_position_count"]),
            "pending_entry_count": len(pending),
            "closed_position_count": int(fresh["closed_position_count"]),
            "operational_halt": bool(fresh["operational_halt"]),
            "emergency_shutdown": bool(fresh["emergency_shutdown"]),
            "shutdown_reason": fresh["shutdown_reason"],
            "updated_at": fresh["updated_at"],
        }

    def _insert_trade(self, conn: sqlite3.Connection, trade: Dict[str, Any]) -> None:
        payload = dict(trade)
        payload.setdefault("mode", MODE)
        payload.setdefault("live_trading", LIVE_TRADING)
        numeric_defaults = {
            "entry_fees_usdt", "exit_fees_usdt", "fees_usdt", "entry_slippage_usdt",
            "exit_slippage_usdt", "slippage_usdt", "gross_pnl_usdt", "net_pnl_usdt",
            "position_size_usdt",
        }
        values = []
        for column in TRADE_COLUMNS:
            value = trade.get(column)
            if value is None and column in numeric_defaults:
                value = 0.0
            if column == "payload":
                value = _json(payload)
            if column in {"risk_approval"} and isinstance(value, (dict, list)):
                value = _json(value)
            values.append(value)
        columns = ",".join(TRADE_COLUMNS)
        marks = ",".join("?" for _ in TRADE_COLUMNS)
        conn.execute(f"INSERT INTO paper_trades({columns}) VALUES({marks})", values)

    def _merge_payload(self, conn: sqlite3.Connection, table: str, id_column: str, row_id: str, updates: Dict[str, Any]) -> None:
        row = conn.execute(
            f"SELECT payload FROM {table} WHERE {id_column}=?", (row_id,)
        ).fetchone()
        if not row:
            return
        try:
            payload = json.loads(row["payload"])
        except json.JSONDecodeError:
            payload = {}
        payload.update(updates)
        conn.execute(
            f"UPDATE {table} SET payload=? WHERE {id_column}=?", (_json(payload), row_id)
        )

    # ------------------------------------------------------------------
    # Public read interfaces
    # ------------------------------------------------------------------
    def get_account_state(self) -> Dict[str, Any]:
        return self._run_tx(lambda conn: self._recompute_account(conn), recompute=False)

    def get_available_capital(self) -> float:
        return float(self.get_account_state()["available_balance_usdt"])

    def get_open_positions(self) -> List[Dict[str, Any]]:
        with self.storage._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM paper_positions WHERE status='OPEN' ORDER BY entry_time ASC"
            ).fetchall()
        positions = []
        for row in rows:
            item = dict(row)
            try:
                item["payload"] = json.loads(item["payload"])
            except json.JSONDecodeError:
                item["payload"] = {}
            positions.append(item)
        return positions

    def get_exposure(self) -> Dict[str, Any]:
        state = self.get_account_state()
        return {
            "open_position_count": state["open_position_count"],
            "pending_entry_count": state.get("pending_entry_count", 0),
            "deployed_capital_usdt": state["deployed_capital_usdt"],
            "reserved_capital_usdt": state["reserved_capital_usdt"],
            "available_balance_usdt": state["available_balance_usdt"],
            "max_open_positions": self.config.max_open_positions,
            "max_deployed_usdt": self.config.max_deployed_usdt,
            "open_mints": [p["mint"] for p in self.get_open_positions()],
        }

    def get_daily_risk_status(self) -> Dict[str, Any]:
        state = self.get_account_state()
        return {
            "day": state["day"],
            "daily_pnl_usdt": state["daily_pnl_usdt"],
            "operational_limit_usdt": self.config.operational_daily_loss_usdt,
            "hard_limit_usdt": self.config.hard_daily_loss_usdt,
            "operational_halt": state["operational_halt"],
            "emergency_shutdown": state["emergency_shutdown"],
            "shutdown_reason": state["shutdown_reason"],
        }

    def get_trade_history(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self.storage._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM paper_trades ORDER BY entry_time DESC, trade_id DESC LIMIT ?", (limit,)
            ).fetchall()
        trades = []
        for row in rows:
            item = dict(row)
            try:
                item["payload"] = json.loads(item["payload"])
            except json.JSONDecodeError:
                item["payload"] = {}
            trades.append(item)
        return trades

    def get_engine_events(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self.storage._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM engine_events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def get_system_health(self) -> Dict[str, Any]:
        state = self.get_account_state()
        stale = sum(1 for p in self.get_open_positions() if p.get("data_stale"))
        with self.storage._connect() as conn:
            errors = conn.execute(
                "SELECT COUNT(*) AS n FROM logs WHERE level IN ('ERROR','ALERT')"
            ).fetchone()["n"]
        return {
            "database": str(self.storage.db_path),
            "mode": MODE,
            "live_trading": LIVE_TRADING,
            "paper_lock": MODE == "PAPER" and LIVE_TRADING == "LOCKED",
            "open_positions": state["open_position_count"],
            "stale_positions": stale,
            "recent_errors_or_alerts": int(errors),
            "emergency_shutdown": state["emergency_shutdown"],
        }

    def get_analytics(self) -> Dict[str, Any]:
        from .analytics import performance_analytics

        return performance_analytics(self.storage, self.get_account_state())

    # ------------------------------------------------------------------
    # Execution simulation and validation
    # ------------------------------------------------------------------
    @staticmethod
    def _reference_execution(reference: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Normalize top-level Jupiter reference data and nested handoff data."""
        reference = reference or {}
        execution = dict(reference.get("execution") or {})
        normalized = dict(execution)
        for key in (
            "available", "sell_route_verified", "buy_price_impact_pct",
            "sell_price_impact_pct", "buy_route_hops", "sell_route_hops", "reason",
        ):
            if key in reference and reference.get(key) is not None:
                normalized[key] = reference.get(key)
        return normalized

    def _slippage_pct(self, snapshot: Dict[str, Any], reference: Optional[Dict[str, Any]], side: str) -> float:
        liquidity = _num(snapshot.get("liquidity_usd"))
        model = estimate_slippage_pct(self.config, liquidity)
        modeled = (model if model is not None else 0.25) * self.config.slippage_model_multiplier
        execution = self._reference_execution(reference)
        key = "buy_price_impact_pct" if side == "buy" else "sell_price_impact_pct"
        quoted = _num(execution.get(key))
        quote_pct = abs(quoted) if quoted is not None else None
        return round(max(0.25, modeled, quote_pct or 0.0), 6)

    def _simulate_fill(self, snapshot: Dict[str, Any], reference: Optional[Dict[str, Any]], side: str) -> Dict[str, Any]:
        observed = _num(snapshot.get("price_usd"))
        if observed is None or observed <= 0:
            return {"ok": False, "reason": "observed price unavailable"}
        slippage_pct = self._slippage_pct(snapshot, reference, side)
        fill_price = observed * (1 + slippage_pct / 100.0) if side == "buy" else observed * (1 - slippage_pct / 100.0)
        if random.random() < self.config.simulated_fill_failure_rate:
            return {
                "ok": False,
                "reason": "simulated route failure / no fill",
                "slippage_pct": slippage_pct,
                "latency_ms": self.config.simulated_latency_ms,
            }
        fraction = 1.0
        if self.config.simulated_partial_fill_rate > 0 and random.random() < self.config.simulated_partial_fill_rate:
            fraction = max(0.01, min(1.0, self.config.simulated_partial_fill_fraction))
        latency = self.config.simulated_latency_ms + int(random.random() * 100)
        return {
            "ok": True,
            "observed_price": observed,
            "fill_price": fill_price,
            "slippage_pct": slippage_pct,
            "partial_fill": fraction < 1.0,
            "fill_fraction": fraction,
            "latency_ms": latency,
            "basis": "jupiter_quoted_impact_when_available_else_conservative_model",
        }

    def _choose_target(self, signal: Dict[str, Any], slippage_pct: float) -> Tuple[float, str]:
        snapshot = signal.get("snapshot") or {}
        analyst = signal.get("analyst") or {}
        risk = signal.get("risk") or {}
        change = abs(_num(snapshot.get("change_m5_pct"), 0.0) or 0.0)
        score = _num(signal.get("score") or analyst.get("score"), 0.0) or 0.0
        liquidity = _num(snapshot.get("liquidity_usd"), 0.0) or 0.0
        if change >= self.config.profit_strong_m5_threshold_pct and score >= 75:
            target = self.config.profit_strong_pct
            reason = "STRONG_MOMENTUM_TRAIL"
        elif liquidity and liquidity < 100_000:
            target = self.config.profit_quick_pct
            reason = "THIN_LIQUIDITY_QUICK_EXIT"
        elif score >= 80:
            target = self.config.profit_standard_pct
            reason = "HIGH_SCORE_STANDARD_QUICK"
        else:
            target = self.config.profit_standard_pct
            reason = "STANDARD_QUICK_TARGET"
        risk_target = _num(risk.get("target_pct"))
        if risk_target is not None:
            target = max(target, risk_target)
        # The target must clear both simulated fills plus fees, not just one
        # side, otherwise a "win" can still be a net loss.
        round_trip_cost = 2.0 * (slippage_pct / 100.0) + 2.0 * (self.config.fee_bps / 10_000.0)
        target = max(target, round_trip_cost + 0.005)
        return round(min(target, 0.08), 6), reason

    def validate_trade(self, signal: Any, reference: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = _signal_dict(signal)
        return self._run_tx(
            lambda conn: self._validate_trade_conn(conn, payload, reference),
            recompute=False,
        )

    def _validate_trade_conn(
        self, conn: sqlite3.Connection, payload: Dict[str, Any], reference: Optional[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Validate inside the same transaction that reserves capital."""
        reasons: List[str] = []
        state = self._recompute_account(conn)
        if state["emergency_shutdown"]:
            reasons.append("hard daily loss emergency shutdown active")
        elif state["operational_halt"]:
            reasons.append("operational daily loss limit active; no new entries")

        if payload.get("status") != "RISK APPROVED" or not payload.get("qualified_paper_signal"):
            reasons.append("signal is not a qualified RISK APPROVED paper signal")
        risk = payload.get("risk") or {}
        if risk.get("verdict") != "APPROVE" or not risk.get("veto_final"):
            reasons.append("Risk Manager approval missing or veto not final")

        expires = parse_iso(payload.get("expires_at"))
        if expires is None or expires <= utcnow():
            reasons.append("signal expired; stale signals are not executed")
        snapshot = payload.get("snapshot") or {}
        observed = parse_iso(snapshot.get("observed_at"))
        if observed is None:
            reasons.append("market observation time unavailable")
        else:
            age = int((utcnow() - observed).total_seconds())
            if age < -5 or age > self.config.max_data_age_seconds:
                reasons.append(f"market data stale or future-dated ({age}s)")
        if snapshot.get("chain") != self.config.chain:
            reasons.append("token is not Solana")
        price = _num(snapshot.get("price_usd"))
        liquidity = _num(snapshot.get("liquidity_usd"))
        if price is None or price <= 0:
            reasons.append("observed price unavailable")
        if liquidity is None or liquidity < self.config.min_liquidity_usd:
            reasons.append("liquidity below minimum")

        execution = self._reference_execution(reference)
        if not reference or not execution.get("available") or not execution.get("sell_route_verified"):
            reasons.append("fresh Jupiter buy/sell route reference unavailable at entry")
        controls = (reference or {}).get("controls")
        if controls is not None and (not controls.get("available") or controls.get("flags")):
            reasons.append("mint controls unresolved or unsafe on final check")

        open_mint = conn.execute(
            "SELECT 1 FROM paper_positions WHERE mint=? AND status='OPEN' LIMIT 1",
            (payload.get("mint"),),
        ).fetchone()
        pending_mint = conn.execute(
            "SELECT 1 FROM paper_trades WHERE mint=? AND status='PENDING' LIMIT 1",
            (payload.get("mint"),),
        ).fetchone()
        consumed = conn.execute(
            "SELECT 1 FROM paper_trades WHERE signal_id=? LIMIT 1",
            (payload.get("signal_id"),),
        ).fetchone()
        last_exit = conn.execute(
            "SELECT exit_time FROM paper_trades WHERE mint=? AND status='CLOSED' "
            "ORDER BY exit_time DESC LIMIT 1",
            (payload.get("mint"),),
        ).fetchone()
        if open_mint or pending_mint:
            reasons.append("duplicate exposure to an open or pending token")
        if consumed:
            reasons.append("signal already consumed by the shared ledger")
        if last_exit and last_exit["exit_time"]:
            exited = parse_iso(last_exit["exit_time"])
            if exited and (utcnow() - exited).total_seconds() < self.config.reentry_cooldown_seconds:
                reasons.append("re-entry cooldown active")

        size = min(
            self.config.standard_position_usdt,
            _num(risk.get("size_usdt"), self.config.standard_position_usdt) or self.config.standard_position_usdt,
        )
        stop_pct = _num(risk.get("stop_pct"), 0.04) or 0.04
        if stop_pct <= 0 or stop_pct > 0.25:
            reasons.append("risk-approved stop is outside safe bounds")
        max_risk = min(
            self.config.max_risk_per_trade_usdt,
            _num(risk.get("max_risk_usdt"), self.config.max_risk_per_trade_usdt) or self.config.max_risk_per_trade_usdt,
        )
        size = min(size, max_risk / stop_pct)
        if size > 0:
            remaining_deployed = (
                self.config.max_deployed_usdt
                - state["deployed_capital_usdt"]
                - state["reserved_capital_usdt"]
            )
            remaining_available = state["available_balance_usdt"]
            size = min(size, remaining_deployed, remaining_available)
        committed_positions = state["open_position_count"] + state.get("pending_entry_count", 0)
        if committed_positions >= self.config.max_open_positions:
            reasons.append("maximum simultaneous positions reached")
        if size < 1.0:
            reasons.append("no safe capital capacity for a minimum 1 USDT paper position")

        slippage_pct = self._slippage_pct(snapshot, reference, "buy")
        if slippage_pct > self.config.max_price_impact_pct:
            reasons.append(f"modeled/quoted execution cost too high ({slippage_pct}%)")

        return {
            "ok": not reasons,
            "reasons": reasons,
            "size_usdt": round(max(0.0, size), 4),
            "stop_pct": round(stop_pct, 6),
            "max_risk_usdt": round(min(max_risk, size * stop_pct), 6),
            "slippage_pct": slippage_pct,
            "account_state": state,
        }

    # ------------------------------------------------------------------
    # Controlled portfolio-changing interfaces
    # ------------------------------------------------------------------
    def open_position(self, signal: Any, reference: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = _signal_dict(signal)
        validation = self.validate_trade(payload, reference)
        now = iso(utcnow())
        signal_id = payload.get("signal_id") or new_id("sig")
        base_trade = {
            "trade_id": new_id("trade"),
            "signal_id": signal_id,
            "mint": payload.get("mint"),
            "symbol": payload.get("symbol"),
            "name": (payload.get("snapshot") or {}).get("name"),
            "pair_address": payload.get("pair_address"),
            "chain": payload.get("chain", self.config.chain),
            "entry_time": now,
            "entry_score": payload.get("score") or (payload.get("analyst") or {}).get("score"),
            "entry_trigger": (payload.get("analyst") or {}).get("setup"),
            "risk_approval": payload.get("risk") or {},
            "position_size_usdt": validation["size_usdt"],
            "payload": {
                "validation": validation,
                "signal": payload,
                "reference": reference or {},
                "entry_source": "RISK APPROVED -> Trader -> shared PaperEngine",
            },
        }

        if not validation["ok"]:
            trade = dict(base_trade)
            trade.update(
                {
                    "status": "REJECTED",
                    "exit_time": now,
                    "exit_type": "VALIDATION_REJECT",
                    "exit_reason": "; ".join(validation["reasons"]),
                    "duration_seconds": 0,
                }
            )
            trade["payload"] = {**base_trade["payload"], "reasons": validation["reasons"]}

            def reject(conn: sqlite3.Connection) -> Dict[str, Any]:
                self._insert_trade(conn, trade)
                self._event(
                    conn, "WARN", "Trader", "ENTRY_REJECTED",
                    "approved signal rejected by final shared-engine validation",
                    {"signal_id": signal_id, "mint": trade["mint"], "reasons": validation["reasons"]},
                    signal_id=signal_id,
                    trade_id=trade["trade_id"],
                )
                return {"ok": False, "reasons": validation["reasons"], "trade": trade}

            return self._run_tx(reject)

        def reserve(conn: sqlite3.Connection) -> Dict[str, Any]:
            # Revalidate inside the same IMMEDIATE transaction that reserves
            # capital. This makes position-count, exposure, duplicate-signal and
            # daily-loss limits race-safe across engine instances.
            final = self._validate_trade_conn(conn, payload, reference)
            if not final["ok"]:
                trade = dict(base_trade)
                trade.update(
                    {
                        "status": "REJECTED",
                        "position_size_usdt": final["size_usdt"],
                        "exit_time": now,
                        "exit_type": "VALIDATION_REJECT",
                        "exit_reason": "; ".join(final["reasons"]),
                        "duration_seconds": 0,
                    }
                )
                trade["payload"] = {**base_trade["payload"], "validation": final, "reasons": final["reasons"]}
                self._insert_trade(conn, trade)
                self._event(
                    conn, "WARN", "Trader", "ENTRY_REJECTED",
                    "signal lost final shared-engine validation before capital reservation",
                    {"signal_id": signal_id, "mint": trade["mint"], "reasons": final["reasons"]},
                    signal_id=signal_id,
                    trade_id=trade["trade_id"],
                )
                return {"ok": False, "reasons": final["reasons"], "trade": trade}

            pending = dict(base_trade)
            pending["position_size_usdt"] = final["size_usdt"]
            pending["payload"] = {**base_trade["payload"], "validation": final}
            pending.update(
                {"status": "PENDING", "exit_type": None, "exit_reason": "capital reserved for simulated fill"}
            )
            self._insert_trade(conn, pending)
            self._event(
                conn, "INFO", "PaperEngine", "CAPITAL_RESERVED",
                f"reserved {final['size_usdt']} USDT for simulated entry",
                {"signal_id": signal_id, "mint": pending["mint"], "notional_usdt": final["size_usdt"]},
                signal_id=signal_id,
                trade_id=pending["trade_id"],
            )
            return {"ok": True, "validation": final, "pending": pending, "trade_id": pending["trade_id"]}

        reservation = self._run_tx(reserve)
        if not reservation["ok"]:
            return reservation
        validation = reservation["validation"]
        notional = validation["size_usdt"]
        pending = reservation["pending"]

        simulation = self._simulate_fill(payload.get("snapshot") or {}, reference, "buy")
        if not simulation["ok"]:
            def failed(conn: sqlite3.Connection) -> Dict[str, Any]:
                conn.execute(
                    "UPDATE paper_trades SET status='FAILED',exit_time=?,exit_type='FAILED_FILL',exit_reason=?,payload=? "
                    "WHERE trade_id=?",
                    (
                        iso(utcnow()), simulation["reason"],
                        _json({**pending["payload"], "simulation": simulation}), pending["trade_id"],
                    ),
                )
                self._event(
                    conn, "WARN", "PaperEngine", "FAILED_FILL",
                    "simulated entry failed; reserved capital released",
                    {"signal_id": signal_id, "reason": simulation["reason"]},
                    signal_id=signal_id,
                    trade_id=pending["trade_id"],
                )
                return {
                    "ok": False,
                    "reasons": [simulation["reason"]],
                    "trade_id": pending["trade_id"],
                    "simulation": simulation,
                }

            return self._run_tx(failed)

        filled_notional = round(notional * simulation["fill_fraction"], 4)
        if filled_notional < 1.0:
            def tiny(conn: sqlite3.Connection) -> Dict[str, Any]:
                conn.execute(
                    "UPDATE paper_trades SET status='FAILED',exit_time=?,exit_type='FAILED_FILL',"
                    "exit_reason='partial fill below 1 USDT minimum',payload=? WHERE trade_id=?",
                    (iso(utcnow()), _json({**pending["payload"], "simulation": simulation}), pending["trade_id"]),
                )
                return {"ok": False, "reasons": ["partial fill below 1 USDT minimum"], "trade_id": pending["trade_id"]}

            return self._run_tx(tiny)

        entry_price = round(float(simulation["fill_price"]), 10)
        fee_rate = self.config.fee_bps / 10_000.0
        entry_fee = filled_notional * fee_rate
        quantity = (filled_notional - entry_fee) / entry_price
        observed_price = float(simulation["observed_price"])
        entry_slippage = max(0.0, filled_notional - quantity * observed_price - entry_fee)
        stop_pct = validation["stop_pct"]
        target_pct, target_reason = self._choose_target(payload, simulation["slippage_pct"])
        stop_price = round(entry_price * (1 - stop_pct), 10)
        target_price = round(entry_price * (1 + target_pct), 10)
        position_id = new_id("pos")
        snapshot = payload.get("snapshot") or {}
        analyst = payload.get("analyst") or {}

        position = {
            "position_id": position_id,
            "trade_id": pending["trade_id"],
            "signal_id": signal_id,
            "mint": payload.get("mint"),
            "symbol": payload.get("symbol"),
            "chain": payload.get("chain", self.config.chain),
            "status": "OPEN",
            "entry_price": entry_price,
            "quantity": quantity,
            "notional_usdt": filled_notional,
            "entry_time": now,
            "stop_price": stop_price,
            "target_price": target_price,
            "target_reason": target_reason,
            "stop_pct": stop_pct,
            "current_price_usd": entry_price,
            "current_value_usd": quantity * entry_price,
            "unrealized_net_usdt": -entry_fee - entry_slippage,
            "estimated_exit_cost_usdt": entry_fee + entry_slippage,
            "liquidity_usd": _num(snapshot.get("liquidity_usd")),
            "entry_liquidity_usd": _num(snapshot.get("liquidity_usd")),
            "entry_change_m5_pct": _num(snapshot.get("change_m5_pct")),
            "trail_active": 0,
            "trail_peak_price": entry_price,
            "trail_stop_price": None,
            "last_data_at": snapshot.get("observed_at"),
            "data_stale": 0,
            "entry_score": payload.get("score") or analyst.get("score"),
            "entry_rationale": "; ".join((analyst.get("rationale") or [])[:6]),
            "risk_approval": payload.get("risk") or {},
            "updated_at": now,
            "payload": {
                "entry_fee_usdt": entry_fee,
                "entry_slippage_usdt": entry_slippage,
                "simulation": simulation,
                "target_pct": target_pct,
                "target_reason": target_reason,
                "validation": validation,
            },
        }

        def commit_entry(conn: sqlite3.Connection) -> Dict[str, Any]:
            conn.execute(
                "UPDATE paper_trades SET status='OPEN',entry_price=?,quantity=?,position_size_usdt=?,"
                "entry_fees_usdt=?,entry_slippage_usdt=?,fees_usdt=?,slippage_usdt=?,stop_loss=?,profit_target=?,"
                "payload=? WHERE trade_id=?",
                (
                    entry_price, quantity, filled_notional, entry_fee, entry_slippage, entry_fee,
                    entry_slippage, stop_price, target_price,
                    _json({**pending["payload"], "position": position, "simulation": simulation}),
                    pending["trade_id"],
                ),
            )
            values = []
            for column in POSITION_COLUMNS:
                value = position.get(column)
                if column == "payload":
                    value = _json(value)
                if column == "risk_approval" and isinstance(value, (dict, list)):
                    value = _json(value)
                values.append(value)
            columns = ",".join(POSITION_COLUMNS)
            marks = ",".join("?" for _ in POSITION_COLUMNS)
            conn.execute(f"INSERT INTO paper_positions({columns}) VALUES({marks})", values)
            self._event(
                conn, "INFO", "Trader", "PAPER_ENTRY",
                "opened simulated paper position through shared engine",
                {
                    "signal_id": signal_id, "mint": position["mint"], "trade_id": pending["trade_id"],
                    "position_id": position_id, "size_usdt": filled_notional, "entry_price": entry_price,
                    "stop_price": stop_price, "target_price": target_price, "target_reason": target_reason,
                    "partial_fill": simulation.get("partial_fill", False),
                },
                signal_id=signal_id, trade_id=pending["trade_id"], position_id=position_id,
            )
            return {
                "ok": True,
                "trade_id": pending["trade_id"],
                "position_id": position_id,
                "signal_id": signal_id,
                "size_usdt": filled_notional,
                "entry_price": entry_price,
                "quantity": quantity,
                "stop_price": stop_price,
                "target_price": target_price,
                "target_reason": target_reason,
                "simulation": simulation,
            }

        result = self._run_tx(commit_entry)
        self._enforce_hard_shutdown()
        return result

    def record_execution(self, trade_id: str, execution: Dict[str, Any]) -> Dict[str, Any]:
        def work(conn: sqlite3.Connection) -> Dict[str, Any]:
            self._merge_payload(conn, "paper_trades", "trade_id", trade_id, {"execution": execution})
            self._event(
                conn, "INFO", "PaperEngine", "EXECUTION_RECORDED",
                "execution detail added to shared trade ledger", {"trade_id": trade_id},
                trade_id=trade_id,
            )
            return {"ok": True, "trade_id": trade_id}

        return self._run_tx(work)

    def record_trade_event(self, trade_id: str, event: str, detail: Dict[str, Any]) -> Dict[str, Any]:
        def work(conn: sqlite3.Connection) -> Dict[str, Any]:
            self._merge_payload(conn, "paper_trades", "trade_id", trade_id, {"events": {event: detail}})
            self._event(
                conn, detail.get("level", "INFO"), "Trader", event,
                detail.get("message", event), {"trade_id": trade_id, **detail},
                signal_id=detail.get("signal_id"),
                trade_id=trade_id,
                position_id=detail.get("position_id"),
            )
            return {"ok": True, "trade_id": trade_id}

        return self._run_tx(work)

    def close_position(
        self,
        position_id: str,
        market: Optional[Dict[str, Any]] = None,
        exit_type: str = "MANUAL",
        reason: Optional[str] = None,
        allow_during_shutdown: bool = False,
        allow_stale: bool = False,
    ) -> Dict[str, Any]:
        state = self.get_account_state()
        if state["emergency_shutdown"] and not allow_during_shutdown:
            return {"ok": False, "reason": "emergency shutdown; managed by central emergency policy"}

        with self.storage._connect() as conn:
            row = conn.execute(
                "SELECT * FROM paper_positions WHERE position_id=?", (position_id,)
            ).fetchone()
        if row is None or row["status"] != "OPEN":
            return {"ok": False, "reason": "position not open"}
        position = dict(row)
        try:
            position["payload"] = json.loads(position["payload"])
        except json.JSONDecodeError:
            position["payload"] = {}

        snapshot = market or self.storage.latest_snapshot(position["mint"])
        observed = parse_iso((snapshot or {}).get("observed_at"))
        age = int((utcnow() - observed).total_seconds()) if observed else None
        stale_data = (
            snapshot is None or observed is None or age is None
            or age < -5 or age > self.config.stale_position_data_seconds
        )
        if stale_data:
            # A deliberate manual stop may use the last observed price. It is
            # never fabricated or refreshed by assumption; the age is recorded.
            manual_stale_ok = (
                allow_stale and snapshot is not None and observed is not None
                and age is not None and age >= 0
            )
            if not manual_stale_ok:
                def stale(conn: sqlite3.Connection) -> Dict[str, Any]:
                    conn.execute(
                        "UPDATE paper_positions SET data_stale=1,updated_at=? WHERE position_id=?",
                        (iso(utcnow()), position_id),
                    )
                    self._event(
                        conn, "WARN", "PaperEngine", "STALE_POSITION_DATA",
                        "exit deferred; fresh market data unavailable, no price fabricated",
                        {"position_id": position_id, "mint": position["mint"], "age_seconds": age},
                        trade_id=position["trade_id"], position_id=position_id,
                    )
                    return {"ok": False, "reason": "stale market data; exit deferred"}

                return self._run_tx(stale)

        simulation = self._simulate_fill(snapshot, {}, "sell")
        if not simulation["ok"]:
            def failed_exit(conn: sqlite3.Connection) -> Dict[str, Any]:
                self._event(
                    conn, "WARN", "PaperEngine", "FAILED_EXIT_SIMULATION",
                    "simulated exit failed; position remains open",
                    {"position_id": position_id, "reason": simulation["reason"]},
                    trade_id=position["trade_id"], position_id=position_id,
                )
                return {"ok": False, "reason": simulation["reason"]}

            return self._run_tx(failed_exit)

        exit_price = float(simulation["fill_price"])
        quantity = float(position["quantity"])
        notional = float(position["notional_usdt"])
        entry_price = float(position["entry_price"])
        exit_fee = quantity * exit_price * self.config.fee_bps / 10_000.0
        exit_slippage = max(0.0, quantity * float(simulation["observed_price"]) - quantity * exit_price)
        entry_fee = float(position["payload"].get("entry_fee_usdt", 0.0) or 0.0)
        entry_slippage = float(position["payload"].get("entry_slippage_usdt", 0.0) or 0.0)
        gross_proceeds = quantity * exit_price
        gross_pnl = quantity * (exit_price - entry_price)
        net_pnl = gross_proceeds - exit_fee - notional
        fees = entry_fee + exit_fee
        slippage = entry_slippage + exit_slippage
        exit_time = iso(utcnow())
        entry_dt = parse_iso(position["entry_time"])
        duration = int((utcnow() - entry_dt).total_seconds()) if entry_dt else 0
        close_reason = reason or exit_type

        def commit_close(conn: sqlite3.Connection) -> Dict[str, Any]:
            conn.execute(
                "UPDATE paper_positions SET status='CLOSED',current_price_usd=?,current_value_usd=?,"
                "unrealized_net_usdt=0,estimated_exit_cost_usdt=0,last_data_at=?,data_stale=0,"
                "updated_at=?,payload=? WHERE position_id=?",
                (
                    exit_price, gross_proceeds - exit_fee, (snapshot or {}).get("observed_at"),
                    exit_time,
                    _json({**position["payload"], "exit": {
                        "exit_price": exit_price, "exit_type": exit_type, "exit_reason": close_reason,
                        "net_pnl_usdt": net_pnl, "simulation": simulation,
                    }}),
                    position_id,
                ),
            )
            conn.execute(
                "UPDATE paper_trades SET status='CLOSED',exit_time=?,exit_price=?,exit_fees_usdt=?,fees_usdt=?,"
                "exit_slippage_usdt=?,slippage_usdt=?,gross_pnl_usdt=?,net_pnl_usdt=?,exit_type=?,"
                "exit_reason=?,duration_seconds=?,payload=? WHERE trade_id=?",
                (
                    exit_time, exit_price, exit_fee, fees, exit_slippage, slippage, gross_pnl, net_pnl,
                    exit_type, close_reason, duration,
                    _json({
                        **json.loads(conn.execute(
                            "SELECT payload FROM paper_trades WHERE trade_id=?", (position["trade_id"],)
                        ).fetchone()["payload"]),
                        "exit": {"exit_price": exit_price, "exit_type": exit_type, "exit_reason": close_reason,
                                 "simulation": simulation, "duration_seconds": duration},
                    }),
                    position["trade_id"],
                ),
            )
            self._event(
                conn, "INFO" if net_pnl >= 0 else "WARN", "Trader", "PAPER_EXIT",
                f"closed paper position ({exit_type})",
                {
                    "position_id": position_id, "trade_id": position["trade_id"], "mint": position["mint"],
                    "exit_type": exit_type, "exit_reason": close_reason, "net_pnl_usdt": round(net_pnl, 6),
                    "fees_usdt": round(fees, 6), "slippage_usdt": round(slippage, 6),
                },
                trade_id=position["trade_id"], position_id=position_id,
            )
            return {
                "ok": True,
                "position_id": position_id,
                "trade_id": position["trade_id"],
                "exit_type": exit_type,
                "exit_reason": close_reason,
                "exit_price": exit_price,
                "gross_pnl_usdt": round(gross_pnl, 6),
                "net_pnl_usdt": round(net_pnl, 6),
                "fees_usdt": round(fees, 6),
                "slippage_usdt": round(slippage, 6),
                "duration_seconds": duration,
            }

        result = self._run_tx(commit_close)
        if not allow_during_shutdown:
            self._enforce_hard_shutdown()
        return result

    def close_all_positions(self, reason: str = "USER_STOP_ALL") -> Dict[str, Any]:
        """Deliberate user stop: close every open paper position through the shared engine.

        Fresh quotes are used when available. If the last observation is older
        than the monitor's freshness window, it is still used for a manual stop,
        with the age recorded in the exit reason. No exit price is invented.
        """
        results: List[Dict[str, Any]] = []
        for position in self.get_open_positions():
            snapshot = self.storage.latest_snapshot(position["mint"])
            observed = parse_iso((snapshot or {}).get("observed_at"))
            age = int((utcnow() - observed).total_seconds()) if observed else None
            if snapshot is None or observed is None or age is None or age < 0:
                results.append({
                    "ok": False,
                    "position_id": position["position_id"],
                    "mint": position["mint"],
                    "reason": "no trustworthy observed price; position left open",
                })
                continue
            close_reason = reason
            if age > self.config.stale_position_data_seconds:
                close_reason = f"{reason}; using last observed price ({age}s old)"
            result = self.close_position(
                position["position_id"],
                market=snapshot,
                exit_type="MANUAL_STOP_ALL",
                reason=close_reason,
                allow_during_shutdown=True,
                allow_stale=True,
            )
            results.append({"position_id": position["position_id"], "mint": position["mint"], **result})

        def record(conn: sqlite3.Connection) -> Dict[str, Any]:
            closed = sum(1 for item in results if item.get("ok"))
            failed = len(results) - closed
            self._event(
                conn,
                "INFO" if failed == 0 else "WARN",
                "Commander",
                "MANUAL_STOP_ALL",
                f"user stop-all applied to {closed} paper position(s)",
                {"closed": closed, "failed": failed, "reason": reason, "results": results},
            )
            return {
                "ok": failed == 0,
                "requested": len(results),
                "closed": closed,
                "failed": failed,
                "results": results,
                "account": self._recompute_account(conn),
            }

        return self._run_tx(record, recompute=False)

    def set_starting_capital(self, amount: float, reason: str = "USER_SETTINGS") -> Dict[str, Any]:
        """Rebase virtual starting capital without deleting trade history.

        Only allowed on a flat desk: no open positions and no pending entries.
        """
        try:
            value = float(amount)
        except (TypeError, ValueError):
            return {"ok": False, "reason": "starting capital must be a number"}
        if not math.isfinite(value) or value <= 0:
            return {"ok": False, "reason": "starting capital must be positive"}

        state = self.get_account_state()
        if state["open_position_count"] or state.get("pending_entry_count", 0):
            return {
                "ok": False,
                "reason": "starting capital can only change when the desk is flat; stop all positions first",
            }
        previous = float(state["initial_capital_usdt"])

        def work(conn: sqlite3.Connection) -> Dict[str, Any]:
            conn.execute(
                "UPDATE paper_account SET initial_capital_usdt=?,updated_at=? WHERE id=1",
                (round(value, 6), iso(utcnow())),
            )
            fresh = self._recompute_account(conn)
            self._event(
                conn,
                "INFO",
                "Commander",
                "STARTING_CAPITAL_UPDATED",
                "virtual starting capital rebased by user; trade history preserved",
                {"from_usdt": previous, "to_usdt": round(value, 6), "reason": reason},
            )
            return {"ok": True, "account": fresh}

        return self._run_tx(work, recompute=False)

    def update_position(self, position_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        """Controlled position update. Only shared-engine fields are accepted."""
        allowed = {
            "current_price_usd", "current_value_usd", "unrealized_net_usdt",
            "estimated_exit_cost_usdt", "liquidity_usd", "trail_active", "trail_peak_price",
            "trail_stop_price", "last_data_at", "data_stale",
        }
        clean = {k: v for k, v in updates.items() if k in allowed}

        def work(conn: sqlite3.Connection) -> Dict[str, Any]:
            if not clean:
                return {"ok": True, "position_id": position_id, "updated": []}
            assignments = ",".join(f"{key}=?" for key in clean)
            values = list(clean.values()) + [iso(utcnow()), position_id]
            conn.execute(
                f"UPDATE paper_positions SET {assignments},updated_at=? WHERE position_id=?", values
            )
            self._merge_payload(conn, "paper_positions", "position_id", position_id, clean)
            return {"ok": True, "position_id": position_id, "updated": sorted(clean)}

        return self._run_tx(work)

    # ------------------------------------------------------------------
    # Monitoring, exits and daily limits
    # ------------------------------------------------------------------
    def _exit_decision(
        self, position: Dict[str, Any], snapshot: Dict[str, Any], now_dt: Any
    ) -> Tuple[Optional[Tuple[str, str]], Dict[str, Any]]:
        price = _num(snapshot.get("price_usd"))
        if price is None or price <= 0:
            return None, {}
        trail_state: Dict[str, Any] = {}
        entry_time = parse_iso(position["entry_time"])
        duration_minutes = (now_dt - entry_time).total_seconds() / 60.0 if entry_time else 0.0

        if price <= float(position["stop_price"]):
            return ("STOP_LOSS", "stop-loss level reached"), trail_state
        liquidity = _num(snapshot.get("liquidity_usd"))
        entry_liquidity = _num(position["entry_liquidity_usd"])
        if (
            liquidity is not None and entry_liquidity and entry_liquidity > 0
            and liquidity < entry_liquidity * self.config.liquidity_deterioration_factor
        ):
            return ("LIQUIDITY_DETERIORATION", "liquidity fell below 50% of entry level"), trail_state
        change = _num(snapshot.get("change_m5_pct"))
        if change is not None and change <= self.config.momentum_deterioration_pct:
            return ("MOMENTUM_DETERIORATION", "5-minute momentum reversed sharply"), trail_state

        entry_price = float(position["entry_price"])
        unrealized_pct = (price - entry_price) / entry_price
        peak = max(_num(position["trail_peak_price"], entry_price) or entry_price, price)
        active = bool(position["trail_active"])
        if unrealized_pct >= self.config.trailing_activation_pct:
            active = True
        if active:
            distance = self.config.trailing_distance_pct
            if change is not None and change <= 0:
                distance = min(distance, self.config.trailing_tighten_distance_pct)
            trail_state = {
                "trail_active": 1,
                "trail_peak_price": round(peak, 10),
                "trail_stop_price": round(peak * (1 - distance), 10),
            }
            if price <= trail_state["trail_stop_price"]:
                return ("TRAILING_EXIT", "trailing stop triggered"), trail_state
        if price >= float(position["target_price"]):
            return ("TAKE_PROFIT", "adaptive profit target reached"), trail_state
        if duration_minutes >= self.config.time_exit_minutes:
            return ("TIME_EXIT", "configured time-based exit reached"), trail_state
        return None, trail_state

    def monitor_positions(self) -> List[Dict[str, Any]]:
        now_dt = utcnow()
        results: List[Dict[str, Any]] = []
        for position in self.get_open_positions():
            snapshot = self.storage.latest_snapshot(position["mint"])
            observed = parse_iso((snapshot or {}).get("observed_at"))
            age = int((now_dt - observed).total_seconds()) if observed else None
            if snapshot is None or observed is None or age is None or age < -5 or age > self.config.stale_position_data_seconds:
                def stale(conn: sqlite3.Connection, pos_id: str = position["position_id"], mint: str = position["mint"]) -> Dict[str, Any]:
                    conn.execute(
                        "UPDATE paper_positions SET data_stale=1,updated_at=? WHERE position_id=?",
                        (iso(utcnow()), pos_id),
                    )
                    self._event(
                        conn, "WARN", "PaperEngine", "STALE_MARKET_DATA",
                        "position flagged; retrying data and applying conservative monitoring",
                        {"position_id": pos_id, "mint": mint, "age_seconds": age},
                        position_id=pos_id,
                    )
                    return {"ok": False, "position_id": pos_id, "reason": "stale market data; no exit price invented"}

                results.append(self._run_tx(stale))
                continue

            decision, trail_state = self._exit_decision(position, snapshot, now_dt)
            price = float(snapshot["price_usd"])
            slippage_pct = self._slippage_pct(snapshot, {}, "sell")
            exit_price = price * (1 - slippage_pct / 100.0)
            value = float(position["quantity"]) * exit_price
            fee = value * self.config.fee_bps / 10_000.0
            unrealized = value - fee - float(position["notional_usdt"])
            update = {
                "current_price_usd": price,
                "current_value_usd": round(value - fee, 6),
                "unrealized_net_usdt": round(unrealized, 6),
                "estimated_exit_cost_usdt": round(max(0.0, float(position["quantity"]) * price - value) + fee, 6),
                "liquidity_usd": _num(snapshot.get("liquidity_usd")),
                "last_data_at": snapshot.get("observed_at"),
                "data_stale": 0,
                **trail_state,
            }

            def persist(conn: sqlite3.Connection, upd: Dict[str, Any] = update) -> None:
                assignments = ",".join(f"{key}=?" for key in upd)
                conn.execute(
                    f"UPDATE paper_positions SET {assignments},updated_at=? WHERE position_id=?",
                    (*upd.values(), iso(utcnow()), position["position_id"]),
                )
                self._merge_payload(conn, "paper_positions", "position_id", position["position_id"], upd)
                if trail_state:
                    self._event(
                        conn, "INFO", "PaperEngine", "TRAILING_UPDATE",
                        "trailing exit level updated",
                        {"position_id": position["position_id"], **trail_state},
                        position_id=position["position_id"],
                    )

            self._run_tx(persist)
            if decision:
                exit_type, exit_reason = decision
                close_result = self.close_position(
                    position["position_id"], market=snapshot, exit_type=exit_type, reason=exit_reason
                )
                results.append({"position_id": position["position_id"], "decision": exit_type, **close_result})
            else:
                results.append({
                    "ok": True, "position_id": position["position_id"],
                    "action": "HOLD", "unrealized_net_usdt": round(unrealized, 6),
                })

        state = self.get_account_state()
        if state["emergency_shutdown"]:
            self._enforce_hard_shutdown()
        return results

    def cancel_pending_entries(self, reason: str) -> int:
        def work(conn: sqlite3.Connection) -> int:
            rows = conn.execute(
                "SELECT trade_id,signal_id FROM paper_trades WHERE status='PENDING'"
            ).fetchall()
            for row in rows:
                conn.execute(
                    "UPDATE paper_trades SET status='FAILED',exit_time=?,exit_type='EMERGENCY_CANCEL',"
                    "exit_reason=?,payload=? WHERE trade_id=?",
                    (
                        iso(utcnow()), reason,
                        _json({"emergency_cancel": reason}), row["trade_id"],
                    ),
                )
                self._event(
                    conn, "WARN", "PaperEngine", "PENDING_ENTRY_CANCELLED",
                    "pending simulated entry cancelled and capital released",
                    {"trade_id": row["trade_id"], "reason": reason},
                    signal_id=row["signal_id"], trade_id=row["trade_id"],
                )
            return len(rows)

        return self._run_tx(work)

    def _enforce_hard_shutdown(self) -> List[Dict[str, Any]]:
        if self._emergency_closing:
            return []
        state = self.get_account_state()
        if not state["emergency_shutdown"]:
            return []
        self._emergency_closing = True
        results: List[Dict[str, Any]] = []
        try:
            cancelled = self.cancel_pending_entries("hard daily loss emergency shutdown")
            results.append({"action": "CANCEL_PENDING", "count": cancelled})
            if not self.config.emergency_close_on_hard_limit:
                def note(conn: sqlite3.Connection) -> None:
                    self._event(
                        conn, "ALERT", "RiskManager", "EMERGENCY_POLICY",
                        "hard limit active; emergency policy left open positions for manual management",
                        {"policy": "emergency_close_on_hard_limit=false"},
                    )

                self._run_tx(note)
                return results
            for position in self.get_open_positions():
                result = self.close_position(
                    position["position_id"],
                    exit_type="EMERGENCY_HARD_LOSS",
                    reason="hard daily loss emergency shutdown",
                    allow_during_shutdown=True,
                )
                results.append({"action": "EMERGENCY_CLOSE", "position_id": position["position_id"], **result})
            def record(conn: sqlite3.Connection) -> None:
                self._event(
                    conn, "ALERT", "Commander", "EMERGENCY_SHUTDOWN_COMPLETE",
                    "hard daily loss shutdown applied; agents notified",
                    {"daily_pnl_usdt": state["daily_pnl_usdt"], "closed": len(results)},
                )

            self._run_tx(record)
            return results
        finally:
            self._emergency_closing = False

    # Aliases used by the shared agent interfaces.
    def approve_or_reject(self, signal: Any, reference: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.validate_trade(signal, reference)

    def validate(self, signal: Any, reference: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.validate_trade(signal, reference)

    def open_paper_position(self, signal: Any, reference: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.open_position(signal, reference)

    def close_paper_position(self, position_id: str, **kwargs: Any) -> Dict[str, Any]:
        return self.close_position(position_id, **kwargs)
