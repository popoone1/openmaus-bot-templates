from __future__ import annotations

from typing import Any, Dict, List, Optional

from .config import Config
from .models import TokenSnapshot
from .screen import ScreenResult, estimate_slippage_pct

CRITICAL_FLAGS = {
    "MINT_AUTHORITY_PRESENT",
    "FREEZE_AUTHORITY_PRESENT",
    "SELL_ROUTE_UNVERIFIED",
    "JUPITER_QUOTE_UNAVAILABLE",
    "HIGH_MODELED_SLIPPAGE",
    "MINT_CONTROLS_UNAVAILABLE",
}
MAJOR_FLAGS = CRITICAL_FLAGS | {
    "JUPITER_QUOTE_NOT_CHECKED",
    "MINT_CONTROLS_UNVERIFIED",
    "ONE_SIDED_5M_FLOW",
}


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def _momentum(snapshot: TokenSnapshot) -> tuple[float, List[str]]:
    notes: List[str] = []
    m5 = snapshot.change_m5_pct
    h1 = snapshot.change_h1_pct
    if m5 is None:
        return 0.0, ["5m price change unavailable"]
    # Small-profit mode rewards moderate 2-10% moves; larger moves are capped
    # and then screened by the lower do-not-chase threshold in Config.
    score = _clamp((m5 / 10.0) * 25.0, 0.0, 25.0)
    if m5 <= 0:
        score = 0.0
        notes.append("5m momentum is not positive")
    if snapshot.change_m1_pct is None:
        score = min(score, 22.0)
        notes.append("1m confirmation unavailable at source")
    if h1 is not None and m5 > h1:
        score = min(score + 2.0, 25.0)
        notes.append("5m move is accelerating versus 1h")
    if m5 > 25.0:
        score -= 8.0
        notes.append("move is extended; no chasing")
    return _clamp(score), notes


def _volume_surge(snapshot: TokenSnapshot) -> tuple[float, List[str]]:
    notes: List[str] = []
    m5 = snapshot.volume_m5_usd
    if m5 is None or m5 <= 0:
        return 0.0, ["5m volume unavailable"]
    baseline = None
    basis = "unavailable"
    if snapshot.volume_h1_usd and snapshot.volume_h1_usd > 0:
        baseline = snapshot.volume_h1_usd / 12.0
        basis = "h1/12"
    elif snapshot.volume_h24_usd and snapshot.volume_h24_usd > 0:
        baseline = snapshot.volume_h24_usd / 288.0
        basis = "h24/288"
    if baseline is None or baseline <= 0:
        return 8.0, ["volume baseline unavailable"]
    ratio = m5 / baseline
    score = _clamp((ratio / 4.0) * 22.0, 0.0, 22.0)
    if snapshot.volume_h1_usd and snapshot.volume_h24_usd:
        h1_baseline = snapshot.volume_h24_usd / 24.0
        if h1_baseline > 0 and snapshot.volume_h1_usd > h1_baseline * 1.5:
            score = _clamp(score + 3.0, 0.0, 25.0)
            notes.append("1h volume is elevated versus 24h baseline")
    notes.insert(0, f"5m volume {ratio:.2f}x {basis} baseline")
    return _clamp(score), notes


def _buyer_activity(snapshot: TokenSnapshot) -> tuple[float, List[str]]:
    notes: List[str] = []
    buys = snapshot.buys_m5
    if buys is None or buys <= 0:
        return 0.0, ["5m buy count unavailable or zero"]
    score = _clamp((buys / 20.0) * 10.0, 0.0, 10.0)
    if snapshot.sells_m5 is not None and snapshot.sells_m5 > 0:
        ratio = buys / max(1, snapshot.sells_m5)
        score += _clamp((ratio / 3.0) * 6.0, 0.0, 6.0)
        notes.append(f"buy/sell ratio {ratio:.2f}")
    else:
        notes.append("sell count unavailable; buy/sell balance cannot be verified")
    if snapshot.unique_buyers_m5 is not None:
        score += _clamp((snapshot.unique_buyers_m5 / 10.0) * 4.0, 0.0, 4.0)
    else:
        score = min(score, 16.0)
        notes.append("unique buyers unavailable at source")
    notes.insert(0, f"{buys} buys in 5m")
    return _clamp(score), notes


