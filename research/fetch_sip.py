"""Build the stocks-in-play dataset (SIP, whole market). Cached step by step in OUT dir.
step1 daily.pkl: daily bars, all tradable plain tickers, 2024-09-15 .. 2026-11-05
step2 open5.pkl: 9:30 five-minute bar for each day's eligible universe
step3 inplay.pkl: full-day 5-minute bars for the top 40 by relative opening volume each day"""
import os
import pickle
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
from dotenv import load_dotenv

BOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repo folder
load_dotenv(os.path.join(BOT, ".env"))
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetClass, AssetStatus
from alpaca.trading.requests import GetAssetsRequest

OUT = sys.argv[1]
KEY, SEC = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
data = StockHistoricalDataClient(KEY, SEC)
ET = "America/New_York"
START, END = pd.Timestamp("2024-09-15", tz=ET), pd.Timestamp("2026-11-06", tz=ET)
M5 = TimeFrame(5, TimeFrameUnit.Minute)


WORKERS = 12            # requests in flight; each takes ~13 s server-side, so ~55/min (limit 200/min)
_lock, _last = threading.Lock(), [0.0]


def _pace():
    """At most one request start every 0.32 s across all threads (<= ~190/min)."""
    with _lock:
        wait = _last[0] + 0.32 - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.monotonic()


def bars(symbols, tf, start, end):
    for attempt in range(6):
        try:
            _pace()
            df = data.get_stock_bars(StockBarsRequest(symbol_or_symbols=symbols, timeframe=tf, start=start, end=end,
                                                      feed=DataFeed.SIP, adjustment=Adjustment.SPLIT)).df
            return df
        except Exception as e:
            print("  retry", attempt, type(e).__name__, str(e)[:120], flush=True)
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("giving up")


def path(n):
    return os.path.join(OUT, n)


# ---- step 1
if not os.path.exists(path("daily.pkl")):
    t = TradingClient(KEY, SEC, paper=True)
    assets = t.get_all_assets(GetAssetsRequest(asset_class=AssetClass.US_EQUITY, status=AssetStatus.ACTIVE))
    syms = sorted(a.symbol for a in assets if a.tradable and re.fullmatch(r"[A-Z]{1,5}", a.symbol)
                  and str(getattr(a.exchange, "value", a.exchange)) in ("NYSE", "NASDAQ", "ARCA", "AMEX", "BATS"))
    print(len(syms), "symbols", flush=True)
    parts = []
    for i in range(0, len(syms), 200):
        df = bars(syms[i:i + 200], TimeFrame.Day, START, END)
        if len(df):
            parts.append(df[["open", "high", "low", "close", "volume"]])
        print(f"daily {i + 200}/{len(syms)}", flush=True)
    pickle.dump(pd.concat(parts), open(path("daily.pkl"), "wb"))
if os.path.exists(path("elig.pkl")):
    elig = pickle.load(open(path("elig.pkl"), "rb"))
else:
    daily = pickle.load(open(path("daily.pkl"), "rb"))

    # eligible universe per day, using only information before that day
    d = daily.reset_index()
    d["date"] = d["timestamp"].dt.tz_convert(ET).dt.date
    d = d.sort_values(["symbol", "date"])
    g = d.groupby("symbol")
    pc = g["close"].shift()
    tr = pd.concat([d["high"] - d["low"], (d["high"] - pc).abs(), (d["low"] - pc).abs()], axis=1).max(axis=1)
    d["atr14"] = tr.groupby(d["symbol"]).transform(lambda x: x.rolling(14).mean().shift())
    d["avgvol14"] = g["volume"].transform(lambda x: x.rolling(14).mean().shift())
    d["prevclose"] = pc
    elig = d[(d["prevclose"] > 5) & (d["avgvol14"] >= 1e6) & (d["atr14"] > 0.5)]
    elig = elig[elig["date"] >= pd.Timestamp("2024-10-07").date()]
    elig = elig[["symbol", "date", "atr14", "avgvol14", "prevclose"]].copy()
    del daily, d, g, pc, tr  # the full daily table is a few GB in memory; only `elig` is needed from here on
    import gc; gc.collect()
    pickle.dump(elig, open(path("elig.pkl"), "wb"))
