"""BTC/USD: the bot's live crypto rules (SMA/RSI, 1.5 ATR stop, 3 ATR target, 5-minute bars) through the bot's own
backtest.simulate, 2 years, at several cost levels. Alpaca crypto fees (tier 1): 0.25% taker per side; the bot's
entries (IOC at the ask), stop-limits and code exits all take liquidity.

    python btc_check.py btc
"""
import os
import pickle
import sys

import numpy as np
import pandas as pd

BOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repo folder
sys.path.insert(0, BOT)
from dotenv import load_dotenv
load_dotenv(os.path.join(BOT, ".env"))
from alpaca.data.historical import CryptoHistoricalDataClient
from alpaca.data.requests import CryptoBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

import strategy
from backtest import simulate

OUT = sys.argv[1]
path = os.path.join(OUT, "btc5m.pkl")
if not os.path.exists(path):
    c = CryptoHistoricalDataClient(os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY"))
    raw = c.get_crypto_bars(CryptoBarsRequest(symbol_or_symbols="BTC/USD", timeframe=TimeFrame(5, TimeFrameUnit.Minute),
                                              start=pd.Timestamp("2024-11-06", tz="UTC"),
                                              end=pd.Timestamp("2026-11-06", tz="UTC"))).df
    pickle.dump(raw.loc["BTC/USD"][["open", "high", "low", "close", "volume"]], open(path, "wb"))
bars = pickle.load(open(path, "rb"))
print(f"{len(bars)} bars {bars.index[0]} .. {bars.index[-1]}")
df = strategy.add_indicators(bars, sessions=False)
df = df.assign(regime_ok=df["close"] > df["vwap"])
atr_pct = (df["atr_14"] / df["close"]).median()
print(f"median 5-min ATR = {atr_pct:.3%} of price -> stop 1.5 ATR = {1.5 * atr_pct:.3%}, target 3 ATR = {3 * atr_pct:.3%}")
split = pd.Timestamp("2025-11-06", tz="UTC")
for bps in (0, 5, 15, 25, 30):
    t = simulate(df, bps / 1e4, crypto=True)
    p = pd.Series([x for _, x in t], index=[w for w, _ in t], dtype=float)
    parts = []
    for name, x in (("train", p[p.index < split]), ("test", p[p.index >= split])):
        parts.append(f"{name}: n={len(x)} total=${x.sum():+,.0f} avg=${x.mean():+.2f} win={np.mean(x > 0):.0%}")
    print(f"{bps:>3} bps/side | " + " | ".join(parts))
