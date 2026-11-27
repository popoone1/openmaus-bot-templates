from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .config import Config
from .storage import Storage


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def performance_analytics(storage: Storage, account_state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Derive every realized-performance figure from the shared trade ledger.

    Unrealized P/L is reported separately and is never mixed into realized
    profit, win rate or profit factor.
    """
    with storage._connect() as conn:
        rows = conn.execute(
            "SELECT status,net_pnl_usdt,gross_pnl_usdt,fees_usdt,slippage_usdt,"
            "duration_seconds,exit_time,payload FROM paper_trades ORDER BY entry_time ASC"
        ).fetchall()
        account_row = conn.execute("SELECT initial_capital_usdt FROM paper_account WHERE id=1").fetchone()
        state = conn.execute("SELECT position_id FROM paper_positions WHERE status='OPEN'").fetchall()

    initial = _num(account_row["initial_capital_usdt"], 100.0) if account_row else 100.0
    closed = [row for row in rows if row["status"] == "CLOSED"]
    nets = [_num(row["net_pnl_usdt"]) for row in closed]
    gross = [_num(row["gross_pnl_usdt"]) for row in closed]
    wins = [value for value in nets if value > 0]
    losses = [value for value in nets if value < 0]
    gross_profit = sum(value for value in gross if value > 0)
    gross_loss = sum(value for value in gross if value < 0)
    net_profit = sum(nets)
    win_sum = sum(wins)
    loss_sum = abs(sum(losses))

    curve = 0.0
    peak = 0.0
    max_drawdown = 0.0
    for value in nets:
        curve += value
        peak = max(peak, curve)
        max_drawdown = max(max_drawdown, peak - curve)

    durations = [_num(row["duration_seconds"]) for row in closed if row["duration_seconds"] is not None]
    days = sorted({str(row["exit_time"])[:10] for row in closed if row["exit_time"]})
    fees = sum(_num(row["fees_usdt"]) for row in rows)
    slippage = sum(_num(row["slippage_usdt"]) for row in rows)
    account = account_state or {}

    return {
        "total_trades": len(rows),
        "open_trades": len(state),
        "closed_trades": len(closed),
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "win_rate_pct": round((len(wins) / len(closed)) * 100.0, 4) if closed else None,
        "gross_profit_usdt": round(gross_profit, 6),
        "gross_loss_usdt": round(gross_loss, 6),
        "realized_net_profit_usdt": round(net_profit, 6),
        "unrealized_pnl_usdt": round(_num(account.get("unrealized_pnl_usdt")), 6),
        "profit_factor": round(win_sum / loss_sum, 6) if loss_sum > 0 else (None if not wins else None),
        "average_win_usdt": round(win_sum / len(wins), 6) if wins else None,
        "average_loss_usdt": round(sum(losses) / len(losses), 6) if losses else None,
        "largest_win_usdt": round(max(wins), 6) if wins else None,
        "largest_loss_usdt": round(min(losses), 6) if losses else None,
        "maximum_drawdown_usdt": round(max_drawdown, 6),
        "daily_pnl_usdt": round(_num(account.get("daily_pnl_usdt")), 6),
        "fees_usdt": round(fees, 6),
        "slippage_usdt": round(slippage, 6),
        "average_trade_duration_seconds": round(sum(durations) / len(durations), 3) if durations else None,
        "trades_per_day": round(len(closed) / len(days), 4) if days else None,
        "return_on_starting_capital_pct": round((net_profit / initial) * 100.0, 6) if initial else None,
        "initial_capital_usdt": round(initial, 6),
        "basis": "shared paper_trades ledger only; unrealized P/L excluded from realized metrics",
    }
