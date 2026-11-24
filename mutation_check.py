"""Are the money guards really tested? Switches each one off in a temporary copy of the code, one at a time, and
runs the tests: a guard whose removal no test notices is reported as SURVIVED. Exit code 1 if any survives, or if a
guard's line can no longer be found (the code changed: update its entry here).

    python mutation_check.py            # all of them, about 4 minutes
    python mutation_check.py kill swing # only those whose label contains one of these words

The real files are never touched. One mutant at a time, so it needs no more memory than the tests do.
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).parent
B, M, S, X = "bot.py", "momentum.py", "swing.py", "metrics.py"
ONE_OF = "if order.status in DEAD or not same:"
HISTORY = "if len(recent) < need or recent.isna().any() or recent.index[-1].date() != prev_session:"
PRICE = "elif trade is None or float(trade.price) <= 0 or now - trade.timestamp > timedelta(minutes=15):"
GUARDING = 'guarding = is_mom(o) and getattr(o, "stop_price", None) and key(o.symbol) in held'
SWEEP = '(getattr(o, "stop_price", None) and not is_orb(o))'
LATCH = "if why and tripped_since == since:"

# (what goes wrong without the guard, file, the guard as written, the same line with the guard off)
MUTANTS = [
    # --- kill switches
    ("kill: manual HALT file ignored", B, "if config.HALT_FILE.exists():", "if False:"),
    ("kill: nonsense account read accepted", B, "if not (equity > 0 and last_equity > 0):   # also catches NaN",
     "if False:"),
    ("kill: drawdown halt on a single read", B,
     "    if equity <= peak * (1 - config.KILL_DRAWDOWN_PCT):\n        time.sleep(5)",
     "    if False:\n        time.sleep(5)"),
    ("kill: second read dropped", B,
     "        time.sleep(5)   # liquidating everything is one-way: a single bad read must not do it\n"
     "        equity, last_equity = read()\n", "        time.sleep(5)\n"),
    ("kill: drawdown halt off", B,
     "    if equity <= peak * (1 - config.KILL_DRAWDOWN_PCT):\n        reason", "    if False:\n        reason"),
    ("kill: high-water mark never raised", B, "    if peak == equity:\n        db.put", "    if False:\n        db.put"),
    ("kill: daily kill not sticky", B, 'if db.get("kill_day") == today:', "if False:"),
    ("kill: daily loss kill off", B, "if equity <= last_equity * (1 - config.KILL_DAILY_LOSS_PCT):", "if False:"),
    ("halt: peak not reset", B, 'db.put("peak_equity", 0)   # once', "pass   # once"),
    ("halt: orders not cancelled", B, "close_all_positions(cancel_orders=True)",
     "close_all_positions(cancel_orders=False)"),
    ("halt: refused close not raised", B, "if r.status != 200]", "if False]"),
    ("halt: stop placed during halt", B, 'if state["kill"] == "halt":', "if False:"),
    ("loop: halt branch off", B, 'if kill == "halt":', "if False:"),
    ("loop: daily kill does not close intraday", B, "if stocks and kill:", "if False:"),
    ("loop: no end-of-day close-out", B, "if stocks and closing:", "if False:"),
    # --- entry chokepoint
    ("entry: kill switch not checked", B, '    if state["kill"]:\n        raise RuntimeError(f"kill switch on',
     '    if False:\n        raise RuntimeError(f"kill switch on'),
    ("entry: nonsense qty/price accepted", B, "if not (qty > 0 and price > 0 and math.isfinite(qty * price)):",
     "if False:"),
    ("entry: exposure cap off", B, "if not gross + qty * price <= config.MAX_GROSS_EXPOSURE * equity:", "if False:"),
    ("entry: shorts not counted", B, 'abs(float(p.market_value or "nan"))', 'float(p.market_value or "nan")'),
    ("entry: missing position value counts as 0", B, 'p.market_value or "nan"', "p.market_value or 0"),
    # --- orders safe to repeat
    ("order: no client_order_id", B, 'request.client_order_id = f"bot-{uuid.uuid4().hex}"', "pass"),
    ("order: every refusal treated as duplicate", B, 'if e.status_code != 422 or "client_order_id" not in str(e):',
     "if False:"),
    ("order: dead or different duplicate passed off", B, ONE_OF, "if False:"),
    ("order: different duplicate passed off", B, ONE_OF, "if order.status in DEAD:"),
    ("order: dead duplicate passed off", B, ONE_OF, "if not same:"),
    ("order: momentum id random", B, 'client_order_id=f"{MOM_PREFIX}{today:%Y%m%d}-{check}-{side.value}"), price)',
     'client_order_id=f"{MOM_PREFIX}{uuid.uuid4().hex}"), price)'),
    ("order: swing id random", B, 'client_order_id=f"{SWING_PREFIX}{today:%Y%m%d}-{s}-{side.value}")',
     'client_order_id=f"{SWING_PREFIX}{uuid.uuid4().hex}")'),
    ("order: unfilled order not cancelled after the wait", B, "            trading_client.cancel_order_by_id(order_id)",
     "            pass"),
    # --- momentum: the hard stop and the trade around it
    ("mom: trades over an open order", B, 'if any(not getattr(o, "stop_price", None) for o in orders):', "if False:"),
    ("mom: stop not cancelled before the trade", B, "if orders and not cancel_and_wait(sym, orders):", "if False:"),
    ("mom: partial close accepted", B, "if filled < abs(held) - 1e-9:", "if False:"),
    ("mom: stop not restored after a failed trade", B,
     "        try:   # whatever is still held gets its stop back; the failed step, not this, is what gets reported\n"
     "            ensure_momentum_stop(sym)", "        try:\n            pass"),
    ("mom: no stop after the trade", B, "    ensure_momentum_stop(sym)\n    return done", "    return done"),
    ("mom: orphan stop left", B, "        if stops and not cancel_and_wait(sym, stops):", "        if False:"),
    ("mom: stop side not checked", B, "stops[0].side == exit_side and", "True and"),
    ("mom: stop qty not checked", B, "abs(float(stops[0].qty) - abs(qty)) < 1e-9", "True"),
    ("mom: stop price not checked", B, "and abs(float(stops[0].stop_price) - stop) < 0.005):", "and True):"),
    ("mom: past-the-stop not closed", B,
     "    if (qty > 0 and price <= stop) or (qty < 0 and price >= stop):\n        flatten(sym)",
     "    if False:\n        flatten(sym)"),
    ("mom: old stop not cancelled before a new one", B,
     '    if not cancel_and_wait(sym, stops):\n        raise RuntimeError(f"momentum: old',
     '    if False:\n        raise RuntimeError(f"momentum: old'),
    ("mom: trades under the daily kill", B, 'if config.STRATEGY != "momentum" or state["kill"]:',
     'if config.STRATEGY != "momentum":'),
    ("mom: leftover position not closed", B, 'if held and minutes < checks[0] and not st["done"]:', "if False:"),
    ("mom: late first bar accepted", B,
     'if bars.empty or bars.index[0].tz_convert(NY) - st["open"] > timedelta(minutes=5):', "if bars.empty:"),
    ("mom: stale bar accepted", B, "if now - last_end > timedelta(minutes=3):", "if False:"),
    ("mom: patchy history accepted", B, "if len(b) < 0.9 * minutes:", "if False:"),
    ("mom: non-session accepted", B, "if not cal or cal[-1].date != today:", "if cal and False:"),
    ("mom: stop on the wrong side", M, "(1 - pct if qty > 0 else 1 + pct)", "(1 + pct if qty > 0 else 1 - pct)"),
    ("mom: long without clearing VWAP", M, "if price > max(upper, vwap):", "if price > min(upper, vwap):"),
    ("sweep: a short's stop cancelled as a stale entry", B, SWEEP, "False"),
    ("sweep: an ORB stop entry no longer counted as pending", B, SWEEP, '(getattr(o, "stop_price", None))'),
    ("eod: guarding stop cancelled early", B, GUARDING, "guarding = False"),
    ("eod: orphan stop kept", B, GUARDING, 'guarding = is_mom(o) and getattr(o, "stop_price", None)'),
    ("eod: failed close not raised", B, '    if failed:\n        raise RuntimeError(f"close failed for',
     '    if False:\n        raise RuntimeError(f"close failed for'),
    ("flatten: stop not restored after a failed close", B,
     "        restore_stop(symbol, stop_price, e, stop_side or OrderSide.SELL)\n", "        pass\n"),
    ("flatten: slow cancel not waited out", B, "        orders_released(symbol, orders, 30)", "        pass"),
    ("replay: a late decision not counted to its check", X, 'f"{hh:02d}:{mm - mm % 30:02d}"', 'f"{hh:02d}:{mm:02d}"'),
    ("replay: a differing decision counted as a match", X, "if live[c] != replay[c]]", "if False]"),
    ("edge: a close on an undecided day dropped", X, "for d in sorted(set(days) | set(by_day))]",
     "for d in sorted(days)]"),
    ("stop: day trade left open by a stop in the session", B, "    close_day_trades_at_stop()\n    warn_left_open()",
     "    warn_left_open()"),
    ("stop: day trade closed outside regular hours", B,
     "if not day_positions() or not trading_client.get_clock().is_open:", "if not day_positions():"),
    ("eod and stop: swing positions closed with the day trade", B,   # day_positions(): close-out and stop share it
     "            if key(p.symbol) not in keep and p.asset_class != AssetClass.CRYPTO]",
     "            if p.asset_class != AssetClass.CRYPTO]"),
    # --- swing
    ("swing: bad history accepted", B, HISTORY, "if False:"),
    ("swing: gapped history accepted", B, HISTORY, "if len(recent) < need or recent.index[-1].date() != prev_session:"),
    ("swing: stale history accepted", B, HISTORY, "if len(recent) < need or recent.isna().any():"),
    ("swing: no price check", B, PRICE, "elif False:"),
    ("swing: stale price accepted", B, PRICE, "elif trade is None or float(trade.price) <= 0:"),
    ("swing: trades over an open order", B, "        if s in busy:", "        if False:"),
    ("swing: buys under the kill", B, '        if qty > 0 and state["kill"]:', "        if False:"),
    ("swing: buy skips the chokepoint", B,
     "order = submit_entry(request, live[s]) if qty > 0 else send_order(request)", "order = send_order(request)"),
    ("swing: failure not raised", B, "    if problems or failed:", "    if False:"),
    ("swing: missed dip bought late", S, "dip = slot if new or held else 0.0", "dip = slot"),
    ("swing: buys before sells", S, "return sorted(out, key=lambda x: x[1])", "return out"),
    ("swing: rounds past the gap", S, "else int(gap)", "else math.ceil(gap)"),
    ("cycle: zero equity accepted", B, "if not (equity > 0 and last_equity > 0):   # swing and momentum size",
     "if False:"),
    # --- plumbing
    ("http: no timeout", B, 'kwargs["timeout"] = config.HTTP_TIMEOUT', "pass"),
    ("http: POST retried blind", B, 'allowed_methods=frozenset({"GET"})', 'allowed_methods=frozenset({"GET", "POST"})'),
    ("config: ALPACA_PAPER=false accepted", B, 'not in ("true", "1", "yes"):', 'not in ("true", "1", "yes", "false"):'),
    ("config: a risk setting out of bounds accepted", B, "if not 0 < getattr(config, name) <= most:", "if False:"),
    ("config: a stop distance out of bounds accepted", B, "if not 0 <= config.MOMENTUM_STOP_PCT <= 0.2:", "if False:"),
    ("start: a second copy is not refused", B, "        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)",
     "        pass"),
    ("start: the lock is never taken", B, "    lock = single_instance()\n", "    lock = open(os.devnull)\n"),
    ("loop: a failed alert ends the loop", B, "            except Exception:   # an alert that can't be sent",
     "            except ZeroDivisionError:"),
    ("log: secrets not scrubbed", B, 'text = text.replace(value, "***")', "pass"),
    ("llm: thinking left on", B, '"think": False,', '"think": True,'),
    ("llm: reasoning block read as the answer", B,
     'json.loads(re.sub(r"<think>.*?</think>", "", resp.json()["response"], flags=re.DOTALL))',
     'json.loads(resp.json()["response"])'),
    ("llm: unclear answer accepted", B, 'if not isinstance(answer.get("veto"), bool):', "if False:"),
    ("fills: reconciliation adds nothing", B, "if missing > 1e-9:", "if False:"),
    ("slippage: sign flipped", X, '(1 if side == "buy" else -1) * (value', '(-1 if side == "buy" else 1) * (value'),
    ("slippage: warning off", B, "over = sum(slips) / len(slips) > config.MAX_SLIPPAGE_BPS", "over = False"),
    ("cost: day trading never stands down", B, "    if costly:   # stand down", "    if False:   # stand down"),
    ("cost: stands down on too few orders", B, "if n < config.SLIPPAGE_STOP_ORDERS:", "if n < 2:"),
    ("cost: stands down on noise", B, "if mean - 2 * err <= limit:", "if mean <= limit:"),
    ("cost: old orders outside the window count", B, "day_trading_slippage(since)[-config.SLIPPAGE_STOP_WINDOW:]",
     "day_trading_slippage(since)"),
    ("cost: the off switch is ignored", B, "    if not limit:\n        return None\n    tripped_since",
     "    tripped_since"),
    ("cost: the restart date is ignored", B, "day_trading_slippage(since)[-config.SLIPPAGE_STOP_WINDOW:]",
     "day_trading_slippage()[-config.SLIPPAGE_STOP_WINDOW:]"),
    ("cost: its own exit switches it back on", B, LATCH, "if False:"),
    ("cost: a new date does not lift it", B, LATCH, "if why:"),
    ("cost: the stand-down is not kept", B, '    db.put("stood_down", f"{since}|{why}")\n', ""),
    ("config: a stand-down count that breaks every decision accepted", B,
     "all(isinstance(c, int) for c in counts)", "True"),
    ("config: a stand-down setting out of bounds accepted", B, "and 2 <= counts[0] <= counts[1]):", "and True):"),
    ("config: a restart date that is not a date accepted", B,
     'date.fromisoformat(config.SLIPPAGE_SINCE or "2000-01-01")', "pass"),
    ("config: planned exposure over the cap accepted", B,
     'if config.STRATEGY == "momentum" and config.MOMENTUM_SIZE + swing_weight > config.MAX_GROSS_EXPOSURE:',
     "if False:"),
]


def tests_pass(work: Path) -> bool:
    try:
        return subprocess.run([sys.executable, "-m", "unittest", "-q"], cwd=work, capture_output=True,
                              timeout=120).returncode == 0
    except subprocess.TimeoutExpired:   # a mutant that hangs the tests is noticed too
        return False


def main(only: list[str]) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for f in REPO.glob("*.py"):
            shutil.copy(f, work)
        shutil.copytree(REPO / "fixtures", work / "fixtures")
        for name in (".env.example", ".gitignore"):   # test_dashboard checks these against the code
            shutil.copy(REPO / name, work)
        if not tests_pass(work):
            print("the tests fail before any guard is touched: fix that first")
            return 1
        chosen = [m for m in MUTANTS if not only or any(word in m[0] for word in only)]
        survived = lost = 0
        for label, name, guard, off in chosen:
            path = work / name
            src = path.read_text(encoding="utf-8")
            if src.count(guard) != 1:
                print(f"NOT FOUND  {label} (its line appears {src.count(guard)}x in {name})")
                lost += 1
                continue
            path.write_text(src.replace(guard, off), encoding="utf-8")
            try:
                passed = tests_pass(work)
            finally:
                path.write_text(src, encoding="utf-8")
            survived += passed
            print(f"{'SURVIVED ' if passed else 'caught   '}  {label}", flush=True)
    print(f"\n{len(chosen)} guards switched off: {len(chosen) - survived - lost} caught by the tests, "
          f"{survived} survived, {lost} not found")
    return 1 if survived or lost else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
