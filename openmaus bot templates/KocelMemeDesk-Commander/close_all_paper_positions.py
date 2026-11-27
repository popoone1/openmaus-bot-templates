"""Close every open paper position through the one shared PaperEngine.

User-requested, PAPER-only operation. No direct ledger writes, no live orders.
Fresh market data is fetched from the existing DexScreener client before each exit.
"""

from __future__ import annotations

import json
from pathlib import Path

from kocelmemdesk import LIVE_TRADING, MODE
from kocelmemdesk.config import Config
from kocelmemdesk.engine import PaperEngine
from kocelmemdesk.sources import DexScreenerClient, HttpClient
from kocelmemdesk.storage import Storage

ROOT = Path(__file__).resolve().parent


def main() -> int:
    if MODE != "PAPER" or LIVE_TRADING != "LOCKED":
        raise SystemExit("refusing to close positions outside PAPER/LOCKED")

    config = Config.from_env(str(ROOT))
    storage = Storage(config.db_path)
    storage.initialize()
    engine = PaperEngine(config, storage)
    http = HttpClient(config)
    dex = DexScreenerClient(config, http)

    open_positions = engine.get_open_positions()
    results = []
    for position in open_positions:
        mint = position["mint"]
        observations, statuses = dex.refresh_markets([mint])
        candidates = [
            row for row in observations
            if row.get("mint") == mint and row.get("price_usd") and row.get("observed_at")
        ]
        if not candidates:
            results.append({
                "ok": False,
                "position_id": position["position_id"],
                "mint": mint,
                "reason": "fresh market data unavailable; exit deferred by shared engine policy",
                "source_statuses": [s.to_dict() for s in statuses],
            })
            continue
        snapshot = candidates[0]
        cycle = int(storage.get_state("cycle", 0) or 0)
        storage.save_snapshot(cycle, snapshot)
        result = dict(engine.close_position(
            position["position_id"],
            market=snapshot,
            exit_type="MANUAL",
            reason="USER_REQUEST_CLOSE_ALL_BEFORE_FULL_AUTOMATION",
        ))
        result["mint"] = mint
        result["symbol"] = position.get("symbol")
        result["observed_at"] = snapshot.get("observed_at")
        results.append(result)

    print(json.dumps({
        "mode": MODE,
        "live_trading": LIVE_TRADING,
        "requested": len(open_positions),
        "results": results,
        "account": engine.get_account_state(),
        "open_positions_after": engine.get_open_positions(),
    }, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
