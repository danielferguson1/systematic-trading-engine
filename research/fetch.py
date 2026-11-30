import os, sys, pickle
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pandas as pd
from dotenv import load_dotenv
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
import config, strategy
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
c = StockHistoricalDataClient(os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY"))
syms = sorted(set(config.WATCHLIST) | {"SPY", "AMD", "MU", "INTC", "META", "AMZN", "GOOGL", "NFLX", "AVGO", "IWM"})
end = pd.Timestamp("2026-11-06", tz="America/New_York")
raw = c.get_stock_bars(StockBarsRequest(symbol_or_symbols=syms, timeframe=TimeFrame(5, TimeFrameUnit.Minute),
      start=end - pd.Timedelta(days=730), end=end, feed=config.DATA_FEED)).df
out = {s: strategy.regular_hours(raw.loc[s])[["open","high","low","close","volume"]] for s in syms if s in raw.index.get_level_values(0)}
pickle.dump(out, open(sys.argv[1], "wb"))
for s, d in out.items():
    print(s, len(d), d.index[0].date(), d.index[-1].date())
