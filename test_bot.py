"""Order-handling tests with Alpaca mocked out. Nothing here touches the network or trades.db."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import pandas as pd

os.environ.setdefault("ALPACA_API_KEY", "test")
os.environ.setdefault("ALPACA_SECRET_KEY", "test")
import bot  # noqa: E402
from alpaca.trading.enums import AssetClass, OrderSide, OrderStatus, OrderType  # noqa: E402
from alpaca.trading.requests import StopLimitOrderRequest  # noqa: E402
from alpaca.common.exceptions import APIError  # noqa: E402
from backtest import equity_curve  # noqa: E402


class BotTestCase(unittest.TestCase):
    def setUp(self):
        self.client = mock.Mock()
        self.notes = []
        for target, new in (("trading_client", self.client), ("db", mock.Mock()),
                            ("notify", self.notes.append), ("time", mock.Mock()), ("single_instance", mock.Mock()),
                            ("earnings_calendar", mock.Mock(return_value={}))):
            patcher = mock.patch.object(bot, target, new)
            patcher.start()
            self.addCleanup(patcher.stop)
        bot.time.monotonic.return_value = 0.0
        bot.state.update(kill=None, halted=False, last_error=None, last_error_at=0.0, flatten_day=None, flatten_time=None, summary_day=None, news_down=False,
                         scan_day=None, scanned=[], symbol_errors={})
        self.client.get_account.return_value = NS(equity="100000", last_equity="100000")
        self.client.get_all_positions.return_value = []
        bot.db.priced_orders.return_value = []
        bot.db.fills.return_value = []
        bot.db.get.return_value = None
        bot.db.last_activity.return_value = None
        bot.db.entry_risk.return_value = None
        bot.db.risk_today.return_value = (0.0, 0)


def make_ctx(now, positions=None, pending=(), minutes_to_close=300, **kw):
    ctx = {"now": now, "equity": 100_000.0, "last_equity": 100_000.0, "loss_hit": False,
           "minutes_to_close": minutes_to_close, "next_session": None, "risk_today": 0.0, "entries_today": 0,
           "positions": positions or {}, "pending_symbols": set(pending), "exposure": 0.0}
    ctx.update(kw)
    return ctx


ET = timezone(timedelta(hours=-5))
CLOSE_OUT = datetime(2026, 11, 6, 15, 50, tzinfo=ET)


AAPL_POS = NS(symbol="AAPL", asset_class=AssetClass.US_EQUITY, qty="5", avg_entry_price="100")
BTC_POS = NS(symbol="BTCUSD", asset_class=AssetClass.CRYPTO, qty="0.01", qty_available="0.01",
             avg_entry_price="70000", unrealized_pl="12.5")


class EndOfDay(BotTestCase):
    def test_failed_flatten_is_retried_and_btc_is_kept(self):
        self.client.get_orders.return_value = []
        self.client.get_all_positions.return_value = [AAPL_POS, BTC_POS]
        with mock.patch.object(bot, "flatten", side_effect=RuntimeError("rejected")) as flat:
            with self.assertRaises(RuntimeError):
                bot.flatten_all_once(CLOSE_OUT)
        self.assertIsNone(bot.state["flatten_day"])
        flat.assert_called_once_with("AAPL")  # BTC never touched

        with mock.patch.object(bot, "flatten") as flat:
            bot.flatten_all_once(CLOSE_OUT)
            bot.flatten_all_once(CLOSE_OUT)  # second call is a no-op
        flat.assert_called_once_with("AAPL")
        self.assertEqual(bot.state["flatten_day"], date(2026, 11, 6))


class DailySummary(BotTestCase):
    def test_waits_for_close_out_fills_then_sends_once(self):
        bot.maybe_send_daily_summary(CLOSE_OUT)  # no close-out yet
        self.assertEqual(self.notes, [])

        bot.state.update(flatten_day=CLOSE_OUT.date(), flatten_time=CLOSE_OUT)
        bot.maybe_send_daily_summary(CLOSE_OUT + timedelta(minutes=1))  # too soon
        self.assertEqual(self.notes, [])

        self.client.get_account.return_value = NS(equity="100150", last_equity="100000")
        self.client.get_all_positions.return_value = [BTC_POS]
        bot.db.fills.return_value = [("AAPL", "buy", 10, 100, "a"), ("AAPL", "sell", 10, 115, "b"),
                                     ("MSFT", "buy", 5, 200, "c"), ("MSFT", "sell", 5, 190, "d")]
        bot.db.count_since.side_effect = lambda table, *_: {"orders": 2, "decisions": 1}[table]
        with mock.patch.object(bot, "llm_in_use", return_value=True):   # the Qwen line only shows when it's used
            bot.maybe_send_daily_summary(CLOSE_OUT + timedelta(minutes=2))
            bot.maybe_send_daily_summary(CLOSE_OUT + timedelta(minutes=3))  # already sent

        self.assertEqual(len(self.notes), 1)
        msg = self.notes[0]
        for expected in ("Day P&L: $+150.00 (+0.15%)", "Entries: 2 | Closed trades: 2 | Wins: 1 (50%)",
                         "Best: $+150.00 | Worst: $-50.00", "Qwen vetoes: 1",
                         "Holding 0.01 BTCUSD overnight (P&L $+12.50)"):
            self.assertIn(expected, msg)
        since = bot.db.fills.call_args_list[0].args[0]
        self.assertTrue(since.startswith("2026-11-06T05:00:00"))  # ET midnight in UTC
        self.assertNotIn("slippage", msg)                         # no day-trading orders logged: no line

    def summary_with(self, fill_prices):
        """The summary when the last day-trading buys were decided at $500.00 and filled at fill_prices."""
        bot.state.update(flatten_day=CLOSE_OUT.date(), flatten_time=CLOSE_OUT)
        ids = [f"o{i}" for i in range(len(fill_prices))]
        bot.db.priced_orders.return_value = [(i, "buy", 500.0, "entry: momentum long") for i in ids]
        bot.db.fills.return_value = [("QQQ", "buy", 10, p, i) for i, p in zip(ids, fill_prices, strict=True)]
        bot.db.count_since.return_value = 0
        bot.maybe_send_daily_summary(CLOSE_OUT + timedelta(minutes=2))
        return self.notes[-1]

    def test_reports_day_trading_slippage_over_the_last_20_orders(self):
        msg = self.summary_with([510.0] * 5 + [500.05] * 20)      # the 5 old, bad fills are outside the window
        self.assertIn("Day-trading slippage: +1.0 bps a side on average over 20 orders (worst +1.0)", msg)
        self.assertNotIn("ABOVE", msg)

    def test_warns_when_slippage_eats_the_edge(self):
        msg = self.summary_with([500.10] * 20)                    # 2 bps a side
        self.assertIn("+2.0 bps a side", msg)
        self.assertIn("[!] ABOVE 1.5 bps", msg)


class OllamaAlert(BotTestCase):
    def test_alerts_once_when_down_and_once_on_recovery(self):
        with mock.patch.object(bot.requests, "get", side_effect=ConnectionError("refused")):
            bot.check_ollama()
            bot.check_ollama()
        self.assertEqual(len(self.notes), 1)
        self.assertIn("Is Ollama running?", self.notes[0])

        tags = mock.Mock(json=lambda: {"models": [{"name": bot.config.OLLAMA_MODEL}]})
        with mock.patch.object(bot.requests, "get", return_value=tags):
            bot.check_ollama()
            bot.check_ollama()
        self.assertEqual(len(self.notes), 2)
        self.assertIn("working again", self.notes[1])

    def test_missing_model_counts_as_down(self):
        tags = mock.Mock(json=lambda: {"models": [{"name": "llama3:8b"}]})
        with mock.patch.object(bot.requests, "get", return_value=tags):
            bot.check_ollama()
        self.assertIn("not pulled", self.notes[0])


class NewsVeto(BotTestCase):
    NOW = datetime(2026, 11, 6, 15, 0, tzinfo=timezone.utc)

    def ask(self, response):
        """llm_news_veto with one headline and Ollama answering `response`: (result, the request sent)."""
        article = NS(created_at=self.NOW, headline="Apple cuts guidance")
        reply = mock.Mock(json=lambda: {"response": response})
        with mock.patch.object(bot, "news_client") as news, \
                mock.patch.object(bot.requests, "post", return_value=reply) as post:
            news.get_news.return_value.data = {"news": [article]}
            return bot.llm_news_veto("AAPL", self.NOW), post.call_args

    def test_asks_the_configured_model_without_thinking_and_keeps_it_loaded(self):
        result, call = self.ask('{"veto": true, "reason": "guidance cut"}')
        self.assertEqual(result, (True, "guidance cut"))
        self.assertEqual(call.args[0], f"{bot.config.OLLAMA_HOST}/api/generate")
        sent = call.kwargs["json"]
        self.assertEqual(sent["model"], bot.config.OLLAMA_MODEL)
        self.assertIs(sent["think"], False)
        self.assertEqual(sent["keep_alive"], "15m")
        self.assertEqual((sent["format"], sent["stream"]), ("json", False))
        self.assertIn("Apple cuts guidance", sent["prompt"])

    def test_a_reasoning_block_is_cut_out_before_the_answer_is_read(self):
        result, _ = self.ask('<think>\nheadlines look {"veto": true}\n</think>\n{"veto": false, "reason": "ordinary"}')
        self.assertEqual(result, (False, "ordinary"))

    def test_an_answer_that_is_not_a_clear_yes_or_no_raises(self):   # the caller skips the BUY on any exception
        for bad in ('{"veto": "no"}', '{"reason": "fine"}', "<think>never closed", "not json", "[]"):
            with self.subTest(bad), self.assertRaises((ValueError, AttributeError)):
                self.ask(bad)

    def test_the_model_comes_from_QWEN_MODEL_in_the_environment(self):
        import importlib
        self.addCleanup(importlib.reload, bot.config)   # back to the real setting after the patch below is gone
        with mock.patch.dict(os.environ, {"QWEN_MODEL": "some-model:1b"}):
            self.assertEqual(importlib.reload(bot.config).OLLAMA_MODEL, "some-model:1b")
        with mock.patch.dict(os.environ):
            os.environ.pop("QWEN_MODEL", None)
            with mock.patch("dotenv.load_dotenv"):   # the default, whatever the local .env says
                self.assertEqual(importlib.reload(bot.config).OLLAMA_MODEL, "qwen3.5:4b")


class Flatten(BotTestCase):
    def setUp(self):
        super().setUp()
        stop_leg = NS(id="leg1", symbol="AAPL", side=OrderSide.SELL, type=OrderType.STOP, stop_price="98.5")
        self.client.get_orders.side_effect = [[stop_leg], []]  # before cancel, after cancel
        self.client.close_position.side_effect = RuntimeError("rejected")
        self.client.get_open_position.return_value = NS(qty="7")

    def test_failed_close_restores_stop(self):
        with self.assertRaises(RuntimeError):
            bot.flatten("AAPL")
        order = self.client.submit_order.call_args.args[0]
        self.assertEqual((order.symbol, order.qty, order.stop_price), ("AAPL", 7, 98.5))
        self.assertIn("Re-placed stop at $98.50", self.notes[-1])

    def test_failed_restore_says_unprotected(self):
        self.client.submit_order.side_effect = RuntimeError("also rejected")
        with self.assertRaises(RuntimeError):
            bot.flatten("AAPL")
        self.assertIn("UNPROTECTED", self.notes[-1])

    def test_a_slow_cancel_is_waited_out_before_the_close(self):   # 2026-11-23 open: the stop held the shares >5s
        stop_leg, = next(self.client.get_orders.side_effect)
        polls = iter([[stop_leg]] * 21 + [[]])   # before the cancel, still open for 10s, then released
        seen = []

        def orders(_req):
            seen.append(next(polls))
            return seen[-1]

        def close(_symbol):   # what Alpaca does while the stop still reserves the shares
            if seen[-1]:
                raise RuntimeError('insufficient qty available for order {"held_for_orders":"7"}')
            return NS(id="c-1")

        self.client.get_orders.side_effect = orders
        self.client.close_position.side_effect = close
        bot.flatten("AAPL")
        self.client.close_position.assert_called_once_with("AAPL")
        self.client.submit_order.assert_not_called()   # no stop put back: the close went through
        self.assertFalse(any("UNPROTECTED" in n for n in self.notes))

    def test_already_closed_is_not_an_alarm(self):
        not_found = APIError("position not found", http_error=NS(response=NS(status_code=404)))
        self.client.get_open_position.side_effect = not_found
        bot.flatten("AAPL")  # no exception
        self.client.submit_order.assert_not_called()
        self.assertFalse(any("UNPROTECTED" in n for n in self.notes))

    def test_network_error_on_check_still_alerts(self):
        self.client.get_open_position.side_effect = ConnectionError("timeout")
        with self.assertRaises(RuntimeError):
            bot.flatten("AAPL")
        self.assertIn("UNPROTECTED", self.notes[-1])

    def test_a_close_is_logged_with_its_side_price_and_order_id(self):
        self.client.close_position.side_effect = None
        self.client.close_position.return_value = NS(id="c-1")
        self.client.get_open_position.return_value = NS(qty="-7", current_price="101.5")   # a short: closed by a buy
        bot.flatten("AAPL")
        row = bot.db.log.call_args.kwargs   # what the slippage figure needs to count this fill
        self.assertEqual((row["side"], row["limit_price"], row["order_id"], row["note"]),
                         ("buy", 101.5, "c-1", "close position"))
        self.client.get_orders.side_effect = None
        self.client.get_orders.return_value = []
        with mock.patch.multiple(bot.config, STRATEGY="momentum", MOMENTUM_SYMBOL="AAPL"):
            bot.flatten("AAPL")
        self.assertEqual(bot.db.log.call_args.kwargs["note"], "close position (momentum)")

    def test_a_close_goes_ahead_when_the_price_cannot_be_read(self):
        self.client.close_position.side_effect = None
        self.client.close_position.return_value = NS(id="c-1")
        self.client.get_open_position.side_effect = ConnectionError("timeout")
        bot.flatten("AAPL")
        self.client.close_position.assert_called_once_with("AAPL")
        row = bot.db.log.call_args.kwargs
        self.assertEqual((row["side"], row["limit_price"]), ("close", None))


class StopDuringSession(BotTestCase):
    def setUp(self):
        super().setUp()
        self.client.get_orders.return_value = []
        self.qqq = NS(symbol="QQQ", qty="-15", asset_class=AssetClass.US_EQUITY)   # the day trade
        self.spy = NS(symbol="SPY", qty="9", asset_class=AssetClass.US_EQUITY)     # swing's: held overnight on purpose

    def stop(self, is_open, flatten=None):
        self.client.get_clock.return_value = NS(is_open=is_open)
        with mock.patch.object(bot, "flatten", side_effect=flatten) as flat:
            bot.close_day_trades_at_stop()
            bot.warn_left_open()
        return flat

    def test_a_stop_in_the_session_closes_the_day_trade_and_keeps_swing(self):   # 2026-11-20: held over a weekend
        self.client.get_all_positions.side_effect = [[self.qqq, self.spy]] * 2 + [[self.spy]] * 2
        self.stop(is_open=True).assert_called_once_with("QQQ")
        self.assertEqual(self.notes, ["[EXIT] Stopping during the session: closed QQQ."])   # nothing left to warn of

    def test_after_hours_nothing_is_sent_and_what_is_left_is_reported(self):
        self.client.get_all_positions.return_value = [self.qqq, self.spy]
        self.stop(is_open=False).assert_not_called()
        self.assertIn("Stopped with day-trading positions still open: -15 QQQ.", self.notes[-1])

    def test_swing_alone_is_left_and_nothing_is_said(self):
        self.client.get_all_positions.return_value = [self.spy]
        self.stop(is_open=True).assert_not_called()
        self.assertEqual(self.notes, [])

    def test_a_failed_close_is_alerted_and_does_not_hold_up_the_stop(self):
        self.client.get_all_positions.return_value = [self.qqq]
        self.stop(is_open=True, flatten=RuntimeError("Alpaca 500"))   # no exception out of the stop path
        self.assertIn("Could not close the day-trading positions at stop (RuntimeError: close failed for QQQ)",
                      self.notes[-2])
        self.assertIn("Stopped with day-trading positions still open: -15 QQQ.", self.notes[-1])


class SymbolErrors(BotTestCase):
    def test_same_error_alerts_once_until_cleared(self):
        bot.state["symbol_errors"] = {}
        for _ in range(3):
            bot.report_symbol_error("BTC/USD", RuntimeError("stop rejected"))
        bot.report_symbol_error("BTC/USD", RuntimeError("different"))
        self.assertEqual(len(self.notes), 2)
        bot.state["symbol_errors"].pop("BTC/USD")  # what a clean scan does
        bot.report_symbol_error("BTC/USD", RuntimeError("different"))
        self.assertEqual(len(self.notes), 3)


NOW = datetime(2026, 11, 7, 3, 0, 10, tzinfo=timezone.utc)  # a Saturday night: stocks closed


def btc_bars(close=70_000.0, atr=100.0):
    idx = pd.date_range(end=NOW - timedelta(minutes=5, seconds=10), periods=21, freq="5min")
    return pd.DataFrame({"close": close, "sma_5": 70_100.0, "sma_20": 70_000.0, "rsi_14": 50.0,
                         "rel_volume": 1.0, "atr_14": atr, "vwap": 69_900.0}, index=idx)


class Crypto(BotTestCase):
    def ctx(self, positions):
        return make_ctx(NOW, positions, minutes_to_close=0)

    def test_symbol_formats_match(self):
        self.assertTrue(bot.is_crypto("BTC/USD") and bot.is_crypto("BTCUSD"))
        self.assertFalse(bot.is_crypto("AAPL"))
        self.assertEqual(bot.sector("BTCUSD"), "crypto")

    def test_missing_stop_is_placed_as_stop_limit(self):
        self.client.get_orders.return_value = []
        row = btc_bars().iloc[-1]
        bot.ensure_crypto_stop("BTC/USD", BTC_POS, row)
        order = self.client.submit_order.call_args.args[0]
        self.assertIsInstance(order, StopLimitOrderRequest)
        # stop = 70000 - 1.5 * 100; limit 1% below
        self.assertEqual((order.symbol, order.qty, order.stop_price, order.limit_price),
                         ("BTC/USD", 0.01, 69_850.0, 69_151.5))

    def test_existing_stop_is_left_alone(self):
        self.client.get_orders.return_value = [NS(symbol="BTC/USD", side=OrderSide.SELL, stop_price="69850")]
        self.assertEqual(bot.ensure_crypto_stop("BTC/USD", BTC_POS, btc_bars().iloc[-1]), "stop in place")
        self.client.submit_order.assert_not_called()

    def test_triggered_but_unfilled_stop_exits_at_market(self):
        self.client.get_orders.return_value = [NS(symbol="BTC/USD", side=OrderSide.SELL, stop_price="69850")]
        with mock.patch.object(bot, "flatten") as flat:
            result = bot.ensure_crypto_stop("BTC/USD", BTC_POS, btc_bars(close=69_500).iloc[-1])
        flat.assert_called_once_with("BTC/USD")
        self.assertIn("exited at market", result)

    def test_slow_ioc_is_cancelled_before_trusting_fill_qty(self):
        still_open = NS(status=OrderStatus.NEW, filled_qty="0")
        after_cancel = NS(status=OrderStatus.CANCELED, filled_qty="0.004")  # part-filled at the last moment
        self.client.get_order_by_id.side_effect = [still_open] * 21 + [after_cancel]
        self.assertEqual(bot.wait_for_order("e1"), 0.004)
        self.client.cancel_order_by_id.assert_called_once_with("e1")

    def test_take_profit_in_code(self):
        with mock.patch.object(bot, "flatten") as flat:  # target = 70000 + 3 * 100 = 70300
            bot.scan_symbol("BTC/USD", btc_bars(close=70_400), None, self.ctx({"BTCUSD": BTC_POS}))
        flat.assert_called_once_with("BTC/USD")

    def test_failed_close_restores_stop_limit(self):
        stop = NS(id="s", symbol="BTC/USD", side=OrderSide.SELL, type=OrderType.STOP_LIMIT, stop_price="69850")
        self.client.get_orders.side_effect = [[stop], []]
        self.client.close_position.side_effect = RuntimeError("rejected")
        self.client.get_open_position.return_value = BTC_POS
        with self.assertRaises(RuntimeError):
            bot.flatten("BTC/USD")
        self.client.close_position.assert_called_once_with("BTCUSD")  # no slash in the URL path
        self.assertIsInstance(self.client.submit_order.call_args.args[0], StopLimitOrderRequest)

    def test_entry_is_ioc_then_stop(self):
        self.client.get_orders.return_value = []
        self.client.submit_order.return_value = NS(id="e1")
        self.client.get_order_by_id.return_value = NS(status=OrderStatus.FILLED, filled_qty="0.01")
        self.client.get_open_position.return_value = BTC_POS
        ctx = self.ctx({})
        result = bot.enter_crypto("BTC/USD", 0.01, 70_000.0, btc_bars().iloc[-1], ctx)
        entry, stop = (c.args[0] for c in self.client.submit_order.call_args_list)
        self.assertEqual(entry.time_in_force, bot.TimeInForce.IOC)
        self.assertIsInstance(stop, StopLimitOrderRequest)
        self.assertIn("placed stop", result)
        self.assertIn("BTCUSD", ctx["positions"])

    def test_unfilled_ioc_places_nothing_else(self):
        self.client.submit_order.return_value = NS(id="e1")
        self.client.get_order_by_id.return_value = NS(status=OrderStatus.CANCELED, filled_qty="0")
        result = bot.enter_crypto("BTC/USD", 0.01, 70_000.0, btc_bars().iloc[-1], self.ctx({}))
        self.assertEqual(result, "skip: IOC entry not filled")
        self.assertEqual(self.client.submit_order.call_count, 1)


class OppositeIndexFunds(BotTestCase):
    def ctx(self, held=(), pending=()):
        return make_ctx(NOW, {s: NS(symbol=s) for s in held}, pending)

    def test_long_and_inverse_never_held_together(self):
        row = NS(atr_14=1.0)
        for symbol, ctx in (("PSQ", self.ctx(held=["QQQ"])), ("SH", self.ctx(pending=["SPY"])),
                            ("QQQ", self.ctx(held=["SH"]))):
            self.assertEqual(bot.try_enter(symbol, row, ctx), "skip: opposite index fund held (would cancel out)")
        self.client.submit_order.assert_not_called()

    def test_same_direction_and_stocks_are_not_blocked(self):
        # reaching the quote fetch means the direction gate let it through
        with mock.patch.object(bot, "latest_quote", side_effect=RuntimeError("reached quote")):
            for symbol, held in (("PSQ", ["SH"]), ("AAPL", ["PSQ"]), ("QQQ", ["SPY"])):
                with self.assertRaisesRegex(RuntimeError, "reached quote"):
                    bot.try_enter(symbol, NS(atr_14=1.0), self.ctx(held=held))


class StaleEntries(BotTestCase):
    def test_missing_timestamps_do_not_crash(self):
        now = datetime(2026, 11, 6, 15, tzinfo=timezone.utc)
        old = NS(id="a", symbol="AAPL", side=OrderSide.BUY, submitted_at=now - timedelta(minutes=30), created_at=None)
        unknown = NS(id="b", symbol="MSFT", side=OrderSide.BUY, submitted_at=None, created_at=None)
        self.assertEqual(bot.cancel_stale_entries([old, unknown], now), [unknown])
        self.client.cancel_order_by_id.assert_called_once_with("a")

    def test_a_momentum_shorts_hard_stop_is_not_an_entry(self):
        now = datetime(2026, 11, 6, 15, tzinfo=timezone.utc)
        stop = NS(id="s", symbol="QQQ", side=OrderSide.BUY, client_order_id="mom-stop-abc", stop_price="510",
                  submitted_at=now - timedelta(hours=2), created_at=None)
        restored = NS(id="r", symbol="QQQ", side=OrderSide.BUY, client_order_id="bot-1f", stop_price="510",
                      submitted_at=now - timedelta(hours=2), created_at=None)   # put back by flatten(): no mom- id
        self.assertEqual(bot.cancel_stale_entries([stop, restored], now), [])   # not cancelled, not pending
        self.client.cancel_order_by_id.assert_not_called()


MARKET = datetime(2026, 11, 6, 15, 0, 10, tzinfo=timezone.utc)  # Friday 10:00 ET
QUOTE = NS(bid_price="99.95", ask_price="100.00")
ROW = NS(atr_14=1.0)  # plan from the $100 ask: stop 98.50, target 103.00, 20 shares ($2000 cap), $30 at risk


class EntryGates(BotTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(bot, "latest_quote", mock.Mock(return_value=QUOTE))
        patcher.start()
        self.addCleanup(patcher.stop)
        for patcher in (mock.patch.dict(os.environ, {"ALPHAVANTAGE_API_KEY": "k"}),
                        mock.patch.object(bot.config, "USE_LLM_VETO", False)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client.submit_order.return_value = NS(id="o1")

    def enter(self, now=MARKET, **ctx):
        return bot.try_enter("AAPL", ROW, make_ctx(now, **ctx))

    def test_enters_and_commits_risk(self):
        ctx = make_ctx(MARKET)
        self.assertTrue(bot.try_enter("AAPL", ROW, ctx).startswith("entered"))
        risk_row = next(c.kwargs for c in bot.db.log.call_args_list if c.args == ("risk",))
        self.assertEqual((risk_row["qty"], risk_row["risk_usd"]), (20, 30.0))
        self.assertEqual((ctx["risk_today"], ctx["entries_today"]), (30.0, 1))

    def test_first_minutes_after_open(self):
        self.assertEqual(self.enter(MARKET - timedelta(minutes=20)), "skip: first 15 min after the open")

    def test_entries_per_day(self):
        self.assertIn("entries already today", self.enter(entries_today=bot.config.MAX_ENTRIES_PER_DAY))

    def test_cooldown_from_db(self):
        bot.db.last_activity.return_value = (MARKET - timedelta(minutes=10)).isoformat()
        self.assertIn("cooldown", self.enter())
        bot.db.last_activity.return_value = (MARKET - timedelta(minutes=31)).isoformat()
        self.assertTrue(self.enter().startswith("entered"))

    def test_earnings_today_blocks(self):
        bot.earnings_calendar.return_value = {date(2026, 11, 6): {"AAPL"}}
        self.assertEqual(self.enter(), "skip: earnings (reports today)")

    def test_earnings_next_day_only_when_enabled(self):
        bot.earnings_calendar.return_value = {date(2026, 11, 9): {"AAPL"}}
        self.assertTrue(self.enter(next_session=date(2026, 11, 9)).startswith("entered"))
        with mock.patch.object(bot.config, "EARNINGS_BLOCK_NEXT_DAY", True):
            self.assertEqual(self.enter(next_session=date(2026, 11, 9)), "skip: earnings (reports Mon 11-09)")

    def test_earnings_failure_fails_closed_and_alerts_once(self):
        bot.earnings_calendar.side_effect = ValueError("rate limited")
        self.assertIn("earnings check failed", self.enter())
        self.assertIn("earnings check failed", self.enter())
        self.assertEqual(sum("Earnings calendar failing" in n for n in self.notes), 1)
        self.client.submit_order.assert_not_called()
        bot.earnings_calendar.side_effect = None
        self.assertTrue(self.enter().startswith("entered"))
        self.assertTrue(any("Earnings calendar is working again" in n for n in self.notes))

    def test_no_key_means_no_earnings_check(self):
        bot.earnings_calendar.return_value = {date(2026, 11, 6): {"AAPL"}}
        with mock.patch.dict(os.environ, {"ALPHAVANTAGE_API_KEY": ""}):
            self.assertTrue(self.enter().startswith("entered"))

    def test_min_reward_risk(self):
        with mock.patch.object(bot.config, "MIN_REWARD_RISK", 2.5):
            self.assertEqual(self.enter(), "skip: reward:risk 2.00 < 2.5")

    def test_daily_risk_budget(self):
        # budget 1% of $100k = $1000; $975 already committed + $30 is over
        self.assertIn("daily risk budget", self.enter(risk_today=975.0))
        self.assertTrue(self.enter(risk_today=970.0).startswith("entered"))

class RiskRefund(BotTestCase):
    def test_cancelled_entry_gives_back_the_unfilled_part(self):
        bot.db.entry_risk.return_value = (20, 30.0)
        old = NS(id="a", symbol="AAPL", side=OrderSide.BUY, submitted_at=MARKET - timedelta(minutes=30),
                 created_at=None, filled_qty="5")
        bot.cancel_stale_entries([old], MARKET)
        refund = next(c.kwargs for c in bot.db.log.call_args_list if c.args == ("risk",))
        self.assertEqual((refund["qty"], refund["risk_usd"]), (-15, -22.5))

    def test_day_start_is_new_york_midnight(self):
        self.assertEqual(bot.et_day_start(MARKET), "2026-11-06T05:00:00+00:00")  # EST since Nov 1, 2026


class Earnings(unittest.TestCase):
    def test_parse_csv(self):
        text = ("symbol,name,reportDate,fiscalDateEnding,estimate,currency,timeOfTheDay\r\n"
                "AAPL,Apple Inc,2026-11-06,2026-09-30,1.8,USD,post-market\r\n"
                "msft,Microsoft,2026-11-09,2026-09-30,3.1,USD,pre-market\r\n")
        self.assertEqual(bot.parse_earnings(text), {date(2026, 11, 6): {"AAPL"}, date(2026, 11, 9): {"MSFT"}})

    def test_error_json_is_not_an_empty_calendar(self):
        with self.assertRaises(ValueError):
            bot.parse_earnings('{"Information": "rate limit reached"}')


class Scanner(BotTestCase):
    def test_scans_once_per_day_from_the_entry_window(self):
        bot.state["scanned"] = ["OLD"]
        with mock.patch.object(bot, "scan_watchlist", return_value=["MU", "AMD"]) as scan:
            bot.maybe_scan(MARKET - timedelta(minutes=20))   # 9:40: too early, yesterday's list dropped
            self.assertEqual(bot.state["scanned"], [])
            bot.maybe_scan(MARKET)
            bot.maybe_scan(MARKET + timedelta(minutes=5))
        scan.assert_called_once()
        self.assertEqual(bot.state["scanned"], ["MU", "AMD"])
        self.assertIn("[SCAN] Added today: MU, AMD", self.notes)

    def test_failure_retries_next_scan(self):
        with mock.patch.object(bot, "scan_watchlist", side_effect=RuntimeError("503")):
            bot.maybe_scan(MARKET)
        self.assertIsNone(bot.state["scan_day"])
        with mock.patch.object(bot, "scan_watchlist", return_value=["MU"]):
            bot.maybe_scan(MARKET + timedelta(minutes=5))
        self.assertEqual(bot.state["scanned"], ["MU"])

    def test_filters(self):
        actives = [NS(symbol=s, volume=v) for s, v in
                   (("SOXL", 9e7), ("PENNY", 8e7), ("BRK.B", 5e7), ("AAPL", 4e7), ("MU", 3e7), ("AMD", 2e7))]
        prices = {"SOXL": 40, "PENNY": 2, "AAPL": 270, "MU": 120, "AMD": 250}
        names = {"SOXL": "Direxion Daily Semiconductor Bull 3X Shares", "MU": "Micron", "AMD": "AMD"}
        with mock.patch.object(bot, "screener_client") as sc, mock.patch.object(bot, "data_client") as dc:
            sc.get_most_actives.return_value = NS(most_actives=actives)
            dc.get_stock_snapshot.return_value = {s: NS(latest_trade=NS(price=p)) for s, p in prices.items()}
            self.client.get_asset.side_effect = lambda s: NS(
                tradable=True, asset_class=AssetClass.US_EQUITY, exchange="NASDAQ", name=names[s])
            # AAPL is already watched; BRK.B isn't a plain ticker; PENNY is under $10; SOXL is leveraged
            self.assertEqual(bot.scan_watchlist(), ["AMD", "MU"])  # by dollar volume: $5.0B > $3.6B

    def test_scanned_symbols_get_their_own_sector(self):
        self.assertEqual(bot.sector("MU"), "other:MU")
        self.assertEqual(bot.market_side("MU"), 0)

DUPLICATE = APIError('{"code": 40010001, "message": "client_order_id must be unique"}',
                     http_error=NS(response=NS(status_code=422)))


class SendOrder(BotTestCase):
    """An order must not be placed twice: by the SDK (it re-sends on a 429/504 reply) or by the bot's own retry."""

    def test_every_order_gets_an_id_and_a_resend_carries_the_same_one(self):
        req = NS(symbol="BTC/USD", client_order_id=None)
        bot.send_order(req)
        first = req.client_order_id
        self.assertRegex(first, r"^bot-[0-9a-f]{32}$")
        bot.send_order(req)                                   # what the SDK's retry loop does with the request
        self.assertEqual(req.client_order_id, first)
        named = NS(symbol="QQQ", client_order_id="mom-20261106-30-buy")
        bot.send_order(named)
        self.assertEqual(named.client_order_id, "mom-20261106-30-buy")

    def test_alpacas_duplicate_refusal_is_answered_with_the_order_already_there(self):
        self.client.submit_order.side_effect = DUPLICATE     # the first copy got through, its reply was lost
        self.client.get_order_by_client_id.return_value = there = NS(
            id="o-1", status=OrderStatus.FILLED, symbol="QQQ", side=OrderSide.BUY, qty="100")
        req = NS(symbol="QQQ", side=OrderSide.BUY, qty=100, client_order_id="mom-20261106-30-buy")
        self.assertIs(bot.send_order(req), there)
        self.client.get_order_by_client_id.assert_called_once_with("mom-20261106-30-buy")
        self.assertEqual(self.client.submit_order.call_count, 1)

    def test_a_duplicate_that_died_or_is_a_different_order_raises(self):
        self.client.submit_order.side_effect = DUPLICATE
        req = NS(symbol="SPY", side=OrderSide.BUY, qty=10, client_order_id="swg-20261106-SPY-buy")
        for status, qty in ((OrderStatus.CANCELED, "10"),     # ended unfilled: not re-sent under a new id
                            (OrderStatus.FILLED, "437.5")):   # an earlier, different buy: not passed off as this one
            self.client.get_order_by_client_id.return_value = NS(
                id="o-1", status=status, symbol="SPY", side=OrderSide.BUY, qty=qty, filled_qty="0")
            with self.assertRaisesRegex(RuntimeError, r"swg-20261106-SPY-buy was already sent \(.*not sending 10 "):
                bot.send_order(req)

    def test_a_crypto_retry_matches_alpacas_spelling_of_the_symbol(self):
        self.client.submit_order.side_effect = DUPLICATE
        self.client.get_order_by_client_id.return_value = there = NS(
            id="o-1", status=OrderStatus.NEW, symbol="BTCUSD", side="buy", qty="0.01")   # strings, as from raw JSON
        self.assertIs(bot.send_order(NS(symbol="BTC/USD", side=OrderSide.BUY, qty=0.01, client_order_id="bot-1")),
                      there)

    def test_any_other_refusal_is_raised(self):
        refused = APIError('{"code": 40310000, "message": "insufficient buying power"}',
                           http_error=NS(response=NS(status_code=403)))
        self.client.submit_order.side_effect = refused
        with self.assertRaises(APIError):
            bot.send_order(NS(symbol="QQQ", client_order_id="mom-20261106-30-buy"))
        self.client.get_order_by_client_id.assert_not_called()

    def test_protective_stops_carry_an_id_too(self):
        bot.place_stop("BTC/USD", 0.01, 60000.0)             # crypto stop-limit: the caller names none
        bot.place_stop("AAPL", 5, 95.0)
        for call in self.client.submit_order.call_args_list:
            self.assertRegex(call.args[0].client_order_id, r"^bot-[0-9a-f]{32}$")


