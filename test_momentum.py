"""Momentum day-trading tests: rules (momentum.py), the backtest replay, and order handling in bot.py (Alpaca mocked).
Offline."""
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np
import pandas as pd

import config
import momentum
import metrics
from backtest import momentum_signals, simulate_momentum
from test_bot import BotTestCase, bot, make_ctx  # sets dummy keys before importing bot
from alpaca.trading.enums import AssetClass, OrderSide, OrderStatus, TimeInForce
from alpaca.common.exceptions import APIError
from alpaca.trading.requests import MarketOrderRequest, StopOrderRequest

NY = "America/New_York"
OPEN = pd.Timestamp("2026-11-06 09:30", tz=NY)   # a Friday; EST, so 14:30 UTC


def minute_bars(closes, open_time=OPEN, start=0, symbol=None, volume=1000.0):
    """Bars starting `start` minutes after the open: bar k opens at the previous close and closes at closes[k]."""
    idx = pd.DatetimeIndex([open_time + pd.Timedelta(minutes=start + i) for i in range(len(closes))]).tz_convert("UTC")
    c = np.asarray(closes, float)
    o = np.r_[c[0], c[:-1]]
    df = pd.DataFrame({"open": o, "high": np.maximum(o, c), "low": np.minimum(o, c), "close": c,
                       "volume": volume, "vwap": (o + c) / 2}, index=idx)
    if symbol:
        df.index = pd.MultiIndex.from_product([[symbol], df.index], names=["symbol", "timestamp"])
    return df


class Rules(unittest.TestCase):
    def test_check_times(self):
        self.assertEqual(momentum.check_minutes(390), list(range(30, 361, 30)))   # 10:00 .. 15:30
        self.assertEqual(momentum.check_minutes(210), list(range(30, 181, 30)))   # half day: 10:00 .. 12:30

    def test_minute_prices_vwap_and_open(self):
        bars = minute_bars([10.0, 11.0, 12.0, 13.0], start=0).drop(index=[OPEN + pd.Timedelta(minutes=2)])
        self.assertEqual(list(momentum.minute_prices(bars, OPEN, 6)[:5]), [10, 11, 11, 13, 13])  # gap carried
        v = momentum.vwap_by_minute(bars, OPEN, 6)
        self.assertAlmostEqual(v[1], (10 * 1000 + 10.5 * 1000) / 2000)
        self.assertEqual(momentum.session_open(bars, OPEN), 10.0)
        late = minute_bars([20.0, 21.0], start=3)
        self.assertTrue(np.isnan(momentum.minute_prices(late, OPEN, 6)[0]))
        self.assertEqual(momentum.session_open(late, OPEN), 20.0)       # no opening minute: its first close

    def test_sigma_is_the_average_move_and_needs_10_sessions(self):
        past = [(100.0, np.full(390, 100.0 + 0.1 * (i + 1))) for i in range(14)]   # moves 0.1% .. 1.4%
        s = momentum.sigma(past)
        self.assertAlmostEqual(s[29], np.mean([0.001 * (i + 1) for i in range(14)]))
        halfdays = [(100.0, np.full(210, 100.5)) for _ in range(5)] + past[:9]
        self.assertTrue(np.isnan(momentum.sigma(halfdays)[300]))        # only 9 sessions have 15:00
        self.assertFalse(np.isnan(momentum.sigma(halfdays)[100]))

    def test_bands_target_and_size(self):
        self.assertEqual(momentum.bands(100.0, 99.0, 0.01), (101.0, 98.01))   # gap up: lower band from the close
        self.assertEqual(momentum.target(102, vwap=101.5, upper=101, lower=98), 1)
        self.assertEqual(momentum.target(101.2, vwap=101.5, upper=101, lower=98), 0)   # above the band, below VWAP
        self.assertEqual(momentum.target(97, vwap=99, upper=101, lower=98), -1)
        self.assertEqual(momentum.target(97.5, vwap=97, upper=101, lower=98), 0)      # below the band, above VWAP
        self.assertEqual(momentum.shares(10_000, 656.10), 15)


