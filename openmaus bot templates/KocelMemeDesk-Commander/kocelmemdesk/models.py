from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str | None) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


@dataclass
class SourceStatus:
    source: str
    endpoint: str
    ok: bool
    status_code: Optional[int] = None
    latency_ms: Optional[int] = None
    error: Optional[str] = None
    record_count: int = 0
    observed_at: str = field(default_factory=lambda: iso(utcnow()))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TokenSnapshot:
    """Normalized market snapshot. Missing source fields stay None."""

    mint: str
    chain: str
    pair_address: Optional[str]
    symbol: Optional[str]
    name: Optional[str]
    observed_at: str
    source: str
    source_url: Optional[str] = None
    dex: Optional[str] = None
    quote_mint: Optional[str] = None
    quote_symbol: Optional[str] = None
    price_usd: Optional[float] = None
    price_native: Optional[float] = None
    change_m1_pct: Optional[float] = None
    change_m5_pct: Optional[float] = None
    change_h1_pct: Optional[float] = None
    change_h6_pct: Optional[float] = None
    change_h24_pct: Optional[float] = None
    volume_m5_usd: Optional[float] = None
    volume_h1_usd: Optional[float] = None
    volume_h6_usd: Optional[float] = None
    volume_h24_usd: Optional[float] = None
    buys_m5: Optional[int] = None
    sells_m5: Optional[int] = None
    buys_h1: Optional[int] = None
    sells_h1: Optional[int] = None
    buys_h24: Optional[int] = None
    sells_h24: Optional[int] = None
    unique_buyers_m5: Optional[int] = None
    liquidity_usd: Optional[float] = None
    market_cap_usd: Optional[float] = None
    fdv_usd: Optional[float] = None
    pair_created_at: Optional[str] = None
    age_seconds: Optional[int] = None
    age_source: Optional[str] = None
    freshness_seconds: Optional[int] = None
    risk_flags: List[str] = field(default_factory=list)
    data_flags: List[str] = field(default_factory=list)
    pumpfun_origin: str = "unverified"
    source_record: Dict[str, Any] = field(default_factory=dict)

    @property
    def signal_key(self) -> str:
        return f"{self.chain}:{self.mint}:{self.pair_address or 'na'}"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "TokenSnapshot":
        allowed = cls.__dataclass_fields__
        return cls(**{k: v for k, v in payload.items() if k in allowed})


@dataclass
class ScreenResult:
    passed: bool
    reasons: List[str] = field(default_factory=list)
    flags: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Signal:
    signal_id: str
    mint: str
    pair_address: Optional[str]
    chain: str
    symbol: Optional[str]
    source: str
    status: str
    created_at: str
    updated_at: str
    expires_at: str
    score: Optional[int] = None
    snapshot: Dict[str, Any] = field(default_factory=dict)
    screen: Dict[str, Any] = field(default_factory=dict)
    analyst: Dict[str, Any] = field(default_factory=dict)
    risk: Dict[str, Any] = field(default_factory=dict)
    qualified_paper_signal: bool = False
    reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "Signal":
        allowed = cls.__dataclass_fields__
        return cls(**{k: v for k, v in payload.items() if k in allowed})


@dataclass
class CycleReport:
    cycle: int
    session_id: str
    started_at: str
    completed_at: str
    duration_ms: int
    discovery_records: int
    tokens_seen: int
    solana_pairs: int
    screened_in: int
    analyst_verdicts: Dict[str, int]
    risk_decisions: Dict[str, int]
    qualified_signals: int
    rejected_signals: int
    expired_signals: int
    watchlist_size: int
    source_status: List[SourceStatus]
    errors: List[str]
    notes: List[str]
    mode: str = "PAPER"
    live_trading: str = "LOCKED"
    entries_opened: int = 0

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["source_status"] = [s.to_dict() if isinstance(s, SourceStatus) else s for s in self.source_status]
        return payload

    def json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)


@dataclass
class HandoffEnvelope:
    session_id: str
    cycle: int
    sender: str
    recipient: str
    message_type: str
    payload: Dict[str, Any]
    ts: str = field(default_factory=lambda: iso(utcnow()))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "cycle": self.cycle,
            "ts": self.ts,
            "from": self.sender,
            "to": self.recipient,
            "type": self.message_type,
            "payload": self.payload,
        }


@dataclass
class AgentMessage:
    """Stage 4 structured report from one agent to Commander.

    Every handoff carries a cycle ID, token address/symbol, agent name, task,
    findings, decision, relevant market data, timestamp, requested next action
    and status. The complete trail is persisted in the shared database.
    """

    cycle_id: str
    cycle: int
    session_id: str
    token_address: Optional[str]
    token_symbol: Optional[str]
    agent: str
    task_assigned: str
    findings: Dict[str, Any]
    decision: str
    market_data: Dict[str, Any]
    timestamp: str
    next_requested_action: str
    status: str
    opportunity_id: Optional[str] = None
    sender: Optional[str] = None
    recipient: Optional[str] = None
    message_type: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
