from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from kocelmemdesk import dashboard
from kocelmemdesk.config import Config
from kocelmemdesk.engine import PaperEngine
from kocelmemdesk.models import Signal, iso, utcnow
from kocelmemdesk.storage import Storage


def market_snapshot(mint: str, price: float) -> dict:
    return {
        "mint": mint,
        "chain": "solana",
        "pair_address": f"Pair{mint[-8:]}",
        "symbol": "TEST",
        "observed_at": iso(utcnow()),
        "source": "test-market",
        "price_usd": price,
        "liquidity_usd": 200_000.0,
        "volume_m5_usd": 25_000.0,
        "buys_m5": 20,
        "sells_m5": 8,
        "change_m5_pct": 1.0,
    }


def risk_signal(signal_id: str, mint: str) -> Signal:
    now = utcnow()
    snapshot = market_snapshot(mint, 100.0)
    return Signal(
        signal_id=signal_id,
        mint=mint,
        pair_address=snapshot["pair_address"],
        chain="solana",
        symbol="TEST",
        source="test",
        status="RISK APPROVED",
        created_at=iso(now),
        updated_at=iso(now),
        expires_at=iso(now + timedelta(seconds=300)),
        score=85,
        snapshot=snapshot,
        screen={"passed": True, "reasons": [], "flags": []},
        analyst={"status": "BUY CANDIDATE", "score": 85, "setup": "BREAKOUT", "rationale": [], "critical_flags": []},
        risk={
            "verdict": "APPROVE",
            "status": "RISK APPROVED",
            "qualified_paper_signal": True,
            "size_usdt": 5.0,
            "stop_pct": 0.05,
            "target_pct": 0.035,
            "max_risk_usdt": 0.3,
            "veto_final": True,
            "conditions": ["PAPER execution only"],
        },
        qualified_paper_signal=True,
        reason="test risk approval",
    )


def reference() -> dict:
    return {
        "execution": {
            "available": True,
            "sell_route_verified": True,
            "buy_price_impact_pct": 0.1,
            "sell_price_impact_pct": 0.1,
            "buy_route_hops": 2,
            "sell_route_hops": 2,
        },
        "controls": {"available": True, "flags": []},
    }


class DashboardControlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config = replace(
            Config(),
            db_path=str(root / "db.sqlite"),
            log_path=str(root / "desk.log"),
            simulated_fill_failure_rate=0.0,
            simulated_partial_fill_rate=0.0,
            simulated_latency_ms=0,
        )
        self.storage = Storage(self.config.db_path)
        self.engine = PaperEngine(self.config, self.storage)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _open_two(self) -> None:
        for index in range(2):
            mint = f"MintStop{index}"
            signal = risk_signal(f"sig_stop_{index}", mint)
            result = self.engine.open_position(signal, reference())
            self.assertTrue(result.get("ok"), result)
            self.storage.save_snapshot(1, market_snapshot(mint, 100.0))

    @staticmethod
    def _body(response) -> dict:
        return json.loads(response.body)

    def test_saved_backend_settings_are_loaded_by_every_cycle(self) -> None:
        with self.storage._connect() as conn:
            conn.executemany(
                "INSERT INTO meta(key,value,updated_at) VALUES(?,?,datetime('now'))",
                [
                    ("config.scan_interval_seconds", "300"),
                    ("config.score_threshold", "82"),
                    ("config.virtual_capital_usdt", "250.0"),
                    ("config.standard_position_usdt", "7.5"),
                    ("config.max_deployed_usdt", "150.0"),
                    ("config.reserve_usdt", "100.0"),
                ],
            )
        with patch.dict(os.environ, {"KMD_DB_PATH": self.config.db_path}, clear=True):
            loaded = Config.from_env(Path(self.tmp.name))
        self.assertEqual(loaded.scan_interval_seconds, 300)
        self.assertEqual(loaded.score_threshold, 82)
        self.assertEqual(loaded.virtual_capital_usdt, 250.0)
        self.assertEqual(loaded.standard_position_usdt, 7.5)
        self.assertEqual(loaded.max_deployed_usdt, 150.0)
        self.assertEqual(loaded.reserve_usdt, 100.0)
        self.assertEqual(loaded.mode, "PAPER")
        self.assertEqual(loaded.live_trading, "LOCKED")

    def test_settings_endpoint_persists_values_without_unlocking_safety(self) -> None:
        class FakeConfig:
            @staticmethod
            def from_env(*_args, **_kwargs) -> Config:
                return self.config

        payload = dashboard.SettingsUpdate(
            starting_capital_usdt=250.0,
            scan_interval_seconds=300,
            score_threshold=82,
            standard_position_usdt=7.5,
            max_deployed_usdt=150.0,
            reserve_usdt=100.0,
        )
        with patch.object(dashboard, "Config", FakeConfig):
            response = asyncio.run(dashboard.update_settings(payload))
            get_response = asyncio.run(dashboard.get_settings())
        result = self._body(response)
        self.assertEqual(response.status_code, 200, result)
        self.assertTrue(result["ok"])
        self.assertEqual(result["settings"]["scan_interval_seconds"], 300)
        self.assertEqual(result["settings"]["starting_capital_usdt"], 250.0)
        self.assertEqual(result["account"]["initial_capital_usdt"], 250.0)
        self.assertEqual(self._body(get_response)["safety"]["live_trading"], "LOCKED")

        with patch.dict(os.environ, {"KMD_DB_PATH": self.config.db_path}, clear=True):
            loaded = Config.from_env(Path(self.tmp.name))
        self.assertEqual(loaded.scan_interval_seconds, 300)
        self.assertEqual(loaded.score_threshold, 82)
        self.assertEqual(loaded.standard_position_usdt, 7.5)

    def test_settings_endpoint_blocks_capital_rebase_while_positions_are_open(self) -> None:
        class FakeConfig:
            @staticmethod
            def from_env(*_args, **_kwargs) -> Config:
                return self.config

        self._open_two()
        with patch.object(dashboard, "Config", FakeConfig):
            response = asyncio.run(
                dashboard.update_settings(dashboard.SettingsUpdate(starting_capital_usdt=250.0))
            )
        self.assertEqual(response.status_code, 409, self._body(response))
        self.assertIn("flat desk", self._body(response)["reason"])
        self.assertEqual(self.engine.get_account_state()["initial_capital_usdt"], 100.0)

    def test_stop_all_endpoint_closes_every_open_paper_position(self) -> None:
        class FakeConfig:
            @staticmethod
            def from_env(*_args, **_kwargs) -> Config:
                return self.config

        self._open_two()
        self.assertEqual(self.engine.get_account_state()["open_position_count"], 2)
        with patch.object(dashboard, "Config", FakeConfig):
            response = asyncio.run(dashboard.stop_all_positions())
        result = self._body(response)
        self.assertEqual(response.status_code, 200, result)
        self.assertTrue(result["ok"])
        self.assertEqual(result["requested"], 2)
        self.assertEqual(result["closed"], 2)
        self.assertEqual(self.engine.get_account_state()["open_position_count"], 0)
        trades = self.engine.get_trade_history()
        self.assertTrue(all(trade["exit_type"] == "MANUAL_STOP_ALL" for trade in trades[:2]))

    def test_starting_capital_can_be_rebased_without_erasing_history(self) -> None:
        self._open_two()
        blocked = self.engine.set_starting_capital(250.0)
        self.assertFalse(blocked["ok"])
        self.assertEqual(self.engine.get_account_state()["initial_capital_usdt"], 100.0)

        result = self.engine.close_all_positions()
        self.assertTrue(result["ok"], result)
        history_count = len(self.engine.get_trade_history())
        changed = self.engine.set_starting_capital(250.0)
        self.assertTrue(changed["ok"], changed)
        self.assertEqual(self.engine.get_account_state()["initial_capital_usdt"], 250.0)
        self.assertEqual(len(self.engine.get_trade_history()), history_count)


if __name__ == "__main__":
    unittest.main()
