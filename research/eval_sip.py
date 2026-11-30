"""Evaluate opening-range breakout on stocks in play (Zarattini, Barbon & Aziz 2023) on the SIP dataset.

Per day: candidates = eligible stocks (prev close > $5, 14-day avg volume >= 1M, 14-day ATR > $0.50) whose
9:30-9:35 volume is > 1x its 14-day average, ranked by that relative volume; keep the top N.
Long if the first 5-minute bar closed up (buy stop at its high), short if it closed down (sell stop at its low).
Stop = stop_atr x ATR from the entry. Exit at the 15:50 flatten (the bot's), or the stop.
Fills: entry at max(bar open, trigger) (a gap through the trigger fills worse); stop at min(bar open, stop);
if the entry bar also reaches the stop, the stop counts. Costs: `cost` bps per side on top.
"""
import pickle
import sys

import numpy as np
import pandas as pd

ET = "America/New_York"
D = sys.argv[1]
cand = pickle.load(open(f"{D}/candidates.pkl", "rb"))
inplay = pickle.load(open(f"{D}/inplay.pkl", "rb"))
SPLIT = pd.Timestamp("2025-11-06").date()
LAST_MIN = 15 * 60 + 45   # last bar held: 15:45-15:50


def day_arrays(day):
    df = inplay.get(day)
    if df is None or not len(df):
        return {}
    out = {}
    for s, g in df.groupby(level=0):
        g = g.droplevel(0)
        et = g.index.tz_convert(ET)
        m = et.hour * 60 + et.minute
        g = g[(m >= 570) & (m <= LAST_MIN)]
        out[s] = (g[["open", "high", "low", "close"]].to_numpy(float), (m[(m >= 570) & (m <= LAST_MIN)] - 570) // 5)
    return out


CACHE = {day: day_arrays(day) for day in sorted(cand["date"].unique())}


def trade(arr, slots, side, atr, stop_atr, target_r=None, or_stop=False):
    """Returns R (multiple of the planned risk) before costs, and entry price; None if never triggered."""
    if len(slots) == 0 or slots[0] != 0:
        return None
    o0, h0, l0, c0 = arr[0]
    trig = h0 if side > 0 else l0
    for i in range(1, len(arr)):
        o, h, l, c = arr[i]
        if (side > 0 and h > trig) or (side < 0 and l < trig):
            entry = max(o, trig) if side > 0 else min(o, trig)
            risk = (entry - l0 if side > 0 else h0 - entry) if or_stop else stop_atr * atr
            if risk <= 0:
                return None
            stop = entry - side * risk
            target = entry + side * target_r * risk if target_r else None
            if (side > 0 and l <= stop) or (side < 0 and h >= stop):
                return -1.0, entry, risk
            for j in range(i + 1, len(arr)):
                o, h, l, c = arr[j]
                if (side > 0 and l <= stop) or (side < 0 and h >= stop):
                    px = min(o, stop) if side > 0 else max(o, stop)
                    return side * (px - entry) / risk, entry, risk
                if target and ((side > 0 and h >= target) or (side < 0 and l <= target)):
                    px = max(o, target) if side > 0 else min(o, target)
                    return side * (px - entry) / risk, entry, risk
            return side * (arr[-1, 3] - entry) / risk, entry, risk
    return None


def run(top=20, stop_atr=0.10, sides=(1, -1), cost_bps=5, min_rvol=1.0, target_r=None, or_stop=False,
        min_price=5, max_price=1e9):
    rows = []
    for day, grp in cand.groupby("date"):
        grp = grp[(grp["rvol"] >= min_rvol) & (grp["open"] >= min_price) & (grp["open"] <= max_price)]
        grp = grp.sort_values("rvol", ascending=False).head(top)
        arrs = CACHE.get(day, {})
        for r in grp.itertuples():
            side = 1 if r.close > r.open else -1 if r.close < r.open else 0
            if side not in sides or r.symbol not in arrs:
                continue
            out = trade(*arrs[r.symbol], side, r.atr14, stop_atr, target_r, or_stop)
            if out is None:
                continue
            R, entry, risk = out
            cost_R = 2 * cost_bps / 1e4 * entry / risk     # costs in R: both sides, as a fraction of the risk
            rows.append((day, r.symbol, side, R - cost_R, R, entry, risk / entry))
    return pd.DataFrame(rows, columns=["date", "sym", "side", "R", "R_gross", "entry", "risk_pct"])


def summary(t, name, risk_per_trade=0.0025):
    parts = [f"{name:<44}"]
    for half, x in (("train", t[t.date < SPLIT]), ("test", t[t.date >= SPLIT])):
        if x.empty:
            parts.append(f"{half}: none"); continue
        daily = x.groupby("date")["R"].sum() * risk_per_trade
        all_days = pd.Series(0.0, index=sorted(cand["date"].unique()))
        all_days = all_days[(all_days.index < SPLIT) if half == "train" else (all_days.index >= SPLIT)]
        daily = daily.reindex(all_days.index, fill_value=0.0)
        sharpe = daily.mean() / daily.std() * np.sqrt(252) if daily.std() > 0 else 0
        tstat = x.R.mean() / (x.R.std() / np.sqrt(len(x)))
        parts.append(f"{half}: n={len(x):5d} avgR={x.R.mean():+.3f} (gross {x.R_gross.mean():+.3f}) t={tstat:+.2f} "
                     f"win={np.mean(x.R > 0):.0%} yr={daily.sum() / (len(daily) / 252):+.1%} sharpe={sharpe:+.2f}")
    print(" | ".join(parts), flush=True)


if __name__ == "__main__":
    print(f"{cand['date'].nunique()} days, {len(cand)} candidates; median stop as % of price at 0.10 ATR: "
          f"{(0.1 * cand['atr14'] / cand['open']).median():.2%}")
    for kw in (dict(), dict(sides=(1,)), dict(sides=(-1,)), dict(cost_bps=10), dict(cost_bps=2),
               dict(stop_atr=0.05), dict(stop_atr=0.25), dict(stop_atr=0.5), dict(or_stop=True),
               dict(top=10), dict(top=5), dict(min_rvol=3), dict(top=40),
               dict(min_price=10), dict(min_price=10, sides=(1,)), dict(stop_atr=0.25, sides=(1,)),
               dict(target_r=10)):
        summary(run(**kw), ",".join(f"{k}={v}" for k, v in kw.items()) or "paper (top20, 0.10 ATR, 5bp)")
