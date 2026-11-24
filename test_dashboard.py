"""dashboard.py without a browser: .env handling, masking, connection checks, process controls and its isolation from
trading. The filesystem is a temp folder; Alpaca, Ollama, git and the bot process are mocked."""
import ast
import json
import math
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
from dotenv import dotenv_values

import config
import dashboard

REPO = Path(__file__).parent
KEY, SECRET = "PKTESTKEY1234567890", "secretsecretsecret1234567890"


def response(status=200, payload=None):
    r = requests.Response()
    r.status_code, r._content = status, json.dumps({} if payload is None else payload).encode()
    return r


class TempFolder(unittest.TestCase):
    """dashboard and config paths pointed at an empty temp folder holding a copy of the real .env.example."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / ".env.example").write_text((REPO / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
        self.env_path = self.dir / ".env"
        for target, name, path in ((dashboard, "ENV_PATH", ".env"), (dashboard, "EXAMPLE_PATH", ".env.example"),
                                   (dashboard, "STDERR_PATH", "bot.stderr.log"), (config, "HALT_FILE", "HALT"),
                                   (config, "STOP_FILE", "STOP"), (config, "LOCK_PATH", "bot.lock"),
                                   (config, "DB_PATH", "trades.db")):
            patcher = mock.patch.object(target, name, self.dir / path)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_env(self, text):
        self.env_path.write_text(text, encoding="utf-8")


class EnvExample(unittest.TestCase):
    def test_every_variable_the_code_reads_is_documented(self):
        read = set()
        for path in REPO.glob("*.py"):
            if not path.name.startswith("test_"):
                read |= set(re.findall(r"""(?:getenv|env_float)\(\s*["']([A-Z][A-Z0-9_]*)["']""",
                                       path.read_text(encoding="utf-8")))
        self.assertTrue({"ALPACA_API_KEY", "QWEN_MODEL", "KILL_DAILY_LOSS_PCT", "OLLAMA_BASE_URL"} <= read)
        self.assertEqual(read - set(dashboard.template_names()), set())

    def test_it_holds_placeholders_only(self):
        values = dotenv_values(REPO / ".env.example")
        for name in dashboard.SECRETS:
            self.assertEqual(dashboard.filled(values.get(name)), "", name)
        self.assertEqual(values["ALPACA_BASE_URL"], dashboard.PAPER_URL)
        self.assertEqual(values["ALPACA_PAPER"], "true")
        self.assertEqual(values["QWEN_MODEL"], "qwen3.5:4b")
        self.assertEqual(values["OLLAMA_BASE_URL"], "http://localhost:11434")

    def test_the_risk_overrides_are_commented_out_at_the_config_defaults(self):
        text = (REPO / ".env.example").read_text(encoding="utf-8")
        for name, default in (("KILL_DAILY_LOSS_PCT", 0.03), ("KILL_DRAWDOWN_PCT", 0.20),
                              ("MAX_GROSS_EXPOSURE", 2.1)):
            found = re.search(rf"^# {name}=(.+)$", text, re.M)
            self.assertIsNotNone(found, name)
            self.assertEqual(float(found.group(1)), default, name)

    def test_env_and_the_control_files_are_git_ignored(self):
        ignored = (REPO / ".gitignore").read_text().split()
        for name in (".env", "STOP", "HALT", "bot.lock", "*.log*"):
            self.assertIn(name, ignored)


class EnvFloat(unittest.TestCase):
    def test_blank_or_absent_is_the_default_and_a_typo_is_nan(self):
        with mock.patch.dict(os.environ, {"X_TEST": ""}):
            self.assertEqual(config.env_float("X_TEST", 0.03), 0.03)
        with mock.patch.dict(os.environ, {"X_TEST": "0.05"}):
            self.assertEqual(config.env_float("X_TEST", 0.03), 0.05)
        with mock.patch.dict(os.environ, {"X_TEST": "3%"}):
            self.assertTrue(math.isnan(config.env_float("X_TEST", 0.03)))   # check_config() refuses NaN
        self.assertEqual(config.env_float("X_TEST_ABSENT", 2.1), 2.1)