def _setup(snapshot: TokenSnapshot, history: List[Dict[str, Any]], config: Config) -> tuple[float, str, bool, List[str]]:
    notes: List[str] = []
    price = snapshot.price_usd
    if price is None or price <= 0:
        return 0.0, "NONE", False, ["price unavailable"]
    prior = [
        _num(row.get("price_usd"))
        for row in history
        if row.get("observed_at") != snapshot.observed_at and _num(row.get("price_usd")) is not None
    ]
    prior_high = max(prior) if prior else None
    prior_low = min(prior) if prior else None

    chase = bool(snapshot.change_m5_pct is not None and snapshot.change_m5_pct > config.max_chase_change_pct)
    if prior_high and price > prior_high * 1.08:
        chase = True
        notes.append("price is more than 8% above observed range high")

    volume_ratio = None
    if snapshot.volume_m5_usd and snapshot.volume_h1_usd:
        baseline = snapshot.volume_h1_usd / 12.0
        volume_ratio = snapshot.volume_m5_usd / baseline if baseline > 0 else None

    if chase:
        return 2.0, "DO_NOT_CHASE", True, notes
    if prior_high and prior_low and price > prior_high * 1.02 and (volume_ratio or 0) >= 1.4:
        notes.insert(0, "clean range breakout with volume confirmation")
        return 15.0, "BREAKOUT", False, notes
    if prior_high and prior_low and price < prior_high * 0.95 and price >= prior_low * 0.98:
        if (snapshot.buys_m5 or 0) >= config.min_buyers_m5 and (snapshot.change_m5_pct or -1) > -5:
            notes.insert(0, "pullback holding observed support with buyers present")
            return 12.0, "PULLBACK_HOLD", False, notes
    if snapshot.change_m5_pct is not None and snapshot.change_m5_pct > 0:
        notes.insert(0, "continuation context, no confirmed range break")
        return 8.0, "CONTINUATION", False, notes
    return 3.0, "NONE", False, notes


def _execution_quality(snapshot: TokenSnapshot, config: Config, reference: Dict[str, Any]) -> tuple[float, List[str]]:
    notes: List[str] = []
    liquidity = snapshot.liquidity_usd
    if liquidity is None:
        return 0.0, ["liquidity unavailable"]
    if liquidity >= 1_000_000:
        score = 8.0
    elif liquidity >= 250_000:
        score = 7.0
    elif liquidity >= 100_000:
        score = 6.0
    elif liquidity >= 50_000:
        score = 5.0
    else:
        score = 4.0
    execution = reference.get("execution") or {}
    if execution.get("available"):
        score += 3.0
        notes.append("Jupiter buy quote observed")
        if execution.get("sell_route_verified"):
            score += 3.0
            notes.append("Jupiter sell route verified by reverse quote")
        if (execution.get("buy_route_hops") or 99) <= 3:
            score += 1.0
    else:
        notes.append("Jupiter quote unavailable; no simulated quote substituted")
    slippage = estimate_slippage_pct(config, liquidity)
    if slippage is not None:
        notes.append(f"conservative modeled slippage {slippage}%")
        if slippage > 8.0:
            score -= 4.0
        elif slippage > 3.0:
            score -= 2.0
    return _clamp(score, 0.0, 15.0), notes


def _num(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def analyze(
    snapshot: TokenSnapshot,
    screen: ScreenResult,
    history: List[Dict[str, Any]],
    reference: Dict[str, Any],
    config: Config,
) -> Dict[str, Any]:
    flags = set(screen.flags)
    controls = reference.get("controls") or {}
    if not controls.get("available"):
        flags.add("MINT_CONTROLS_UNAVAILABLE")
    flags.update(controls.get("flags", []))

    momentum, momentum_notes = _momentum(snapshot)
    volume, volume_notes = _volume_surge(snapshot)
    buyers, buyer_notes = _buyer_activity(snapshot)
    setup_score, setup, do_not_chase, setup_notes = _setup(snapshot, history, config)
    execution_score, execution_notes = _execution_quality(snapshot, config, reference)
    total = int(round(momentum + volume + buyers + setup_score + execution_score))

    risks: List[str] = sorted(flags)
    rationale = momentum_notes + volume_notes + buyer_notes + setup_notes + execution_notes
    critical = sorted(flags & CRITICAL_FLAGS)
    if do_not_chase:
        critical.append("DO_NOT_CHASE")
    if snapshot.liquidity_usd is not None and snapshot.liquidity_usd < 10_000:
        critical.append("CRITICAL_LIQUIDITY")

    if critical:
        verdict = "REJECT"
        reason = "critical safety rejection overrides score: " + ", ".join(critical)
    elif do_not_chase:
        verdict = "REJECT"
        reason = "do-not-chase rule triggered"
    elif total >= config.score_threshold and not (flags & MAJOR_FLAGS):
        verdict = "BUY CANDIDATE"
        reason = f"score >= {config.score_threshold} with no major safety flags"
    elif total >= config.watch_score_floor:
        verdict = "WATCH"
        reason = "promising but not ready for Risk Manager review"
    else:
        verdict = "REJECT"
        reason = "score below threshold or setup insufficient"

    return {
        "status": verdict,
        "score": total,
        "components": {
            "momentum": round(momentum, 2),
            "volume_surge": round(volume, 2),
            "buyer_activity": round(buyers, 2),
            "breakout_or_continuation": round(setup_score, 2),
            "execution_quality": round(execution_score, 2),
        },
        "setup": setup,
        "do_not_chase": do_not_chase,
        "critical_flags": critical,
        "flags": risks,
        "rationale": rationale,
        "reason": reason,
        "eligible_for_risk_review": verdict == "BUY CANDIDATE",
    }
