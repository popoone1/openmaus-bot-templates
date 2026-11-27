from __future__ import annotations

from typing import Any, Dict, List, Optional

from .config import Config
from .models import TokenSnapshot
from .screen import ScreenResult, estimate_slippage_pct


def risk_review(
    snapshot: TokenSnapshot,
    screen: ScreenResult,
    analyst: Dict[str, Any],
    reference: Dict[str, Any],
    config: Config,
    open_positions: int = 0,
    deployed_usdt: float = 0.0,
    daily_pnl_usdt: float = 0.0,
    duplicate_mints: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Risk Manager review. A rejection is final and cannot be overridden."""
    reasons: List[str] = []
    conditions: List[str] = []
    execution = reference.get("execution") or {}
    controls = reference.get("controls") or {}
    slippage = estimate_slippage_pct(config, snapshot.liquidity_usd)

    if analyst.get("status") != "BUY CANDIDATE":
        reasons.append("analyst did not forward as BUY CANDIDATE")
    if analyst.get("critical_flags"):
        reasons.append("critical analyst safety flags")
    if not execution.get("available") or not execution.get("sell_route_verified"):
        reasons.append("sell route not verifiable by Jupiter quote")
    if not controls.get("available") or controls.get("flags"):
        reasons.append("mint controls unresolved or unsafe")
    if snapshot.liquidity_usd is None or snapshot.liquidity_usd < config.min_liquidity_usd:
        reasons.append("liquidity below minimum")
    if slippage is not None and slippage > 8.0:
        reasons.append("modeled slippage too high")
    if daily_pnl_usdt <= -config.hard_daily_loss_usdt:
        reasons.append("hard daily loss limit reached: emergency shutdown")
    elif daily_pnl_usdt <= -config.operational_daily_loss_usdt:
        reasons.append("operational daily loss limit reached: no new entries")
    if open_positions >= config.max_open_positions:
        reasons.append("maximum simultaneous positions reached")
    if duplicate_mints and snapshot.mint in duplicate_mints:
        reasons.append("duplicate exposure to open token")

    if reasons:
        return {
            "verdict": "REJECT",
            "status": "RISK REJECTED",
            "qualified_paper_signal": False,
            "size_usdt": 0.0,
            "max_risk_usdt": 0.0,
            "reasons": reasons,
            "conditions": [],
            "veto_final": True,
        }

    size = config.standard_position_usdt
    if slippage is not None and slippage > 4.0:
        size = min(size, 3.0)
        conditions.append("size reduced due to elevated modeled slippage")
    elif slippage is not None and slippage > 2.0:
        size = min(size, 4.0)
        conditions.append("size reduced due to moderate modeled slippage")
    if deployed_usdt + size > config.max_deployed_usdt:
        size = max(0.0, config.max_deployed_usdt - deployed_usdt)
        conditions.append("size capped by deployed capital limit")
    if size <= 0:
        reasons.append("no remaining deployed capital capacity")
        return {
            "verdict": "REJECT",
            "status": "RISK REJECTED",
            "qualified_paper_signal": False,
            "size_usdt": 0.0,
            "max_risk_usdt": 0.0,
            "reasons": reasons,
            "conditions": conditions,
            "veto_final": True,
        }

    change = abs(snapshot.change_m5_pct or 0.0)
    # Small-profit mode: tight stops and near-term targets. The desk aims for
    # repeatable small net gains instead of large volatile memecoin swings.
    if change > 15.0:
        stop_pct = 0.018
    elif change > 8.0:
        stop_pct = 0.015
    else:
        stop_pct = 0.012
    if snapshot.liquidity_usd and snapshot.liquidity_usd < 100_000:
        stop_pct = min(stop_pct, 0.012)
        conditions.append("stop tightened for thinner liquidity")
    max_size_by_risk = config.max_risk_per_trade_usdt / stop_pct
    if size > max_size_by_risk:
        size = max(1.0, float(int(max_size_by_risk)))
        conditions.append("size reduced to respect 0.50 USDT max trade risk")
    target_pct = round(min(0.045, max(0.03, stop_pct * 2.2)), 4)
    conditions.append("small-profit target; modeled round-trip costs reserved")

    conditions.extend(
        [
            "PAPER execution only; no wallet, signing or live order path",
            "no averaging down",
            "revalidate quote freshness before any Stage 3 simulated entry",
        ]
    )
    return {
        "verdict": "APPROVE",
        "status": "RISK APPROVED",
        "qualified_paper_signal": True,
        "size_usdt": round(size, 4),
        "stop_pct": stop_pct,
        "target_pct": target_pct,
        "max_risk_usdt": round(size * stop_pct, 4),
        "modeled_slippage_pct": slippage,
        "reasons": [],
        "conditions": conditions,
        "veto_final": True,
    }