class Backtest(unittest.TestCase):
    def test_trend_day(self):
        flat = np.full(390, 100.2)                                     # every past session moved +0.2% from 100
        sessions = [(date(2026, 10, d), 100.0, flat, flat, 390) for d in range(19, 31) if date(2026, 10, d).weekday() < 5]
        rise = 100.2 + 2.0 * np.arange(1, 391) / 390                    # today: a steady climb from yesterday's close
        vw = np.cumsum(rise) / np.arange(1, 391)
        sessions.append((date(2026, 11, 2), 100.2, rise, vw, 390))
        res = simulate_momentum(sessions, cost=0.0, equity=100_000)
        day = res.loc[pd.Timestamp("2026-11-02")]
        # 10:00: 100.35 < upper band 100.2 x 1.002 = 100.40, no trade; 10:30: 100.51 > band and VWAP -> long to 15:50
        n = int(100_000 / 100.2)
        self.assertAlmostEqual(day.ret * 100_000, n * (rise[379] - rise[59]), places=6)
        self.assertEqual(day.entries, 1)
        self.assertTrue((res.ret.iloc[:-1] == 0).all())               # flat days: no trades
        costly = simulate_momentum(sessions, cost="alpaca", equity=100_000).loc[pd.Timestamp("2026-11-02")]
        self.assertAlmostEqual((day.ret - costly.ret) * 100_000, 2 * n * 0.005 + n * rise[379] * 0.278e-4, places=6)


    def test_hard_stop_takes_a_flash_crash_between_two_checks(self):
        flat = np.full(390, 100.2)
        sessions = [(date(2026, 10, d), 100.0, flat, flat, 390) for d in range(19, 31) if date(2026, 10, d).weekday() < 5]
        px = 100.2 + 2.0 * np.arange(1, 391) / 390       # long at 10:30 (minute 59) as in test_trend_day ...
        px[70:80] = 90.0                                  # ... then -10% at 10:41 and back by 10:51
        sessions.append((date(2026, 11, 2), 100.2, px, np.cumsum(px) / np.arange(1, 391), 390))
        n = int(100_000 / 100.2)
        stopped = simulate_momentum(sessions, cost=0.0, equity=100_000).loc[pd.Timestamp("2026-11-02")]
        # out at the first 1-minute close past the stop (90.0, below it: a gap is not filled at the stop price);
        # back in at 11:00, where the price is above the band and VWAP again
        self.assertAlmostEqual(stopped.ret * 100_000, n * (90.0 - px[59]) + n * (px[379] - px[89]), places=6)
        self.assertEqual(stopped.entries, 2)
        with mock.patch.object(config, "MOMENTUM_STOP_PCT", 0):   # no stop: the checks never see the crash
            held = simulate_momentum(sessions, cost=0.0, equity=100_000).loc[pd.Timestamp("2026-11-02")]
        self.assertAlmostEqual(held.ret * 100_000, n * (px[379] - px[59]), places=6)


    def test_the_replay_signals_are_the_decisions_the_simulation_trades_on(self):
        flat = np.full(390, 100.2)
        sessions = [(date(2026, 10, d), 100.0, flat, flat, 390) for d in range(19, 31) if date(2026, 10, d).weekday() < 5]
        rise = 100.2 + 2.0 * np.arange(1, 391) / 390
        sessions.append((date(2026, 11, 2), 100.2, rise, np.cumsum(rise) / np.arange(1, 391), 390))
        today = {at: s for (day, at), s in momentum_signals(sessions).items() if day == date(2026, 11, 2)}
        self.assertEqual(len(today), 12)                               # 10:00, 10:30, ... 15:30
        self.assertEqual((today["10:00"], today["10:30"], today["15:30"]), (0, 1, 1))   # as in test_trend_day

    def test_live_decisions_are_read_per_check_and_compared_with_the_replay(self):
        rows = [("2026-11-09T15:03:12+00:00", "TARGET +15", "momentum 10:03 upper=665.46"),   # late in its window
                ("2026-11-09T15:30:12+00:00", "TARGET -15", "momentum 10:30 upper=666.90"),
                ("2026-11-09T15:31:40+00:00", "TARGET +0", "momentum 10:31 upper=666.90"),    # retried: the last counts
                ("2026-11-10T15:00:11+00:00", "TARGET +0", "momentum 10:00 upper=667.10")]    # not replayed yet
        live = metrics.live_momentum_targets(rows)
        day = date(2026, 11, 9)
        self.assertEqual(live, {(day, "10:00"): 1, (day, "10:30"): 0, (date(2026, 11, 10), "10:00"): 0})
        replay = {(day, "10:00"): 1, (day, "10:30"): -1, (day, "11:00"): 0}
        self.assertEqual(metrics.decision_match(live, replay), (1, 2, [((day, "10:30"), 0, -1)]))


    def test_day_trading_pnl_is_counted_per_session_with_flat_days_as_zero(self):
        fills = [("2026-11-09T15:00:00+00:00", "QQQ", "buy", 10, 100.0, "a"),
                 ("2026-11-09T20:50:00+00:00", "QQQ", "sell", 10, 101.0, "b"),
                 ("2026-11-09T20:45:00+00:00", "SPY", "buy", 3, 700.0, "s"),     # swing: not day trading
                 ("2026-11-10T15:30:00+00:00", "QQQ", "sell", 5, 100.0, "c"),    # a short held overnight ...
                 ("2026-11-11T14:31:00+00:00", "QQQ", "buy", 2, 98.0, "d"),      # ... closed in two fills next day
                 ("2026-11-11T14:32:00+00:00", "QQQ", "buy", 3, 98.0, "d")]
        days = [date(2026, 11, d) for d in (12, 9, 10, 11)]
        self.assertEqual(metrics.daily_pnl(fills, "QQQ", days), [10.0, 0.0, 10.0, 0.0])
        # 11-11 had no decision (the kill switch skips them): its close still counts
        self.assertEqual(metrics.daily_pnl(fills, "QQQ", days[:3]), [10.0, 0.0, 10.0, 0.0])
        self.assertAlmostEqual(metrics.edge_t([1.0, 2.0, 3.0]), 2 / (1 / 3 ** 0.5))
        self.assertIsNone(metrics.edge_t([5.0]))
        self.assertIsNone(metrics.edge_t([0.0, 0.0]))


