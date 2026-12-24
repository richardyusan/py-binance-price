#!/data/data/com.termux/files/usr/bin/python
"""Binance Price for Termux:GUI: live watchlist and charts on the phone.

One thread owns the user interface: it waits for plugin events, worker messages
and timers, changes the state, and then redraws what is marked dirty. Network
access runs in the worker threads of core.py / net.py."""

from __future__ import annotations

import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

import termuxgui as tg
from PIL import Image

import chartview
import core
import draw
import gui
import net
from draw import ACCENT, DOWN, FG_DIM, UP, argb
from gui import Canvas

APP_DIR = Path(__file__).resolve().parent
CONFIG = APP_DIR / "config.json"
PIDFILE = APP_DIR / "app.pid"
FLASH_S = 0.45
MAX_SUGGESTIONS = 5
NETWORK_KEYS = ("api_host", "dns_provider", "dns_mode", "dns_custom", "dns_fallback", "proxy_type",
                "proxy_host", "proxy_port", "proxy_user", "proxy_password", "proxy_remote_dns")
SORTS = (("", "My order"), ("symbol", "Symbol"), ("price", "Price"), ("pct", "24h %"), ("volume", "Volume"))
REFRESH_CHOICES = (500, 1000, 2000, 3000, 5000, 10000, 30000)
PROXY_LABELS = {"none": "Off", "http": "HTTP", "socks5": "SOCKS5", "system": "From HTTPS_PROXY"}


def log(*parts):
    print(time.strftime("%F %T"), *parts, file=sys.stderr, flush=True)


class Tap:
    """Turns raw touch events into taps."""

    def __init__(self, on_tap, slop: float):
        self.on_tap, self.slop, self.start = on_tap, slop, None

    def __call__(self, value: dict):
        action, pts = value.get("action"), gui.touch_points(value)
        if action == "down" and pts:
            self.start = (pts[0]["x"], pts[0]["y"])
        elif action == "up" and self.start and pts:
            (x0, y0), self.start = self.start, None
            if abs(pts[0]["x"] - x0) <= self.slop and abs(pts[0]["y"] - y0) <= self.slop:
                self.on_tap(x0, y0)
        elif action in ("cancel", "pointer_down"):
            self.start = None


