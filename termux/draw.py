"""Everything visible except the chart: theme, fonts, cards, bars and sheets.

Sizes are in units (1 unit = 1 dp, scaled down on narrow screens); `Theme.px`
converts them to pixels. Shapes are drawn as anti-aliased masks and cached."""

from __future__ import annotations

import colorsys
import os
import time
import zlib
from decimal import Decimal
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

import core
from core import fmt_price, fmt_volume, split_symbol
from net import is_perp

BG = "#14161a"
CARD = "#1d2127"
SEP = "#2b3139"
FG = "#e6e8eb"
FG_DIM = "#8a9099"
ACCENT = "#f0b90b"
UP = "#0ecb81"
DOWN = "#f6465d"
FLASH_UP = "#143a2d"
FLASH_DOWN = "#46222a"
DARK = "#0b0e11"

ROBOTO = ("/system/fonts/Roboto-Regular.ttf", "/system/fonts/RobotoStatic-Regular.ttf",
          "/system/fonts/DroidSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
CJK = ("/system/fonts/NotoSansCJK-Regular.ttc", "/system/fonts/NotoSansSC-Regular.otf")

COIN_COLORS = {
    "BTC": "#f7931a", "ETH": "#627eea", "BNB": "#e8ae0c", "SOL": "#8b5cf6", "XRP": "#4b87b8",
    "DOGE": "#ba9f33", "ADA": "#2a6bd6", "TRX": "#e0383f", "AVAX": "#e84142", "LINK": "#2f5fe0",
    "DOT": "#d6237a", "LTC": "#4a7ab8", "BCH": "#0ac18e", "SHIB": "#e5751f", "PEPE": "#4c9540",
    "SUI": "#4da2ff", "TON": "#0098ea", "UNI": "#e6308a", "NEAR": "#00b87a", "ATOM": "#5b6bb5",
    "USDC": "#2775ca", "XLM": "#5f7a94", "ARB": "#2f8fd8", "OP": "#e8323c", "APT": "#25a69a",
}


def rgba(color: str) -> tuple[int, int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16), 255


def argb(color: str) -> int:
    """Color as the signed 32 bit number Android uses."""
    return int(color[1:], 16) - 0x1000000


def trend_color(value) -> str:
    return UP if value > 0 else DOWN if value < 0 else FG_DIM


def coin_color(base: str) -> str:
    if base in COIN_COLORS:
        return COIN_COLORS[base]
    r, g, b = colorsys.hls_to_rgb(zlib.crc32(base.encode()) % 360 / 360, 0.45, 0.5)
    return f"#{int(r * 255):02x}{int(g * 255):02x}{int(b * 255):02x}"


@lru_cache(maxsize=256)
def shape_mask(kind: str, w: int, h: int, extra: float = 0) -> Image.Image:
    """Anti-aliased "L" mask of a shape that fills w x h pixels."""
    k = 4
    W, H = max(1, w) * k, max(1, h) * k
    m = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(m)
    if kind == "round":
        d.rounded_rectangle((0, 0, W - 1, H - 1), min(extra * k, W / 2, H / 2), fill=255)
    elif kind == "circle":
        d.ellipse((0, 0, W - 1, H - 1), fill=255)
    elif kind == "pause":
        for x in (0.18, 0.60):
            d.rounded_rectangle((x * W, 0.1 * H, (x + 0.22) * W, 0.9 * H), 0.06 * W, fill=255)
    elif kind == "play":
        d.polygon([(0.2 * W, 0.08 * H), (0.2 * W, 0.92 * H), (0.92 * W, 0.5 * H)], fill=255)
    elif kind == "gear":
        import math
        pts = []
        for i in range(8):
            for off, r in ((-0.30, 0.36), (-0.19, 0.49), (0.19, 0.49), (0.30, 0.36)):
                a = (i + off) * math.pi / 4
                pts.append((W * (0.5 + r * math.cos(a)), H * (0.5 + r * math.sin(a))))
        d.polygon(pts, fill=255)
        d.ellipse((0.34 * W, 0.34 * H, 0.66 * W, 0.66 * H), fill=0)
    elif kind == "search":
        t = max(1, int(0.11 * W))
        d.ellipse((0.05 * W, 0.05 * H, 0.70 * W, 0.70 * H), outline=255, width=t)
        d.line((0.62 * W, 0.62 * H, 0.93 * W, 0.93 * H), fill=255, width=int(t * 1.2))
    elif kind == "back":
        t = max(1, int(0.12 * W))
        d.line([(0.62 * W, 0.12 * H), (0.26 * W, 0.5 * H), (0.62 * W, 0.88 * H)], fill=255, width=t, joint="curve")
    elif kind == "next":
        t = max(1, int(0.13 * W))
        d.line([(0.35 * W, 0.15 * H), (0.68 * W, 0.5 * H), (0.35 * W, 0.85 * H)], fill=255, width=t, joint="curve")
    elif kind == "dots":
        for y in (0.17, 0.5, 0.83):
            d.ellipse((0.40 * W, (y - 0.1) * H, 0.60 * W, (y + 0.1) * H), fill=255)
    elif kind == "check":
        t = max(1, int(0.15 * W))
        d.line([(0.1 * W, 0.55 * H), (0.4 * W, 0.82 * H), (0.92 * W, 0.2 * H)], fill=255, width=t, joint="curve")
    elif kind == "plus":
        t = 0.08
        d.rectangle(((0.5 - t) * W, 0.12 * H, (0.5 + t) * W, 0.88 * H), fill=255)
        d.rectangle((0.12 * W, (0.5 - t) * H, 0.88 * W, (0.5 + t) * H), fill=255)
    elif kind == "up":
        d.polygon([(0, 0.8 * H), (W, 0.8 * H), (W / 2, 0.15 * H)], fill=255)
    elif kind == "down":
        d.polygon([(0, 0.2 * H), (W, 0.2 * H), (W / 2, 0.85 * H)], fill=255)
    return m.reduce(k)


class Theme:
    def __init__(self, width: int, height: int, density: float, font_scale: float = 1.0):
        self.w, self.h = width, height
        # Follow the system font size within reason, but always keep 340 units of width.
        unit = max(0.75, density) * min(1.2, max(0.9, font_scale))
        self.u = max(0.75, min(unit, min(width, height) / 340))
        self._fonts: dict = {}
        self._cards: dict = {}
        self._cache: dict = {}
        self.clip = Image.new("RGB", (1, 1))

    def px(self, units: float) -> int:
        return round(units * self.u)

    # ---------------- text ----------------
    def font(self, size: float, bold: bool = False, text: str = ""):
        cjk = any(ord(c) > 0x2E7F for c in text)
        key = (size, bold, cjk)
        f = self._fonts.get(key)
        if f is None:
            f = self._fonts[key] = self._load_font(max(6, self.px(size)), bold, cjk)
        return f

    @staticmethod
    def _load_font(px: int, bold: bool, cjk: bool):
        for path in (CJK if cjk else ()) + ROBOTO:
            if not os.path.exists(path):
                continue
            try:
                f = ImageFont.truetype(path, px, layout_engine=ImageFont.Layout.BASIC)
            except OSError:
                continue
            if bold and not cjk:
                try:  # Android's Roboto is a variable font since Android 12
                    f.set_variation_by_axes([700 if b"eight" in (a["name"] or b"") else a["default"]
                                             for a in f.get_variation_axes()])
                except (OSError, NotImplementedError, TypeError):
                    heavy = path.replace("-Regular", "").replace(".ttf", "-Bold.ttf")
                    if os.path.exists(heavy):
                        f = ImageFont.truetype(heavy, px, layout_engine=ImageFont.Layout.BASIC)
            return f
        return ImageFont.load_default(px)

    def width(self, text: str, size: float, bold: bool = False) -> float:
        return self.font(size, bold, text).getlength(text)

    def text(self, d: ImageDraw.ImageDraw, x: float, y: float, text: str, size: float, color: str,
             bold: bool = False, anchor: str = "ls", max_w: float | None = None) -> float:
        """Draw one line (y = baseline for anchor ?s, middle for ?m); returns its width."""
        if max_w is not None and self.width(text, size, bold) > max_w:
            while size > 9 and self.width(text, size, bold) > max_w:
                size -= 0.5
            if self.width(text, size, bold) > max_w:
                low, high = 0, len(text)  # the longest part that fits; errors can be 600 characters long
                while low < high:
                    mid = (low + high + 1) // 2
                    if self.width(text[:mid] + "…", size, bold) > max_w:
                        high = mid - 1
                    else:
                        low = mid
                text = text[:low] + "…"
        f = self.font(size, bold, text)
        d.text((x, y), text, font=f, fill=rgba(color), anchor=anchor)
        return f.getlength(text)

    def wrap(self, text: str, size: float, max_w: float) -> list[str]:
        lines, line = [], ""
        for word in text.split():
            while self.width(word, size) > max_w and len(word) > 1:  # e.g. a long URL
                cut = len(word) - 1
                while cut > 1 and self.width(word[:cut], size) > max_w:
                    cut -= 1
                if line:
                    lines.append(line)
                    line = ""
                lines.append(word[:cut])
                word = word[cut:]
            trial = f"{line} {word}".strip()
            if line and self.width(trial, size) > max_w:
                lines.append(line)
                line = word
            else:
                line = trial
        return lines + [line] if line else lines

    # ---------------- shapes ----------------
    def canvas(self, w: int, h: int, color: str = BG):
        im = Image.new("RGBA", (max(1, int(w)), max(1, int(h))), rgba(color))
        return im, ImageDraw.Draw(im)

    @staticmethod
    def shape(im, kind: str, x: float, y: float, w: float, h: float, color: str, extra: float = 0):
        w, h = max(1, round(w)), max(1, round(h))
        im.paste(rgba(color), (round(x), round(y)), shape_mask(kind, w, h, extra))

    def box(self, im, x, y, w, h, color: str, radius: float = 10, border: str | None = None):
        r = self.px(radius)
        if border:
            b = max(1, self.px(1))
            self.shape(im, "round", x, y, w, h, border, r)
            self.shape(im, "round", x + b, y + b, w - 2 * b, h - 2 * b, color, max(0, r - b))
        else:
            self.shape(im, "round", x, y, w, h, color, r)

    # ---------------- symbol parts ----------------
    def avatar(self, base: str, size: int) -> Image.Image:
        key = ("avatar", base, size)
        im = self._cache.get(key)
        if im is None:
            im = Image.new("RGBA", (size, size), rgba(coin_color(base))[:3] + (0,))
            im.paste(rgba(coin_color(base)), (0, 0), shape_mask("circle", size, size))
            label = base[:4] if len(base) <= 4 else base[:3]
            fs = {1: 17, 2: 15, 3: 12.5}.get(len(label), 10) * size / self.px(36)
            self.text(ImageDraw.Draw(im), size / 2, size / 2, label, round(fs * 2) / 2, "#ffffff", True, "mm")
            self._cache[key] = im
        return im

    def symbol_name(self, im, d, x, y, symbol: str, info: dict | None, size: float, max_w: float) -> float:
        """BASE /QUOTE [PERP] on the baseline y; returns the right edge."""
        px, x0 = self.px, x
        base, quote = split_symbol(symbol, info)
        q = f"/{quote}" if quote else ""
        extra = self.width(q, size * 0.7) + (px(36) if is_perp(symbol) else 0)
        x += self.text(d, x, y, base, size, FG, True, max_w=max(px(30), max_w - extra)) + px(1)
        if q and x + self.width(q, size * 0.7) <= x0 + max_w + px(2):
            x += self.text(d, x, y, q, size * 0.7, FG_DIM)
        if is_perp(symbol):
            w, h = px(30), px(13)
            top = y - px(size * 0.36) - h / 2
            self.box(im, x + px(5), top, w, h, "#3a3119", 3)
            self.text(d, x + px(5) + w / 2, top + h / 2, "PERP", 8.5, ACCENT, True, "mm")
            x += px(5) + w
        return x


# --------------------------------------------------------------------------
# Watchlist
# --------------------------------------------------------------------------
CARD_H = 100
HEADER_H = 60
SEARCH_H = 52
SORT_H = 40
SUGGEST_ROW = 42


def _card_base(th: Theme, fill: str) -> Image.Image:
    im = th._cards.get(fill)
    if im is None:
        im, _ = th.canvas(th.w, th.px(CARD_H))
        th.box(im, th.px(12), th.px(4), th.w - 2 * th.px(12), th.px(CARD_H - 8), fill, 14)
        th._cards[fill] = im
    return im


def _spark(th: Theme, symbol: str, closes: list[float], w: int, h: int) -> tuple[Image.Image, Image.Image]:
    """(line mask, area mask) of the 24 h mini chart."""
    key = ("spark", symbol)
    hit = th._cache.get(key)
    if hit and hit[0] is closes and hit[1] == (w, h):
        return hit[2]
    k = 3
    lo, hi = min(closes), max(closes)
    span = (hi - lo) or 1.0
    pad = th.px(2) * k
    n = len(closes) - 1
    pts = [(pad + i * (w * k - 2 * pad) / n, pad + (hi - c) / span * (h * k - 2 * pad) if hi > lo else h * k / 2)
           for i, c in enumerate(closes)]
    line = Image.new("L", (w * k, h * k), 0)
    ImageDraw.Draw(line).line(pts, fill=255, width=max(k, int(th.u * 1.6 * k)), joint="curve")
    area = Image.new("L", (w * k, h * k), 0)
    ImageDraw.Draw(area).polygon(pts + [(pts[-1][0], h * k), (pts[0][0], h * k)], fill=255)
    area = area.reduce(k)
    fade = Image.linear_gradient("L").transpose(Image.Transpose.FLIP_TOP_BOTTOM).resize((w, h))
    area = Image.composite(fade.point(lambda v: v * 70 // 255), Image.new("L", (w, h), 0), area)
    out = (line.reduce(k), area)
    th._cache[key] = (closes, (w, h), out)
    return out


def _range_bar(th: Theme, w: int, h: int) -> Image.Image:
    key = ("range", w, h)
    im = th._cache.get(key)
    if im is None:
        grad = Image.linear_gradient("L").rotate(90).resize((w, h))
        im = Image.composite(Image.new("RGBA", (w, h), rgba("#1f7a58")), Image.new("RGBA", (w, h), rgba("#8a3341")),
                             grad)
        im.putalpha(shape_mask("round", w, h, h / 2))
        th._cache[key] = im
    return im


def card(th: Theme, symbol: str, info: dict | None, row: dict | None, spark: list[float] | None,
         flash: int = 0, unavailable: bool = False) -> Image.Image:
    px = th.px
    im = _card_base(th, FLASH_UP if flash > 0 else FLASH_DOWN if flash < 0 else CARD).copy()
    d = ImageDraw.Draw(im)
    left, right, top = px(26), th.w - px(26), px(4)
    size = px(36)
    base, _ = split_symbol(symbol, info)
    av = th.avatar(base, size)
    im.paste(av, (left, top + px(13)), av)
    tx = left + size + px(11)

    if row is None:
        th.symbol_name(im, d, tx, top + px(28), symbol, info, 17, th.w * 0.45)
        if unavailable:
            th.text(d, right, top + px(28), "Unavailable", 14, FG_DIM, True, "rs")
            th.text(d, right, top + px(46), "not traded on this API host", 11, FG_DIM, anchor="rs")
        else:  # placeholders while loading
            for x, y, w in ((right - px(96), 15, 96), (right - px(62), 37, 62), (tx, 38, 54), (left, 71, 70),
                            (right - px(70), 71, 70)):
                th.box(im, x, top + px(y), px(w), px(11), "#272c33", 4)
        return im

    tick = (info or {}).get("tick")
    price, change, pct = Decimal(row["lastPrice"]), Decimal(row["priceChange"]), float(row["priceChangePercent"])
    trend = trend_color(change)

    # right side: price, change, percent
    ptxt = fmt_price(row["lastPrice"], tick)
    name_need = px(88)
    pw = th.text(d, right, top + px(29), ptxt, 19, UP if flash > 0 else DOWN if flash < 0 else FG, True, "rs",
                 max_w=right - tx - name_need)
    pill = f"{pct:+.2f}%"
    ww, hh = th.width(pill, 12, True) + px(14), px(20)
    th.box(im, right - ww, top + px(36), ww, hh, trend, 6)
    th.text(d, right - ww / 2, top + px(36) + hh / 2, pill, 12, DARK, True, "mm")
    ctxt = ("+" if change > 0 else "") + fmt_price(row["priceChange"], tick)
    cw = th.text(d, right - ww - px(8), top + px(50), ctxt, 12, trend, anchor="rs", max_w=px(110))
    right_edge = right - max(pw, ww + px(8) + cw)

    # left side: name, volume
    x1 = th.symbol_name(im, d, tx, top + px(28), symbol, info, 17, right - pw - px(8) - tx)
    x2 = tx + th.text(d, tx, top + px(47), f"Vol {fmt_volume(row.get('quoteVolume', '0'))}", 11.5, FG_DIM)

    # sparkline in a fixed column, if there is room between both sides
    if spark and len(spark) > 1:
        sx0 = max(max(x1, x2) + px(10), int(th.w * 0.41))
        sx1 = min(right_edge - px(10), sx0 + px(92))
        w, h = int(sx1 - sx0), px(34)
        if w >= px(34):
            line, area = _spark(th, symbol, spark, w, h)
            pos = (int(sx0), top + px(16))
            im.paste(rgba(trend), pos, area)
            im.paste(rgba(trend), pos, line)

    # 24 h range
    y = top + px(76)
    low, high = Decimal(row["lowPrice"]), Decimal(row["highPrice"])
    bx0 = left + th.text(d, left, y, "Low ", 10.5, FG_DIM, anchor="lm")
    bx0 += th.text(d, bx0, y, fmt_price(row["lowPrice"], tick), 11, FG, anchor="lm") + px(10)
    bx1 = right - th.text(d, right, y, fmt_price(row["highPrice"], tick), 11, FG, anchor="rm")
    bx1 -= th.text(d, bx1, y, "High ", 10.5, FG_DIM, anchor="rm") + px(10)
    w = int(bx1 - bx0)
    if w > px(30):
        bar = _range_bar(th, w, px(4))
        im.paste(bar, (int(bx0), y - px(2)), bar)
        frac = float((price - low) / (high - low)) if high > low else 0.5
        kx = bx0 + min(1.0, max(0.0, frac)) * w
        r = px(5)
        th.shape(im, "circle", kx - r - px(1), y - r - px(1), 2 * r + px(2), 2 * r + px(2), CARD)
        th.shape(im, "circle", kx - r, y - r, 2 * r, 2 * r, FG)
    return im


def header(th: Theme, icon, state: str, state_color: str, paused: bool) -> Image.Image:
    px = th.px
    im, d = th.canvas(th.w, px(HEADER_H))
    s = px(34)
    if icon is not None:
        small = th._cache.get("logo")
        if small is None:
            small = th._cache["logo"] = icon.convert("RGBA").resize((s, s), Image.Resampling.LANCZOS)
        im.paste(small, (px(14), px(13)), small)
    th.text(d, px(58), px(29), core.APP_NAME, 19, FG, True)
    r = px(3.5)
    th.shape(im, "circle", px(58), px(42) - r, 2 * r, 2 * r, state_color)
    th.text(d, px(70), px(42), state, 11.5, FG_DIM, anchor="lm", max_w=th.w - px(70) - px(96))
    a = px(18)
    th.shape(im, "play" if paused else "pause", th.w - px(68) - a / 2, px(30) - a / 2, a, a, ACCENT if paused else FG)
    a = px(22)
    th.shape(im, "gear", th.w - px(27) - a / 2, px(30) - a / 2, a, a, FG)
    return im


def search_bar(th: Theme, placeholder: bool) -> Image.Image:
    px = th.px
    im, d = th.canvas(th.w, px(SEARCH_H))
    fw = th.w - px(12) * 2 - px(74)
    th.box(im, px(12), px(4), fw, px(44), CARD, 12, SEP)
    s = px(17)
    th.shape(im, "search", px(25), px(26) - s / 2, s, s, FG_DIM)
    if placeholder:
        th.text(d, px(52), px(26), "Add a coin: BTC, PERP ETH …", 14, "#6b727c", anchor="lm", max_w=fw - px(46))
    th.box(im, th.w - px(12) - px(66), px(4), px(66), px(44), ACCENT, 12)
    th.text(d, th.w - px(12) - px(33), px(26), "Add", 15, DARK, True, "mm")
    return im


def suggestions(th: Theme, symbols: list[str], exchange: dict, favorites: list[str]) -> Image.Image:
    px = th.px
    rh = px(SUGGEST_ROW)
    im, d = th.canvas(th.w, rh * len(symbols) + px(8))
    th.box(im, px(12), 0, th.w - 2 * px(12), rh * len(symbols), CARD, 12, SEP)
    for i, s in enumerate(symbols):
        y = i * rh + rh // 2
        base, _ = split_symbol(s, exchange.get(s))
        size = px(26)
        av = th.avatar(base, size)
        im.paste(av, (px(24), y - size // 2), av)
        th.symbol_name(im, d, px(60), y + px(5.5), s, exchange.get(s), 15, th.w * 0.6)
        a = px(15)
        added = s in favorites
        th.shape(im, "check" if added else "plus", th.w - px(44), y - a / 2, a, a, UP if added else ACCENT)
        if i:
            d.line((px(60), i * rh, th.w - px(24), i * rh), fill=rgba(SEP), width=max(1, px(0.6)))
    return im


def chip_bar(th: Theme, chips: list[tuple[str, str, bool, str | None]], h_units: float = SORT_H,
             width: int | None = None) -> tuple[Image.Image, list[tuple[float, float, str]]]:
    """chips: (key, label, selected, arrow "up"/"down"/None). Returns the image and
    the hit zones [(x0, x1, key)]. The free width is shared by all chips."""
    px, W = th.px, width or th.w
    im, d = th.canvas(W, px(h_units))
    size = 13.0
    while True:
        widths = [th.width(label, size, sel) + (px(11) if arrow else 0) for _, label, sel, arrow in chips]
        if sum(widths) + px(10) * len(chips) <= W - 2 * px(10) or size <= 9:
            break
        size -= 0.5
    pad = min(px(40), max(px(4), (W - 2 * px(10) - sum(widths)) / len(chips)))
    x = px(10)
    zones = []
    h = px(h_units - 10)
    for (key, label, sel, arrow), w in zip(chips, widths):
        full = w + pad
        y = px(h_units) / 2
        if sel:
            th.box(im, x + px(1), y - h / 2, full - px(2), h, "#33301f", 9)
        th.text(d, x + pad / 2, y, label, size, ACCENT if sel else FG_DIM, sel, "lm")
        if arrow:
            a = px(7)
            th.shape(im, arrow, x + pad / 2 + w - a, y - a / 2, a, a, ACCENT)
        zones.append((x, x + full, key))
        x += full
    return im, zones


def message(th: Theme, title: str, text: str, h: int) -> Image.Image:
    px = th.px
    im, d = th.canvas(th.w, h)
    th.text(d, th.w / 2, h * 0.42, title, 17, FG, True, "ms", max_w=th.w - px(40))
    for i, line in enumerate(th.wrap(text, 13, th.w - px(80))):
        th.text(d, th.w / 2, h * 0.42 + px(24 + 19 * i), line, 13, FG_DIM, anchor="ms")
    return im


# --------------------------------------------------------------------------
# Chart page bars
# --------------------------------------------------------------------------
CHART_HEAD_H = 58
STATS_H = 40


def chart_header(th: Theme, symbol: str, info: dict | None, row: dict | None, state: str, state_color: str,
                 flash: int = 0) -> Image.Image:
    px = th.px
    im, d = th.canvas(th.w, px(CHART_HEAD_H))
    a = px(20)
    th.shape(im, "back", px(12), px(29) - a / 2, a, a, FG)
    th.shape(im, "dots", th.w - px(30), px(29) - a / 2, a, a, FG)
    right = th.w - px(44)
    pw = 0.0
    if row:
        tick = (info or {}).get("tick")
        change, pct = Decimal(row["priceChange"]), float(row["priceChangePercent"])
        color = trend_color(change)
        pw = th.text(d, right, px(28), fmt_price(row["lastPrice"], tick), 21,
                     UP if flash > 0 else DOWN if flash < 0 else FG, True, "rs", max_w=th.w * 0.5)
        sub = f"{'+' if change > 0 else ''}{fmt_price(row['priceChange'], tick)}   {pct:+.2f}%"
        pw = max(pw, th.text(d, right, px(46), sub, 12, color, True, "rs", max_w=th.w * 0.5))
    x = px(46)
    room = right - pw - px(12) - x
    th.symbol_name(im, d, x, px(28), symbol, info, 18, room)
    r = px(3)
    th.shape(im, "circle", x, px(42) - r, 2 * r, 2 * r, state_color)
    th.text(d, x + px(11), px(42), state, 11, FG_DIM, anchor="lm", max_w=room - px(11))
    return im


def stats_bar(th: Theme, symbol: str, info: dict | None, row: dict | None) -> Image.Image:
    px = th.px
    im, d = th.canvas(th.w, px(STATS_H))
    base, quote = split_symbol(symbol, info)
    tick = (info or {}).get("tick")
    r = row or {}
    cells = (("24h High", fmt_price(r["highPrice"], tick) if row else "-"),
             ("24h Low", fmt_price(r["lowPrice"], tick) if row else "-"),
             (f"Vol {base}", fmt_volume(r.get("volume", "0")) if row else "-"),
             (f"Vol {quote}", fmt_volume(r.get("quoteVolume", "0")) if row else "-"))
    cw = (th.w - 2 * px(14)) / len(cells)
    for i, (label, value) in enumerate(cells):
        x = px(14) + cw * i
        th.text(d, x, px(14), label, 10.5, FG_DIM, max_w=cw - px(6))
        th.text(d, x, px(31), value, 13, FG, True, max_w=cw - px(6))
    return im


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
ROW_H = 58


def title_bar(th: Theme, title: str) -> Image.Image:
    px = th.px
    im, d = th.canvas(th.w, px(54))
    a = px(20)
    th.shape(im, "back", px(12), px(27) - a / 2, a, a, FG)
    th.text(d, px(46), px(27), title, 19, FG, True, "lm")
    return im


def section(th: Theme, title: str) -> Image.Image:
    im, d = th.canvas(th.w, th.px(38))
    th.text(d, th.px(22), th.px(28), title.upper(), 11.5, ACCENT, True)
    return im


def setting_row(th: Theme, label: str, sub: str = "", value: str | None = None, toggle: bool | None = None,
                color: str = FG) -> Image.Image:
    px = th.px
    w = th.w - 2 * px(12)
    right = th.w - px(26)
    sub_w = right - px(26) - (px(60) if toggle is not None else px(24) if value is not None else 0)
    lines = th.wrap(sub, 11.5, sub_w)[:4] if sub else []
    h = px(ROW_H - 8) + max(0, len(lines) - 1) * px(15)
    im, d = th.canvas(th.w, h + px(8))
    th.box(im, px(12), px(4), w, h, CARD, 12)
    mid = px(4) + h / 2
    base = px(4) + px(22) if lines else mid + px(5)
    lw = th.text(d, px(26), base, label, 15, color, max_w=sub_w)
    for i, line in enumerate(lines):
        th.text(d, px(26), base + px(17) + px(15) * i, line, 11.5, FG_DIM)
    if toggle is not None:
        tw, thh = px(42), px(24)
        th.shape(im, "round", right - tw, mid - thh / 2, tw, thh, ACCENT if toggle else "#3a414b", thh / 2)
        k = px(18)
        th.shape(im, "circle", right - px(3) - k if toggle else right - tw + px(3), mid - k / 2, k, k,
                 DARK if toggle else FG_DIM)
    elif value is not None:
        a = px(13)
        th.shape(im, "next", right - a, mid - a / 2, a, a, FG_DIM)
        th.text(d, right - a - px(6), mid if not lines else base - px(5), value, 14, ACCENT, anchor="rm",
                max_w=right - a - px(6) - px(26) - lw - px(10))
    return im


def field_box(th: Theme, label: str) -> Image.Image:
    """Card with a label; the native text field is placed on top of it."""
    px = th.px
    im, d = th.canvas(th.w, px(70))
    th.box(im, px(12), px(4), th.w - 2 * px(12), px(62), CARD, 12)
    th.text(d, px(26), px(23), label, 11.5, FG_DIM)
    d.line((px(26), px(57), th.w - px(26), px(57)), fill=rgba("#3a414b"), width=max(1, px(1)))
    return im


def settings(th: Theme, items: list[tuple], values: dict):
    """The whole settings page as one image. Returns it with the tappable rows
    [(y0, y1, key)] and the text fields [(key, input type, y)]."""
    parts, zones, fields, y = [], [], [], 0
    for item in items:
        kind, key = item[0], item[1]
        if kind == "section":
            im = section(th, key)
        elif kind == "field":
            im = field_box(th, item[2])
            fields.append((key, item[3], y))
        else:
            im = setting_row(th, item[2], item[3], value=item[4] if kind == "choice" else "" if kind == "action" else None,
                             toggle=values[key] if kind == "toggle" else None)
            zones.append((y, y + im.height, key))
        parts.append((y, im))
        y += im.height
    page, _ = th.canvas(th.w, y + th.px(24))
    for top, im in parts:
        page.paste(im, (0, top))
    return page, zones, fields


# --------------------------------------------------------------------------
# Bottom sheet
# --------------------------------------------------------------------------
def sheet(th: Theme, title: str, text: str, items: list[dict]) -> tuple[Image.Image, list[tuple[float, float, int]]]:
    """Full-screen image: dimmed background and a sheet with a list of choices.
    items: {"label", "sub", "color", "checked"}. Returns the image and the hit
    zones [(y0, y1, index)]; the first entry (index -1) is the sheet itself."""
    px = th.px
    w = min(th.w, px(520))
    x0 = (th.w - w) // 2
    lines = [ln for part in text.split("\n") for ln in (th.wrap(part, 12.5, w - 2 * px(22)) or [""])] if text else []
    n = max(1, len(items))
    room = th.h - px(24) - px(60) - px(14)      # all entries must fit, also in a low window
    lines = lines[:max(0, (room - n * px(30)) // px(18))]
    head = px(60) + len(lines) * px(18)
    rh = min(px(50), (room - len(lines) * px(18)) // n)
    h = min(th.h, head + rh * len(items) + px(14))
    y0 = th.h - h
    im = Image.new("RGBA", (th.w, th.h), (0, 0, 0, 165))
    d = ImageDraw.Draw(im)
    th.box(im, x0, y0, w, h + px(20), CARD, 20)
    th.shape(im, "round", th.w / 2 - px(18), y0 + px(9), px(36), px(4), "#454c57", px(2))
    th.text(d, x0 + px(22), y0 + px(42), title, 18, FG, True, max_w=w - 2 * px(22))
    y = y0 + px(62)
    for ln in lines:
        th.text(d, x0 + px(22), y, ln, 12.5, FG_DIM)
        y += px(18)
    zones: list[tuple[float, float, int]] = [(y0, th.h, -1)]
    y = y0 + head
    for i, it in enumerate(items):
        mid = y + rh / 2
        color = ACCENT if it.get("checked") else it.get("color", FG)
        if it.get("checked"):
            th.box(im, x0 + px(10), y + px(2), w - 2 * px(10), rh - px(4), "#33301f", 10)
            a = px(15)
            th.shape(im, "check", x0 + w - px(40), mid - a / 2, a, a, ACCENT)
        sub = it.get("sub") if rh >= px(42) else None
        th.text(d, x0 + px(22), mid - px(7) if sub else mid, it["label"], 15, color, bool(it.get("checked")), "lm",
                max_w=w - px(72))
        if sub:
            th.text(d, x0 + px(22), mid + px(10), sub, 11, FG_DIM, anchor="lm", max_w=w - px(72))
        zones.append((y, y + rh, i))
        y += rh
    return im, zones


def clock() -> str:
    return time.strftime("%H:%M:%S")
