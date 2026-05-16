"""Pluggable market-data adapters.

Each provider exposes a uniform Quote and a get_bars() for intraday bars.
The feed_quality field is one of:
    REALTIME  - sub-minute live quotes/trades
    DELAYED   - 15m+ delayed (or yfinance public feed)
    UNAVAILABLE - no working feed; trading must halt

Hard rule: if the freshest quote available is older than STALE_SECONDS,
the engine treats data as stale and refuses to trade.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

import pandas as pd
import requests

from config import CONFIG

log = logging.getLogger("data_provider")

STALE_SECONDS = 120  # if last quote older than this, refuse to trade
FX_CACHE: dict[str, tuple[float, float]] = {}  # rate, ts


@dataclass
class Quote:
    symbol: str
    last: float
    bid: float
    ask: float
    volume: float
    ts: datetime
    feed_quality: str
    provider: str
    extra: dict = field(default_factory=dict)

    @property
    def spread_pct(self) -> float:
        if self.bid <= 0 or self.ask <= 0 or self.ask < self.bid:
            return float("inf")
        mid = (self.bid + self.ask) / 2
        return (self.ask - self.bid) / mid * 100

    @property
    def age_seconds(self) -> float:
        return (datetime.now(timezone.utc) - self.ts).total_seconds()

    @property
    def is_stale(self) -> bool:
        return self.age_seconds > STALE_SECONDS


# ---------- providers ----------
class BaseProvider:
    name = "base"
    feed_quality = "UNAVAILABLE"

    def quote(self, symbol: str) -> Optional[Quote]:
        raise NotImplementedError

    def bars(self, symbol: str, lookback_minutes: int = 60) -> pd.DataFrame:
        raise NotImplementedError


class FinnhubProvider(BaseProvider):
    name = "finnhub"
    feed_quality = "REALTIME"  # free tier streams US quotes in real time

    def __init__(self, key: str) -> None:
        self.key = key
        self.s = requests.Session()

    def quote(self, symbol: str) -> Optional[Quote]:
        try:
            r = self.s.get(
                "https://finnhub.io/api/v1/quote",
                params={"symbol": symbol, "token": self.key},
                timeout=5,
            )
            j = r.json()
            if not j or j.get("c") in (None, 0):
                return None
            ts = datetime.fromtimestamp(j.get("t", time.time()), tz=timezone.utc)
            last = float(j["c"])
            # Finnhub /quote does not give bid/ask on free; approximate.
            return Quote(symbol, last, last * 0.999, last * 1.001, 0.0, ts, self.feed_quality, self.name, extra=j)
        except Exception as e:  # noqa: BLE001
            log.warning("finnhub quote %s failed: %s", symbol, e)
            return None

    def bars(self, symbol: str, lookback_minutes: int = 60) -> pd.DataFrame:
        end = int(time.time())
        start = end - lookback_minutes * 60
        try:
            r = self.s.get(
                "https://finnhub.io/api/v1/stock/candle",
                params={"symbol": symbol, "resolution": "1", "from": start, "to": end, "token": self.key},
                timeout=8,
            )
            j = r.json()
            if j.get("s") != "ok":
                return pd.DataFrame()
            return pd.DataFrame({
                "ts": pd.to_datetime(j["t"], unit="s", utc=True),
                "open": j["o"], "high": j["h"], "low": j["l"], "close": j["c"], "volume": j["v"],
            }).set_index("ts")
        except Exception as e:  # noqa: BLE001
            log.warning("finnhub bars %s failed: %s", symbol, e)
            return pd.DataFrame()


class PolygonProvider(BaseProvider):
    name = "polygon"
    feed_quality = "REALTIME"

    def __init__(self, key: str) -> None:
        self.key = key
        self.s = requests.Session()

    def quote(self, symbol: str) -> Optional[Quote]:
        try:
            r = self.s.get(
                f"https://api.polygon.io/v2/last/nbbo/{symbol}",
                params={"apiKey": self.key}, timeout=5,
            )
            j = r.json().get("results", {})
            bid = float(j.get("p") or 0)
            ask = float(j.get("P") or 0)
            ts_ns = int(j.get("t", 0))
            ts = datetime.fromtimestamp(ts_ns / 1e9, tz=timezone.utc) if ts_ns else datetime.now(timezone.utc)
            last_r = self.s.get(
                f"https://api.polygon.io/v2/last/trade/{symbol}",
                params={"apiKey": self.key}, timeout=5,
            ).json().get("results", {})
            last = float(last_r.get("p") or (bid + ask) / 2 or 0)
            if last <= 0:
                return None
            return Quote(symbol, last, bid or last * 0.999, ask or last * 1.001, 0.0, ts, self.feed_quality, self.name)
        except Exception as e:  # noqa: BLE001
            log.warning("polygon quote %s failed: %s", symbol, e)
            return None

    def bars(self, symbol: str, lookback_minutes: int = 60) -> pd.DataFrame:
        end = datetime.now(timezone.utc)
        start = end - timedelta(minutes=lookback_minutes)
        try:
            r = self.s.get(
                f"https://api.polygon.io/v2/aggs/ticker/{symbol}/range/1/minute/"
                f"{int(start.timestamp() * 1000)}/{int(end.timestamp() * 1000)}",
                params={"apiKey": self.key, "limit": 500, "adjusted": "true"}, timeout=8,
            )
            res = r.json().get("results", []) or []
            if not res:
                return pd.DataFrame()
            df = pd.DataFrame(res).rename(columns={
                "t": "ts", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume",
            })
            df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
            return df.set_index("ts")
        except Exception as e:  # noqa: BLE001
            log.warning("polygon bars %s failed: %s", symbol, e)
            return pd.DataFrame()


class AlpacaProvider(BaseProvider):
    name = "alpaca"

    def __init__(self, key: str, secret: str, feed: str = "iex") -> None:
        self.key, self.secret, self.feed = key, secret, feed
        # iex feed is delayed-ish but usable; sip is real-time paid.
        self.feed_quality = "REALTIME" if feed == "sip" else "DELAYED"
        self.s = requests.Session()
        self.s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})

    def quote(self, symbol: str) -> Optional[Quote]:
        try:
            r = self.s.get(
                f"https://data.alpaca.markets/v2/stocks/{symbol}/quotes/latest",
                params={"feed": self.feed}, timeout=5,
            )
            q = r.json().get("quote", {})
            if not q:
                return None
            bid, ask = float(q.get("bp", 0)), float(q.get("ap", 0))
            ts = datetime.fromisoformat(q["t"].replace("Z", "+00:00"))
            last = (bid + ask) / 2 if bid and ask else max(bid, ask)
            if last <= 0:
                return None
            return Quote(symbol, last, bid, ask, 0.0, ts, self.feed_quality, self.name)
        except Exception as e:  # noqa: BLE001
            log.warning("alpaca quote %s failed: %s", symbol, e)
            return None

    def bars(self, symbol: str, lookback_minutes: int = 60) -> pd.DataFrame:
        end = datetime.now(timezone.utc)
        start = end - timedelta(minutes=lookback_minutes)
        try:
            r = self.s.get(
                f"https://data.alpaca.markets/v2/stocks/{symbol}/bars",
                params={"timeframe": "1Min", "start": start.isoformat(), "end": end.isoformat(),
                        "feed": self.feed, "limit": 500}, timeout=8,
            )
            bars = r.json().get("bars", []) or []
            if not bars:
                return pd.DataFrame()
            df = pd.DataFrame(bars).rename(columns={
                "t": "ts", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume",
            })
            df["ts"] = pd.to_datetime(df["ts"], utc=True)
            return df.set_index("ts")
        except Exception as e:  # noqa: BLE001
            log.warning("alpaca bars %s failed: %s", symbol, e)
            return pd.DataFrame()


class YFinanceProvider(BaseProvider):
    """Free fallback. ALWAYS treated as DELAYED — never claims real-time."""
    name = "yfinance"
    feed_quality = "DELAYED"

    def quote(self, symbol: str) -> Optional[Quote]:
        import yfinance as yf
        try:
            t = yf.Ticker(symbol)
            fi = getattr(t, "fast_info", {}) or {}
            last = float(fi.get("last_price") or 0)
            bid = float(fi.get("bid") or 0) or last * 0.999
            ask = float(fi.get("ask") or 0) or last * 1.001
            if last <= 0:
                return None
            return Quote(symbol, last, bid, ask, float(fi.get("last_volume") or 0),
                         datetime.now(timezone.utc), self.feed_quality, self.name)
        except Exception as e:  # noqa: BLE001
            log.warning("yfinance quote %s failed: %s", symbol, e)
            return None

    def bars(self, symbol: str, lookback_minutes: int = 60) -> pd.DataFrame:
        import yfinance as yf
        period = "1d" if lookback_minutes <= 390 else "5d"
        try:
            df = yf.Ticker(symbol).history(period=period, interval="1m", auto_adjust=False)
            if df.empty:
                return pd.DataFrame()
            df.index = pd.to_datetime(df.index, utc=True)
            df = df.rename(columns=str.lower)
            return df[["open", "high", "low", "close", "volume"]].tail(lookback_minutes)
        except Exception as e:  # noqa: BLE001
            log.warning("yfinance bars %s failed: %s", symbol, e)
            return pd.DataFrame()


# ---------- selection ----------
def make_provider() -> BaseProvider:
    """Pick the best provider given configured credentials."""
    choice = CONFIG.data_provider
    if choice == "finnhub" or (choice == "auto" and CONFIG.finnhub_key):
        if CONFIG.finnhub_key:
            return FinnhubProvider(CONFIG.finnhub_key)
    if choice == "polygon" or (choice == "auto" and CONFIG.polygon_key):
        if CONFIG.polygon_key:
            return PolygonProvider(CONFIG.polygon_key)
    if choice == "alpaca" or (choice == "auto" and CONFIG.alpaca_key and CONFIG.alpaca_secret):
        if CONFIG.alpaca_key and CONFIG.alpaca_secret:
            return AlpacaProvider(CONFIG.alpaca_key, CONFIG.alpaca_secret, CONFIG.alpaca_feed)
    return YFinanceProvider()


# ---------- FX ----------
def get_usdgbp() -> float:
    """Best-effort USD/GBP rate. Cached for 1h. Override via env."""
    if CONFIG.usdgbp_rate_override:
        return float(CONFIG.usdgbp_rate_override)
    now = time.time()
    cached = FX_CACHE.get("usdgbp")
    if cached and now - cached[1] < 3600:
        return cached[0]
    try:
        import yfinance as yf
        info = yf.Ticker("GBPUSD=X").fast_info
        rate = 1.0 / float(info.get("last_price") or 1.27)
    except Exception:
        rate = 0.79  # fallback static
    FX_CACHE["usdgbp"] = (rate, now)
    return rate
