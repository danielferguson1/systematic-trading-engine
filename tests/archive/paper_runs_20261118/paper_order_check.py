"""Order-path check against the Alpaca PAPER API (INVESTOR_AUDIT.md, "Next Self-Generated Prompt").

Run by hand from the repo folder, market open, bot stopped:
    python tests/archive/paper_runs_20261118/paper_order_check.py
Passed all 12 steps on 2026-11-18 (bot_log_excerpt.log beside it, git-ignored; results in INVESTOR_AUDIT.md,
iteration 13). It places real paper orders, through the bot's own functions:
1. buys 1 share of QQQ through submit_entry;
2. places its hard stop, buys a second share, and checks the stop is replaced for 2;
3. re-sends the first order's client_order_id: records Alpaca's refusal, then checks send_order answers it with the
   order already there;
4. creates HALT: every order is cancelled and EVERY position closed, the swing ones too. The swing trend position is
   bought back at the next 15:45 decision the bot is running for; a dip trade in progress is not.
Each step is written to bot.log as "[TEST] PASS/FAIL ...". A scratch trades.db is used, so the test's orders don't
count in the day-trading slippage figures. If a step fails before the halt, the QQQ shares are closed again.
"""
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))   # the repo folder: bot.py, db.py, config.py

from alpaca.common.exceptions import APIError  # noqa: E402
from alpaca.trading.enums import OrderSide, OrderStatus, TimeInForce  # noqa: E402
from alpaca.trading.requests import MarketOrderRequest  # noqa: E402

import bot  # noqa: E402
import db  # noqa: E402

SYM = bot.config.MOMENTUM_SYMBOL
results: list[str] = []


def step(name: str, ok: bool, detail: str = ""):
    line = f"{'PASS' if ok else 'FAIL'}  {name}" + (f": {detail}" if detail else "")
    results.append(line)
    bot.log.info(f"[TEST] {line}")
    if not ok:
        raise AssertionError(line)


def stops() -> list:
    return [o for o in bot.open_orders(SYM) if getattr(o, "stop_price", None)]


def show(orders) -> str:
    return "; ".join(f"{o.side.value} {o.qty} stop ${float(o.stop_price):,.2f} {o.time_in_force.value} id {o.id}"
                     for o in orders) or "no stop order"


def buy_one(tag: str, stamp: str):
    ask = float(bot.latest_quote(SYM).ask_price)
    req = MarketOrderRequest(symbol=SYM, qty=1, side=OrderSide.BUY, time_in_force=TimeInForce.DAY,
                             client_order_id=f"{bot.MOM_PREFIX}check-{stamp}-{tag}")
    order = bot.submit_entry(req, ask)
    return req, order, bot.wait_for_order(order.id), ask


def preflight():
    lock = bot.single_instance()   # refuses while the bot runs, and keeps it from starting during the check
    clock = bot.trading_client.get_clock()
    left = (clock.next_close - clock.timestamp).total_seconds() / 60
    problem = ("the market is closed" if not clock.is_open else
               f"only {left:.0f} min to the close (need 20)" if left < 20 else
               f"{bot.config.HALT_FILE.name} exists" if bot.config.HALT_FILE.exists() else
               f"{SYM} is already held" if any(bot.key(p.symbol) == SYM for p in bot.trading_client.get_all_positions())
               else f"{SYM} has open orders" if bot.open_orders(SYM) else None)
    if problem:
        lock.close()
        raise SystemExit(f"Not run: {problem}. Nothing was sent.")
    return lock


