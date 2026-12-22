"""Random use of the whole app against a fake Termux:GUI; any logged error fails.
Needs the termuxgui library and Pillow, but no phone."""

import random
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent.parent)]

try:
    import app
    import gui
except ImportError as e:
    raise unittest.SkipTest(f"{e.name} is not installed")
import core  # noqa: E402
import net  # noqa: E402
from indicators import INTERVALS  # noqa: E402

SIZES = [(1080, 2100), (2200, 980), (720, 1280), (1080, 900)]


class FakeConnection:
    """Answers like the plugin and checks what the app sends."""

    def __init__(self):
        self.next_id, self.size, self.hidden, self.toasts = 10, SIZES[0], False, []
        self.views: set[int] = set()

    def send_msg(self, msg):
        params = msg.get("params", {})
        assert not self.hidden, f"{msg['method']} while the window is hidden"
        if "id" in params:
            assert params["id"] in self.views, f"{msg['method']} on a view that does not exist"
        if msg["method"] == "deleteView":
            self.views.discard(params["id"])

    def send_read_msg(self, msg):
        method = msg["method"]
        if method == "newActivity":
            return [0, 1]
        if method.startswith("create"):
            if self.hidden:
                return -1
            self.next_id += 1
            self.views.add(self.next_id)
            return self.next_id
        self.send_msg(msg)
        return {"getDimensions": list(self.size), "getScrollPosition": [0, 40],
                "getConfiguration": {"density": 2.3, "fontscale": 1.0}}[method]

    def toast(self, text, long=False):
        assert not self.hidden
        self.toasts.append(text)


class FakeWorker:
    _paused = False

    def __init__(self, *_a, **_k):
        self.calls = []

    def set_paused(self, on):
        self._paused = on

    def __getattr__(self, name):
        return lambda *a, **k: self.calls.append((name, a, k))


def show(self, img):
    assert img.mode == "RGBA", img.mode
    assert self.id in self.act.c.views, "drawing on a view that is gone"
    assert self.pool is None or img.size == (self.w, self.h), (img.size, self.w, self.h)
    self.w, self.h = img.size


