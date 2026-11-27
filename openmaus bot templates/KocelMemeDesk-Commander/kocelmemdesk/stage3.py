from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Tuple

from . import LIVE_TRADING, MODE
from .config import Config
from .engine import PaperEngine
from .models import HandoffEnvelope, iso, new_id, parse_iso, utcnow
from .pipeline import CycleContext, Stage2Pipeline
from .sources import HttpClient, JupiterClient
from .storage import Storage


class Stage3Desk:
    """Shared desk: Stage 2 intelligence -> Trader -> one paper engine.

    There is one Stage 2 pipeline, one Jupiter quote client, one paper engine
    and one SQLite database. This class only coordinates handoffs; it does not
    duplicate discovery, analysis, risk review or execution logic. Stage 4
    subclasses it and calls `execute_approved_signals` after Commander has
    completed the Commander-mediated Scanner/Analyst/Risk handoffs.
    """

    def __init__(self, config: Config, storage: Optional[Storage] = None):
        if MODE != "PAPER" or LIVE_TRADING != "LOCKED":
            raise RuntimeError("Stage3Desk requires PAPER mode and LIVE_TRADING=LOCKED")
        self.config = config
        self.storage = storage or Storage(config.db_path)
        self.storage.initialize()
        self.pipeline = Stage2Pipeline(config, self.storage)
        self.engine = PaperEngine(config, self.storage)
        self.http = HttpClient(config)
        self.jupiter = JupiterClient(config, self.http)

    def _is_fresh(self, signal: Any, now_dt: Any) -> bool:
        expires = parse_iso(signal.expires_at)
        if expires is None or expires <= now_dt:
            return False
        observed = parse_iso((signal.snapshot or {}).get("observed_at"))
        if observed is None:
            return False
        age = (now_dt - observed).total_seconds()
        return -5 <= age <= self.config.max_data_age_seconds

    def execute_approved_signals(
        self,
        candidates: List[Any],
        cycle: int,
        session_id: str,
        now_dt: Any,
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """The single Trader handoff. Only fresh, unconsumed, risk-approved signals."""
        entries: List[Dict[str, Any]] = []
        errors: List[str] = []
        now = iso(now_dt)
        state = self.engine.get_account_state()
        for signal in candidates:
            if len(entries) >= self.config.max_entries_per_cycle:
                break
            if state["emergency_shutdown"]:
                errors.append("new entries halted by emergency shutdown")
                break
            if state["operational_halt"]:
                errors.append("new entries halted by operational daily loss limit")
                break
            if not self._is_fresh(signal, now_dt):
                entry = {
                    "ok": False,
                    "signal_id": signal.signal_id,
                    "mint": signal.mint,
                    "reasons": ["signal expired or market data stale before Trader handoff"],
                }
                self.storage.save_decision(signal.signal_id, "TRADER_ENTRY", "STALE", entry, now)
                entries.append(entry)
                continue
            try:
                reference, statuses = self.jupiter.execution_reference(signal.mint)
                execution = dict(reference.get("execution") or {})
                available = bool(reference.get("available", execution.get("available")))
                sell_verified = bool(reference.get("sell_route_verified", execution.get("sell_route_verified")))
                if not available or not sell_verified:
                    reason = reference.get("reason") or execution.get("reason") or "fresh Jupiter route unavailable"
                    entry = {
                        "ok": False,
                        "signal_id": signal.signal_id,
                        "mint": signal.mint,
                        "reasons": [reason],
                        "quote_statuses": [s.to_dict() for s in statuses],
                    }
                    self.storage.save_decision(signal.signal_id, "TRADER_ENTRY", "REJECTED", entry, now)
                    entries.append(entry)
                    continue
                result = dict(self.engine.open_position(signal, reference))
                result["signal_id"] = signal.signal_id
                result["mint"] = signal.mint
                result["quote_statuses"] = [s.to_dict() for s in statuses]
                verdict = "OPEN" if result.get("ok") else "REJECTED"
                self.storage.save_decision(signal.signal_id, "TRADER_ENTRY", verdict, result, now)
                envelope = HandoffEnvelope(
                    session_id or "unknown",
                    cycle,
                    "Trader",
                    "PaperEngine",
                    "ENTRY" if result.get("ok") else "ENTRY_REJECTED",
                    {"signal_id": signal.signal_id, "mint": signal.mint, "result": result},
                    now,
                )
                self.storage.save_decision(
                    signal.signal_id, "TRADER_ENGINE_HANDOFF", verdict, envelope.to_dict(), now
                )
                entries.append(result)
                if result.get("ok"):
                    state = self.engine.get_account_state()
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                errors.append(message)
                entry = {
                    "ok": False,
                    "signal_id": signal.signal_id,
                    "mint": signal.mint,
                    "reasons": [message],
                }
                self.storage.save_decision(signal.signal_id, "TRADER_ENTRY", "ERROR", entry, now)
                entries.append(entry)
                self.storage.log(
                    "ERROR", "Trader entry failure", {"signal_id": signal.signal_id, "error": message}
                )
        return entries, errors

    def run_once(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        started_dt = utcnow()
        started = time.monotonic()
        cycle_report = self.pipeline.run_once(session_id)
        cycle_dict = (
            cycle_report.to_dict() if hasattr(cycle_report, "to_dict") else {"skipped": True}
        )
        cycle = int(cycle_dict.get("cycle") or 0)
        now_dt = utcnow()

        candidates = self.storage.qualified_unconsumed_signals(limit=self.config.max_entries_per_cycle)
        entries, quote_errors = self.execute_approved_signals(candidates, cycle, session_id or "unknown", now_dt)

        monitoring = self.engine.monitor_positions()
        account = self.engine.get_account_state()
        analytics = self.engine.get_analytics()
        health = self.engine.get_system_health()
        report = {
            "stage": 3,
            "cycle": cycle_dict,
            "started_at": iso(started_dt),
            "completed_at": iso(utcnow()),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "mode": MODE,
            "live_trading": LIVE_TRADING,
            "entries": entries,
            "monitoring": monitoring,
            "entry_errors": quote_errors,
            "account": account,
            "analytics": analytics,
            "health": health,
        }
        try:
            self.storage.log(
                "INFO",
                "Stage 3 cycle complete",
                {
                    "entries": len(entries),
                    "opened": sum(1 for item in entries if item.get("ok")),
                    "exits": sum(1 for item in monitoring if item.get("decision")),
                    "daily_pnl_usdt": account["daily_pnl_usdt"],
                    "errors": len(quote_errors),
                },
            )
        except Exception:
            pass
        return report

    def run_forever(self, max_cycles: Optional[int] = None) -> None:
        session_id = new_id("session")
        cycle_no = 0
        self.storage.log(
            "INFO", "STAGE3 SESSION START", {"session_id": session_id, "mode": MODE, "live_trading": LIVE_TRADING}
        )
        while max_cycles is None or cycle_no < max_cycles:
            started = time.monotonic()
            try:
                report = self.run_once(session_id)
                cycle_no += 1
                print(json.dumps(report, sort_keys=True, default=str), flush=True)
            except Exception as exc:
                self.storage.log(
                    "ERROR",
                    "Stage 3 cycle failure; continuing loop",
                    {"error": f"{type(exc).__name__}: {exc}"},
                )
            elapsed = time.monotonic() - started
            time.sleep(max(0.0, self.config.scan_interval_seconds - elapsed))
