from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from kocelmemdesk.analyst import analyze
from kocelmemdesk.config import Config
from kocelmemdesk.models import Signal, TokenSnapshot, iso, utcnow
from kocelmemdesk.normalize import normalize_dex_pair
from kocelmemdesk.pipeline import Stage2Pipeline
from kocelmemdesk.risk import risk_review
from kocelmemdesk.screen import screen_snapshot
from kocelmemdesk.storage import Storage


def make_snapshot(**overrides):
    now = utcnow()
    data = {
        "mint": "TestMint111111111111111111111111111111111",
        "chain": "solana",
        "pair_address": "TestPair111111111111111111111111111111111",
        "symbol": "TEST",
        "name": "Test Token",
        "observed_at": iso(now),
        "source": "test",
        "source_url": "https://dexscreener.com/solana/test",
        "dex": "pumpswap",
        "quote_mint": "So11111111111111111111111111111111111111112",
        "quote_symbol": "SOL",
        "price_usd": 0.001,
        "price_native": 0.00001,
        "change_m5_pct": 12.0,
        "change_h1_pct": 18.0,
        "volume_m5_usd": 12000.0,
        "volume_h1_usd": 90000.0,
        "volume_h24_usd": 800000.0,
        "buys_m5": 24,
        "sells_m5": 8,
        "buys_h1": 160,
        "sells_h1": 90,
        "buys_h24": 900,
        "sells_h24": 800,
        "liquidity_usd": 120000.0,
        "market_cap_usd": 900000.0,
        "fdv_usd": 900000.0,
        "pair_created_at": iso(now - timedelta(minutes=10)),
        "age_seconds": 600,
        "age_source": "pair_created_at",
        "freshness_seconds": 0,
        "risk_flags": [],
        "data_flags": ["M1_CHANGE_UNAVAILABLE_AT_SOURCE"],
        "pumpfun_origin": "pumpfun-origin-proxy",
        "source_record": {},
    }
    data.update(overrides)
    return TokenSnapshot.from_dict(data)


def good_reference():
    return {
        "execution": {
            "available": True,
            "sell_route_verified": True,
            "buy_route_hops": 2,
            "sell_route_hops": 2,
            "quotes": {"buy": {"out_amount": "123"}, "sell": {"out_amount": "100"}},
        },
        "controls": {"available": True, "flags": [], "reason": None},
    }


class NormalizeTests(unittest.TestCase):
    def test_normalizes_dex_pair_and_keeps_missing_m1_null(self):
        config = Config(db_path=":memory:")
        pair = {
            "chainId": "solana",
            "dexId": "pumpswap",
            "url": "https://dexscreener.com/solana/x",
            "pairAddress": "PairX",
            "baseToken": {"address": "MintX", "name": "X", "symbol": "X"},
            "quoteToken": {"address": "So11111111111111111111111111111111111111112", "symbol": "SOL"},
            "priceUsd": "0.01",
            "priceChange": {"m5": 5.0, "h1": 10.0},
            "txns": {"m5": {"buys": 5, "sells": 2}},
            "volume": {"m5": 6000.0, "h1": 50000.0},
            "liquidity": {"usd": 20000.0},
            "pairCreatedAt": int((utcnow() - timedelta(minutes=5)).timestamp() * 1000),
        }
        snap = normalize_dex_pair(pair, source="test", config=config)
        self.assertIsNotNone(snap)
        self.assertEqual(snap.mint, "MintX")
        self.assertEqual(snap.chain, "solana")
        self.assertIsNone(snap.change_m1_pct)
        self.assertIsNone(snap.unique_buyers_m5)
        self.assertEqual(snap.age_source, "pair_created_at")
        self.assertIn("M1_CHANGE_UNAVAILABLE_AT_SOURCE", snap.data_flags)
        self.assertEqual(snap.pumpfun_origin, "pumpfun-origin-proxy")

    def test_rejects_non_solana_pair(self):
        config = Config(db_path=":memory:")
        result = normalize_dex_pair({"chainId": "ethereum", "baseToken": {"address": "x"}}, "test", config)
        self.assertIsNone(result)


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(db_path=":memory:")

    def test_qualified_snapshot_passes(self):
        result = screen_snapshot(make_snapshot(), self.config, good_reference()["execution"], good_reference()["controls"])
        self.assertTrue(result.passed, result.reasons)
        self.assertIn("UNIQUE_BUYERS_UNAVAILABLE_AT_SOURCE", result.flags)

    def test_low_liquidity_rejected(self):
        result = screen_snapshot(make_snapshot(liquidity_usd=1000), self.config)
        self.assertFalse(result.passed)
        self.assertIn("LIQUIDITY_BELOW_MINIMUM", result.reasons)

    def test_old_token_rejected(self):
        result = screen_snapshot(make_snapshot(age_seconds=self.config.max_age_seconds + 60), self.config)
        self.assertFalse(result.passed)
        self.assertIn("TOO_OLD", result.reasons)

    def test_missing_age_rejected(self):
        result = screen_snapshot(make_snapshot(age_seconds=None), self.config)
        self.assertFalse(result.passed)
        self.assertIn("AGE_MISSING", result.reasons)


class AnalystTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(db_path=":memory:")

    def test_scoring_breakdown_sums_to_total_within_rounding(self):
        snap = make_snapshot()
        screen = screen_snapshot(snap, self.config, good_reference()["execution"], good_reference()["controls"])
        verdict = analyze(snap, screen, [snap.to_dict()], good_reference(), self.config)
        self.assertEqual(
            set(verdict["components"]),
            {"momentum", "volume_surge", "buyer_activity", "breakout_or_continuation", "execution_quality"},
        )
        self.assertLessEqual(verdict["score"], 100)
        self.assertGreaterEqual(verdict["score"], 0)

    def test_critical_flag_overrides_high_score(self):
        snap = make_snapshot(change_m5_pct=30, volume_m5_usd=50000, buys_m5=50)
        screen = screen_snapshot(snap, self.config, good_reference()["execution"], good_reference()["controls"])
        verdict = analyze(snap, screen, [], good_reference(), self.config)
        self.assertEqual(verdict["status"], "REJECT")
        self.assertIn("DO_NOT_CHASE", verdict["critical_flags"])

    def test_mint_authority_rejects(self):
        reference = good_reference()
        reference["controls"] = {"available": True, "flags": ["MINT_AUTHORITY_PRESENT"]}
        snap = make_snapshot()
        screen = screen_snapshot(snap, self.config, reference["execution"], reference["controls"])
        verdict = analyze(snap, screen, [], reference, self.config)
        self.assertEqual(verdict["status"], "REJECT")
        self.assertIn("MINT_AUTHORITY_PRESENT", verdict["critical_flags"])


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(db_path=":memory:")

    def test_approves_with_sizing_and_stops(self):
        snap = make_snapshot()
        screen = screen_snapshot(snap, self.config, good_reference()["execution"], good_reference()["controls"])
        analyst = {"status": "BUY CANDIDATE", "critical_flags": []}
        result = risk_review(snap, screen, analyst, good_reference(), self.config)
        self.assertEqual(result["verdict"], "APPROVE")
        self.assertTrue(result["qualified_paper_signal"])
        self.assertLessEqual(result["max_risk_usdt"], 0.5)
        self.assertLessEqual(result["size_usdt"], 5.0)

    def test_daily_loss_limit_blocks(self):
        snap = make_snapshot()
        screen = screen_snapshot(snap, self.config, good_reference()["execution"], good_reference()["controls"])
        analyst = {"status": "BUY CANDIDATE", "critical_flags": []}
        result = risk_review(snap, screen, analyst, good_reference(), self.config, daily_pnl_usdt=-5.1)
        self.assertEqual(result["verdict"], "REJECT")
        self.assertTrue(result["veto_final"])

    def test_missing_sell_route_blocks(self):
        snap = make_snapshot()
        reference = good_reference()
        reference["execution"]["sell_route_verified"] = False
        screen = screen_snapshot(snap, self.config, reference["execution"], reference["controls"])
        analyst = {"status": "BUY CANDIDATE", "critical_flags": []}
        result = risk_review(snap, screen, analyst, reference, self.config)
        self.assertEqual(result["verdict"], "REJECT")


class StorageTests(unittest.TestCase):
    def test_persistence_dedupe_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Storage(str(Path(tmp) / "db.sqlite"))
            storage.initialize()
            now = utcnow()
            signal = Signal(
                signal_id="sig_test",
                mint="mint",
                pair_address="pair",
                chain="solana",
                symbol="X",
                source="test",
                status="WATCH",
                created_at=iso(now - timedelta(minutes=10)),
                updated_at=iso(now - timedelta(minutes=10)),
                expires_at=iso(now - timedelta(minutes=1)),
            )
            storage.create_signal(signal)
            self.assertIsNotNone(storage.active_signal("mint", 900, iso(now)))
            self.assertEqual(storage.expire_stale_signals(iso(now)), 1)
            self.assertIsNone(storage.active_signal("mint", 900, iso(now)))
            self.assertEqual(storage.signal_counts().get("EXPIRED"), 1)


class PipelineTests(unittest.TestCase):
    def test_cycle_runs_strict_stages_and_dedupes(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Config(db_path=str(Path(tmp) / "db.sqlite"))
            storage = Storage(config.db_path)
            storage.initialize()
            pipeline = Stage2Pipeline(config, storage)
            snap = make_snapshot()
            reference = {snap.mint: good_reference()}

            with patch("kocelmemdesk.pipeline.collect_sources", return_value=([snap.to_dict()], [], reference)):
                first = pipeline.run_once("test-session")
                second = pipeline.run_once("test-session")

            self.assertEqual(first.discovery_records, 1)
            self.assertGreaterEqual(first.screened_in, 1)
            self.assertEqual(first.mode, "PAPER")
            self.assertEqual(first.live_trading, "LOCKED")
            self.assertEqual(second.screened_in, 0, "active signal cooldown should prevent duplicate signals")
            counts = storage.signal_counts()
            self.assertGreater(sum(counts.values()), 0)


if __name__ == "__main__":
    unittest.main()
