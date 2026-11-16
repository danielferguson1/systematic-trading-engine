# Investor audit: qwen-alpaca-bot

Technical and financial due diligence, run as a loop: audit, fix the worst flaw, verify, re-score.
Question asked every iteration: **would I put real capital into this bot right now, and what stops me?**

Scope: the bot as configured (`SWING = True`, `STRATEGY = "momentum"`, crypto off). ORB, SMA/RSI and crypto are
off and were shown to have no edge; they are audited only where they share code with the live paths.

Verification gate for every iteration (`pip install -r requirements-dev.txt` installs the tools):
- `python -m unittest` (129 tests before the audit, all pass)
- `ruff check .` and `mypy` clean (settings in `pyproject.toml`)
- from iteration 9: `python mutation_check.py`, which switches every money guard off in turn and fails unless a
  test notices each one

## Current investment verdict: INVESTABLE, first rung only (paper now; real money through the staged gates)

After 11 iterations, 2026-11-16. The same verdict was given after iteration 8 and was one step too generous then:
a second pass that took nothing on trust found three more high items (12, 13 and 15 in the table), and for those
three iterations the verdict was CONDITIONAL. They are closed now.

What the verdict rests on:
- Every critical and high shortcoming in the table is closed in code, and each has a test that fails without it.
  That last part is no longer a claim: `mutation_check.py` switches 92 money guards off one at a time, and every
  one is caught (216 tests, from 129). Lint and type checks are clean and reproducible from `requirements-dev.txt`.
- One place sends orders (`submit_order`, inside `send_order`); every order that adds risk passes the kill
  switches and the exposure cap first. No exception can end the trading loop. No key-shaped string in any git
  revision; `.env` was never committed.
- Each change was reviewed by a separate reviewer that did not write it; no critical or high finding is open.

Would I put real capital in today? **No, and not because of a defect on the list.** What stops me:

1. **No track record.** The paper log holds one day of trades. The backtest is honest, but the day-trading edge
   lives inside 2.7 bps of cost a side, and its only measure so far is the backtest's own assumption of 0.1.
2. **The new order paths have not met the real API.** The hard stop, its cancel-and-replace around each trade,
   the duplicate-order refusal and a full liquidation have run only against mocks. A read-only pass against the
   paper API worked; placing orders needs an open market.
3. **Nobody is told if the bot dies** until the owner sets `HEARTBEAT_URL`.

So: run it on paper now, and take it to real money only through "Conditions for real money" at the end of this
file. That is the rung "ready for paper / staged live capital"; it is not a recommendation to fund it.

What the strategy can and cannot promise is unchanged by this audit: day trading QQQ was chosen after the same
rules faded on SPY and lost on IWM, and its out-of-sample record is 2.5 years.

### Starting point (verdict before any fix: NO-GO)

