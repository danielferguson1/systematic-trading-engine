"""The bot decides the swing trades at 15:45 ET with the live price, not the official close. Replay that on 2 years of
5-minute IEX bars (SPY, QQQ, IWM; DIA isn't in bars2y.pkl): indicators from past daily closes + today's 15:45 price,
trades at the 15:45 price, then compare with the close-to-close version over the same days.

    python swing_1545.py
"""
import pickle

import numpy as np
import pandas as pd

ET = "America/New_York"
d = pickle.load(open("daily/etf_daily.pkl", "rb"))
adj = d["all"]["close"].unstack(0)
raw = d["split"]["close"].unstack(0)
for x in (adj, raw):
    x.index = pd.DatetimeIndex(x.index.tz_convert(ET).date)
b = pickle.load(open("bars2y.pkl", "rb"))
SYMS = ("SPY", "QQQ", "IWM")


def p1545(sym):
    """Close of the 15:40-15:45 bar, dividend-adjusted like the daily closes."""
    x = b[sym]
    t = x.index.tz_convert(ET)
    s = x["close"][(t.hour == 15) & (t.minute == 40)]
    s.index = pd.DatetimeIndex(s.index.tz_convert(ET).date)
    return s * (adj[sym] / raw[sym]).reindex(s.index)


def weights(c, live, trend_w, dip_w, n_dip):
    """Per day t: indicators from true closes up to t-1 plus price `live[t]` (= c[t] for the close version)."""
    days = live.index
    trend, dip = pd.Series(0.0, index=days), pd.Series(0.0, index=days)
    alpha = 0.5
    delta = c.diff()
    au = delta.clip(lower=0).ewm(alpha=alpha, adjust=False).mean()
    ad = (-delta.clip(upper=0)).ewm(alpha=alpha, adjust=False).mean()
    s199, s4 = c.rolling(199).sum(), c.rolling(4).sum()
    pos = False
    for t in days:
        i = c.index.get_loc(t)
        p, prev = live[t], c.iloc[i - 1]
        sma200 = (s199.iloc[i - 1] + p) / 200
        sma5 = (s4.iloc[i - 1] + p) / 5
        u = (1 - alpha) * au.iloc[i - 1] + alpha * max(p - prev, 0)
        dn = (1 - alpha) * ad.iloc[i - 1] + alpha * max(prev - p, 0)
        rsi = 100 - 100 / (1 + u / dn) if dn > 0 else 100.0
        if not pos and rsi < 10 and p > sma200:
            pos = True
        elif pos and p > sma5:
            pos = False
        trend[t] = trend_w if p > sma200 else 0.0
        dip[t] = dip_w / n_dip if pos else 0.0
    return trend, dip


def run(prices, w):
    held = w.shift(1).fillna(0.0)
    r = prices.pct_change().fillna(0.0)
    gross = (held * r).sum(axis=1)
    cost = w.diff().abs().sum(axis=1).fillna(0.0) * 2 / 1e4
    return gross - cost


live = pd.DataFrame({s: p1545(s) for s in SYMS}).dropna()
days = live.index[live.index >= pd.Timestamp("2024-12-02")]   # first ~20 days of bars2y used as a warm-up buffer
res = {}
for name, src in (("15:45 decide+trade", live), ("close decide+trade", adj)):
    W = {}
    for s in SYMS:
        tw, dw = weights(adj[s], src[s].reindex(days), 0.70 if s == "SPY" else 0.0, 0.30, 4)
        W[s] = tw + dw
    w = pd.DataFrame(W)
    r = run(src[list(SYMS)].reindex(days), w)
    eq = (1 + r).cumprod()
    res[name] = r
    yrs = len(r) / 252
    print(f"{name}: {days[0].date()}..{days[-1].date()} CAGR {eq.iloc[-1] ** (1 / yrs) - 1:+.1%} "
          f"maxDD {(eq / eq.cummax() - 1).min():+.1%} avg exposure {w.sum(axis=1).mean():.0%} "
          f"dip entries {int(((w > 0.0) & (w.shift(1).fillna(0) == 0)).sum().sum())}")
a, c = res["15:45 decide+trade"], res["close decide+trade"]
print(f"daily return correlation {a.corr(c):.3f}; difference in total return {(1 + a).prod() - (1 + c).prod():+.2%}")
