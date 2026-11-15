# Investor audit: qwen-alpaca-bot

Technical and financial due diligence, run as a loop: audit, fix the worst flaw, verify, re-score.
Question asked every iteration: **would I put real capital into this bot right now, and what stops me?**

Scope: the bot as configured (`SWING = True`, `STRATEGY = "momentum"`, crypto off). ORB, SMA/RSI and crypto are
off and were shown to have no edge; they are audited only where they share code with the live paths.

Verification gate for every iteration (no CI exists yet):
- `python -m unittest` (baseline before the audit: 129 tests, all pass)
- `ruff check --select F,E9,B,S110,S113` clean on the files touched
- `mypy --ignore-missing-imports --disable-error-code union-attr` error count does not grow (baseline: 23). The
  SDK types every return as `Model | dict`, which adds ~50 `union-attr` reports that say nothing about this code.

## Current investment verdict: NO-GO

Baseline, 2026-11-15, before any fix. The strategy research is honest and better than most retail bots (costs
modelled, out-of-sample split, failed strategies switched off and documented). The engineering around the money is
not yet fit to hold it:

- The two live strategies are exempt from every loss limit in the code. Nothing stops the account at any loss.
- A day-trading position of 100% of equity has no stop at the broker. If the PC sleeps, the process dies or the
  network drops, the position is unmanaged, possibly overnight.
- One hung HTTP call freezes the whole bot: the Alpaca SDK sends requests with no timeout.
- The paper track record is one week.

## Critical shortcomings (ranked)

Severity: CRITICAL = can lose a large part of the account with no human in the loop. HIGH = likely to cost money or
hide a failure. MEDIUM / LOW = should be fixed before scaling.

| # | Sev | Area | Shortcoming | Status |
|---|---|---|---|---|
| 1 | CRITICAL | Risk | No account-level kill switch. `DAILY_LOSS_PCT` only blocks ORB/SMA/crypto entries; momentum and swing (the only live strategies) ignore it. No max-drawdown stop, no manual emergency stop. | **fixed, iteration 1** |
| 2 | CRITICAL | Risk | Momentum holds up to 100% of equity in QQQ with no stop order at the broker; its exits are checked every 30 minutes by the bot only. Bot down = unprotected position, held overnight if the close-out is missed. | **fixed, iteration 2** |
| 3 | HIGH | Execution | Alpaca SDK calls have no HTTP timeout (`alpaca/common/rest.py` passes none to `requests`). A stalled connection blocks the single-threaded loop forever: no decisions, no close-out, no alert. No retry on connection errors either (the SDK retries only 429/504). | **fixed, iteration 3** |
| 4 | HIGH | Risk | No cap on gross exposure or check of buying power. Swing (up to 100%) plus momentum (100%) is 2x by design; nothing enforces even that, and an order size is never sanity-checked against equity before it is sent. | **fixed, iteration 4** |
| 5 | HIGH | Execution | Entry orders use random `client_order_id`s. A submit that times out after Alpaca accepted it can be sent twice within the retry window; nothing at the broker rejects the duplicate. Also (found in iteration 3): the SDK re-sends POSTs on a 504 reply, and bracket, crypto and stop orders carried no id at all. | **fixed, iteration 5** |
| 6 | HIGH | Observability | No heartbeat: if the process dies or hangs, nothing tells the operator (Telegram only reports a clean stop). No log file, console output only. The fill websocket can die silently. | **fixed, iterations 6-7** |
| 7 | MEDIUM | Costs | Live slippage is never measured against the backtest's assumption. The README says the momentum edge is about 7 bps a day and falls to ~2%/yr at 2 bps a side, so this is the number that decides whether the strategy works live. Replay in iteration 2: break-even is ~2.7 bps a side; each extra 1 bps costs ~4.5%/yr. Raised to **HIGH**. | **fixed in code, iteration 7** (needs live orders to produce a number) |
| 8 | MEDIUM | Quality | No CI, no lint or type-check config; 73 mypy errors and broad `except Exception` blocks unreviewed. | open |
| 9 | MEDIUM | Strategy | Momentum on QQQ was picked after the same rules faded on SPY and lost on IWM (selection bias, stated in the README). Out-of-sample record 2.5 years. Swing and momentum were backtested "together" but the live paper record is one week. Not fixable in code: needs a paper track record and a staged capital plan with stop conditions. | open |
| 10 | LOW | Ops | Windows-only (`msvcrt`), runs on a desktop inside OneDrive (SQLite file is cloud-synced; sleep kills the bot). | open |
| 11 | LOW | Security | Clean today: `.env` is git-ignored and was never committed, no key-shaped strings in git history, Telegram token kept out of error text, `paper=True` hard-coded. `ALPACA_PAPER` in `.env` is read by nothing (misleading). No dependency hashes. | open (minor) |

