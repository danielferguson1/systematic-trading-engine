"""Local web dashboard: first-run setup of .env, start / stop / emergency halt, the account, slippage and bot.log.

    double-click launch_dashboard_silent.vbs (or the Desktop shortcut made by create_desktop_shortcut.bat), or
    python -m streamlit run dashboard.py

Kept apart from trading on purpose. It never imports bot.py and sends Alpaca GET requests only, so nothing here can
place, change or cancel an order, and the trading loop runs in its own process. It acts on the bot only through
files the bot already watches: STOP (stop after this pass) and HALT (cancel everything, close everything, stand down).

Secrets go to the local .env and nowhere else. Saved keys are never sent back to the browser (a key field left blank
keeps the saved key), they are blanked out of everything shown, and .streamlit/config.toml keeps the server on
localhost with Streamlit's usage statistics off.
"""
import msvcrt
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import dotenv_values, set_key

import config
import db
import metrics

REPO = Path(__file__).parent
ENV_PATH = REPO / ".env"
EXAMPLE_PATH = REPO / ".env.example"
STDERR_PATH = REPO / "bot.stderr.log"   # what a bot started here prints outside bot.log: why a start was refused
PAPER_URL, LIVE_URL = "https://paper-api.alpaca.markets", "https://api.alpaca.markets"
SECRETS = ("ALPACA_API_KEY", "ALPACA_SECRET_KEY", "ALPHAVANTAGE_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
           "HEARTBEAT_URL")
TIMEOUT = (5, 15)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
START_GRACE_S = 30   # after Start, the bot needs a few seconds to import and lock bot.lock: no second Start meanwhile


# ---------- .env ----------

def read_env() -> dict[str, str]:
    """.env as it is on disk now. Not os.environ: that holds the .env config.py loaded when the dashboard started."""
    return {k: v or "" for k, v in dotenv_values(ENV_PATH).items()} if ENV_PATH.exists() else {}


def template_names() -> list[str]:
    """Every variable .env.example documents, the commented-out overrides included."""
    return re.findall(r"^#?\s*([A-Z][A-Z0-9_]*)=", EXAMPLE_PATH.read_text(encoding="utf-8"), re.M)


def filled(value: str | None) -> str:
    """The value, or '' for a blank or the template's placeholder (your_..._here)."""
    value = (value or "").strip()
    return "" if value.startswith("your_") and value.endswith("_here") else value


def needs_setup(env: dict[str, str]) -> bool:
    return not (filled(env.get("ALPACA_API_KEY")) and filled(env.get("ALPACA_SECRET_KEY")))


def is_paper(env: dict[str, str]) -> bool:
    """Paper unless .env says otherwise in either of the two settings bot.py checks."""
    flag = (env.get("ALPACA_PAPER") or "true").strip().lower() in ("true", "1", "yes")
    return flag and (env.get("ALPACA_BASE_URL") or PAPER_URL).strip().rstrip("/") == PAPER_URL


def check_value(name: str, value: str) -> None:
    """Values are written unquoted, one per line: a character that could end the line, start a comment, quote or
    interpolate would change what the bot reads, or add a variable. Keys, tokens and these URLs need none of them."""
    if any(c.isspace() or c in "\"'#\\$" for c in value):
        raise ValueError(f"{name}: spaces, quotes, #, $ and backslashes are not allowed")
    if name.endswith("_URL") and value and not value.startswith(("http://", "https://")):
        raise ValueError(f"{name} must start with http:// or https://")


def save_env(updates: dict[str, str]) -> None:
    """Write `updates` into .env in place: other lines and comments stay as they are, each write is atomic (a temp
    file moved over .env). A new .env starts as a copy of .env.example. Nothing is written unless every value is
    fine."""
    for name, value in updates.items():
        check_value(name, value)
    if not ENV_PATH.exists():
        shutil.copyfile(EXAMPLE_PATH, ENV_PATH)
    for name, value in updates.items():
        set_key(ENV_PATH, name, value, quote_mode="never")


def mask(text: str, env: dict[str, str]) -> str:
    """Blank out the .env secrets wherever they turn up (log lines, error texts), as bot.scrub() does for bot.log."""
    for name in SECRETS:
        value = filled(env.get(name))
        if len(value) >= 6:   # shorter than any real secret: not worth mangling ordinary text for
            text = text.replace(value, "***")
    return text


