from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import MODE, LIVE_TRADING
from .analyst import analyze
from .config import Config
from .models import (
    CycleReport,
    HandoffEnvelope,
    Signal,
    TokenSnapshot,
    iso,
    new_id,
    parse_iso,
    utcnow,
)
from .risk import risk_review
from .screen import screen_snapshot
from .sources import HttpClient, collect_sources
from .storage import Storage

ACTIVE_STATUSES = ("DISCOVERED", "ANALYZING", "WATCH", "BUY CANDIDATE", "RISK APPROVED")
STATUS_FOR_ANALYST = {
    "BUY CANDIDATE": "BUY CANDIDATE",
    "WATCH": "WATCH",
    "REJECT": "REJECTED",
}


@dataclass
class CycleContext:
    """One shared cycle, advanced one specialist at a time by the Commander.

    Stage 4 does not add a second intelligence pipeline. It makes the existing
    Stage 2 stages individually addressable so that Commander can issue the
    instruction, inspect the response and forward findings between each one.
    """

    cycle: int
    cycle_id: str
    session_id: str
    started_dt: Any
    started: float
    now: str
    errors: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    expired: int = 0
    observations: List[Dict[str, object]] = field(default_factory=list)
    statuses: List[Any] = field(default_factory=list)
    reference: Dict[str, object] = field(default_factory=dict)
    snapshots: List[TokenSnapshot] = field(default_factory=list)
    screened: List[Tuple[TokenSnapshot, Any, Signal]] = field(default_factory=list)
    created: int = 0
    analyst_verdicts: Dict[str, int] = field(default_factory=dict)
    risk_decisions: Dict[str, int] = field(default_factory=dict)
    qualified: int = 0
    entries_opened: int = 0
    watch_items: List[Dict[str, object]] = field(default_factory=list)


