# Paper Trading Simulator — £500 small-cap momentum

A local, **paper-trading-only** sandbox that simulates a £500 GBP small-cap
intraday strategy on US-listed names. Real-time or near-real-time market
data flows through a pluggable provider layer, signals are generated and
gated by a sceptical red-flag engine, trades are simulated with realistic
spreads / slippage / commissions / FX, and everything is shown in a
Streamlit dashboard.

> **PAPER ONLY.** `simulator.REAL_MONEY_TRADING_ALLOWED = False`. Any code
> path that attempts a real broker order raises `RealMoneyBlocked`.
> This is **not** financial advice and **not** live trading.

---

## What it does

- Scans a configurable US small-cap watchlist every 30s during market hours.
- For each candidate, computes VWAP, relative volume, $-volume, spread,
  and tests for a fresh intraday breakout.
- Scores red flags (parabolic extension, tiny float, going-concern wording,
  ATM/shelf/convertibles when description is available, etc.).
- Applies a veteran-style decision framework (catalyst, extension, liquidity,
  invalidation, gap risk, why-avoid, why-still-acceptable).
- Sizes per trade at 0.75 % of account (configurable), respects max open
  trades, max exposure, max daily/weekly loss.
- Simulates entries at the ask and exits at the bid with bps slippage,
  commission per side, fails fills when the spread or volume look bad.
- Persists every scan, candidate, accepted trade, rejected trade, equity
  snapshot, and engine state in SQLite (`paper_trading.db`).
- Shows everything live on a Streamlit dashboard.

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env          # add API keys if you have them; optional
python main.py                # opens http://localhost:8501
```

If no API keys are set, the system falls back to **yfinance** and the
feed is clearly labelled `DELAYED` — it will **not** claim real-time.

## Data providers

| Provider | Real-time? | Needs |
|---|---|---|
| Finnhub  | Yes (free tier for US quotes) | `FINNHUB_API_KEY` |
| Polygon  | Yes (paid)                   | `POLYGON_API_KEY` |
| Alpaca   | `sip` paid real-time, `iex` free delayed | `ALPACA_API_KEY` + `ALPACA_API_SECRET` |
| yfinance | **Delayed** (public)         | nothing — always available |

Selection: `DATA_PROVIDER=auto` picks the first one whose credentials
are present. Set explicitly to force one. Verify each provider's
plan/feed yourself — the code labels conservatively, but exact
delay/coverage rules live in each vendor's docs.

## Autopilot vs suggestion mode

`PAPER_AUTOPILOT=true` lets the engine open and close simulated trades on
its own. `false` (default) means it only scans, qualifies, and shows
suggestions — nothing is ever entered.

## Risk defaults

| Setting | Default |
|---|---|
| Risk per trade | 0.75 % of account |
| Max open trades | 2 |
| Max exposure | 60 % of account |
| Max daily loss | 3 % |
| Max weekly loss | 7 % |
| First 5 min | blocked unless `ALLOW_FIRST_5_MIN=true` |
| Last 20 min | no new trades |
| Overnight | blocked unless `ALLOW_OVERNIGHT=true` |

When a daily or weekly limit is hit the engine halts new entries and the
dashboard shows the halt reason.

## Project structure

```
config.py          # central dataclass loaded from .env
data_provider.py   # Finnhub / Polygon / Alpaca / yfinance adapters + FX
scanner.py         # VWAP, RVOL, breakout
red_flags.py       # sceptical filter
strategy.py        # qualify candidate -> Signal + framework Q&A
risk_manager.py    # sizing, daily/weekly limits, time-of-day rules
simulator.py       # paper fills, slippage, fees, real-money guard
database.py        # SQLite schema + queries
engine.py          # background scan -> qualify -> simulate loop
dashboard.py       # Streamlit UI
main.py            # one-command entrypoint
tests/             # smoke tests
```

## Safety guarantees

- `REAL_MONEY_TRADING_ALLOWED = False` is asserted at import time.
- `simulator.place_real_order()` always raises `RealMoneyBlocked`.
- Every persisted trade has `is_paper = 1`.
- The dashboard banner shows the flag value.
- The engine refuses to trade when quotes are stale (>120s old).

## Tests

```bash
PYTHONPATH=. pytest tests/ -q
```

## Disclaimer

Educational simulation only. The author of this tool is not a registered
adviser. No real orders are placed by this software. Free / delayed
feeds are clearly labelled and trade decisions on stale data are blocked.