def tracked_by_git() -> bool:
    """True if git tracks .env, which would publish the keys with the next push."""
    try:
        return subprocess.run(["git", "ls-files", "--error-unmatch", ".env"], cwd=REPO, capture_output=True,
                              timeout=10, creationflags=NO_WINDOW).returncode == 0
    except (OSError, subprocess.SubprocessError):   # no git installed: nothing is tracked
        return False


# ---------- connections (GET only) ----------

def alpaca_get(env: dict[str, str], path: str, params: dict | None = None):
    """GET only, to one of the two Alpaca URLs (never a URL from .env, so the keys can't be sent elsewhere)."""
    r = requests.get((PAPER_URL if is_paper(env) else LIVE_URL) + path, params=params, timeout=TIMEOUT,
                     headers={"APCA-API-KEY-ID": filled(env.get("ALPACA_API_KEY")),
                              "APCA-API-SECRET-KEY": filled(env.get("ALPACA_SECRET_KEY"))})
    r.raise_for_status()
    return r.json()


def check_alpaca(env: dict[str, str]) -> tuple[bool, str]:
    try:
        account = alpaca_get(env, "/v2/account")
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else "?"
        if code in (401, 403):
            return False, (f"Alpaca refused the keys (HTTP {code}): wrong keys, or paper keys with the live URL "
                           f"(live keys with the paper URL).")
        return False, f"Alpaca answered HTTP {code}."
    except (requests.RequestException, ValueError) as e:   # the text of e carries the URL: only its type is shown
        return False, f"Could not reach Alpaca ({type(e).__name__})."
    return True, (f"Alpaca OK ({'paper' if is_paper(env) else 'LIVE'}): account {account.get('status')}, "
                  f"equity ${float(account.get('equity') or 0):,.2f}.")


def check_ollama(base_url: str, model: str) -> tuple[bool, str]:
    try:
        check_value("OLLAMA_BASE_URL", base_url)
        r = requests.get(base_url.rstrip("/") + "/api/tags", timeout=TIMEOUT)
        r.raise_for_status()
        names = {m.get("name") for m in r.json().get("models", [])}
    except (requests.RequestException, ValueError, AttributeError) as e:
        return False, (f"Ollama not reachable at {base_url} ({type(e).__name__}). It is only needed for "
                       f"STRATEGY = 'sma_rsi' or TRADE_CRYPTO, both off by default.")
    if model not in names and f"{model}:latest" not in names:
        return False, f"Ollama runs, but {model} is not pulled yet: `ollama pull {model}`."
    return True, f"Ollama OK: {model} is available."


# ---------- the bot process ----------

def bot_running() -> bool:
    """bot.py holds a lock on the first byte of bot.lock for as long as it runs (single_instance()): try to take it.
    shortcut: the probe holds that lock for microseconds; a bot starting in that instant refuses to start (it says so
    in bot.stderr.log). Accepted at one probe every 10 s; a PID file would add stale-PID problems of its own."""
    if not config.LOCK_PATH.exists():
        return False
    with open(config.LOCK_PATH, "a") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return True
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    return False


def start_blocked(env: dict[str, str]) -> str | None:
    """Why Start is off, or None."""
    if bot_running():
        return "The bot is already running."
    if needs_setup(env):
        return "Alpaca keys missing: finish Settings / Keys first."
    if config.HALT_FILE.exists():
        return f"Halted: delete {config.HALT_FILE.name} in the bot folder to trade again."
    if not is_paper(env):
        return "Live mode is selected: bot.py only trades paper and would refuse to start."
    return None


def child_env() -> dict[str, str]:
    """This process's environment minus every .env name, so the bot reads .env fresh: load_dotenv() never overrides
    a variable already set, and this process holds the .env of when the dashboard started."""
    names = set(read_env()) | set(template_names())
    return {k: v for k, v in os.environ.items() if k not in names}


def start_bot(env: dict[str, str]) -> str | None:
    """Start bot.py in the background with no console window. Returns why it didn't, or None."""
    why = start_blocked(env)
    if why:
        return why
    with open(STDERR_PATH, "w", encoding="utf-8") as err:
        subprocess.Popen([sys.executable, "bot.py"], cwd=REPO, env=child_env(), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=err,   # stdout repeats bot.log
                         creationflags=NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP, close_fds=True)
    return None


