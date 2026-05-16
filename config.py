"""Central configuration. Loads from .env, exposes a single Config dataclass.

PAPER TRADING ONLY. See REAL_MONEY_TRADING_ALLOWED in simulator.py.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def _bool(v: str | None, default: bool = False) -> bool:
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "y", "on"}


def _f(v: str | None, default: float) -> float:
    try:
        return float(v) if v not in (None, "") else default
    except ValueError:
        return default


def _i(v: str | None, default: int) -> int:
    try:
        return int(float(v)) if v not in (None, "") else default
    except ValueError:
        return default


@dataclass
class Config:
    # Data
    data_provider: str = os.getenv("DATA_PROVIDER", "auto").lower()
    finnhub_key: str = os.getenv("FINNHUB_API_KEY", "")
    polygon_key: str = os.getenv("POLYGON_API_KEY", "")
    alpaca_key: str = os.getenv("ALPACA_API_KEY", "")
    alpaca_secret: str = os.getenv("ALPACA_API_SECRET", "")
    alpaca_feed: str = os.getenv("ALPACA_DATA_FEED", "iex")

    # Behaviour
    autopilot: bool = _bool(os.getenv("PAPER_AUTOPILOT"), False)
    allow_overnight: bool = _bool(os.getenv("ALLOW_OVERNIGHT"), False)
    allow_first_5_min: bool = _bool(os.getenv("ALLOW_FIRST_5_MIN"), False)

    # Account
    starting_balance_gbp: float = _f(os.getenv("STARTING_BALANCE_GBP"), 500.0)
    risk_per_trade_pct: float = _f(os.getenv("RISK_PER_TRADE_PCT"), 0.75)
    max_open_trades: int = _i(os.getenv("MAX_OPEN_TRADES"), 2)
    max_exposure_pct: float = _f(os.getenv("MAX_EXPOSURE_PCT"), 60.0)
    max_daily_loss_pct: float = _f(os.getenv("MAX_DAILY_LOSS_PCT"), 3.0)
    max_weekly_loss_pct: float = _f(os.getenv("MAX_WEEKLY_LOSS_PCT"), 7.0)

    # Universe
    price_min: float = _f(os.getenv("PRICE_MIN"), 1.0)
    price_max: float = _f(os.getenv("PRICE_MAX"), 20.0)
    market_cap_min: float = _f(os.getenv("MARKET_CAP_MIN"), 50_000_000)
    market_cap_max: float = _f(os.getenv("MARKET_CAP_MAX"), 2_000_000_000)
    min_dollar_volume: float = _f(os.getenv("MIN_DOLLAR_VOLUME"), 2_000_000)
    min_relative_volume: float = _f(os.getenv("MIN_RELATIVE_VOLUME"), 2.0)
    max_spread_pct: float = _f(os.getenv("MAX_SPREAD_PCT"), 1.0)

    # Simulator
    commission_per_trade_gbp: float = _f(os.getenv("COMMISSION_PER_TRADE_GBP"), 1.0)
    slippage_bps: float = _f(os.getenv("SLIPPAGE_BPS"), 15.0)
    max_pct_of_volume: float = _f(os.getenv("MAX_PCT_OF_VOLUME"), 0.5)

    # FX
    usdgbp_rate_override: float | None = field(
        default_factory=lambda: float(os.getenv("USDGBP_RATE")) if os.getenv("USDGBP_RATE") else None
    )

    # Default starter watchlist (small-cap-ish US names; user can edit)
    # The scanner will still filter by price/volume/spread on each tick.
    watchlist: list[str] = field(default_factory=lambda: [
        "SOFI", "PLUG", "RIOT", "MARA", "BBAI", "SOUN", "RGTI", "IONQ",
        "WULF", "CIFR", "BITF", "HUT", "OPEN", "JOBY", "ACHR", "LCID",
        "FFIE", "MULN", "GME", "AMC", "BB", "NKLA", "PROG", "ATER",
    ])

    # Paths
    db_path: Path = ROOT / "paper_trading.db"
    log_path: Path = ROOT / "logs"

    def __post_init__(self) -> None:
        self.log_path.mkdir(exist_ok=True)


CONFIG = Config()
