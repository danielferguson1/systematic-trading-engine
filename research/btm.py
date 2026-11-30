"""Beat the Market (Zarattini, Aziz & Barbon 2024): SPY intraday momentum, replicated on Alpaca SIP 1-minute bars.

Rules (paper sections 3-4 and FAQ):
- move(t-i, HH:MM) = |Close(t-i, HH:MM) / Open(t-i, 9:30) - 1|; sigma(t, HH:MM) = its mean over i = 1..14
- UB = max(Open_t, Close_{t-1}) x (1 + sigma); LB = min(Open_t, Close_{t-1}) x (1 - sigma)
- decisions only at HH:00 and HH:30 from 10:00, stops included: long while price > max(UB, VWAP), short while
  price < min(LB, VWAP), flat otherwise (the trailing stops max(UB, VWAP) / min(LB, VWAP)); flat at the 16:00 close
- size: AUM_{t-1} / Open_t shares ("1x"), or x min(4, 2% / std of the last 14 daily returns) ("dyn", the paper's)
- costs: paper = $0.0035 commission + $0.001 slippage per share; alpaca = $0.005 per share (half a 1-cent spread),
  no commission, SEC fee 0.278 bps on sells; or a flat bps of notional per side
"Price at HH:MM" = close of the 1-minute bar ending at HH:MM (Alpaca labels bars by their start). VWAP = cumulative
from the open, from each bar's own VWAP. Paper's sample: May 2007 - Apr 2024; first version published 2024-05-10.

    python btm.py intraday
"""
import math
import pickle
import sys

import numpy as np
import pandas as pd

ET = "America/New_York"
D = sys.argv[1] if len(sys.argv) > 1 else "intraday"
PUBLISHED = pd.Timestamp("2024-05-10").date()
cal = pickle.load(open(f"{D}/calendar.pkl", "rb")).set_index("date")


