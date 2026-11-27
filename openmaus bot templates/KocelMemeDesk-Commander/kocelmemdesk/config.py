from __future__ import annotations

import math
import os
import sqlite3
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Dict


UTC_NOW_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


@dataclass(frozen=True)
class Config:
    """Single shared source of truth for Stage 2 intelligence and Stage 3 paper execution.

    Configuration may only be changed by the user. Nothing in this module can
    enable live trading or raise the deployment/risk limits. All agents read
    this same configuration and the same SQLite database.
    """

    mode: str = "PAPER"
    live_trading: str = "LOCKED"
    chain: str = "solana"

    db_path: str = "data/kocelmemdesk.db"
    log_path: str = "logs/desk.log"

    scan_interval_seconds: int = 60
    request_timeout_seconds: float = 8.0
    request_retries: int = 2
    retry_backoff_seconds: float = 0.35
    min_request_interval_seconds: float = 0.12
    max_source_records: int = 180
    # Source health is judged only from observations seen in this window so a
    # retired endpoint cannot keep a healthy group marked DEGRADED forever.
    source_freshness_seconds: int = 300

    # Discovery
    dex_boost_top_url: str = "https://api.dexscreener.com/token-boosts/top/v1"
    dex_boost_latest_url: str = "https://api.dexscreener.com/token-boosts/latest/v1"
    dex_profiles_url: str = "https://api.dexscreener.com/token-profiles/latest/v1"
    dex_search_url: str = "https://api.dexscreener.com/latest/dex/search"
    dex_tokens_url: str = "https://api.dexscreener.com/tokens/v1/solana"
    dex_token_batch_size: int = 30
    dex_search_terms: tuple[str, ...] = ("pump", "memecoin", "solana new")

    # Pump.fun official endpoints. Both are live /coins views with different
    # sorts: newest launches and most recently traded coins. The old
    # /coins/latest path returned 404 and is no longer queried.
    pump_fun_urls: tuple[str, ...] = (
        "https://frontend-api-v3.pump.fun/coins?sort=created_timestamp",
        "https://frontend-api-v3.pump.fun/coins?sort=last_trade_timestamp",
    )
    pump_fun_timeout_seconds: float = 4.0
    pump_fun_params: Dict[str, Any] = field(
        default_factory=lambda: {"limit": 50, "order": "desc"}
    )

    # Jupiter execution reference (quote only, never transaction submission)
    jupiter_quote_url: str = "https://lite-api.jup.ag/swap/v1/quote"
    usdc_mint: str = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
    sol_mint: str = "So11111111111111111111111111111111111111112"
    quote_notional_usdc: float = 5.0
    slippage_bps: int = 100
    max_jupiter_checks_per_cycle: int = 15

    # Solana RPC for on-chain mint authority checks
    solana_rpc_urls: tuple[str, ...] = ("https://api.mainnet-beta.solana.com",)
    max_rpc_checks_per_cycle: int = 15

    # Screening thresholds
    min_age_seconds: int = 60
    max_age_seconds: int = 172_800
    min_liquidity_usd: float = 10_000.0
    min_volume_m5_usd: float = 2_000.0
    min_buyers_m5: int = 2
    max_data_age_seconds: int = 120
    max_watchlist_size: int = 50
    max_signals_per_cycle: int = 20
    signal_cooldown_seconds: int = 300
    signal_expiry_seconds: int = 300

    # Analyst / Risk. 70/100 makes a candidate eligible for review only;
    # it never authorizes a trade. Scores 60-69 are flagged but rejected.
    trading_style: str = "ACTIVE_AGGRESSIVE"
    score_threshold: int = 70
    watch_score_floor: int = 55
    max_chase_change_pct: float = 15.0
    virtual_capital_usdt: float = 100.0
    standard_position_usdt: float = 5.0
    max_deployed_usdt: float = 50.0
    reserve_usdt: float = 50.0
    max_open_positions: int = 10
    max_risk_per_trade_usdt: float = 0.50
    # Stage 4: averaging down and loss-recovery sizing are explicitly disabled.
    averaging_down_enabled: bool = False
    increase_size_after_loss_enabled: bool = False
    operational_daily_loss_usdt: float = 5.0
    hard_daily_loss_usdt: float = 10.0

    # Stage 3 shared paper engine. All values are modeled paper parameters;
    # none of them can enable live trading.
    fee_bps: float = 5.0
    slippage_model_multiplier: float = 1.0
    max_price_impact_pct: float = 8.0
    simulated_latency_ms: int = 250
    simulated_fill_failure_rate: float = 0.02
    simulated_partial_fill_rate: float = 0.0
    simulated_partial_fill_fraction: float = 0.60
    max_entries_per_cycle: int = 5
    # Small-profit mode: targets stay above modeled round-trip costs but close
    # quickly instead of waiting for large memecoin moves.
    profit_quick_pct: float = 0.03
    profit_standard_pct: float = 0.035
    profit_strong_pct: float = 0.045
    profit_strong_m5_threshold_pct: float = 8.0
    trailing_activation_pct: float = 0.015
    trailing_distance_pct: float = 0.006
    trailing_tighten_distance_pct: float = 0.003
    time_exit_minutes: int = 10
    stale_position_data_seconds: int = 180
    # A fresh setup after a completed trade may re-enter sooner in Stage 4.
    reentry_cooldown_seconds: int = 180
    liquidity_deterioration_factor: float = 0.5
    momentum_deterioration_pct: float = -5.0
    emergency_close_on_hard_limit: bool = True

    def __post_init__(self) -> None:
        if self.mode != "PAPER" or self.live_trading != "LOCKED":
            raise ValueError("KocelMemeDesk is PAPER-only; live trading is LOCKED.")

    # Editable Stage 3 simulation parameters. MODE, LIVE_TRADING, capital and
    # loss limits are deliberately not editable here; only the user may change
    # those in the shared configuration source.
    _STAGE3_ENV_FLOAT: ClassVar[Dict[str, str]] = {
        "KMD_FEE_BPS": "fee_bps",
        "KMD_SLIPPAGE_MODEL_MULTIPLIER": "slippage_model_multiplier",
        "KMD_MAX_PRICE_IMPACT_PCT": "max_price_impact_pct",
        "KMD_PROFIT_QUICK_PCT": "profit_quick_pct",
        "KMD_PROFIT_STANDARD_PCT": "profit_standard_pct",
        "KMD_PROFIT_STRONG_PCT": "profit_strong_pct",
        "KMD_TRAILING_ACTIVATION_PCT": "trailing_activation_pct",
        "KMD_TRAILING_DISTANCE_PCT": "trailing_distance_pct",
    }
    _STAGE3_ENV_INT: ClassVar[Dict[str, str]] = {
        "KMD_MAX_ENTRIES_PER_CYCLE": "max_entries_per_cycle",
        "KMD_SIMULATED_LATENCY_MS": "simulated_latency_ms",
        "KMD_TIME_EXIT_MINUTES": "time_exit_minutes",
        "KMD_REENTRY_COOLDOWN_SECONDS": "reentry_cooldown_seconds",
        "KMD_SCORE_THRESHOLD": "score_threshold",
        "KMD_WATCH_SCORE_FLOOR": "watch_score_floor",
        "KMD_MAX_SIGNALS_PER_CYCLE": "max_signals_per_cycle",
    }

    # User-editable desk settings are persisted in the shared database's meta
    # table so the dashboard, CLI, loop and every agent read identical values.
    # Environment variables remain the bootstrap defaults; saved UI values win.
    _DB_SETTING_TYPES: ClassVar[Dict[str, str]] = {
        "scan_interval_seconds": "int",
        "score_threshold": "int",
        "virtual_capital_usdt": "float",
        "standard_position_usdt": "float",
        "max_deployed_usdt": "float",
        "reserve_usdt": "float",
    }

    @classmethod
    def _apply_db_overrides(cls, db_path: str, data: Dict[str, Any]) -> None:
        path = Path(db_path).resolve()
        if not path.exists():
            return
        uri = "file:" + urllib.parse.quote(path.as_posix(), safe="/:") + "?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=2)
            try:
                rows = conn.execute(
                    "SELECT key,value FROM meta WHERE key LIKE 'config.%'"
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            return
        for key, raw in rows:
            field_name = str(key or "").removeprefix("config.")
            kind = cls._DB_SETTING_TYPES.get(field_name)
            if kind is None or raw is None or raw == "":
                continue
            try:
                value: Any = int(str(raw)) if kind == "int" else float(str(raw))
            except (TypeError, ValueError):
                continue
            if isinstance(value, float) and not math.isfinite(value):
                continue
            data[field_name] = value

    @classmethod
    def from_env(cls, base_dir: str | os.PathLike[str] | None = None) -> "Config":
        root = Path(base_dir) if base_dir else Path.cwd()
        data: Dict[str, Any] = {
            "db_path": os.getenv("KMD_DB_PATH", str(root / "data" / "kocelmemdesk.db")),
            "log_path": os.getenv("KMD_LOG_PATH", str(root / "logs" / "desk.log")),
        }
        interval = os.getenv("KMD_SCAN_INTERVAL_SECONDS")
        if interval:
            data["scan_interval_seconds"] = int(interval)
        for env_name, field_name in cls._STAGE3_ENV_FLOAT.items():
            value = os.getenv(env_name)
            if value is not None and value != "":
                data[field_name] = float(value)
        for env_name, field_name in cls._STAGE3_ENV_INT.items():
            value = os.getenv(env_name)
            if value is not None and value != "":
                data[field_name] = int(value)
        emergency = os.getenv("KMD_EMERGENCY_CLOSE_ON_HARD_LIMIT")
        if emergency is not None and emergency != "":
            data["emergency_close_on_hard_limit"] = emergency.strip().lower() in {
                "1", "true", "yes", "on"
            }
        cls._apply_db_overrides(str(data["db_path"]), data)
        return cls(**data)

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)