class App:
    EDITION = "Termux:GUI"
    ABOUT_NOTE = f"\nSettings file: {CONFIG}"

    def __init__(self, conn: tg.Connection):
        self.c = conn
        self.pool = gui.BufferPool(conn)
        self.running = True
        self.cfg = core.load_config(CONFIG)
        self.q = gui.WakeQueue()
        self.timers = gui.Timers()
        self.icon = self._load_icon()

        # market state
        self.exchange: dict[str, dict] = {}
        self.loaded: set[str] = set()
        self.rows: dict[str, dict] = {}
        self.sparks: dict[str, list[float]] = {}
        self.flash: dict[str, int] = {}
        self.order: list[str] = list(self.cfg["favorites"])
        self.conn_info: dict | None = None
        self.last_error: str | None = None
        self.last_data = 0.0
        self.last_clock = ""
        self.latency = 0.0

        # view state
        self.page = "list"
        self.visible = True
        self.user_paused = False
        self.needs_build = True
        self.query = ""
        self.matches: list[str] = []
        self.sheet: dict | None = None
        self.draft: dict | None = None      # settings being edited
        self.test_result = ""
        self.dirty: set[str] = set()
        self.canvases: list[Canvas] = []
        self.slots: list[Canvas] = []
        self.slot_state: list = []
        self.on_click: dict[int, object] = {}
        self.on_long: dict[int, object] = {}
        self.on_touch: dict[int, object] = {}
        self.on_text: dict[int, object] = {}
        self.ui: dict = {}
        self.errors: dict[str, int] = {}

        self.chart = chartview.Chart(lambda s, v: core.fmt_chart_price(v, self.exchange.get(s, {}).get("tick")))
        self.chart.set_options(self.cfg["chart_interval"], self.cfg["chart_style"], self.cfg["chart_indicators"])
        self.gesture: dict = {"mode": None}
        self.last_tap = 0.0

        gui.on_stall = self._starting
        self.act = tg.Activity(conn, intercept=True)
        self.act.settheme(argb(draw.BG), argb(draw.BG), argb(draw.BG), argb(draw.FG), argb(ACCENT))
        self.act.setinputmode("pan")
        if self.icon:
            self.act.settaskdescription(core.APP_NAME, gui.to_base64_png(self.icon.resize((96, 96))))
        self.act.keepscreenon(self.cfg["keep_screen_on"])
        gui.on_stall = self._stalled

        resolver, proxy = self._network(self.cfg)
        host = self.cfg["api_host"]
        self.prices = core.Prices(self.q, host, resolver, proxy, cache_dir=CONFIG.parent / "cache")
        self.candles = core.Candles(self.q, host, resolver, proxy)
        self.spark_worker = core.Sparks(self.q, host, resolver, proxy)
        self.workers = (self.prices, self.candles, self.spark_worker)
        self._configure_workers()

    @staticmethod
    def _load_icon():
        try:
            return Image.open(APP_DIR / "icon.png").convert("RGBA")
        except OSError:
            return None

    @staticmethod
    def _starting(waited: float):
        if waited >= 15:
            raise gui.Disconnected("Termux:GUI did not open a window within 15 s")

    def _stalled(self, _waited: float):
        """The window was hidden in the middle of a call: stop the network now.
        The call returns when the window is back."""
        self.visible = False
        self._update_pause()

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------
    def run(self):
        self.guard(self.build)
        self.guard(self.flush)
        for w in self.workers:
            w.start()
        while self.running:
            events = gui.next_events(self.c, self.q, self.timers.timeout())
            for ev in events:
                self.guard(self.handle_event, ev.type, ev.value)
            for msg in self.q.drain():
                self.guard(self.handle_message, msg)
            for fn in self.timers.due():
                self.guard(fn)
            self.guard(self.flush)

    def guard(self, fn, *args):
        """An unexpected error is logged; it does not end the app."""
        try:
            fn(*args)
        except (gui.Disconnected, BrokenPipeError, ConnectionResetError):
            raise
        except Exception as e:
            if "Could not create View" in str(e):  # the window was hidden meanwhile
                self.needs_build, self.visible = True, False
                self._update_pause()
                return
            text = traceback.format_exc()
            self.errors[text] = self.errors.get(text, 0) + 1
            if self.errors[text] <= 3:
                log("error:", text)

    def close(self):
        for w in self.workers:
            w.stop()
        self.save()
        self.act.finish()

    # ------------------------------------------------------------------
    # Events from the plugin
    # ------------------------------------------------------------------
    def handle_event(self, kind: str, value):
        if not isinstance(value, dict):
            return
        vid = value.get("id")
        if kind == "touch":
            if vid in self.on_touch:
                self.on_touch[vid](value)
        elif kind == "click":
            if vid in self.on_click:
                self.on_click[vid]()
        elif kind == "longClick":
            if vid in self.on_long:
                self.on_long[vid]()
        elif kind == "text":
            if vid in self.on_text:
                self.on_text[vid](str(value.get("text", "")))
        elif kind == "refresh":
            self.pull_refresh()
        elif value.get("aid", self.act.aid) != self.act.aid:  # "config" events have no aid
            return
        elif kind == "back":
            self.go_back()
        elif kind == "resume":
            self.visible = True
            self._update_pause()
            if self.needs_build:
                self.build()
            else:
                self.check_size()
            self.act.keepscreenon(self.cfg["keep_screen_on"])
            self.dirty |= {"header", "chart", "chart_head", "cards"}
        elif kind in ("pause", "stop"):
            self.visible = False
            self._finish_gesture()
            self.apply_settings()
            self._update_pause()
        elif kind == "destroy":
            self.visible = False
            self.needs_build = True
            if value.get("finishing") is not False:
                self.running = False
        elif kind == "config":
            self.timers.set("size", 0.3, self.check_size)

    def go_back(self):
        if self.sheet:
            self.close_sheet()
        elif self.page != "list":
            self.show_page("list")
        elif self.query:
            self.clear_search()
        else:
            self.running = False

    # ------------------------------------------------------------------
    # Messages from the workers
    # ------------------------------------------------------------------
    def handle_message(self, msg: tuple):
        kind = msg[0]
        if kind == "quit":
            self.running = False
        elif kind in ("tickers", "conn", "error") and self.paused:
            return  # was already on its way when the app paused
        elif kind == "tickers":
            self.on_tickers(msg[1], msg[2])
        elif kind == "error":
            self.last_error = msg[1]
            self.end_refresh()
            self.dirty |= {"header", "chart_head"}
        elif kind == "conn":
            self.conn_info = msg[1]
            self.dirty |= {"header", "chart_head"}
        elif kind == "exchange_info":
            market, info = msg[1], msg[2]
            keep_perp = market == "spot"
            self.exchange = {k: v for k, v in self.exchange.items() if net.is_perp(k) == keep_perp}
            self.exchange.update(info)
            self.loaded.add(market)
            self.dirty |= {"cards", "chart", "chart_head", "stats"}
            if self.query:
                self.timers.set("suggest", 0, self.update_suggestions)
        elif kind == "exchange_info_failed":
            log(f"{msg[1]} symbol list:", msg[2])
        elif kind == "spark":
            if len(msg[2]) > 1:
                self.sparks[msg[1]] = msg[2]
                self.dirty.add("cards")
        elif kind == "klines":
            if self.chart.set_data(msg[1], msg[2], msg[3]):
                self.dirty.add("chart")
        elif kind == "chart_error":
            if self.chart.set_error(msg[1], msg[2], msg[3]):
                self.dirty.add("chart")
        elif kind == "test":
            self.test_result = msg[2] if msg[1] else f"Failed: {msg[2]}"
            self.draw_settings()

    def on_tickers(self, data: list[dict], latency: float):
        self.last_error = None
        self.last_data = time.monotonic()
        self.last_clock = draw.clock()
        self.latency = latency
        favorites = set(self.cfg["favorites"])
        for t in data:
            sym = t.get("symbol")
            if sym not in favorites or core.parse_ticker(t) is None:
                continue
            old = self.rows.get(sym)
            self.rows[sym] = t
            new_p = float(t["lastPrice"])
            old_p = float(old["lastPrice"]) if old else new_p
            if new_p != old_p and self.cfg["flash"]:
                self.flash[sym] = 1 if new_p > old_p else -1
            if sym == self.chart.symbol and self.chart.update_last(sym, new_p):
                self.dirty.add("chart")
        if self.flash:
            self.timers.set("unflash", FLASH_S, self.unflash)
        self.sort()
        self.end_refresh()
        self.dirty |= {"header", "cards", "chart_head", "stats"}

    def unflash(self):
        self.flash.clear()
        self.dirty |= {"cards", "chart_head"}

    # ------------------------------------------------------------------
    # Network and pause
    # ------------------------------------------------------------------
    @staticmethod
    def _network(cfg: dict):
        try:
            proxy, _ = net.make_proxy(cfg, cfg["api_host"])
        except (OSError, ValueError):
            proxy = None
        return core.make_resolver(cfg), proxy

    @property
    def paused(self) -> bool:
        return self.user_paused or not self.visible

    @property
    def interval_ms(self) -> int:
        return core.safe_interval_ms(self.cfg["favorites"], self.cfg["refresh_ms"])

    def _configure_workers(self):
        favs = self.cfg["favorites"]
        self.prices.configure(symbols=favs, interval_ms=self.interval_ms)
        self.spark_worker.set_symbols(favs if self.cfg["sparklines"] else [])

    def _update_pause(self):
        paused = self.paused
        if paused:
            self.conn_info, self.last_error = None, None
        for w in self.workers:
            if w._paused != paused:
                w.set_paused(paused)

    def toggle_pause(self):
        self.user_paused = not self.user_paused
        self._update_pause()
        self.dirty |= {"header", "chart_head"}

    def pull_refresh(self):
        if self.user_paused:
            self.end_refresh()
            self.c.toast("Updates are paused")
            return
        self.timers.set("refreshing", 6, self.end_refresh)
        self.ui["refreshing"] = True
        self.prices.refresh_now()

    def end_refresh(self):
        self.timers.cancel("refreshing")
        if (self.ui.pop("refreshing", False) or self.user_paused) and self.visible and "swipe" in self.ui:
            self.ui["swipe"].setrefreshing(False)

    def state(self) -> tuple[str, str]:
        """(status text, dot color)"""
        if self.user_paused:
            return "Paused", FG_DIM
        if self.last_error:
            if self.last_data and time.monotonic() - self.last_data < 2 + 2 * self.interval_ms / 1000:
                return f"Partly live  ·  {self.last_error}", ACCENT
            return f"No connection  ·  {self.last_error}", DOWN
        if self.conn_info and self.last_data:
            return f"Live  ·  {self.latency:.0f} ms  ·  {self.last_clock}  ·  every {core.fmt_every(self.interval_ms)}", UP
        if not self.cfg["favorites"]:
            return "Ready", FG_DIM
        return "Connecting…", ACCENT

    # ------------------------------------------------------------------
    # Favorites
    # ------------------------------------------------------------------
    def save(self):
        try:
            core.write_json(CONFIG, self.cfg)
        except OSError as e:
            log("cannot save config:", e)
            self.c.toast(f"Cannot save settings: {e.strerror}", True)

    def sort(self):
        self.order = core.sort_symbols(self.cfg["favorites"], self.rows, self.cfg["sort_column"],
                                       self.cfg["sort_reverse"])

    def favorites_changed(self):
        favs = set(self.cfg["favorites"])
        for table in (self.rows, self.sparks, self.flash):
            for sym in [s for s in table if s not in favs]:
                del table[sym]
        self.sort()
        self._configure_workers()
        self.save()
        self.dirty |= {"cards", "sort", "header", "suggest"}

    def name(self, sym: str) -> str:
        base, quote = core.split_symbol(sym, self.exchange.get(sym))
        return f"{base}/{quote}" if quote else base

    def add(self, text: str):
        sym, problem = core.resolve_symbol(text, self.exchange, self.loaded)
        if problem:
            self.c.toast(problem)
            return
        if sym in self.cfg["favorites"]:
            self.c.toast(f"{self.name(sym)} is already in the list")
        else:
            self.cfg["favorites"].append(sym)
            self.favorites_changed()
            self.c.toast(f"Added {self.name(sym)}" + (" (futures)" if net.is_perp(sym) else ""))
            if not self.cfg["sort_column"]:
                self.timers.set("scroll", 0.25, lambda: self.ui["scroll"].setscrollposition(0, 1 << 20))
        self.clear_search()

    def remove(self, sym: str):
        if sym in self.cfg["favorites"]:
            self.cfg["favorites"].remove(sym)
            self.favorites_changed()
            self.c.toast(f"Removed {self.name(sym)}")
            if self.page == "chart" and self.chart.symbol == sym:
                self.show_page("list")

    def move(self, sym: str, where: str):
        """Manual ordering starts from the order on screen and ends sorting."""
        favs = list(self.order)
        if sym not in favs:
            return
        i = favs.index(sym)
        favs.pop(i)
        favs.insert({"top": 0, "up": max(0, i - 1), "down": i + 1}[where], sym)
        self.cfg["favorites"], self.cfg["sort_column"] = favs, None
        self.favorites_changed()

    def choose_sort(self, column: str):
        if not column:
            self.cfg["sort_column"] = None
        elif self.cfg["sort_column"] == column:
            self.cfg["sort_reverse"] = not self.cfg["sort_reverse"]
        else:
            self.cfg["sort_column"], self.cfg["sort_reverse"] = column, column != "symbol"
        self.sort()
        self.save()
        self.dirty |= {"cards", "sort"}

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------
    def typed(self, text: str):
        was_empty, self.query = not self.query, text
        if was_empty != (not text):
            self.dirty.add("search")
        self.timers.set("suggest", 0.12, self.update_suggestions)

    def update_suggestions(self):
        self.matches = core.autocomplete(self.query, self.exchange, MAX_SUGGESTIONS) if self.query.strip() else []
        self.dirty.add("suggest")

    def clear_search(self):
        self.query = ""
        self.ui["edit"].settext("")
        self.act.hidesoftkeyboard()
        self.update_suggestions()
        self.dirty.add("search")

    def tap_suggestion(self, _x: float, y: float):
        i = int(y // self.th.px(draw.SUGGEST_ROW))
        if 0 <= i < len(self.matches):
            sym = self.matches[i]
            if sym in self.cfg["favorites"]:
                self.clear_search()
                self.open_chart(sym)
            else:
                self.add(sym)

    # ------------------------------------------------------------------
    # Building the window
    # ------------------------------------------------------------------
    def measure(self) -> tuple[int, int]:
        """Size of the window content; right after a change the layout may lag."""
        size = (0, 0)
        for _ in range(40):
            size = tuple(self.ui["root"].getdimensions())
            if min(size) > 100:
                break
            time.sleep(0.05)
        return size

    def check_size(self):
        if not self.visible or self.needs_build:
            return
        if self.measure() != (self.th.w, self.th.h):
            self.build()

    def canvas(self, parent, w: int, h: int, fixed: bool = True) -> Canvas:
        """`fixed`: always the same size and updated often."""
        cv = Canvas(self.act, parent, w, h, self.pool if fixed else None)
        self.canvases.append(cv)
        return cv

    def tap_area(self, cv: Canvas, on_tap):
        cv.view.sendtouchevent(True)
        self.on_touch[cv.id] = Tap(on_tap, self.th.px(14))

    def build(self):
        """(Re)create all views for the current window size."""
        self.needs_build = True
        self.timers.cancel("size")
        old, self.canvases = self.canvases, []
        for table in (self.on_click, self.on_long, self.on_touch, self.on_text):
            table.clear()
        self.slots, self.slot_state, self.ui = [], [], {}
        self.sheet = None
        self._finish_gesture()

        root = tg.FrameLayout(self.act)  # replaces the previous content
        self.ui["root"] = root
        for cv in old:
            cv.free()
        conf = self.act.getconfiguration()
        w, h = self.measure()
        if min(w, h) <= 100:
            raise RuntimeError(f"window has no size ({w} x {h})")
        self.density = float(conf.get("density") or 2.0)
        self.th = draw.Theme(w, h, self.density, float(conf.get("fontscale") or 1.0))

        self._build_list(root)
        self.ui["chart_page"] = tg.LinearLayout(self.act, root, visibility=tg.View.GONE)
        self.ui["settings_page"] = tg.LinearLayout(self.act, root, visibility=tg.View.GONE)
        overlay = self.ui["overlay"] = self.canvas(root, w, h)
        overlay.set_visible(False)
        overlay.view.sendtouchevent(True)
        self.on_touch[overlay.id] = Tap(self.tap_sheet, self.th.px(14))
        self.needs_build = False
        self.dirty |= {"header", "search", "suggest", "sort", "cards"}
        page, self.page = self.page, "list"
        if page != "list":
            self.show_page(page)

    def _text_field(self, parent, text: str, x: int, y: int, w: int, h: int, kind: str = "text"):
        # "singleline" would turn number and password fields into plain text fields
        e = tg.EditText(self.act, text, parent, singleline=kind == "text", line=False, inputtype=kind)
        e.setdimensions(w, h, px=True)
        e.setmargin(round(x / self.density), "left")
        e.setmargin(round(y / self.density), "top")
        e.settextsize(16)
        e.setgravity(0, 1)
        return e

    def _build_list(self, root):
        th, px = self.th, self.th.px
        page = self.ui["list_page"] = tg.LinearLayout(self.act, root)
        head = self.ui["header"] = self.canvas(page, th.w, px(draw.HEADER_H))
        self.tap_area(head, self.tap_header)

        box = tg.FrameLayout(self.act, page)
        box.setlinearlayoutparams(0)
        box.setdimensions(th.w, px(draw.SEARCH_H), px=True)
        bar = self.ui["search"] = self.canvas(box, th.w, px(draw.SEARCH_H))
        self.tap_area(bar, lambda x, _y: self.add(self.query) if x > th.w - px(12) - px(70) else None)
        edit = self.ui["edit"] = self._text_field(box, self.query, px(52), px(4), th.w - px(52) - px(12) - px(80), px(44))
        edit.sendtextevent(True)
        self.on_text[edit.id] = self.typed

        sug = self.ui["suggest"] = self.canvas(page, th.w, px(10), fixed=False)
        sug.set_visible(False)
        self.tap_area(sug, self.tap_suggestion)
        bar = self.ui["sort"] = self.canvas(page, th.w, px(draw.SORT_H))
        self.tap_area(bar, lambda x, _y: self.tap_chip("sort", x))

        swipe = self.ui["swipe"] = tg.SwipeRefreshLayout(self.act, page)
        swipe.setlinearlayoutparams(1)
        swipe.setdimensions(th.w, 0, px=True)
        self.ui["scroll"] = tg.NestedScrollView(self.act, swipe)
        self.ui["cards"] = tg.LinearLayout(self.act, self.ui["scroll"])
        self.ui["empty"] = self.canvas(self.ui["cards"], th.w, px(220), fixed=False)
        self.ui["empty"].show(draw.message(th, "No coins yet", "Type a symbol above and tap Add. "
                                           "For perpetual futures type PERP in front: PERP BTC", px(220)))
        self.ui["empty"].set_visible(False)

    def _build_chart(self):
        th, px, page = self.th, self.th.px, self.ui["chart_page"]
        wide = th.w > th.h
        head = self.ui["chart_head"] = self.canvas(page, th.w, px(draw.CHART_HEAD_H))
        self.tap_area(head, self.tap_chart_header)
        used = head.h
        if not wide:
            self.ui["stats"] = self.canvas(page, th.w, px(draw.STATS_H))
            used += self.ui["stats"].h
        for name in ("chips",) if wide else ("intervals", "options"):
            bar = self.ui[name] = self.canvas(page, th.w, px(38))
            self.tap_area(bar, lambda x, _y, name=name: self.tap_chip(name, x))
            used += bar.h
        area = self.ui["chart"] = self.canvas(page, th.w, max(px(120), th.h - used))
        area.view.sendtouchevent(True)
        self.on_touch[area.id] = self.touch_chart

    def show_page(self, page: str):
        old = self.page
        if old == "settings" and page != "settings":
            self.apply_settings()
            self.draft = None
        if old == "list":
            self.act.hidesoftkeyboard()
        self.page = page
        if page == "chart":
            if "chart" not in self.ui:
                self._build_chart()
            self.dirty |= {"chart_head", "stats", "intervals", "options", "chips", "chart"}
        elif page == "settings":
            self._build_settings()
        else:
            self.dirty |= {"cards", "header"}
        self.candles.set_target(self.chart.symbol if page == "chart" else None, self.chart.interval)
        self.flush()  # draw before showing, so no old content appears
        for name in ("list", "chart", "settings"):
            self.ui[f"{name}_page"].setvisibility(tg.View.VISIBLE if name == page else tg.View.GONE)
        if page != "settings":
            self._drop_settings()

    # ------------------------------------------------------------------
    # Drawing
    # ------------------------------------------------------------------
    def flush(self):
        if not self.visible or self.needs_build or not self.dirty:
            return
        pages = {"header": "list", "search": "list", "suggest": "list", "sort": "list", "cards": "list",
                 "chart_head": "chart", "stats": "chart", "intervals": "chart", "options": "chart",
                 "chips": "chart", "chart": "chart"}
        for name in list(self.dirty):
            if pages[name] != self.page:
                continue  # stays dirty until that page is shown
            self.dirty.discard(name)
            if name in self.ui:
                getattr(self, f"_draw_{name}")()

    def _draw_header(self):
        text, color = self.state()
        self.ui["header"].show(draw.header(self.th, self.icon, text, color, self.user_paused))

    def _draw_search(self):
        self.ui["search"].show(draw.search_bar(self.th, not self.query))

    def _draw_suggest(self):
        if self.matches:
            self.ui["suggest"].show(draw.suggestions(self.th, self.matches, self.exchange, self.cfg["favorites"]))
        self.ui["suggest"].set_visible(bool(self.matches))

    def _chips(self, name: str, chips: list):
        img, zones = draw.chip_bar(self.th, chips, draw.SORT_H if name == "sort" else 38)
        self.ui[name].show(img)
        self.ui[f"{name}_zones"] = zones

    def _draw_sort(self):
        cur = self.cfg["sort_column"] or ""
        arrow = "down" if self.cfg["sort_reverse"] else "up"
        self._chips("sort", [(k, label, k == cur, arrow if k and k == cur else None) for k, label in SORTS])

    def _interval_chips(self) -> list:
        return [(f"iv:{i}", i, i == self.chart.interval, None) for i in core.INTERVALS]

    def _option_chips(self) -> list:
        chips = [("style", "Candles" if self.chart.style == "candles" else "Line", False, None)]
        return chips + [(f"ind:{k}", k.upper(), self.chart.indicators[k], None) for k in core.INDICATORS]

    def _draw_intervals(self):
        self._chips("intervals", self._interval_chips())

    def _draw_options(self):
        self._chips("options", self._option_chips())

    def _draw_chips(self):
        self._chips("chips", self._interval_chips() + self._option_chips())

    def _draw_cards(self):
        th = self.th
        while len(self.slots) > len(self.order):
            cv = self.slots.pop()
            self.slot_state.pop()
            self.canvases.remove(cv)
            self.on_click.pop(cv.id, None)
            self.on_long.pop(cv.id, None)
            cv.delete()
        while len(self.slots) < len(self.order):
            cv = self.canvas(self.ui["cards"], th.w, th.px(draw.CARD_H))
            i = len(self.slots)
            self.slots.append(cv)
            self.slot_state.append(None)
            cv.view.sendclickevent(True)
            cv.view.sendlongclickevent(True)
            self.on_click[cv.id] = lambda i=i: self.tap_card(i, self.open_chart)
            self.on_long[cv.id] = lambda i=i: self.tap_card(i, self.symbol_menu)
        self.ui["empty"].set_visible(not self.order)
        first, last = self._cards_on_screen()
        for i, sym in enumerate(self.order):
            info, row = self.exchange.get(sym), self.rows.get(sym)
            spark = self.sparks.get(sym) if self.cfg["sparklines"] else None
            missing = row is None and info is None and ("futures" if net.is_perp(sym) else "spot") in self.loaded
            state = (sym, info and (info["tick"], info["base"]), self.flash.get(sym, 0), missing, id(spark),
                     row and tuple(row.get(k) for k in ("lastPrice", "priceChange", "priceChangePercent",
                                                        "highPrice", "lowPrice", "quoteVolume")))
            shown = self.slot_state[i]
            if not first <= i <= last and shown and shown[0] == sym and not shown[2]:
                continue  # out of sight, and not stuck in a flash color
            if state != shown:
                self.slots[i].show(draw.card(th, sym, info, row, spark, self.flash.get(sym, 0), missing))
                self.slot_state[i] = state

    def _cards_on_screen(self) -> tuple[int, int]:
        """Long lists with fast updates: only draw what can be seen now or after a
        short scroll; the rest follows with the next update."""
        n = len(self.order)
        if n <= 10 or self.interval_ms > 2000:
            return 0, n
        height = self.th.px(draw.CARD_H)
        top = self.ui["scroll"].getscrollposition()[1]
        return top // height - 2, (top + self.th.h) // height + 1

    def tap_card(self, i: int, action):
        if i < len(self.order):
            action(self.order[i])

    def _draw_chart_head(self):
        sym = self.chart.symbol
        if sym:
            text, color = self.state()
            self.ui["chart_head"].show(draw.chart_header(
                self.th, sym, self.exchange.get(sym), self.rows.get(sym), "  ·  ".join(text.split("  ·  ")[:2]),
                color, self.flash.get(sym, 0)))

    def _draw_stats(self):
        sym = self.chart.symbol
        if sym:
            self.ui["stats"].show(draw.stats_bar(self.th, sym, self.exchange.get(sym), self.rows.get(sym)))

    def _draw_chart(self):
        cv = self.ui["chart"]
        cv.show(self.chart.render(self.th, cv.w, cv.h, fine=self.gesture["mode"] is None))

    # ------------------------------------------------------------------
    # Taps
    # ------------------------------------------------------------------
    def tap_header(self, x: float, _y: float):
        px, w = self.th.px, self.th.w
        if x > w - px(48):
            self.show_page("settings")
        elif x > w - px(92):
            self.toggle_pause()
        else:
            self.connection_info()

    def tap_chart_header(self, x: float, _y: float):
        if x < self.th.px(46):
            self.show_page("list")
        elif x > self.th.w - self.th.px(46):
            self.symbol_menu(self.chart.symbol)

    def tap_chip(self, bar: str, x: float):
        for x0, x1, key in self.ui.get(f"{bar}_zones", ()):
            if x0 <= x < x1:
                break
        else:
            return
        if bar == "sort":
            self.choose_sort(key)
            return
        if key.startswith("iv:"):
            if key[3:] == self.chart.interval:
                return
            self.chart.reset(self.chart.symbol, key[3:])
            self.candles.set_target(self.chart.symbol, self.chart.interval)
        else:
            ind = dict(self.chart.indicators)
            style = self.chart.style
            if key == "style":
                style = "line" if style == "candles" else "candles"
            else:
                ind[key[4:]] = not ind[key[4:]]
            self.chart.set_options(self.chart.interval, style, ind)
        self.cfg.update(chart_interval=self.chart.interval, chart_style=self.chart.style,
                        chart_indicators=dict(self.chart.indicators))
        self.save()
        self.dirty |= {"intervals", "options", "chips", "chart"}

    def open_chart(self, sym: str):
        if sym != self.chart.symbol:
            self.chart.reset(sym)
            self.chart.visible = float(chartview.START_VISIBLE)
        self.show_page("chart")

    # ------------------------------------------------------------------
    # Chart gestures: drag = pan, pinch = zoom, hold = crosshair,
    # double tap = back to the latest candles
    # ------------------------------------------------------------------
    def touch_chart(self, value: dict):
        action, pts = value.get("action"), gui.touch_points(value)
        g = self.gesture
        if action == "down" and pts:
            x, y = pts[0]["x"], pts[0]["y"]
            self.gesture = {"mode": "press", "start": (x, y), "x": x, "y": y}
            self.timers.set("hold", 0.35, self._hold)
        elif action == "pointer_down":
            self.timers.cancel("hold")
            self.chart.cross = None
            g.update(mode="pinch", dist=None)
        elif action == "move" and pts and g["mode"]:
            x, y = pts[0]["x"], pts[0]["y"]
            if len(pts) >= 2 and g["mode"] == "pinch":
                x2, y2 = pts[1]["x"], pts[1]["y"]
                dist, mid = max(1.0, math.hypot(x2 - x, y2 - y)), (x + x2) / 2
                if g["dist"]:
                    self.chart.pan(mid - g["mid"])
                    self.chart.zoom(dist / g["dist"], mid)
                g.update(dist=dist, mid=mid)
            elif g["mode"] == "press":
                if math.hypot(x - g["start"][0], y - g["start"][1]) <= self.th.px(8):
                    return
                self.timers.cancel("hold")
                g["mode"] = "pan"
            elif g["mode"] == "pan":
                self.chart.pan(x - g["x"])
            elif g["mode"] == "cross":
                self.chart.cross = (x, y)
            g.update(x=x, y=y)
            self.dirty.add("chart")
        elif action == "pointer_up":
            g["mode"] = "done"  # ignore the finger that is left
        elif action in ("up", "cancel"):
            if action == "up" and g["mode"] == "press":
                now = time.monotonic()
                if now - self.last_tap < 0.35:
                    self.chart.reset_view()
                self.last_tap = now
            self._finish_gesture()

    def _hold(self):
        g = self.gesture
        if g["mode"] == "press":
            g["mode"] = "cross"
            self.chart.cross = (g["x"], g["y"])
            self.dirty.add("chart")

    def _finish_gesture(self):
        self.timers.cancel("hold")
        self.gesture = {"mode": None}
        self.chart.cross = None
        self.dirty.add("chart")

    # ------------------------------------------------------------------
    # Bottom sheet
    # ------------------------------------------------------------------
    def show_sheet(self, title: str, text: str, items: list[dict]):
        """items: {"label", "do": function, "sub", "color", "checked"}"""
        self.act.hidesoftkeyboard()
        img, zones = draw.sheet(self.th, title, text, items)
        self.sheet = {"zones": zones, "items": items}
        self.ui["overlay"].show(img)
        self.ui["overlay"].set_visible(True)

    def close_sheet(self):
        self.sheet = None
        self.ui["overlay"].set_visible(False)

    def tap_sheet(self, _x: float, y: float):
        if not self.sheet:
            return
        zones, items = self.sheet["zones"], self.sheet["items"]
        hit = next((i for y0, y1, i in reversed(zones) if y0 <= y < y1), None)
        if hit == -1:
            return  # on the sheet, but not on an entry
        self.close_sheet()
        if hit is not None and items[hit].get("do"):
            items[hit]["do"]()

    def symbol_menu(self, sym: str):
        row = self.rows.get(sym)
        items = [{"label": "Open chart", "do": lambda: self.open_chart(sym)}] if self.page == "list" else []
        if self.page == "list" and len(self.order) > 1:
            i = self.order.index(sym)
            if i > 0:
                items += [{"label": "Move to top", "do": lambda: self.move(sym, "top")},
                          {"label": "Move up", "do": lambda: self.move(sym, "up")}]
            if i < len(self.order) - 1:
                items.append({"label": "Move down", "do": lambda: self.move(sym, "down")})
        items.append({"label": "Open on binance.com", "do": lambda: self.open_url(
            core.binance_url(sym, self.exchange.get(sym)))})
        if row and self.can_copy():
            price = core.fmt_price(row["lastPrice"], self.exchange.get(sym, {}).get("tick")).replace(",", "")
            items.append({"label": "Copy price", "do": lambda: self.copy(price)})
        items.append({"label": "Remove from list", "color": DOWN, "do": lambda: self.remove(sym)})
        self.show_sheet(self.name(sym) + ("  (perpetual)" if net.is_perp(sym) else ""), "", items)

    def connection_info(self):
        i = self.conn_info
        text, _ = self.state()
        lines = [f"Status: {text}"]
        if i:
            route = ", ".join(x for x in (i.get("ip"), f"via {i['proxy']}" if i.get("proxy") else None) if x)
            lines += [f"Prices: {i['host']} ({route})", f"DNS: {i['dns']}"]
            if i.get("futures"):
                lines.append(f"Futures: {i['futures']}")
        else:
            lines.append(f"Prices: {self.cfg['api_host']}")
        lines.append(f"Data used: {core.fmt_bytes(net.TRAFFIC['down'] + net.TRAFFIC['up'])}")
        if self.interval_ms > self.cfg["refresh_ms"]:
            lines.append(f"Updates every {core.fmt_every(self.interval_ms)} instead of "
                         f"{core.fmt_every(self.cfg['refresh_ms'])}, to stay within Binance's limits")
        self.show_sheet("Connection", "\n".join(lines), [
            {"label": "Resume updates" if self.user_paused else "Pause updates", "do": self.toggle_pause},
            {"label": "Settings", "do": lambda: self.show_page("settings")}])

    def _run_tool(self, args: list[str], text: str | None = None) -> bool:
        try:
            p = subprocess.Popen(args, stdin=subprocess.PIPE if text is not None else subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
            if text is not None:
                p.stdin.write(text)
                p.stdin.close()
            self.timers.set(f"reap{p.pid}", 5, p.poll)
            return True
        except OSError as e:
            log("cannot run", args[0], e)
            return False

    def open_url(self, url: str):
        if not self._run_tool(["termux-open-url", url]):
            self.c.toast("Cannot open the browser")

    @staticmethod
    def can_copy() -> bool:
        return shutil.which("termux-clipboard-set") is not None

    def copy(self, text: str):
        if self._run_tool(["termux-clipboard-set"], text):
            self.c.toast(f"Copied {text}")

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def _settings(self) -> list[tuple]:
        d = self.draft
        custom_dns = d["dns_provider"] == "custom"
        out = [
            ("section", "Updates"),
            ("choice", "refresh_ms", "Refresh every", "", core.fmt_every(d["refresh_ms"])),
            ("toggle", "flash", "Flash on price change", ""),
            ("toggle", "sparklines", "24 h mini charts", "About 2 KB per coin every 5 minutes"),
            ("toggle", "keep_screen_on", "Keep screen on", "While the app is open"),
            ("section", "Connection"),
            ("choice", "api_host", "API host", d["api_host"], ""),
            ("choice", "proxy_type", "Proxy", "", PROXY_LABELS[d["proxy_type"]]),
        ]
        if d["proxy_type"] in ("http", "socks5"):
            out += [("field", "proxy_host", "Proxy host", "text"), ("field", "proxy_port", "Port", "number"),
                    ("field", "proxy_user", "User name (optional)", "text"),
                    ("field", "proxy_password", "Password (optional, saved as plain text)", "textPassword")]
        if d["proxy_type"] != "none":
            out.append(("toggle", "proxy_remote_dns", "Proxy looks up host names", "No DNS query from this phone"))
        out += [
            ("section", "DNS"),
            ("choice", "dns_provider", "DNS server", "", net.DNS_PROVIDERS[d["dns_provider"]][0].split(" (")[0]),
        ]
        if custom_dns:
            out.append(("field", "dns_custom", "Server addresses, e.g. 1.1.1.1, 9.9.9.9", "text"))
        if d["dns_provider"] != "system":
            out.append(("choice", "dns_mode", "Protocol", net.DNS_MODES[d["dns_mode"]].replace(" - ", ", "), ""))
            if d["dns_mode"] != "udp":
                out.append(("toggle", "dns_fallback", "Try other servers if blocked", "Encrypted ones only"))
        out += [
            ("action", "test", "Test connection", self.test_result or "Tries the settings above"),
            ("section", "App"),
            ("action", "reset", "Reset settings", "Your coins stay in the list"),
            ("action", "about", "About", f"Version {core.APP_VERSION} for {self.EDITION}"),
        ]
        return out

    def _drop_settings(self):
        """Remove the views of the settings page and release their memory."""
        old = self.ui.pop("settings", None)
        if old:
            for cv in old["canvases"]:
                self.canvases.remove(cv)
                self.on_touch.pop(cv.id, None)
            for vid in old["fields"]:
                self.on_text.pop(vid, None)
            self.ui["settings_page"].clearchildren()
            for cv in old["canvases"]:
                cv.free()

    def _build_settings(self, scroll_y: int = 0):
        """One image with all rows; native text fields lie on top of it."""
        th, px, page = self.th, self.th.px, self.ui["settings_page"]
        if self.draft is None:
            self.draft = json.loads(json.dumps(self.cfg))
            self.test_result = ""
        self._drop_settings()
        title = self.canvas(page, th.w, px(54), fixed=False)
        title.show(draw.title_bar(th, "Settings"))
        self.tap_area(title, lambda x, _y: self.show_page("list") if x < px(60) else None)
        scroll = tg.NestedScrollView(self.act, page)
        scroll.setlinearlayoutparams(1)
        scroll.setdimensions(th.w, 0, px=True)
        box = tg.FrameLayout(self.act, scroll)
        body = self.canvas(box, th.w, px(100), fixed=False)
        self.tap_area(body, self.tap_settings)
        self.ui["settings"] = {"canvases": [title, body], "body": body, "scroll": scroll, "fields": [], "zones": []}
        for key, kind, y in self.draw_settings():
            # Android keeps about 10 dp of padding inside the field, so it reaches over the label
            e = self._text_field(box, str(self.draft[key]), px(22), y + px(20), th.w - 2 * px(22), px(46), kind)
            e.sendtextevent(True)
            self.on_text[e.id] = lambda text, key=key: self.draft.__setitem__(key, text)
            self.ui["settings"]["fields"].append(e.id)
        if scroll_y:
            self.timers.set("settings_scroll", 0.05, lambda: "settings" in self.ui and self.ui["settings"][
                "scroll"].setscrollposition(0, scroll_y, False))

    def draw_settings(self) -> list[tuple[str, str, int]]:
        """Draw all rows; returns the text fields as (key, input type, y)."""
        if "settings" not in self.ui or self.draft is None:
            return []
        img, zones, fields = draw.settings(self.th, self._settings(), self.draft)
        self.ui["settings"]["body"].show(img)
        self.ui["settings"]["zones"] = zones
        return fields

    def tap_settings(self, _x: float, y: float):
        for y0, y1, key in self.ui["settings"]["zones"] if "settings" in self.ui else ():
            if y0 <= y < y1:
                self.tap_setting(key)
                return

    def tap_setting(self, key: str):
        d = self.draft
        if d is None:
            return
        if key in ("flash", "sparklines", "keep_screen_on", "proxy_remote_dns", "dns_fallback"):
            d[key] = not d[key]
            self.draw_settings()
        elif key == "refresh_ms":
            values = sorted({*REFRESH_CHOICES, d[key]})
            self._choose(key, "Refresh every", [(v, core.fmt_every(v), "") for v in values])
        elif key == "api_host":
            notes = {"data-api.binance.vision": "Public market data, works in most places",
                     "api.binance.com": "Main API", "api.binance.us": "Binance.US, fewer coins"}
            hosts = list(dict.fromkeys((*core.API_HOSTS, d[key])))
            self._choose(key, "API host for spot prices", [(h, h, notes.get(h, "")) for h in hosts])
        elif key == "proxy_type":
            notes = {"http": "CONNECT tunnel, often port 8080", "socks5": "For example ssh -D 1080"}
            kinds = [k for k in PROXY_LABELS if k != "system" or d[key] == "system"]
            self._choose(key, "Proxy", [(k, PROXY_LABELS[k], notes.get(k, "")) for k in kinds])
        elif key == "dns_provider":
            self._choose(key, "DNS server", [(k, label, ", ".join(ips)) for k, (label, ips) in
                                             net.DNS_PROVIDERS.items()])
        elif key == "dns_mode":
            self._choose(key, "DNS protocol", [(k, *(label.split(" - ") + [""])[:2]) for k, label in
                                               net.DNS_MODES.items()])
        elif key == "test":
            self.test_result = "Testing…"
            self.draw_settings()
            core.test_connection(core.clean_config(d), lambda ok, text: self.q.put(("test", ok, text)))
        elif key == "reset":
            self.show_sheet("Reset all settings?", "Your coins and their order are kept.", [
                {"label": "Reset settings", "color": DOWN, "do": self.reset_settings}, {"label": "Cancel"}])
        elif key == "about":
            self.show_sheet(core.APP_NAME, f"Version {core.APP_VERSION}, {self.EDITION} edition\n"
                            "Live prices and charts from Binance's public market data. No account, no API key."
                            + self.ABOUT_NOTE,
                            [{"label": "Project page on GitHub", "do": lambda: self.open_url(core.APP_URL)},
                             {"label": "Close"}])

    def _choose(self, key: str, title: str, options: list[tuple]):
        def pick(value):
            if self.draft is None or self.draft[key] == value:
                return
            self.draft[key] = value
            if key == "proxy_type" and str(self.draft["proxy_port"]) in ("1080", "8080"):
                self.draft["proxy_port"] = 1080 if value == "socks5" else 8080
            y = self.ui["settings"]["scroll"].getscrollposition()[1]
            self._build_settings(y)
        self.show_sheet(title, "", [{"label": label, "sub": sub, "checked": value == self.draft[key],
                                     "do": lambda value=value: pick(value)} for value, label, sub in options])

    def reset_settings(self):
        keep = {k: self.cfg[k] for k in ("favorites", "sort_column", "sort_reverse")}
        self.draft = {**core.clean_config(None), **keep}
        self.test_result = ""
        self.chart.set_options(self.draft["chart_interval"], self.draft["chart_style"], self.draft["chart_indicators"])
        self._build_settings()

    def apply_settings(self):
        """Settings take effect when the page is left or the app is hidden."""
        if self.draft is None:
            return
        old, new = self.cfg, core.clean_config(self.draft)
        if new == old:
            return
        self.cfg = new
        self.save()
        if self.visible:
            self.act.keepscreenon(new["keep_screen_on"])
        self._configure_workers()
        if any(new[k] != old[k] for k in NETWORK_KEYS):
            resolver, proxy = self._network(new)
            for w in self.workers:
                w.set_network(new["api_host"], resolver, proxy)
            self.loaded.discard("spot")
            self.conn_info, self.last_error, self.last_data = None, None, 0.0
            if self.visible:
                if new["proxy_type"] != "none" and proxy is None:
                    self.c.toast("No proxy address given: using a direct connection", True)
                elif new["dns_provider"] == "custom" and not core.custom_servers(new):
                    self.c.toast("No valid DNS address given: using Cloudflare", True)
        self.dirty |= {"cards", "header"}


# ----------------------------------------------------------------------
# Start
# ----------------------------------------------------------------------
def stop_previous():
    """Only one window: end an instance that is still running."""
    try:
        pid = int(PIDFILE.read_text())
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except (OSError, ValueError):
        return
    if pid == os.getpid() or os.fsencode(__file__) not in cmdline:
        return  # the number now belongs to another program
    for sig, wait in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 1.0)):
        try:
            os.kill(pid, sig)
            end = time.monotonic() + wait
            while time.monotonic() < end:
                os.kill(pid, 0)
                time.sleep(0.05)
        except OSError:
            return


def main() -> int:
    stop_previous()
    PIDFILE.write_text(str(os.getpid()))
    code = 0
    try:
        with tg.Connection() as conn:
            # The launcher may put a replacement for termux-am first in PATH; it is
            # only meant for the connection, not for termux-open-url and the like.
            os.environ["PATH"] = ":".join(p for p in os.environ["PATH"].split(":") if not p.endswith("/gui-shim"))
            app = App(conn)
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, lambda *_: app.q.put(("quit",)))
            try:
                app.run()
            finally:
                try:
                    app.close()
                except (gui.Disconnected, OSError):
                    pass
    except (gui.Disconnected, BrokenPipeError, ConnectionResetError) as e:
        log("window closed:", e)  # Termux:GUI was closed or killed
    except Exception:
        log("fatal:", traceback.format_exc())
        code = 1
    try:
        if PIDFILE.read_text() == str(os.getpid()):
            PIDFILE.unlink()
    except OSError:
        pass
    sys.stderr.flush()
    os._exit(code)  # do not wait for threads that are blocked in the network


if __name__ == "__main__":
    main()