def load(sym):
    """Per-session arrays: 1-minute closes C[d, k] (bar k ends k+1 minutes after the open), cumulative VWAP, open."""
    b = pickle.load(open(f"{D}/{sym}_1m.pkl", "rb"))
    t = b.index.tz_convert(ET)
    days = pd.Index(t.date)
    opens = pd.DatetimeIndex(cal["open"].reindex(days).to_numpy())
    k = ((t - opens).total_seconds() // 60).astype(int)
    sessions = sorted(set(days))
    di = {d: i for i, d in enumerate(sessions)}
    n = len(sessions)
    C = np.full((n, 390), np.nan)
    V = np.zeros((n, 390))
    W = np.full((n, 390), np.nan)
    O = np.full(n, np.nan)
    rows = np.array([di[d] for d in days])
    C[rows, k] = b["close"].to_numpy()
    V[rows, k] = b["volume"].to_numpy()
    W[rows, k] = np.where(np.isnan(b["vwap"].to_numpy()), b["close"].to_numpy(), b["vwap"].to_numpy())
    first = k == 0
    O[rows[first]] = b["open"].to_numpy()[first]
    length = np.array([int((cal.loc[d, "close"] - cal.loc[d, "open"]).total_seconds() // 60) for d in sessions])
    C = pd.DataFrame(C).ffill(axis=1).to_numpy()                       # a minute with no trade keeps the last price
    for i in np.flatnonzero(np.isnan(O)):                              # no 9:30 bar: first trade of the day
        j = np.flatnonzero(~np.isnan(C[i]))
        O[i] = C[i, j[0]] if len(j) else np.nan
    vw = np.cumsum(np.nan_to_num(W) * V, axis=1) / np.maximum(np.cumsum(V, axis=1), 1)
    last = C[np.arange(n), length - 1]
    return dict(days=sessions, C=C, VWAP=vw, O=O, length=length, last=last, sym=sym)


def prepare(x, lookback=14):
    C, O, n = x["C"], x["O"], len(x["days"])
    move = np.abs(C / O[:, None] - 1)                                  # move from the open, every minute
    for i, L in enumerate(x["length"]):
        move[i, L:] = np.nan                                           # half days have no afternoon
    x["sigma"] = pd.DataFrame(move).rolling(lookback, min_periods=lookback - 4).mean().shift(1).to_numpy()
    x["prev"] = np.r_[np.nan, x["last"][:-1]]
    r = pd.Series(x["last"]).pct_change()
    x["vol14"] = r.rolling(14).std().shift(1).to_numpy()               # std of the last 14 daily returns (ddof 1)
    return x


def run(x, size="dyn", costs="paper", exit_offset=0, delay=0, sides=(1, -1), vm=1.0, aum0=100_000.0):
    """Returns a DataFrame per session: aum, ret, trades, pnl_long, pnl_short. exit_offset: minutes before the close
    to flatten (paper 0; the bot's close-out 10). delay: fill this many minutes after the decision (latency test)."""
    C, VW, O, S = x["C"], x["VWAP"], x["O"], x["sigma"]
    aum, out = aum0, []
    for d in range(len(x["days"])):
        L = x["length"][d]
        o, pc = O[d], x["prev"][d]
        if np.isnan(S[d, 29]) or np.isnan(pc) or np.isnan(o) or np.isnan(x["vol14"][d]):
            continue
        lev = 1.0 if size == "1x" else min(4.0, 0.02 / x["vol14"][d])
        shares = math.floor(aum * lev / o)
        q, cash, cost, trades, pl = 0, 0.0, 0.0, 0, {1: 0.0, -1: 0.0}
        entry = 0.0
        close_k = L - 1 - exit_offset

        def fill(k_dec, new):
            nonlocal q, cash, cost, trades, entry
            k = min(k_dec + delay, close_k)
            px = C[d, k]
            dq = (new - q) * shares
            if q:
                pl[q] += q * shares * (px - entry)
            cash -= dq * px
            n_sh = abs(dq)
            if costs == "paper":
                cost += n_sh * 0.0045
            elif costs == "alpaca":
                cost += n_sh * 0.005 + (abs(min(dq, 0)) * px * 0.278e-4)
            else:
                cost += n_sh * px * costs / 1e4
            trades += new != 0 and new != q
            q, entry = new, px

        for m in range(30, L - exit_offset, 30):                      # 10:00, 10:30, ... (decision at minute m)
            if m > close_k:
                break
            p = C[d, m - 1]
            s = vm * S[d, m - 1]
            ub, lb, v = max(o, pc) * (1 + s), min(o, pc) * (1 - s), VW[d, m - 1]
            new = 1 if p > max(ub, v) else -1 if p < min(lb, v) else 0
            if new not in sides:
                new = 0
            if new != q:
                fill(m - 1, new)
        if q:
            fill(close_k, 0)
        pnl = cash - cost
        out.append((x["days"][d], aum, pnl / aum, trades, pl[1], pl[-1], cost))
        aum += pnl
    return pd.DataFrame(out, columns=["date", "aum", "ret", "trades", "pnl_long", "pnl_short", "cost"]).set_index("date")


def stats(r):
    if len(r) < 2:
        return dict(cagr=np.nan, vol=np.nan, sharpe=np.nan, mdd=np.nan, t=np.nan)
    eq = (1 + r).cumprod()
    yrs = len(r) / 252
    return dict(cagr=eq.iloc[-1] ** (1 / yrs) - 1, vol=r.std() * np.sqrt(252),
                sharpe=r.mean() / r.std() * np.sqrt(252) if r.std() > 0 else 0, mdd=(eq / eq.cummax() - 1).min(),
                t=r.mean() / r.std() * np.sqrt(len(r)) if r.std() > 0 else 0)


def line(name, res):
    r = res["ret"]
    idx = pd.Index(res.index)
    pre, post = r[idx < PUBLISHED], r[idx >= PUBLISHED]
    a, b, c = stats(pre), stats(post), stats(r)
    print(f"{name:<44} pre-pub (2016-01..2024-05): {a['cagr']:+6.1%}/yr S{a['sharpe']:+5.2f} DD{a['mdd']:+6.1%} | "
          f"post-pub (2024-05..2026-11): {b['cagr']:+6.1%}/yr S{b['sharpe']:+5.2f} DD{b['mdd']:+6.1%} t{b['t']:+5.2f}"
          f" | all {c['cagr']:+6.1%} | trades/day {res['trades'].mean():.2f}", flush=True)
    return r


def yearly(r):
    idx = pd.DatetimeIndex(r.index)
    return (1 + r).groupby(idx.year).prod() - 1


if __name__ == "__main__":
    data = {s: prepare(load(s)) for s in ("SPY", "QQQ")}
    x = data["SPY"]
    print(f"SPY: {len(x['days'])} sessions {x['days'][0]} .. {x['days'][-1]}; "
          f"days with a missing 9:30 bar: {int(np.isnan(load('SPY')['O']).sum())}")

    print("\n== 1. Replication: the paper's final version (dynamic size <= 4x, its costs, flat at 16:00) ==")
    paper = run(x, "dyn", "paper")
    ours = yearly(paper["ret"])
    published = {2016: -12.8, 2017: -6.9, 2018: 61.1, 2019: 6.9, 2020: 26.8, 2021: 34.8, 2022: 24.4, 2023: 37.2,
                 2024: 32.2}
    print("year     paper   ours (Alpaca SIP data)")
    for y, v in published.items():
        print(f"{y}   {v:+6.1f}%  {ours.get(y, np.nan) * 100:+6.1f}%")
    m = (1 + paper["ret"]).groupby(pd.DatetimeIndex(paper.index).to_period("M")).prod() - 1
    print(f"Jan 2025: paper (its FAQ update) -1.2%, ours {m.get(pd.Period('2025-01'), np.nan):+.1%}")

    print("\n== 2. Out of sample: everything after publication (2024-05-10 ..), SPY ==")
    for name, kw in (("paper: dyn <=4x, paper costs, 16:00", dict()),
                     ("1x (no borrowing), paper costs, 16:00", dict(size="1x")),
                     ("1x, Alpaca costs, 16:00", dict(size="1x", costs="alpaca")),
                     ("1x, Alpaca costs, flat 15:50 (the bot)", dict(size="1x", costs="alpaca", exit_offset=10)),
                     ("1x, Alpaca costs, fill 1 min late", dict(size="1x", costs="alpaca", delay=1)),
                     ("1x, 1 bp/side", dict(size="1x", costs=1.0)),
                     ("1x, 2 bp/side", dict(size="1x", costs=2.0)),
                     ("dyn <=4x, Alpaca costs, 16:00", dict(costs="alpaca")),
                     ("1x, Alpaca costs, long only", dict(size="1x", costs="alpaca", sides=(1,))),
                     ("1x, Alpaca costs, short only", dict(size="1x", costs="alpaca", sides=(-1,)))):
        line(name, run(x, **kw))

    print("\n== 3. Same rules on QQQ (not the paper's instrument; a second sample) ==")
    for name, kw in (("QQQ dyn <=4x, paper costs", dict()), ("QQQ 1x, Alpaca costs", dict(size="1x", costs="alpaca")),
                     ("QQQ 1x, Alpaca costs, flat 15:50", dict(size="1x", costs="alpaca", exit_offset=10))):
        line(name, run(data["QQQ"], **kw))

    print("\n== 4. Calendar years, 1x, Alpaca costs, flat 15:50 (what the bot would run) ==")
    bot_spy = run(x, "1x", "alpaca", exit_offset=10)
    bot_qqq = run(data["QQQ"], "1x", "alpaca", exit_offset=10)
    spy_bh = pd.Series(x["last"], index=x["days"]).pct_change()
    tbl = pd.DataFrame({"SPY strategy": yearly(bot_spy["ret"]), "QQQ strategy": yearly(bot_qqq["ret"]),
                        "SPY buy & hold": yearly(spy_bh.dropna())}).T
    print(tbl.to_string(float_format=lambda v: f"{v:+.1%}"))
    pickle.dump({"paper": paper, "bot_spy": bot_spy, "bot_qqq": bot_qqq}, open(f"{D}/btm_results.pkl", "wb"))
