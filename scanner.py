"""Universe scanner.

For each symbol in the configured watchlist, pull a quote and recent bars,
compute spread, relative volume, dollar volume, VWAP, and flag the
breakout-above-VWAP-with-relvol setup. Returns a list of candidate dicts
the strategy module can then qualify.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from config import CONFIG
from data_provider import BaseProvider, Quote

log = logging.getLogger("scanner")


@dataclass
class Candidate:
    symbol: str
    quote: Quote
    bars: pd.DataFrame
    vwap: float
    rel_vol: float
    dollar_vol: float
    above_vwap: bool
    breakout: bool
    notes: list[str] = field(default_factory=list)

    def to_row(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "last": self.quote.last,
            "bid": self.quote.bid,
            "ask": self.quote.ask,
            "spread_pct": round(self.quote.spread_pct, 3),
            "rel_vol": round(self.rel_vol, 2),
            "dollar_vol": round(self.dollar_vol, 0),
            "vwap": round(self.vwap, 4) if self.vwap else None,
            "above_vwap": int(self.above_vwap),
            "feed_quality": self.quote.feed_quality,
        }


def _vwap(bars: pd.DataFrame) -> float:
    if bars.empty:
        return float("nan")
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3
    vol = bars["volume"].replace(0, np.nan)
    return float((tp * vol).sum() / vol.sum()) if vol.sum() else float("nan")


def _relative_volume(bars: pd.DataFrame) -> float:
    """Today's pace vs rolling-mean. Crude: compares last 10m avg to first
    20m of session avg. Without multi-day history a true RVOL is rough.
    """
    if len(bars) < 30:
        return 1.0
    recent = bars["volume"].tail(10).mean()
    base = bars["volume"].head(20).mean()
    if base <= 0:
        return 1.0
    return float(recent / base)


def scan(provider: BaseProvider) -> list[Candidate]:
    out: list[Candidate] = []
    for sym in CONFIG.watchlist:
        q = provider.quote(sym)
        if q is None:
            continue
        if q.last < CONFIG.price_min or q.last > CONFIG.price_max:
            continue
        bars = provider.bars(sym, lookback_minutes=90)
        if bars.empty or len(bars) < 10:
            continue
        vwap = _vwap(bars)
        rel_vol = _relative_volume(bars)
        dollar_vol = float((bars["close"] * bars["volume"]).tail(30).sum())
        above_vwap = bool(np.isfinite(vwap) and q.last > vwap)

        recent_high = float(bars["high"].iloc[:-1].tail(20).max()) if len(bars) > 5 else float("nan")
        breakout = bool(np.isfinite(recent_high) and q.last >= recent_high)

        out.append(Candidate(
            symbol=sym, quote=q, bars=bars, vwap=vwap, rel_vol=rel_vol,
            dollar_vol=dollar_vol, above_vwap=above_vwap, breakout=breakout,
        ))
    return out
