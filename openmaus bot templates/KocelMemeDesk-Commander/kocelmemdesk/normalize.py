from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .config import Config
from .models import TokenSnapshot, iso, parse_iso, utcnow

STABLE_MINTS = {
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
    "So11111111111111111111111111111111111111112",  # wrapped SOL
}


def _num(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> Optional[int]:
    value_num = _num(value)
    return int(value_num) if value_num is not None else None


def _ms_to_iso(value: Any) -> Optional[str]:
    number = _num(value)
    if number is None or number <= 0:
        return None
    try:
        return iso(datetime.fromtimestamp(number / 1000.0, tz=timezone.utc))
    except (OverflowError, OSError, ValueError):
        return None


def discovery_record(
    mint: str,
    chain: str,
    source: str,
    observed_at: str,
    url: Optional[str] = None,
    raw: Optional[Dict[str, Any]] = None,
    pumpfun_origin: str = "unverified",
) -> Dict[str, Any]:
    """Minimal, honest observation for sources without market metrics."""
    return TokenSnapshot(
        mint=mint,
        chain=chain,
        pair_address=None,
        symbol=None,
        name=None,
        observed_at=observed_at,
        source=source,
        source_url=url,
        pumpfun_origin=pumpfun_origin,
        data_flags=["discovery_only", "market_metrics_not_yet_observed"],
        source_record=raw or {},
    ).to_dict()


def normalize_pumpfun_coin(row: Dict[str, Any], source: str, config: Config) -> Optional[TokenSnapshot]:
    """Normalize an official Pump.fun launch record without inventing market data."""
    mint = row.get("mint")
    chain_id = str(row.get("chain_id") or "")
    if not mint or (chain_id and not chain_id.startswith("solana:")):
        return None
    created_at = _ms_to_iso(row.get("created_timestamp"))
    age_seconds = None
    if created_at:
        created_dt = parse_iso(created_at)
        if created_dt:
            age_seconds = max(0, int((utcnow() - created_dt).total_seconds()))

    risk_flags: list[str] = []
    if row.get("is_banned"):
        risk_flags.append("PUMPFUN_BANNED")
    if row.get("nsfw"):
        risk_flags.append("PUMPFUN_NSFW")
    verdict = row.get("security_verdict") or {}
    verdict_name = str(verdict.get("verdict") or "").lower()
    if verdict_name == "block":
        risk_flags.append("PUMPFUN_SECURITY_BLOCK")
    elif not verdict_name or verdict_name == "unknown":
        risk_flags.append("PUMPFUN_SECURITY_UNKNOWN")

    return TokenSnapshot(
        mint=mint,
        chain=config.chain,
        pair_address=None,
        symbol=row.get("symbol"),
        name=row.get("name"),
        observed_at=iso(utcnow()),
        source=source,
        source_url=f"https://pump.fun/coin/{mint}",
        dex="pumpfun",
        quote_mint=row.get("quote_mint"),
        quote_symbol="SOL",
        market_cap_usd=_num(row.get("usd_market_cap") or row.get("market_cap_usd")),
        fdv_usd=_num(row.get("usd_market_cap") or row.get("market_cap_usd")),
        liquidity_usd=_num(row.get("canonical_pool_liquidity_usd")),
        pair_created_at=created_at,
        age_seconds=age_seconds,
        age_source="pumpfun_created_timestamp",
        freshness_seconds=0,
        risk_flags=risk_flags,
        data_flags=[
            "PUMPFUN_OFFICIAL_LAUNCH",
            "MARKET_METRICS_REQUIRE_DEXSCREENER_ENRICHMENT",
            "M1_CHANGE_UNAVAILABLE_AT_SOURCE",
            "M5_VOLUME_UNAVAILABLE_AT_SOURCE",
            "BUY_SELL_COUNTS_UNAVAILABLE_AT_SOURCE",
        ],
        pumpfun_origin="official-api",
        source_record=row,
    )


def normalize_dex_pair(pair: Dict[str, Any], source: str, config: Config) -> Optional[TokenSnapshot]:
    if not isinstance(pair, dict) or str(pair.get("chainId", "")).lower() != config.chain:
        return None
    base = pair.get("baseToken") or {}
    quote = pair.get("quoteToken") or {}
    mint = base.get("address")
    if not mint or mint in STABLE_MINTS:
        return None

    observed_at = iso(utcnow())
    created_at = _ms_to_iso(pair.get("pairCreatedAt"))
    age_seconds: Optional[int] = None
    age_source: Optional[str] = None
    if created_at:
        created_dt = parse_iso(created_at)
        if created_dt:
            age_seconds = max(0, int((utcnow() - created_dt).total_seconds()))
            age_source = "pair_created_at"

    txns = pair.get("txns") or {}
    volume = pair.get("volume") or {}
    price_change = pair.get("priceChange") or {}
    liquidity = pair.get("liquidity") or {}
    m5 = txns.get("m5") or {}
    h1 = txns.get("h1") or {}
    h24 = txns.get("h24") or {}

    data_flags: list[str] = []
    risk_flags: list[str] = []
    if price_change.get("m1") is None:
        data_flags.append("M1_CHANGE_UNAVAILABLE_AT_SOURCE")
    if _int(m5.get("buys")) is not None and _int(m5.get("sells")) == 0:
        risk_flags.append("ONE_SIDED_5M_FLOW")
    if _num(volume.get("m5")) is None:
        data_flags.append("M5_VOLUME_MISSING")

    dex_id = str(pair.get("dexId") or "").lower()
    pumpfun_origin = "pumpfun-origin-proxy" if "pumpswap" in dex_id else "unverified"
    if pumpfun_origin == "pumpfun-origin-proxy":
        data_flags.append("PUMPFUN_ORIGIN_PROXY_UNVERIFIED")

    return TokenSnapshot(
        mint=mint,
        chain=config.chain,
        pair_address=pair.get("pairAddress"),
        symbol=base.get("symbol"),
        name=base.get("name"),
        observed_at=observed_at,
        source=source,
        source_url=pair.get("url"),
        dex=pair.get("dexId"),
        quote_mint=quote.get("address"),
        quote_symbol=quote.get("symbol"),
        price_usd=_num(pair.get("priceUsd")),
        price_native=_num(pair.get("priceNative")),
        change_m1_pct=_num(price_change.get("m1")),
        change_m5_pct=_num(price_change.get("m5")),
        change_h1_pct=_num(price_change.get("h1")),
        change_h6_pct=_num(price_change.get("h6")),
        change_h24_pct=_num(price_change.get("h24")),
        volume_m5_usd=_num(volume.get("m5")),
        volume_h1_usd=_num(volume.get("h1")),
        volume_h6_usd=_num(volume.get("h6")),
        volume_h24_usd=_num(volume.get("h24")),
        buys_m5=_int(m5.get("buys")),
        sells_m5=_int(m5.get("sells")),
        buys_h1=_int(h1.get("buys")),
        sells_h1=_int(h1.get("sells")),
        buys_h24=_int(h24.get("buys")),
        sells_h24=_int(h24.get("sells")),
        unique_buyers_m5=None,
        liquidity_usd=_num(liquidity.get("usd")),
        market_cap_usd=_num(pair.get("marketCap")),
        fdv_usd=_num(pair.get("fdv")),
        pair_created_at=created_at,
        age_seconds=age_seconds,
        age_source=age_source,
        freshness_seconds=0,
        risk_flags=risk_flags,
        data_flags=data_flags,
        pumpfun_origin=pumpfun_origin,
        source_record=pair,
    )
