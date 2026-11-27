from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import LIVE_TRADING, MODE, STAGE
from .commander import WORKFLOW, CommanderDesk
from .config import Config
from .engine import PaperEngine
from .pipeline import Stage2Pipeline
from .stage3 import Stage3Desk
from .storage import Storage


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kocelmemdesk",
        description="KocelMemeDesk Stage 4 Commander-coordinated PAPER trading desk",
    )
    parser.add_argument("--root", default=None, help="workspace root for database and logs")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="run one Stage 2 market-intelligence cycle only")
    sub.add_parser("stage3-once", help="run one legacy Stage 3 shared-desk cycle (diagnostics only)")
    sub.add_parser("stage4-once", help="run one full Commander-mediated Stage 4 cycle")
    loop = sub.add_parser("loop", help="run the continuous 60-second Stage 4 Commander desk")
    loop.add_argument(
        "--stage2-only",
        action="store_true",
        help="run the Stage 2 scan loop without Commander or paper execution (testing only)",
    )
    loop.add_argument("--cycles", type=int, default=None, help="stop after N cycles (testing only)")
    sub.add_parser("status", help="show shared account, positions, workflow and analytics")
    sub.add_parser("selfcheck", help="verify PAPER lock, workflow and initialize shared storage")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    config = Config.from_env(args.root)
    storage = Storage(config.db_path)
    storage.initialize()

    if args.command == "selfcheck":
        engine = PaperEngine(config, storage)
        storage.set_state("mode", MODE)
        storage.set_state("live_trading", LIVE_TRADING)
        storage.set_state("stage", STAGE)
        result = {
            "stage": STAGE,
            "mode": MODE,
            "live_trading": LIVE_TRADING,
            "database": str(Path(config.db_path).resolve()),
            "scan_interval_seconds": config.scan_interval_seconds,
            "score_threshold": config.score_threshold,
            "workflow": list(WORKFLOW),
            "paper_lock": MODE == "PAPER" and LIVE_TRADING == "LOCKED",
            "account": engine.get_account_state(),
            "health": engine.get_system_health(),
            "workflow_summary": storage.workflow_summary(),
            "schema_version": storage.get_state("schema_version"),
        }
        print(json.dumps(result, indent=2, default=str))
        return 0

    if args.command == "once":
        report = Stage2Pipeline(config, storage).run_once()
        print(report.json())
        return 0

    if args.command == "stage3-once":
        report = Stage3Desk(config, storage).run_once()
        print(json.dumps(report, indent=2, default=str))
        return 0

    if args.command == "stage4-once":
        report = CommanderDesk(config, storage).run_once()
        print(json.dumps(report, indent=2, default=str))
        return 0

    if args.command == "loop":
        if args.stage2_only:
            Stage2Pipeline(config, storage).run_forever(max_cycles=args.cycles)
        else:
            CommanderDesk(config, storage).run_forever(max_cycles=args.cycles)
        return 0

    if args.command == "status":
        engine = PaperEngine(config, storage)
        cycles = []
        for report in storage.recent_cycles(limit=5):
            cycles.append(
                {
                    "cycle": report.get("cycle"),
                    "started_at": report.get("started_at"),
                    "duration_ms": report.get("duration_ms"),
                    "discovery_records": report.get("discovery_records"),
                    "tokens_seen": report.get("tokens_seen"),
                    "screened_in": report.get("screened_in"),
                    "qualified_signals": report.get("qualified_signals"),
                    "errors": report.get("errors"),
                }
            )
        result = {
            "stage": storage.get_state("stage", STAGE),
            "mode": storage.get_state("mode", MODE),
            "live_trading": storage.get_state("live_trading", LIVE_TRADING),
            "session_id": storage.get_state("session_id"),
            "score_threshold": config.score_threshold,
            "signal_counts": storage.signal_counts(),
            "account": engine.get_account_state(),
            "open_positions": engine.get_open_positions(),
            "exposure": engine.get_exposure(),
            "daily_risk": engine.get_daily_risk_status(),
            "analytics": engine.get_analytics(),
            "health": engine.get_system_health(),
            "workflow": list(WORKFLOW),
            "workflow_summary": storage.workflow_summary(),
            "recent_cycles": cycles,
        }
        print(json.dumps(result, indent=2, default=str))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