TODAY = date(2026, 11, 6)
FLAT = APIError("position does not exist", http_error=NS(response=NS(status_code=404)))
AT_1000 =datetime(2026, 11, 6, 15, 0, 10, tzinfo=timezone.utc)     # 10:00:10 ET


class Cycle(BotTestCase):
    def setUp(self):
        super().setUp()
        self.state = {"day": TODAY, "open": OPEN, "length": 390, "sigma": np.full(390, 0.002), "prev": 100.0,
                      "done": set(), "shares": None}
        self.today = minute_bars(np.linspace(100.0, 101.0, 30), symbol="QQQ")   # 9:30 .. 9:59, up 1%
        for target, new in (("momentum_prepare", mock.Mock(side_effect=lambda now: self.state)),
                            ("data_client", mock.Mock(**{"get_stock_bars.side_effect":
                                                         lambda req: NS(df=self.today)}))):
            patcher = mock.patch.object(bot, target, new)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.multiple(config, STRATEGY="momentum", MOMENTUM_SYMBOL="QQQ")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.get_orders.return_value = []
        self.client.submit_order.side_effect = lambda req: NS(id=f"o-{req.side.value}")
        self.client.close_position.return_value = NS(id="close-1")
        self.client.get_order_by_id.return_value = NS(status=OrderStatus.FILLED, filled_qty="100")
        self.client.get_open_position.side_effect = FLAT   # Alpaca's view after the trade; see position()

    def position(self, qty, entry=101.0, price=None):
        self.client.get_open_position.side_effect = None
        self.client.get_open_position.return_value = NS(qty=str(qty), avg_entry_price=str(entry),
                                                        current_price=str(price or entry))

    def stop_requests(self):
        return [c.args[0] for c in self.client.submit_order.call_args_list if isinstance(c.args[0], StopOrderRequest)]

    def test_hard_stop_goes_in_after_a_long_entry(self):
        self.position(100)
        self.cycle()
        entry, stop = (c.args[0] for c in self.client.submit_order.call_args_list)
        self.assertIsInstance(entry, MarketOrderRequest)
        self.client.get_order_by_id.assert_called_with("o-buy")   # waited for the fill: the stop needs the position
        self.assertEqual((stop.symbol, stop.side, stop.qty, stop.stop_price, stop.time_in_force),
                         ("QQQ", OrderSide.SELL, 100, 97.97, TimeInForce.GTC))   # 3% under the 101.00 fill
        self.assertTrue(stop.client_order_id.startswith("mom-stop-"))
        row = next(c.kwargs for c in bot.db.log.call_args_list if c.kwargs.get("note") == "momentum protective stop")
        self.assertEqual((row["order_id"], row["limit_price"]), ("o-sell", 97.97))   # so a stop-out fill is measured
        self.assertIn(30, self.state["done"])

    def test_hard_stop_for_a_short_is_a_buy_above_the_entry(self):
        self.position(-100, entry=99.0)
        self.cycle(AT_1000 + timedelta(minutes=12), held=-100)   # between checks, e.g. after a restart: no stop yet
        stop, = self.stop_requests()
        self.assertEqual((stop.side, stop.qty, stop.stop_price), (OrderSide.BUY, 100, 101.97))

    def test_hard_stop_is_not_duplicated_and_follows_the_quantity(self):
        self.position(100)
        working = NS(symbol="QQQ", id="s1", side=OrderSide.SELL, stop_price="97.97", qty="100")
        self.client.get_orders.return_value = [working]
        self.cycle(AT_1000 + timedelta(minutes=12), held=100)
        self.assertEqual(self.stop_requests(), [])
        working.qty = "60"                                        # the position grew: one stop for all of it
        self.client.get_orders.side_effect = [[working], []]      # found, then gone after its cancel
        self.cycle(AT_1000 + timedelta(minutes=17), held=100)
        self.client.cancel_order_by_id.assert_called_once_with("s1")
        self.assertEqual([r.qty for r in self.stop_requests()], [100])

    def test_price_already_past_the_stop_closes_instead(self):
        self.position(100, entry=101.0, price=97.5)
        with mock.patch.object(bot, "flatten") as flat:
            self.cycle(AT_1000 + timedelta(minutes=12), held=100)
        flat.assert_called_once_with("QQQ")
        self.assertEqual(self.stop_requests(), [])
        self.assertIn("already past the hard stop $97.97", self.notes[-1])

    def test_exit_cancels_the_stop_first_and_a_failed_exit_puts_it_back(self):
        self.state["done"].add(30)
        self.state["shares"] = 100
        self.today = minute_bars(np.r_[np.linspace(100.0, 101.0, 30), np.linspace(101.0, 100.3, 30)], symbol="QQQ")
        working = NS(symbol="QQQ", id="s1", side=OrderSide.SELL, stop_price="97.97", qty="100")
        self.client.get_orders.side_effect = [[working], [], [], []]   # trade's check, after the cancel, then ensure
        self.client.close_position.side_effect = RuntimeError("Alpaca 500")
        self.position(100)                                             # still held: the close failed
        with self.assertRaisesRegex(RuntimeError, "Alpaca 500"):
            self.cycle(AT_1000 + timedelta(minutes=30), held=100)
        names = [c[0] for c in self.client.mock_calls]
        self.assertLess(names.index("cancel_order_by_id"), names.index("close_position"))
        self.assertEqual([r.stop_price for r in self.stop_requests()], [97.97])   # protected again within the pass
        self.assertNotIn(60, self.state["done"])                       # the exit is retried in 60s

    def test_a_retried_check_reuses_its_order_id_so_alpaca_refuses_a_second_entry(self):
        self.client.submit_order.side_effect = TimeoutError("read timed out")   # sent; the reply never came
        with self.assertRaises(TimeoutError):
            self.cycle()
        self.assertNotIn(30, self.state["done"])
        self.client.submit_order.side_effect = lambda req: NS(id=f"o-{req.side.value}")
        self.cycle(AT_1000 + timedelta(minutes=1))                              # the 60s retry, position not seen yet
        first, second = (c.args[0].client_order_id for c in self.client.submit_order.call_args_list)
        self.assertEqual(first, second)
        self.today = minute_bars(np.linspace(100.0, 102.0, 60), symbol="QQQ")
        self.cycle(AT_1000 + timedelta(minutes=30))                             # 10:30 is another decision
        self.assertEqual(self.client.submit_order.call_args.args[0].client_order_id, "mom-20261106-60-buy")

    def test_flip_cancels_the_old_stop_and_protects_the_new_side(self):
        self.state["done"].add(30)
        self.state["shares"] = 100
        self.today = minute_bars(np.r_[np.linspace(100.0, 101.0, 30), np.linspace(101.0, 99.0, 30)], symbol="QQQ")
        working = NS(symbol="QQQ", id="s1", side=OrderSide.SELL, stop_price="97.97", qty="100")
        self.client.get_orders.side_effect = [[working], [], [], []]
        self.position(-100, entry=99.0)                                # Alpaca's view once both orders have filled
        self.cycle(AT_1000 + timedelta(minutes=30), held=100)
        names = [c[0] for c in self.client.mock_calls]
        self.assertLess(names.index("cancel_order_by_id"), names.index("close_position"))
        self.assertLess(names.index("close_position"), names.index("submit_order"))
        stop, = self.stop_requests()
        self.assertEqual((stop.side, stop.qty, stop.stop_price), (OrderSide.BUY, 100, 101.97))

    def test_a_stop_left_behind_with_no_position_is_cancelled(self):
        orphan = NS(symbol="QQQ", id="s1", side=OrderSide.SELL, stop_price="97.97", qty="100")
        self.client.get_orders.side_effect = [[orphan], []]            # e.g. the position was closed by hand
        self.cycle(AT_1000 + timedelta(minutes=12))                    # flat: hit, it would open a short
        self.client.cancel_order_by_id.assert_called_once_with("s1")
        self.client.submit_order.assert_not_called()

    def test_a_stop_on_the_wrong_side_or_at_an_old_price_is_replaced(self):
        for held, entry, old, want in ((-100, 99.0, NS(side=OrderSide.SELL, stop_price="97.97"), 101.97),
                                       (-100, 99.0, NS(side=OrderSide.SELL, stop_price="101.97"), 101.97),   # side only
                                       (100, 102.0, NS(side=OrderSide.SELL, stop_price="97.97"), 98.94)):
            self.client.reset_mock()
            old.symbol, old.id, old.qty = "QQQ", "s1", "100"
            self.client.get_orders.side_effect = [[old], []]
            self.position(held, entry=entry)
            self.cycle(AT_1000 + timedelta(minutes=12), held=held)
            self.client.cancel_order_by_id.assert_called_once_with("s1")
            self.assertEqual([r.stop_price for r in self.stop_requests()], [want])

    def test_a_failed_stop_restore_does_not_hide_the_failed_trade(self):
        self.state["done"].add(30)
        self.state["shares"] = 100
        self.today = minute_bars(np.r_[np.linspace(100.0, 101.0, 30), np.linspace(101.0, 100.3, 30)], symbol="QQQ")
        self.client.close_position.side_effect = RuntimeError("Alpaca 500")
        self.client.get_open_position.side_effect = RuntimeError("Alpaca 503")
        with self.assertRaisesRegex(RuntimeError, "Alpaca 500"):       # the main loop reports the failed exit ...
            self.cycle(AT_1000 + timedelta(minutes=30), held=100)
        self.assertIn("hard stop could not be put back after a failed trade (RuntimeError: Alpaca 503)",
                      self.notes[-1])                                  # ... and the stop problem has its own alert

    def test_stop_off_places_nothing(self):
        self.position(100)
        with mock.patch.object(config, "MOMENTUM_STOP_PCT", 0):
            self.cycle()
        self.assertEqual(self.stop_requests(), [])

    def cycle(self, now=AT_1000, held=0):
        positions = {"QQQ": NS(symbol="QQQ", qty=str(held))} if held else {}
        bot.momentum_cycle(make_ctx(now, positions, last_equity=10_000.0))

    def test_long_entry_once_per_check(self):
        self.cycle()   # 101 > upper band 100.2 and VWAP ~100.5
        req = self.client.submit_order.call_args.args[0]
        self.assertIsInstance(req, MarketOrderRequest)
        self.assertEqual((req.symbol, req.side, req.qty, req.time_in_force), ("QQQ", OrderSide.BUY, 100, TimeInForce.DAY))
        self.assertEqual(req.client_order_id, "mom-20261106-30-buy")   # the 10:00 check: one id per decision
        logged = next(c.kwargs for c in bot.db.log.call_args_list if c.args == ("orders",))
        self.assertEqual(logged["note"], "entry: momentum long")
        self.assertIn("-> long 100 (BUY 100)", self.notes[-1])
        self.cycle(AT_1000 + timedelta(minutes=1), held=100)   # same check again: nothing
        self.cycle(AT_1000 + timedelta(minutes=12), held=100)  # between checks: nothing
        self.assertEqual(self.client.submit_order.call_count, 1)

    def measured(self, slips):
        """trades.db says the day-trading orders filled this many bps worse than the price decided at, oldest first."""
        ids = [f"x{i}" for i in range(len(slips))]
        bot.db.priced_orders.return_value = [(i, "buy", 500.0, "entry: momentum long") for i in ids]
        bot.db.fills.return_value = [("QQQ", "buy", 10, 500.0 * (1 + bps / 1e4), i)
                                     for i, bps in zip(ids, slips, strict=True)]

    def decide(self, **held):
        """The 10:00 decision again, from a clean slate: 101 is above the band and VWAP, so it would go long."""
        self.state["done"].clear()
        self.client.reset_mock()
        self.cycle(**held)

    def test_stands_down_when_measured_slippage_clearly_leaves_no_edge(self):
        for slips in ([3.0] * 39,            # too few orders to say
                      [2.6] * 40,            # enough, and under the 2.7 limit
                      [-7.0, 13.0] * 20):    # +3.0 on average, but +/- 1.6: could as well be luck
            self.measured(slips)
            self.decide()
            self.assertEqual(self.client.submit_order.call_count, 1)
        bot.db.put.assert_not_called()
        self.measured([0.0] * 100 + [3.0] * 100)           # only the latest 100 count
        self.decide()                                      # the same signal, flat: nothing is opened
        self.client.submit_order.assert_not_called()
        self.assertIn("Day trading stands down: its last 100 orders filled +3.0 bps a side worse", self.notes[-1])
        self.assertIn(30, self.state["done"])
        self.today = minute_bars(np.linspace(100.0, 102.0, 60), symbol="QQQ")
        notes = len(self.notes)
        self.cycle(AT_1000 + timedelta(minutes=30), held=100)   # 10:30, still long from before: out by the usual exit
        self.client.close_position.assert_called_once_with("QQQ")
        self.client.submit_order.assert_not_called()
        self.assertEqual(len(self.notes), notes + 1)       # the exit is reported; the stand-down only once a session
        self.assertIn("standing down", self.notes[-1])

    def test_a_stand_down_lasts_until_the_owner_moves_the_date(self):
        self.measured([3.0] * 40)
        self.decide()
        self.client.submit_order.assert_not_called()
        (name, tripped), = (c.args for c in bot.db.put.call_args_list)
        self.assertEqual((name, tripped.split("|")[0]), ("stood_down", ""))   # kept in trades.db, under this date
        bot.db.get.return_value = tripped
        self.measured([0.0] * 40)                          # its own exit and a few lucky fills pull the average down
        self.decide()                                      # ... a restart, too: still standing down
        self.client.submit_order.assert_not_called()
        with mock.patch.object(config, "SLIPPAGE_SINCE", "2026-12-01"):
            self.decide()                                  # the owner starts a fresh measurement: trading again
            bot.db.priced_orders.assert_called_with("2026-12-01")   # on orders from that day only
            bot.db.fills.assert_called_with("2026-12-01")
        self.assertEqual(self.client.submit_order.call_count, 1)

    def test_standing_down_can_be_switched_off(self):
        self.measured([3.0] * 40)
        bot.db.get.return_value = "|tripped earlier"
        with mock.patch.object(config, "SLIPPAGE_STOP_BPS", 0):
            self.decide()
        self.assertEqual(self.client.submit_order.call_count, 1)

    def test_daily_kill_switch_stops_the_decisions(self):
        bot.state["kill"] = "day"
        self.cycle()   # would go long
        self.client.submit_order.assert_not_called()
        bot.data_client.get_stock_bars.assert_not_called()

    def test_exit_when_price_falls_back_under_vwap(self):
        self.state["done"].add(30)
        self.state["shares"] = 100
        self.today = minute_bars(np.r_[np.linspace(100.0, 101.0, 30), np.linspace(101.0, 100.3, 30)], symbol="QQQ")
        self.cycle(AT_1000 + timedelta(minutes=30), held=100)  # 10:30: 100.3 above the band but under VWAP ~100.6
        self.client.close_position.assert_called_once_with("QQQ")
        self.client.submit_order.assert_not_called()
        self.assertIn("-> flat (SELL 100 to close)", self.notes[-1])

    def test_flip_closes_first_then_shorts(self):
        self.state["done"].add(30)
        self.state["shares"] = 100
        self.today = minute_bars(np.r_[np.linspace(100.0, 101.0, 30), np.linspace(101.0, 99.0, 30)], symbol="QQQ")
        self.cycle(AT_1000 + timedelta(minutes=30), held=100)  # 99.0 under the lower band 99.8 and VWAP
        self.client.close_position.assert_called_once_with("QQQ")
        self.client.get_order_by_id.assert_any_call("close-1")   # waited for the close to fill
        req = self.client.submit_order.call_args.args[0]
        self.assertEqual((req.side, req.qty), (OrderSide.SELL, 100))
        self.assertIn("-> short 100 (SELL 100 to close, SELL 100)", self.notes[-1])

    def test_stale_bars_raise_and_the_check_stays_due(self):
        self.today = minute_bars(np.linspace(100.0, 101.0, 21), symbol="QQQ")   # last bar ended 9:51
        with self.assertRaisesRegex(RuntimeError, "too old to decide on"):
            self.cycle()
        self.assertNotIn(30, self.state["done"])
        self.client.submit_order.assert_not_called()

    def test_open_order_blocks_a_new_one(self):
        self.client.get_orders.return_value = [NS(symbol="QQQ", id="pending")]
        with self.assertRaisesRegex(RuntimeError, "still open; not adding another"):
            self.cycle()
        self.assertNotIn(30, self.state["done"])
        self.client.cancel_order_by_id.assert_not_called()   # an entry on its way is not a stop to clear away

    def test_bars_that_start_late_raise(self):
        self.today = minute_bars(np.linspace(100.5, 101.0, 20), start=10, symbol="QQQ")   # no bars for 9:30-9:40
        with self.assertRaisesRegex(RuntimeError, "no QQQ bars from today's open yet"):
            self.cycle()                                       # the open and VWAP would both be wrong
        self.assertNotIn(30, self.state["done"])
        self.client.submit_order.assert_not_called()

    def test_a_partly_filled_close_does_not_open_the_other_side(self):
        self.state["done"].add(30)
        self.state["shares"] = 100
        self.today = minute_bars(np.r_[np.linspace(100.0, 101.0, 30), np.linspace(101.0, 99.0, 30)], symbol="QQQ")
        self.client.get_order_by_id.return_value = NS(status=OrderStatus.CANCELED, filled_qty="60")
        self.position(40)                                              # what the partial close left
        with self.assertRaisesRegex(RuntimeError, "closing QQQ filled 60 of 100"):
            self.cycle(AT_1000 + timedelta(minutes=30), held=100)      # a flip: 99.0 is under the lower band and VWAP
        requests = [c.args[0] for c in self.client.submit_order.call_args_list]
        self.assertEqual([(type(r), r.side, r.qty) for r in requests],
                         [(StopOrderRequest, OrderSide.SELL, 40)])     # the rest is protected; no short on top of it
        self.assertNotIn(60, self.state["done"])                       # retried in 60s

    def test_a_retry_refused_as_a_duplicate_carries_on_with_the_first_order(self):
        self.client.submit_order.side_effect = TimeoutError("read timed out")   # sent; the reply never came
        with self.assertRaises(TimeoutError):
            self.cycle()
        duplicate = APIError('{"message": "client_order_id must be unique"}',
                             http_error=NS(response=NS(status_code=422)))

        def submit(req):
            if isinstance(req, MarketOrderRequest):
                raise duplicate
            return NS(id="o-stop")
        self.client.submit_order.side_effect = submit
        self.client.get_order_by_client_id.return_value = NS(id="first", symbol="QQQ", side=OrderSide.BUY, qty="100",
                                                             status=OrderStatus.FILLED, filled_qty="100")
        self.position(100)                                             # the first order did fill
        self.cycle(AT_1000 + timedelta(minutes=1))                     # the 60s retry, before the position shows
        self.client.get_order_by_client_id.assert_called_once_with("mom-20261106-30-buy")
        self.client.get_order_by_id.assert_called_with("first")        # waited on the order that exists
        self.assertEqual([(r.side, r.qty) for r in self.stop_requests()], [(OrderSide.SELL, 100)])
        self.assertIn(30, self.state["done"])

    def test_leftover_position_is_closed_before_the_first_check(self):
        with mock.patch.object(bot, "flatten") as flat:
            self.cycle(AT_1000 - timedelta(minutes=20), held=15)   # 9:40 with 15 shares from an earlier session
        flat.assert_called_once_with("QQQ")
        self.assertIn("left open from an earlier session", self.notes[-1])

    def test_off_unless_selected(self):
        with mock.patch.object(config, "STRATEGY", "none"):
            self.cycle()
        bot.momentum_prepare.assert_not_called()


