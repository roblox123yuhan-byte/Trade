"""Realistic paper-trade simulator.

PAPER ONLY. Hard guard at the bottom: any code path that would call a
real-money broker endpoint must go through `_block_real_money()` and will
raise RealMoneyBlocked.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from config import CONFIG
from data_provider import Quote

log = logging.getLogger("simulator")

# Hard, code-level guard. Must never be flipped.
REAL_MONEY_TRADING_ALLOWED = False


class RealMoneyBlocked(RuntimeError):
    """Raised if anything in the system tries to place a real order."""


def place_real_order(*_a, **_kw):
    """Stub used to prove the guard works. Always raises."""
    _block_real_money("place_real_order")


def _block_real_money(where: str) -> None:
    if not REAL_MONEY_TRADING_ALLOWED:
        raise RealMoneyBlocked(
            f"REAL-MONEY TRADING IS DISABLED ({where}). "
            "This system is paper/sandbox only by design."
        )


@dataclass
class Fill:
    filled: bool
    price: float
    qty: int
    slippage_bps: float
    reason: str


def simulate_entry(q: Quote, qty: int, bar_volume_recent: float) -> Fill:
    """Simulate a market BUY at the ask with slippage.

    Fail the fill if:
      - spread is wider than the configured max
      - the order is too large vs recent traded volume
    """
    if q.spread_pct > CONFIG.max_spread_pct * 1.5:
        return Fill(False, 0.0, 0, 0.0, f"spread too wide at fill {q.spread_pct:.2f}%")
    cap = max(1, int(bar_volume_recent * CONFIG.max_pct_of_volume / 100))
    if qty > cap:
        # partial fill at the cap; for £500 accounts qty is tiny so this is mostly a guard
        qty = cap
    slip = CONFIG.slippage_bps / 10_000
    price = q.ask * (1 + slip)
    return Fill(True, round(price, 4), qty, CONFIG.slippage_bps, "ok")


def simulate_exit(q: Quote, qty: int, side: str = "sell") -> Fill:
    """Market SELL at the bid with slippage on the wrong side."""
    if q.spread_pct > CONFIG.max_spread_pct * 2:
        return Fill(False, 0.0, 0, 0.0, f"spread too wide at exit {q.spread_pct:.2f}%")
    slip = CONFIG.slippage_bps / 10_000
    price = q.bid * (1 - slip)
    return Fill(True, round(price, 4), qty, CONFIG.slippage_bps, "ok")


def pnl_gbp(entry_usd: float, exit_usd: float, qty: int, usdgbp: float,
            commission_gbp: float = None) -> float:
    if commission_gbp is None:
        commission_gbp = CONFIG.commission_per_trade_gbp
    gross_usd = (exit_usd - entry_usd) * qty
    gross_gbp = gross_usd * usdgbp
    # round-trip commission
    return round(gross_gbp - 2 * commission_gbp, 2)


def manage_open(trade: dict, q: Quote) -> Optional[dict]:
    """Given a live quote, decide if an open trade should exit.

    Returns an `exit_event` dict or None. Handles stop, TP1 scale-out,
    trailing stop, and time-based exit before close.
    """
    from risk_manager import time_to_close_minutes  # local to avoid cycles

    last = q.last
    stop = trade["stop_price"]
    tp1 = trade["tp1_price"]
    trailing = trade.get("trailing_stop")

    # stop hit
    if last <= stop:
        return {"reason": "STOP", "price": min(last, q.bid)}

    # trailing stop hit (engaged after TP1)
    if trailing and last <= trailing:
        return {"reason": "TRAIL", "price": min(last, q.bid)}

    # TP1 hit and trailing not yet armed
    if not trade.get("tp1_hit") and last >= tp1:
        return {"reason": "TP1", "price": max(last, q.ask)}

    # time exit
    if time_to_close_minutes() <= 5 and not CONFIG.allow_overnight:
        return {"reason": "TIME", "price": q.bid}

    return None


# Self-test the guard at import time. If anyone flips the flag they get a
# loud reminder.
assert REAL_MONEY_TRADING_ALLOWED is False, "Paper trading invariant violated"