## Iteration log

### Iteration 1 (2026-11-15): account-level kill switches. Shortcoming 1 fixed.

What changed (`bot.py`, `config.py`, `db.py`, `README.md`):
- `kill_switch()` runs first in every loop. Daily loss kill at 3% (`KILL_DAILY_LOSS_PCT`), sticky for the New York
  day in `trades.db`. Drawdown halt at 20% below the high-water mark (`KILL_DRAWDOWN_PCT`), confirmed by a second
  account read 5 seconds later, then a `HALT` file. A `HALT` file made by hand is the manual emergency stop.
- `halt_account()` cancels every order and closes every position, and repeats for any position left without an
  order of its own. `close_intraday()` closes intraday positions at once under the daily kill, on every loop.
- `submit_entry()` is the only path for orders that add risk (5 call sites); it refuses while a switch is on.
  Sells, closes and protective stops are never blocked, except that no stop is placed during a halt.
- Nonsense account data (equity <= 0, NaN) raises and is retried; it never liquidates.
- The main-loop body moved to `loop_once()` so the wiring is testable.

Verified: 152 tests pass (23 new: `test_kill.py`, plus cases in `test_swing.py` and `test_momentum.py`), covering a
flash crash between scans, one bad read, sticky daily kill across recovery and restart, manual halt and resume,
refused and timed-out liquidation, per-symbol retry, the chokepoint, swing exits under the kill. Lint gate clean.
mypy 72 (baseline 73).

Independent review (ECC `code-reviewer`, separate context): no critical or high findings; 3 medium and 3 low, all
fixed in this iteration (the kill no longer consumes the once-a-day close-out flag, so the real close-out and daily
summary still run; two-read confirmation before a halt; per-symbol liquidation retry; high-water mark reset on
every halt; no stop placed during a halt).

Not verified: behaviour against the real Alpaca API (whether closes sent after hours queue, the status codes
`close_all_positions` returns per symbol).

Re-score: still **NO-GO**. Shortcoming 2 is critical and open: the largest position the bot takes has no stop at
the broker.

### Iteration 2 (2026-11-15): hard stop at the broker for the momentum position. Shortcoming 2 fixed.

What changed (`bot.py`, `momentum.py`, `backtest.py`, `config.py`, `README.md`):
- `ensure_momentum_stop()` keeps exactly one GTC stop order at Alpaca for the whole position, `MOMENTUM_STOP_PCT`
  (3%) from the average entry price. It runs on every 5-minute scan and after every trade. A stop on the wrong
  side, for the wrong quantity or at an old price is replaced. If the price is already past the stop the position
  is closed. With no position, a stop left behind is cancelled (it would open a new position when hit).
- `momentum_trade()` cancels the stop before it closes or flips, waits for the entry fill, then places the new
  stop. If a step fails, the stop is put back in the same pass, and the failed step is what gets reported.
- The stale-entry sweep and the close-out no longer treat a short's stop (a BUY order) as a pending entry.
- The same stop is in `backtest.simulate_momentum`, checked on every 1-minute close between decisions.

Evidence for the distance (replayed offline on the 2016-2026 QQQ 1-minute bars cached by the earlier research):

