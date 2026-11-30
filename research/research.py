"""Strategy research harness. Every strategy is long-only, intraday, flat at 15:50 (the bot's flatten).
Scores are net return per trade in basis points of the position, after `cost` bps per side.
Year 1 (2024-11 .. 2025-11) = train, year 2 (2025-11 .. 2026-11) = test (holdout)."""
import os
import pickle
import sys
from collections import defaultdict

import numpy as np
import pandas as pd

ET = "America/New_York"
BARS = 78
LAST = BARS - 2 - 1          # 15:45 bar is the last one held (flatten at 15:50)
SPLIT = pd.Timestamp("2025-11-06").date()

data = pickle.load(open(sys.argv[1], "rb"))


def sessions(df):
    """dict date -> (78, 5) array o,h,l,c,v; full days only."""
    et = df.index.tz_convert(ET)
    out = {}
    for d, g in df.groupby(et.date):
        if len(g) == BARS:
            out[d] = g[["open", "high", "low", "close", "volume"]].to_numpy(float)
    return out


S = {s: sessions(df) for s, df in data.items()}


def walk(day, i0, entry, stop, target, trail=None):
    """Enter at `entry` at the open of bar i0; walk to LAST. stop/target may be None. trail(day, j, stop)->stop.
    Returns (exit_price, reason)."""
    for j in range(i0, LAST + 1):
        o, h, l, c = day[j, :4]
        if j > i0 or True:
            if stop is not None and l <= stop:
                return (min(o, stop) if j > i0 else stop), "stop"
            if target is not None and h >= target:
                return (max(o, target) if j > i0 else target), "target"
        if trail is not None:
            stop = trail(day, j, stop)
    return day[LAST, 3], "close"


class Book:
    def __init__(self):
        self.trades = []  # (date, symbol, ret, reason)

    def add(self, d, s, entry, exit_, reason):
        self.trades.append((d, s, exit_ / entry - 1, reason))

    def report(self, name, cost_bps=(2, 5)):
        if not self.trades:
            print(f"{name}: no trades"); return
        t = pd.DataFrame(self.trades, columns=["date", "sym", "ret", "reason"])
        t["half"] = np.where(t.date < SPLIT, "train", "test")
        line = [f"{name:<34}"]
        for half in ("train", "test"):
            x = t[t.half == half]
            if x.empty:
                line.append(f"{half}: -"); continue
            for c in cost_bps:
                r = (x.ret - 2 * c / 1e4) * 1e4
                tstat = r.mean() / (r.std(ddof=1) / np.sqrt(len(r))) if len(r) > 1 else 0
                line.append(f"{half}@{c}bp n={len(r):4d} avg={r.mean():+6.1f}bp t={tstat:+5.2f} win={np.mean(r > 0):.0%}")
        print(" | ".join(line))
        return t


# ---------- A. current strategy (via the real backtest code) ----------
def current():
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo folder
    import config, strategy
    from backtest import simulate
    spy = strategy.add_indicators(data["SPY"])
    up = spy["close"] > spy["vwap"]
    out = []
    for s in config.WATCHLIST:
        df = strategy.add_indicators(data[s])
        u = up.reindex(df.index, fill_value=False)
        df = df.assign(regime_ok=~u if s in config.INVERSE else u)
        out += [(t.date(), s, p) for t, p in simulate(df, 0.0)]
    return out


# ---------- B. opening-range breakout, stocks in play (Zarattini/Barbon/Aziz 2023) ----------
def orb(minutes=5, rvol_min=0.0, atr_stop=0.10, target_r=None, top=None, require_bull=True, symbols=None):
    """First `minutes` range; long only if that range closed up. Buy stop at the range high, stop = entry -
    atr_stop x 14-day daily ATR, hold to the flatten (or target_r x risk). rvol = opening-range volume vs its
    14-day average. top: keep only the N highest-rvol names each day."""
    k = minutes // 5
    book = Book()
    cands = defaultdict(list)
    for s, days in S.items():
        if symbols and s not in symbols:
            continue
        dates = sorted(days)
        daily = np.array([[days[d][:, 1].max(), days[d][:, 2].min(), days[d][-1, 3]] for d in dates])
        orvol = np.array([days[d][:k, 4].sum() for d in dates])
        for n in range(15, len(dates)):
            d, day = dates[n], days[dates[n]]
            hi, lo, pc = daily[n - 14:n, 0], daily[n - 14:n, 1], daily[n - 15:n - 1, 2]
            atr = np.mean(np.maximum(hi - lo, np.maximum(abs(hi - pc), abs(lo - pc))))
            rvol = orvol[n] / orvol[n - 14:n].mean()
            o_open, o_close = day[0, 0], day[k - 1, 3]
            if require_bull and o_close <= o_open:
                continue
            if rvol < rvol_min:
                continue
            cands[d].append((rvol, s, day, atr))
    for d, lst in cands.items():
        lst.sort(reverse=True, key=lambda x: x[0])
        for rvol, s, day, atr in lst[:top] if top else lst:
            k_hi = day[:k, 1].max()
            for j in range(k, LAST + 1):                     # first bar that trades through the range high
                if day[j, 1] > k_hi:
                    entry = max(day[j, 0], k_hi)
                    stop = entry - atr_stop * atr
                    tgt = entry + target_r * (entry - stop) if target_r else None
                    # same bar: if it also went below the stop after the entry we can't tell; assume stop
                    if day[j, 2] <= stop:
                        book.add(d, s, entry, stop, "stop"); break
                    ex, why = walk(day, j + 1, entry, stop, tgt)
                    book.add(d, s, entry, ex, why); break
    return book