class SingleInstance(unittest.TestCase):
    def test_a_second_copy_refuses_to_start_until_the_first_is_gone(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bot.config, "LOCK_PATH", Path(tmp) / "bot.lock"):
            first = bot.single_instance()
            with self.assertRaisesRegex(SystemExit, "Another copy of the bot is already running"):
                bot.single_instance()
            first.close()                      # the first bot stops, or dies: Windows frees its lock
            bot.single_instance().close()


class StopFile(unittest.TestCase):
    def test_the_stop_file_stops_the_bot_like_the_q_key(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bot.config, "STOP_FILE", Path(tmp) / "STOP"), \
                mock.patch.object(bot.msvcrt, "kbhit", return_value=False):
            self.assertFalse(bot.key_pressed())
            bot.config.STOP_FILE.write_text("stop asked from the dashboard")
            self.assertTrue(bot.key_pressed())


class Transport(unittest.TestCase):
    """The real clients (BotTestCase is not used: it swaps them for mocks)."""

    def test_every_alpaca_client_has_the_timeout_adapter(self):
        for c in (bot.trading_client, bot.data_client, bot.crypto_client, bot.news_client, bot.screener_client):
            adapter = c._session.get_adapter("https://paper-api.alpaca.markets/v2/orders")
            self.assertIsInstance(adapter, bot._Timeout, type(c).__name__)
            self.assertIs(adapter.max_retries, bot._RETRY)

    def test_a_request_without_a_timeout_gets_one(self):
        with mock.patch("requests.adapters.HTTPAdapter.send") as send:
            bot._Timeout().send("request")
            bot._Timeout().send("request", timeout=None)   # what requests passes when the caller gave none
            bot._Timeout().send("request", timeout=3)
        self.assertEqual([c.kwargs["timeout"] for c in send.call_args_list],
                         [bot.config.HTTP_TIMEOUT, bot.config.HTTP_TIMEOUT, 3])

    def test_only_requests_that_are_safe_to_repeat_are_retried(self):
        from urllib3.exceptions import ConnectTimeoutError, ReadTimeoutError
        no_reply = ReadTimeoutError(None, "/v2/orders", "read timed out")
        never_sent = ConnectTimeoutError(None, "connect timed out")
        with self.assertRaises(ReadTimeoutError):   # an order with no reply may have been accepted: never re-sent
            bot._RETRY.increment(method="POST", url="/v2/orders", error=no_reply)
        with self.assertRaises(ReadTimeoutError):   # nor a close or a cancel
            bot._RETRY.increment(method="DELETE", url="/v2/positions/QQQ", error=no_reply)
        self.assertEqual(bot._RETRY.increment(method="GET", url="/v2/account", error=no_reply).read, 0)
        self.assertFalse(bot._RETRY.is_retry("GET", 429, has_retry_after=True))   # a 429 goes back to the SDK's retry
        self.assertEqual(bot._RETRY.increment(method="POST", url="/v2/orders", error=never_sent).connect, 2)

    def test_a_server_that_never_answers_times_out_and_the_order_is_sent_once(self):
        import socket
        import threading
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(5)
        accepted = []

        def accept():   # take every connection, answer none
            while True:
                try:
                    accepted.append(server.accept()[0])
                except OSError:
                    return
        threading.Thread(target=accept, daemon=True).start()
        self.addCleanup(lambda: [s.close() for s in [server, *accepted]])
        session = bot.requests.Session()
        session.trust_env = False   # no proxy from the environment
        session.mount("http://", bot._Timeout(max_retries=bot._RETRY))
        with mock.patch.object(bot.config, "HTTP_TIMEOUT", (2, 0.3)), \
                self.assertRaises(bot.requests.exceptions.ReadTimeout):
            session.post(f"http://127.0.0.1:{server.getsockname()[1]}/v2/orders", json={})   # no timeout given
        self.assertEqual(len(accepted), 1)