class LocalEnv(TempFolder):
    def test_a_missing_env_or_blank_or_placeholder_keys_need_setup(self):
        self.assertTrue(dashboard.needs_setup(dashboard.read_env()))
        self.write_env("ALPACA_API_KEY=your_paper_or_live_api_key_here\nALPACA_SECRET_KEY=x\n")
        self.assertTrue(dashboard.needs_setup(dashboard.read_env()))
        self.write_env(f"ALPACA_API_KEY={KEY}\nALPACA_SECRET_KEY=\n")
        self.assertTrue(dashboard.needs_setup(dashboard.read_env()))
        self.write_env(f"ALPACA_API_KEY={KEY}\nALPACA_SECRET_KEY={SECRET}\n")
        self.assertFalse(dashboard.needs_setup(dashboard.read_env()))

    def test_a_first_save_starts_from_the_template_comments_included(self):
        dashboard.save_env({"ALPACA_API_KEY": KEY, "ALPACA_SECRET_KEY": SECRET})
        text = self.env_path.read_text(encoding="utf-8")
        self.assertIn("# Paper (simulated money)", text)
        self.assertIn(f"ALPACA_API_KEY={KEY}\n", text)
        self.assertNotIn("your_paper_or_live", text)
        self.assertEqual(dashboard.read_env()["QWEN_MODEL"], "qwen3.5:4b")
        self.assertFalse(dashboard.needs_setup(dashboard.read_env()))

    def test_a_save_updates_in_place_and_keeps_other_lines(self):
        self.write_env("# my note\nALPACA_API_KEY=old\nCUSTOM=keep me\nALPACA_SECRET_KEY=old\n")
        dashboard.save_env({"ALPACA_API_KEY": KEY, "TELEGRAM_CHAT_ID": "12345"})
        lines = self.env_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[:4], ["# my note", f"ALPACA_API_KEY={KEY}", "CUSTOM=keep me", "ALPACA_SECRET_KEY=old"])
        self.assertEqual(dashboard.read_env()["TELEGRAM_CHAT_ID"], "12345")

    def test_a_value_that_could_inject_a_line_is_refused_and_nothing_is_written(self):
        self.write_env("ALPACA_API_KEY=old\n")
        for bad in ("abc\nALPACA_PAPER=false", "has space", "quo'te", "a#b", "${HOME}", "back\\slash"):
            with self.assertRaises(ValueError):
                dashboard.save_env({"ALPACA_SECRET_KEY": "fine", "ALPACA_API_KEY": bad})
        with self.assertRaisesRegex(ValueError, "http"):
            dashboard.save_env({"HEARTBEAT_URL": "file:///etc/passwd"})
        self.assertEqual(self.env_path.read_text(encoding="utf-8"), "ALPACA_API_KEY=old\n")

    def test_paper_unless_either_setting_says_live(self):
        self.assertTrue(dashboard.is_paper({}))
        self.assertTrue(dashboard.is_paper({"ALPACA_BASE_URL": dashboard.PAPER_URL + "/", "ALPACA_PAPER": "true"}))
        self.assertFalse(dashboard.is_paper({"ALPACA_BASE_URL": dashboard.LIVE_URL}))
        self.assertFalse(dashboard.is_paper({"ALPACA_PAPER": "false"}))

    def test_tracked_env_is_reported_and_no_git_is_not(self):
        for code, tracked in ((0, True), (1, False), (128, False)):   # tracked, untracked, not a git folder
            with mock.patch.object(dashboard.subprocess, "run", return_value=mock.Mock(returncode=code)) as run:
                self.assertIs(dashboard.tracked_by_git(), tracked)
            self.assertEqual(run.call_args.args[0], ["git", "ls-files", "--error-unmatch", ".env"])
        with mock.patch.object(dashboard.subprocess, "run", side_effect=FileNotFoundError):
            self.assertFalse(dashboard.tracked_by_git())


class Masking(unittest.TestCase):
    def test_secrets_are_blanked_out_and_short_or_placeholder_values_left_alone(self):
        env = {"ALPACA_API_KEY": KEY, "ALPACA_SECRET_KEY": SECRET, "TELEGRAM_CHAT_ID": "42",
               "HEARTBEAT_URL": "https://hc.example/ping/uuid-1234", "TELEGRAM_BOT_TOKEN": "your_token_here"}
        text = f"key {KEY} secret {SECRET} ping https://hc.example/ping/uuid-1234 chat 42 your_token_here"
        self.assertEqual(dashboard.mask(text, env), "key *** secret *** ping *** chat 42 your_token_here")


