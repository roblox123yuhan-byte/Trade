"""Streamlit dashboard — local web UI for the paper-trading system.

Run with:  streamlit run dashboard.py
Or:        python main.py
"""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import plotly.express as px
import streamlit as st

import database as db
from config import CONFIG
from engine import get_engine
from simulator import REAL_MONEY_TRADING_ALLOWED

st.set_page_config(page_title="Paper Trading — £500 small-cap sim", layout="wide")


@st.cache_resource
def boot_engine():
    return get_engine()


eng = boot_engine()
status = eng.last_status

# ===== top banner =====
st.title("Paper Trading Simulator — small-cap momentum")
st.caption(
    f"PAPER ONLY. REAL_MONEY_TRADING_ALLOWED={REAL_MONEY_TRADING_ALLOWED}. "
    "Not financial advice. Not live trading."
)

# ===== feed + market status =====
c1, c2, c3, c4, c5 = st.columns(5)
feed_q = status["feed_quality"]
feed_colour = {"REALTIME": "🟢", "DELAYED": "🟡", "UNAVAILABLE": "🔴"}.get(feed_q, "⚪")
c1.metric("Data feed", f"{feed_colour} {feed_q}", help=f"provider: {status['provider']}")
c2.metric("Market", status["market"])
c3.metric("Autopilot", "ON" if CONFIG.autopilot else "OFF (suggestions)")
c4.metric("Engine", "running" if status["running"] else "stopped")
c5.metric("Last tick", (status["tick"] or "—")[:19].replace("T", " "))

if status.get("halted_reason"):
    st.error(f"Trading halted: {status['halted_reason']}")

# ===== money KPIs =====
bal = float(db.get_state("balance_gbp") or CONFIG.starting_balance_gbp)
open_pnl = status["open_pnl_gbp"]
total_eq = bal + open_pnl

closed = db.closed_trades()
realised = float(closed["realised_pnl_gbp"].sum()) if not closed.empty else 0.0
wins = closed[closed["realised_pnl_gbp"] > 0] if not closed.empty else pd.DataFrame()
losses = closed[closed["realised_pnl_gbp"] <= 0] if not closed.empty else pd.DataFrame()

m1, m2, m3, m4, m5, m6 = st.columns(6)
m1.metric("Starting balance", f"£{CONFIG.starting_balance_gbp:,.2f}")
m2.metric("Current balance", f"£{bal:,.2f}", delta=f"£{bal - CONFIG.starting_balance_gbp:+.2f}")
m3.metric("Open P&L", f"£{open_pnl:+,.2f}")
m4.metric("Total equity", f"£{total_eq:,.2f}")
m5.metric("Realised P&L", f"£{realised:+,.2f}")
win_rate = (len(wins) / len(closed) * 100) if not closed.empty else 0.0
m6.metric("Win rate", f"{win_rate:.0f}%", help=f"{len(wins)} / {len(closed)}")

# performance row
avg_win = wins["realised_pnl_gbp"].mean() if not wins.empty else 0.0
avg_loss = losses["realised_pnl_gbp"].mean() if not losses.empty else 0.0
gross_win = wins["realised_pnl_gbp"].sum() if not wins.empty else 0.0
gross_loss = -losses["realised_pnl_gbp"].sum() if not losses.empty else 0.0
pf = (gross_win / gross_loss) if gross_loss > 0 else float("inf") if gross_win > 0 else 0.0

p1, p2, p3, p4 = st.columns(4)
p1.metric("Avg win", f"£{avg_win:+.2f}")
p2.metric("Avg loss", f"£{avg_loss:+.2f}")
p3.metric("Profit factor", f"{pf:.2f}" if pf != float("inf") else "∞")

# max drawdown
eq = db.equity_curve()
mdd = 0.0
if not eq.empty:
    eq["peak"] = eq["total_equity_gbp"].cummax()
    eq["dd"] = eq["total_equity_gbp"] - eq["peak"]
    mdd = float(eq["dd"].min())
p4.metric("Max drawdown", f"£{mdd:+.2f}")

# ===== equity curve =====
st.subheader("Equity curve")
if not eq.empty:
    fig = px.line(eq, x="ts", y="total_equity_gbp", title=None)
    fig.add_hline(y=CONFIG.starting_balance_gbp, line_dash="dot", line_color="grey")
    st.plotly_chart(fig, use_container_width=True)
else:
    st.info("No equity snapshots yet — engine writes one per tick.")

# ===== open positions =====
st.subheader("Open paper positions")
opens = db.open_trades()
if opens.empty:
    st.write("None.")
else:
    show = opens[["id", "symbol", "qty", "entry_price", "stop_price",
                  "tp1_price", "tp2_price", "entry_time", "feed_quality",
                  "red_flag_score", "entry_rationale"]]
    st.dataframe(show, use_container_width=True, hide_index=True)

# ===== scanner candidates =====
st.subheader("Latest scan")
cand = pd.DataFrame(status.get("candidates_last") or [])
if cand.empty:
    st.caption("Waiting for first scan…")
else:
    st.dataframe(
        cand[["symbol", "last", "bid", "ask", "spread_pct", "rel_vol",
              "dollar_vol", "vwap", "above_vwap", "decision", "reason",
              "red_flag_score", "rr", "feed_quality"]],
        use_container_width=True, hide_index=True,
    )

# ===== rejected (last 100) =====
with st.expander("Rejected trades (last 100)", expanded=False):
    rej = db.df(
        "SELECT ts, symbol, last, spread_pct, rel_vol, decision, reason, "
        "red_flag_score, red_flag_detail FROM scans "
        "WHERE decision='REJECTED' ORDER BY id DESC LIMIT 100"
    )
    st.dataframe(rej, use_container_width=True, hide_index=True)

# ===== closed trades =====
st.subheader("Closed paper trades")
if closed.empty:
    st.write("None yet.")
else:
    st.dataframe(
        closed[["id", "symbol", "qty", "entry_price", "exit_price",
                "exit_reason", "realised_pnl_gbp", "entry_time",
                "exit_time", "red_flag_score"]],
        use_container_width=True, hide_index=True,
    )

# ===== daily summary =====
st.subheader("Daily / weekly / monthly summary")
if not closed.empty:
    c = closed.copy()
    c["day"] = c["exit_time"].str[:10]
    daily = c.groupby("day").agg(
        trades=("id", "count"),
        pnl_gbp=("realised_pnl_gbp", "sum"),
        wins=("realised_pnl_gbp", lambda s: (s > 0).sum()),
    ).reset_index().sort_values("day", ascending=False)
    st.dataframe(daily, use_container_width=True, hide_index=True)
else:
    st.caption("No closed trades yet.")

st.caption(
    "Disclaimer: educational simulation only. No real orders are placed. "
    "Delayed/free data feeds are clearly labelled DELAYED."
)
