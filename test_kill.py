"""Kill-switch tests: daily loss kill, max-drawdown halt, manual HALT file, the entry chokepoint. Alpaca mocked;
trades.db replaced by a dict (or a temp file for the db.py round trip). Offline."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import config
import db
from test_bot import BotTestCase, bot  # sets dummy keys before importing bot
from alpaca.trading.enums import AssetClass

ET = timezone(timedelta(hours=-5))
AT_1100 = datetime(2026, 11, 6, 11, 0, 10, tzinfo=ET)   # a Friday
QQQ = NS(symbol="QQQ", asset_class=AssetClass.US_EQUITY)
SPY = NS(symbol="SPY", asset_class=AssetClass.US_EQUITY)


class KillCase(BotTestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.halt_file = Path(tmp.name) / "HALT"
        patcher = mock.patch.object(config, "HALT_FILE", self.halt_file)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.kv = {"peak_equity": "100000.0"}
        bot.db.get.side_effect = self.kv.get
        bot.db.put.side_effect = lambda k, v: self.kv.__setitem__(k, str(v))
        self.client.get_orders.return_value = []
        self.client.get_all_positions.return_value = []

    def account(self, equity, last_equity=100_000):
        self.client.get_account.return_value = NS(equity=str(equity), last_equity=str(last_equity))

    def clock(self, now=AT_1100, minutes_to_close=300, is_open=True):
        return NS(timestamp=now, next_close=now + timedelta(minutes=minutes_to_close),
                  next_open=now + timedelta(days=3), is_open=is_open)

    def loop(self, **clock):
        """loop_once() with the trading steps mocked out; returns them by name."""
        self.client.get_clock.return_value = self.clock(**clock)
        with mock.patch.multiple(bot, flatten_all_once=mock.DEFAULT, run_trading_cycle=mock.DEFAULT,
                                 maybe_send_daily_summary=mock.DEFAULT, orb_maybe_prepare=mock.DEFAULT) as steps:
            bot.loop_once()
        return steps


class Switch(KillCase):
    def test_no_loss_trades_and_raises_the_high_water_mark(self):
        self.account(101_000)
        self.assertIsNone(bot.kill_switch(AT_1100))
        self.assertEqual(self.kv["peak_equity"], "101000.0")
        self.account(100_500)   # below the mark: the mark stays
        self.assertIsNone(bot.kill_switch(AT_1100))
        self.assertEqual(self.kv["peak_equity"], "101000.0")
        self.assertEqual(self.notes, [])

    def test_first_run_starts_the_mark_at_todays_equity(self):
        self.kv.clear()
        self.account(50_000, last_equity=50_000)
        self.assertIsNone(bot.kill_switch(AT_1100))
        self.assertEqual(self.kv["peak_equity"], "50000.0")

    def test_daily_kill_fires_at_the_limit_and_is_sticky(self):
        self.account(97_100)                       # -2.9%: not yet
        self.assertIsNone(bot.kill_switch(AT_1100))
        self.account(97_000)                       # -3.0%
        self.assertEqual(bot.kill_switch(AT_1100), "day")
        self.assertEqual(self.kv["kill_day"], "2026-11-06")
        self.assertIn("[KILL] Daily loss kill switch", self.notes[-1])
        self.account(99_900)                       # recovered: still off for the day, and no second alert
        self.assertEqual(bot.kill_switch(AT_1100 + timedelta(hours=2)), "day")
        self.assertEqual(len(self.notes), 1)
        bot.state.update(kill=None)                # a restart: the day's kill is read back from trades.db
        self.assertEqual(bot.kill_switch(AT_1100 + timedelta(hours=3)), "day")
        self.assertIsNone(bot.kill_switch(AT_1100 + timedelta(days=3)))   # Monday: armed again

    def test_flash_crash_past_the_drawdown_limit_writes_the_halt_file(self):
        self.account(79_000, last_equity=99_000)   # 21% below the 100k mark between two scans
        self.assertEqual(bot.kill_switch(AT_1100), "halt")
        self.assertEqual(self.client.get_account.call_count, 2)   # read twice, 5 seconds apart, before believing it
        bot.time.sleep.assert_called_once_with(5)
        self.assertIn("21.0% below its high of $100,000.00", self.halt_file.read_text())
        self.account(110_000)                      # halted whatever the account says, without asking Alpaca
        self.client.get_account.reset_mock()
        self.assertEqual(bot.kill_switch(AT_1100), "halt")
        self.client.get_account.assert_not_called()

    def test_one_bad_account_read_does_not_halt(self):
        self.client.get_account.side_effect = [NS(equity="50000", last_equity="100000"),    # a glitch
                                               NS(equity="100000", last_equity="100000")]   # 5 seconds later
        self.assertIsNone(bot.kill_switch(AT_1100))
        self.assertFalse(self.halt_file.exists())
        self.assertNotIn("kill_day", self.kv)
        self.assertEqual(self.notes, [])

    def test_resuming_after_a_halt_measures_the_drawdown_afresh(self):
        self.client.close_all_positions.return_value = []
        for made_by in ("drawdown", "hand"):       # by hand while already deep under water: same rule
            self.kv["peak_equity"] = "100000.0"
            bot.state["halted"] = False
            self.halt_file.write_text(made_by)
            bot.halt_account()
            self.halt_file.unlink()                # a human resumes: no instant re-halt at the same equity
            self.account(79_000, last_equity=79_000)
            self.assertIsNone(bot.kill_switch(AT_1100))
            self.assertEqual(self.kv["peak_equity"], "79000.0")

    def test_a_nonsense_account_read_never_liquidates(self):
        for equity, last in (("0", "100000"), ("-5", "100000"), ("nan", "100000"), ("100000", "0")):
            self.account(equity, last)
            with self.assertRaisesRegex(RuntimeError, "not acting on it"):
                bot.kill_switch(AT_1100)
        self.assertFalse(self.halt_file.exists())
        self.assertNotIn("kill_day", self.kv)
        self.assertEqual(self.kv["peak_equity"], "100000.0")


class Halt(KillCase):
    def setUp(self):
        super().setUp()
        self.client.close_all_positions.return_value = [NS(symbol="SPY", status=200), NS(symbol="QQQ", status=200)]

    def test_liquidates_once_then_only_when_a_position_is_left_without_an_order(self):
        self.halt_file.write_text("equity $79,000.00 is 21.0% below its high")
        bot.halt_account()
        self.client.close_all_positions.assert_called_once_with(cancel_orders=True)
        self.assertIn("[HALT] equity $79,000.00 is 21.0% below its high. Every order cancelled, 2 position(s) closing",
                      self.notes[-1])
        self.client.get_all_positions.return_value = [SPY]
        self.client.get_orders.return_value = [NS(symbol="SPY")]   # its close is working (e.g. waiting for the open)
        bot.halt_account()
        self.client.get_all_positions.return_value = []            # flat
        self.client.get_orders.return_value = []
        bot.halt_account()
        self.assertEqual(self.client.close_all_positions.call_count, 1)
        self.client.get_all_positions.return_value = [SPY]         # still held, nothing working: close again, quietly
        bot.halt_account()
        self.assertEqual(self.client.close_all_positions.call_count, 2)
        self.client.get_all_positions.return_value = [SPY, QQQ]    # SPY has a close working, QQQ was refused
        self.client.get_orders.return_value = [NS(symbol="SPY")]
        bot.halt_account()
        self.assertEqual(self.client.close_all_positions.call_count, 3)
        self.assertEqual(len(self.notes), 1)

    def test_no_stop_is_placed_during_a_halt(self):
        bot.state["kill"] = "halt"   # e.g. the fill thread reacting to an entry that filled as the halt began
        with self.assertRaisesRegex(RuntimeError, "halted: stop for QQQ not placed"):
            bot.place_stop("QQQ", 10, 500.0)
        self.client.submit_order.assert_not_called()

    def test_a_refused_close_raises_and_is_retried(self):
        self.halt_file.write_text("")
        self.client.close_all_positions.return_value = [NS(symbol="SPY", status=403), NS(symbol="QQQ", status=200)]
        with self.assertRaisesRegex(RuntimeError, r"refused to close SPY \(status 403\). STILL HELD"):
            bot.halt_account()
        self.assertIn("HALT file created by hand", self.notes[-1])
        self.client.get_all_positions.return_value = [SPY]
        self.client.close_all_positions.return_value = [NS(symbol="SPY", status=200)]
        bot.halt_account()   # the main loop's retry
        self.assertEqual(self.client.close_all_positions.call_count, 2)

    def test_an_api_timeout_during_liquidation_is_retried_as_a_first_attempt(self):
        self.halt_file.write_text("")
        self.client.close_all_positions.side_effect = TimeoutError("read timed out")
        with self.assertRaises(TimeoutError):
            bot.halt_account()
        self.assertEqual(self.notes, [])
        self.client.close_all_positions.side_effect = None
        bot.halt_account()   # flat or not, with or without orders: the first liquidation has not happened yet
        self.assertEqual(self.client.close_all_positions.call_count, 2)
        self.assertIn("[HALT]", self.notes[-1])


class Loop(KillCase):
    def test_normal_pass_trades(self):
        self.account(100_000)
        steps = self.loop()
        steps["run_trading_cycle"].assert_called_once()
        steps["flatten_all_once"].assert_not_called()
        self.assertIsNone(bot.state["kill"])

    def test_close_out_window_flattens_and_skips_the_cycle(self):
        self.account(100_000)
        steps = self.loop(minutes_to_close=9)
        steps["flatten_all_once"].assert_called_once()
        steps["run_trading_cycle"].assert_not_called()

    def test_manual_halt_file_stops_everything(self):
        self.client.close_all_positions.return_value = []
        self.halt_file.write_text("")
        steps = self.loop()
        self.client.close_all_positions.assert_called_once_with(cancel_orders=True)
        for step in steps.values():
            step.assert_not_called()
        self.assertEqual(bot.state["kill"], "halt")
        self.client.get_account.assert_not_called()
        self.client.submit_order.assert_not_called()

    def test_deleting_the_halt_file_is_announced_and_trading_resumes(self):
        bot.state["halted"] = True
        self.kv["peak_equity"] = "79000.0"
        self.account(79_000, last_equity=79_000)
        steps = self.loop()
        steps["run_trading_cycle"].assert_called_once()
        self.assertFalse(bot.state["halted"])
        self.assertIn("[HALT] lifted", self.notes[-1])

    def test_daily_kill_closes_intraday_now_and_keeps_the_cycle_for_swing_exits(self):
        self.account(96_000)
        self.client.get_all_positions.return_value = [QQQ, SPY]
        with mock.patch.object(bot, "flatten") as flat:
            steps = self.loop()                            # 11:00, not 15:50
        flat.assert_called_once_with("QQQ")                # SPY belongs to swing
        self.assertIn("[KILL] Closed QQQ.", self.notes[-1])
        steps["run_trading_cycle"].assert_called_once()    # swing exits; entries are refused by submit_entry()
        self.assertEqual(bot.state["kill"], "day")

    def test_daily_kill_leaves_the_real_close_out_and_summary_for_the_close(self):
        self.account(96_000)
        self.client.get_clock.return_value = self.clock()
        with mock.patch.object(bot, "flatten") as flat, mock.patch.object(bot, "run_trading_cycle"):
            bot.loop_once()                                # the kill, 11:00: nothing held
            self.assertIsNone(bot.state["flatten_day"])    # so no early daily summary either
            bot.maybe_send_daily_summary(AT_1100 + timedelta(minutes=5))
            self.assertEqual(len(self.notes), 1)           # the kill alert only
            late = NS(symbol="AAPL", asset_class=AssetClass.US_EQUITY)   # an entry that filled as it was cancelled
            self.client.get_all_positions.return_value = [late]
            bot.loop_once()                                # the next loop finds and closes it
            flat.assert_called_with("AAPL")
            self.client.get_clock.return_value = self.clock(AT_1100 + timedelta(hours=4, minutes=51), 9)
            bot.loop_once()                                # 15:51: the real close-out still runs
        self.assertEqual(bot.state["flatten_day"], AT_1100.date())

    def test_a_failed_account_read_keeps_the_last_switch_on(self):
        bot.state["kill"] = "day"
        self.account("0")
        with self.assertRaises(RuntimeError):
            self.loop()
        self.assertEqual(bot.state["kill"], "day")


class Chokepoint(KillCase):
    def test_entries_are_refused_under_either_switch(self):
        req = NS(symbol="QQQ", qty=10)
        for kill in ("day", "halt"):
            bot.state["kill"] = kill
            with self.assertRaisesRegex(RuntimeError, f"kill switch on \\({kill}\\): entry in QQQ refused"):
                bot.submit_entry(req, 500.0)
        self.client.submit_order.assert_not_called()
        bot.state["kill"] = None
        self.account(100_000)
        bot.submit_entry(req, 500.0)
        self.client.submit_order.assert_called_once_with(req)

    def test_gross_exposure_cap_counts_longs_and_shorts(self):
        self.account(100_000)
        self.client.get_all_positions.return_value = [NS(market_value="100000"), NS(market_value="-60000")]
        bot.submit_entry(NS(symbol="QQQ", qty=100), 499.0)            # 160k + 49.9k = 2.099x: inside 2.1x
        self.client.submit_order.assert_called_once()
        with self.assertRaisesRegex(RuntimeError, r"positions \$160,000 \+ this order \$50,100 would exceed 2.1x "
                                                  r"equity \$100,000"):
            bot.submit_entry(NS(symbol="QQQ", qty=100), 501.0)      # 2.101x
        self.assertEqual(self.client.submit_order.call_count, 1)

    def test_a_ten_times_too_large_order_is_refused(self):
        self.account(100_000)   # a sizing bug: 2,000 shares instead of 200
        with self.assertRaisesRegex(RuntimeError, "would exceed"):
            bot.submit_entry(NS(symbol="QQQ", qty=2000), 500.0)
        self.client.submit_order.assert_not_called()

    def test_an_order_that_is_not_an_order_is_refused(self):
        self.account(100_000)
        for qty, price in ((0, 500.0), (-5, 500.0), (float("nan"), 500.0), (None, 500.0),
                           (10, 0.0), (10, float("nan")), (10, float("inf"))):
            with self.assertRaisesRegex(RuntimeError, "is not an order"):
                bot.submit_entry(NS(symbol="QQQ", qty=qty), price)
        self.client.submit_order.assert_not_called()

    def test_the_trading_cycle_refuses_an_account_that_reads_zero(self):
        # swing and momentum size on equity: zero would read as "target nothing" and sell every position
        self.client.get_all_positions.return_value = [SPY]
        for equity, last in (("0", "100000"), (None, "100000"), ("100000", "0")):
            self.client.get_account.return_value = NS(equity=equity, last_equity=last)
            with self.assertRaisesRegex(RuntimeError, "not acting on it"):
                bot.run_trading_cycle(self.clock(), stocks=True)
        self.client.close_position.assert_not_called()
        self.client.submit_order.assert_not_called()

    def test_a_day_without_a_swing_decision_is_said_out_loud_at_the_close_out(self):
        bot.state["swing_day"] = None
        self.addCleanup(bot.state.pop, "swing_day", None)
        bot.flatten_all_once(AT_1100)
        self.assertIn("[SWING] No swing decision was completed today", self.notes[-1])
        self.notes.clear()
        bot.state.update(flatten_day=None, swing_day=AT_1100.date())
        bot.flatten_all_once(AT_1100)
        self.assertEqual(self.notes, [])

    def test_no_entry_when_the_account_cannot_be_read(self):
        self.client.get_account.side_effect = TimeoutError("read timed out")
        with self.assertRaises(TimeoutError):
            bot.submit_entry(NS(symbol="QQQ", qty=10), 500.0)
        self.client.get_account.side_effect = None
        for equity, positions in (("nan", []), (None, []), ("100000", [NS(market_value=None)])):
            self.client.get_account.return_value = NS(equity=equity)  # or a number is missing or nonsense
            self.client.get_all_positions.return_value = positions
            with self.assertRaisesRegex(RuntimeError, "would exceed"):
                bot.submit_entry(NS(symbol="QQQ", qty=10), 500.0)
        self.client.submit_order.assert_not_called()


class Store(unittest.TestCase):
    def test_kv_round_trip_survives_a_reconnect(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(db, "DB_PATH", Path(tmp) / "t.db"):
            db.init()
            self.assertIsNone(db.get("peak_equity"))
            db.put("peak_equity", 100000.5)
            db.put("peak_equity", 101000.0)   # overwrite, not a second row
            db.init()                          # a restart
            self.assertEqual(db.get("peak_equity"), "101000.0")

    def test_filled_by_order_sums_quantity_and_value_since_a_date(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(db, "DB_PATH", Path(tmp) / "t.db"):
            db.init()
            db.log("fills", symbol="QQQ", side="buy", qty=60, price=499.0, order_id="a", ts="2026-11-06T15:00:00+00:00")
            db.log("fills", symbol="QQQ", side="buy", qty=40, price=501.5, order_id="a", ts="2026-11-06T15:00:01+00:00")
            db.log("fills", symbol="SPY", side="buy", qty=1, price=600.0, order_id="old", ts="2026-10-01T15:00:00+00:00")
            self.assertEqual(db.filled_by_order("2026-11-01"), {"a": (100.0, 60 * 499.0 + 40 * 501.5)})

    def test_priced_orders_are_the_momentum_and_swing_orders_with_a_decision_price(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(db, "DB_PATH", Path(tmp) / "t.db"):
            db.init()
            db.log("orders", symbol="QQQ", side="buy", qty=10, limit_price=500.0, order_id="a", ts="1",
                   note="entry: momentum long")
            db.log("orders", symbol="QQQ", side="sell", qty=10, limit_price=501.0, order_id="b", ts="2",
                   note="momentum: exit")
            db.log("orders", symbol="SPY", side="buy", qty=1, limit_price=600.0, order_id="c", ts="3",
                   note="swing: market, target 70.0%")
            db.log("orders", symbol="QQQ", side="close", ts="4", note="close position")          # no id, no price
            db.log("orders", symbol="QQQ", side="sell", qty=10, stop_price=485.0, ts="5",
                   note="momentum protective stop")                                              # not a fill price
            db.log("orders", symbol="AAPL", side="buy", qty=5, limit_price=100.0, order_id="d", ts="6",
                   note="entry: bracket")                                                        # another strategy
            self.assertEqual(db.priced_orders(), [("a", "buy", 500.0, "entry: momentum long"),
                                                  ("b", "sell", 501.0, "momentum: exit"),
                                                  ("c", "buy", 600.0, "swing: market, target 70.0%")])
            self.assertEqual(db.priced_orders("3"), [("c", "buy", 600.0, "swing: market, target 70.0%")])


if __name__ == "__main__":
    unittest.main()
