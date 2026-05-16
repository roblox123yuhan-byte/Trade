"""Account-level risk gates: per-trade sizing, daily/weekly loss limits,
concurrency and exposure caps, time-of-day rules.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Optional

import pandas as pd
import pytz

from config import CONFIG

ET = pytz.timezone("America/New_York")


@dataclass
class RiskDecision:
    allowed: bool
    reason: str
    qty: int = 0
    risk_gbp: float = 0.0


def _now_et() -> datetime:
    return datetime.now(timezone.utc).astimezone(ET)


def market_status() -> str:
    n = _now_et()
    if n.weekday() >= 5:
        return "CLOSED_WEEKEND"
    open_t, close_t = time(9, 30), time(16, 0)
    if n.time() < open_t:
        return "PRE_MARKET"
    if n.time() >= close_t:
        return "AFTER_HOURS"
    return "OPEN"


def time_to_close_minutes() -> int:
    n = _now_et()
    close = ET.localize(datetime.combine(n.date(), time(16, 0)))
    return max(0, int((close - n).total_seconds() // 60))


def first_n_minutes(n: int = 5) -> bool:
    now = _now_et()
    open_dt = ET.localize(datetime.combine(now.date(), time(9, 30)))
    return open_dt <= now < open_dt + timedelta(minutes=n)


def session_pnl_gbp(closed_today: pd.DataFrame) -> float:
    if closed_today.empty:
        return 0.0
    return float(closed_today["realised_pnl_gbp"].sum())


def evaluate(
    entry_usd: float, stop_usd: float, usdgbp: float,
    balance_gbp: float, open_count: int,
    open_exposure_gbp: float,
    closed_today_pnl_gbp: float, closed_week_pnl_gbp: float,
) -> RiskDecision:
    status = market_status()
    if status != "OPEN":
        return RiskDecision(False, f"market {status}")
    if first_n_minutes(5) and not CONFIG.allow_first_5_min:
        return RiskDecision(False, "within first 5m of session (disabled)")
    if time_to_close_minutes() <= 20:
        return RiskDecision(False, "within final 20m of session — no new trades")
    if open_count >= CONFIG.max_open_trades:
        return RiskDecision(False, f"max open trades ({CONFIG.max_open_trades}) reached")

    # daily / weekly loss circuit breakers
    if closed_today_pnl_gbp <= -balance_gbp * CONFIG.max_daily_loss_pct / 100:
        return RiskDecision(False, f"daily loss limit hit ({closed_today_pnl_gbp:.2f} GBP)")
    if closed_week_pnl_gbp <= -balance_gbp * CONFIG.max_weekly_loss_pct / 100:
        return RiskDecision(False, f"weekly loss limit hit ({closed_week_pnl_gbp:.2f} GBP)")

    # sizing
    risk_per_share_usd = entry_usd - stop_usd
    if risk_per_share_usd <= 0:
        return RiskDecision(False, "non-positive risk per share")
    risk_gbp = balance_gbp * CONFIG.risk_per_trade_pct / 100
    risk_usd = risk_gbp / usdgbp
    qty = math.floor(risk_usd / risk_per_share_usd)
    if qty < 1:
        return RiskDecision(False, "computed qty < 1 share — account too small for this stop")

    notional_gbp = qty * entry_usd * usdgbp
    if open_exposure_gbp + notional_gbp > balance_gbp * CONFIG.max_exposure_pct / 100:
        # try to shrink
        max_extra = balance_gbp * CONFIG.max_exposure_pct / 100 - open_exposure_gbp
        if max_extra <= 0:
            return RiskDecision(False, "max exposure reached")
        qty = math.floor(max_extra / (entry_usd * usdgbp))
        if qty < 1:
            return RiskDecision(False, "exposure cap would force qty < 1")

    return RiskDecision(True, "ok", qty=qty, risk_gbp=round(risk_gbp, 2))
