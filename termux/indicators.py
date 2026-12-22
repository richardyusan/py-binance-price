"""Indicator math of chart.py, copied verbatim (chart.py imports tkinter, which
Termux does not have). tests/test_core.py checks that both stay identical."""

from __future__ import annotations

import math

INTERVALS = ("1m", "5m", "15m", "1h", "4h", "1d", "1w")

# key -> menu label; order = menu order
INDICATORS = {
    "bb": "Bollinger Bands (20, 2)",
    "ma": "MA (7, 25, 99)",
    "ema": "EMA (12, 26)",
    "vol": "Volume",
    "rsi": "RSI (14)",
    "macd": "MACD (12, 26, 9)",
}
DEFAULT_INDICATORS = {"bb": True, "ma": False, "ema": False, "vol": True, "rsi": False, "macd": False}


MA_COLORS = {7: "#f0b90b", 25: "#e056fd", 99: "#3d9df3"}
EMA_COLORS = {12: "#00bcd4", 26: "#ff7043"}


def sma(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= n:
            s -= values[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(values: list[float | None], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    k = 2 / (n + 1)
    prev = None
    seed: list[float] = []
    for i, v in enumerate(values):
        if v is None:
            continue
        if prev is None:
            seed.append(v)
            if len(seed) == n:
                prev = sum(seed) / n
                out[i] = prev
            continue
        prev = v * k + prev * (1 - k)
        out[i] = prev
    return out


def bollinger(closes: list[float], n: int = 20, mult: float = 2.0):
    mid = sma(closes, n)
    upper: list[float | None] = [None] * len(closes)
    lower: list[float | None] = [None] * len(closes)
    for i in range(n - 1, len(closes)):
        m = mid[i]
        var = sum((c - m) ** 2 for c in closes[i - n + 1:i + 1]) / n
        sd = math.sqrt(var)
        upper[i], lower[i] = m + mult * sd, m - mult * sd
    return upper, mid, lower


def rsi(closes: list[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def macd(closes: list[float], fast=12, slow=26, sig=9):
    ef, es = ema(closes, fast), ema(closes, slow)
    line = [f - s if f is not None and s is not None else None for f, s in zip(ef, es)]
    signal = ema(line, sig)
    hist = [m - s if m is not None and s is not None else None for m, s in zip(line, signal)]
    return line, signal, hist


def nice_step(span: float, target: int) -> float:
    if span <= 0:
        return 1.0
    raw = span / max(1, target)
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag
