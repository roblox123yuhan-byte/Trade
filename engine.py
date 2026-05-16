"""Background engine: scan -> qualify -> risk -> simulate -> persist.

Runs as a daemon thread started from the dashboard. Reads engine
parameters from config, writes everything to SQLite, and exposes a small
status dict for the UI.
"""
from __future__ import annotations

import logging
import threading
import time
import traceback
from datetime import datetime, timezone, timedelta
from typing import Optional

import pandas as pd

import database as db
from config import CONFIG
from data_provider import make_provider, get_usdgbp
from scanner import scan
from strategy import qualify, Signal
from red_flags import RedFlagReport
import risk_manager
import simulator

log = logging.getLogger("engine")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

TICK_SECONDS = 30


class Engine:
    def __init__(self) -> None:
        self.provider = make_provider()
        self.usdgbp = get_usdgbp()
        self.thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.last_status: dict = {
            "running": False,
            "tick": None,
            "provider": self.provider.name,
            "feed_quality": self.provider.feed_quality,
            "market": "?",
            "autopilot": CONFIG.autopilot,
            "halted_reason": None,
            "balance_gbp": CONFIG.starting_balance_gbp,
            "open_pnl_gbp": 0.0,
            "candidates_last": [],
        }
        db.init_db()
        if db.get_state("balance_gbp") is None:
            db.set_state("balance_gbp", CONFIG.starting_balance_gbp)
        # one-time real-money guard advert
        log.warning("PAPER TRADING ONLY. REAL_MONEY_TRADING_ALLOWED=%s",
                    simulator.REAL_MONEY_TRADING_ALLOWED)

    # ---------- lifecycle ----------
    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self._stop.clear()
        self.thread = threading.Thread(target=self._run, name="paper-engine", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ---------- main loop ----------
    def _run(self) -> None:
        self.last_status["running"] = True
        log.info("engine loop start, provider=%s feed=%s", self.provider.name, self.provider.feed_quality)
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                log.error("tick error:\n%s", traceback.format_exc())
            self._stop.wait(TICK_SECONDS)
        self.last_status["running"] = False
        log.info("engine loop stopped")

    def _tick(self) -> None:
        now = datetime.now(timezone.utc)
        market = risk_manager.market_status()
        self.last_status["tick"] = now.isoformat()
        self.last_status["market"] = market

        # manage open positions every tick (even if market closing)
        self._manage_open_positions()

        # equity snapshot
        bal = float(db.get_state("balance_gbp") or CONFIG.starting_balance_gbp)
        open_pnl = self._open_pnl_gbp()
        db.snapshot_equity(bal, open_pnl)
        self.last_status["balance_gbp"] = bal
        self.last_status["open_pnl_gbp"] = open_pnl

        if market != "OPEN":
            self.last_status["halted_reason"] = f"market {market}"
            return

        # loss-limit halt check
        halt = self._loss_halt_reason(bal)
        if halt:
            self.last_status["halted_reason"] = halt
            return
        self.last_status["halted_reason"] = None

        # scan + qualify
        candidates = scan(self.provider)
        scan_rows = []
        accepted: list[Signal] = []
        for c in candidates:
            sig = qualify(c)
            row = c.to_row()
            row.update({
                "ts": now.isoformat(),
                "decision": "ACCEPTED" if sig.accept else "REJECTED",
                "reason": sig.reason,
                "red_flag_score": sig.red_flag.score,
                "red_flag_detail": "; ".join(sig.red_flag.reasons),
                "rr": sig.rr if sig.accept else None,
            })
            scan_rows.append(row)
            if sig.accept:
                accepted.append(sig)
        db.log_scan(scan_rows)
        self.last_status["candidates_last"] = scan_rows

        if not CONFIG.autopilot:
            return  # in suggestion mode we stop here

        # try to take the best accepted signal (highest R:R, lowest red-flag)
        accepted.sort(key=lambda s: (-s.rr, s.red_flag.score))
        for sig in accepted:
            if self._already_open(sig.candidate.symbol):
                continue
            self._try_enter(sig)

    # ---------- helpers ----------
    def _already_open(self, symbol: str) -> bool:
        df = db.df("SELECT 1 FROM trades WHERE symbol=? AND status='OPEN' LIMIT 1", (symbol,))
        return not df.empty

    def _loss_halt_reason(self, balance_gbp: float) -> Optional[str]:
        today = datetime.now(timezone.utc).date().isoformat()
        week_start = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        d_today = db.df(
            "SELECT COALESCE(SUM(realised_pnl_gbp),0) AS s FROM trades "
            "WHERE status='CLOSED' AND substr(exit_time,1,10)=?",
            (today,),
        )["s"].iloc[0]
        d_week = db.df(
            "SELECT COALESCE(SUM(realised_pnl_gbp),0) AS s FROM trades "
            "WHERE status='CLOSED' AND exit_time>=?",
            (week_start,),
        )["s"].iloc[0]
        if d_today <= -balance_gbp * CONFIG.max_daily_loss_pct / 100:
            return f"daily loss limit hit ({d_today:.2f} GBP)"
        if d_week <= -balance_gbp * CONFIG.max_weekly_loss_pct / 100:
            return f"weekly loss limit hit ({d_week:.2f} GBP)"
        return None

    def _open_pnl_gbp(self) -> float:
        opens = db.open_trades()
        if opens.empty:
            return 0.0
        total = 0.0
        for _, t in opens.iterrows():
            q = self.provider.quote(t["symbol"])
            if q is None:
                continue
            gross_usd = (q.last - t["entry_price"]) * t["qty"]
            total += gross_usd * (t["fx_usdgbp"] or self.usdgbp)
        return round(total, 2)

    def _try_enter(self, sig: Signal) -> None:
        bal = float(db.get_state("balance_gbp") or CONFIG.starting_balance_gbp)
        opens = db.open_trades()
        open_exposure_gbp = float(
            (opens["entry_price"] * opens["qty"] * opens["fx_usdgbp"]).sum()
        ) if not opens.empty else 0.0

        today = datetime.now(timezone.utc).date().isoformat()
        week_start = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        d_today = db.df(
            "SELECT COALESCE(SUM(realised_pnl_gbp),0) AS s FROM trades "
            "WHERE status='CLOSED' AND substr(exit_time,1,10)=?", (today,),
        )["s"].iloc[0]
        d_week = db.df(
            "SELECT COALESCE(SUM(realised_pnl_gbp),0) AS s FROM trades "
            "WHERE status='CLOSED' AND exit_time>=?", (week_start,),
        )["s"].iloc[0]

        decision = risk_manager.evaluate(
            entry_usd=sig.entry, stop_usd=sig.stop,
            usdgbp=self.usdgbp, balance_gbp=bal,
            open_count=len(opens), open_exposure_gbp=open_exposure_gbp,
            closed_today_pnl_gbp=float(d_today), closed_week_pnl_gbp=float(d_week),
        )
        if not decision.allowed:
            log.info("risk reject %s: %s", sig.candidate.symbol, decision.reason)
            return

        recent_vol = float(sig.candidate.bars["volume"].tail(5).sum())
        fill = simulator.simulate_entry(sig.candidate.quote, decision.qty, recent_vol)
        if not fill.filled or fill.qty < 1:
            log.info("fill fail %s: %s", sig.candidate.symbol, fill.reason)
            return

        trade = {
            "symbol": sig.candidate.symbol, "side": "long", "status": "OPEN",
            "entry_time": datetime.now(timezone.utc).isoformat(),
            "entry_price": fill.price, "qty": fill.qty,
            "stop_price": sig.stop, "tp1_price": sig.tp1, "tp2_price": sig.tp2,
            "trailing_stop": None,
            "slippage_bps": fill.slippage_bps,
            "commission_gbp": CONFIG.commission_per_trade_gbp,
            "fx_usdgbp": self.usdgbp,
            "risk_gbp": decision.risk_gbp,
            "entry_rationale": sig.framework.get("accept_reasons", ""),
            "red_flag_score": sig.red_flag.score,
            "red_flag_detail": "; ".join(sig.red_flag.reasons),
            "quote_ts": sig.candidate.quote.ts.isoformat(),
            "data_provider": sig.candidate.quote.provider,
            "feed_quality": sig.candidate.quote.feed_quality,
            "is_paper": 1,
        }
        tid = db.insert_trade(trade)
        log.info("PAPER ENTER #%s %s qty=%s @ %.4f stop=%.4f tp1=%.4f",
                 tid, sig.candidate.symbol, fill.qty, fill.price, sig.stop, sig.tp1)

    def _manage_open_positions(self) -> None:
        opens = db.open_trades()
        if opens.empty:
            return
        for _, t in opens.iterrows():
            q = self.provider.quote(t["symbol"])
            if q is None:
                continue
            trade_dict = t.to_dict()
            event = simulator.manage_open(trade_dict, q)
            if event is None:
                # arm trailing stop after TP1 reached but not yet sold full
                continue
            # exit
            exit_fill = simulator.simulate_exit(q, int(t["qty"]))
            if not exit_fill.filled:
                log.warning("exit fill failed for #%s: %s", t["id"], exit_fill.reason)
                continue
            pnl_gbp = simulator.pnl_gbp(
                entry_usd=float(t["entry_price"]), exit_usd=exit_fill.price,
                qty=int(t["qty"]), usdgbp=float(t["fx_usdgbp"] or self.usdgbp),
            )
            db.update_trade(int(t["id"]), {
                "status": "CLOSED",
                "exit_time": datetime.now(timezone.utc).isoformat(),
                "exit_price": exit_fill.price,
                "exit_reason": event["reason"],
                "realised_pnl_gbp": pnl_gbp,
                "realised_pnl_usd": round((exit_fill.price - float(t["entry_price"])) * float(t["qty"]), 2),
                "exit_rationale": f"{event['reason']} at {exit_fill.price:.4f}",
            })
            # update cash balance
            bal = float(db.get_state("balance_gbp") or CONFIG.starting_balance_gbp)
            db.set_state("balance_gbp", round(bal + pnl_gbp, 2))
            log.info("PAPER EXIT #%s %s -> %s @ %.4f pnl=£%.2f",
                     t["id"], t["symbol"], event["reason"], exit_fill.price, pnl_gbp)


# Streamlit-friendly singleton
_ENGINE: Optional[Engine] = None


def get_engine() -> Engine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = Engine()
        _ENGINE.start()
    return _ENGINE