PING = "https://hc.example/ping/secret-uuid"


class MainLoop(BotTestCase):
    def run_main(self, passes, alive=(True,), url=PING, reconcile=None):
        """main() for len(passes) loop passes (each None or an exception to raise). Returns (naps, pings, starts)."""
        threads = [mock.Mock(**{"is_alive.return_value": a}) for a in alive]
        threads += [threads[-1]] * len(passes)
        env = {"HEARTBEAT_URL": url} if url else {}
        with mock.patch.object(bot, "loop_once", side_effect=passes), \
                mock.patch.object(bot, "setup_logging"), \
                mock.patch.object(bot, "reconcile_fills", side_effect=reconcile), \
                mock.patch.object(bot, "start_stream", side_effect=[(mock.Mock(), t) for t in threads]) as starts, \
                mock.patch.object(bot, "key_pressed", return_value=False), \
                mock.patch.object(bot, "seconds_until_next_bar", return_value=300), \
                mock.patch.object(bot, "sleep_with_key_listener",
                                  side_effect=[False] * (len(passes) - 1) + [True]) as nap, \
                mock.patch.object(bot.requests, "get") as ping, mock.patch.dict(os.environ, env), \
                mock.patch.dict(os.environ) as environ:
            if not url:
                environ.pop("HEARTBEAT_URL", None)
            bot.main()
        return [c.args[0] for c in nap.call_args_list], ping, starts

    def test_a_stop_left_from_an_earlier_run_is_cleared_at_start_and_the_file_is_gone_at_exit(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bot.config, "STOP_FILE", Path(tmp) / "STOP"):
            bot.config.STOP_FILE.write_text("stop asked yesterday")
            seen = []
            bot.db.init.side_effect = lambda: seen.append(bot.config.STOP_FILE.exists())   # right after the lock
            self.run_main([None])
            self.assertEqual(seen, [False])
            self.assertFalse(bot.config.STOP_FILE.exists())

    def test_stopping_closes_the_day_trades_before_it_reports_what_is_left(self):
        calls = []
        with mock.patch.object(bot, "close_day_trades_at_stop", side_effect=lambda: calls.append("close")), \
                mock.patch.object(bot, "warn_left_open", side_effect=lambda: calls.append("warn")):
            self.run_main([None])
        self.assertEqual(calls, ["close", "warn"])

    def test_a_timeout_in_the_loop_is_alerted_once_and_retried_every_minute(self):
        timeout = bot.requests.exceptions.ReadTimeout("read timed out")
        naps, ping, _ = self.run_main([timeout, timeout, None])
        self.assertEqual(naps, [60, 60, 300])                                      # retry, retry, normal pace
        self.assertEqual(sum("ReadTimeout" in n for n in self.notes), 1)           # one alert for the repeated error
        self.assertEqual(self.notes[-1], "=== Bot stopped ===")
        ping.assert_called_once_with(PING, timeout=(5, 10), allow_redirects=False)   # only the pass that worked

    def test_an_error_that_lasts_is_alerted_again_after_half_an_hour(self):
        err = RuntimeError("swing: SPY: no fresh price")
        for at in (0, 60, 1740, 1800, 1860):
            bot.time.monotonic.return_value = at
            bot.report_loop_error(err)
        self.assertEqual(len(self.notes), 2)
        self.assertIn("(again;", self.notes[1])
        bot.report_loop_error(RuntimeError("something else"))                      # a new error: at once
        self.assertEqual(len(self.notes), 3)

    def test_an_error_that_comes_and_goes_is_not_alerted_on_every_return(self):
        flaky = bot.requests.exceptions.ReadTimeout("read timed out")
        naps, _, _ = self.run_main([flaky, None, flaky, None, flaky, None])        # good passes in between
        self.assertEqual(naps, [60, 300, 60, 300, 60, 300])
        self.assertEqual(sum("ReadTimeout" in n for n in self.notes), 1)

    def test_a_failing_fill_reconciliation_is_alerted_once_and_the_heartbeat_keeps_going(self):
        naps, ping, _ = self.run_main([None, None, None], reconcile=RuntimeError("no fill price"))
        self.assertEqual(naps, [300, 300, 300])                                    # trading pace, not error pace
        self.assertEqual(ping.call_count, 3)                                       # the bot is alive and says so
        self.assertEqual(sum("fill reconciliation: RuntimeError: no fill price" in n for n in self.notes), 1)

    def test_an_alert_that_cannot_be_sent_does_not_end_the_loop(self):
        with mock.patch.object(bot, "report_loop_error", side_effect=UnicodeError("bad text")), \
                self.assertLogs("bot", "ERROR"):
            naps, _, _ = self.run_main([RuntimeError("boom"), None])
        self.assertEqual(naps, [60, 300])                                          # retried, then a normal pass

    def test_a_stream_that_cannot_be_restarted_does_not_hold_up_trading(self):
        dead = mock.Mock(**{"is_alive.return_value": False})
        with mock.patch.object(bot, "loop_once") as once, mock.patch.object(bot, "setup_logging"), \
                mock.patch.object(bot, "reconcile_fills"), mock.patch.object(bot, "heartbeat"), \
                mock.patch.object(bot, "start_stream",
                                  side_effect=[(mock.Mock(), dead), OSError("no network")]), \
                mock.patch.object(bot, "key_pressed", return_value=False), \
                mock.patch.object(bot, "seconds_until_next_bar", return_value=300), \
                mock.patch.object(bot, "sleep_with_key_listener", return_value=True):
            bot.main()
        once.assert_called_once()
        self.assertTrue(any("could not be restarted (OSError: no network)" in n for n in self.notes))


    def test_stopping_before_the_close_out_alerts_the_day_trading_position_left_overnight(self):
        swing_sym = sorted(bot.swing_symbols())[0]
        self.client.get_all_positions.return_value = [
            AAPL_POS, BTC_POS, NS(symbol=swing_sym, asset_class=AssetClass.US_EQUITY, qty="10")]
        self.run_main([None])
        self.assertEqual(self.notes[-1], "=== Bot stopped ===")
        self.assertIn("still open: 5 AAPL.", self.notes[-2])                      # swing and BTC are meant to be held

    def test_a_flat_stop_says_nothing_extra_and_a_failed_check_still_stops(self):
        self.run_main([None])
        self.assertFalse(any("still open" in n for n in self.notes))
        self.client.get_all_positions.side_effect = OSError("no network")
        self.run_main([None])
        self.assertIn("Could not check for open day-trading positions", self.notes[-2])
        self.assertEqual(self.notes[-1], "=== Bot stopped ===")

    def test_startup_takes_the_single_instance_lock_and_gives_it_back_at_the_end(self):
        self.run_main([None])
        bot.single_instance.assert_called_once_with()
        bot.single_instance.return_value.close.assert_called_once_with()

    def test_without_a_heartbeat_url_nothing_is_pinged_and_the_startup_says_so(self):
        _, ping, _ = self.run_main([None], url=None)
        ping.assert_not_called()
        self.assertTrue(any("No HEARTBEAT_URL" in n for n in self.notes))

    def test_a_failed_ping_is_swallowed_and_never_prints_the_url(self):
        failure = bot.requests.exceptions.ConnectionError(f"Max retries exceeded with url: {PING}")
        with mock.patch.object(bot.requests, "get", side_effect=failure), \
                mock.patch.dict(os.environ, {"HEARTBEAT_URL": PING}), self.assertLogs("bot", "INFO") as logged:
            bot.heartbeat()
        self.assertEqual(logged.output, ["INFO:bot:   (heartbeat failed: ConnectionError)"])
        self.assertEqual(self.notes, [])

    def test_a_dead_fill_stream_is_restarted_and_alerted(self):
        _, _, starts = self.run_main([None, None], alive=(False, True))
        self.assertEqual(starts.call_count, 2)                                     # at startup, then the restart
        self.assertEqual(sum("fill stream thread died" in n for n in self.notes), 1)

    def test_start_stream_subscribes_and_runs_on_a_daemon_thread(self):
        with mock.patch.object(bot, "TradingStream") as stream_cls, mock.patch.object(bot, "threading") as th:
            stream, thread = bot.start_stream()
        stream.subscribe_trade_updates.assert_called_once_with(bot.on_trade_update)
        th.Thread.assert_called_once_with(target=stream.run, daemon=True)
        thread.start.assert_called_once()
        self.assertTrue(stream_cls.call_args.kwargs["paper"])


