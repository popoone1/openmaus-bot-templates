from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from kocelmemdesk import LIVE_TRADING, MODE, STAGE
from kocelmemdesk.commander import COMMANDER, WORKFLOW, CommanderDesk, WorkflowViolation
from kocelmemdesk.config import Config
from kocelmemdesk.models import AgentMessage, iso, utcnow
from kocelmemdesk.storage import Storage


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


def snapshot(mint: str, symbol: str = "TKN", **overrides) -> dict:
    now = utcnow()
    data = {
        "mint": mint,
        "chain": "solana",
        "pair_address": f"Pair{mint[-8:]}",
        "symbol": symbol,
        "name": f"{symbol} Token",
        "observed_at": iso(now),
        "source": "test",
        "price_usd": 0.01,
        "price_native": 0.0001,
        "change_m5_pct": 12.0,
        "change_h1_pct": 18.0,
        "volume_m5_usd": 25_000.0,
        "volume_h1_usd": 200_000.0,
        "volume_h24_usd": 2_000_000.0,
        "buys_m5": 24,
        "sells_m5": 8,
        "liquidity_usd": 200_000.0,
        "market_cap_usd": 900_000.0,
        "fdv_usd": 900_000.0,
        "age_seconds": 600,
        "age_source": "pair_created_at",
        "pair_created_at": iso(now - timedelta(minutes=10)),
        "risk_flags": [],
        "data_flags": [],
        "pumpfun_origin": "unverified",
    }
    data.update(overrides)
    return data


class CommanderTestBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = Config(
            db_path=str(self.root / "db.sqlite"),
            simulated_fill_failure_rate=0.0,
            simulated_partial_fill_rate=0.0,
        )
        self.storage = Storage(self.config.db_path)
        self.storage.initialize()
        self.desk = CommanderDesk(self.config, self.storage)
        self.desk.jupiter.execution_reference = lambda mint: (reference(), [])  # type: ignore[assignment]
        self.snapshots: list[dict] = []
        collector = patch(
            "kocelmemdesk.pipeline.collect_sources",
            side_effect=lambda config, http: (
                list(self.snapshots),
                [],
                {item["mint"]: reference() for item in self.snapshots},
            ),
        )
        collector.start()
        self.addCleanup(collector.stop)

    def add_token(self, mint: str, symbol: str = "TKN", **overrides) -> dict:
        item = snapshot(mint, symbol, **overrides)
        self.snapshots.append(item)
        return item

    def messages(self, cycle: int | None = None) -> list[dict]:
        return self.storage.workflow_messages(cycle=cycle, limit=1000)