def stop_bot() -> None:
    """The bot sees STOP within a second while it waits, or at the end of the pass it is in, and exits cleanly."""
    config.STOP_FILE.write_text(f"stop asked from the dashboard at {datetime.now():%Y-%m-%d %H:%M:%S}\n")


def emergency_halt() -> None:
    """The text is the reason the bot's [HALT] alert gives."""
    config.HALT_FILE.write_text(f"Emergency halt from the dashboard at {datetime.now():%Y-%m-%d %H:%M}")


# ---------- read-only views ----------

def tail(path: Path, lines: int = 200) -> str:
    if not path.exists():
        return ""
    with open(path, "rb") as f:
        f.seek(max(0, path.stat().st_size - 64_000))
        text = f.read().decode("utf-8", errors="replace")
    return "\n".join(text.splitlines()[-lines:])


def day_trading_slippage() -> list[float]:
    """bps per filled day-trading order, oldest first, over the orders the stand-down judges (as bot.py counts)."""
    if not config.DB_PATH.exists():
        return []
    since = config.SLIPPAGE_SINCE
    slips = metrics.slippage(db.priced_orders(since), db.fills(since))
    return [bps for note, bps in slips if "momentum" in note][-config.SLIPPAGE_STOP_WINDOW:]


def account_summary(env: dict[str, str]) -> dict[str, float]:
    a = alpaca_get(env, "/v2/account")
    equity, last = float(a["equity"]), float(a["last_equity"])
    gross = float(a.get("long_market_value") or 0) + abs(float(a.get("short_market_value") or 0))
    return {"equity": equity, "pnl": equity - last, "pnl_pct": equity / last - 1 if last else 0.0,
            "buying_power": float(a["buying_power"]), "exposure": gross / equity if equity else 0.0}


def positions_with_stops(env: dict[str, str]) -> list[dict]:
    """Open positions with the stop orders working on each (bracket legs included)."""
    positions = alpaca_get(env, "/v2/positions")
    orders = alpaca_get(env, "/v2/orders", {"status": "open", "limit": 500, "nested": "true"})
    stops = defaultdict(list)
    for o in orders:
        for leg in (o, *(o.get("legs") or [])):
            if leg.get("stop_price"):
                stops[leg["symbol"].replace("/", "")].append(
                    f"{float(leg['stop_price']):,.2f} {leg.get('side', '')} {str(leg.get('time_in_force', '')).upper()}")
    return [{"Symbol": p["symbol"], "Qty": float(p["qty"]), "Avg entry": float(p["avg_entry_price"]),
             "Price": float(p["current_price"]), "Market value": float(p["market_value"]),
             "Unrealized P&L": float(p["unrealized_pl"]), "Stop orders": ", ".join(stops[p["symbol"]]) or "none"}
            for p in positions]


def equity_history(env: dict[str, str], period: str) -> tuple[list[datetime], list[float]]:
    h = alpaca_get(env, "/v2/account/portfolio/history", {"period": period, "timeframe": "1D"})
    points = [(datetime.fromtimestamp(t, timezone.utc), float(e))
              for t, e in zip(h.get("timestamp") or [], h.get("equity") or [], strict=True) if e]
    return [t for t, _ in points], [e for _, e in points]


# ---------- the page ----------