| hard stop | return/yr, all | return/yr, after publication | max drawdown |
|---|---|---|---|
| none | +10.6% | +10.1% | -8.3% |
| 1% | +10.5% | +9.2% | -8.3% |
| 2% | +10.3% | +10.0% | -9.6% |
| **3%** | **+10.5%** | **+10.1%** | **-8.3%** |

The stop does not improve the backtest and is not meant to: differences are noise. 3% was chosen because it leaves
the tested result where it was and caps the loss on one position when the bot is down. The README's +12.1%/yr
(from 2016-10) reproduces as +11.9% without and +11.8% with the stop.

New finding from the same replay, added to shortcoming 7: the strategy breaks even at about 2.7 bps of cost per
side. The backtest assumes about 0.1 bps (half a cent on a ~$500 share).

| cost per side | return/yr, all | after publication |
|---|---|---|
| Alpaca model (~0.1 bps) | +10.5% | +10.1% |
| 0.5 bps | +9.8% | +8.8% |
| 1 bps | +7.5% | +6.5% |
| 2 bps | +3.0% | +2.2% |
| 3 bps | -1.4% | -2.1% |

Verified: 165 tests pass (13 new), including long and short stops, quantity and price changes, flip, failed exit,
orphaned stop, wrong-side stop, a flash crash between two checks in the backtest. Lint gate clean, type gate 23.

Independent review (ECC `code-reviewer`): 1 high (a stop left behind after the position was closed elsewhere
could open a new position), 3 medium, 3 low. All fixed and tested in this iteration.

Known limits: the backtest checks 1-minute closes, the real stop also triggers on a spike inside a minute. A gap
at the open fills at the open, not at the stop. Swing positions still have no stop at the broker (by design: the
published rules have none, and they are unlevered index ETFs).

Not verified: against the real Alpaca API (order replacement timing, GTC stop behaviour overnight).

Re-score: **NO-GO**, but no critical item is open. Four high items remain; the next one can freeze the bot.

### Iteration 3 (2026-11-15): HTTP timeouts and safe retries. Shortcoming 3 fixed.

What changed (`bot.py`, `config.py`):
- `_Timeout`, an HTTP adapter mounted on the session of all five Alpaca clients, gives every request a
  (connect 5s, read 30s) timeout (`HTTP_TIMEOUT`). A hung call now raises, the main loop alerts and retries in 60s.
- Retry policy at the same layer: a request that never reached Alpaca is retried for any method; one that was sent
  and got no reply is retried only for GET. An order, close or cancel is never re-sent blind.
- The mount uses the SDK's private `_session`. If a future SDK drops it, the bot fails at import, and a test fails.

Verified: 170 tests pass (5 new). One test runs a real local server that accepts connections and never answers:
the POST raises `ReadTimeout` in 0.3s and was sent once. Another drives `main()` through two timeouts: one alert,
60s retries, loop alive. Lint and type gates unchanged.

Found while reading the SDK, moved to shortcoming 5: the SDK itself re-sends any request, POST included, on a 504
reply. An order without a `client_order_id` can therefore be placed twice by the SDK.

Not verified: against the real Alpaca API.

Re-score: **NO-GO**. No critical item open; exposure cap, duplicate orders, heartbeat and slippage remain high.

### Iteration 4 (2026-11-15): gross exposure cap at the entry chokepoint. Shortcoming 4 fixed.

What changed (`bot.py`, `config.py`, `README.md`):
- `submit_entry(request, price)` now reads equity and all positions from Alpaca before every entry and refuses
  the order if positions (long plus short, at market value) plus the order would exceed `MAX_GROSS_EXPOSURE`
  (2.1) x equity. 2x is the design and the backtest; 0.1 is room for the day's drift.
- An order whose quantity or price is zero, negative, NaN or infinite is refused.
- Fail closed: if the account read fails, or Alpaca leaves a number out, nothing is sent. A refused entry raises
  into the caller's existing alert path; the order is never shrunk to fit.