The strategy research was honest and better than most retail bots (costs modelled, out-of-sample split, failed
strategies switched off and documented). The engineering around the money was not fit to hold it:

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
| 7 | HIGH (was MEDIUM) | Costs | Live slippage is never measured against the backtest's assumption. The README says the momentum edge is about 7 bps a day and falls to ~2%/yr at 2 bps a side, so this is the number that decides whether the strategy works live. Replay in iteration 2: break-even is ~2.7 bps a side; each extra 1 bps costs ~4.5%/yr. Raised to **HIGH**. | **fixed in code, iteration 7** (needs live orders to produce a number) |
| 8 | MEDIUM | Quality | No CI, no lint or type-check config; 73 mypy errors and broad `except Exception` blocks unreviewed. | **fixed, iteration 8** (0 type errors; CI written, not yet run) |
| 9 | MEDIUM | Strategy | Momentum on QQQ was picked after the same rules faded on SPY and lost on IWM (selection bias, stated in the README). Out-of-sample record 2.5 years. Swing and momentum were backtested "together" but the live paper record is one week. Not fixable in code: needs a paper track record and a staged capital plan with stop conditions. | **open: cannot be fixed in code.** Gated by the conditions for real money |
| 10 | LOW | Ops | Windows-only (`msvcrt`), runs on a desktop inside OneDrive (SQLite file is cloud-synced; sleep kills the bot). | open, accepted (low). Mitigated by the hard stop, heartbeat and log file |
| 11 | LOW | Security | Clean today: `.env` is git-ignored and was never committed, no key-shaped strings in git history, Telegram token kept out of error text, `paper=True` hard-coded. `ALPACA_PAPER` in `.env` is read by nothing (misleading). No dependency hashes. | **fixed, iterations 7-8** (secrets scrubbed from logs and alerts; `ALPACA_PAPER=false` refused). Dependency hashes: open, low |
| 12 | HIGH | Verification | Found in the re-audit of 2026-11-16. "Verified by passing tests" was itself unverified: with 7 of 74 money guards switched off, every test still passed (among them the exposure cap on swing buys and the refusal to flip after a partly filled close). The lint and type tools were not installed on the machine and not pinned anywhere, so the gate could not be re-run. | **fixed, iteration 9** |
| 13 | HIGH | Risk | Risk settings are never validated. A slip such as `KILL_DAILY_LOSS_PCT = 3` (meant as 3%) switches the daily kill off without a word; `MOMENTUM_STOP_PCT = 3` asks Alpaca for a stop at a negative price, so the position has none. | **fixed, iteration 10** |
| 14 | MEDIUM | Execution | Nothing stops two copies of the bot on one account (a Task Scheduler restart plus a start by hand). Each would cancel the other's stops and close the other's positions. | **fixed, iteration 10** (per folder) |
| 15 | HIGH | Costs | The stop condition this audit sets for day trading (measured slippage above what the backtest can bear) is only a line in a daily message. Unattended, the bot keeps day trading at a measured loss. | **fixed, iteration 11** |
| 16 | LOW | Execution | A stop put back for a day-trading short after a failed close is cancelled as a "stale entry" 10 minutes later and placed again in the same pass. | **fixed, iteration 10** |
| 17 | MEDIUM | Risk | Real money only: the drawdown switch reads a withdrawal as a loss. Withdrawing 20% of the account would liquidate everything. | **closed by a procedure, iteration 10** (README, "Kill switches"); not code |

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

Close-outs and stop-outs were left out at first; the final review caught it and they are measured now (close-outs
against the last price before the close was sent, stop-outs against the stop price).

Re-score: **CONDITIONAL**. Every critical and high item is closed in code and covered by tests. Left: CI and type
errors (8, medium), deployment (10, low), security leftovers (11, low), and the one thing code cannot supply: a
track record (9). Nothing in this audit has yet run against the real Alpaca API.

### Iteration 8 (2026-11-15): lint, type and CI configuration; paper-only guard; first run against the real API.

What changed (`pyproject.toml`, `.github/workflows/ci.yml`, `bot.py`, `metrics.py`, `backtest.py`):
- `pyproject.toml` fixes the gate: `ruff check .` (rules F, E9, B, S110, S113) and `mypy` over all 11 source
  files, `union-attr` off for the SDK's `Model | dict` returns.
- All remaining type errors fixed (73 at the start, 0 now) with annotations and fail-closed defaults; no ignores.
- GitHub Actions workflow: tests, ruff, mypy on a Windows runner. **Not yet run**: nothing was pushed.
- `check_config()` refuses to start if `.env` sets `ALPACA_PAPER` to anything but a true value. The code is
  paper-only (`paper=True` is fixed); the setting can no longer suggest otherwise.

Verified locally: 197 tests pass, `ruff check .` clean, `mypy` reports no issues in 11 files.

Read-only run against the Alpaca paper API (Sunday, market closed; order calls blocked in the script, temp
database, no Telegram), the first contact of the new code with the real API:

| check | result |
|---|---|
| clock through the timeout adapter | 0.5s, market closed |
| account | active, equity about $10,100, margin multiplier 4, shorting enabled |
| `kill_switch()` | no switch; high-water mark stored |
| positions and open orders | 1 swing position (SPY) with a market value, no open orders |
| `loop_once()` with the market closed | completed, placed nothing |
| `reconcile_fills()` (one-day window at the time) | completed, nothing missing |
| unknown `client_order_id` lookup | `APIError` 404 |
| swing daily bars | 310 rows to the last session, no gaps in the 220 the rules need |
| `momentum_prepare()` on a non-session day | refuses ("not a session"), as designed |
| QQQ | tradable and shortable |

Still never run against the real API, because they need an open market and a real order: placing, replacing and
cancelling the hard stop; the duplicate-id refusal; `close_all_positions` per-symbol status codes; the fill
stream.

How often the kill switches would have fired (swing + momentum replayed offline on the cached 2016-10 to 2026-11
data; reproduces the README: swing +8.8%/yr, momentum +12.0%, together +22.0%, max drawdown -18.5%):

