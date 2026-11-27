from __future__ import annotations

import base64
import json
import struct
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import requests

from .config import Config
from .models import SourceStatus, iso, utcnow
from .normalize import discovery_record, normalize_dex_pair, normalize_pumpfun_coin


@dataclass
class HttpResult:
    ok: bool
    status_code: Optional[int]
    data: Any
    latency_ms: int
    error: Optional[str] = None


class HttpClient:
    """Rate-limited, retrying HTTP client that never raises on source failure."""

    def __init__(self, config: Config):
        self.config = config
        self.session = requests.Session()
        self.session.headers.update(
            {"User-Agent": "KocelMemeDesk/2.0 (paper-market-intelligence)", "Accept": "application/json"}
        )
        self._last_request: Dict[str, float] = {}
        self._lock = threading.Lock()

    def _throttle(self, url: str) -> None:
        host = urlparse(url).netloc
        with self._lock:
            last = self._last_request.get(host, 0.0)
            wait = self.config.min_request_interval_seconds - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            self._last_request[host] = time.monotonic()

    def request_json(
        self,
        method: str,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        payload: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> HttpResult:
        started = time.monotonic()
        last_error: Optional[str] = None
        last_status: Optional[int] = None
        for attempt in range(self.config.request_retries + 1):
            self._throttle(url)
            try:
                response = self.session.request(
                    method,
                    url,
                    params=params,
                    json=payload,
                    timeout=timeout or self.config.request_timeout_seconds,
                )
                last_status = response.status_code
                if response.status_code == 429 or response.status_code >= 500:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        delay = min(float(retry_after), 2.0) if retry_after else 0.0
                    except ValueError:
                        delay = 0.0
                    last_error = f"HTTP {response.status_code}: {response.text[:160]}"
                    if attempt < self.config.request_retries:
                        time.sleep(max(delay, self.config.retry_backoff_seconds * (2 ** attempt)))
                        continue
                    return HttpResult(False, response.status_code, None, self._ms(started), last_error)
                if response.status_code >= 400:
                    return HttpResult(
                        False,
                        response.status_code,
                        None,
                        self._ms(started),
                        f"HTTP {response.status_code}: {response.text[:160]}",
                    )
                try:
                    data = response.json()
                except ValueError as exc:
                    return HttpResult(False, response.status_code, None, self._ms(started), f"invalid JSON: {exc}")
                return HttpResult(True, response.status_code, data, self._ms(started), None)
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < self.config.request_retries:
                    time.sleep(self.config.retry_backoff_seconds * (2 ** attempt))
                    continue
        return HttpResult(False, last_status, None, self._ms(started), last_error or "request failed")

    @staticmethod
    def _ms(started: float) -> int:
        return int((time.monotonic() - started) * 1000)

    def get_json(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> HttpResult:
        return self.request_json("GET", url, params=params, timeout=timeout)

    def post_json(self, url: str, payload: Dict[str, Any]) -> HttpResult:
        return self.request_json("POST", url, payload=payload)


class DexScreenerClient:
    def __init__(self, config: Config, http: HttpClient):
        self.config = config
        self.http = http

    def discover(self) -> Tuple[List[Dict[str, Any]], List[SourceStatus]]:
        observations: List[Dict[str, Any]] = []
        statuses: List[SourceStatus] = []
        mints: List[str] = []

        endpoints = (
            ("dexscreener_boost_top", self.config.dex_boost_top_url, None),
            ("dexscreener_boost_latest", self.config.dex_boost_latest_url, None),
            ("dexscreener_profiles_latest", self.config.dex_profiles_url, None),
        )
        for name, url, params in endpoints:
            result = self.http.get_json(url, params)
            records = result.data if isinstance(result.data, list) else []
            count = 0
            for record in records:
                if not isinstance(record, dict) or str(record.get("chainId", "")).lower() != self.config.chain:
                    continue
                mint = record.get("tokenAddress")
                if not mint:
                    continue
                mints.append(mint)
                observations.append(
                    discovery_record(
                        mint=mint,
                        chain=self.config.chain,
                        source=name,
                        observed_at=iso(utcnow()),
                        url=record.get("url"),
                        raw={"boost": record},
                    )
                )
                count += 1
            statuses.append(
                SourceStatus(
                    source=name,
                    endpoint=url,
                    ok=result.ok,
                    status_code=result.status_code,
                    latency_ms=result.latency_ms,
                    error=result.error,
                    record_count=count,
                )
            )

        for term in self.config.dex_search_terms:
            name = f"dexscreener_search:{term}"
            result = self.http.get_json(self.config.dex_search_url, {"q": term})
            pairs = result.data.get("pairs", []) if isinstance(result.data, dict) else []
            count = 0
            for pair in pairs:
                snapshot = normalize_dex_pair(pair, source=name, config=self.config)
                if snapshot is None:
                    continue
                observations.append(snapshot.to_dict())
                mints.append(snapshot.mint)
                count += 1
            statuses.append(
                SourceStatus(
                    source=name,
                    endpoint=self.config.dex_search_url,
                    ok=result.ok,
                    status_code=result.status_code,
                    latency_ms=result.latency_ms,
                    error=result.error,
                    record_count=count,
                )
            )

        return observations, statuses

    def refresh_markets(self, mints: Iterable[str]) -> Tuple[List[Dict[str, Any]], List[SourceStatus]]:
        """Batch market refresh supplies pairCreatedAt, liquidity, txns and volume."""
        observations: List[Dict[str, Any]] = []
        statuses: List[SourceStatus] = []
        unique_mints = list(dict.fromkeys(mints))[: self.config.max_source_records]
        batches = [
            unique_mints[i : i + self.config.dex_token_batch_size]
            for i in range(0, len(unique_mints), self.config.dex_token_batch_size)
        ]
        for index, batch in enumerate(batches, start=1):
            url = f"{self.config.dex_tokens_url}/{','.join(batch)}"
            name = f"dexscreener_market_batch_{index}"
            result = self.http.get_json(url)
            pairs = result.data if isinstance(result.data, list) else []
            count = 0
            for pair in pairs:
                snapshot = normalize_dex_pair(pair, source=name, config=self.config)
                if snapshot is None:
                    continue
                observations.append(snapshot.to_dict())
                count += 1
            statuses.append(
                SourceStatus(
                    source=name,
                    endpoint=f"{self.config.dex_tokens_url}/<{len(batch)} mints>",
                    ok=result.ok,
                    status_code=result.status_code,
                    latency_ms=result.latency_ms,
                    error=result.error,
                    record_count=count,
                )
            )
        return observations, statuses


class PumpFunClient:
    """Attempts official Pump.fun launch APIs; reports degradation honestly."""

    def __init__(self, config: Config, http: HttpClient):
        self.config = config
        self.http = http

    def discover(self) -> Tuple[List[Dict[str, Any]], List[SourceStatus]]:
        observations: List[Dict[str, Any]] = []
        statuses: List[SourceStatus] = []
        for index, url in enumerate(self.config.pump_fun_urls, start=1):
            result = self.http.get_json(url, self.config.pump_fun_params, timeout=self.config.pump_fun_timeout_seconds)
            records: List[Dict[str, Any]] = []
            if isinstance(result.data, list):
                records = [row for row in result.data if isinstance(row, dict)]
            elif isinstance(result.data, dict):
                for key in ("coins", "data", "results"):
                    value = result.data.get(key)
                    if isinstance(value, list):
                        records = [row for row in value if isinstance(row, dict)]
                        break
            count = 0
            for row in records:
                snapshot = normalize_pumpfun_coin(row, source=f"pumpfun_official_{index}", config=self.config)
                if snapshot is None:
                    continue
                observations.append(snapshot.to_dict())
                count += 1
            statuses.append(
                SourceStatus(
                    source=f"pumpfun_official_{index}",
                    endpoint=url,
                    ok=result.ok and count > 0,
                    status_code=result.status_code,
                    latency_ms=result.latency_ms,
                    error=result.error or ("no usable launch records" if result.ok and count == 0 else None),
                    record_count=count,
                )
            )
        return observations, statuses


class JupiterClient:
    """Quote/routing reference only. Never builds or sends a transaction."""

    def __init__(self, config: Config, http: HttpClient):
        self.config = config
        self.http = http

    def quote(self, input_mint: str, output_mint: str, amount: int) -> Tuple[Optional[Dict[str, Any]], SourceStatus]:
        params = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": str(int(amount)),
            "slippageBps": str(self.config.slippage_bps),
        }
        result = self.http.get_json(self.config.jupiter_quote_url, params)
        data = result.data if isinstance(result.data, dict) else None
        status = SourceStatus(
            source="jupiter_quote",
            endpoint=f"{self.config.jupiter_quote_url}?{input_mint}->{output_mint}",
            ok=bool(result.ok and data and data.get("outAmount")),
            status_code=result.status_code,
            latency_ms=result.latency_ms,
            error=result.error or ("no outAmount in quote" if result.ok and not data else None),
            record_count=1 if result.ok and data else 0,
        )
        if not status.ok or data is None:
            return None, status
        return (
            {
                "input_mint": input_mint,
                "output_mint": output_mint,
                "in_amount": data.get("inAmount"),
                "out_amount": data.get("outAmount"),
                "other_amount_threshold": data.get("otherAmountThreshold"),
                "price_impact_pct": data.get("priceImpactPct"),
                "route_plan": data.get("routePlan"),
                "route_hops": len(data.get("routePlan") or []),
                "slippage_bps": data.get("slippageBps"),
                "observed_at": iso(utcnow()),
            },
            status,
        )

    def execution_reference(self, mint: str) -> Tuple[Dict[str, Any], List[SourceStatus]]:
        """Check a buy and expected sell path with 5 USDC reference quotes."""
        statuses: List[SourceStatus] = []
        buy_amount = int(self.config.quote_notional_usdc * 1_000_000)
        buy, buy_status = self.quote(self.config.usdc_mint, mint, buy_amount)
        statuses.append(buy_status)
        if not buy or not buy.get("out_amount"):
            return (
                {
                    "available": False,
                    "reason": "buy quote unavailable",
                    "sell_route_verified": False,
                    "quotes": {"buy": None, "sell": None},
                },
                statuses,
            )
        sell, sell_status = self.quote(mint, self.config.usdc_mint, int(buy["out_amount"]))
        statuses.append(sell_status)
        return (
            {
                "available": True,
                "sell_route_verified": bool(sell and sell.get("out_amount")),
                "buy_price_impact_pct": buy.get("price_impact_pct"),
                "sell_price_impact_pct": sell.get("price_impact_pct") if sell else None,
                "buy_route_hops": buy.get("route_hops"),
                "sell_route_hops": sell.get("route_hops") if sell else None,
                "quotes": {"buy": buy, "sell": sell},
                "reason": None if sell else "sell quote unavailable",
            },
            statuses,
        )


class SolanaRpcClient:
    """On-chain mint control checks. Unavailable checks remain unknown."""

    MINT_AUTHORITY_PRESENT = "MINT_AUTHORITY_PRESENT"
    FREEZE_AUTHORITY_PRESENT = "FREEZE_AUTHORITY_PRESENT"
    TOKEN_PROGRAMS = {
        "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    }

    def __init__(self, config: Config, http: HttpClient):
        self.config = config
        self.http = http

    def mint_control_flags(self, mint: str) -> Tuple[Dict[str, Any], SourceStatus]:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getAccountInfo",
            "params": [mint, {"encoding": "base64"}],
        }
        status: Optional[SourceStatus] = None
        for index, url in enumerate(self.config.solana_rpc_urls, start=1):
            result = self.http.post_json(url, payload)
            status = SourceStatus(
                source=f"solana_rpc_{index}",
                endpoint=url,
                ok=False,
                status_code=result.status_code,
                latency_ms=result.latency_ms,
                error=result.error,
                record_count=0,
            )
            if not result.ok or not isinstance(result.data, dict):
                continue
            if result.data.get("error"):
                status.error = json.dumps(result.data["error"])[:200]
                continue
            value = (result.data.get("result") or {}).get("value")
            if not value:
                status.error = "mint account not found"
                continue
            status.ok = True
            status.record_count = 1
            if value.get("owner") not in self.TOKEN_PROGRAMS:
                return {"available": False, "flags": [], "reason": "unexpected owner"}, status
            try:
                raw = base64.b64decode(value["data"][0])
                flags = self._parse_flags(raw)
                return {"available": True, "flags": flags, "reason": None}, status
            except (KeyError, IndexError, struct.error, ValueError) as exc:
                status.ok = False
                status.error = f"unexpected mint account layout: {exc}"
        return {"available": False, "flags": [], "reason": status.error if status else "RPC unavailable"}, status

    def _parse_flags(self, raw: bytes) -> List[str]:
        flags: List[str] = []
        if len(raw) < 82:
            raise ValueError(f"mint account too short: {len(raw)}")
        if struct.unpack_from("<I", raw, 0)[0] == 1:
            flags.append(self.MINT_AUTHORITY_PRESENT)
        if struct.unpack_from("<I", raw, 46)[0] == 1:
            flags.append(self.FREEZE_AUTHORITY_PRESENT)
        return flags


def collect_sources(
    config: Config, http: HttpClient, mints_for_reference: Optional[Iterable[str]] = None
) -> Tuple[List[Dict[str, Any]], List[SourceStatus], Dict[str, Any]]:
    dex_client = DexScreenerClient(config, http)
    pump_client = PumpFunClient(config, http)
    jupiter_client = JupiterClient(config, http)
    rpc_client = SolanaRpcClient(config, http)

    dex_observations, statuses = dex_client.discover()
    pump_observations, pump_statuses = pump_client.discover()
    all_discovery_mints = [
        row.get("mint") for row in (dex_observations + pump_observations) if row.get("mint")
    ]
    market_observations, market_statuses = dex_client.refresh_markets(all_discovery_mints)
    observations = dex_observations + pump_observations + market_observations
    statuses.extend(pump_statuses)
    statuses.extend(market_statuses)

    if mints_for_reference is None:
        candidates = []
        for row in observations:
            liquidity = row.get("liquidity_usd") or 0
            volume = row.get("volume_m5_usd") or 0
            if liquidity and volume:
                candidates.append((liquidity * volume, row.get("mint")))
        candidates.sort(reverse=True)
        mints_for_reference = [mint for _, mint in candidates if mint]

    reference: Dict[str, Any] = {}
    checked = 0
    for mint in dict.fromkeys(mints_for_reference):
        if checked >= config.max_jupiter_checks_per_cycle:
            break
        execution, execution_statuses = jupiter_client.execution_reference(mint)
        reference[mint] = {"execution": execution}
        statuses.extend(execution_statuses)
        if checked < config.max_rpc_checks_per_cycle and execution.get("available"):
            controls, rpc_status = rpc_client.mint_control_flags(mint)
            reference[mint]["controls"] = controls
            statuses.append(rpc_status)
        checked += 1
    return observations, statuses, reference