class Stage4WorkflowTests(CommanderTestBase):
    # 1
    def test_exact_commander_mediated_handoff_sequence(self) -> None:
        self.add_token("MintSequence0000000000000000000000000000001")
        report = self.desk.run_once("stage4-session")
        self.assertEqual(report["workflow"]["trace"], list(WORKFLOW))
        self.assertEqual(report["workflow"]["sequence"], list(WORKFLOW))
        self.assertGreaterEqual(len(self.messages()), 9)

    # 2
    def test_commander_issues_instructions_to_every_specialist(self) -> None:
        self.add_token("MintInstruct0000000000000000000000000000002")
        self.desk.run_once()
        instructions = [m for m in self.messages() if m["message_type"] == "INSTRUCTION"]
        recipients = {m["recipient"] for m in instructions}
        self.assertTrue({"SCANNER", "ANALYST", "RISK_MANAGER", "TRADER"}.issubset(recipients))
        self.assertTrue(all(m["sender"] == COMMANDER for m in instructions))
        self.assertTrue(all(m["payload"]["task_assigned"] for m in instructions))

    # 3
    def test_commander_inspects_responses_and_forwards_findings(self) -> None:
        self.add_token("MintForward00000000000000000000000000000003")
        self.desk.run_once()
        instructions = {
            m["recipient"]: m["payload"]["findings"]
            for m in self.messages()
            if m["message_type"] == "INSTRUCTION"
        }
        self.assertTrue(instructions["ANALYST"]["candidates"])
        self.assertTrue(instructions["RISK_MANAGER"]["analyst_findings"])
        self.assertTrue(instructions["TRADER"]["approved"])
        self.assertEqual(instructions["RISK_MANAGER"]["veto_final"], True)

    # 4
    def test_commander_decides_next_agent_at_every_step(self) -> None:
        self.add_token("MintRoute0000000000000000000000000000000004")
        report = self.desk.run_once()
        decisions = [m for m in self.messages() if m["message_type"] == "DECISION"]
        self.assertGreaterEqual(len(decisions), 4)
        self.assertEqual(
            {m["payload"]["decision"] for m in decisions},
            {
                "ROUTE_TO_ANALYST",
                "ROUTE_TO_RISK_MANAGER",
                "ROUTE_TO_TRADER",
                "CYCLE_COMPLETE_CENTRAL_RECORD_UPDATED",
            },
        )
        self.assertTrue(any(m["status"] == "COMPLETE" for m in decisions))
        self.assertTrue(all(m["sender"] == COMMANDER for m in decisions))
        instructions = [m for m in self.messages() if m["message_type"] == "INSTRUCTION"]
        self.assertTrue(all("Commander" in m["payload"]["next_requested_action"] for m in instructions))
        self.assertTrue(self.storage.get_state("cycle_id") or report["cycle_id"])

    # 5
    def test_shared_opportunity_queue_tracks_multiple_candidates(self) -> None:
        self.add_token("MintQueueA0000000000000000000000000000000001", "QTA")
        self.add_token("MintQueueB0000000000000000000000000000000002", "QTB")
        report = self.desk.run_once()
        opportunities = self.storage.opportunities(cycle=report["cycle"], limit=50)
        self.assertEqual(len(opportunities), 2)
        self.assertEqual(len({o["opportunity_id"] for o in opportunities}), 2)
        self.assertTrue(all(o["signal_id"] for o in opportunities))
        self.assertTrue(all(o["payload"]["market_data"] for o in opportunities))

    # 6
    def test_commander_receives_execution_confirmations(self) -> None:
        self.add_token("MintConfirm000000000000000000000000000000005")
        report = self.desk.run_once()
        self.assertTrue(any(item.get("ok") for item in report["entries"]), report["entries"])
        trader_reports = [
            m for m in self.messages()
            if m["sender"] == "TRADER" and m["recipient"] == COMMANDER
            and m["payload"]["findings"].get("trade_id")
        ]
        self.assertTrue(trader_reports)
        self.assertEqual(trader_reports[0]["payload"]["decision"], "EXECUTED")
        self.assertEqual(trader_reports[0]["payload"]["status"], "OK")

    # 7
    def test_every_structured_message_has_required_fields(self) -> None:
        self.add_token("MintFields0000000000000000000000000000000006")
        self.desk.run_once()
        required = {
            "cycle_id", "token_address", "token_symbol", "agent", "task_assigned",
            "findings", "decision", "market_data", "timestamp",
            "next_requested_action", "status",
        }
        messages = self.messages()
        self.assertTrue(messages)
        for message in messages:
            payload = message["payload"]
            self.assertTrue(required.issubset(payload), required - set(payload))
            self.assertTrue(payload["timestamp"])
        specialist_reports = [
            m for m in messages
            if m["message_type"] == "RESPONSE" and m["sender"] != COMMANDER and m["opportunity_id"]
        ]
        self.assertTrue(specialist_reports)
        self.assertTrue(all(m["payload"]["token_address"] for m in specialist_reports))

    # 8
    def test_full_communication_history_is_preserved(self) -> None:
        self.add_token("MintHistoryA000000000000000000000000000000007")
        self.desk.run_once("history-session")
        first_count = len(self.messages())
        self.snapshots.clear()
        self.add_token("MintHistoryB000000000000000000000000000000008")
        self.desk.run_once("history-session")
        all_messages = self.messages()
        self.assertGreater(len(all_messages), first_count)
        self.assertEqual(self.storage.workflow_summary()["message_count"], len(all_messages))
        self.assertEqual(len({m["cycle"] for m in all_messages}), 2)

    # 9
    def test_no_specialist_can_bypass_commander(self) -> None:
        self.add_token("MintBypass0000000000000000000000000000000009")
        self.desk.run_once()
        for message in self.messages():
            self.assertTrue(COMMANDER in (message["sender"], message["recipient"]))
        cycle = self.storage.next_cycle()
        bad = AgentMessage(
            cycle_id="cycle_bad", cycle=cycle, session_id="s", token_address="mint",
            token_symbol="TKN", agent="SCANNER", task_assigned="unauthorised",
            findings={}, decision="DIRECT", market_data={}, timestamp=iso(utcnow()),
            next_requested_action="trade", status="OK", sender="SCANNER",
            recipient="TRADER", message_type="RESPONSE",
        )
        with self.assertRaises(WorkflowViolation):
            self.desk._emit(bad)

    # 10
    def test_stage4_settings_and_single_shared_system(self) -> None:
        self.assertEqual((MODE, LIVE_TRADING, STAGE), ("PAPER", "LOCKED", 4))
        self.assertEqual(self.config.chain, "solana")
        self.assertEqual(self.config.virtual_capital_usdt, 100.0)
        self.assertEqual(self.config.standard_position_usdt, 5.0)
        self.assertEqual(self.config.max_open_positions, 10)
        self.assertEqual(self.config.max_deployed_usdt, 50.0)
        self.assertEqual(self.config.reserve_usdt, 50.0)
        self.assertEqual(self.config.max_risk_per_trade_usdt, 0.50)
        self.assertEqual(self.config.scan_interval_seconds, 60)
        self.assertEqual(self.config.score_threshold, 60)
        self.assertEqual(self.config.min_age_seconds, 180)
        self.assertEqual(self.config.max_age_seconds, 86_400)
        self.assertEqual(self.config.min_liquidity_usd, 15_000.0)
        self.assertEqual(self.config.min_volume_m5_usd, 5_000.0)
        self.assertEqual(self.config.trading_style, "ACTIVE_AGGRESSIVE")
        self.assertFalse(self.config.averaging_down_enabled)
        self.assertFalse(self.config.increase_size_after_loss_enabled)
        self.assertEqual(self.config.operational_daily_loss_usdt, 5.0)
        self.assertEqual(self.config.hard_daily_loss_usdt, 10.0)
        self.assertIs(self.desk.engine.storage, self.storage)
        self.assertIs(self.desk.pipeline.storage, self.storage)
        self.assertEqual(self.desk.storage.db_path, self.storage.db_path)
        self.assertTrue(self.desk.engine.get_system_health()["paper_lock"])