def run(stamp: str):
    req, order, filled, ask = buy_one("entry", stamp)
    step("entry through submit_entry", filled == 1, f"order {order.id} filled {filled:g} (ask ${ask:,.2f})")

    result = bot.ensure_momentum_stop(SYM)
    s = stops()
    entry = float(bot.trading_client.get_open_position(SYM).avg_entry_price)
    want = bot.momentum.stop_price(entry, 1)
    step("hard stop placed", result.startswith("placed") and len(s) == 1 and float(s[0].qty) == 1
         and s[0].side == OrderSide.SELL and s[0].time_in_force == TimeInForce.GTC
         and abs(float(s[0].stop_price) - (want or 0)) < 0.005, f"{result}; entry ${entry:,.2f}; {show(s)}")
    step("a stop that is right is left alone", bot.ensure_momentum_stop(SYM) == "stop in place")

    old = s[0].id
    # the bot's own path: Alpaca refuses a buy while a sell stop is open (403 "potential wash trade detected"), so
    # momentum_trade cancels the stop first. The check number is the time of day: no clash with a real check's id.
    done = bot.momentum_trade(SYM, 1.0, 2, float(bot.latest_quote(SYM).ask_price), datetime.now().date(),
                              int(stamp[-6:]))
    held = float(bot.trading_client.get_open_position(SYM).qty)
    step("second share through momentum_trade", held == 2, f"{', '.join(done)}; {SYM} held: {held:g}")
    s = stops()
    old_status = bot.trading_client.get_order_by_id(old).status
    step("hard stop replaced for 2 shares", len(s) == 1 and float(s[0].qty) == 2
         and old_status == OrderStatus.CANCELED, f"old stop {old_status.value}; {show(s)}")

    try:
        dup = bot.trading_client.submit_order(req)
        step("Alpaca refuses a reused client_order_id", False, f"ACCEPTED as order {dup.id}: a duplicate was placed")
    except APIError as e:
        step("Alpaca refuses a reused client_order_id", e.status_code == 422 and "client_order_id" in str(e),
             f"status {e.status_code}, text {str(e)!r}")
    again = bot.send_order(req)
    step("send_order answers the refusal with the order already there", str(again.id) == str(order.id),
         f"returned {again.id}")
    qty = float(bot.trading_client.get_open_position(SYM).qty)
    step("no duplicate position", qty == 2, f"{SYM} held: {qty:g}")

    before = bot.trading_client.get_all_positions()
    bot.config.HALT_FILE.write_text("paper order-path check (paper_order_check.py)")
    bot.state["kill"] = bot.kill_switch(bot.trading_client.get_clock().timestamp)
    step("kill_switch reads the HALT file", bot.state["kill"] == "halt")
    bot.halt_account()   # raises if Alpaca refuses a close
    left, orders = before, []
    for _ in range(30):
        time.sleep(1)
        left, orders = bot.trading_client.get_all_positions(), bot.open_orders()
        if not left and not orders:
            break
        bot.halt_account()   # the re-run path: a position with no order of its own working
    step("HALT closed every position and cancelled every order", not left and not orders,
         f"were held: {', '.join(f'{float(p.qty):g} {p.symbol}' for p in before)}; still held: "
         f"{', '.join(p.symbol for p in left) or 'none'}; open orders: {len(orders)}")
    try:
        bot.place_stop(SYM, 1, 1.0)
        step("no stop is placed while halted", False, "a stop was sent")
    except RuntimeError as e:
        step("no stop is placed while halted", "halted" in str(e), str(e))

    bot.config.HALT_FILE.unlink()
    bot.state["kill"] = bot.kill_switch(bot.trading_client.get_clock().timestamp)
    step("HALT lifts once the file is deleted", bot.state["kill"] is None)
    bot.state["halted"] = False
    bot.notify("[HALT] lifted: the HALT file is gone (paper order-path check done).")


def main():
    bot.setup_logging()
    lock = preflight()
    db.DB_PATH = Path(tempfile.mkdtemp()) / "check.db"   # db.connect() reads this module global
    db.init()
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    bot.log.info(f"=== [TEST] Paper order-path check {stamp}: 1+1 share {SYM}, hard stop, duplicate id, HALT ===")
    try:
        run(stamp)
    except Exception:
        bot.log.info("[TEST] stopped:\n" + traceback.format_exc())
        if not bot.config.HALT_FILE.exists() and not bot.position_gone(SYM):
            try:
                bot.flatten(SYM)   # the halt never ran: take back only the test's shares, swing untouched
            except Exception as e:
                bot.log.info(f"[TEST] [!] could not close {SYM} ({type(e).__name__}: {e}). Close it on alpaca.markets.")
        elif bot.config.HALT_FILE.exists():
            bot.log.info(f"[TEST] [!] {bot.config.HALT_FILE.name} left in place: check Alpaca, then delete it.")
    finally:
        lock.close()
        print("\n".join(["", "Paper order-path check:", *results]))


if __name__ == "__main__":
    main()
