"""Smoke tests — imports, real-money guard, sizing, red-flag eval, simulator."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import pytest

import simulator
import risk_manager
import red_flags
from data_provider import Quote


def test_real_money_guard_is_off():
    assert simulator.REAL_MONEY_TRADING_ALLOWED is False


def test_real_money_endpoint_blocked():
    with pytest.raises(simulator.RealMoneyBlocked):
        simulator.place_real_order("AAPL", 1, "buy")


def test_pnl_includes_commission():
    pnl = simulator.pnl_gbp(entry_usd=10.0, exit_usd=11.0, qty=10, usdgbp=0.8, commission_gbp=1.0)
    # gross = 1*10*0.8 = 8 GBP, minus 2 GBP commission = 6 GBP
    assert pnl == 6.0


def test_red_flag_blocks_parabolic():
    # 25 bars: flat 1.0 then ramps to 1.8 (parabolic last 5 + extended session)
    closes = [1.0] * 15 + [1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.75, 1.78, 1.8]
    bars = pd.DataFrame({
        "high":   [c * 1.01 for c in closes],
        "low":    [c * 0.99 for c in closes],
        "close":  closes,
        "volume": [10000] * len(closes),
    })
    r = red_flags.evaluate("FAKE", bars)
    assert r.score > 0  # extension / parabolic detected
    assert any("Parabolic" in x or "Extended" in x or "extended" in x for x in r.reasons)


def test_risk_manager_rejects_undersized():
    # 0.75% of £500 = £3.75. risk per share $5 → ~$4 risk → qty would be <1.
    d = risk_manager.evaluate(
        entry_usd=10.0, stop_usd=5.0, usdgbp=0.8,
        balance_gbp=500.0, open_count=0, open_exposure_gbp=0.0,
        closed_today_pnl_gbp=0.0, closed_week_pnl_gbp=0.0,
    )
    # decision depends on market hours — when market is closed it returns
    # "market ...". Either way it must NOT be allowed for £500 with $5 stop.
    assert d.allowed is False


def test_quote_stale_detection():
    from datetime import datetime, timezone, timedelta
    q = Quote("X", 1.0, 0.99, 1.01, 0, datetime.now(timezone.utc) - timedelta(seconds=300),
              "REALTIME", "test")
    assert q.is_stale is True