- All five entry call sites pass the price they decided on.

Verified: 174 tests pass (4 new): inside and just outside the cap, shorts counted, a 10x sizing bug refused,
not-an-order inputs, unreadable or incomplete account. Lint and type gates unchanged.

Known limit (in the code as a `shortcut:` comment): the cap counts booked positions, not entries sent seconds
earlier that Alpaca has not booked yet. One pass sends at most about 1x equity of those.

Review: the changes of iterations 3 and 4 are reviewed together with iteration 5 (same function).

Re-score: **NO-GO**. Duplicate orders, heartbeat and slippage measurement remain high.

### Iteration 5 (2026-11-15): idempotent order placement. Shortcoming 5 fixed.

What changed (`bot.py`):
- `send_order()` wraps every `submit_order` (entries through `submit_entry`, protective stops, swing sells). It
  gives the order a `client_order_id` if the caller named none, so the SDK's own re-send on a 429/504 reply is
  refused by Alpaca as a duplicate.
- Momentum and swing entry ids are now fixed per decision: `mom-<day>-<check minute>-<side>` and
  `swg-<day>-<symbol>-<side>`. The bot's retry after a lost reply sends the same id.
- Alpaca's duplicate refusal (422, "client_order_id must be unique") is answered with the order already there.
  If that order ended cancelled, rejected or expired, it raises instead of re-sending the decision under a new id.
- Closes (`close_position`, `close_all_positions`) are DELETE requests on the position: repeating one closes
  nothing twice.

Verified: 180 tests pass (6 new): id set once and kept on a re-send, duplicate resolved to the existing order,
dead duplicate raises, other refusals propagate, a retried momentum check reuses its id and the next check gets a
new one, stops carry ids. Lint and type gates unchanged.

Not verified: the exact status code and wording of Alpaca's duplicate refusal (taken from its API documentation
as recalled; if it differs, the refusal is raised and alerted, which is the safe direction).

Re-score: **CONDITIONAL**. Every item that could lose money without a human noticing a broken *order* is closed.
What is left is that a broken *bot* can still go unnoticed (6), and the number the strategy lives or dies by is
not measured (7).

### Review of iterations 3-5 (ECC `code-reviewer`), fixed in the iteration 6 commit

No critical or high findings. Three medium, all fixed and tested:
- The retry policy would have swallowed a 429 reply carrying `Retry-After` before the SDK's own back-off saw it.
  `respect_retry_after_header=False` now.
- `send_order` returned whatever order held a duplicate id. It now raises unless that order is live and has the
  same symbol, side and quantity (a same-day second swing buy, or a momentum top-up after a partial fill, is
  alerted instead of being passed off as placed).
- A hung GET could stall the loop about 90s; one read retry now (about 60s).

Low, not changed: once swing is fully invested, an equity drop of about 5% while momentum is still held can make
the 2.1x cap refuse a swing buy. The 3% daily kill fires first. Reviewer's untested cases still open: a momentum
retry driven through the duplicate path end to end; swing at 1x plus momentum near the cap.

### Iteration 6 (2026-11-15): heartbeat, log file, stream watchdog. Shortcoming 6 fixed.

What changed (`bot.py`, `config.py`, `.gitignore`):
- `heartbeat()`: after each loop pass that worked, pings `HEARTBEAT_URL` from `.env` (a dead-man check such as
  healthchecks.io). No URL: the bot says so at startup. A failed ping is swallowed and never prints the URL.
- All output goes through a logger to the console and a rotating, time-stamped `bot.log` (`setup_logging`).
  Tracebacks of loop errors are logged once.
- A dead fill-stream thread is alerted and restarted (`start_stream`).
- A loop error that lasts is alerted again every `ERROR_REALERT_MIN` (30) minutes (`report_loop_error`).

Verified: 185 tests pass (5 new in `MainLoop`). Lint clean. Type gate 16 (was 23: `state` is now annotated).