| switch | fired |
|---|---|
| daily loss 3% (close-to-close proxy) | 5 days of 2,528: 2018-02-05, 2018-10-11, 2020-02-27, 2020-03-03, 2020-03-18 |
| drawdown 20% | never; the deepest was -18.5%, so the margin is 1.5 points |

So the switches leave the tested behaviour almost untouched and act where the test has nothing to say.

### Final review and exit-criteria audit (ECC `code-reviewer`, whole of `bot.py`)

No critical or high finding. Its verdicts on the exit criteria:

| question | verdict |
|---|---|
| Every order that adds risk goes through `submit_entry` (kill switches, exposure cap) and `send_order` (order id) | PASS. One `submit_order` call in the file, inside `send_order`; 5 entry sites, all through `submit_entry`; closes and cancels only reduce risk |
| No exception can end the trading loop or leave it silently not trading | one gap found: an alert that could not be sent would have ended the loop. Fixed and tested. Startup failures still exit the process (visible, and the heartbeat goes quiet) |
| No hardcoded secrets, none printable | PASS. Pattern scan of HEAD and the last 30 revisions clean; alerts and log lines are scrubbed |
| Any other critical or high defect in `bot.py`, `swing.py`, `momentum.py`, `db.py` | none found |

Its medium and low findings, all fixed and tested in the last commit:
- Fills added by reconciliation were stamped with the time they were found, not the time they filled, which
  could put an exit before its entry in the trade list. They carry the fill time now.
- Reconciliation looked back one day by submission time, so a hard stop sent days earlier and filled while the
  bot was off was missed. It looks back a week now.
- A failing reconciliation silenced the heartbeat while the bot was trading. It is alerted once on its own and
  the heartbeat keeps going.
- The slippage figure left out the 15:50 close-out and stop-outs, the fills likely to slip most. `flatten()` now
  logs side, price and order id, and the stop's order row carries its id and stop price, so both are measured.
- A type fix had turned "account reads no equity" from an error into equity 0, which swing would have read as
  "sell everything". The trading cycle now refuses an account that reads zero.
- A day on which the swing decision was missed is now said out loud at the close-out.

Verified after these: 205 tests pass, `ruff check .` clean, `mypy` clean on 11 files.

Not done: a mutation check (switch off each guard in a scratch copy, confirm a test fails) was started and
stopped by the machine for lack of memory; it produced no result. CI has not run. Review findings left open, all
low: no pagination beyond 500 closed orders a week; `bot.log` and `trades.db` sit in a OneDrive folder; a
`restore_stop` for a momentum short can be swept as a stale entry and is re-placed on the next scan.

## Re-audit, 2026-11-16

A second pass over the whole codebase, starting from the question "is the verdict above earned?". Every claim was
re-run, not read: the gate, the count of order paths (still one `submit_order`, inside `send_order`; closes and
cancels only reduce risk), `.env` untracked. Then the claim "verified by passing tests" was itself put to the test.

### Iteration 9 (2026-11-16): the tests are tested. Shortcoming 12 fixed.

What was wrong:
- `ruff` and `mypy` were installed on none of the three Python installations on the machine and pinned nowhere.
  "Lint and type clean" could not be reproduced until they were installed again (both do pass).
- The mutation check from the first audit never ran to the end. Run now: 74 money guards (kill switches, the entry
  chokepoint, order ids, the hard stop, swing data checks, timeouts, secrets) switched off one at a time in a
  scratch copy. **7 survived**: every test still passed without them.

| guard that could be removed without a test failing | why the tests missed it |
|---|---|
| swing buys go through the exposure cap | no test put a swing buy near the cap |
| a close that filled only in part stops the flip | the path was never run (line not covered) |
| no day-trading order while another is open | the test passed for the wrong reason: a later check raised a similar message |
| a hard stop on the wrong side is replaced | the only test also had the wrong price, which was caught instead |
| bars that start late (no opening minutes) are refused | never run |
| a day that is not a session is refused | never run |
| swing sells go before buys | the test's input happened to be in the right order already |

What changed (`test_momentum.py`, `test_swing.py`, `mutation_check.py`, `requirements-dev.txt`, CI, `README.md`):
- 5 new tests and 3 sharpened ones close all 7, plus the two cases the earlier review left open: a day-trading
  retry that Alpaca refuses as a duplicate, end to end; and a swing buy with the account already near the cap.
- `mutation_check.py` keeps the list of guards and fails if any can be removed unnoticed, or if a guard's line
  has changed and its entry was not updated. It runs in CI after the tests.