class Reconcile(BotTestCase):
    NOW = datetime(2026, 11, 6, 16, 0, tzinfo=timezone.utc)

    def order(self, oid, filled, avg, minutes_ago=10):
        return NS(id=oid, symbol="QQQ", side=OrderSide.BUY, filled_qty=str(filled), filled_avg_price=str(avg),
                  filled_at=self.NOW - timedelta(minutes=minutes_ago), client_order_id="mom-20261106-30-buy")

    def test_fills_the_stream_missed_are_added_from_alpacas_order_records(self):
        self.client.get_orders.return_value = [
            self.order("whole", 100, 500.0),                    # nothing logged: the stream was down
            self.order("part", 100, 500.0),                     # 60 of 100 logged at 499.00
            self.order("known", 50, 499.0),                     # all there
            self.order("fresh", 10, 500.0, minutes_ago=1),      # just filled: the stream may still deliver it
            NS(id="none", symbol="QQQ", side=OrderSide.BUY, filled_qty="0", filled_avg_price=None, filled_at=None)]
        bot.db.filled_by_order.return_value = {"part": (60.0, 60 * 499.0), "known": (50.0, 50 * 499.0)}
        bot.reconcile_fills(self.NOW)
        added = {c.kwargs["order_id"]: c.kwargs for c in bot.db.log.call_args_list if c.args == ("fills",)}
        self.assertEqual(set(added), {"whole", "part"})
        self.assertEqual((added["whole"]["qty"], added["whole"]["price"], added["whole"]["side"]), (100, 500.0, "buy"))
        self.assertEqual(added["whole"]["ts"], "2026-11-06T15:50:00+00:00")   # when it filled, not when it was found
        self.assertEqual((added["part"]["qty"], added["part"]["event"]), (40, "reconciled"))
        self.assertAlmostEqual(added["part"]["price"], 501.5)   # 60 @ 499.00 + 40 @ 501.50 = 100 @ 500.00
        self.assertIn("2 fill(s) were missing from trades.db", self.notes[-1])

    def test_nothing_missing_is_silent(self):
        self.client.get_orders.return_value = [self.order("known", 50, 499.0)]
        bot.db.filled_by_order.return_value = {"known": (50.0, 50 * 499.0)}
        bot.reconcile_fills(self.NOW)
        self.assertEqual([c for c in bot.db.log.call_args_list if c.args == ("fills",)], [])
        self.assertEqual(self.notes, [])


