"""Performance metrics shared by backtest.py and report.py."""
import math
from collections import defaultdict, deque
import pandas as pd

import config


LONG_ONLY = {s.replace("/", "") for s in config.CRYPTO_WATCHLIST}  # Alpaca can't short crypto


def round_trips(fills) -> list[float]:
    """fills: iterable of (symbol, side, qty, price, order_id) in time order.
    FIFO-matches each fill against open lots on the other side (longs and shorts); returns realized P&L per
    closing order. A sell with nothing to close opens a short, except in LONG_ONLY symbols, where it can only be
    a position opened before logging began and is ignored."""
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
    return list(pnl_by_order.values())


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
