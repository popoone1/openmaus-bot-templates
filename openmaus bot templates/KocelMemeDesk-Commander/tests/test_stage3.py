from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from kocelmemdesk.config import Config
from kocelmemdesk.engine import PaperEngine
from kocelmemdesk.models import Signal, iso, utcnow
from kocelmemdesk.pipeline import Stage2Pipeline
from kocelmemdesk.stage3 import Stage3Desk
from kocelmemdesk.storage import Storage


def make_reference(impact: float = 0.1) -> dict:
    return {
        "execution": {
            "available": True,
            "sell_route_verified": True,
            "buy_price_impact_pct": impact,
            "sell_price_impact_pct": impact,
            "buy_route_hops": 2,
            "sell_route_hops": 2,
        },
        "controls": {"available": True, "flags": []},
    }


def make_signal(
    signal_id: str = "sig_test",
    mint: str = "TestMint111111111111111111111111111111111",
    price: float = 100.0,
    score: float = 85,
    change_m5: float = 4.0,
    stop_pct: float = 0.05,
    size_usdt: float = 5.0,
    max_risk_usdt: float = 0.3,
    target_pct: float = 0.035,
) -> Signal:
    now = utcnow()
    snapshot = {
        "mint": mint,
        "chain": "solana",
        "pair_address": f"Pair{mint[-8:]}",
        "symbol": "TEST",
        "name": "Test Token",
        "observed_at": iso(now),
        "source": "test",
        "price_usd": price,
        "liquidity_usd": 200_000.0,
        "volume_m5_usd": 25_000.0,
        "buys_m5": 20,
        "sells_m5": 8,
        "change_m5_pct": change_m5,
        "age_seconds": 600,
    }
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
        score=score,
        snapshot=snapshot,
        screen={"passed": True, "reasons": [], "flags": []},
        analyst={
            "status": "BUY CANDIDATE",
            "score": score,
            "setup": "BREAKOUT",
            "rationale": ["test setup", "volume confirmation"],
            "critical_flags": [],
        },
        risk={
            "verdict": "APPROVE",
            "status": "RISK APPROVED",
            "qualified_paper_signal": True,
            "size_usdt": size_usdt,
            "stop_pct": stop_pct,
            "target_pct": target_pct,
            "max_risk_usdt": max_risk_usdt,
            "veto_final": True,
            "conditions": ["PAPER execution only"],
        },
        qualified_paper_signal=True,
        reason="test risk approval",
    )


def market_snapshot(
    mint: str,
    price: float,
    observed_at: str | None = None,
    liquidity: float = 200_000.0,
    change: float = 1.0,
) -> dict:
    return {
        "mint": mint,
        "chain": "solana",
        "pair_address": f"Pair{mint[-8:]}",
        "symbol": "TEST",
        "observed_at": observed_at or iso(utcnow()),
        "source": "test-market",
        "price_usd": price,
        "liquidity_usd": liquidity,
        "change_m5_pct": change,
        "volume_m5_usd": 25_000.0,
        "buys_m5": 20,
        "sells_m5": 8,
    }


