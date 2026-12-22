"""Candlestick / line chart rendered to a Pillow image. Port of chart.py
(PriceChart) with touch controls: pan, pinch zoom and a crosshair."""

from __future__ import annotations

import math
import time

from PIL import Image, ImageChops, ImageDraw

from draw import DARK, FG, Theme, rgba
from indicators import (DEFAULT_INDICATORS, EMA_COLORS, INDICATORS, INTERVALS, MA_COLORS, bollinger, ema, macd,
                        nice_step, rsi, sma)

BG = "#14161a"
GRID = "#22262c"
SEP = "#2b3139"
AXIS_FG = "#8a9099"
UP = "#0ecb81"
DOWN = "#f6465d"
LINE = "#f0b90b"
CROSS = "#7a8494"
VOL_UP = "#0d4f37"
VOL_DOWN = "#5c2029"
BB_LINE = "#9c7cf4"
BB_FILL = "#1b1a28"
RSI_COLOR = "#b388ff"
MACD_COLOR = "#3d9df3"
SIGNAL_COLOR = "#ff9800"

VOL_FRAC = 0.18   # share of the price pane used by volume bars
TEXT = 10.5       # label size in units
MIN_VISIBLE = 15
START_VISIBLE = 70


class Chart:
    def __init__(self, price_fmt):
        self.price_fmt = price_fmt          # (symbol, value) -> text
        self.symbol: str | None = None
        self.interval = "15m"
        self.style = "candles"
        self.indicators = dict(DEFAULT_INDICATORS)
        self.candles: list[list] = []       # [t, o, h, l, c, v, close_t]
        self.error = ""
        self.visible = float(START_VISIBLE)
        self.offset = 0.0                   # candles hidden on the right side
        self.cross: tuple[float, float] | None = None
        self.geom: dict | None = None
        self._ind: dict = {}

    # ---------------- data ----------------
    def set_options(self, interval: str, style: str, indicators: dict):
        self.interval = interval if interval in INTERVALS else "15m"
        self.style = style if style in ("candles", "line") else "candles"
        self.indicators = {k: bool(indicators.get(k, DEFAULT_INDICATORS[k])) for k in INDICATORS}
        self._compute()

    def reset(self, symbol: str | None, interval: str | None = None):
        """Another symbol or interval: forget the candles."""
        self.symbol = symbol
        self.interval = interval or self.interval
        self.candles, self._ind, self.error = [], {}, ""
        self.offset, self.cross, self.geom = 0.0, None, None

    def set_data(self, symbol: str, interval: str, candles: list[tuple]) -> bool:
        if symbol != self.symbol or interval != self.interval:
            return False  # stale response
        new = [list(c) for c in candles]
        if self.offset > 0 and self.candles and new:  # looking at the past: stay there
            last = self.candles[-1][0]
            self.offset += sum(1 for c in new[-20:] if c[0] > last)
        self.candles, self.error = new, "" if new else "No candles for this symbol"
        self._compute()
        self._limit()
        return True

    def set_error(self, symbol: str, interval: str, msg: str) -> bool:
        if symbol == self.symbol and interval == self.interval and not self.candles:
            self.error = msg
            return True
        return False

    def update_last(self, symbol: str, price: float) -> bool:
        """Patch the live candle with the latest ticker price."""
        if symbol != self.symbol or not self.candles:
            return False
        c = self.candles[-1]
        if time.time() * 1000 > c[6] or price == c[4]:
            return False
        c[4], c[2], c[3] = price, max(c[2], price), min(c[3], price)
        self._compute()
        return True

    def _compute(self):
        ind = {}
        if self.candles:
            closes = [c[4] for c in self.candles]
            on = self.indicators
            if on["bb"]:
                ind["bb"] = bollinger(closes, 20, 2.0)
            if on["ma"]:
                ind["ma"] = {n: sma(closes, n) for n in MA_COLORS}
            if on["ema"]:
                ind["ema"] = {n: ema(closes, n) for n in EMA_COLORS}
            if on["rsi"]:
                ind["rsi"] = rsi(closes, 14)
            if on["macd"]:
                ind["macd"] = macd(closes)
        self._ind = ind

    # ---------------- view ----------------
    def _limit(self):
        total = len(self.candles) or 500
        self.visible = min(max(float(min(MIN_VISIBLE, total)), self.visible), float(total))
        self.offset = min(max(0.0, self.offset), max(0.0, total - self.visible))

    def pan(self, dx: float):
        """Finger moved dx pixels to the right: show older candles."""
        if self.geom:
            self.offset += dx * self.visible / (self.geom["right"] - self.geom["left"])
            self._limit()

    def zoom(self, factor: float, x: float | None = None):
        """factor > 1 zooms in; the candle under x stays in place."""
        g = self.geom
        old = self.visible
        self.visible = old / max(0.05, factor)
        self._limit()
        if g and x is not None:
            frac = min(1.0, max(0.0, (g["right"] - x) / (g["right"] - g["left"])))
            self.offset += (old - self.visible) * frac
        self._limit()

    def reset_view(self):
        self.visible, self.offset, self.cross = float(START_VISIBLE), 0.0, None
        self._limit()

    def _range(self) -> tuple[int, int]:
        end = len(self.candles) - int(round(self.offset))
        start = max(0, end - max(1, int(round(self.visible))))
        return start, end

    # ---------------- drawing ----------------
    def render(self, th: Theme, w: int, h: int, fine: bool = True) -> Image.Image:
        """`fine` draws at twice the size for smooth lines; slower, so it is off
        while a finger moves the chart."""
        px = th.px
        self.geom = None
        if not self.candles or w < px(120) or h < px(120):
            im, d = th.canvas(w, h)
            if self.error:
                th.text(d, w / 2, h * 0.45, "Chart not available", 16, FG, True, "mm")
                for i, line in enumerate(th.wrap(self.error, 12, w - px(60))[:4]):
                    th.text(d, w / 2, h * 0.45 + px(26 + 17 * i), line, 12, AXIS_FG, anchor="mm")
            else:
                th.text(d, w / 2, h * 0.45, "Loading chart…", 15, AXIS_FG, anchor="mm")
            return im

        k = 2 if fine else 1
        start, end = self._range()
        data = self.candles[start:end]
        n = len(data)
        ind = self._ind
        fmt = lambda v: self.price_fmt(self.symbol, v)  # noqa: E731

        wide = w > px(560)
        overlays = [key for key in ("bb", "ma", "ema") if key in ind]
        row_h = px(15)
        info_rows = (1 if wide else 2) + len(overlays)
        top = px(4) + row_h * info_rows + px(8)
        time_h = px(20)

        # vertical layout: price pane (with volume), then RSI / MACD
        subs = [key for key in ("rsi", "macd") if key in ind]
        avail = h - time_h - top
        sub_h = max(px(46), avail * 0.2) if subs else 0
        if avail - sub_h * len(subs) < px(90):  # low window (landscape): shrink the panes
            sub_h = max(px(24), (avail - px(90)) / max(1, len(subs))) if subs else 0
        price_bot = h - time_h - sub_h * len(subs) - (px(4) if subs else 0)
        vol_on = self.indicators["vol"]
        vol_top = price_bot - (price_bot - top) * VOL_FRAC if vol_on else price_bot
        area_bot = vol_top - px(4) if vol_on else price_bot - px(2)

        # price range includes visible overlays
        lo, hi = min(c[3] for c in data), max(c[2] for c in data)
        low_i = min(range(n), key=lambda i: data[i][3])
        high_i = max(range(n), key=lambda i: data[i][2])
        for series in self._overlay_series():
            vals = [v for v in series[start:end] if v is not None]
            if vals:
                lo, hi = min(lo, min(vals)), max(hi, max(vals))
        if hi <= lo:
            hi, lo = hi * 1.001 + 1e-12, lo * 0.999
        pad = (hi - lo) * 0.05
        lo, hi = lo - pad, hi + pad

        axis_w = max(px(40), max(th.width(fmt(v), TEXT, True) for v in (lo, hi, data[-1][4])) + px(10))
        left, right = px(6), int(w - axis_w)
        step = (right - left) / n
        body = max(1.0, step * 0.7)

        def x_of(i):
            return left + step * (i + 0.5)

        def y_of(p):
            return top + (hi - p) / (hi - lo) * (area_bot - top)

        self.geom = dict(left=left, right=right, step=step, n=n, start=start, lo=lo, hi=hi, top=top,
                         price_bot=area_bot, bottom=h - time_h)

        im = Image.new("RGB", (w * k, h * k), BG)
        d = ImageDraw.Draw(im)
        thin = max(1, round(th.u * 0.5)) * k
        lw = max(k, round(th.u * 0.75 * k))

        def rect(x0, y0, x1, y1, color):
            d.rectangle((x0 * k, y0 * k, max(x0 * k, x1 * k - 1), max(y0 * k, y1 * k - 1)), fill=color)

        def hline(y, color, x0=left, x1=right, dash=0):
            y0 = round(y * k)
            if not dash:
                d.line((x0 * k, y0, x1 * k, y0), fill=color, width=thin)
                return
            x = x0 * k
            while x < x1 * k:
                d.line((x, y0, min(x + dash * k, x1 * k), y0), fill=color, width=thin)
                x += dash * k * 2

        def series_line(series, color, y_fn, width=lw, dashed=False):
            seg: list[tuple] = []
            for i in range(n + 1):
                v = series[start + i] if i < n else None
                if v is not None:
                    seg.append((x_of(i) * k, y_fn(v) * k))
                    continue
                if len(seg) >= 2:
                    if dashed:
                        for a, b in zip(seg[::2], seg[1::2]):
                            d.line((a, b), fill=color, width=width)
                    else:
                        d.line(seg, fill=color, width=width, joint="curve" if fine else None)
                seg = []

        if "bb" in ind:  # band under the grid
            up, _, dn = ind["bb"]
            idx = [i for i in range(n) if up[start + i] is not None]
            if len(idx) >= 2:
                d.polygon([(x_of(i) * k, y_of(up[start + i]) * k) for i in idx]
                          + [(x_of(i) * k, y_of(dn[start + i]) * k) for i in reversed(idx)], fill=BB_FILL)

        # grid; the labels follow after scaling
        labels = []
        pstep = nice_step(hi - lo, max(3, int((area_bot - top) / px(38))))
        p = math.ceil(lo / pstep) * pstep
        for _ in range(40):
            if p > hi:
                break
            hline(y_of(p), GRID)
            labels.append((right + px(5), y_of(p), fmt(p), "lm"))
            p += pstep
        every = max(1, math.ceil(px(74) / step))
        for i in range(n - 1 - every // 2, -1, -every):
            x = x_of(i)
            d.line((x * k, top * k, x * k, (h - time_h) * k), fill=GRID, width=thin)
            labels.append((x, h - time_h / 2, self._fmt_time(data[i][0]), "mm"))

        if vol_on:
            vmax = max(c[5] for c in data) or 1.0
            for i, c in enumerate(data):
                vh = c[5] / vmax * (price_bot - vol_top)
                if vh > 0:
                    rect(x_of(i) - body / 2, price_bot - vh, x_of(i) + body / 2, price_bot,
                         VOL_UP if c[4] >= c[1] else VOL_DOWN)

        if self.style == "line":
            pts = [(x_of(i) * k, y_of(c[4]) * k) for i, c in enumerate(data)]
            if n >= 2:
                y0 = int(min(y for _, y in pts))
                y1 = max(y0 + 1, int(area_bot * k))
                mask = Image.new("L", (w * k, y1 - y0), 0)
                ImageDraw.Draw(mask).polygon([(x, y - y0) for x, y in pts]
                                             + [(pts[-1][0], y1 - y0), (pts[0][0], y1 - y0)], fill=90)
                fade = Image.linear_gradient("L").transpose(Image.Transpose.FLIP_TOP_BOTTOM).resize(mask.size)
                im.paste(LINE, (0, y0), ImageChops.multiply(mask, fade))
                d.line(pts, fill=LINE, width=max(k, round(th.u * k)), joint="curve" if fine else None)
        else:
            wick = max(1, round(th.u * 0.5 * k))
            for i, c in enumerate(data):
                x = x_of(i)
                color = UP if c[4] >= c[1] else DOWN
                d.line((x * k, y_of(c[2]) * k, x * k, y_of(c[3]) * k), fill=color, width=wick)
                y1, y2 = sorted((y_of(c[1]), y_of(c[4])))
                rect(x - body / 2, y1, x + body / 2, max(y2, y1 + 1), color)

        if "bb" in ind:
            up, mid, dn = ind["bb"]
            series_line(up, BB_LINE, y_of)
            series_line(dn, BB_LINE, y_of)
            series_line(mid, BB_LINE, y_of, dashed=True)
        for key, colors in (("ma", MA_COLORS), ("ema", EMA_COLORS)):
            for period, s in ind.get(key, {}).items():
                series_line(s, colors[period], y_of)

        last = self.candles[-1]
        last_y = y_of(last[4])
        last_color = UP if last[4] >= last[1] else DOWN
        show_last = top - px(4) <= last_y <= area_bot + px(4)
        if show_last:
            hline(last_y, last_color, dash=px(2))

        # RSI / MACD panes
        panes = []
        y0 = price_bot + px(4)
        for key in subs:
            y1 = y0 + sub_h
            hline(y0, SEP, 0, w)
            in0, in1 = y0 + px(17), y1 - px(4)  # room for the values on top
            if key == "rsi":
                def ry(v, a=in0, b=in1):
                    return a + (100 - v) / 100 * (b - a)
                rect(left, ry(70), right, ry(30), "#191b24")
                for level in (70, 30):
                    hline(ry(level), "#4a5160", dash=px(2))
                    labels.append((right + px(5), ry(level), str(level), "lm"))
                series_line(ind["rsi"], RSI_COLOR, ry)
            else:
                line, signal, hist = ind["macd"]
                m = max((abs(v) for s in (line, signal, hist) for v in s[start:end] if v is not None), default=0) or 1.0
                mid_y = (in0 + in1) / 2

                def my(v, a=mid_y, b=(in1 - in0) / 2, m=m):
                    return a - v / m * b
                hline(mid_y, GRID)
                labels.append((right + px(5), mid_y, "0", "lm"))
                for i in range(n):
                    v = hist[start + i]
                    if v is not None:
                        a, b = sorted((mid_y, my(v)))
                        rect(x_of(i) - body / 2, a, x_of(i) + body / 2, max(b, a + 1), UP if v >= 0 else DOWN)
                series_line(line, MACD_COLOR, my)
                series_line(signal, SIGNAL_COLOR, my)
            panes.append((key, y0))
            y0 = y1
        d.line((right * k, top * k, right * k, (h - time_h) * k), fill=GRID, width=thin)

        # crosshair lines
        cross_i, cross_y = None, 0.0
        if self.cross:
            cx, cross_y = self.cross
            cross_i = min(n - 1, max(0, int((cx - left) / step)))
            cross_y = min(max(cross_y, top), h - time_h)
            x, dash = x_of(cross_i) * k, px(3) * k
            y = top * k
            while y < (h - time_h) * k:
                d.line((x, y, x, min(y + dash, (h - time_h) * k)), fill=CROSS, width=thin)
                y += dash * 2
            hline(cross_y, CROSS, dash=px(3))

        im = (im.reduce(k) if k > 1 else im).convert("RGBA")
        d = ImageDraw.Draw(im)

        # ---- text, drawn at the final size ----
        for x, y, text, anchor in labels:
            if anchor == "mm":  # time labels stay inside the axis
                half = th.width(text, TEXT) / 2
                x = min(max(x, half + px(2)), right - half)
            elif (show_last and abs(y - last_y) < px(13)) or (cross_i is not None and abs(y - cross_y) < px(13)):
                continue  # covered by a price tag
            th.text(d, x, y, text, TEXT, AXIS_FG, anchor=anchor)
        for i, value, dy in ((high_i, data[high_i][2], -1), (low_i, data[low_i][3], 1)):
            on_left = i > n / 2
            x, y = x_of(i), min(max(y_of(value) + dy * px(5), top), area_bot)
            tick_x = x - px(12) if on_left else x + px(12)
            d.line((x, y, tick_x, y), fill=rgba(FG), width=max(1, px(0.6)))
            th.text(d, tick_x + (-px(3) if on_left else px(3)), y, fmt(value), TEXT, FG,
                    anchor="rm" if on_left else "lm")
        if show_last:
            self._tag(th, im, d, right, last_y, w, fmt(last[4]), last_color, DARK)
        if cross_i is not None:
            if top <= cross_y <= area_bot:
                value = hi - (cross_y - top) / (area_bot - top) * (hi - lo)
                self._tag(th, im, d, right, cross_y, w, fmt(value), "#414956", FG)
            text = time.strftime("%d %b %H:%M", time.localtime(data[cross_i][0] / 1000))
            tw = th.width(text, TEXT, True) + px(12)
            x = min(max(x_of(cross_i) - tw / 2, 0), right - tw)
            th.box(im, x, h - time_h + px(1), tw, time_h - px(2), "#414956", 4)
            th.text(d, x + tw / 2, h - time_h / 2, text, TEXT, FG, True, "mm")
        self._draw_info(th, d, start + cross_i if cross_i is not None else len(self.candles) - 1 if not self.offset
                        else end - 1, panes, wide, row_h, right)
        return im

    @staticmethod
    def _tag(th: Theme, im, d, x, y, w, text, color, fg):
        h = th.px(17)
        th.box(im, x + 1, y - h / 2, w - x - 1, h, color, 3)
        th.text(d, x + th.px(5), y, text, TEXT, fg, True, "lm")

    def _overlay_series(self):
        if "bb" in self._ind:
            yield self._ind["bb"][0]
            yield self._ind["bb"][2]
        yield from self._ind.get("ma", {}).values()
        yield from self._ind.get("ema", {}).values()

    def _fmt_time(self, ms: int) -> str:
        t = time.localtime(ms / 1000)
        if self.interval in ("1d", "1w"):
            return time.strftime("%d %b", t)
        if self.interval in ("1h", "4h"):
            return time.strftime("%d %H:%M", t)
        return time.strftime("%H:%M", t)

    def _draw_info(self, th: Theme, d, idx: int, panes, wide: bool, row_h: int, right: int):
        """OHLC and indicator values of one candle."""
        px = th.px
        c = self.candles[idx]
        f = lambda v: self.price_fmt(self.symbol, v) if v is not None else "-"  # noqa: E731
        g = lambda v: f"{v:.5g}" if v is not None else "-"  # noqa: E731
        chg = (c[4] - c[1]) / c[1] * 100 if c[1] else 0.0
        color = UP if c[4] >= c[1] else DOWN
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(c[0] / 1000))
        head = [(when, AXIS_FG), (f"{chg:+.2f}%", color), (f"Vol {c[5]:,.2f}", AXIS_FG)]
        ohlc = [(f"{name} {f(v)}", color) for name, v in zip("OHLC", c[1:5])]
        rows = [head + ohlc] if wide else [head, ohlc]
        at = lambda s: s[idx]  # noqa: E731
        if "bb" in self._ind:
            up, mid, dn = map(at, self._ind["bb"])
            rows.append([("BB", BB_LINE), (f"U {f(up)}", BB_LINE), (f"M {f(mid)}", BB_LINE), (f"L {f(dn)}", BB_LINE)])
        for key, name, colors in (("ma", "MA", MA_COLORS), ("ema", "EMA", EMA_COLORS)):
            if key in self._ind:
                rows.append([(f"{name}{p} {f(at(s))}", colors[p]) for p, s in self._ind[key].items()])
        y = px(4) + row_h / 2
        for parts in rows:
            self._texts(th, d, y, parts, right)
            y += row_h
        for key, y0 in panes:
            if key == "rsi":
                v = at(self._ind["rsi"])
                parts = [(f"RSI(14) {v:.2f}" if v is not None else "RSI(14) -", RSI_COLOR)]
            else:
                m, s, hv = map(at, self._ind["macd"])
                parts = [("MACD(12,26,9)", AXIS_FG), (g(m), MACD_COLOR), (g(s), SIGNAL_COLOR),
                         (g(hv), UP if (hv or 0) >= 0 else DOWN)]
            self._texts(th, d, y0 + px(9), parts, right)

    @staticmethod
    def _texts(th: Theme, d, y, parts, right):
        """Colored parts on one line, a little smaller if they do not fit."""
        size, gap, x0 = 11.0, th.px(9), th.px(8)
        while size > 7.5 and x0 + sum(th.width(t, size) + gap for t, _ in parts) > right + th.px(30):
            size -= 0.5
        x = x0
        for text, color in parts:
            x += th.text(d, x, y, text, size, color, anchor="lm") + gap