- `requirements-dev.txt` pins the lint and type tools; CI installs from it.

No trading code changed in this iteration: none of the 7 guards was broken, they were only unguarded against a
future edit.

Verified: 210 tests pass, `ruff check .` clean, `mypy` clean on 11 files, `python mutation_check.py`: 74 of 74
caught. Coverage of `bot.py` by line: 83%; most of the rest is ORB, SMA/RSI, crypto and the scanner, all off.

Re-score: **CONDITIONAL**. 13 and 15 are high and open.

### Iteration 10 (2026-11-16): no setting can disarm a protection; one bot per folder. Shortcomings 13, 14, 16 fixed.

What changed (`bot.py`, `config.py`, `.gitignore`, `README.md`):
- `check_config()` refuses to start unless `KILL_DAILY_LOSS_PCT` is above 0 and at most 0.2, `KILL_DRAWDOWN_PCT`
  at most 0.5, `MAX_GROSS_EXPOSURE` and `MOMENTUM_SIZE` at most 4, and `MOMENTUM_STOP_PCT` is 0 (off, on purpose)
  or at most 0.2. NaN is refused. The message names the setting and says that 3% is written 0.03.
- `single_instance()` locks the file `bot.lock` at startup. A second copy started from the same folder exits with
  a message. Windows frees the lock when the process ends, however it ends. Limit, stated in the code: it is per
  folder, not per Alpaca account.
- `cancel_stale_entries()` leaves every BUY stop order alone unless it is an ORB entry, so the stop `flatten()`
  puts back for a short after a failed close is no longer cancelled and placed again.
- Shortcoming 17 gets a procedure in the README (reset the high-water mark around a withdrawal), not code:
  reading cash transfers from Alpaca would be new API surface, untestable on paper, for a real-money-only case.

Verified: 213 tests pass (3 new, 2 sharpened), `ruff check .` and `mypy` clean, `python mutation_check.py`: 79 of
79 caught (5 new guards).

Re-score: **CONDITIONAL**. One high item is open: 15.

### Iteration 11 (2026-11-16): day trading stands down on its own measured cost. Shortcoming 15 fixed.

What changed (`bot.py`, `config.py`, `README.md`):
- `day_trading_too_costly()`: true once the filled day-trading orders are clearly more than `SLIPPAGE_STOP_BPS`
  (2.7) worse than the prices they were decided at. 2.7 bps a side is where the replay of iteration 2 has no
  return left. "Clearly": over the latest `SLIPPAGE_STOP_WINDOW` (100) orders, and no fewer than
  `SLIPPAGE_STOP_ORDERS` (40), the average is above the limit by more than two standard errors.
- `momentum_cycle()` asks it at every decision. While it is true the target is flat: a position still open is
  closed by the normal exit (stop cancelled first, close, fill awaited), nothing new is opened, and one alert a
  session says why. The hard stop is kept right as before. Swing is not touched.
- Once tripped it stays tripped (kept in `trades.db`, so across restarts) until the owner moves `SLIPPAGE_SINCE`
  to a new date, which starts a fresh measurement. `SLIPPAGE_STOP_BPS = 0` switches the rule off.
- The daily summary's warning at 1.5 bps over 20 orders stays: it is the early signal, this is the stop.

Independent review (ECC `code-reviewer`, iterations 9 to 11 together): no critical or high finding. It traced the
stand-down through long, short, flat, mid-flip and a failed exit and found no state without a hard stop, ran the
lock against a second handle, and checked four mutation entries against the tests meant to catch them. Its four
medium and three low findings, all fixed and tested in this iteration:
- The first version judged the plain average of the last 40 orders and lifted by itself. The exit it caused was an
  order too, so near the limit it could switch itself back on and flap. Hence "stays tripped" above.
- The same average would trip by luck: an order's figure is mostly the price moving between decision and fill.
  Hence the two standard errors. What this costs: a true cost only a little above the limit is slow to show. If
  one order's noise is around 7 bps (not measured yet), a true cost of 4 bps trips a full window of 100 orders
  about half the time, and 10 bps trips it at 40 orders almost surely.
- `SLIPPAGE_STOP_ORDERS = 40.0` passed the start-up check and would then have failed every decision, exits
  included. Counts must be whole numbers now; `SLIPPAGE_SINCE` must be a date.
- A day-trading size that, with the swing weights, is over `MAX_GROSS_EXPOSURE` passed the start-up check and
  would have had every entry refused. Refused at start-up now.
