"""Variant for the bot's SIP option: rank at 9:50 (when the free SIP 9:30 bar is 15 minutes old), place stop entries
then, skip names whose 9:49 close is already through the trigger (the bot checks the price the same way)."""
import sys
import numpy as np
import eval_1m as E

def run_skip_through(delay, **kw):
    """Like run_late, but drop symbols whose last close before placement is already beyond the trigger."""
    saved = E.CACHE
    cand = E.cand
    late = {}
    for day, arrs in saved.items():
        c = cand[cand["date"] == day].set_index("symbol")
        late[day] = {}
        for s, a in arrs.items():
            if len(a) <= delay or s not in c.index:
                continue
            r = c.loc[s]
            side = 1 if r.close > r.open else -1
            trig = r.high if side > 0 else r.low
            before = a[:delay]
            if delay and ((side > 0 and before[:, 1].max() > trig) or (side < 0 and before[:, 2].min() < trig)):
                continue  # already triggered before we could place: the bot skips it (or it'd chase)
            late[day][s] = a[delay:]
    E.CACHE = late
    rows = E.run(**kw)
    E.CACHE = saved
    return rows


for fill in ("worst", "best"):
    for kw in (dict(), dict(stop_atr=0.5), dict(or_stop=True)):
        name = ",".join(f"{k}={v}" for k, v in kw.items()) or "paper"
        E.summary(E.run(fill=fill, **kw), f"{fill} 9:35 SIP-rank  {name}")
        E.summary(run_skip_through(15, fill=fill, **kw), f"{fill} 9:50 SIP-rank  {name}")
