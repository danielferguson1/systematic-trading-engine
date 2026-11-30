"""ORB: does skipping trades whose round-trip cost is a large share of the planned risk help? And what the bot's
sizing ($1000 cap per position) means in dollars per year."""
import numpy as np
import eval_1m as E

SPLIT = E.SPLIT
for fill in ("worst", "best"):
    t = E.run(fill=fill)
    t["cost_R"] = 2 * 5 / 1e4 / t.risk_pct
    t["usd"] = t.R * 1000 * t.risk_pct          # bot sizing: $1000 position (the cap always binds), P&L = R x risk
    for half, x in (("train", t[t.date < SPLIT]), ("test", t[t.date >= SPLIT])):
        print(f"{fill} {half}: n={len(x)} avgR {x.R.mean():+.3f} | median stop {x.risk_pct.median():.2%} of price | "
              f"median risk ${1000 * x.risk_pct.median():.2f} | $/yr at the bot's sizing {x.usd.sum():+,.0f}")
        for max_cost in (0.30, 0.15, 0.10):
            y = x[x.cost_R <= max_cost]
            tt = y.R.mean() / (y.R.std() / np.sqrt(len(y))) if len(y) > 1 else 0
            print(f"    cost <= {max_cost:.2f}R: n={len(y):4d} avgR {y.R.mean():+.3f} (t={tt:+.2f}) $/yr {y.usd.sum():+,.0f}")
