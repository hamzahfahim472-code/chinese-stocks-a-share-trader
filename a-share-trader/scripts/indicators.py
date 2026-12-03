#!/usr/bin/env python3
"""Indicators and setup definitions for A-share daily / intraday bars.

All functions take plain lists of floats (oldest first) so they stay testable
without any network access.
"""
from __future__ import annotations

import statistics


def sma(xs, n):
    if len(xs) < n:
        return None
    return sum(xs[-n:]) / n


def rsi(closes, n=14):
    if len(closes) <= n:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag = sum(gains[-n:]) / n
    al = sum(losses[-n:]) / n
    if al == 0:
        return 100.0
    rs = ag / al
    return round(100 - 100 / (1 + rs), 1)


def atr(bars, n=14):
    """bars: list of dict-like with h, l, c."""
    if len(bars) < n + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i].h, bars[i].l, bars[i - 1].c
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return round(sum(trs[-n:]) / n, 3)


def high_n(bars, n):
    return max(b.h for b in bars[-n:]) if len(bars) >= n else None


def low_n(bars, n):
    return min(b.l for b in bars[-n:]) if len(bars) >= n else None


def pct(a, b):
    if not b:
        return None
    return round((a / b - 1) * 100, 2)


def normalise_bars(bars):
    """Accept Bar dataclass, dict, or seq and return dicts."""
    out = []
    for b in bars:
        if hasattr(b, "t"):
            out.append({"t": b.t, "o": b.o, "c": b.c, "h": b.h, "l": b.l, "v": b.v})
        elif isinstance(b, dict):
            out.append(b)
        else:
            t, o, c, h, l, v = b[:6]
            out.append({"t": t, "o": o, "c": c, "h": h, "l": l, "v": v})
    return out


# ---------------------------------------------------------------- setups
def setup_breakout_20(bars):
    """Close above the prior 20-day high on expanding volume."""
    if len(bars) < 25:
        return None
    prior_high = max(b.h for b in bars[-21:-1])
    last = bars[-1]
    vol_ma5 = sum(b.v for b in bars[-6:-1]) / 5
    if last.c <= prior_high:
        return None
    grade = "A" if last.v > vol_ma5 * 1.5 else "B"
    return {"setup": "breakout_20d", "grade": grade,
            "level": round(prior_high, 2),
            "detail": f"close {last.c:.2f} > 20d high {prior_high:.2f}, "
                      f"vol {last.v / vol_ma5:.2f}x 5d avg"}


def setup_pullback_ma20(bars):
    """Trend intact, price tags the 20-day average and closes back above it."""
    if len(bars) < 40:
        return None
    closes = [b.c for b in bars]
    ma20 = sma(closes, 20)
    ma60 = sma(closes, 60)
    if not ma20 or not ma60 or ma20 <= ma60:
        return None
    last, prev = bars[-1], bars[-2]
    touched = last.l <= ma20 * 1.01
    reclaimed = last.c >= ma20
    if not (touched and reclaimed):
        return None
    return {"setup": "pullback_ma20", "grade": "B", "level": round(ma20, 2),
            "detail": f"low {last.l:.2f} tagged MA20 {ma20:.2f}, closed back above; "
                      f"MA20 > MA60 (uptrend)"}


def setup_oversold_bounce(bars):
    """RSI(6) under 20 then a green bar — mean reversion only."""
    if len(bars) < 30:
        return None
    closes = [b.c for b in bars]
    r = rsi(closes, 6)
    if r is None or r > 22:
        return None
    last = bars[-1]
    if last.c <= last.o:
        return None
    return {"setup": "oversold_bounce", "grade": "C", "level": round(last.l, 2),
            "detail": f"RSI6 {r}, first up bar after washout"}


def setup_volume_surge(bars, ratio=2.2):
    """Volume doubling with a close in the top third of the day's range."""
    if len(bars) < 22:
        return None
    last = bars[-1]
    vol_ma20 = sum(b.v for b in bars[-21:-1]) / 20
    if not vol_ma20 or last.v < vol_ma20 * ratio:
        return None
    rng = last.h - last.l
    if rng <= 0 or (last.c - last.l) / rng < 0.66:
        return None
    prior_high = max(b.h for b in bars[-21:-1])
    return {"setup": "volume_surge", "grade": "B", "level": round(prior_high, 2),
            "detail": f"vol {last.v / vol_ma20:.1f}x 20d avg, closed in top third"}


def setup_first_limit_up(row, zt_row):
    """First limit-up board with seal money and no repeated breaks."""
    if not zt_row or zt_row.get("streak") != 1:
        return None
    if (zt_row.get("breaks") or 0) > 1:
        return None
    return {"setup": "first_board", "grade": "B",
            "level": zt_row.get("price"),
            "detail": f"首板 sealed {zt_row.get('first_seal')}, "
                      f"seal fund {zt_row.get('seal_fund', 0) / 1e8:.2f}亿, "
                      f"breaks {zt_row.get('breaks')}"}


SETUPS = {
    "breakout_20d": setup_breakout_20,
    "pullback_ma20": setup_pullback_ma20,
    "oversold_bounce": setup_oversold_bounce,
    "volume_surge": setup_volume_surge,
}


def describe_context(bars):
    closes = [b.c for b in bars]
    return {
        "last_close": round(closes[-1], 2) if closes else None,
        "ma5": round(sma(closes, 5) or 0, 2) or None,
        "ma20": round(sma(closes, 20) or 0, 2) or None,
        "ma60": round(sma(closes, 60) or 0, 2) or None,
        "rsi6": rsi(closes, 6),
        "rsi14": rsi(closes, 14),
        "atr14": atr(bars, 14),
        "high20": round(high_n(bars, 20) or 0, 2) or None,
        "low20": round(low_n(bars, 20) or 0, 2) or None,
        "ret5": pct(closes[-1], closes[-6]) if len(closes) > 6 else None,
        "ret20": pct(closes[-1], closes[-21]) if len(closes) > 21 else None,
        "vol_ma5": round(sum(b.v for b in bars[-6:-1]) / 5, 0) if len(bars) > 6 else None,
    }
