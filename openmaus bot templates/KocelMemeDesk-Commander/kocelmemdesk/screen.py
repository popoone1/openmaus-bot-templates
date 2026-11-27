from __future__ import annotations

from typing import Any, Dict, Optional

from .config import Config
from .models import ScreenResult, TokenSnapshot, parse_iso, utcnow


def estimate_slippage_pct(config: Config, liquidity_usd: Optional[float]) -> Optional[float]:
    """Conservative modeled slippage for a standard 5 USDT paper order.

    This is a model, not a quote. Jupiter quote data is used separately when
    available; missing quotes are never replaced with fabricated prices.
    """
    if liquidity_usd is None or liquidity_usd <= 0:
        return None
    notional = config.standard_position_usdt
    impact = (notional / liquidity_usd) * 100.0 * 3.0
    return round(min(100.0, max(0.25, impact)), 4)


def screen_snapshot(
    snapshot: TokenSnapshot,
    config: Config,
    execution: Optional[Dict[str, Any]] = None,
    controls: Optional[Dict[str, Any]] = None,
) -> ScreenResult:
    reasons: list[str] = []
    flags: list[str] = list(snapshot.data_flags)
    metrics: Dict[str, Any] = {
        "age_seconds": snapshot.age_seconds,
        "liquidity_usd": snapshot.liquidity_usd,
        "volume_m5_usd": snapshot.volume_m5_usd,
        "buys_m5": snapshot.buys_m5,
        "sells_m5": snapshot.sells_m5,
        "change_m5_pct": snapshot.change_m5_pct,
        "unique_buyers_m5": snapshot.unique_buyers_m5,
    }

    if snapshot.chain != config.chain:
        reasons.append("NON_SOLANA_CHAIN")

    observed = parse_iso(snapshot.observed_at)
    if observed is None:
        reasons.append("OBSERVATION_TIME_MISSING")
        freshness = None
    else:
        freshness = int((utcnow() - observed).total_seconds())
        metrics["freshness_seconds"] = freshness
        if freshness < -5 or freshness > config.max_data_age_seconds:
            reasons.append("STALE_OR_FUTURE_DATA")

    if snapshot.age_seconds is None:
        reasons.append("AGE_MISSING")
    elif snapshot.age_seconds < config.min_age_seconds:
        reasons.append("TOO_NEW")
    elif snapshot.age_seconds > config.max_age_seconds:
        reasons.append("TOO_OLD")

    if snapshot.liquidity_usd is None or snapshot.liquidity_usd < config.min_liquidity_usd:
        reasons.append("LIQUIDITY_BELOW_MINIMUM")
    if snapshot.volume_m5_usd is None or snapshot.volume_m5_usd < config.min_volume_m5_usd:
        reasons.append("VOLUME_M5_BELOW_MINIMUM")
    if snapshot.buys_m5 is None:
        reasons.append("BUY_COUNT_MISSING")
    elif snapshot.buys_m5 < config.min_buyers_m5:
        reasons.append("INSUFFICIENT_BUYER_PARTICIPATION")
    if snapshot.sells_m5 is None:
        flags.append("SELL_COUNT_UNAVAILABLE")
    if snapshot.price_usd is None or snapshot.price_usd <= 0:
        reasons.append("PRICE_MISSING")

    if snapshot.unique_buyers_m5 is None:
        flags.append("UNIQUE_BUYERS_UNAVAILABLE_AT_SOURCE")

    modeled_slippage = estimate_slippage_pct(config, snapshot.liquidity_usd)
    metrics["modeled_slippage_pct"] = modeled_slippage
    metrics["slippage_basis"] = "conservative_model"
    if modeled_slippage is not None and modeled_slippage > 8.0:
        flags.append("HIGH_MODELED_SLIPPAGE")

    if execution is None:
        flags.append("JUPITER_QUOTE_NOT_CHECKED")
    elif not execution.get("available"):
        flags.append("JUPITER_QUOTE_UNAVAILABLE")
    elif not execution.get("sell_route_verified"):
        flags.append("SELL_ROUTE_UNVERIFIED")

    if controls is None:
        flags.append("MINT_CONTROLS_UNVERIFIED")
    elif not controls.get("available"):
        flags.append("MINT_CONTROLS_UNAVAILABLE")
    else:
        flags.extend(controls.get("flags", []))

    flags.extend(snapshot.risk_flags)
    return ScreenResult(passed=not reasons, reasons=reasons, flags=flags, metrics=metrics)
