"""Robustness of the live configuration, on the cached data (no download), with the bot's own code.

1. Momentum parameter grid: MOMENTUM_LOOKBACK x MOMENTUM_CHECK_MINUTES (and the hard stop), Alpaca costs and 1 bps.
   Criterion fixed before the run: the 4 neighbours of (14, 30) stay positive after
   publication, and none is more than half the live setting's return away. No parameter is changed on the result.
2. Tail risk of the account as configured (swing + momentum): stationary block bootstrap (20-day mean blocks) of the
   combined daily returns, 10,000 paths of 1 year: P(drawdown past 10% / 20%), percentiles of the 1-year return.

    python sensitivity.py            (about 10 minutes: each grid point replays 10 years of 1-minute bars)
"""
import sys
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

BOT = Path.home() / "OneDrive" / "Desktop" / "qwen-alpaca-bot"
sys.path.insert(0, str(BOT))
import backtest  # noqa: E402
import config  # noqa: E402
import momentum  # noqa: E402

HERE = Path(__file__).parent
NY = "America/New_York"


def sessions_from_cache(symbol: str) -> list[tuple]:
    """backtest.load_minute_sessions() output, built from intraday/<symbol>_1m.pkl and intraday/calendar.pkl."""
    bars = pd.read_pickle(HERE / "intraday" / f"{symbol}_1m.pkl")
    cal = pd.read_pickle(HERE / "intraday" / "calendar.pkl")
    groups = dict(tuple(bars.groupby(bars.index.tz_convert(NY).date)))
    out = []
    for c in cal.itertuples():
        day = pd.Timestamp(c.date).date()
        g = groups.get(day)
        if g is None:
            continue
        o_ts, c_ts = pd.Timestamp(c.open).tz_convert(NY), pd.Timestamp(c.close).tz_convert(NY)
        g = g[(g.index >= o_ts) & (g.index < c_ts)]
        if g.empty:
            continue
        n = int((c_ts - o_ts).total_seconds() // 60)
        out.append((day, momentum.session_open(g, o_ts), momentum.minute_prices(g, o_ts, n),
                    momentum.vwap_by_minute(g, o_ts, n), n))
    return out


def cagr(r: pd.Series) -> float:
    return float((1 + r).prod() ** (252 / len(r)) - 1) if len(r) else float("nan")


def grid(sessions):
    rows = []
    for lookback in (7, 10, 14, 20, 30):
        for every in (15, 30, 60):
            for cost in ("alpaca", 1.0):
                with mock.patch.multiple(config, MOMENTUM_LOOKBACK=lookback, MOMENTUM_CHECK_MINUTES=every):
                    r = backtest.simulate_momentum(sessions, cost)["ret"]
                rows.append((lookback, every, cost, cagr(r), cagr(r[r.index < backtest.PUBLISHED]),
                             cagr(r[r.index >= backtest.PUBLISHED])))
    for stop in (0.0, 0.01, 0.02, 0.03, 0.05):
        with mock.patch.object(config, "MOMENTUM_STOP_PCT", stop):
            r = backtest.simulate_momentum(sessions, "alpaca")["ret"]
        rows.append(("stop", stop, "alpaca", cagr(r), cagr(r[r.index < backtest.PUBLISHED]),
                     cagr(r[r.index >= backtest.PUBLISHED])))
    return pd.DataFrame(rows, columns=["lookback", "every", "cost", "all", "before", "after"])


def bootstrap(daily: pd.Series, paths=10_000, days=252, block=20, seed=7):
    """Stationary block bootstrap: returns (max drawdowns, 1-year returns) of `paths` simulated years."""
    rng = np.random.default_rng(seed)
    x = daily.to_numpy()
    n = len(x)
    dd, ret = np.empty(paths), np.empty(paths)
    for p in range(paths):
        idx = np.empty(days, dtype=int)
        i = rng.integers(n)
        for d in range(days):
            idx[d] = i
            i = rng.integers(n) if rng.random() < 1 / block else (i + 1) % n
        eq = np.cumprod(1 + x[idx])
        dd[p] = (eq / np.maximum.accumulate(np.r_[1.0, eq])[1:] - 1).min()
        ret[p] = eq[-1] - 1
    return dd, ret


def main():
    qqq = sessions_from_cache(config.MOMENTUM_SYMBOL)
    print(f"{config.MOMENTUM_SYMBOL}: {len(qqq)} sessions {qqq[0][0]} .. {qqq[-1][0]}\n")
    g = grid(qqq)
    pd.set_option("display.width", 200)
    pct = {c: (lambda v: f"{v:+.1%}") for c in ("all", "before", "after")}
    print(g.to_string(index=False, formatters=pct))

    live = g[(g.lookback == 14) & (g.every == 30) & (g.cost == "alpaca")]["after"].iloc[0]
    nb = g[(g.cost == "alpaca") & (((g.lookback.isin([10, 20])) & (g.every == 30)) |
                                   ((g.lookback == 14) & (g.every.isin([15, 60]))))]
    print(f"\nLive setting after publication {live:+.1%}; neighbours: "
          + ", ".join(f"({r.lookback}, {r.every}) {r.after:+.1%}" for r in nb.itertuples()))
    robust = (nb["after"] > 0).all() and (abs(nb["after"] - live) <= live / 2).all()
    print(f"Criterion (all positive and within half of the live return): {'MET' if robust else 'NOT MET'}")

    # tail risk of the account as configured: momentum + swing on the same equity, daily
    mom = backtest.simulate_momentum(qqq, "alpaca")["ret"]
    closes = pd.read_pickle(HERE / "daily" / "etf_daily.pkl")["all"]
    closes = closes["close"].unstack(0) if "close" in getattr(closes, "columns", []) else closes
    closes.index = pd.DatetimeIndex(pd.to_datetime(closes.index).date)
    closes = closes[sorted(set(config.SWING_DIP_SYMBOLS) | {config.SWING_TREND_SYMBOL})].dropna()
    curve, _ = backtest.simulate_swing(closes, 2e-4)
    sw = curve["equity"].pct_change().dropna()
    sw = sw[sw.index >= closes.index[config.SWING_TREND_SMA - 1]]
    both = (sw.reindex(mom.index).fillna(0) + mom).dropna()
    both = both[both.index >= sw.index[0]]
    print(f"\nAccount as configured, {both.index[0].date()} .. {both.index[-1].date()}: CAGR {cagr(both):+.1%}, "
          f"historical max drawdown {((1 + both).cumprod() / (1 + both).cumprod().cummax() - 1).min():+.1%}")
    dd, ret = bootstrap(both)
    print("Block bootstrap, 10,000 one-year paths:")
    print(f"  P(drawdown past -10%) {np.mean(dd < -0.10):.1%}, past -15% {np.mean(dd < -0.15):.1%}, "
          f"past -20% (the halt) {np.mean(dd < -0.20):.1%}")
    print(f"  1-year return: 5th pct {np.percentile(ret, 5):+.1%}, median {np.median(ret):+.1%}, "
          f"95th {np.percentile(ret, 95):+.1%}; P(loss) {np.mean(ret < 0):.1%}")
    print(f"  max drawdown: median {np.median(dd):+.1%}, 5th pct {np.percentile(dd, 5):+.1%}, "
          f"1st pct {np.percentile(dd, 1):+.1%}")
    mom_post = mom[mom.index >= backtest.PUBLISHED]
    dd2, ret2 = bootstrap(mom_post)
    print(f"Day trading alone, after publication only ({len(mom_post)} days): P(1-year loss) {np.mean(ret2 < 0):.1%}, "
          f"5th pct 1-year return {np.percentile(ret2, 5):+.1%}")


if __name__ == "__main__":
    main()
