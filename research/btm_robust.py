"""Robustness of the Beat the Market rules beyond SPY: QQQ stress tests, IWM and DIA as fresh samples, an equal-weight
mix of all four, and whether the free IEX feed (what the bot sees live) gives the same signals as SIP.

    python btm_robust.py intraday
"""
import pickle

import numpy as np
import pandas as pd

import btm
from btm import PUBLISHED, line, run, stats, yearly

BOT = dict(size="1x", costs="alpaca", exit_offset=10)   # no borrowing, Alpaca costs, flat by 15:50
data = {s: btm.prepare(btm.load(s)) for s in ("SPY", "QQQ", "IWM", "DIA")}

print("== QQQ stress tests (1x, flat 15:50) ==")
for name, kw in (("QQQ Alpaca costs", BOT), ("QQQ 0.5 bp/side", {**BOT, "costs": 0.5}),
                 ("QQQ 1 bp/side", {**BOT, "costs": 1.0}), ("QQQ 2 bp/side", {**BOT, "costs": 2.0}),
                 ("QQQ fill 1 min late", {**BOT, "delay": 1}), ("QQQ fill 2 min late", {**BOT, "delay": 2}),
                 ("QQQ long only", {**BOT, "sides": (1,)}), ("QQQ short only", {**BOT, "sides": (-1,)}),
                 ("QQQ lookback 14, noise x1.5", {**BOT, "vm": 1.5})):
    line(name, run(data["QQQ"], **kw))

print("\n== Fresh samples: same rules, 1x, Alpaca costs, flat 15:50 ==")
rets = {}
for s in ("SPY", "QQQ", "IWM", "DIA"):
    res = run(data[s], **BOT)
    rets[s] = line(f"{s}", res)
    line(f"{s} 1 bp/side", run(data[s], **{**BOT, "costs": 1.0}))
mix = pd.DataFrame(rets).dropna().mean(axis=1)    # 25% of the account in each (rebalanced daily)
mix_res = pd.DataFrame({"ret": mix, "trades": 0.0})
line("equal-weight SPY+QQQ+IWM+DIA", mix_res)
tbl = pd.DataFrame({s: yearly(r) for s, r in rets.items()} | {"mix": yearly(mix)}).T
print(tbl.to_string(float_format=lambda v: f"{v:+.1%}"))

print("\n== QQQ trade-level (1x, Alpaca costs, flat 15:50) ==")
q = run(data["QQQ"], **BOT)
traded = q[q.trades > 0]
print(f"days with a trade {len(traded) / len(q):.0%}, winning days {np.mean(traded.ret > 0):.0%}, "
      f"avg traded day {traded.ret.mean() * 1e4:+.1f} bps, worst day {q.ret.min():+.2%}, best {q.ret.max():+.2%}, "
      f"costs {q.cost.sum() / q.aum.iloc[0]:.1%} of starting equity over 10.8 years")
for half, sub in (("pre-pub", q[pd.Index(q.index) < PUBLISHED]), ("post-pub", q[pd.Index(q.index) >= PUBLISHED])):
    print(f"  {half}: long side ${sub.pnl_long.sum():+,.0f}, short side ${sub.pnl_short.sum():+,.0f} (before costs)")

# ---------- IEX vs SIP signals (2 years of 5-minute IEX bars in bars2y.pkl) ----------
iex = pickle.load(open("bars2y.pkl", "rb"))


def iex_inputs(sym):
    """date -> (IEX open, {minute: IEX price at that minute}, {minute: IEX VWAP}) at the :00 / :30 checks."""
    b = iex[sym]
    t = b.index.tz_convert(btm.ET)
    out = {}
    for d, g in b.groupby(t.date):
        gt = g.index.tz_convert(btm.ET)
        start = gt.hour * 60 + gt.minute - 570
        if start[0] != 0:
            continue
        typ = (g["high"] + g["low"] + g["close"]) / 3
        vw = (typ * g["volume"]).cumsum() / g["volume"].cumsum()
        end = start + 5                                   # a 5-minute bar's close is the price at its end
        out[d] = (g["open"].iloc[0], dict(zip(end, g["close"])), dict(zip(end, vw)))
    return out


def run_with(x, inputs, use_iex):
    """btm.run's rules at 1x / Alpaca costs / flat 15:50, on the days IEX has, deciding on IEX or SIP inputs and
    always filling at the SIP price of that minute."""
    C, VW, O, S = x["C"], x["VWAP"], x["O"], x["sigma"]
    aum, out, decisions = 100_000.0, [], []
    for d, day in enumerate(x["days"]):
        if day not in inputs or np.isnan(S[d, 29]) or np.isnan(x["prev"][d]):
            continue
        L, pc = x["length"][d], x["prev"][d]
        io, ip, iv = inputs[day]
        o = io if use_iex else O[d]
        shares = int(aum / O[d])
        q, cash, cost = 0, 0.0, 0.0
        close_k = L - 11
        for m in range(30, L - 10, 30):
            p = ip.get(m, np.nan) if use_iex else C[d, m - 1]
            v = iv.get(m, np.nan) if use_iex else VW[d, m - 1]
            if np.isnan(p) or np.isnan(v):
                p, v = C[d, m - 1], VW[d, m - 1]
            s = S[d, m - 1]
            ub, lb = max(o, pc) * (1 + s), min(o, pc) * (1 - s)
            new = 1 if p > max(ub, v) else -1 if p < min(lb, v) else 0
            decisions.append((day, m, new))
            if new != q:
                dq = (new - q) * shares
                px = C[d, m - 1]
                cash -= dq * px
                cost += abs(dq) * 0.005 + abs(min(dq, 0)) * px * 0.278e-4
                q = new
        if q:
            px = C[d, close_k]
            cash += q * shares * px
            cost += shares * 0.005 + (shares * px * 0.278e-4 if q > 0 else 0)
        out.append((day, (cash - cost) / aum))
        aum += cash - cost
    return pd.Series(dict(out)), decisions


print("\n== Free IEX feed vs SIP for the signal (Nov 2024 .. Nov 2026; fills at the SIP price either way) ==")
for s in ("SPY", "QQQ", "IWM"):
    inputs = iex_inputs(s)
    r_sip, d_sip = run_with(data[s], inputs, use_iex=False)
    r_iex, d_iex = run_with(data[s], inputs, use_iex=True)
    same = np.mean([a[2] == b[2] for a, b in zip(d_sip, d_iex)])
    a, b = stats(r_sip), stats(r_iex)
    print(f"{s}: {len(r_sip)} days, same decision at {same:.1%} of checks | SIP signals {a['cagr']:+.1%}/yr "
          f"(Sharpe {a['sharpe']:+.2f}) vs IEX signals {b['cagr']:+.1%}/yr (Sharpe {b['sharpe']:+.2f})")