TODAY = pd.Timestamp.now(tz=ET).date()   # today's bars are too recent for the free SIP plan (and incomplete)
days = sorted(x for x in elig["date"].unique() if x < TODAY)
print(len(days), "days; eligible per day ~", int(elig.groupby("date").size().mean()), flush=True)
# universe for the opening-bar fetch: anything eligible on that day or in the 20 days before (for the rvol average)
by_day = elig.groupby("date")["symbol"].apply(set).to_dict()
universe = {day: sorted(set().union(*(by_day[x] for x in days[max(0, i - 20):i + 1]))) for i, day in enumerate(days)}

# ---- step 2
if os.path.exists(path("open5.pkl")):
    open5 = pickle.load(open(path("open5.pkl"), "rb"))
else:
    open5 = {}
def fetch_open(day):
    t0 = pd.Timestamp(day).tz_localize(ET) + pd.Timedelta(hours=9, minutes=30)
    syms = universe[day]
    rows = []
    for j in range(0, len(syms), 400):
        df = bars(syms[j:j + 400], M5, t0, t0 + pd.Timedelta(minutes=5))
        if len(df):
            df = df.reset_index()
            rows.append(df[df["timestamp"] == t0.tz_convert("UTC")][["symbol", "open", "high", "low", "close", "volume"]])
    return day, pd.concat(rows) if rows else pd.DataFrame()


todo = [d for d in days if d not in open5]
print(f"open5: {len(open5)} days saved, {len(todo)} to go", flush=True)
with ThreadPoolExecutor(WORKERS) as pool:
    for n, (day, df) in enumerate(pool.map(fetch_open, todo), 1):
        open5[day] = df
        if n % 20 == 0:
            pickle.dump(open5, open(path("open5.pkl"), "wb"))
            print(f"open5 {len(open5)}/{len(days)} {day} n={len(df)}", flush=True)
pickle.dump(open5, open(path("open5.pkl"), "wb"))

# ---- step 3: rank by relative opening volume, keep the top 40 eligible names each day
o = pd.concat([v.assign(date=k) for k, v in open5.items() if len(v)]).sort_values(["symbol", "date"])
o["avg14"] = o.groupby("symbol")["volume"].transform(lambda x: x.rolling(14, min_periods=10).mean().shift())
o["rvol"] = o["volume"] / o["avg14"]
o = o.merge(elig[["symbol", "date", "atr14", "avgvol14", "prevclose"]], on=["symbol", "date"])
o = o[(o["open"] > 5) & (o["rvol"] > 1)]
top = o.sort_values("rvol", ascending=False).groupby("date").head(40)
pickle.dump(top, open(path("candidates.pkl"), "wb"))

inplay = pickle.load(open(path("inplay.pkl"), "rb")) if os.path.exists(path("inplay.pkl")) else {}
def fetch_day(item):
    day, symbols = item
    t0 = pd.Timestamp(day).tz_localize(ET) + pd.Timedelta(hours=9, minutes=30)
    return day, bars(symbols, M5, t0, t0 + pd.Timedelta(hours=6, minutes=30))


todo = [(day, sorted(grp["symbol"])) for day, grp in top.groupby("date") if day not in inplay and day < TODAY]
print(f"inplay: {len(inplay)} days saved, {len(todo)} to go", flush=True)
try:
    with ThreadPoolExecutor(WORKERS) as pool:
        for n, (day, df) in enumerate(pool.map(fetch_day, todo), 1):
            inplay[day] = df
            if n % 25 == 0:
                pickle.dump(inplay, open(path("inplay.pkl"), "wb"))
                print(f"inplay {len(inplay)}/{len(days)} {day}", flush=True)
finally:
    pickle.dump(inplay, open(path("inplay.pkl"), "wb"))  # keep everything fetched, even if a request failed
pickle.dump(inplay, open(path("inplay.pkl"), "wb"))
print("done", flush=True)