class Prepare(BotTestCase):
    def setUp(self):
        super().setUp()
        bot._mom.clear()
        days = list(pd.bdate_range(end="2026-11-05", periods=14).date) + [TODAY]
        self.client.get_calendar.return_value = [NS(date=d, open=datetime(d.year, d.month, d.day, 9, 30),
                                                    close=datetime(d.year, d.month, d.day, 16, 0)) for d in days]
        frames = [minute_bars(np.full(390, 100.3), open_time=pd.Timestamp(d).tz_localize(NY) + pd.Timedelta("9h30min"),
                              symbol="QQQ") for d in days[:-1]]
        for f in frames:      # each session opens at 100, then trades at 100.3: a 0.3% move every minute
            f.iloc[0, f.columns.get_loc("open")] = 100.0
        self.bars = pd.concat(frames)
        patcher = mock.patch.object(bot, "data_client", mock.Mock(**{"get_stock_bars.side_effect":
                                                                     lambda req: NS(df=self.bars)}))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_noise_area_from_the_last_14_sessions(self):
        st = bot.momentum_prepare(AT_1000)
        self.assertAlmostEqual(st["sigma"][29], 0.003)
        self.assertEqual((st["prev"], st["length"], st["open"]), (100.3, 390, OPEN))
        req = bot.data_client.get_stock_bars.call_args.args[0]
        self.assertEqual(req.feed, bot.DataFeed.SIP)
        bot.momentum_prepare(AT_1000 + timedelta(minutes=30))   # cached for the day
        self.assertEqual(bot.data_client.get_stock_bars.call_count, 1)

    def test_patchy_history_raises(self):
        self.bars = self.bars.iloc[::2]
        with self.assertRaisesRegex(RuntimeError, "1-minute bars missing"):
            bot.momentum_prepare(AT_1000)

    def test_a_day_that_is_not_a_session_raises(self):
        self.client.get_calendar.return_value = self.client.get_calendar.return_value[:-1]   # a holiday
        with self.assertRaisesRegex(RuntimeError, "2026-11-06 is not a session"):
            bot.momentum_prepare(AT_1000)