class Secrets(unittest.TestCase):
    ENV = {"ALPHAVANTAGE_API_KEY": "AVKEY1234567", "TELEGRAM_BOT_TOKEN": "123456:telegram-token",
           "TELEGRAM_CHAT_ID": "42", "HEARTBEAT_URL": PING}

    def test_secrets_quoted_in_an_error_reach_neither_the_log_nor_telegram(self):
        leak = (f"[!] HTTPError: 429 for url: https://www.alphavantage.co/query?apikey=AVKEY1234567 "
                f"then {PING} and bot123456:telegram-token")
        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(bot.requests, "post") as post, \
                self.assertLogs("bot", "INFO") as logged:
            bot.notify(leak)
            bot.log.info("traceback text: apikey=AVKEY1234567")   # e.g. report_loop_error's traceback
        sent = post.call_args.kwargs["data"]["text"]
        for text in (sent, *logged.output):
            for secret in ("AVKEY1234567", "telegram-token", "secret-uuid"):
                self.assertNotIn(secret, text)
        self.assertIn("apikey=***", sent)

    def test_ordinary_words_are_left_alone(self):
        with mock.patch.dict(os.environ, {"ALPACA_API_KEY": "test"}):   # too short to be a real key
            self.assertEqual(bot.scrub("latest test"), "latest test")


class EquityCurve(unittest.TestCase):
    def test_flat_days_are_kept_and_no_exit_is_dropped(self):
        idx = pd.date_range("2026-11-02 15:00", periods=3, freq="1D", tz="UTC")
        off_index_exit = idx[2] + pd.Timedelta(minutes=5)
        eq = equity_curve([(idx[0], 100.0), (off_index_exit, -50.0)], idx, start_equity=1000)
        self.assertEqual(list(eq), [1100, 1100, 1100, 1050])


if __name__ == "__main__":
    unittest.main()
