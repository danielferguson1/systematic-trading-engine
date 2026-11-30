# Systematic Trading Engine (Alpaca, paper)

A rules-based trading engine for US index ETFs, built on Alpaca's paper-trading API. It runs two published
strategies that survived out-of-sample and cost testing, and it ships the risk controls and tests that stop a bug,
a crash or a bad fill from emptying the account.

> **Paper trading only. Not investment advice.** Every performance figure below is a **backtest**. There is no
> live track record in this repository. `bot.py` hard-codes `paper=True` and refuses to start against the live endpoint.

## The problem

Most published intraday strategies stop working after transaction costs, after publication, or both. This project
asks two questions:

1. Which published rules still make money **after realistic costs** and **on data after their publication date**?
2. Can the survivors run unattended so that every failure (crash, stale data, bad fill, duplicate order) leads to
   closing positions, never to opening them?

## What it trades

Defaults in `config.py`:

| Component | Default | Rule |
|---|---|---|
| Intraday momentum, QQQ (`momentum.py`) | **on** | Zarattini, Aziz & Barbon (2024). Every 30 min from 10:00 ET: long above the "noise area" and VWAP, short below both, otherwise flat. Size 1x equity. Flat by 15:50. 3% stop held at the broker |
| Swing, SPY/IWM/DIA (`swing.py`) | **on** | 70% of equity in SPY while SPY is above its 200-day SMA, plus 10% per Connors RSI(2) < 10 dip in SPY, IWM or DIA. Exit at the first close above the 5-day SMA. Decided at 15:45 ET, held overnight |
| Opening-range breakout on stocks in play (`orb.py`) | off | Zarattini, Barbon & Aziz (2023). Rejected: no edge that survives costs and fill assumptions |
| SMA/RSI on a watchlist, with the Qwen news veto (`strategy.py`) | off | Rejected: about zero per trade before costs |
| BTC/USD SMA/RSI on 5-minute bars | off | Rejected: the target is smaller than Alpaca's 0.50% round-trip crypto fee |

## Where the LLM fits (and where it does not)

**Code generates every signal. The LLM never does.** A local Qwen model (`qwen3.5:4b` via Ollama) can only **veto**
a BUY from the SMA/RSI or crypto strategies after reading recent headlines. Both strategies are off by default.
So Qwen is not in the default trading path, and no backtest depends on it.

Design of the veto (`bot.py`, `llm_news_veto`):
- The prompt asks for JSON (`{"veto": bool, "reason": str}`). Any answer without a boolean `veto` raises an error.
- Reasoning ("thinking") is turned off, the model stays loaded between scans, and each call has a 60 s timeout.
- It fails closed: if Ollama is down, slow or returns nonsense, the BUY is skipped and one alert is sent.

Why the LLM is not a signal source: its output cannot be backtested point-in-time (its training data already
contains the "future" of any historical test), it is not deterministic, and on a CPU it takes seconds per call.

## Architecture

```mermaid
flowchart LR
    subgraph Alpaca
        MD[Market data<br/>IEX live 1-min bars<br/>SIP history]
        BR[Paper broker API<br/>orders, positions, fills]
    end
    MD --> SIG[Signal modules<br/>momentum.py, swing.py<br/>pure functions]
    SIG --> LOOP[bot.py loop<br/>wakes each 5-min bar close]
    LOOP --> KILL{Kill switches<br/>daily loss, drawdown,<br/>HALT file}
    KILL -->|clear| GATE[submit_entry<br/>gross-exposure cap,<br/>size sanity check]
    GATE --> SEND[send_order<br/>idempotent client_order_id,<br/>timeouts, safe retries]
    SEND --> BR
    BR -->|fill stream + reconcile| DB[(trades.db<br/>SQLite)]
    DB --> REP[report.py<br/>Sharpe, drawdown, slippage]
    DB --> DASH[dashboard.py<br/>Streamlit, read-only]
    QWEN[Qwen via Ollama<br/>veto only, off by default] -.-> LOOP
```

- **One order path.** There is one `submit_order` call in the code, inside `send_order`. Every order that adds risk
  goes through `submit_entry` first.
- **Same code in backtest and live.** `backtest.py` calls the same `momentum.*` and `swing.*` functions as `bot.py`.
  The rules are not written twice.
- **State in SQLite.** Decisions, orders, fills and kill-switch state persist across restarts.

| Module | Lines | Role |
|---|---|---|
| `bot.py` | 1,874 | Live loop, order handling, risk gates, alerts, reconciliation |
| `backtest.py` | 454 | Replays the live rules: `all`, `swing`, `momentum`, `intraday` |
| `dashboard.py` | 435 | Local Streamlit dashboard (GET requests to Alpaca only) |
| `momentum.py`, `swing.py`, `orb.py`, `strategy.py` | 100–130 each | Signal rules as pure functions |
| `config.py`, `db.py`, `metrics.py`, `report.py` | | Settings, SQLite layer, performance metrics, paper-account report |
| `mutation_check.py` | 219 | Turns off each risk guard in turn and checks that a test fails |
| `test_*.py` | 3,046 | 256 unit tests, offline (Alpaca mocked) |