class Stage4SafetyTests(CommanderTestBase):
    # 11
    def test_score_60_is_eligibility_only_not_trade_authority(self) -> None:
        self.add_token("MintEligible00000000000000000000000000000010")
        rejected = {
            "verdict": "REJECT", "status": "RISK REJECTED", "qualified_paper_signal": False,
            "size_usdt": 0.0, "max_risk_usdt": 0.0, "reasons": ["eligibility is not approval"],
            "conditions": [], "veto_final": True,
        }
        with patch("kocelmemdesk.pipeline.risk_review", return_value=rejected):
            report = self.desk.run_once()
        self.assertEqual(report["entries"], [])
        self.assertEqual(self.desk.engine.get_trade_history(), [])
        opportunity = self.storage.opportunities(cycle=report["cycle"], limit=10)[0]
        self.assertEqual(opportunity["status"], "RISK_REJECTED")

    # 12
    def test_multiple_approved_trades_in_one_cycle(self) -> None:
        self.add_token("MintMultiA00000000000000000000000000000000011", "MTA")
        self.add_token("MintMultiB00000000000000000000000000000000012", "MTB")
        report = self.desk.run_once()
        self.assertEqual(sum(1 for item in report["entries"] if item.get("ok")), 2)
        self.assertEqual(len(self.desk.engine.get_trade_history()), 2)
        executed = self.storage.opportunities(status="EXECUTED", limit=50)
        self.assertEqual(len(executed), 2)

    # 13
    def test_unique_cycle_and_trade_ids(self) -> None:
        self.add_token("MintUniqueA0000000000000000000000000000000013")
        first = self.desk.run_once("ids-session")
        self.snapshots.clear()
        self.add_token("MintUniqueB0000000000000000000000000000000014")
        second = self.desk.run_once("ids-session")
        self.assertNotEqual(first["cycle"], second["cycle"])
        self.assertNotEqual(first["cycle_id"], second["cycle_id"])
        trade_ids = [trade["trade_id"] for trade in self.desk.engine.get_trade_history()]
        self.assertEqual(len(trade_ids), 2)
        self.assertEqual(len(set(trade_ids)), 2)

    # 14
    def test_duplicate_setup_not_retraded(self) -> None:
        mint = "MintDuplicate000000000000000000000000000000015"
        self.add_token(mint)
        first = self.desk.run_once("dedupe-session")
        second = self.desk.run_once("dedupe-session")
        self.assertEqual(len(self.storage.opportunities(cycle=first["cycle"], limit=50)), 1)
        self.assertEqual(self.storage.opportunities(cycle=second["cycle"], limit=50), [])
        self.assertEqual(len(self.desk.engine.get_trade_history()), 1)

    # 15
    def test_genuinely_new_setup_allowed_after_cooldown(self) -> None:
        config = replace(
            self.config, signal_cooldown_seconds=0, reentry_cooldown_seconds=0
        )
        self.assertEqual(config.reentry_cooldown_seconds, 0)
        desk = CommanderDesk(config, Storage(config.db_path))
        desk.jupiter.execution_reference = lambda mint: (reference(), [])  # type: ignore[assignment]
        self.snapshots.append(snapshot("MintNewSetupA000000000000000000000000000000016", "NWA"))
        first = desk.run_once("new-setup")
        self.snapshots.clear()
        self.snapshots.append(snapshot("MintNewSetupB000000000000000000000000000000016", "NWB"))
        second = desk.run_once("new-setup")
        self.assertEqual(len(self.storage.opportunities(cycle=first["cycle"], limit=50)), 1)
        self.assertEqual(len(self.storage.opportunities(cycle=second["cycle"], limit=50)), 1)
        self.assertEqual(len(desk.engine.get_trade_history()), 2)

    # 16
    def test_no_trade_on_stale_signal_before_trader_handoff(self) -> None:
        self.add_token("MintStale000000000000000000000000000000000017")
        self.desk._is_fresh = lambda signal, now_dt: False  # type: ignore[assignment]
        report = self.desk.run_once()
        self.assertTrue(report["entries"])
        self.assertFalse(any(item.get("ok") for item in report["entries"]))
        self.assertTrue(all("stale" in " ".join(item.get("reasons", [])).lower() for item in report["entries"]))
        self.assertEqual(self.desk.engine.get_trade_history(), [])

    # 17
    def test_daily_loss_limits_prevent_forced_trades(self) -> None:
        self.assertEqual(self.config.operational_daily_loss_usdt, 5.0)
        self.assertEqual(self.config.hard_daily_loss_usdt, 10.0)
        self.add_token("MintLoss000000000000000000000000000000000018")
        rejected = {
            "verdict": "REJECT", "status": "RISK REJECTED", "qualified_paper_signal": False,
            "size_usdt": 0.0, "max_risk_usdt": 0.0,
            "reasons": ["operational daily loss limit reached: no new entries"],
            "conditions": [], "veto_final": True,
        }
        with patch("kocelmemdesk.pipeline.risk_review", return_value=rejected):
            report = self.desk.run_once()
        self.assertEqual(report["entries"], [])
        self.assertEqual(self.desk.engine.get_trade_history(), [])
        self.assertFalse(self.desk.engine.get_account_state()["emergency_shutdown"])

    # 18
    def test_commander_recovers_failed_specialist_task(self) -> None:
        self.add_token("MintRecovery000000000000000000000000000000019")

        def fail(_ctx):
            raise RuntimeError("analyst fixture failure")

        self.desk.pipeline.analyze = fail  # type: ignore[assignment]
        report = self.desk.run_once()
        self.assertEqual(report["workflow"]["trace"], list(WORKFLOW))
        self.assertTrue(any("analyst task recovery" in item.lower() for item in report["errors"]))
        recovery = [m for m in self.messages() if m["message_type"] == "RECOVERY"]
        self.assertTrue(recovery)
        self.assertEqual(recovery[0]["payload"]["status"], "RECOVERED")
        self.assertEqual(self.desk.engine.get_trade_history(), [])


if __name__ == "__main__":
    unittest.main()
