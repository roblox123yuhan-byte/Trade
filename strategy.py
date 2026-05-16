"""Signal qualification on top of scanner candidates.

The veteran framework: every candidate must produce explicit answers to a
fixed set of questions. If any answer is bad, the trade is rejected and
the reason logged.

Long-only small-cap momentum breakout for the MVP.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from config import CONFIG
from red_flags import RedFlagReport, evaluate as red_eval
from scanner import Candidate


@dataclass
class Signal:
    candidate: Candidate
    accept: bool
    reason: str
    entry: float
    stop: float
    tp1: float
    tp2: float
    rr: float
    red_flag: RedFlagReport
    framework: dict[str, str]


def _atr_proxy(bars) -> float:
    """ATR-ish using high-low range of last 14 bars."""
    if bars.empty or len(bars) < 5:
        return 0.0
    rng = (bars["high"] - bars["low"]).tail(14)
    return float(rng.mean())


def qualify(c: Candidate) -> Signal:
    q = c.quote
    bars = c.bars
    rf = red_eval(c.symbol, bars)

    # Veteran framework — explicit answers
    framework: dict[str, str] = {
        "catalyst": "unknown (no news feed wired) — treat as non-catalysed",
        "extended": f"session move {(q.last / bars['close'].iloc[0] - 1) * 100:+.1f}%",
        "liquidity": f"30m $vol≈${c.dollar_vol:,.0f}, spread {q.spread_pct:.2f}%",
        "exit_safety": "ok" if c.dollar_vol > CONFIG.min_dollar_volume else "thin — risky",
        "invalidation": "below VWAP or recent swing low",
        "gap_risk": "intraday only by default; stop may slip on news halts",
        "red_flag_score": f"{rf.score:.2f}",
        "avoid_reasons": "; ".join(rf.reasons) or "none flagged",
        "accept_reasons": "",
    }

    # Hard rejects
    if q.is_stale:
        return _reject(c, f"quote stale ({q.age_seconds:.0f}s old)", rf, framework)
    if q.spread_pct > CONFIG.max_spread_pct:
        return _reject(c, f"spread {q.spread_pct:.2f}% > {CONFIG.max_spread_pct}%", rf, framework)
    if c.dollar_vol < CONFIG.min_dollar_volume:
        return _reject(c, f"thin liquidity ${c.dollar_vol:,.0f}", rf, framework)
    if c.rel_vol < CONFIG.min_relative_volume:
        return _reject(c, f"rel-vol {c.rel_vol:.2f} < {CONFIG.min_relative_volume}", rf, framework)
    if not c.above_vwap:
        return _reject(c, "price below VWAP — no long bias", rf, framework)
    if not c.breakout:
        return _reject(c, "no fresh breakout vs recent 20-bar high", rf, framework)
    if rf.score >= 0.5:
        return _reject(c, f"red-flag score {rf.score:.2f} >= 0.50", rf, framework)

    # Entry/stop/targets — stop below VWAP and recent swing low; ATR floor
    atr = _atr_proxy(bars)
    swing_low = float(bars["low"].tail(15).min())
    raw_stop = max(min(swing_low, c.vwap * 0.997), q.last - max(atr * 1.5, q.last * 0.02))
    # raw_stop is min of swing_low and 0.3% below VWAP, but never further than 1.5*ATR or 2% from price
    stop = min(raw_stop, q.last - max(atr, q.last * 0.01))  # ensure stop is below entry
    risk_per_share = q.last - stop
    if risk_per_share <= 0:
        return _reject(c, "stop calc invalid (>= entry)", rf, framework)

    tp1 = q.last + risk_per_share * 1.5
    tp2 = q.last + risk_per_share * 3.0
    rr = (tp1 - q.last) / risk_per_share

    if rr < 1.5:
        return _reject(c, f"R:R {rr:.2f} below 1.5", rf, framework)

    framework["accept_reasons"] = (
        f"VWAP-supported breakout, RVOL {c.rel_vol:.2f}, "
        f"liquidity ${c.dollar_vol:,.0f}, R:R {rr:.2f}, red-flag {rf.score:.2f}"
    )

    return Signal(
        candidate=c, accept=True,
        reason="VWAP breakout with RVOL and acceptable red-flag score",
        entry=q.ask,                  # buy at ask (realistic)
        stop=round(stop, 4),
        tp1=round(tp1, 4),
        tp2=round(tp2, 4),
        rr=round(rr, 2),
        red_flag=rf,
        framework=framework,
    )


def _reject(c: Candidate, reason: str, rf: RedFlagReport, framework: dict) -> Signal:
    return Signal(
        candidate=c, accept=False, reason=reason,
        entry=float("nan"), stop=float("nan"), tp1=float("nan"), tp2=float("nan"),
        rr=float("nan"), red_flag=rf, framework=framework,
    )
