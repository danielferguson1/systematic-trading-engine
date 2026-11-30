"""How much does the 5-minute same-bar assumption matter? Re-run with the most optimistic rule: on the entry bar,
count the stop only if the bar CLOSES beyond it. The truth lies between the two."""
import sys
import eval_sip as E

orig = E.trade


def optimistic(arr, slots, side, atr, stop_atr, target_r=None, or_stop=False):
    if len(slots) == 0 or slots[0] != 0:
        return None
    o0, h0, l0, c0 = arr[0]
    trig = h0 if side > 0 else l0
    for i in range(1, len(arr)):
        o, h, l, c = arr[i]
        if (side > 0 and h > trig) or (side < 0 and l < trig):
            entry = max(o, trig) if side > 0 else min(o, trig)
            risk = (entry - l0 if side > 0 else h0 - entry) if or_stop else stop_atr * atr
            stop = entry - side * risk
            if (side > 0 and c <= stop) or (side < 0 and c >= stop):
                return -1.0, entry, risk
            arr2 = arr.copy(); arr2[i] = [c, c, c, c]          # rest of the entry bar treated as flat at its close
            return orig(arr2[i - 1:], [0] * (len(arr) - i + 1), side, atr, stop_atr, target_r, or_stop) \
                if False else _walk_from(arr, i, side, entry, risk)
    return None


def _walk_from(arr, i, side, entry, risk):
    stop = entry - side * risk
    for j in range(i + 1, len(arr)):
        o, h, l, c = arr[j]
        if (side > 0 and l <= stop) or (side < 0 and h >= stop):
            px = min(o, stop) if side > 0 else max(o, stop)
            return side * (px - entry) / risk, entry, risk
    return side * (arr[-1, 3] - entry) / risk, entry, risk


for name, fn in (("pessimistic (stop first)", orig), ("optimistic (close decides)", optimistic)):
    E.trade = fn
    for kw in (dict(), dict(sides=(1,)), dict(stop_atr=0.25), dict(or_stop=True)):
        E.summary(E.run(**kw), f"{name[:12]} " + (",".join(f"{k}={v}" for k, v in kw.items()) or "paper"))
