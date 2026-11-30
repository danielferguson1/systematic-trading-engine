"""ORB on stocks in play, simulated on 1-minute SIP bars (sip/inplay1m.pkl).

Same rules as eval_sip.py: top N by relative 9:30-9:35 volume; long if the 9:30 five-minute bar closed up (buy stop
at its high), short if it closed down (sell stop at its low); stop = stop_atr x 14-day ATR from the entry (or the
opening-range low/high with or_stop); flat at the 15:49 bar close (the bot flattens at 15:50).
`fill`: "worst" = if the entry minute also reaches the stop, the stop counts; "best" = only if it closes beyond it.

    python eval_1m.py sip
"""
import pickle
import sys

import numpy as np
import pandas as pd

ET = "America/New_York"
D = sys.argv[1]
cand = pickle.load(open(f"{D}/candidates.pkl", "rb"))
bars = pickle.load(open(f"{D}/inplay1m.pkl", "rb"))
SPLIT = pd.Timestamp("2025-11-06").date()
ALL_DAYS = sorted(bars)


def arrays(day):
    df = bars[day]
    out = {}
    for s, g in df.groupby(level=0):
        g = g.droplevel(0)
        et = g.index.tz_convert(ET)
        m = et.hour * 60 + et.minute
        keep = (m >= 575) & (m <= 949)                      # 9:35 .. 15:49
        out[s] = g[keep][["open", "high", "low", "close"]].to_numpy(float)
    return out


CACHE = {d: arrays(d) for d in ALL_DAYS}


def trade(a, side, trig, or_far, atr, stop_atr, or_stop, fill, target_r):
    hit = np.flatnonzero(a[:, 1] > trig) if side > 0 else np.flatnonzero(a[:, 2] < trig)
    if not len(hit):
        return None
    i = hit[0]
    o, h, l, c = a[i]
    entry = max(o, trig) if side > 0 else min(o, trig)
    risk = side * (entry - or_far) if or_stop else stop_atr * atr
    if risk <= 0:
        return None
    stop = entry - side * risk
    target = entry + side * target_r * risk if target_r else None
    beyond = (l <= stop if fill == "worst" else c <= stop) if side > 0 else (h >= stop if fill == "worst" else c >= stop)
    if beyond:
        return -1.0, entry, risk
    for j in range(i + 1, len(a)):
        o, h, l, c = a[j]
        if (side > 0 and l <= stop) or (side < 0 and h >= stop):
            px = min(o, stop) if side > 0 else max(o, stop)
            return side * (px - entry) / risk, entry, risk
        if target and ((side > 0 and h >= target) or (side < 0 and l <= target)):
            px = max(o, target) if side > 0 else min(o, target)
            return side * (px - entry) / risk, entry, risk
    return side * (a[-1, 3] - entry) / risk, entry, risk


def run(top=20, stop_atr=0.10, sides=(1, -1), cost_bps=5, or_stop=False, fill="worst", target_r=None,
        min_price=5):
    rows = []
    for day in ALL_DAYS:
        grp = cand[(cand["date"] == day) & (cand["open"] >= min_price)].sort_values("rvol", ascending=False).head(top)
        arrs = CACHE[day]
        for r in grp.itertuples():
            side = 1 if r.close > r.open else -1 if r.close < r.open else 0
            if side not in sides or r.symbol not in arrs:
                continue
            trig, far = (r.high, r.low) if side > 0 else (r.low, r.high)
            out = trade(arrs[r.symbol], side, trig, far, r.atr14, stop_atr, or_stop, fill, target_r)
            if out is None:
                continue
            R, entry, risk = out
            rows.append((day, r.symbol, side, R - 2 * cost_bps / 1e4 * entry / risk, R, entry, risk / entry))
    return pd.DataFrame(rows, columns=["date", "sym", "side", "R", "R_gross", "entry", "risk_pct"])


def summary(t, name):
    parts = [f"{name:<40}"]
    for half, days in (("train", [d for d in ALL_DAYS if d < SPLIT]), ("test", [d for d in ALL_DAYS if d >= SPLIT])):
        x = t[t.date.isin(days)]
        if x.empty:
            parts.append(f"{half}: none"); continue
        # equal-weight the day's trades: each day's return = mean R that day x 1% (a fixed daily risk budget)
        daily = (x.groupby("date")["R"].mean() * 0.01).reindex(days, fill_value=0.0)
        sharpe = daily.mean() / daily.std() * np.sqrt(252) if daily.std() > 0 else 0
        tstat = x.R.mean() / (x.R.std() / np.sqrt(len(x)))
        parts.append(f"{half}: n={len(x):5d} avgR={x.R.mean():+.3f} (gross {x.R_gross.mean():+.3f}) t={tstat:+.2f} "
                     f"win={np.mean(x.R > 0):.0%} sharpe={sharpe:+.2f}")
    print(" | ".join(parts), flush=True)


if __name__ == "__main__":
    print(f"{len(ALL_DAYS)} days of 1-minute bars")
    for fill in ("worst", "best"):
        for kw in (dict(), dict(sides=(1,)), dict(sides=(-1,)), dict(stop_atr=0.25), dict(stop_atr=0.5),
                   dict(or_stop=True), dict(top=10), dict(cost_bps=10), dict(cost_bps=2)):
            summary(run(fill=fill, **kw), f"{fill:<5} " + (",".join(f"{k}={v}" for k, v in kw.items()) or "paper"))
