"""Daily (hold days to months) strategies on ETFs, 2017-01 .. 2026-11, Alpaca SIP daily bars adjusted for splits and
dividends (= total return). Every rule is a published one with its published parameters, and all of 2017-2026 is
after its publication, so nothing here is fitted to this data. H1 = 2017-2021, H2 = 2022-2026 (holdout-style check:
a rule should work in both).

    python daily_research.py daily

Execution model: a signal computed from day t's close is traded at day t's close (the bot computes it a few minutes
before the close with the live price and sends the order then); `lag=1` delays every trade by a full day as a
robustness check. Costs: `cost_bps` per side on every weight change, cash leg included when cash is BIL.
"""
import pickle
import sys

import numpy as np
import pandas as pd

D = sys.argv[1] if len(sys.argv) > 1 else "daily"
raw = pickle.load(open(f"{D}/etf_daily.pkl", "rb"))["all"]
close = raw["close"].unstack(0)
open_ = raw["open"].unstack(0)
for x in (close, open_):
    x.index = pd.DatetimeIndex(x.index.tz_convert("America/New_York").date)
ret = close.pct_change()
START, SPLIT = pd.Timestamp("2017-01-03"), pd.Timestamp("2022-01-01")


def sma(x, n):
    return x.rolling(n).mean()


def rsi_wilder(c, n=2):
    delta = c.diff()
    au = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    ad = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + au / ad)


def month_end_flags(index):
    s = pd.Series(index, index=index)
    return s.groupby([index.year, index.month]).transform("max") == s


def frame():
    return pd.DataFrame(0.0, index=close.index, columns=close.columns)


# ---------- strategies: weights decided at day t's close ----------

def buy_hold(sym="SPY"):
    w = frame(); w[sym] = 1.0
    return w


def sma_filter(sym="SPY", n=200):
    w = frame(); w[sym] = (close[sym] > sma(close[sym], n)).astype(float)
    return w


def faber(syms=("SPY",), months=10):
    """Faber (2007): at each month end, hold an asset (1/N) if its close is above its 10-month SMA."""
    me = month_end_flags(close.index)
    w = frame()
    for s in syms:
        m = close.loc[me, s]
        sig = (m > m.rolling(months).mean()).astype(float) / len(syms)
        w[s] = sig.reindex(close.index).ffill().fillna(0.0)
    return w


def gem():
    """Antonacci (2014) dual momentum: monthly; if SPY's 12-month return beats T-bills (BIL), hold the stronger of
    SPY / EFA, else AGG."""
    me = month_end_flags(close.index)
    m = close.loc[me]
    r12 = m / m.shift(12) - 1
    pick = pd.Series(np.where(r12["SPY"] > r12["BIL"], np.where(r12["SPY"] >= r12["EFA"], "SPY", "EFA"), "AGG"),
                     index=m.index)
    pick[r12["SPY"].isna()] = None
    w = frame()
    for s in ("SPY", "EFA", "AGG"):
        w[s] = (pick == s).astype(float).reindex(close.index).ffill().fillna(0.0)
    return w


def rsi2(syms=("SPY", "QQQ", "IWM", "DIA"), entry=10, trend=200, exit_sma=5):
    """Connors (2008): buy at the close when RSI(2) < 10 and close > 200-day SMA; sell at the first close above the
    5-day SMA. 1/N of the account per symbol."""
    w = frame()
    for s in syms:
        c = close[s]
        r, up, ex = rsi_wilder(c).to_numpy(), (c > sma(c, trend)).to_numpy(), (c > sma(c, exit_sma)).to_numpy()
        pos, out = False, np.zeros(len(c))
        for i in range(len(c)):
            if not pos and r[i] < entry and up[i]:
                pos = True
            elif pos and ex[i]:
                pos = False
            out[i] = pos
        w[s] = out / len(syms)
    return w


def turn_of_month(sym="SPY"):
    """McConnell & Xu (2008): hold over trading days -1..+3 around each month end."""
    idx = close.index
    g = pd.Series(1, index=idx).groupby([idx.year, idx.month])
    k = g.cumcount() + 1                          # 1 = first trading day of the month
    m = g.cumcount(ascending=False) + 1           # 1 = last trading day
    w = frame(); w[sym] = ((m <= 2) | (k <= 2)).astype(float).to_numpy()
    return w


# ---------- engine ----------