Independent review (ECC `code-reviewer`), fixed in the iteration 7 commit: 1 high, 4 medium.
- High: the stream watchdog could not see the failure it was written for. The SDK reconnects inside the thread,
  so the thread never dies while fills go missing. Fixed at the root: `reconcile_fills()` compares Alpaca's
  closed orders of the last day with `trades.db` on every pass and adds what is missing.
- Medium: secrets quoted in exception text (the Alpha Vantage key in a URL) could reach `bot.log` and Telegram.
  `scrub()` now blanks every `.env` secret out of every alert and log line.
- Medium: an error that came and went was alerted on every return. Now at most every 30 minutes.
- Medium: the SDK's own warnings did not reach `bot.log`. They do now.
- Medium: a test that proved nothing about the real stream. Replaced by the reconciliation tests.
- Low, fixed: heartbeat timeout and redirects; a stream restart that fails no longer holds up trading.
- Low, not changed: `bot.log` sits in the OneDrive folder, where a sync lock can block log rotation (logging
  swallows the error; trading is not affected).

Owner action: `HEARTBEAT_URL` is not set in `.env`. Until it is, a dead bot is silent (README, "Heartbeat").

Re-score: **CONDITIONAL**. Open: 7 (slippage measurement, high), 8 (CI), 9 (track record), 10, 11.

### Iteration 7 (2026-11-15): live slippage measured against the backtest. Shortcoming 7 fixed in code.

What changed (`metrics.py`, `db.py`, `bot.py`, `report.py`, `config.py`, `README.md`):
- `metrics.slippage(orders, fills)`: per filled order, quantity-weighted fill price against the price the bot
  decided at, in bps, positive = cost. `db.priced_orders()` supplies the momentum and swing orders that have a
  decision price.
- `report.py` prints it for day trading and swing next to the backtest's sensitivity.
- The daily summary carries the average of the last 20 day-trading orders and warns above `MAX_SLIPPAGE_BPS`
  (1.5 bps a side; the backtest assumes ~0.1 and has no edge left at ~2.7).
- `reconcile_fills()` (above) keeps the fills this depends on complete.

Checked against the real paper log (`trades.db`, read-only): partial-fill events carry per-event quantities
(14 + 1 = 15 shares; 4 + 0.3881 + 5 = 9.3881), so the quantity-weighted average is right. The log holds one
day-trading entry (about -6 bps, in the bot's favour) and one swing buy (about +2 bps): two orders, no evidence.

Verified: 196 tests pass (11 new since iteration 6). Lint clean. Type gate 16.

Known limit: close-outs (15:50, kill switch) are market orders with no decision price and are not in the figure.
They are about half of the day-trading sides. The entry and rule-exit sides are measured.

Re-score: **CONDITIONAL**. Every critical and high item is closed in code and covered by tests. Left: CI and type
errors (8, medium), deployment (10, low), security leftovers (11, low), and the one thing code cannot supply: a
track record (9). Nothing in this audit has yet run against the real Alpaca API.

## Next self-generated prompt

**Iteration 8: CI, lint and type configuration, zero type errors; security leftovers (shortcomings 8 and 11).**

1. `pyproject.toml`: ruff (rules F, E9, B, S110, S113) and mypy (`union-attr` off for the SDK's `Model | dict`
   returns, missing imports ignored) so the gate is one command each, the same locally and in CI.
2. Fix the 16 remaining mypy errors properly (annotations, a real bug if one hides there), not with ignores.
3. GitHub Actions workflow: on push and pull request, install `requirements.txt`, run `python -m unittest`,
   `ruff check`, `mypy`. Windows runner (the bot imports `msvcrt`).
4. `ALPACA_PAPER` in `.env` is read by nothing. Make it honest: the bot refuses to start if it is set to anything
   but a true value, saying that live trading is not supported by this code.
5. Then run one read-only pass against the Alpaca paper API with the market closed (clock, account, kill switch,
   fill reconciliation: nothing that places an order) and record what the real API returned.