class Connections(unittest.TestCase):
    ENV = {"ALPACA_API_KEY": KEY, "ALPACA_SECRET_KEY": SECRET, "ALPACA_BASE_URL": dashboard.PAPER_URL}

    def test_alpaca_keys_go_in_headers_to_one_of_the_two_alpaca_urls_only(self):
        with mock.patch.object(dashboard.requests, "get",
                               return_value=response(200, {"status": "ACTIVE", "equity": "10000"})) as get:
            ok, msg = dashboard.check_alpaca(self.ENV)
            self.assertTrue(ok)
            self.assertIn("paper", msg)
            self.assertEqual(get.call_args.args[0], "https://paper-api.alpaca.markets/v2/account")
            self.assertEqual(get.call_args.kwargs["headers"], {"APCA-API-KEY-ID": KEY, "APCA-API-SECRET-KEY": SECRET})
            self.assertIsNotNone(get.call_args.kwargs["timeout"])
            dashboard.check_alpaca({**self.ENV, "ALPACA_BASE_URL": "https://evil.example"})   # not a URL we know
            self.assertEqual(get.call_args.args[0], "https://api.alpaca.markets/v2/account")

    def test_refused_keys_and_network_errors_say_so_without_the_secret(self):
        with mock.patch.object(dashboard.requests, "get", return_value=response(401)):
            ok, msg = dashboard.check_alpaca(self.ENV)
        self.assertFalse(ok)
        self.assertIn("refused the keys", msg)
        err = requests.ConnectionError(f"https://paper-api.alpaca.markets/v2/account?k={SECRET}")
        with mock.patch.object(dashboard.requests, "get", side_effect=err):
            ok, msg = dashboard.check_alpaca(self.ENV)
        self.assertFalse(ok)
        self.assertNotIn(SECRET, msg)
        self.assertIn("ConnectionError", msg)

    def test_ollama_reachable_with_the_model_or_not(self):
        tags = {"models": [{"name": "qwen3.5:4b"}, {"name": "llama3:latest"}]}
        with mock.patch.object(dashboard.requests, "get", return_value=response(200, tags)) as get:
            self.assertTrue(dashboard.check_ollama("http://localhost:11434/", "qwen3.5:4b")[0])
            self.assertEqual(get.call_args.args[0], "http://localhost:11434/api/tags")
            self.assertTrue(dashboard.check_ollama("http://localhost:11434", "llama3")[0])
            ok, msg = dashboard.check_ollama("http://localhost:11434", "qwen2.5:7b")
            self.assertFalse(ok)
            self.assertIn("ollama pull qwen2.5:7b", msg)
        with mock.patch.object(dashboard.requests, "get", side_effect=requests.ConnectionError("down")):
            self.assertFalse(dashboard.check_ollama("http://localhost:11434", "qwen3.5:4b")[0])
        self.assertFalse(dashboard.check_ollama("not a url", "qwen3.5:4b")[0])


class Lifecycle(TempFolder):
    def configure(self, extra=""):
        self.write_env(f"ALPACA_API_KEY={KEY}\nALPACA_SECRET_KEY={SECRET}\n{extra}")
        return dashboard.read_env()

    def test_running_is_read_from_the_lock_the_bot_holds(self):
        self.assertFalse(dashboard.bot_running())                # no bot.lock yet
        held = open(config.LOCK_PATH, "a")
        held.seek(0)
        dashboard.msvcrt.locking(held.fileno(), dashboard.msvcrt.LK_NBLCK, 1)   # what bot.single_instance() does
        try:
            self.assertTrue(dashboard.bot_running())
            self.assertTrue(dashboard.bot_running())             # the probe kept nothing for itself
        finally:
            held.close()
        self.assertFalse(dashboard.bot_running())                # stopped: the lock is free, the file stays
        self.assertFalse(dashboard.bot_running())

    def test_start_launches_bot_py_hidden_with_a_fresh_env(self):
        env = self.configure("QWEN_MODEL=new-model\n")
        stale = {"ALPACA_API_KEY": "stale-key-from-dashboard-start", "QWEN_MODEL": "old", "KILL_DAILY_LOSS_PCT": "0.5"}
        with mock.patch.dict(os.environ, stale), mock.patch.object(dashboard.subprocess, "Popen") as popen:
            self.assertIsNone(dashboard.start_bot(env))
        args, kw = popen.call_args
        self.assertEqual(args[0][1:], ["bot.py"])
        self.assertEqual(kw["cwd"], dashboard.REPO)
        self.assertTrue(kw["creationflags"] & dashboard.subprocess.CREATE_NO_WINDOW)
        self.assertIs(kw["stdin"], dashboard.subprocess.DEVNULL)
        for name in ("ALPACA_API_KEY", "QWEN_MODEL", "KILL_DAILY_LOSS_PCT"):   # the bot reads these from .env itself
            self.assertNotIn(name, kw["env"])
        self.assertIn("PATH", {k.upper() for k in kw["env"]})

    def test_start_refuses_when_unconfigured_running_live_or_halted(self):
        with mock.patch.object(dashboard.subprocess, "Popen") as popen:
            self.assertIn("Alpaca keys", dashboard.start_bot(dashboard.read_env()))
            env = self.configure()
            with mock.patch.object(dashboard, "bot_running", return_value=True):
                self.assertIn("already running", dashboard.start_bot(env))
            self.assertIn("Live", dashboard.start_bot(self.configure(f"ALPACA_BASE_URL={dashboard.LIVE_URL}\n")))
            dashboard.emergency_halt()
            self.assertIn("Halted", dashboard.start_bot(env))
        popen.assert_not_called()

    def test_stop_and_halt_write_the_files_the_bot_watches(self):
        dashboard.stop_bot()
        self.assertIn("dashboard", config.STOP_FILE.read_text())
        dashboard.emergency_halt()
        self.assertIn("Emergency halt", config.HALT_FILE.read_text())

    def test_no_trades_db_means_no_slippage_yet(self):
        self.assertEqual(dashboard.day_trading_slippage(), [])
        self.assertFalse(config.DB_PATH.exists())                # and reading did not create one

    def test_the_log_view_shows_the_last_lines(self):
        log = self.dir / "bot.log"
        log.write_text("\n".join(f"line {i}" for i in range(500)), encoding="utf-8")
        self.assertEqual(dashboard.tail(log, 3), "line 497\nline 498\nline 499")
        self.assertEqual(dashboard.tail(self.dir / "missing.log"), "")


