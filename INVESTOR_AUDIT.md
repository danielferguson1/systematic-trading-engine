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
| 5 | HIGH | Execution | Entry orders use random `client_order_id`s. A submit that times out after Alpaca accepted it can be sent twice within the retry window; nothing at the broker rejects the duplicate. | open |
| 6 | HIGH | Observability | No heartbeat: if the process dies or hangs, nothing tells the operator (Telegram only reports a clean stop). No log file, console output only. The fill websocket can die silently. | open |
| 7 | MEDIUM | Costs | Live slippage is never measured against the backtest's assumption. The README says the momentum edge is about 7 bps a day and falls to ~2%/yr at 2 bps a side, so this is the number that decides whether the strategy works live. Replay in iteration 2: break-even is ~2.7 bps a side; each extra 1 bps costs ~4.5%/yr. Raised to **HIGH**. | open |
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

## Next self-generated prompt

**Iteration 5: idempotent order placement (shortcoming 5).**

Two ways an order can be placed twice today: (a) the SDK re-sends any request, POST included, on a 504 or 429
reply, and Alpaca only rejects the copy if it carries the same `client_order_id`; bracket, crypto and stop orders
carry none. (b) Momentum and swing entries use a random id suffix, so the bot's own retry 60s after a lost reply
sends a new id; today only the position check on the next pass stands between that and a double position.

1. Give every order the bot sends a `client_order_id`, set at the chokepoint if the caller gave none, so an
   SDK-level re-send is always rejected by Alpaca as a duplicate.
2. Make the momentum and swing entry ids deterministic per decision: momentum = day + check minute + side,
   swing = day + symbol + side. A second submit for the same decision is then refused by Alpaca itself.
3. Treat Alpaca's duplicate-id rejection as "already placed", not as a failure to alert on: find the existing
   order and carry on with it.
4. Tests: SDK-style double submit of the same request object carries the same id; a retried momentum check and a
   retried swing symbol reuse their ids; different checks, sides and days get different ids; a duplicate
   rejection resolves to the existing order; protective stops and closes get ids too.
