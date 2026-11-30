# Strategy research log (2026-11-06 .. 2026-11-07)

The research that chose the bot's strategies and rejected the others. Goal: find a strategy that makes money after
costs and holds up on data it wasn't tuned on (ORB: year 1 = train, Nov 2024 - Nov 2025; year 2 = test, Nov 2025 -
Nov 2026; published rules: the data after their publication date).

The scripts are kept as they were run, so the numbers below can be traced to code. The data is not included
(about 1 GB): the `fetch_*.py` scripts download it from Alpaca into subfolders of this folder (`sip/`, `daily/`,
`intraday/`, `btc/`), using the keys in the repo's `.env`. Run every script from this folder, e.g.
`python fetch_1m_etf.py intraday` then `python btm.py intraday`. This is a dated log: parameters mentioned in an
older entry may since have changed in the bot.

## 2026-11-06: first pass
- `research.py bars2y.pkl`: the current strategy and three published ones on 17 large caps / ETFs
  (2 years of IEX 5-minute bars). Results: current rules ~$0/trade before costs (93 trades); opening-range
  breakout (ORB) on large caps, SPY/QQQ noise-area momentum and first-half-hour momentum all lose after costs.
- The ORB paper (Zarattini, Barbon & Aziz 2023) says the edge is in "stocks in play" (top 20 by
  relative opening volume out of the whole market), so the next test uses the whole market (SIP data).

Whole-market ORB data: `python -u fetch_sip.py sip` (daily bars for ~12,700 stocks, the 9:30 bar of ~1,400 eligible
stocks per day, full-day bars of the top 40; resumable), then `python eval_sip.py sip`.

## Results (2026-11-06): whole market, SIP, 513 days, top 20 stocks in play per day
Net R per trade after 5 bps/side. "worst"/"best" = the two ways to settle a minute that hits both entry and stop.

| variant (1-minute bars) | train worst | train best | test worst | test best |
|---|---|---|---|---|
| paper: stop 0.10 ATR | -0.57 | +0.08 | -0.46 | +0.20 |
| stop 0.25 ATR | -0.16 | +0.01 | -0.12 | +0.01 |
| stop 0.50 ATR | -0.04 | -0.02 | +0.01 | +0.03 |
| stop at opening-range low/high | -0.02 | -0.02 | +0.02 | +0.02 |
| paper, 10 bps/side | -0.90 | -0.24 | -0.74 | -0.07 |

Reading: the only variant that could be positive (0.10 ATR stop) depends on sub-minute fill order and on costs
under ~5 bps/side; wider stops that don't depend on fill order show no edge (about 0R). Consistent with the
"gross reproduced, net zero" replication. Not built into the bot.
Files: eval_1m.py (1-minute), eval_sip.py / diag.py (5-minute), sip/inplay1m.pkl, sip/candidates.pkl.

## 2026-11-07: why the bot lost money, and what replaced it (now the bot's default, SWING = True)
- `btc_check.py btc`: the bot's BTC rules (5-minute SMA/RSI, 1.5/3 ATR) through its own backtest, 2 years. Gross
  +$15 (year 1) / -$39 (year 2); at Alpaca's 0.25% taker fee per side every year-2 trade lost (0% wins): the
  ~0.45% target is below the 0.50% round-trip fee. Crypto is now off (TRADE_CRYPTO), and a cost gate blocks it.
- `orb_costfilter.py sip`: ORB at the bot's sizing ($1,000 cap, account $10k): -$7,060 (worst fills) to +$8,152
  (best fills) in the test year. Skipping trades whose costs are a big share of the risk doesn't help robustly.
  ORB is now off (STRATEGY = "none").
- `fetch_daily.py daily` + `daily_research.py daily`: 16 ETFs, daily, 2016-2026 (Alpaca SIP, dividend-adjusted).
  Published rules, published parameters, all post-publication; H1 = 2017-2021, H2 = 2022-2026.

| 2017-01 .. 2026-11, 2 bps/side, cash in BIL | CAGR | max DD | H1 CAGR | H2 CAGR |
|---|---|---|---|---|
| buy & hold SPY | +14.6% | -33.8% | +18.3% | +10.9% |
| SPY > 200-day SMA, else BIL | +11.2% | -19.3% | +14.4% | +8.0% |
| Connors RSI(2), SPY/QQQ/IWM/DIA (12% invested) | +5.0% | -10.5% | +2.5% | +7.7% |
| Faber 10-month SMA, SPY | +8.5% | -24.7% | +13.1% | +4.0% |
| GTAA-5 | +6.3% | -7.8% | +7.8% | +4.8% |
| GEM dual momentum | +8.8% | -33.8% | +11.0% | +6.5% |
| turn of the month | +4.7% | -9.3% | +4.5% | +4.9% (not robust to a 1-day lag) |