def run(w, cost_bps=2.0, lag=0, cash="BIL"):
    w = w.shift(lag).fillna(0.0)
    risky = w.drop(columns=[cash], errors="ignore")
    cw = (1 - risky.sum(axis=1)).clip(lower=0)
    full = risky.assign(**{cash: cw}) if cash else risky
    held = full.shift(1).fillna(0.0)               # weight decided at t's close earns t+1's return
    r = ret.reindex(columns=full.columns).fillna(0.0)
    gross = (held * r).sum(axis=1)
    turnover = full.diff().abs().sum(axis=1).shift(1).fillna(0.0)
    net = gross - turnover * cost_bps / 1e4
    entries = int(((risky > 0) & (risky.shift(1).fillna(0) == 0)).sum().sum())
    return net[net.index >= START], risky.sum(axis=1)[risky.index >= START], entries


def stats(r, exposure=None):
    eq = (1 + r).cumprod()
    yrs = len(r) / 252
    cagr = eq.iloc[-1] ** (1 / yrs) - 1
    bil = ret["BIL"].reindex(r.index).fillna(0.0)
    ex = r - bil
    sharpe = ex.mean() / ex.std() * np.sqrt(252) if ex.std() > 0 else 0.0
    dd = (eq / eq.cummax() - 1).min()
    yearly = (1 + r).groupby(r.index.year).prod() - 1
    return dict(cagr=cagr, vol=r.std() * np.sqrt(252), sharpe=sharpe, maxdd=dd, worst_year=yearly.min(),
                pos_years=(yearly > 0).mean(), exposure=exposure.mean() if exposure is not None else np.nan,
                yearly=yearly)


def line(name, w, **kw):
    r, expo, entries = run(w, **kw)
    s, h1, h2 = stats(r, expo), stats(r[r.index < SPLIT]), stats(r[r.index >= SPLIT])
    print(f"{name:<34} CAGR {s['cagr']:+6.1%}  vol {s['vol']:5.1%}  Sharpe {s['sharpe']:+5.2f}  maxDD {s['maxdd']:+6.1%}"
          f"  worst yr {s['worst_year']:+6.1%}  in mkt {s['exposure']:4.0%}  entries/yr {entries / (len(r) / 252):5.1f}"
          f"  | H1 {h1['cagr']:+6.1%} S{h1['sharpe']:+5.2f} DD{h1['maxdd']:+6.1%}"
          f"  | H2 {h2['cagr']:+6.1%} S{h2['sharpe']:+5.2f} DD{h2['maxdd']:+6.1%}")
    return r


if __name__ == "__main__":
    print(f"{START.date()} .. {close.index[-1].date()}, costs 2 bps/side unless noted; Sharpe = excess over T-bills (BIL)")
    print(f"T-bills (BIL) CAGR {stats(ret['BIL'][ret.index >= START])['cagr']:+.1%}\n")
    strategies = {
        "buy & hold SPY": buy_hold("SPY"),
        "buy & hold QQQ": buy_hold("QQQ"),
        "SPY > 200d SMA, else BIL": sma_filter("SPY"),
        "Faber 10m SMA, SPY": faber(("SPY",)),
        "Faber GTAA-5 (SPY EFA IEF VNQ DBC)": faber(("SPY", "EFA", "IEF", "VNQ", "DBC")),
        "GEM dual momentum": gem(),
        "Connors RSI(2) SPY QQQ IWM DIA": rsi2(),
        "Connors RSI(2) SPY only": rsi2(("SPY",)),
        "Turn of month SPY": turn_of_month("SPY"),
    }
    out = {}
    for name, w in strategies.items():
        out[name] = line(name, w)
    print("\nRobustness: one-day execution delay (lag=1), and 10 bps/side")
    for name in ("SPY > 200d SMA, else BIL", "Faber GTAA-5 (SPY EFA IEF VNQ DBC)", "GEM dual momentum",
                 "Connors RSI(2) SPY QQQ IWM DIA", "Turn of month SPY"):
        line(name + " lag1", strategies[name], lag=1)
        line(name + " 10bp", strategies[name], cost_bps=10)
    print("\nCalendar-year returns")
    print(pd.DataFrame({k: stats(v)["yearly"] for k, v in out.items()}).T.to_string(float_format=lambda x: f"{x:+.1%}"))

    # where the market's return happens: overnight (close -> next open) vs intraday (open -> close), SPY
    on = (open_["SPY"] / close["SPY"].shift(1) - 1)[close.index >= START]
    intra = (close["SPY"] / open_["SPY"] - 1)[close.index >= START]
    print("\nSPY, compounded by year: overnight (close->open) vs intraday (open->close), no costs")
    print(pd.DataFrame({"overnight": (1 + on).groupby(on.index.year).prod() - 1,
                        "intraday": (1 + intra).groupby(intra.index.year).prod() - 1})
          .T.to_string(float_format=lambda x: f"{x:+.1%}"))
    yrs = len(on) / 252
    print(f"whole period CAGR: overnight {(1 + on).prod() ** (1 / yrs) - 1:+.1%}, "
          f"intraday {(1 + intra).prod() ** (1 / yrs) - 1:+.1%}")