class Stage3Tests(unittest.TestCase):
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

    def _open(self, signal: Signal, reference: dict | None = None) -> dict:
        result = self.engine.open_position(signal, reference or make_reference())
        self.assertTrue(result.get("ok"), result)
        return result

    def _save_market(self, mint: str, price: float, **kwargs: object) -> dict:
        snapshot = market_snapshot(mint, price, **kwargs)
        self.storage.save_snapshot(1, snapshot)
        return snapshot

    # 1
    def test_open_and_close_updates_shared_ledger_and_state(self) -> None:
        signal = make_signal("sig_open_close")
        opened = self._open(signal)
        state = self.engine.get_account_state()
        self.assertEqual(state["open_position_count"], 1)
        self.assertAlmostEqual(state["deployed_capital_usdt"], 5.0, places=3)
        self.assertAlmostEqual(state["reserved_capital_usdt"], 0.0, places=6)
        self.assertAlmostEqual(state["available_balance_usdt"], 95.0, places=3)

        market = self._save_market(signal.mint, 104.0, change=2.0)
        closed = self.engine.close_position(opened["position_id"], market=market)
        self.assertTrue(closed["ok"])
        self.assertGreater(closed["net_pnl_usdt"], 0)
        final = self.engine.get_account_state()
        self.assertEqual(final["open_position_count"], 0)
        self.assertEqual(final["closed_position_count"], 1)
        self.assertAlmostEqual(final["deployed_capital_usdt"], 0.0, places=6)
        self.assertGreater(final["realized_pnl_usdt"], 0)
        trade = self.engine.get_trade_history()[0]
        self.assertEqual(trade["status"], "CLOSED")
        self.assertIsNotNone(trade["exit_time"])

    # 2
    def test_capital_reservation_released_on_failed_fill(self) -> None:
        config = replace(self.config, simulated_fill_failure_rate=1.0)
        engine = PaperEngine(config, self.storage)
        with patch("kocelmemdesk.engine.random.random", return_value=0.0):
            result = engine.open_position(make_signal("sig_fail_fill"), make_reference())
        self.assertFalse(result["ok"])
        state = engine.get_account_state()
        self.assertEqual(state["reserved_capital_usdt"], 0.0)
        self.assertEqual(state["deployed_capital_usdt"], 0.0)
        trade = engine.get_trade_history()[0]
        self.assertEqual(trade["status"], "FAILED")
        self.assertEqual(trade["exit_type"], "FAILED_FILL")

    # 3
    def test_partial_fill_releases_unused_reservation(self) -> None:
        config = replace(
            self.config,
            simulated_partial_fill_rate=1.0,
            simulated_partial_fill_fraction=0.6,
        )
        engine = PaperEngine(config, self.storage)
        with patch("kocelmemdesk.engine.random.random", side_effect=[0.9, 0.0, 0.5]):
            result = engine.open_position(make_signal("sig_partial"), make_reference())
        self.assertTrue(result["ok"])
        self.assertTrue(result["simulation"]["partial_fill"])
        self.assertAlmostEqual(result["size_usdt"], 3.0, places=3)
        state = engine.get_account_state()
        self.assertEqual(state["reserved_capital_usdt"], 0.0)
        self.assertAlmostEqual(state["deployed_capital_usdt"], 3.0, places=3)

    # 4
    def test_ten_position_limit_is_centrally_enforced(self) -> None:
        config = replace(self.config, max_open_positions=2)
        engine = PaperEngine(config, self.storage)
        for index in range(2):
            result = engine.open_position(
                make_signal(f"sig_limit_{index}", mint=f"MintLimit{index}"), make_reference()
            )
            self.assertTrue(result["ok"], result)
        third = engine.open_position(make_signal("sig_limit_2", mint="MintLimit2"), make_reference())
        self.assertFalse(third["ok"])
        self.assertIn("maximum simultaneous positions", " ".join(third["reasons"]))
        self.assertEqual(engine.get_account_state()["open_position_count"], 2)

    # 5
    def test_deployed_capital_limit_enforced(self) -> None:
        config = replace(self.config, max_deployed_usdt=5.0, max_open_positions=10)
        engine = PaperEngine(config, self.storage)
        self.assertTrue(engine.open_position(make_signal("sig_cap_1"), make_reference())["ok"])
        second = engine.open_position(make_signal("sig_cap_2", mint="MintCap2"), make_reference())
        self.assertFalse(second["ok"])
        self.assertLessEqual(engine.get_account_state()["deployed_capital_usdt"], 5.0)

    # 6
    def test_risk_budget_sizes_position_downward(self) -> None:
        signal = make_signal("sig_risk_size", max_risk_usdt=0.10)
        result = self.engine.open_position(signal, make_reference())
        self.assertTrue(result["ok"])
        self.assertLessEqual(result["size_usdt"], 2.6)
        state = self.engine.get_account_state()
        self.assertLessEqual(state["deployed_capital_usdt"] * signal.risk["stop_pct"], 0.5)

    # 7
    def test_stop_loss_exit(self) -> None:
        signal = make_signal("sig_stop", stop_pct=0.05)
        opened = self._open(signal)
        market = self._save_market(signal.mint, opened["stop_price"] - 0.1, change=1.0)
        results = self.engine.monitor_positions()
        self.assertEqual(results[0]["decision"], "STOP_LOSS")
        self.assertTrue(results[0]["ok"])
        trade = self.engine.get_trade_history()[0]
        self.assertEqual(trade["exit_type"], "STOP_LOSS")
        self.assertLess(results[0]["net_pnl_usdt"], 0)
        self.assertIsNotNone(market)

    # 8
    def test_adaptive_profit_target_exit(self) -> None:
        signal = make_signal("sig_target", change_m5=2.0, target_pct=0.035)
        opened = self._open(signal)
        market = self._save_market(signal.mint, opened["target_price"] + 0.5, change=2.0)
        results = self.engine.monitor_positions()
        self.assertEqual(results[0]["decision"], "TAKE_PROFIT")
        self.assertGreater(results[0]["net_pnl_usdt"], 0)
        self.assertIsNotNone(market)

    # 9
    def test_trailing_exit_activates_and_triggers(self) -> None:
        config = replace(
            self.config,
            profit_quick_pct=0.10,
            profit_standard_pct=0.10,
            profit_strong_pct=0.10,
            trailing_activation_pct=0.03,
            trailing_distance_pct=0.012,
            trailing_tighten_distance_pct=0.006,
        )
        engine = PaperEngine(config, self.storage)
        signal = make_signal("sig_trail", change_m5=10.0, score=85)
        engine.open_position(signal, make_reference())
        self._save_market(signal.mint, 103.5, change=1.0)
        first = engine.monitor_positions()
        self.assertEqual(first[0]["action"], "HOLD")
        position = engine.get_open_positions()[0]
        self.assertEqual(position["trail_active"], 1)
        self.assertIsNotNone(position["trail_stop_price"])

        self._save_market(signal.mint, 102.2, change=1.0)
        second = engine.monitor_positions()
        self.assertEqual(second[0]["decision"], "TRAILING_EXIT")
        trade = engine.get_trade_history()[0]
        self.assertEqual(trade["exit_type"], "TRAILING_EXIT")

    # 10
    def test_time_based_exit(self) -> None:
        config = replace(self.config, time_exit_minutes=0)
        engine = PaperEngine(config, self.storage)
        signal = make_signal("sig_time")
        engine.open_position(signal, make_reference())
        self._save_market(signal.mint, 100.2, change=1.0)
        results = engine.monitor_positions()
        self.assertEqual(results[0]["decision"], "TIME_EXIT")

    # 11
    def test_reentry_cooldown_and_duplicate_signal_prevention(self) -> None:
        signal = make_signal("sig_reentry_first")
        opened = self._open(signal)
        self._save_market(signal.mint, 104.0, change=2.0)
        self.assertTrue(self.engine.close_position(opened["position_id"])["ok"])

        blocked = self.engine.open_position(make_signal("sig_reentry_second", mint=signal.mint), make_reference())
        self.assertFalse(blocked["ok"])
        self.assertIn("cooldown", " ".join(blocked["reasons"]))

        no_cooldown = replace(self.config, reentry_cooldown_seconds=0)
        engine = PaperEngine(no_cooldown, self.storage)
        fresh = make_signal("sig_reentry_fresh", mint=signal.mint)
        self.assertTrue(engine.open_position(fresh, make_reference())["ok"])
        duplicate = engine.open_position(fresh, make_reference())
        self.assertFalse(duplicate["ok"])
        self.assertIn("already consumed", " ".join(duplicate["reasons"]))

    # 12
    def test_operational_daily_loss_blocks_new_entries(self) -> None:
        config = replace(
            self.config,
            operational_daily_loss_usdt=0.1,
            hard_daily_loss_usdt=10.0,
        )
        engine = PaperEngine(config, self.storage)
        signal = make_signal("sig_op_loss")
        opened = engine.open_position(signal, make_reference())
        self.assertTrue(opened["ok"])
        self._save_market(signal.mint, 95.0, change=-2.0)
        closed = engine.close_position(opened["position_id"])
        self.assertLess(closed["net_pnl_usdt"], -0.1)
        risk = engine.get_daily_risk_status()
        self.assertTrue(risk["operational_halt"])
        self.assertFalse(risk["emergency_shutdown"])
        blocked = engine.open_position(make_signal("sig_after_op_loss", mint="MintAfterOp"), make_reference())
        self.assertFalse(blocked["ok"])
        self.assertIn("operational", " ".join(blocked["reasons"]))

    # 13
    def test_hard_loss_emergency_shutdown_closes_positions(self) -> None:
        config = replace(
            self.config,
            operational_daily_loss_usdt=0.05,
            hard_daily_loss_usdt=0.2,
            emergency_close_on_hard_limit=True,
        )
        engine = PaperEngine(config, self.storage)
        first = make_signal("sig_hard_a", mint="MintHardA")
        second = make_signal("sig_hard_b", mint="MintHardB")
        opened_a = engine.open_position(first, make_reference())
        opened_b = engine.open_position(second, make_reference())
        self.assertTrue(opened_a["ok"] and opened_b["ok"])
        self._save_market(second.mint, 100.0, change=1.0)
        self._save_market(first.mint, 95.0, change=-2.0)
        engine.close_position(opened_a["position_id"])
        state = engine.get_account_state()
        self.assertTrue(state["emergency_shutdown"])
        positions = {p["position_id"]: p for p in engine.get_open_positions()}
        self.assertNotIn(opened_b["position_id"], positions)
        trades = {t["signal_id"]: t for t in engine.get_trade_history()}
        self.assertEqual(trades["sig_hard_b"]["exit_type"], "EMERGENCY_HARD_LOSS")
        self.assertFalse(engine.open_position(make_signal("sig_after_hard", mint="MintAfterHard"), make_reference())["ok"])

    # 14
    def test_restart_recovery_preserves_account_and_positions(self) -> None:
        signal = make_signal("sig_restart")
        opened = self._open(signal)
        before = self.engine.get_account_state()
        restarted = PaperEngine(self.config, self.storage)
        after = restarted.get_account_state()
        self.assertEqual(after["open_position_count"], before["open_position_count"])
        self.assertAlmostEqual(after["deployed_capital_usdt"], before["deployed_capital_usdt"], places=6)
        self.assertEqual(len(restarted.get_open_positions()), 1)
        self.assertEqual(len(restarted.get_trade_history()), 1)
        self.assertEqual(restarted.get_open_positions()[0]["position_id"], opened["position_id"])

    # 15
    def test_ledger_consistency_and_performance_analytics(self) -> None:
        first = make_signal("sig_analytics_win", mint="MintAnalyticsWin")
        second = make_signal("sig_analytics_loss", mint="MintAnalyticsLoss")
        win = self._open(first)
        self._save_market(first.mint, 104.0, change=2.0)
        win_close = self.engine.close_position(win["position_id"])
        loss = self.engine.open_position(second, make_reference())
        self.assertTrue(loss["ok"])
        self._save_market(second.mint, 96.0, change=-2.0)
        loss_close = self.engine.close_position(loss["position_id"])
        analytics = self.engine.get_analytics()
        self.assertEqual(analytics["closed_trades"], 2)
        self.assertEqual(analytics["winning_trades"], 1)
        self.assertEqual(analytics["losing_trades"], 1)
        self.assertEqual(analytics["win_rate_pct"], 50.0)
        self.assertAlmostEqual(
            analytics["realized_net_profit_usdt"],
            win_close["net_pnl_usdt"] + loss_close["net_pnl_usdt"],
            places=6,
        )
        self.assertEqual(analytics["unrealized_pnl_usdt"], 0.0)

    # 16
    def test_stale_market_data_defers_exit_without_fabricating_price(self) -> None:
        signal = make_signal("sig_stale")
        opened = self._open(signal)
        old_time = iso(utcnow() - timedelta(seconds=1000))
        self._save_market(signal.mint, 90.0, observed_at=old_time, change=-10.0)
        results = self.engine.monitor_positions()
        self.assertFalse(results[0]["ok"])
        self.assertIn("stale", results[0]["reason"].lower())
        self.assertEqual(self.engine.get_open_positions()[0]["position_id"], opened["position_id"])

    # 17
    def test_quoted_price_impact_is_used_in_execution_model(self) -> None:
        signal = make_signal("sig_quote_impact")
        reference = make_reference(impact=5.0)
        result = self.engine.open_position(signal, reference)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(result["simulation"]["slippage_pct"], 5.0)
        self.assertGreater(result["entry_price"], 104.5)
        notes = result["simulation"]["basis"]
        self.assertIn("jupiter_quoted_impact", notes)

    # 18
    def test_concurrent_shared_state_never_exceeds_limits(self) -> None:
        config = replace(self.config, max_open_positions=3, max_deployed_usdt=15.0)
        engines = [PaperEngine(config, self.storage) for _ in range(3)]

        def worker(index: int) -> dict:
            engine = engines[index % len(engines)]
            return engine.open_position(
                make_signal(f"sig_concurrent_{index}", mint=f"MintConcurrent{index}"),
                make_reference(),
            )

        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(worker, range(5)))
        successes = [item for item in results if item.get("ok")]
        self.assertEqual(len(successes), 3)
        state = self.engine.get_account_state()
        self.assertEqual(state["open_position_count"], 3)
        self.assertLessEqual(state["deployed_capital_usdt"], 15.0)
        trade_ids = [item["trade_id"] for item in successes]
        self.assertEqual(len(set(trade_ids)), 3)

    # 19
    def test_stage2_pipeline_reads_shared_engine_exposure(self) -> None:
        self._open(make_signal("sig_exposure_a", mint="MintExposureA"))
        self._open(make_signal("sig_exposure_b", mint="MintExposureB"))
        open_positions, deployed, _daily, mints = Stage2Pipeline(self.config, self.storage)._exposure_state()
        self.assertEqual(open_positions, 2)
        self.assertAlmostEqual(deployed, 10.0, places=3)
        self.assertEqual(set(mints), {"MintExposureA", "MintExposureB"})

    # 20
    def test_stage3_desk_handoff_consumes_only_qualified_signal(self) -> None:
        signal = make_signal("sig_desk")
        self.storage.create_signal(signal)
        desk = Stage3Desk(self.config, self.storage)
        desk.pipeline.run_once = lambda session_id=None: None  # type: ignore[assignment]
        desk.jupiter.execution_reference = lambda mint: (make_reference(), [])  # type: ignore[assignment]
        report = desk.run_once()
        self.assertTrue(any(item.get("ok") for item in report["entries"]), report["entries"])
        decisions = self.storage.decision_rows("sig_desk")
        self.assertTrue(any(row["stage"] == "TRADER_ENTRY" and row["verdict"] == "OPEN" for row in decisions))
        self.assertTrue(any(row["stage"] == "TRADER_ENGINE_HANDOFF" for row in decisions))
        self.assertEqual(report["mode"], "PAPER")
        self.assertEqual(report["live_trading"], "LOCKED")

    # 21
    def test_paper_lock_cannot_be_disabled(self) -> None:
        with self.assertRaises(ValueError):
            Config(mode="LIVE", live_trading="ENABLED")
        health = self.engine.get_system_health()
        self.assertTrue(health["paper_lock"])
        self.assertEqual(health["mode"], "PAPER")
        self.assertEqual(health["live_trading"], "LOCKED")


if __name__ == "__main__":
    unittest.main()