- `daily_combo.py daily`: RSI(2) trades: 335, +0.42% each (t = 4.29), 72% wins, 3.5 days; a day in a dip trade
  earned 2.3x an average uptrend day. Fixed trend/dip splits all have Sharpe ~0.74 (vs BIL): the split trades
  return for drawdown. SPY overnight (close->open) +10.4%/yr vs intraday +3.8%/yr: why intraday-only rules start
  behind.
- `swing_1545.py`: deciding and trading at 15:45 with the live price (2 years of 5-minute bars) vs at the close:
  same CAGR (+6.1%), total return 0.14% apart.
- Built: swing.py (70% SPY trend + 4 x 7.5% RSI(2) dips), `python backtest.py` in the bot: +9.0%/yr, max DD
  -15.2%, worst year -11.3% (2016-10 .. 2026-11, cash earns 0; SPY +14.9%, -33.8%, -18.2%).

## 2026-11-07: day trading - "Beat the Market" intraday momentum (Zarattini, Aziz & Barbon 2024)
`fetch_1m_etf.py intraday` / `fetch_1m_etf2.py intraday IWM,DIA`: 1-minute SIP bars, regular session (Alpaca calendar),
2016-01 .. 2026-11-06. `btm.py intraday`: the paper's rules (noise area from the 14-day average move from the open,
decisions at HH:00/HH:30 from 10:00, long above max(UB, VWAP), short below min(LB, VWAP), flat at the close; size 1x or
min(4, 2%/14-day vol)). Replication of the paper's yearly returns (its sizing and costs): 2016 -12.6% (paper -12.8%),
2019 +7.3 (+6.9), 2022 +25.8 (+24.4), 2023 +37.5 (+37.2), 2024 +31.7 (+32.2), Jan 2025 -1.1 (-1.2).
`btm_robust.py intraday`: same rules on other ETFs, cost and latency stress, IEX vs SIP signals.

| 1x (no borrowing), Alpaca costs, flat 15:50 | before publication (2016-01 .. 2024-05) | after (2024-05-10 .. 2026-11) |
|---|---|---|
| SPY (the paper's ETF) | +5.6%/yr, Sharpe 0.89 | +1.9%/yr, Sharpe 0.36 (t 0.56); 1 bp/side: -1.6% |
| QQQ | +11.1%/yr, Sharpe 1.38, max DD -8% | +10.1%/yr, Sharpe 1.14 (t 1.80), max DD -8% |
| QQQ at 1 bp/side / 2 bp/side | +8.2% / +3.7% | +6.5% / +2.2% |
| QQQ, fills 1 min late | +10.5% | +7.1% |
| IWM | -3.8%/yr (2020: -31.6%) | -6.6%/yr |
| DIA | -0.5%/yr | +1.1%/yr |
| equal weight of all four | +3.1%/yr | +1.5%/yr |

QQQ: positive in 10 of 11 calendar years; trades on 59% of days, 44% of those win, +7 bps per traded day; both sides
profitable in both periods. IEX (free feed) signals match SIP at 99% of checks (QQQ +12.4% vs +11.1%/yr). Reading: a real
but narrow effect (QQQ, weaker SPY; the paper's futures FAQ also shows Nasdaq strong and Russell weak); the paper's own
SPY edge faded after publication, so decay is the main risk.
Built into the bot 2026-11-07 (momentum.py, STRATEGY = "momentum", QQQ, 1x; QQQ removed from the swing dips). The bot's
own `python backtest.py momentum` reproduces the table above (after publication +10.1%/yr, Sharpe 1.14, max DD -8.3%);
`python backtest.py` (swing + momentum on one account): +22.1%/yr, max DD -18.5%, every calendar year positive
(2016-10 .. 2026-11). Replaying 2026-11-06 through the live code on IEX data gave the backtest's decision at 12 of 12
checks.

## Built into the bot (2026-11-06), STRATEGY = "orb" in config.py (off since 2026-11-07)
- Ranks at 9:35 with IEX volume (the free live feed). On 2026-11-06 only 6 of its 19 picks were in the SIP top 20,
  so live picks differ from what was researched; orb_report.py measures how that and real fills turn out.
- Ranking at 9:50 with free (15-min-old) SIP data instead was tested (eval_late.py): ~77% of names have already
  triggered by then, ~2 trades/day remain, results no better. Not used.