## Strategy detail

**Intraday momentum (QQQ).** Each morning, sigma(t) is the average absolute move from the open at each minute of the
day, over the last 14 sessions. Upper band = max(open, previous close) x (1 + sigma). Lower band =
min(open, previous close) x (1 - sigma). At 10:00, 10:30, ... 15:30, the target is long if price is above the upper
band and VWAP, short if it is below the lower band and VWAP, otherwise flat. Size = previous equity / today's open,
in whole shares. The position is closed at 15:50, and a 3% GTC stop sits at Alpaca in case the bot is down.

**Swing (SPY, IWM, DIA).** At 15:45 ET, the live price stands in for today's close on dividend-adjusted daily
history. Trend sleeve: 70% SPY while SPY > SMA200. Dip sleeve: 10% per symbol when RSI(2) < 10 and the close is
above its SMA200, sold at the first close above SMA5. Target changes under 5% of equity are not traded, to avoid churn.

## Research and backtest results

The research scripts and the dated log behind every number here are in [`research/`](research/README.md) (data
not included; the fetch scripts download it).

**Method**
- Momentum is tested on about 1M one-minute consolidated-tape (SIP) bars, 2016 to 2026. The backtest reproduces
  the paper's published yearly returns with the paper's sizing (2023: +37.5% vs +37.2% published).
- **Out-of-sample split at publication (May 2024).** The rules were fixed by the paper, so everything after May 2024
  is data the method had not seen.
- **Feed check.** The live bot decides on the free IEX feed. It made the same decision as the SIP tape at 99% of
  checks in a 2-year comparison.
- **Costs.** Momentum: half a 1-cent spread per share plus the SEC fee on sales (about 0.1 bps a side). Swing: 2 bps
  a side. `--cost-bps` stresses both.

**The bot as configured** (`python backtest.py`, 2016-10 to 2026-11, idle cash earns nothing):

| | CAGR | Max drawdown | Worst year | Sharpe |
|---|---|---|---|---|
| Intraday momentum, QQQ | +12.1% | -8.3% | +1.2% (2016, 3 months) | 1.44 |
| Swing | +8.8% | -15.0% | -11.1% (2022) | 0.94 |
| **Combined** | **+22.1%** | **-18.5%** | +4.2% (2022) | **1.75** |
| Combined, after May 2024 only | +21.8% | -7.7% | | 1.72 |
| Buy & hold SPY | +14.9% | -33.8% | -18.2% (2022) | 0.87 |

**Momentum, robustness** (`python backtest.py momentum`, from 2016-01):

| Test | Result |
|---|---|
| QQQ before publication (2016 – May 2024) | +10.8%/yr |
| QQQ after publication (May 2024 – Nov 2026) | **+10.1%/yr**, p ≈ 0.07 |
| After publication, 5x costs | +6.5%/yr |
| After publication, fills one minute late | +7.1%/yr |
| Same rules on SPY / IWM / DIA after publication | +1.9%/yr / loses / about 0 |

**Rejected strategies**

| Strategy | Result |
|---|---|
| ORB on stocks in play (whole market, 2 years of SIP data) | -0.46R to +0.20R per trade after 5 bps/side, depending on how 1-minute bars settle entry vs stop |
| BTC SMA/RSI, 5-minute bars | About $0 per trade before costs; every trade loses after 0.25%/side fees |
| SMA/RSI on large caps | About $0 per trade before costs |

### How to read these numbers

- **Costs decide the result.** Momentum's average traded day earns about 7 bps. The backtest assumes about
  0.1 bps a side. Break-even is about **2.7 bps a side**; at 1 bps the post-publication +10%/yr becomes about
  +7.5%, and at 2 bps about +3%. Live slippage on paper is not yet measured over enough orders. This is why the bot
  stops day trading on its own when measured slippage is clearly above break-even (see Risk controls).
- **The out-of-sample period is short.** 2.5 years, p ≈ 0.07: not significant at 5%.
- **QQQ was selected.** The rules were tested on four ETFs and QQQ is the one that held up. On SPY, the paper's own
  ETF, the edge decayed after publication. Treat the QQQ result as partly a product of that choice.
- **Start date.** The combined table starts in 2016-10 because swing's 200-day SMA needs warm-up. Momentum lost money
  in 2016; from 2016-01 its pre-publication return is +10.8%/yr, not +12.1%.
- **Swing earns less than buy & hold** SPY over this decade. Its value is the lower drawdown and the low correlation
  with intraday momentum (in 2022 swing lost 11% while momentum made 17%).
- **Leverage.** Combined gross exposure reaches about 2x equity intraday (at most 1x overnight).

