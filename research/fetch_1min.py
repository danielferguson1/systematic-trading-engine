"""1-minute SIP bars, 9:30-15:50 ET, for each day's top 20 stocks in play (from sip/candidates.pkl).
Resumable: skips days already in sip/inplay1m.pkl, checkpoints every 25 days and on any error.

    python -u fetch_1min.py sip
"""
import os
import pickle
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame

OUT = sys.argv[1]
ET = "America/New_York"
TOP = 20
WORKERS = 6
data = StockHistoricalDataClient(os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY"))
_lock, _last = threading.Lock(), [0.0]


def _pace(gap=0.5):
    with _lock:
        wait = _last[0] + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.monotonic()


def fetch(item):
    day, symbols = item
    t0 = pd.Timestamp(day).tz_localize(ET) + pd.Timedelta(hours=9, minutes=30)
    for attempt in range(8):
        try:
            _pace()
            df = data.get_stock_bars(StockBarsRequest(symbol_or_symbols=symbols, timeframe=TimeFrame.Minute,
                                                      start=t0, end=t0 + pd.Timedelta(hours=6, minutes=19),
                                                      feed=DataFeed.SIP, adjustment=Adjustment.SPLIT)).df
            return day, df[["open", "high", "low", "close", "volume"]].astype("float32")
        except Exception as e:
            print("  retry", attempt, day, str(e)[:100], flush=True)
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"giving up on {day}")


cand = pickle.load(open(os.path.join(OUT, "candidates.pkl"), "rb"))
today = pd.Timestamp.now(tz=ET).date()
top = (cand[(cand["open"] >= 5) & (cand["date"] < today)]
       .sort_values("rvol", ascending=False).groupby("date").head(TOP))
path = os.path.join(OUT, "inplay1m.pkl")
done = pickle.load(open(path, "rb")) if os.path.exists(path) else {}
todo = [(d, sorted(g["symbol"])) for d, g in top.groupby("date") if d not in done]
print(f"1m: {len(done)} days saved, {len(todo)} to go", flush=True)
try:
    with ThreadPoolExecutor(WORKERS) as pool:
        for n, (day, df) in enumerate(pool.map(fetch, todo), 1):
            done[day] = df
            if n % 25 == 0:
                pickle.dump(done, open(path, "wb"))
                print(f"1m {len(done)}/{len(done) + len(todo) - n} {day}", flush=True)
finally:
    pickle.dump(done, open(path, "wb"))
print("done", flush=True)