class Wiring(BotTestCase):
    def test_defaults_pass_and_a_shared_symbol_is_refused(self):
        bot.check_config()   # momentum on QQQ, swing dips in SPY/IWM/DIA
        self.assertNotIn("QQQ", bot.swing_symbols())
        self.assertIn("day trading QQQ (intraday momentum, 1x", bot.startup_banner())
        with mock.patch.object(config, "SWING_DIP_SYMBOLS", ("SPY", "QQQ")), self.assertRaises(SystemExit):
            bot.check_config()

    def test_a_risk_setting_that_would_switch_a_protection_off_refuses_to_start(self):
        nan = float("nan")
        for name, bad in (("KILL_DAILY_LOSS_PCT", 3), ("KILL_DAILY_LOSS_PCT", 0), ("KILL_DRAWDOWN_PCT", 20),
                          ("KILL_DRAWDOWN_PCT", nan), ("MAX_GROSS_EXPOSURE", 0), ("MAX_GROSS_EXPOSURE", 21),
                          ("MOMENTUM_SIZE", -1), ("MOMENTUM_SIZE", 10), ("MOMENTUM_STOP_PCT", 3),
                          ("MOMENTUM_STOP_PCT", -0.03), ("MOMENTUM_STOP_PCT", nan),    # "3" meant as 3%, and the like
                          ("SLIPPAGE_STOP_BPS", -1), ("SLIPPAGE_STOP_BPS", nan), ("SLIPPAGE_STOP_ORDERS", 0),
                          ("SLIPPAGE_STOP_ORDERS", 40.0),      # used as a slice: a float would raise at every decision
                          ("SLIPPAGE_STOP_ORDERS", 101),       # more than the window holds: it could never trip
                          ("SLIPPAGE_SINCE", "12/01/2026"),    # compared as text with ISO timestamps
                          ("MOMENTUM_SIZE", 1.5)):             # + swing 1.0 is over the 2.1 cap: no entry would pass
            with mock.patch.object(config, name, bad), self.assertRaisesRegex(SystemExit, f"config.{name}"):
                bot.check_config()
        # the audit's stage-1 settings, and the hard stop switched off on purpose, are fine
        with mock.patch.multiple(config, MOMENTUM_STOP_PCT=0, MOMENTUM_SIZE=0.5, KILL_DRAWDOWN_PCT=0.10,
                                 SLIPPAGE_STOP_BPS=1.5, SLIPPAGE_SINCE="2026-12-01"):
            bot.check_config()

    def test_asking_for_live_trading_in_env_refuses_to_start(self):
        for value in ("false", "0", "live", ""):   # the code is paper-only: the setting must not pretend otherwise
            with mock.patch.dict("os.environ", {"ALPACA_PAPER": value}), self.assertRaisesRegex(SystemExit, "paper"):
                bot.check_config()
        for value in ("true", "True", "1"):
            with mock.patch.dict("os.environ", {"ALPACA_PAPER": value}):
                bot.check_config()
        for url in ("https://api.alpaca.markets", "https://example.com"):   # what the dashboard's Live mode writes
            with mock.patch.dict("os.environ", {"ALPACA_PAPER": "true", "ALPACA_BASE_URL": url}), \
                    self.assertRaisesRegex(SystemExit, "only trades the paper account"):
                bot.check_config()
        for url in ("https://paper-api.alpaca.markets", "https://paper-api.alpaca.markets/", ""):
            with mock.patch.dict("os.environ", {"ALPACA_PAPER": "true", "ALPACA_BASE_URL": url}):
                bot.check_config()

    def market_open(self):
        self.client.get_account.return_value = NS(equity="10000", last_equity="10000")
        self.client.get_all_positions.return_value = []
        self.client.get_orders.return_value = []
        return NS(timestamp=AT_1000, next_close=AT_1000 + timedelta(hours=6), next_open=AT_1000 + timedelta(days=3),
                  is_open=True)

    def test_one_failing_step_does_not_stop_the_other(self):
        clock = self.market_open()
        with mock.patch.object(bot, "momentum_cycle", side_effect=RuntimeError("momentum: stale")), \
                mock.patch.object(bot, "swing_cycle") as sw, self.assertRaisesRegex(RuntimeError, "stale"):
            bot.run_trading_cycle(clock, stocks=True)
        sw.assert_called_once()

    def test_both_failing_report_both(self):
        # the main loop alerts once per distinct message: a day-long momentum error must not hide a swing failure
        clock = self.market_open()
        with mock.patch.object(bot, "momentum_cycle", side_effect=RuntimeError("momentum: stale")), \
                mock.patch.object(bot, "swing_cycle", side_effect=RuntimeError("swing: SPY: no fresh price")), \
                self.assertRaisesRegex(RuntimeError, "momentum: stale; RuntimeError: swing: SPY: no fresh price"):
            bot.run_trading_cycle(clock, stocks=True)

    def test_close_out_flattens_the_momentum_position_and_keeps_swing(self):
        self.client.get_orders.return_value = []
        self.client.get_all_positions.return_value = [NS(symbol="QQQ", asset_class=AssetClass.US_EQUITY),
                                                      NS(symbol="SPY", asset_class=AssetClass.US_EQUITY)]
        with mock.patch.object(bot, "flatten") as flat:
            bot.flatten_all_once(AT_1000 + timedelta(hours=5, minutes=50))
        flat.assert_called_once_with("QQQ")

    def test_close_out_leaves_a_held_shorts_stop_to_flatten_and_cancels_orphans(self):
        def order(i, symbol, side, cid, stop="510"):
            return NS(id=i, symbol=symbol, side=side, client_order_id=cid, stop_price=stop,
                      asset_class=AssetClass.US_EQUITY)
        self.client.get_all_positions.return_value = [NS(symbol="QQQ", asset_class=AssetClass.US_EQUITY)]
        self.client.get_orders.return_value = [
            order("guard", "QQQ", OrderSide.BUY, "mom-stop-1"),             # the held short's hard stop: stays
            order("stuck", "QQQ", OrderSide.BUY, "mom-20261106-ab", None),  # an entry that never filled: goes
            order("swing", "SPY", OrderSide.SELL, "swg-1", None)]           # swing's own order: not touched
        with mock.patch.object(bot, "flatten") as flat:
            self.assertEqual(bot.close_intraday(), ["QQQ"])
        flat.assert_called_once_with("QQQ")                                 # cancels "guard" itself, then closes
        self.client.cancel_order_by_id.assert_called_once_with("stuck")
        self.client.reset_mock()
        self.client.get_all_positions.return_value = []                     # flat: the same stop is now an orphan
        self.client.get_orders.return_value = [order("guard", "QQQ", OrderSide.SELL, "mom-stop-1")]
        self.assertEqual(bot.close_intraday(), [])
        self.client.cancel_order_by_id.assert_called_once_with("guard")