class Monkey(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.logged = []

        for target, name, value in (
                (app, "CONFIG", Path(self.dir.name) / "config.json"), (gui.Canvas, "show", show),
                (app, "log", lambda *a: self.logged.append(" ".join(map(str, a)))),
                (core, "Prices", FakeWorker), (core, "Candles", FakeWorker), (core, "Sparks", FakeWorker),
                (core, "test_connection", lambda cfg, done: done(True, "OK")),
                (app.subprocess, "Popen", mock.Mock()), (app.shutil, "which", lambda _: "/x")):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.conn = FakeConnection()
        self.app = app.App(self.conn)
        self.app.guard(self.app.build)
        self.step()

    def step(self):
        a = self.app
        for msg in a.q.drain():
            a.guard(a.handle_message, msg)
        for fn in a.timers.due():
            a.guard(fn)
        a.guard(a.flush)
        self.assertEqual(self.logged, [])

    def event(self, kind, **value):
        if kind in ("pause", "stop"):  # the plugin is ahead of the event
            self.conn.hidden = True
        elif kind == "resume":
            self.conn.hidden = False
        self.app.guard(self.app.handle_event, kind, {"aid": self.app.act.aid, **value})
        self.step()

    def rotate(self, size):
        self.conn.size = size
        self.app.guard(self.app.handle_event, "config", {"orientation": "landscape"})  # the plugin sends no aid
        self.app.timers._t["size"] = (0, self.app.check_size)
        self.step()
        self.assertEqual((self.app.th.w, self.app.th.h), size)

    def ticker(self, rnd, sym):
        p = rnd.choice([0.00001234, 1.5, 45000.12]) * rnd.uniform(0.9, 1.1)
        bad = rnd.random() < 0.02
        return {"symbol": sym, "lastPrice": "x" if bad else f"{p:.8f}", "priceChange": f"{rnd.uniform(-p, p):.8f}",
                "priceChangePercent": f"{rnd.uniform(-50, 50):.2f}", "highPrice": f"{p * 1.1:.8f}",
                "lowPrice": f"{p * 0.9:.8f}", "volume": "12.5", "quoteVolume": f"{rnd.uniform(0, 1e10):.2f}"}

    def message(self, rnd):
        a, now = self.app, int(time.time() * 1000)
        favs = a.cfg["favorites"]
        sym = rnd.choice(favs) if favs else "BTCUSDT"
        start = now - rnd.choice([0, 1, 40, 499]) * 60_000
        candles = [(t, 5.0, 6.0 + t % 3, 4.0, 5.5 - t % 2, float(t % 5), t + 60_000) for t in range(start, now + 1, 60_000)]
        info = {s: {"tick": core.Decimal("0.01"), "base": s[:-4], "quote": "USDT"}
                for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "BTCDOMUSDT")}
        return rnd.choice([
            ("tickers", [self.ticker(rnd, s) for s in favs + ["OTHER"]], 40.0), ("tickers", [], 0.0),
            ("error", "DNS lookup for host failed: timed out"), ("conn", None),
            ("conn", {"host": "h", "ip": "1.2.3.4", "dns": "Cloudflare", "proxy": None, "futures": "f"}),
            ("exchange_info", "spot", info),
            ("exchange_info", "futures", {net.PERP_PREFIX + s: i for s, i in info.items()}),
            ("spark", sym, [1.0, 2.0, 1.5]),
            ("klines", a.chart.symbol, a.chart.interval, candles), ("klines", "OLD", "1m", candles),
            ("chart_error", a.chart.symbol, a.chart.interval, "HTTP 500: x")])

    def act(self, rnd):
        a, w, h = self.app, *self.conn.size
        r = rnd.random()
        if self.conn.hidden:
            if r < 0.3:
                self.conn.size = rnd.choice(SIZES)
                self.event("resume")
            elif r < 0.35:
                self.event("destroy", finishing=False)
            else:
                a.q.put(self.message(rnd))
                self.step()
        elif r < 0.30:
            a.q.put(self.message(rnd))
            self.step()
        elif r < 0.50 and a.on_touch:
            vid = rnd.choice(list(a.on_touch))
            pts = [{"x": rnd.randrange(w), "y": rnd.randrange(h), "id": i} for i in range(2)]
            if rnd.random() < 0.75:
                self.event("touch", id=vid, action="down", pointers=[pts[0]])
                self.event("touch", id=vid, action="up", pointers=[pts[0]])
            else:
                for action in rnd.choices(["down", "pointer_down", "move", "move", "pointer_up", "up", "cancel"], k=6):
                    self.event("touch", id=vid, action=action, pointers=rnd.choice([pts, pts[:1], [pts[:1]], []]))
        elif r < 0.68 and a.on_click:
            self.event("click", id=rnd.choice(list(a.on_click)))
        elif r < 0.73 and a.on_long:
            self.event("longClick", id=rnd.choice(list(a.on_long)))
        elif r < 0.80 and a.on_text:
            self.event("text", id=rnd.choice(list(a.on_text)), text=rnd.choice(["", "b", "sol", "perp ", "1.1.1.1", "币", "99999"]))
        elif r < 0.84:
            self.event("refresh", id=1)
        elif r < 0.88:
            for t in list(a.timers._t):  # all timers run out
                a.timers._t[t] = (0, a.timers._t[t][1])
            self.step()
        elif r < 0.91:
            self.event("back")
            if not a.running:
                a.running = True  # back on the first page ends the app
        elif r < 0.94:
            self.rotate(rnd.choice(SIZES))
        elif r < 0.97:
            self.event("pause")
        else:
            self.event("click", id=-5)

    def test_random_use(self):
        for seed in range(4):
            rnd = random.Random(seed)
            with self.subTest(seed=seed):
                for _ in range(350):
                    self.act(rnd)
                saved = core.load_config(app.CONFIG)
                self.assertEqual(saved["favorites"], self.app.cfg["favorites"])

    def test_main_paths(self):
        a = self.app
        a.typed("doge")
        a.add("doge")  # the list is not loaded yet: accepted as typed
        self.assertEqual(a.cfg["favorites"][-1], "DOGE")
        self.step()
        self.event("longClick", id=a.slots[-1].id)
        self.assertEqual(a.sheet["items"][-1]["label"], "Remove from list")
        a.sheet["items"][-1]["do"]()
        self.assertNotIn("DOGE", a.cfg["favorites"])
        a.close_sheet()
        for interval in INTERVALS:
            a.open_chart("ETHUSDT")
            x0, x1, _ = next(z for z in a.ui["intervals_zones"] if z[2] == f"iv:{interval}")
            a.tap_chip("intervals", (x0 + x1) / 2)
            self.step()
            self.assertEqual(a.cfg["chart_interval"], interval)
        for size in ((2200, 980), SIZES[0]):  # rotation keeps the page and the coin
            self.rotate(size)
            self.assertEqual((a.page, a.chart.symbol, "chips_zones" in a.ui), ("chart", "ETHUSDT", size[0] > size[1]))
        self.event("back")
        self.assertEqual(a.page, "list")
        a.show_page("settings")
        a._choose("proxy_type", "Proxy", [("socks5", "SOCKS5", "")])
        a.sheet["items"][0]["do"]()
        a.close_sheet()
        a.draft.update(proxy_host="127.0.0.1", flash=False)
        self.event("back")
        self.assertEqual((a.cfg["proxy_type"], a.cfg["proxy_port"], a.cfg["flash"]), ("socks5", 1080, False))
        sent = [args for name, args, _ in a.prices.calls if name == "set_network"]
        self.assertEqual(sent[-1][2].label, net.make_proxy(a.cfg)[1])
        self.event("pause")
        self.assertTrue(all(w._paused for w in a.workers))
        self.event("resume")
        self.assertFalse(any(w._paused for w in a.workers))
        self.event("back")
        self.assertFalse(a.running)


