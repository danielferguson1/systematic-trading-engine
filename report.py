"""Paper-trading performance: win rate from logged fills, Sharpe/drawdown from Alpaca equity history.

    python report.py --period 1M
"""
import argparse
import os
from datetime import timedelta

import pandas as pd
from dotenv import load_dotenv
from alpaca.trading.client import TradingClient
from alpaca.trading.requests import GetPortfolioHistoryRequest

import backtest
import config
import db
import metrics


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", default="1M", help="e.g. 1W, 1M, 3M, 1A")
    args = ap.parse_args()

    load_dotenv()
    client = TradingClient(os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY"), paper=True)
    hist = client.get_portfolio_history(GetPortfolioHistoryRequest(period=args.period, timeframe="1D"))
    equity = pd.Series(hist.equity, index=pd.to_datetime(hist.timestamp, unit="s", utc=True))
    equity = equity[equity > 0].dropna()

    db.init()
    pnls = metrics.round_trips(db.fills())
    print(f"Paper account, last {args.period} (win rate uses only trades logged by the bot):")
    metrics.print_summary(metrics.summarize(equity, pnls))

    slips = metrics.slippage(db.priced_orders(), db.fills())
    print("\nFill price against the price each order was decided at, all logged orders (positive = cost).\n"
          "The day-trading backtest assumes ~0.1 bps a side; +10%/yr becomes +7.5% at 1 bps, +3% at 2, 0 at ~2.7:")
    print("  " + metrics.slippage_line("day trading", [b for note, b in slips if "momentum" in note]))
    print("  " + metrics.slippage_line("swing      ", [b for note, b in slips if note.startswith("swing")]))

    sym = config.MOMENTUM_SYMBOL
    live = metrics.live_momentum_targets(db.momentum_decisions(sym))
    if live:   # the replay needs MOMENTUM_LOOKBACK sessions before the first decided day: 40 calendar days is plenty
        start = (min(day for day, _ in live) - timedelta(days=40)).isoformat()
        replay = backtest.momentum_signals(backtest.load_minute_sessions(
            os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY"), sym, start))
        same, both, diff = metrics.decision_match(live, replay)
        print(f"\nDay-trading decisions against the backtest's replay of the same days (consolidated tape; the gate to "
              f"real money asks 95%):\n  {same} of {both} checks match"
              + (f" ({same / both:.1%})" if both else "")
              + f"; {len(live) - both} not replayable yet (today's, or no data)")
        for (day, at), mine, theirs in diff[-10:]:
            print(f"  {day} {at}: bot {mine:+d}, replay {theirs:+d}")

        pnl = metrics.daily_pnl(db.fills_timed(), sym, {day for day, _ in live})[-252:]
        t = metrics.edge_t(pnl)
        print(f"\nDay-trading edge, the last {len(pnl)} sessions: ${sum(pnl) / len(pnl):+,.2f} a session"
              + (f", t = {t:+.2f}" if t is not None else "")
              + ".\n  Stop day trading and review if t is below -2 over 252 sessions: the 10-year backtest's trailing "
                "252-session t never fell below -1.24.\n  It cannot tell an edge that has merely gone (mean 0) from "
                "noise in under ~2.5 years.")


if __name__ == "__main__":
    main()
