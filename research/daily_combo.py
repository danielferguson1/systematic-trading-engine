"""Is RSI(2) timing better than just holding in uptrends? And simple fixed splits of trend + RSI(2) sleeves."""
import sys
import numpy as np
import pandas as pd
import daily_research as R

close, ret = R.close, R.ret
print("RSI(2) trades, per symbol and half (each trade: buy at close RSI2<10 & >SMA200, sell first close > SMA5)")
rows = []
for s in ("SPY", "QQQ", "IWM", "DIA"):
    w = R.rsi2((s,))[s]
    w = w[w.index >= R.START]
    starts = w.index[(w > 0) & (w.shift(1).fillna(0) == 0)]
    for t0 in starts:
        after = w.loc[t0:]
        t1 = after.index[after.eq(0).to_numpy().argmax()] if (after == 0).any() else after.index[-1]
        rows.append((s, t0, t1, close.loc[t1, s] / close.loc[t0, s] - 1, close.loc[t0:t1].shape[0] - 1))
t = pd.DataFrame(rows, columns=["sym", "t0", "t1", "ret", "days"])
t["half"] = np.where(t.t0 < R.SPLIT, "H1", "H2")
up_days = {s: ret[s][(close[s] > R.sma(close[s], 200)).shift(1, fill_value=False) & (ret.index >= R.START)] for s in close}
for (s, h), x in t.groupby(["sym", "half"]):
    base = up_days[s][(up_days[s].index < R.SPLIT) if h == "H1" else (up_days[s].index >= R.SPLIT)].mean()
    tt = x.ret.mean() / (x.ret.std() / np.sqrt(len(x)))
    print(f"  {s} {h}: n={len(x):3d} avg {x.ret.mean():+.2%} (t={tt:+.2f}) win {np.mean(x.ret > 0):.0%} "
          f"avg days {x.days.mean():.1f} | per day held {x.ret.sum() / x.days.sum():+.3%} vs any uptrend day {base:+.3%}")
x = t
tt = x.ret.mean() / (x.ret.std() / np.sqrt(len(x)))
per_day = x.ret.sum() / x.days.sum()
base_all = pd.concat(up_days[s] for s in ("SPY", "QQQ", "IWM", "DIA")).mean()
print(f"  ALL: n={len(x)} avg {x.ret.mean():+.2%} (t={tt:+.2f}) win {np.mean(x.ret > 0):.0%} | per day held {per_day:+.3%} "
      f"vs any uptrend day {base_all:+.3%} (x{per_day / base_all:.1f}); after 2 bps/side: {x.ret.mean() - 4e-4:+.2%}")

print("\nFixed splits (cash = 0% / cash in BIL), 2 bps/side")
trend, dip = R.sma_filter("SPY"), R.rsi2()
for f_trend in (1.0, 0.8, 0.7, 0.6, 0.5, 0.0):
    w = trend * f_trend + dip * (1 - f_trend)
    for cash in ("BIL", None):
        name = f"trend {f_trend:.0%} + RSI2 {1 - f_trend:.0%} cash={cash or '0%'}"
        R.line(name, w, cash=cash)
R.line("buy & hold SPY", R.buy_hold("SPY"), cash=None)