class Protocol(unittest.TestCase):
    def test_png(self):
        import io

        from PIL import Image
        for mode, color in (("RGBA", (1, 2, 3, 255)), ("RGBA", (0, 0, 0, 165)), ("RGB", (9, 8, 7)), ("L", 5)):
            im = Image.new(mode, (31, 17), color)
            im.paste(color if mode == "L" else tuple(reversed(color)), (3, 4, 20, 9))
            back = Image.open(io.BytesIO(gui.to_png(im)))
            self.assertEqual(back.convert("RGBA").tobytes(), im.convert("RGBA").tobytes())

    def test_long_error_is_cut_quickly(self):
        import draw
        th = draw.Theme(1080, 2200, 2.3, 1.0)
        _im, d = th.canvas(1080, 100)
        text = "DNS lookup failed: " + "; ".join(f"10.0.0.{i}/doh: timed out" for i in range(24))
        with mock.patch.object(th, "width", wraps=th.width) as width:
            drawn = th.text(d, 0, 50, text, 11.5, "#ffffff", max_w=700)
        self.assertLess(width.call_count, 30)  # this runs on every redraw while offline
        self.assertTrue(600 < drawn <= 700, drawn)

    def test_buffers_are_used_again(self):
        conn = mock.Mock()
        pool = gui.BufferPool(conn)
        pool.used = pool.LIMIT
        self.assertIsNone(pool.take(10, 10))  # full: the canvas falls back to PNG
        pool.give_back(10, 10, "buffer")
        self.assertIsNone(pool.take(10, 11))
        self.assertEqual(pool.take(10, 10), "buffer")
        conn.send_msg.assert_not_called()

    def test_closed_connection_is_noticed(self):
        import socket
        a, b = socket.socketpair()
        b.sendall(b"\0\0\0\5tr")
        b.close()
        with self.assertRaises(gui.Disconnected):  # the library would loop forever here
            gui.tgmsg.read_msg(a)
        a.close()

    def test_wake_queue(self):
        q = gui.WakeQueue()
        for i in range(70_000):  # more than a pipe can hold
            q.put(i)
        self.assertEqual(q.drain(), list(range(70_000)))
        self.assertEqual(q.drain(), [])


if __name__ == "__main__":
    unittest.main()