class AllModeCosts(unittest.TestCase):
    def test_cost_flag_reaches_both_parts(self):
        import backtest
        days = pd.bdate_range("2026-01-05", periods=30)
        curve = pd.DataFrame({"equity": np.linspace(100_000, 101_000, 30), "exposure": 0.7}, index=days)
        closes = pd.DataFrame({"SPY": np.linspace(600, 610, 30)}, index=days)
        mom = pd.DataFrame({"equity": 1.0, "ret": 0.001, "entries": 1}, index=days)
        with mock.patch.object(backtest, "swing_curve", return_value=(curve, [], closes)) as sc, \
                mock.patch.object(backtest, "load_minute_sessions", return_value=[]), \
                mock.patch.object(backtest, "simulate_momentum", return_value=mom) as sm, \
                mock.patch("builtins.print"):
            backtest.all_main(None, "k", "s", NS(start="2026-01-01", cost_bps=1.0))
            backtest.all_main(None, "k", "s", NS(start="2026-01-01", cost_bps=None))
        self.assertEqual([c.args[2] for c in sc.call_args_list], [1e-4, 2e-4])        # swing: bps -> fraction
        self.assertEqual([c.args[1] for c in sm.call_args_list], [1.0, "alpaca"])     # momentum: bps or its default


if __name__ == "__main__":
    unittest.main()