class Account(unittest.TestCase):
    ENV = {"ALPACA_API_KEY": KEY, "ALPACA_SECRET_KEY": SECRET}

    def fake_get(self, url, params=None, **_):
        return response(200, {
            "/v2/account": {"equity": "10500", "last_equity": "10000", "buying_power": "20000",
                            "long_market_value": "7000", "short_market_value": "-3500"},
            "/v2/positions": [{"symbol": "QQQ", "qty": "10", "avg_entry_price": "500", "current_price": "510",
                               "market_value": "5100", "unrealized_pl": "100"},
                              {"symbol": "SPY", "qty": "3", "avg_entry_price": "600", "current_price": "600",
                               "market_value": "1800", "unrealized_pl": "0"}],
            "/v2/orders": [{"symbol": "QQQ", "side": "sell", "stop_price": "485", "time_in_force": "gtc"},
                           {"symbol": "SPY", "side": "buy", "stop_price": None, "legs": None}],
            "/v2/account/portfolio/history": {"timestamp": [1, 2, 3], "equity": [10000, None, 10500]},
        }[url.removeprefix(dashboard.PAPER_URL)])

    def test_kpis_positions_with_their_stops_and_the_equity_curve(self):
        with mock.patch.object(dashboard.requests, "get", side_effect=self.fake_get):
            acct = dashboard.account_summary(self.ENV)
            rows = dashboard.positions_with_stops(self.ENV)
            when, equity = dashboard.equity_history(self.ENV, "1M")
        self.assertEqual(acct["pnl"], 500)
        self.assertAlmostEqual(acct["exposure"], 1.0)             # (7000 + |-3500|) / 10500
        self.assertEqual([r["Stop orders"] for r in rows], ["485.00 sell GTC", "none"])
        self.assertEqual(equity, [10000.0, 10500.0])              # gaps dropped
        self.assertEqual(len(when), 2)


class Isolation(unittest.TestCase):
    """The dashboard must not be able to trade: no bot.py, no Alpaca SDK, nothing but GET requests, no writes to
    trades.db."""

    def test_no_trading_calls_and_no_bot_import(self):
        tree = ast.parse((REPO / "dashboard.py").read_text(encoding="utf-8"))
        imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertNotIn("bot", imported)
        self.assertFalse([m for m in imported if m.startswith("alpaca")])
        called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        forbidden = {"submit_order", "replace_order_by_id", "cancel_order_by_id", "cancel_orders", "close_position",
                     "close_all_positions", "submit_entry", "send_order", "post", "put", "patch", "delete", "request",
                     "log", "init"}
        self.assertEqual(called & forbidden, set())


if __name__ == "__main__":
    unittest.main()