def main():
    import plotly.graph_objects as go
    import streamlit as st

    st.set_page_config(page_title="Qwen Trading Bot", page_icon="📈", layout="wide")
    if tracked_by_git():
        st.error("**.env is tracked by git**: your keys go public with the next push. Untrack it "
                 "(`git rm --cached .env`, then commit) and create new keys at Alpaca.", icon="🚨")
    st.title("Qwen Trading Bot")

    def lifecycle():
        env = read_env()
        running, halted, paper = bot_running(), config.HALT_FILE.exists(), is_paper(env)
        state = "HALTED" if halted else "RUNNING" if running else "STOPPED"
        cols = st.columns([1, 1, 6])
        cols[0].badge(state, color={"RUNNING": "green", "STOPPED": "gray", "HALTED": "red"}[state])
        cols[1].badge("PAPER" if paper else "LIVE", color="blue" if paper else "red")
        if halted:
            why = config.HALT_FILE.read_text(errors="replace").strip() or "HALT file created by hand"
            st.error(f"**HALT**: {why}. " + (
                "The bot cancels every order, closes every position and places nothing while the file exists."
                if running else "The bot is **not running**, so nothing is being closed: positions stay open at "
                "Alpaca with only their own stop orders. Close them on alpaca.markets if that is what you want.")
                + f" To trade again, delete `{config.HALT_FILE.name}` in the bot folder.")
        if running and config.STOP_FILE.exists():
            st.info("Stop asked: the bot finishes its current pass, then exits and frees bot.lock.")
        starting = (datetime.now().timestamp() - st.session_state.get("started_at", 0)) < START_GRACE_S
        why_not = "Starting..." if starting and not running else start_blocked(env)
        if not running and not starting and (err := tail(STDERR_PATH, 15).strip()):
            st.warning("The last bot started here printed this before it ended:")
            st.code(mask(err, env), language=None)

        def start():
            problem = start_bot(read_env())
            st.session_state["started_at"] = 0 if problem else datetime.now().timestamp()

        b = st.columns(3)
        b[0].button("Start Bot", disabled=why_not is not None, help=why_not, on_click=start, width="stretch")
        b[1].button("Stop Bot", disabled=not running or config.STOP_FILE.exists(), on_click=stop_bot,
                    help="Graceful: the bot finishes its current pass and exits.", width="stretch")
        with b[2]:
            sure = st.checkbox("Yes: cancel every order and close every position", key="halt_sure")
            st.button("EMERGENCY HALT", type="primary", disabled=not sure or halted, width="stretch",
                      on_click=emergency_halt, help="Writes the HALT file. The running bot liquidates and stands down.")

    def portfolio():
        env = read_env()
        try:
            acct = account_summary(env)
            rows = positions_with_stops(env)
        except (requests.RequestException, ValueError, KeyError) as e:
            st.warning(f"Alpaca account not readable ({type(e).__name__}). Test the keys in Settings / Keys.")
            return
        k = st.columns(4)
        k[0].metric("Total equity", f"${acct['equity']:,.2f}")
        k[1].metric("Daily P&L", f"${acct['pnl']:+,.2f}", f"{acct['pnl_pct']:+.2%}")
        k[2].metric("Buying power", f"${acct['buying_power']:,.2f}")
        k[3].metric("Exposure", f"{acct['exposure']:.2f}x", f"cap {config.MAX_GROSS_EXPOSURE:g}x",
                    delta_color="inverse" if acct["exposure"] > config.MAX_GROSS_EXPOSURE else "off")
        period = st.segmented_control("Equity curve", ["1W", "1M", "3M", "1A"], default="1M", key="period") or "1M"
        try:
            when, equity = equity_history(env, period)
        except (requests.RequestException, ValueError) as e:
            st.warning(f"Equity history not readable ({type(e).__name__}).")
        else:
            fig = go.Figure(go.Scatter(x=when, y=equity, mode="lines", name="Equity"))
            fig.update_layout(height=320, margin={"l": 10, "r": 10, "t": 10, "b": 10}, yaxis_tickprefix="$")
            st.plotly_chart(fig, width="stretch")
        st.markdown("**Open positions**")
        if rows:
            st.dataframe(rows, hide_index=True, width="stretch")
        else:
            st.caption("No open positions.")

    def slippage():
        slips = day_trading_slippage()
        limit = config.SLIPPAGE_STOP_BPS
        st.markdown(f"**Day-trading slippage** (fill vs. decided price; the backtest has no edge left at "
                    f"{limit:g} bps, the daily summary warns above {config.MAX_SLIPPAGE_BPS:g})")
        if not slips:
            st.caption("No filled day-trading orders logged yet.")
            return
        avg = sum(slips) / len(slips)
        c = st.columns(3)
        c[0].metric(f"Average, last {len(slips)} orders", f"{avg:+.2f} bps", f"{avg - limit:+.2f} vs {limit:g}",
                    delta_color="inverse")
        c[1].metric("Latest order", f"{slips[-1]:+.2f} bps")
        c[2].metric("Worst", f"{max(slips):+.2f} bps")
        latest = slips[-20:]
        fig = go.Figure(go.Bar(y=latest, marker_color=["#d62728" if s > limit else "#1f77b4" for s in latest]))
        fig.add_hline(y=limit, line_dash="dash", annotation_text=f"{limit:g} bps break-even")
        fig.update_layout(height=220, margin={"l": 10, "r": 10, "t": 10, "b": 10}, yaxis_title="bps",
                          xaxis_title="latest 20 filled orders")
        st.plotly_chart(fig, width="stretch")

    def log_view():
        st.markdown(f"**{config.LOG_PATH.name}** (last 200 lines, refreshed every 10 s)")
        st.code(mask(tail(config.LOG_PATH), read_env()) or "(empty)", language=None, height=400)

    def settings():
        env = read_env()
        st.subheader("Local Setup & API Configuration")
        st.caption("Saved only to `.env` in this folder (git-ignored). Saved keys are never shown or sent back to "
                   "the browser: leave a key field blank to keep the saved one. Restart the bot to use new settings.")
        ver = st.session_state.setdefault("form_ver", 0)   # a new number = empty fields after a save
        mode = st.radio("Trading mode", ["paper", "live"], index=0 if is_paper(env) else 1, horizontal=True,
                        key=f"mode{ver}", format_func=lambda m: {
                            "paper": f"Paper Trading ({PAPER_URL}) - recommended",
                            "live": f"Live Trading ({LIVE_URL})"}[m])
        if mode == "live":
            st.error("**LIVE TRADING = REAL MONEY.** Use live keys only. Note that bot.py trades the paper account "
                     "only (paper=True is fixed in the code) and refuses to start in live mode: going live is a "
                     "deliberate code change, not a setting.", icon="🚨")

        def secret(label: str, name: str) -> str:
            saved = filled(env.get(name))
            return st.text_input(label, type="password", key=f"{name}{ver}",
                                 placeholder="saved - leave blank to keep" if saved else "")

        typed = {"ALPACA_API_KEY": secret("Alpaca API key", "ALPACA_API_KEY"),
                 "ALPACA_SECRET_KEY": secret("Alpaca secret key", "ALPACA_SECRET_KEY")}
        c = st.columns(2)
        model = c[0].text_input("QWEN_MODEL", value=env.get("QWEN_MODEL") or "qwen3.5:4b", key=f"model{ver}")
        ollama = c[1].text_input("OLLAMA_BASE_URL", value=env.get("OLLAMA_BASE_URL") or "http://localhost:11434",
                                 key=f"ollama{ver}")
        with st.expander("Optional alerts"):
            typed["TELEGRAM_BOT_TOKEN"] = secret("TELEGRAM_BOT_TOKEN", "TELEGRAM_BOT_TOKEN")
            typed["TELEGRAM_CHAT_ID"] = secret("TELEGRAM_CHAT_ID", "TELEGRAM_CHAT_ID")
            typed["HEARTBEAT_URL"] = secret("HEARTBEAT_URL (dead-man's-switch ping)", "HEARTBEAT_URL")
        values = {"ALPACA_BASE_URL": PAPER_URL if mode == "paper" else LIVE_URL,
                  "ALPACA_PAPER": "true" if mode == "paper" else "false",
                  "QWEN_MODEL": model.strip(), "OLLAMA_BASE_URL": ollama.strip().rstrip("/")}
        values |= {name: text.strip() or filled(env.get(name)) for name, text in typed.items()}

        b = st.columns(2)
        if b[0].button("Test Connection", width="stretch"):
            for ok, msg in (check_alpaca({**env, **values}), check_ollama(values["OLLAMA_BASE_URL"], model.strip())):
                (st.success if ok else st.error)(mask(msg, values))
        if b[1].button("Save Locally to .env", type="primary", width="stretch"):
            if not (values["ALPACA_API_KEY"] and values["ALPACA_SECRET_KEY"]):
                st.error("Both Alpaca keys are needed.")
                return
            try:
                save_env(values)
            except (ValueError, OSError) as e:
                st.error(f"Not saved: {mask(str(e), values)}")
                return
            st.session_state["form_ver"] = ver + 1
            st.session_state["saved"] = True
            st.rerun()
        if st.session_state.pop("saved", False):
            st.success(f"Saved to {ENV_PATH}.")

    if needs_setup(read_env()):
        st.info("First run: enter your Alpaca keys. They are saved only to the .env file in this folder.")
        settings()
        return
    dash, keys = st.tabs(["Dashboard", "Settings / Keys"])
    with dash:
        st.fragment(run_every="10s")(lifecycle)()
        st.divider()
        st.fragment(run_every="30s")(portfolio)()
        st.divider()
        st.fragment(run_every="30s")(slippage)()
        st.divider()
        st.fragment(run_every="10s")(log_view)()
    with keys:
        settings()


if __name__ == "__main__":   # `streamlit run` runs this file as __main__; tests import it without a page
    main()