class Stage2Pipeline:
    """Scanner -> Analyst -> Risk Manager -> qualified paper signal.

    There is deliberately no Trader/order path in this class. The stage methods
    are public so the Stage 4 Commander can call them individually; no agent
    calls them directly.
    """

    def __init__(self, config: Config, storage: Optional[Storage] = None):
        self.config = config
        self.storage = storage or Storage(config.db_path)
        self.http = HttpClient(config)

    def ensure_paper_lock(self) -> None:
        if MODE != "PAPER" or LIVE_TRADING != "LOCKED":
            raise RuntimeError("PAPER lock violated; Stage 2 must not run")
        for key, expected in (("mode", MODE), ("live_trading", LIVE_TRADING)):
            stored = self.storage.get_state(key)
            if stored is not None and stored != expected:
                self.storage.log("ALERT", f"stored {key} drifted from {expected}; forcing safe value", {"stored": stored})
                self.storage.set_state(key, expected)

    def new_context(self, session_id: Optional[str] = None) -> CycleContext:
        """Open a uniquely identified shared cycle without running any stage."""
        started_dt = utcnow()
        session_id = session_id or self.storage.get_state("session_id") or new_id("session")
        self.storage.set_state("session_id", session_id)
        self.storage.set_state("stage", 4)
        self.ensure_paper_lock()
        cycle = self.storage.next_cycle()
        now = iso(started_dt)
        ctx = CycleContext(
            cycle=cycle,
            cycle_id=new_id("cycle"),
            session_id=session_id,
            started_dt=started_dt,
            started=time.monotonic(),
            now=now,
        )
        ctx.expired = self.storage.expire_stale_signals(now)
        if ctx.expired:
            ctx.notes.append(f"expired {ctx.expired} stale signals")
        return ctx

    # ------------------------------------------------------------------
    # Scanner stage: discovery and screening (no trade authority)
    # ------------------------------------------------------------------
    def _best_snapshots(self, observations: List[Dict[str, object]]) -> List[TokenSnapshot]:
        by_mint: Dict[str, Tuple[int, TokenSnapshot]] = {}
        official_launches: set[str] = set()
        official_ages: Dict[str, Optional[int]] = {}
        for row in observations:
            snapshot = TokenSnapshot.from_dict(row)
            if snapshot.chain != self.config.chain:
                continue
            if snapshot.pumpfun_origin == "official-api":
                official_launches.add(snapshot.mint)
                official_ages[snapshot.mint] = snapshot.age_seconds
            completeness = sum(
                1
                for value in (
                    snapshot.price_usd,
                    snapshot.liquidity_usd,
                    snapshot.volume_m5_usd,
                    snapshot.buys_m5,
                    snapshot.age_seconds,
                    snapshot.pair_address,
                )
                if value is not None
            )
            current = by_mint.get(snapshot.mint)
            if current is None or completeness > current[0]:
                by_mint[snapshot.mint] = (completeness, snapshot)

        snapshots: List[TokenSnapshot] = []
        for mint, (_completeness, snapshot) in by_mint.items():
            if mint in official_launches:
                snapshot.pumpfun_origin = "official-api"
                if "PUMPFUN_OFFICIAL_LAUNCH" not in snapshot.data_flags:
                    snapshot.data_flags.append("PUMPFUN_OFFICIAL_LAUNCH")
                if snapshot.age_seconds is None and official_ages.get(mint) is not None:
                    snapshot.age_seconds = official_ages[mint]
                    snapshot.age_source = "pumpfun_created_timestamp"
            snapshots.append(snapshot)
        return snapshots

    def scan(self, ctx: CycleContext) -> None:
        """Discover observations and persist fresh market snapshots."""
        try:
            ctx.observations, ctx.statuses, ctx.reference = collect_sources(self.config, self.http)
        except Exception as exc:  # a single source or parse failure must not stop the desk
            ctx.errors.append(f"discovery failure: {type(exc).__name__}: {exc}")
            self.storage.log("ERROR", "discovery failure", {"error": str(exc)})

        self.storage.save_source_status(ctx.cycle, ctx.statuses)
        for row in ctx.observations:
            try:
                self.storage.save_observation(
                    str(row.get("observed_at") or ctx.now), str(row.get("source") or "unknown"), row
                )
            except Exception as exc:
                ctx.errors.append(f"observation persistence failure: {exc}")

        snapshots = self._best_snapshots(ctx.observations)
        ctx.snapshots = [
            s for s in snapshots if s.liquidity_usd is not None or s.volume_m5_usd is not None
        ]
        for snapshot in ctx.snapshots:
            try:
                self.storage.save_snapshot(ctx.cycle, snapshot.to_dict())
            except Exception as exc:
                ctx.errors.append(f"snapshot persistence failure: {exc}")

    def screen(self, ctx: CycleContext) -> None:
        """Create one DISCOVERED signal per fresh, screened-in candidate."""
        for snapshot in sorted(
            ctx.snapshots,
            key=lambda s: (s.liquidity_usd or 0) * (s.volume_m5_usd or 0),
            reverse=True,
        ):
            ref = ctx.reference.get(snapshot.mint) or {}
            screen = screen_snapshot(
                snapshot,
                self.config,
                execution=ref.get("execution"),
                controls=ref.get("controls"),
            )
            try:
                self.storage.save_decision(
                    new_id("dec"),
                    "SCANNER_SCREEN",
                    "PASS" if screen.passed else "FAIL",
                    {"mint": snapshot.mint, "screen": screen.to_dict()},
                    ctx.now,
                )
            except Exception as exc:
                ctx.errors.append(f"screen persistence failure: {exc}")
            if not screen.passed:
                continue
            active = self.storage.active_signal(snapshot.mint, self.config.signal_cooldown_seconds, ctx.now)
            if active:
                continue
            if ctx.created >= self.config.max_signals_per_cycle:
                ctx.notes.append("signal creation cap reached for this cycle")
                break
            expires = (utcnow() + timedelta(seconds=self.config.signal_expiry_seconds)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            signal = Signal(
                signal_id=new_id("sig"),
                mint=snapshot.mint,
                pair_address=snapshot.pair_address,
                chain=snapshot.chain,
                symbol=snapshot.symbol,
                source=snapshot.source,
                status="DISCOVERED",
                created_at=ctx.now,
                updated_at=ctx.now,
                expires_at=expires,
                snapshot=snapshot.to_dict(),
                screen=screen.to_dict(),
                reason="passed scanner screening; discovery handoff only",
            )
            try:
                self.storage.create_signal(signal)
                ctx.created += 1
                envelope = HandoffEnvelope(
                    ctx.session_id,
                    ctx.cycle,
                    "Scanner",
                    "Analyst",
                    "CANDIDATE",
                    {
                        "signal_id": signal.signal_id,
                        "mint": signal.mint,
                        "pair_address": signal.pair_address,
                        "source": signal.source,
                        "timestamp": snapshot.observed_at,
                        "snapshot": snapshot.to_dict(),
                        "screen": screen.to_dict(),
                        "notice": "discovery handoff, not trade approval",
                    },
                    ctx.now,
                )
                self.storage.save_decision(
                    signal.signal_id, "SCANNER_HANDOFF", "CANDIDATE", envelope.to_dict(), ctx.now
                )
                ctx.screened.append((snapshot, screen, signal))
            except Exception as exc:
                ctx.errors.append(f"signal creation failure: {exc}")

    # ------------------------------------------------------------------
    # Analyst stage
    # ------------------------------------------------------------------
    def analyze(self, ctx: CycleContext) -> None:
        for snapshot, screen, signal in ctx.screened:
            try:
                signal.status = "ANALYZING"
                self.storage.update_signal(signal)
                history = self.storage.recent_snapshots(snapshot.mint, limit=12)
                ref = ctx.reference.get(snapshot.mint) or {}
                verdict = analyze(snapshot, screen, history, ref, self.config)
                signal.analyst = verdict
                signal.score = verdict.get("score")
                signal.status = STATUS_FOR_ANALYST[verdict["status"]]
                signal.reason = verdict.get("reason")
                ctx.analyst_verdicts[verdict["status"]] = ctx.analyst_verdicts.get(verdict["status"], 0) + 1
                self.storage.save_decision(signal.signal_id, "ANALYST", verdict["status"], verdict, ctx.now)
                self.storage.update_signal(signal)
            except Exception as exc:
                ctx.errors.append(f"analyst failure for {snapshot.mint}: {exc}")
                signal.status = "REJECTED"
                signal.reason = f"analyst failure: {exc}"
                self.storage.update_signal(signal)

    # ------------------------------------------------------------------
    # Risk Manager stage (final veto)
    # ------------------------------------------------------------------
    def _exposure_state(self) -> Tuple[int, float, float, List[str]]:
        """Read exposure from the shared paper engine, never agent-local state."""
        from .engine import PaperEngine

        engine = PaperEngine(self.config, self.storage)
        state = engine.get_account_state()
        positions = engine.get_open_positions()
        return (
            int(state["open_position_count"]),
            float(state["deployed_capital_usdt"]),
            float(state["daily_pnl_usdt"]),
            [str(position.get("mint")) for position in positions if position.get("mint")],
        )

    def risk(self, ctx: CycleContext) -> None:
        open_positions, deployed, daily_pnl, duplicates = self._exposure_state()
        for snapshot, screen, signal in ctx.screened:
            if signal.status != "BUY CANDIDATE":
                continue
            try:
                ref = ctx.reference.get(snapshot.mint) or {}
                decision = risk_review(
                    snapshot,
                    screen,
                    signal.analyst,
                    ref,
                    self.config,
                    open_positions=open_positions,
                    deployed_usdt=deployed,
                    daily_pnl_usdt=daily_pnl,
                    duplicate_mints=duplicates,
                )
                signal.risk = decision
                signal.status = decision["status"]
                signal.qualified_paper_signal = bool(decision.get("qualified_paper_signal"))
                signal.reason = "; ".join(decision.get("reasons") or decision.get("conditions") or [])
                ctx.risk_decisions[decision["verdict"]] = ctx.risk_decisions.get(decision["verdict"], 0) + 1
                if signal.qualified_paper_signal:
                    ctx.qualified += 1
                self.storage.save_decision(signal.signal_id, "RISK_MANAGER", decision["verdict"], decision, ctx.now)
                self.storage.update_signal(signal)
            except Exception as exc:
                ctx.errors.append(f"risk failure for {snapshot.mint}: {exc}")
                signal.status = "RISK REJECTED"
                signal.risk = {"verdict": "REJECT", "reasons": [f"risk failure: {exc}"]}
                self.storage.update_signal(signal)

    # ------------------------------------------------------------------
    # Housekeeping and report
    # ------------------------------------------------------------------
    def watchlist(self, ctx: CycleContext) -> None:
        watch_items: List[Dict[str, object]] = []
        for snapshot in ctx.snapshots:
            fresh = True
            observed = parse_iso(snapshot.observed_at)
            if observed:
                fresh = int((utcnow() - observed).total_seconds()) <= self.config.max_data_age_seconds
            if not fresh or (snapshot.liquidity_usd or 0) < 5_000:
                continue
            related = next((item for item in ctx.screened if item[0].mint == snapshot.mint), None)
            status = related[2].status if related else "WATCH"
            watch_items.append(
                {
                    "mint": snapshot.mint,
                    "pair_address": snapshot.pair_address,
                    "status": status,
                    "score": related[2].score if related else None,
                    "added_at": ctx.now,
                    "last_seen_at": snapshot.observed_at,
                    "liquidity_usd": snapshot.liquidity_usd,
                    "volume_m5_usd": snapshot.volume_m5_usd,
                    "source": snapshot.source,
                }
            )
        watch_items.sort(
            key=lambda x: (
                x.get("score") or 0,
                (x.get("liquidity_usd") or 0) * (x.get("volume_m5_usd") or 0),
            ),
            reverse=True,
        )
        ctx.watch_items = watch_items[: self.config.max_watchlist_size]
        try:
            self.storage.upsert_watchlist(ctx.watch_items, ctx.now)
        except Exception as exc:
            ctx.errors.append(f"watchlist persistence failure: {exc}")

    def finalize(self, ctx: CycleContext) -> CycleReport:
        completed_dt = utcnow()
        report = CycleReport(
            cycle=ctx.cycle,
            session_id=ctx.session_id,
            started_at=ctx.now,
            completed_at=iso(completed_dt),
            duration_ms=int((time.monotonic() - ctx.started) * 1000),
            discovery_records=len(ctx.observations),
            tokens_seen=len({row.get("mint") for row in ctx.observations if row.get("mint")}),
            solana_pairs=len({s.pair_address for s in ctx.snapshots if s.pair_address}),
            screened_in=len(ctx.screened),
            analyst_verdicts=ctx.analyst_verdicts,
            risk_decisions=ctx.risk_decisions,
            qualified_signals=ctx.qualified,
            entries_opened=ctx.entries_opened,
            rejected_signals=sum(1 for _, _, s in ctx.screened if s.status in ("REJECTED", "RISK REJECTED")),
            expired_signals=ctx.expired,
            watchlist_size=len(ctx.watch_items),
            source_status=list(ctx.statuses),
            errors=list(ctx.errors),
            notes=list(ctx.notes),
        )
        try:
            self.storage.save_cycle(report.to_dict())
            self.storage.log(
                "INFO", "cycle complete", {"cycle": ctx.cycle, "qualified": ctx.qualified, "errors": len(ctx.errors)}
            )
        except Exception as exc:
            report.errors.append(f"cycle persistence failure: {exc}")
        return report

    # ------------------------------------------------------------------
    # Frozen Stage 2 entry point (still used by `once` and Stage 3 tests)
    # ------------------------------------------------------------------
    def run_once(self, session_id: Optional[str] = None) -> CycleReport:
        ctx = self.new_context(session_id)
        self.scan(ctx)
        self.screen(ctx)
        self.analyze(ctx)
        self.risk(ctx)
        self.watchlist(ctx)
        return self.finalize(ctx)

    def run_forever(self, max_cycles: Optional[int] = None) -> None:
        """Bounded Stage 2-only loop. A failed cycle is logged and continues."""
        session_id = new_id("session")
        cycle_no = 0
        self.storage.log("INFO", "SESSION START", {"session_id": session_id, "mode": MODE, "live_trading": LIVE_TRADING})
        while max_cycles is None or cycle_no < max_cycles:
            started = time.monotonic()
            try:
                report = self.run_once(session_id)
                cycle_no += 1
                print(report.json(), flush=True)
            except Exception as exc:
                self.storage.log("ERROR", "cycle failure; continuing loop", {"error": f"{type(exc).__name__}: {exc}"})
            elapsed = time.monotonic() - started
            time.sleep(max(0.0, self.config.scan_interval_seconds - elapsed))