- README said a withdrawal that fires the daily switch sells nothing; an open day-trading position is closed.
- The lock is taken at byte 0 whatever the lock file holds.

Not taken up: the reviewer's suggestion that the mutation check print which test caught each mutant (it spot-read
the pairs instead; all were caught for the intended reason).

What the stand-down is and is not: an enforced version of the stop condition this audit already set, measured on
the bot's own fills. It is not evidence that slippage is low; the paper log still holds two measured orders. One
large outlier (a stop-out through an overnight gap) can trip it, which is a reason for a human to look.

Verified: 216 tests pass, `ruff check .` and `mypy` clean, `python mutation_check.py`: 92 of 92 caught.

## Conditions for real money

The code trades the paper account only, on purpose. These are the gates I would hold it to before changing that.

**Stage 0, now: paper burn-in.** Before the first session:
1. Create a dead-man check and put its URL in `.env` as `HEARTBEAT_URL` (README, "Heartbeat"). Without it a dead
   bot is silent, and every protection except the 3% hard stop on QQQ needs the bot alive.
2. ~~Push the branch so CI runs once.~~ Done 2026-11-16: the first run on GitHub passed (tests, ruff, mypy, mutation
   check; Windows runner, 6 minutes), run 43866784320 on commit f8a4bd7.

Watch for these in `bot.log` during the first sessions, because no test and no dry run can show them:
- after the first day-trading entry: `hard stop at $... for N` and a matching stop order in the Alpaca dashboard;
- at the next exit or flip: the stop is cancelled first, no order is rejected for held shares;
- at 15:50: the position and its stop are both gone;
- the daily summary carries a `Day-trading slippage` line once orders have filled;
- once, on purpose, with a position open: create the `HALT` file, see everything close, delete it, see trading
  resume.

**Gate to stage 1 (first real money).** All of:
- 60 trading sessions on paper, bot alive at every decision time on at least 57 of them (heartbeat record);
- at least 40 measured day-trading orders, average slippage at or below 1.0 bps a side. Paper fills are kinder
  than real ones (no queue, no market impact), so this is a floor for the real figure, not an estimate of it;
- the bot's decisions on those days equal a replay of `backtest.py` on the same days at 95% of checks or more;
- no unexplained alert, no unprotected position, no duplicate order, no manual repair;
- CI green; the switch to the live endpoint made as a reviewed code change, with keys that can trade but not
  withdraw; Alpaca's day-trading rules for the real account's size confirmed (README, "Notes").

**Stage 1: at most 10% of the intended capital, `MOMENTUM_SIZE = 0.5`, `KILL_DRAWDOWN_PCT = 0.10`,
`SLIPPAGE_STOP_BPS = 1.5`, `SLIPPAGE_SINCE` = the stage's first day, 60 sessions.**
Stop conditions, any one: real slippage above 1.5 bps a side over 40 orders (stop day trading, keep swing);
drawdown switch fires; a duplicate order or an unprotected position. With the settings above the bot stops day
trading by itself once the excess over 1.5 is beyond noise; the plain 40-order average in `report.py` is the
earlier call, and a person's to make.

**Stage 2: 50%, then full size**, each after 60 clean sessions with slippage at or below 1.0 bps.

**Standing kill criterion for the strategy, at any stage:** day trading's trailing 12-month return below zero.
The same rules on SPY went from the paper's results to +1.9%/yr after publication; QQQ can follow.

Not modelled anywhere, and the owner's to weigh: taxes (day trading produces short-term gains only), and that
the "together" figure needs 2x intraday margin.

## Next Self-Generated Prompt

None for code. After iteration 11 the exit criteria are met and the loop stops: no critical or high item is open,
each is held by a test that the mutation check proves, and what still stands between this bot and real money
(track record, the real API, the heartbeat) cannot be closed by editing files.

The next prompt is for the first session with the market open. It places orders on the paper account, so it
needs the owner's go-ahead first:

> With the market open and the bot stopped, run each order path once against the Alpaca paper API with 1 share of
> QQQ: an entry through `submit_entry`; the hard stop placed, then replaced after the quantity changes; the same
> `client_order_id` sent twice (record the exact status code and text of the refusal); `flatten`; and a `HALT`
> with one position open (a halt sells everything, the swing position included; the swing rules buy it back at
> the next 15:45 decision). Compare each result with what the mocks in the tests assume, and fix every
> difference. Then start the paper burn-in of stage 0.

