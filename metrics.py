"""Performance metrics shared by backtest.py and report.py."""
import math
import statistics
from collections import defaultdict, deque
import pandas as pd

import config


LONG_ONLY = {s.replace("/", "") for s in config.CRYPTO_WATCHLIST}  # Alpaca can't short crypto


def round_trips(fills) -> list[float]:
    """fills: iterable of (symbol, side, qty, price, order_id) in time order.
    FIFO-matches each fill against open lots on the other side (longs and shorts); returns realized P&L per
    closing order. A sell with nothing to close opens a short, except in LONG_ONLY symbols, where it can only be
    a position opened before logging began and is ignored."""
    return list(_pnl_by_order(fills).values())


def daily_pnl(fills, symbol: str, days) -> list[float]:
    """Realized P&L of `symbol` per New York day, oldest first: every day in `days` (0 where nothing closed: a flat
    day is a result too) and every day something closed, decided or not (a kill-switch close, a leftover closed the
    next morning). fills: (ts, symbol, side, qty, price, order_id) in time order; an order counts on its last fill."""
    fills = [f for f in fills if f[1] == symbol]
    closed_on = {f[5]: pd.Timestamp(f[0]).tz_convert("America/New_York").date() for f in fills}
    by_day: dict = defaultdict(float)
    for order_id, pnl in _pnl_by_order([f[1:] for f in fills]).items():
        by_day[closed_on[order_id]] += pnl
    return [by_day.get(d, 0.0) for d in sorted(set(days) | set(by_day))]


def edge_t(daily: list[float]) -> float | None:
    """t-statistic of the mean daily P&L (None below 2 days or with no spread)."""
    if len(daily) < 2 or statistics.stdev(daily) == 0:
        return None
    return statistics.fmean(daily) / (statistics.stdev(daily) / math.sqrt(len(daily)))


def _pnl_by_order(fills) -> dict:
    """round_trips() by closing order id."""
    lots: dict = defaultdict(deque)   # symbol -> [signed qty, price]; all lots of a symbol share one sign
    pnl_by_order: dict = {}
    for symbol, side, qty, price, order_id in fills:
        sign = 1 if side == "buy" else -1
        remaining, pnl, matched = qty, 0.0, False
        while remaining > 1e-9 and lots[symbol] and lots[symbol][0][0] * sign < 0:
            lot = lots[symbol][0]
            take = min(abs(lot[0]), remaining)
            pnl += take * (price - lot[1]) * (1 if lot[0] > 0 else -1)
            lot[0] += take * sign
            remaining -= take
            matched = True
            if abs(lot[0]) <= 1e-9:
                lots[symbol].popleft()
        if matched:
            pnl_by_order[order_id] = pnl_by_order.get(order_id, 0.0) + pnl
        if remaining > 1e-9 and not (sign < 0 and symbol in LONG_ONLY):
            lots[symbol].append([remaining * sign, price])
    return pnl_by_order


def slippage(orders, fills) -> list[tuple[str, float]]:
    """What execution really cost, per order, against the price the bot decided on.
    orders: (order_id, side 'buy'/'sell', decision price, note) in time order; fills: as for round_trips().
    Returns (note, bps) per order that filled: its quantity-weighted fill price against the decision price,
    positive = worse than decided (paid more on a buy, got less on a sell). The backtest's cost per side is the
    number to compare it with."""
    got: dict = defaultdict(lambda: [0.0, 0.0])   # order_id -> [qty, qty x price]
    for _, _, qty, price, order_id in fills:
        got[order_id][0] += qty
        got[order_id][1] += qty * price
    out = []
    for order_id, side, decided, note in orders:
        qty, value = got.get(order_id, (0.0, 0.0))
        if qty > 0 and decided:
            out.append((note, (1 if side == "buy" else -1) * (value / qty - decided) / decided * 1e4))
    return out


def slippage_line(name: str, bps: list[float]) -> str:
    return (f"{name}: {sum(bps) / len(bps):+.1f} bps a side on average over {len(bps)} orders "
            f"(worst {max(bps):+.1f})") if bps else f"{name}: no filled orders yet"


def live_momentum_targets(rows) -> dict[tuple, int]:
    """db.momentum_decisions() rows -> {(New York date, check "HH:MM"): +1, -1 or 0}, the keys of
    backtest.momentum_signals(). A decision taken late in its 5-minute window (10:03) belongs to its check (10:00);
    a check decided twice (a retried trade) keeps the last."""
    out = {}
    for ts, action, detail in rows:
        hh, mm = map(int, detail.split()[1].split(":"))
        goal = int(action.split()[1])
        out[(pd.Timestamp(ts).tz_convert("America/New_York").date(), f"{hh:02d}:{mm - mm % 30:02d}")] = \
            (goal > 0) - (goal < 0)
    return out


def decision_match(live: dict, replay: dict) -> tuple[int, int, list]:
    """(checks that match, checks both have, [(check, live, replay)] that differ, oldest first)."""
    both = sorted(live.keys() & replay.keys())
    diff = [(c, live[c], replay[c]) for c in both if live[c] != replay[c]]
    return len(both) - len(diff), len(both), diff


def summarize(equity: pd.Series, trade_pnls: list[float]) -> dict:
    """equity: account value indexed by tz-aware timestamp."""
    daily = equity.resample("1D").last().dropna()
    rets = daily.pct_change().dropna()
    std = rets.std()
    sharpe = rets.mean() / std * math.sqrt(252) if len(rets) > 1 and std > 0 else 0.0
    wins = [p for p in trade_pnls if p > 0]
    return {
        "trades": len(trade_pnls),
        "win_rate": len(wins) / len(trade_pnls) if trade_pnls else 0.0,
        "avg_pnl": sum(trade_pnls) / len(trade_pnls) if trade_pnls else 0.0,
        "total_return": equity.iloc[-1] / equity.iloc[0] - 1 if len(equity) > 1 else 0.0,
        "sharpe": sharpe,
        "max_drawdown": (equity / equity.cummax() - 1).min() if len(equity) else 0.0,
    }


def print_summary(s: dict) -> None:
    print(f"  Trades:        {s['trades']}")
    print(f"  Win rate:      {s['win_rate']:.1%}")
    print(f"  Avg P&L/trade: ${s['avg_pnl']:.2f}")
    print(f"  Total return:  {s['total_return']:.2%}")
    print(f"  Sharpe (ann.): {s['sharpe']:.2f}")
    print(f"  Max drawdown:  {s['max_drawdown']:.2%}")