## Risk controls

| Control | Behaviour |
|---|---|
| Daily-loss kill switch | Equity 3% below the previous close: close intraday positions, no new risk until the next day. Persists across restarts |
| Drawdown halt | Equity 20% below its high-water mark: cancel every order, close every position, write `HALT` |
| Manual halt | Create a `HALT` file: same as the drawdown halt within one loop (≤ 5 min) |
| Gross-exposure cap | An entry that would take long + short exposure above 2.1x equity is refused, not shrunk |
| Broker-side stop | Every momentum position has a 3% GTC stop at Alpaca, re-checked every scan |
| Slippage stand-down | Day trading stops when mean slippage over the last 40–100 orders exceeds 2.7 bps/side by more than 2 standard errors |
| Idempotent orders | One `client_order_id` per decision (date, check, symbol, side). A retry that Alpaca refuses as a duplicate resolves to the existing order |
| Safe retries | Every Alpaca call has a timeout. Only calls that are safe to repeat are retried |
| Fail closed | Unreadable or nonsense account data (equity ≤ 0, NaN) blocks trading. It never liquidates |
| Config validation | The bot refuses to start on out-of-range risk settings (e.g. `3` instead of `0.03`) |
| Single instance | A lock file stops two bots from cancelling each other's stops |
| Paper only | `paper=True` in code; `ALPACA_PAPER=false` is refused |
| Secret hygiene | Every `.env` secret is blanked out of log lines and alerts |
| Dead-man heartbeat | Optional ping URL. An external service alerts when the pings stop |

## Testing and CI

```
python -m unittest        # 256 tests, offline: Alpaca is mocked, no keys needed
python -m ruff check .
python -m mypy
python mutation_check.py  # turns off each risk guard in turn; fails unless a test notices
```

GitHub Actions runs all four on every push (`.github/workflows/ci.yml`). `mutation_check.py` tests the tests: it
switches off each kill switch, cap, stop and data check in a temporary copy, and fails if no test catches it.

## Setup

Requirements: **Windows** (`bot.py` uses `msvcrt` for the quit key), Python 3.15 (the CI version), a free Alpaca
paper account. Ollama is optional (only for the disabled SMA/RSI and crypto strategies).

```
git clone https://github.com/<your-user>/<repo>.git
cd <repo>
pip install -r requirements-dev.txt
copy .env.example .env      # then edit .env
```

`.env` (placeholders, never commit real keys; `.env` is git-ignored):

```
ALPACA_API_KEY=your_paper_api_key
ALPACA_SECRET_KEY=your_paper_secret_key
ALPACA_BASE_URL=https://paper-api.alpaca.markets
ALPACA_PAPER=true
# optional
QWEN_MODEL=qwen3.5:4b
OLLAMA_BASE_URL=http://localhost:11434
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
HEARTBEAT_URL=
```

Run, in this order:

```
python -m unittest              # 1. tests
python backtest.py              # 2. backtest the configured bot (downloads ~1M minute bars)
python backtest.py momentum --cost-bps 1   #    stress day-trading costs
python bot.py                   # 3. paper trading; must run 10:00-15:50 ET; press q to stop
python report.py --period 1M    # 4. paper results, slippage vs the 2.7 bps break-even
```

Full operating detail (every setting, dashboard, kill-switch procedures, unattended running): [`docs/OPERATIONS.md`](docs/OPERATIONS.md).

## Limitations and failure modes

- **Data.** Live decisions use the free IEX feed (one exchange); the backtest uses the consolidated tape. They agreed
  at 99% of checks, not 100%.
- **Execution.** Market orders. The backtest's cost model is optimistic for a retail account. Partial fills and queue
  position are not modelled. An overnight gap can jump the 3% stop. Swing positions have no broker-side stop.
- **Infrastructure.** It runs on a home PC. If the PC sleeps or the process dies, the kill switches and the 15:50
  close-out stop working; the heartbeat only alerts.
- **Statistics.** Short out-of-sample period, several strategies and ETFs tried (multiple testing), one
  decade of mostly rising markets.
- **LLM veto.** Seconds of latency on CPU, non-deterministic answers, possible false vetoes from misread headlines.
  It fails closed, so a failure costs trades, not money. It cannot be backtested.
- **Accounting.** The drawdown switch reads a withdrawal as a loss (procedure in `docs/OPERATIONS.md`).
- **Regulation.** Day-trading rules for small accounts depend on how the broker applies FINRA's 2026 changes.

## References

- Zarattini, C., Aziz, A. & Barbon, A. (2024). *Beat the Market: An Effective Intraday Momentum Strategy for S&P500 ETF (SPY).*
- Zarattini, C., Barbon, A. & Aziz, A. (2023). *A Profitable Day Trading Strategy for the U.S. Equity Market.*
- Connors, L. & Alvarez, C. (2008). *Short Term Trading Strategies That Work* (RSI(2)).