# ---------- C. noise-area intraday momentum (Zarattini/Aziz/Barbon 2024, "Beat the Market") ----------
def noise_area(sym="SPY", lookback=14, check_every=30, mult=1.0, trail_vwap=True):
    """Upper bound at bar j = max(open, prev close) * (1 + mult * avg over lookback days of |close_j/open - 1|).
    Checked every `check_every` minutes from 10:00: long when the close is above the bound; exit when it falls
    back under max(bound, VWAP) at a check, or at the flatten. Long-only (the paper also shorts)."""
    days = S[sym]
    dates = sorted(days)
    book = Book()
    step = check_every // 5
    for n in range(lookback + 1, len(dates)):
        d, day = dates[n], days[dates[n]]
        past = np.array([abs(days[x][:, 3] / days[x][0, 0] - 1) for x in dates[n - lookback:n]])
        sigma = past.mean(axis=0)
        base = max(day[0, 0], days[dates[n - 1]][-1, 3])
        upper = base * (1 + mult * sigma)
        tp = (day[:, 1] + day[:, 2] + day[:, 3]) / 3
        vwap = np.cumsum(tp * day[:, 4]) / np.cumsum(day[:, 4])
        pos = None
        for j in range(step - 1, LAST, step):            # decisions at the close of bars 9:55, 10:25, ...
            c = day[j, 3]
            if pos is None and c > upper[j]:
                pos = day[j + 1, 0]
            elif pos is not None and c < (max(upper[j], vwap[j]) if trail_vwap else upper[j]):
                book.add(d, sym, pos, day[j + 1, 0], "signal"); pos = None
        if pos is not None:
            book.add(d, sym, pos, day[LAST, 3], "close")
    return book


# ---------- D. market intraday momentum (Gao/Han/Li/Zhou 2018), adapted to the 15:50 flatten ----------
def first_half_hour(sym="SPY", enter_at="15:20"):
    """If prev close -> 10:00 is positive, buy at enter_at and sell at the 15:50 flatten."""
    days = S[sym]; dates = sorted(days); book = Book()
    h, m = map(int, enter_at.split(":"))
    j0 = (h * 60 + m - 570) // 5
    for n in range(1, len(dates)):
        d, day = dates[n], days[dates[n]]
        r = day[5, 3] / days[dates[n - 1]][-1, 3] - 1
        if r > 0:
            book.add(d, sym, day[j0, 0], day[LAST, 3], "close")
    return book


if __name__ == "__main__":
    print("== A. current strategy (real backtest.simulate, no costs; P&L in $ per trade) ==")
    cur = pd.DataFrame(current(), columns=["date", "sym", "pnl"])
    for half, x in (("train", cur[cur.date < SPLIT]), ("test", cur[cur.date >= SPLIT])):
        print(f"  {half}: n={len(x)} avg=${x.pnl.mean():+.2f} win={np.mean(x.pnl > 0):.0%} total=${x.pnl.sum():+,.0f}")
    print("\n== B. ORB ==")
    for kw in (dict(), dict(rvol_min=1.5), dict(rvol_min=2.0), dict(top=3), dict(rvol_min=1.5, top=3),
               dict(minutes=15), dict(minutes=15, rvol_min=1.5), dict(minutes=30, rvol_min=1.5),
               dict(atr_stop=0.25), dict(atr_stop=0.25, rvol_min=1.5), dict(atr_stop=0.10, target_r=10)):
        orb(**kw).report("ORB " + ",".join(f"{k}={v}" for k, v in kw.items()))
    print("\n== C. noise area ==")
    for sym in ("SPY", "QQQ", "IWM"):
        for kw in (dict(), dict(mult=1.5), dict(check_every=15), dict(trail_vwap=False)):
            noise_area(sym, **kw).report(f"noise {sym} " + ",".join(f"{k}={v}" for k, v in kw.items()))
    print("\n== D. first half hour ==")
    for sym in ("SPY", "QQQ"):
        for t in ("15:00", "15:20"):
            first_half_hour(sym, t).report(f"FHH {sym} enter {t}")
