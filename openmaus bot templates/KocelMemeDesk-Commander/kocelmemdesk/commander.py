from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from . import LIVE_TRADING, MODE
from .config import Config
from .models import AgentMessage, iso, new_id, utcnow
from .pipeline import CycleContext
from .stage3 import Stage3Desk
from .storage import Storage

COMMANDER = "COMMANDER"
SCANNER = "SCANNER"
ANALYST = "ANALYST"
RISK_MANAGER = "RISK_MANAGER"
TRADER = "TRADER"

# The exact Stage 4 handoff chain. Commander appears before and after every
# specialist; no specialist-to-specialist message is ever emitted.
WORKFLOW = (
    "COMMANDER->SCANNER",
    "SCANNER->COMMANDER",
    "COMMANDER->ANALYST",
    "ANALYST->COMMANDER",
    "COMMANDER->RISK_MANAGER",
    "RISK_MANAGER->COMMANDER",
    "COMMANDER->TRADER",
    "TRADER->COMMANDER",
    "COMMANDER->COMMANDER",
)


class WorkflowViolation(RuntimeError):
    """Raised when a message would bypass the Commander."""


class CommanderDesk(Stage3Desk):
    """Stage 4 central coordinator over the one shared Stage 1-3 system.

    Commander alone issues instructions, inspects each response, forwards the
    findings to the next specialist, tracks the shared opportunity queue,
    receives execution confirmations and keeps the full message history in the
    same SQLite database. Specialists never authorise a trade: the Risk Manager
    veto remains final and only the shared PaperEngine can change money state.
    """

    def __init__(self, config: Config, storage: Optional[Storage] = None):
        super().__init__(config, storage)
        self.storage.set_state("stage", 4)

    # ------------------------------------------------------------------
    # Message ledger helpers
    # ------------------------------------------------------------------
    def _emit(self, message: AgentMessage) -> int:
        if COMMANDER not in (message.sender, message.recipient):
            raise WorkflowViolation(
                f"{message.sender}->{message.recipient} bypasses Commander; all handoffs are Commander-mediated"
            )
        message_id = self.storage.save_workflow_message(
            {
                "opportunity_id": message.opportunity_id,
                "cycle": message.cycle,
                "session_id": message.session_id,
                "sender": message.sender,
                "recipient": message.recipient,
                "message_type": message.message_type,
                "status": message.status,
                "ts": message.timestamp,
                "payload": message.to_dict(),
            }
        )
        self.storage.log(
            "INFO",
            "Stage 4 workflow message",
            {
                "cycle": message.cycle,
                "from": message.sender,
                "to": message.recipient,
                "type": message.message_type,
                "status": message.status,
                "message_id": message_id,
            },
        )
        return message_id

    def _message(
        self,
        ctx: CycleContext,
        *,
        sender: str,
        recipient: str,
        agent: str,
        task_assigned: str,
        findings: Dict[str, Any],
        decision: str,
        market_data: Dict[str, Any],
        next_requested_action: str,
        status: str,
        message_type: str,
        opportunity: Optional[Dict[str, Any]] = None,
    ) -> int:
        opportunity = opportunity or {}
        message = AgentMessage(
            cycle_id=ctx.cycle_id,
            cycle=ctx.cycle,
            session_id=ctx.session_id,
            token_address=opportunity.get("mint"),
            token_symbol=opportunity.get("symbol"),
            agent=agent,
            task_assigned=task_assigned,
            findings=findings,
            decision=decision,
            market_data=market_data,
            timestamp=iso(utcnow()),
            next_requested_action=next_requested_action,
            status=status,
            opportunity_id=opportunity.get("opportunity_id"),
            sender=sender,
            recipient=recipient,
            message_type=message_type,
        )
        return self._emit(message)

    def instruction(
        self,
        ctx: CycleContext,
        agent: str,
        task: str,
        forwarded: Dict[str, Any],
        next_action: str,
    ) -> int:
        return self._message(
            ctx,
            sender=COMMANDER,
            recipient=agent,
            agent=COMMANDER,
            task_assigned=task,
            findings=forwarded,
            decision=f"INSTRUCT_{agent}",
            market_data={},
            next_requested_action=next_action,
            status="INSTRUCTED",
            message_type="INSTRUCTION",
        )

    def response(
        self,
        ctx: CycleContext,
        agent: str,
        task: str,
        findings: Dict[str, Any],
        decision: str,
        market_data: Dict[str, Any],
        next_action: str,
        status: str = "OK",
        opportunity: Optional[Dict[str, Any]] = None,
    ) -> int:
        return self._message(
            ctx,
            sender=agent,
            recipient=COMMANDER,
            agent=agent,
            task_assigned=task,
            findings=findings,
            decision=decision,
            market_data=market_data,
            next_requested_action=next_action,
            status=status,
            message_type="RESPONSE",
            opportunity=opportunity,
        )

    def decision(
        self,
        ctx: CycleContext,
        decision: str,
        findings: Dict[str, Any],
        next_action: str,
        status: str = "DECIDED",
    ) -> int:
        return self._message(
            ctx,
            sender=COMMANDER,
            recipient=COMMANDER,
            agent=COMMANDER,
            task_assigned="INSPECT_RESPONSE_AND_ROUTE_NEXT_AGENT",
            findings=findings,
            decision=decision,
            market_data={},
            next_requested_action=next_action,
            status=status,
            message_type="DECISION",
        )

    def recover(self, ctx: CycleContext, agent: str, exc: Exception) -> None:
        """Recover a failed specialist task without weakening any safety gate."""
        error = f"{type(exc).__name__}: {exc}"
        ctx.errors.append(f"{agent} task recovery: {error}")
        self.storage.log(
            "ERROR", "Stage 4 Commander recovered failed task", {"cycle": ctx.cycle, "agent": agent, "error": error}
        )
        self._message(
            ctx,
            sender=COMMANDER,
            recipient=COMMANDER,
            agent=COMMANDER,
            task_assigned="RECOVER_FAILED_TASK",
            findings={"failed_agent": agent, "error": error},
            decision=f"SKIP_{agent}_ADVANCE_WITH_SAFE_STATE",
            market_data={},
            next_requested_action="Continue only from the last validated shared state; no trade authorisation",
            status="RECOVERED",
            message_type="RECOVERY",
        )

    # ------------------------------------------------------------------
    # Shared opportunity queue helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _market_data(signal: Any) -> Dict[str, Any]:
        snapshot = signal.snapshot or {}
        keys = (
            "price_usd",
            "liquidity_usd",
            "volume_m5_usd",
            "change_m5_pct",
            "buys_m5",
            "sells_m5",
            "age_seconds",
            "observed_at",
        )
        return {key: snapshot.get(key) for key in keys if snapshot.get(key) is not None}

    def _queue(self, ctx: CycleContext, signal: Any, screen: Any) -> Dict[str, Any]:
        opportunity = {
            "opportunity_id": new_id("opp"),
            "cycle": ctx.cycle,
            "cycle_id": ctx.cycle_id,
            "session_id": ctx.session_id,
            "signal_id": signal.signal_id,
            "mint": signal.mint,
            "symbol": signal.symbol,
            "status": "DISCOVERED",
            "created_at": ctx.now,
            "updated_at": ctx.now,
            "payload": {
                "pair_address": signal.pair_address,
                "source": signal.source,
                "screen": screen.to_dict() if hasattr(screen, "to_dict") else dict(screen or {}),
                "market_data": self._market_data(signal),
                "entry_score": None,
                "risk_decision": None,
                "execution": None,
            },
        }
        self.storage.create_opportunity(opportunity)
        return opportunity

    def _advance(
        self,
        opportunity: Dict[str, Any],
        status: str,
        updates: Dict[str, Any],
        now: str,
    ) -> None:
        self.storage.update_opportunity(
            opportunity["opportunity_id"],
            {"status": status, "updated_at": now, "payload": updates},
            now,
        )
        opportunity["status"] = status
        opportunity["payload"].update(updates)

    # ------------------------------------------------------------------
    # One Commander-mediated cycle
    # ------------------------------------------------------------------
    def run_once(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        started_dt = utcnow()
        started = time.monotonic()
        ctx = self.pipeline.new_context(session_id)
        trace: List[str] = []
        opportunities: Dict[str, Dict[str, Any]] = {}
        entries: List[Dict[str, Any]] = []
        entry_errors: List[str] = []
        scanner_findings: Dict[str, Any] = {"candidates": []}
        analyst_findings: Dict[str, Any] = {"details": []}
        risk_findings: Dict[str, Any] = {"approved": []}
        now_dt = utcnow()

        # 1. COMMANDER -> SCANNER -> COMMANDER
        trace.append("COMMANDER->SCANNER")
        self.instruction(
            ctx,
            SCANNER,
            "Discover and screen Solana memecoin candidates for this cycle; report observed market data only",
            {"cycle_id": ctx.cycle_id, "instruction": "scan and screen; no trade authority"},
            "Return screened candidates to Commander",
        )
        try:
            self.pipeline.scan(ctx)
            self.pipeline.screen(ctx)
            trace.append("SCANNER->COMMANDER")
            scanner_findings = {
                "discovery_records": len(ctx.observations),
                "tokens_seen": len({row.get("mint") for row in ctx.observations if row.get("mint")}),
                "screened_in": len(ctx.screened),
                "candidates": [
                    {
                        "signal_id": signal.signal_id,
                        "mint": signal.mint,
                        "symbol": signal.symbol,
                        "market_data": self._market_data(signal),
                    }
                    for _snapshot, _screen, signal in ctx.screened
                ],
                "errors": list(ctx.errors),
            }
            self.response(
                ctx,
                SCANNER,
                "Discover and screen Solana memecoin candidates",
                scanner_findings,
                "CANDIDATES_FORWARDED" if ctx.screened else "NO_CANDIDATES",
                {"screened_in": len(ctx.screened), "tokens_seen": scanner_findings["tokens_seen"]},
                "Commander forwards findings to Analyst",
                status="OK",
            )
            for snapshot, screen, signal in ctx.screened:
                opportunity = self._queue(ctx, signal, screen)
                opportunities[signal.signal_id] = opportunity
                self.response(
                    ctx,
                    SCANNER,
                    f"Screen {signal.symbol or signal.mint}",
                    {
                        "signal_id": signal.signal_id,
                        "screen_passed": bool(getattr(screen, "passed", False)),
                        "notice": "discovery only; no trade approval",
                    },
                    "DISCOVERED",
                    self._market_data(signal),
                    "Commander forwards to Analyst",
                    status="OK",
                    opportunity=opportunity,
                )
        except Exception as exc:
            trace.append("SCANNER->COMMANDER")
            self.response(
                ctx,
                SCANNER,
                "Discover and screen Solana memecoin candidates",
                {"error": f"{type(exc).__name__}: {exc}"},
                "SCANNER_FAILED",
                {},
                "Commander recovers; no analyst handoff",
                status="FAILED",
            )
            self.recover(ctx, SCANNER, exc)

        self.decision(
            ctx,
            "ROUTE_TO_ANALYST",
            {
                "from": SCANNER,
                "screened_in": len(ctx.screened),
                "opportunities_created": len(opportunities),
                "scanner_status": "OK" if not any("SCANNER task recovery" in item for item in ctx.errors) else "RECOVERED",
            },
            "Issue instruction to Analyst",
        )

        # 2. COMMANDER -> ANALYST -> COMMANDER
        trace.append("COMMANDER->ANALYST")
        self.instruction(
            ctx,
            ANALYST,
            f"Score all {len(ctx.screened)} screened candidate(s) against the shared 100-point model",
            {"from": SCANNER, "candidates": scanner_findings.get("candidates", []), "score_threshold": self.config.score_threshold},
            "Return one verdict per candidate to Commander",
        )
        try:
            self.pipeline.analyze(ctx)
            trace.append("ANALYST->COMMANDER")
            analyst_findings = {
                "verdicts": dict(ctx.analyst_verdicts),
                "details": [
                    {
                        "signal_id": signal.signal_id,
                        "mint": signal.mint,
                        "score": (signal.analyst or {}).get("score"),
                        "status": (signal.analyst or {}).get("status"),
                        "reason": (signal.analyst or {}).get("reason"),
                    }
                    for _snapshot, _screen, signal in ctx.screened
                ],
            }
            self.response(
                ctx,
                ANALYST,
                "Score screened candidates",
                analyst_findings,
                "ANALYST_VERDICTS_FORWARDED" if ctx.screened else "NO_CANDIDATES",
                {"candidates_scored": len(ctx.screened), "threshold": self.config.score_threshold},
                "Commander forwards candidate verdicts to Risk Manager",
                status="OK",
            )
            for _snapshot, _screen, signal in ctx.screened:
                opportunity = opportunities.get(signal.signal_id)
                if not opportunity:
                    continue
                analyst = signal.analyst or {}
                state = signal.status
                opp_status = (
                    "ANALYST_APPROVED"
                    if state == "BUY CANDIDATE"
                    else "WATCH"
                    if state == "WATCH"
                    else "ANALYST_REJECTED"
                )
                self._advance(
                    opportunity,
                    opp_status,
                    {
                        "entry_score": analyst.get("score"),
                        "analyst_status": analyst.get("status"),
                        "analyst_reason": analyst.get("reason"),
                    },
                    iso(utcnow()),
                )
                self.response(
                    ctx,
                    ANALYST,
                    f"Analyse {signal.symbol or signal.mint}",
                    {
                        "signal_id": signal.signal_id,
                        "score": analyst.get("score"),
                        "status": analyst.get("status"),
                        "reason": analyst.get("reason"),
                        "critical_flags": analyst.get("critical_flags", []),
                    },
                    opp_status,
                    self._market_data(signal),
                    "Commander forwards to Risk Manager",
                    status="OK",
                    opportunity=opportunity,
                )
        except Exception as exc:
            trace.append("ANALYST->COMMANDER")
            self.response(
                ctx,
                ANALYST,
                "Score screened candidates",
                {"error": f"{type(exc).__name__}: {exc}"},
                "ANALYST_FAILED",
                {},
                "Commander recovers; no risk handoff",
                status="FAILED",
            )
            self.recover(ctx, ANALYST, exc)

        self.decision(
            ctx,
            "ROUTE_TO_RISK_MANAGER",
            {
                "from": ANALYST,
                "verdicts": dict(ctx.analyst_verdicts),
                "buy_candidates": sum(1 for _s, _sc, sig in ctx.screened if sig.status == "BUY CANDIDATE"),
            },
            "Issue instruction to Risk Manager",
        )

        # 3. COMMANDER -> RISK MANAGER -> COMMANDER
        trace.append("COMMANDER->RISK_MANAGER")
        self.instruction(
            ctx,
            RISK_MANAGER,
            "Apply the final veto, sizing, stops and exposure limits to every Analyst-approved candidate",
            {
                "from": ANALYST,
                "analyst_findings": analyst_findings.get("details", []),
                "veto_final": True,
                "exposure_from_shared_engine": True,
            },
            "Return final approvals and rejections to Commander",
        )
        try:
            self.pipeline.risk(ctx)
            trace.append("RISK_MANAGER->COMMANDER")
            approved = [
                {"signal_id": s.signal_id, "mint": s.mint, "size_usdt": (s.risk or {}).get("size_usdt")}
                for _snapshot, _screen, s in ctx.screened
                if s.qualified_paper_signal
            ]
            risk_findings = {
                "decisions": dict(ctx.risk_decisions),
                "approved": approved,
                "qualified": len(approved),
                "veto_final": True,
            }
            self.response(
                ctx,
                RISK_MANAGER,
                "Final risk review",
                risk_findings,
                "RISK_DECISIONS_FORWARDED" if ctx.screened else "NO_CANDIDATES",
                {"qualified": len(approved), "open_positions": self.engine.get_account_state()["open_position_count"]},
                "Commander forwards only qualified signals to Trader",
                status="OK",
            )
            for _snapshot, _screen, signal in ctx.screened:
                opportunity = opportunities.get(signal.signal_id)
                if not opportunity:
                    continue
                risk = signal.risk or {}
                opp_status = "RISK_APPROVED" if signal.qualified_paper_signal else "RISK_REJECTED"
                self._advance(
                    opportunity,
                    opp_status,
                    {
                        "risk_decision": risk.get("verdict"),
                        "risk_reasons": risk.get("reasons", []),
                        "risk_size_usdt": risk.get("size_usdt"),
                        "qualified_paper_signal": bool(signal.qualified_paper_signal),
                    },
                    iso(utcnow()),
                )
                self.response(
                    ctx,
                    RISK_MANAGER,
                    f"Risk review {signal.symbol or signal.mint}",
                    {
                        "signal_id": signal.signal_id,
                        "verdict": risk.get("verdict"),
                        "reasons": risk.get("reasons", []),
                        "qualified_paper_signal": bool(signal.qualified_paper_signal),
                        "veto_final": True,
                    },
                    opp_status,
                    self._market_data(signal),
                    "Commander forwards qualified signals to Trader",
                    status="OK",
                    opportunity=opportunity,
                )
        except Exception as exc:
            trace.append("RISK_MANAGER->COMMANDER")
            self.response(
                ctx,
                RISK_MANAGER,
                "Final risk review",
                {"error": f"{type(exc).__name__}: {exc}"},
                "RISK_FAILED",
                {},
                "Commander recovers; no trader handoff",
                status="FAILED",
            )
            self.recover(ctx, RISK_MANAGER, exc)

        self.decision(
            ctx,
            "ROUTE_TO_TRADER",
            {
                "from": RISK_MANAGER,
                "approved": approved if "approved" in locals() else [],
                "veto_final": True,
            },
            "Issue instruction to Trader with only this cycle's approvals",
        )

        # 4. COMMANDER -> TRADER -> COMMANDER
        trace.append("COMMANDER->TRADER")
        self.instruction(
            ctx,
            TRADER,
            "Execute only Commander-forwarded, Risk-approved, fresh signals through the shared PaperEngine",
            {
                "from": RISK_MANAGER,
                "approved": risk_findings.get("approved", []),
                "max_entries_per_cycle": self.config.max_entries_per_cycle,
                "paper_only": True,
            },
            "Return execution confirmations to Commander",
        )
        try:
            # Commander forwards only signals approved in this cycle. An
            # unconsumed approval left over from an earlier cycle is never
            # executed implicitly; it needs its own fresh Commander handoff.
            approved_ids = {item.get("signal_id") for item in risk_findings.get("approved", []) if item.get("signal_id")}
            candidates = [
                signal
                for signal in self.storage.qualified_unconsumed_signals(limit=self.config.max_entries_per_cycle)
                if signal.signal_id in approved_ids
            ]
            entries, entry_errors = self.execute_approved_signals(candidates, ctx.cycle, ctx.session_id, now_dt)
            trace.append("TRADER->COMMANDER")
            self.response(
                ctx,
                TRADER,
                "Paper execution of qualified signals",
                {
                    "attempted": len(entries),
                    "opened": sum(1 for item in entries if item.get("ok")),
                    "errors": list(entry_errors),
                },
                "EXECUTIONS_REPORTED",
                {"account_equity_usdt": self.engine.get_account_state()["equity_usdt"]},
                "Commander records confirmations and monitors positions",
                status="OK",
            )
            by_signal = {item.get("signal_id"): item for item in entries}
            for signal_id, opportunity in opportunities.items():
                result = by_signal.get(signal_id)
                if not result:
                    continue
                opp_status = "EXECUTED" if result.get("ok") else "ENTRY_REJECTED"
                self._advance(
                    opportunity,
                    opp_status,
                    {
                        "execution": {
                            "ok": bool(result.get("ok")),
                            "trade_id": result.get("trade_id"),
                            "position_id": result.get("position_id"),
                            "reasons": result.get("reasons", []),
                        }
                    },
                    iso(utcnow()),
                )
                self.response(
                    ctx,
                    TRADER,
                    f"Execute {opportunity.get('symbol') or opportunity['mint']}",
                    {
                        "signal_id": signal_id,
                        "ok": bool(result.get("ok")),
                        "trade_id": result.get("trade_id"),
                        "position_id": result.get("position_id"),
                        "reasons": result.get("reasons", []),
                    },
                    opp_status,
                    {"entry_price": result.get("entry_price")},
                    "Commander records the confirmation",
                    status="OK" if result.get("ok") else "REJECTED",
                    opportunity=opportunity,
                )
        except Exception as exc:
            trace.append("TRADER->COMMANDER")
            self.response(
                ctx,
                TRADER,
                "Paper execution of qualified signals",
                {"error": f"{type(exc).__name__}: {exc}"},
                "TRADER_FAILED",
                {},
                "Commander recovers; engine transactions are atomic",
                status="FAILED",
            )
            self.recover(ctx, TRADER, exc)

        # 5. COMMANDER final record
        trace.append("COMMANDER->COMMANDER")
        self.pipeline.watchlist(ctx)
        opened = sum(1 for item in entries if item.get("ok"))
        ctx.entries_opened = opened
        cycle_report = self.pipeline.finalize(ctx)
        monitoring = self.engine.monitor_positions()
        account = self.engine.get_account_state()
        self.decision(
            ctx,
            "CYCLE_COMPLETE_CENTRAL_RECORD_UPDATED",
            {
                "cycle_id": ctx.cycle_id,
                "opportunities": len(opportunities),
                "entries_attempted": len(entries),
                "entries_opened": opened,
                "exits": sum(1 for item in monitoring if item.get("decision")),
                "daily_pnl_usdt": account["daily_pnl_usdt"],
                "errors": list(ctx.errors),
            },
            "Monitor positions and prepare the next cycle",
            status="COMPLETE",
        )

        report = {
            "stage": 4,
            "cycle_id": ctx.cycle_id,
            "cycle": ctx.cycle,
            "cycle_report": cycle_report.to_dict(),
            "session_id": ctx.session_id,
            "started_at": iso(started_dt),
            "completed_at": iso(utcnow()),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "mode": MODE,
            "live_trading": LIVE_TRADING,
            "workflow": {
                "sequence": list(WORKFLOW),
                "trace": trace,
                "message_count": len(
                    self.storage.workflow_messages(cycle=ctx.cycle, limit=1000)
                ),
                "opportunity_ids": [item["opportunity_id"] for item in opportunities.values()],
            },
            "opportunity_queue": self.storage.workflow_summary(),
            "entries": entries,
            "entry_errors": entry_errors,
            "monitoring": monitoring,
            "account": account,
            "analytics": self.engine.get_analytics(),
            "health": self.engine.get_system_health(),
            "errors": list(ctx.errors),
        }
        try:
            self.storage.log(
                "INFO",
                "Stage 4 Commander cycle complete",
                {
                    "cycle": ctx.cycle,
                    "cycle_id": ctx.cycle_id,
                    "opportunities": len(opportunities),
                    "opened": opened,
                    "daily_pnl_usdt": account["daily_pnl_usdt"],
                    "errors": len(ctx.errors),
                },
            )
        except Exception:
            pass
        return report

    def run_forever(self, max_cycles: Optional[int] = None) -> None:
        session_id = new_id("session")
        cycle_no = 0
        self.storage.log(
            "INFO",
            "STAGE4 SESSION START",
            {"session_id": session_id, "mode": MODE, "live_trading": LIVE_TRADING},
        )
        while max_cycles is None or cycle_no < max_cycles:
            started = time.monotonic()
            try:
                report = self.run_once(session_id)
                cycle_no += 1
                import json

                print(json.dumps(report, sort_keys=True, default=str), flush=True)
            except Exception as exc:
                self.storage.log(
                    "ERROR",
                    "Stage 4 cycle failure; continuing loop",
                    {"error": f"{type(exc).__name__}: {exc}"},
                )
            elapsed = time.monotonic() - started
            time.sleep(max(0.0, self.config.scan_interval_seconds - elapsed))
