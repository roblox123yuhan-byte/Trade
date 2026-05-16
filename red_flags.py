"""Skeptical small-cap red-flag engine.

Outputs a 0..1 score and a human-readable reason list. Scores >=0.5 block
the trade. Many checks are heuristic — we score what is detectable from
public OHLCV/info, and explicitly list what we cannot check so the
dashboard does not pretend a clean score means a clean company.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass
class RedFlagReport:
    score: float = 0.0          # 0=clean, 1=avoid
    reasons: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)

    def add(self, weight: float, reason: str) -> None:
        self.score = min(1.0, self.score + weight)
        self.reasons.append(f"[{weight:+.2f}] {reason}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": round(self.score, 3),
            "reasons": self.reasons,
            "unchecked": self.unchecked,
        }


def evaluate(symbol: str, bars: pd.DataFrame, info: dict[str, Any] | None = None) -> RedFlagReport:
    """Score a candidate. `info` is an optional dict from a fundamental
    feed (yfinance .info or similar). Many fields are best-effort.
    """
    r = RedFlagReport()
    info = info or {}

    # --- price action heuristics on intraday bars ---
    if bars is not None and not bars.empty and len(bars) >= 20:
        closes = bars["close"]
        first = closes.iloc[0]
        last = closes.iloc[-1]
        pct_move = (last / first - 1) * 100 if first else 0
        if pct_move > 40:
            r.add(0.35, f"Already extended +{pct_move:.0f}% on session — late entry risk")
        elif pct_move > 25:
            r.add(0.15, f"Extended +{pct_move:.0f}% on session")

        vol = bars["volume"]
        if (vol.tail(5).mean() < vol.head(5).mean() * 0.5) and pct_move > 10:
            r.add(0.15, "Volume drying up after a run-up")

        # parabolic last few bars
        if len(closes) >= 10:
            ret_5 = (closes.iloc[-1] / closes.iloc[-6] - 1) * 100
            if ret_5 > 20:
                r.add(0.25, f"Parabolic last 5m: +{ret_5:.0f}%")

    # --- fundamental / structural ---
    float_shares = info.get("floatShares") or info.get("sharesFloat")
    if float_shares and float_shares < 5_000_000:
        r.add(0.10, f"Tiny float ({float_shares:,.0f}) — squeeze risk both ways")

    short_pct = info.get("shortPercentOfFloat") or 0
    if short_pct and short_pct > 0.30:
        r.add(0.10, f"Very high short interest {short_pct*100:.0f}% — violent moves")

    market_cap = info.get("marketCap") or 0
    if market_cap and market_cap < 30_000_000:
        r.add(0.20, f"Micro-cap (<$30M cap) — dilution and gap risk")

    # auditor / going-concern keywords if a description/longBusinessSummary is provided
    text = " ".join(str(info.get(k, "")) for k in ("longBusinessSummary", "auditOpinion")).lower()
    for kw, w, label in [
        ("going concern", 0.40, "Going-concern language detected"),
        ("reverse stock split", 0.20, "Recent reverse split"),
        ("at-the-market", 0.25, "ATM offering disclosed"),
        ("shelf registration", 0.15, "Shelf registration on file"),
        ("convertible note", 0.15, "Convertible notes outstanding"),
        ("toxic", 0.20, "Toxic-financing language"),
    ]:
        if kw in text:
            r.add(w, label)

    # things we cannot check from generic feeds — be honest about it
    r.unchecked.extend([
        "SEC filings for recent S-1/S-3/424B (offerings)",
        "Insider Form 4 selling cadence",
        "Promotional press-release patterns",
        "Auditor changes (8-K Item 4.01)",
        "Cash runway from latest 10-Q",
    ])

    return r
