"""Daily SIP bars (split + dividend adjusted = total return) for a set of ETFs, 2015-06 .. 2026-11-06.

    python fetch_daily.py daily
"""
import os
import pickle
import sys

import pandas as pd
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame

SYMS = ["SPY", "QQQ", "IWM", "DIA", "EFA", "EEM", "VNQ", "TLT", "IEF", "AGG", "GLD", "DBC", "BIL", "SHY", "SH", "PSQ"]
c = StockHistoricalDataClient(os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY"))
out = {}
for adj in (Adjustment.ALL, Adjustment.SPLIT):
    raw = c.get_stock_bars(StockBarsRequest(symbol_or_symbols=SYMS, timeframe=TimeFrame.Day,
                                            start=pd.Timestamp("2015-06-01", tz="America/New_York"),
                                            end=pd.Timestamp("2026-11-06 23:59", tz="America/New_York"),
                                            feed=DataFeed.SIP, adjustment=adj)).df
    out[adj.value] = raw[["open", "high", "low", "close", "volume"]]
pickle.dump(out, open(os.path.join(sys.argv[1], "etf_daily.pkl"), "wb"))
d = out["all"]
for s in SYMS:
    if s in d.index.get_level_values(0):
        x = d.loc[s]
        print(f"{s}: {len(x)} days {x.index[0].date()} .. {x.index[-1].date()}")
