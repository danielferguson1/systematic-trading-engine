"""1-minute SIP bars for SPY and QQQ, regular session only (Alpaca's calendar, so half days end at 13:00),
2016-01 .. 2026-11-06. Resumable: one pickle per symbol-quarter in OUT/parts, combined at the end.

    python -u fetch_1m_etf.py intraday
"""
import os
import pickle
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pandas as pd
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.requests import GetCalendarRequest

OUT = sys.argv[1]
ET = "America/New_York"
KEY, SEC = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
END = pd.Timestamp("2026-11-06 23:59", tz=ET)
SYMS = tuple(sys.argv[2].split(",")) if len(sys.argv) > 2 else ("SPY", "QQQ")
data = StockHistoricalDataClient(KEY, SEC)

cal_path = os.path.join(OUT, "calendar.pkl")
if not os.path.exists(cal_path):
    cal = TradingClient(KEY, SEC, paper=True).get_calendar(GetCalendarRequest(start=date(2015, 12, 1),
                                                                              end=date(2026, 11, 6)))
    def ts(x):
        x = pd.Timestamp(x)
        return x.tz_localize(ET) if x.tzinfo is None else x.tz_convert(ET)
    pickle.dump(pd.DataFrame([(c.date, ts(c.open), ts(c.close)) for c in cal], columns=["date", "open", "close"]),
                open(cal_path, "wb"))
cal = pickle.load(open(cal_path, "rb")).set_index("date")
print(f"calendar: {len(cal)} sessions, half days: {int((cal.close.dt.hour < 16).sum())}", flush=True)

quarters = pd.period_range("2016Q1", "2026Q4", freq="Q")


def fetch(item):
    sym, q = item
    path = os.path.join(OUT, "parts", f"{sym}-{q}.pkl")
    if os.path.exists(path):
        return item, "cached"
    start = pd.Timestamp(q.start_time).tz_localize(ET)
    end = min(pd.Timestamp(q.end_time).tz_localize(ET), END)
    if start > END:
        return item, "future"
    df = data.get_stock_bars(StockBarsRequest(symbol_or_symbols=sym, timeframe=TimeFrame.Minute, start=start, end=end,
                                              feed=DataFeed.SIP, adjustment=Adjustment.RAW)).df
    if len(df):
        df = df.loc[sym][["open", "high", "low", "close", "volume", "vwap"]]
        t = df.index.tz_convert(ET)
        day = pd.Index(t.date)
        o = cal["open"].reindex(day).to_numpy()
        c = cal["close"].reindex(day).to_numpy()
        keep = (pd.notna(o)) & (t >= pd.DatetimeIndex(o)) & (t < pd.DatetimeIndex(c))
        df = df[keep].astype("float64")
    pickle.dump(df, open(path, "wb"))
    return item, len(df)


items = [(s, q) for s in SYMS for q in quarters]
with ThreadPoolExecutor(4) as pool:
    for n, (item, result) in enumerate(pool.map(fetch, items), 1):
        print(f"{n}/{len(items)} {item[0]} {item[1]}: {result}", flush=True)
for s in SYMS:
    parts = [pickle.load(open(os.path.join(OUT, "parts", f"{s}-{q}.pkl"), "rb")) for q in quarters
             if os.path.exists(os.path.join(OUT, "parts", f"{s}-{q}.pkl"))]
    full = pd.concat([p for p in parts if len(p)]).sort_index()
    full = full[~full.index.duplicated()]
    pickle.dump(full, open(os.path.join(OUT, f"{s}_1m.pkl"), "wb"))
    print(f"{s}: {len(full)} bars, {full.index[0]} .. {full.index[-1]}", flush=True)
print("done", flush=True)
