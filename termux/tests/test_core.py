"""Offline tests: python3 -m unittest discover -s termux/tests
vectors.json holds results of the desktop app's own functions."""

import ast
import json
import math
import queue
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path[:0] = [str(HERE.parent), str(REPO)]

import core  # noqa: E402
import indicators  # noqa: E402
import net  # noqa: E402

VECTORS = json.loads((HERE / "vectors.json").read_text(encoding="utf-8"))


def tick(text):
    return Decimal(text).normalize() if text else None


class Vectors(unittest.TestCase):
    def test_formatting(self):
        for value, t, want in VECTORS["fmt_price"]:
            self.assertEqual(core.fmt_price(value, tick(t)), want)
        for value, want in VECTORS["fmt_volume"]:
            self.assertEqual(core.fmt_volume(value), want)
        for value, want in VECTORS["fmt_bytes"]:
            self.assertEqual(core.fmt_bytes(value), want)

    def test_symbols(self):
        for text, want in VECTORS["normalize_symbol"]:
            self.assertEqual(net.normalize_symbol(text), want)
        auto = VECTORS["autocomplete"]
        exchange = {s: {} for s in auto["symbols"]}
        for text, want in auto["cases"]:
            self.assertEqual(core.autocomplete(text, exchange), want, text)

    def test_indicators(self):
        v = VECTORS["indicators"]
        closes = [c[4] for c in v["candles"]]
        got = {"bb": indicators.bollinger(closes), "rsi": indicators.rsi(closes), "macd": indicators.macd(closes),
               "ma": {str(n): indicators.sma(closes, n) for n in indicators.MA_COLORS},
               "ema": {str(n): indicators.ema(closes, n) for n in indicators.EMA_COLORS}}

        def same(a, b, name):
            if isinstance(b, dict):
                a = a if isinstance(a, dict) else dict(zip(b, a))  # upper, mid, lower / line, signal, hist
                self.assertEqual(set(a), set(b), name)
                for k in b:
                    same(a[k], b[k], f"{name}.{k}")
            elif isinstance(b, list):
                self.assertEqual(len(a), len(b), name)
                for x, y in zip(a, b):
                    same(x, y, name)
            elif b is None or a is None:
                self.assertIs(a, b, name)
            else:
                self.assertTrue(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6), f"{name}: {a} != {b}")
        self.assertEqual(set(got), set(v) - {"candles"})
        for name, result in got.items():
            same(result, v[name], name)
        for span, target, want in VECTORS["nice_step"]:
            self.assertAlmostEqual(indicators.nice_step(span, target), want)

    def test_indicator_code_is_the_desktop_code(self):
        def functions(path):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            return {n.name.lstrip("_"): ast.dump(ast.Module(n.body, [])) for n in tree.body
                    if isinstance(n, ast.FunctionDef)}
        ours, desktop = functions(HERE.parent / "indicators.py"), functions(REPO / "chart.py")
        self.assertGreaterEqual(len(ours), 6)
        for name, body in ours.items():
            self.assertEqual(body, desktop[name], name)


class Config(unittest.TestCase):
    def test_damaged_values(self):
        cfg = core.clean_config({"favorites": ["btc/usdt", 5, "", "PERP:", "PERP ETHUSDT", "BTCUSDT"], "refresh_ms": 1,
                                 "proxy_port": "abc", "flash": "yes", "dns_mode": "x", "sort_column": "nope",
                                 "api_host": "bad host/", "geometry": "1x1", "chart_indicators": {"rsi": 1}})
        self.assertEqual(cfg["favorites"], ["BTCUSDT", "PERP:ETHUSDT"])
        self.assertEqual((cfg["refresh_ms"], cfg["proxy_port"], cfg["flash"]), (250, 8080, True))
        self.assertEqual((cfg["dns_mode"], cfg["sort_column"]), ("doh", None))
        self.assertEqual(cfg["api_host"], core.DEFAULT_CONFIG["api_host"])
        self.assertEqual(cfg["geometry"], "1x1")  # desktop-only settings survive
        self.assertEqual(cfg["chart_indicators"]["rsi"], True)
        for junk in (None, [], "x", {"favorites": None, "chart_indicators": 3, "refresh_ms": float("inf")}):
            self.assertEqual(core.clean_config(junk)["favorites"], core.DEFAULT_CONFIG["favorites"])

    def test_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            self.assertEqual(core.load_config(path), core.clean_config(None))
            cfg = core.clean_config({"favorites": []})
            core.write_json(path, cfg)
            self.assertEqual(core.load_config(path)["favorites"], [])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.write_text("{broken")
            self.assertEqual(core.load_config(path), core.clean_config(None))
            self.assertTrue((Path(d) / "config.broken.json").exists())

    def test_custom_dns_never_becomes_system_dns(self):
        r = core.make_resolver({"dns_provider": "custom", "dns_custom": "dns.example, 999.1.1.1"})
        self.assertEqual(r.provider, "cloudflare")
        r = core.make_resolver({"dns_provider": "custom", "dns_custom": "9.9.9.9; 1.1.1.1"})
        self.assertEqual(r.servers, ["9.9.9.9", "1.1.1.1"])


class Logic(unittest.TestCase):
    EX = {"BTCUSDT": {"base": "BTC", "quote": "USDT"}, "PERP:BTCUSDT": {"base": "BTC", "quote": "USDT"}}

    def test_resolve(self):
        both = {"spot", "futures"}
        self.assertEqual(core.resolve_symbol("btc", self.EX, both), ("BTCUSDT", None))
        self.assertEqual(core.resolve_symbol("perp btc", self.EX, both), ("PERP:BTCUSDT", None))
        self.assertEqual(core.resolve_symbol("nope", self.EX, both)[1], "Unknown spot symbol: NOPE")
        self.assertEqual(core.resolve_symbol("nope", self.EX, set()), ("NOPE", None))  # list not loaded yet
        for empty in ("", "  ", "PERP", "perp:"):
            self.assertIsNone(core.resolve_symbol(empty, self.EX, both)[0])

    def test_split_and_url(self):
        self.assertEqual(core.split_symbol("PERP:1000PEPEUSDT"), ("1000PEPE", "USDT"))
        self.assertEqual(core.split_symbol("ETHBTC"), ("ETH", "BTC"))
        self.assertEqual(core.split_symbol("BTC"), ("BTC", ""))
        self.assertEqual(core.binance_url("BTCUSDT", None), "https://www.binance.com/en/trade/BTC_USDT?type=spot")
        self.assertEqual(core.binance_url("PERP:BTCUSDT", None), "https://www.binance.com/en/futures/BTCUSDT")

    def test_sort(self):
        rows = {"A": {"lastPrice": "2"}, "B": {"lastPrice": "10"}}
        self.assertEqual(core.sort_symbols(["A", "B", "C"], rows, "price", True), ["B", "A", "C"])
        self.assertEqual(core.sort_symbols(["C", "A"], rows, None, True), ["C", "A"])

    def test_rate_limits(self):
        spot, perp = [f"S{i}" for i in range(101)], [f"PERP:S{i}" for i in range(11)]
        self.assertEqual(core.safe_interval_ms(spot[:5], 1000), 1000)
        self.assertEqual(core.safe_interval_ms(spot[:21], 250), 800)
        self.assertEqual(core.safe_interval_ms(perp, 1000), 2000)
        self.assertEqual(core.safe_interval_ms([], 1), 250)
        self.assertEqual(core.ban_seconds("banned until 1700000100000.", 1700000000), 100)
        self.assertEqual(core.ban_seconds("Too many requests"), 60)


class FakeSpot(core.SpotClient):
    """Answers like Binance: any unknown symbol rejects the whole batch."""

    def __init__(self, known):
        super().__init__("test.invalid", None)
        self.known, self.calls = known, []


def fake_get(self, path):
    from urllib.parse import parse_qs, urlsplit
    symbols = json.loads(parse_qs(urlsplit(path).query)["symbols"][0])
    self.calls.append(symbols)
    if any(s not in self.known for s in symbols):
        raise RuntimeError("HTTP 400: Invalid symbol.")
    return [{"symbol": s} for s in symbols]


class Clients(unittest.TestCase):
    def test_bad_symbols_do_not_hide_the_others(self):
        c = FakeSpot({"A", "B", "D", "币安人生USDT"})
        FakeSpot._get = fake_get
        want = ["A", "B", "BAD", "D", "币安人生USDT", "WORSE"]
        self.assertEqual([t["symbol"] for t in c.tickers(want)], ["A", "B", "D", "币安人生USDT"])
        self.assertEqual(c.bad, {"BAD", "WORSE"})
        c.calls.clear()
        c.tickers(want)
        self.assertEqual(len(c.calls), 1)  # remembered: one clean request

    def test_rate_limit_stops_requests(self):
        calls = []

        class Base:
            host = "limited.invalid"

            def _get(self, path):
                calls.append(path)
                raise RuntimeError("HTTP 429: Too many requests")

        class Client(core._Polite, Base):
            pass
        with self.assertRaisesRegex(RuntimeError, "HTTP 429"):
            Client()._get("/x")
        with self.assertRaisesRegex(RuntimeError, "rate limited"):
            Client()._get("/x")
        self.assertEqual(len(calls), 1)
        core._Polite._blocked.clear()

    def test_symbol_cache(self):
        with tempfile.TemporaryDirectory() as d:
            p = core.Prices(queue.Queue(), "h", None, cache_dir=Path(d))
            self.assertEqual(p._read_cache("h"), (float("inf"), {}))
            info = {"AUSDT": {"tick": Decimal("0.01"), "base": "A", "quote": "USDT"}}
            p._write_cache("h", info)
            age, got = p._read_cache("h")
            self.assertLess(age, 5)
            self.assertEqual(got, info)
            (Path(d) / "symbols-h.json").write_text('{"time": 1, "symbols": {"A": [1]}}')
            self.assertEqual(p._read_cache("h")[1], {})


class ChartLogic(unittest.TestCase):
    def setUp(self):
        try:
            import chartview
            import draw
        except ImportError:
            self.skipTest("Pillow is not installed")
        self.draw = draw
        self.c = chartview.Chart(lambda s, v: f"{v:,.2f}")
        self.now = int(time.time() * 1000)
        self.c.reset("X", "1m")
        self.c.set_data("X", "1m", self.make(500))

    def make(self, n, shift=0):
        t0 = self.now - (n - 1 - shift) * 60_000
        return [(t0 + i * 60_000, 100 + i % 7, 109 + i % 5, 95, 101 + i % 6, i % 9, t0 + (i + 1) * 60_000)
                for i in range(n)]

    def render(self, w=720, h=900, fine=False):
        im = self.c.render(self.draw.Theme(w, h, 1.5), w, h, fine)
        self.assertEqual((im.size, im.mode), ((w, h), "RGBA"))

    def test_view_stays_inside_the_data(self):
        self.render()
        for _ in range(50):
            self.c.zoom(0.7, 10)
            self.c.pan(500)
            self.render(400, 400)
        self.assertEqual((self.c.visible, self.c.offset), (500.0, 0.0))
        for _ in range(50):
            self.c.zoom(1.5, 700)
        self.assertEqual(self.c.visible, 15.0)
        self.c.pan(1e9)
        self.render()
        self.assertEqual(self.c._range(), (0, 15))
        self.c.reset_view()
        self.assertEqual(self.c.offset, 0)

    def test_new_candles_do_not_move_the_past(self):
        self.render()
        self.c.pan(300)
        before = self.c.candles[self.c._range()[0]][0]
        self.c.set_data("X", "1m", self.make(500, shift=2))
        self.assertEqual(self.c.candles[self.c._range()[0]][0], before)

    def test_every_look(self):
        for style in ("candles", "line"):
            for on in (True, False):
                self.c.set_options("1m", style, dict.fromkeys(indicators.INDICATORS, on))
                self.c.cross = (300, 300) if on else None
                for size in ((720, 900), (1600, 420), (330, 260), (90, 90)):
                    self.render(*size, fine=on)

    def test_odd_data(self):
        flat = [(self.now, 5.0, 5.0, 5.0, 5.0, 0.0, self.now + 60_000)]
        for candles in (flat, flat * 2, [(self.now, 0.0, 0.0, 0.0, 0.0, 0.0, 0)], []):
            self.c.set_data("X", "1m", candles)
            self.c.zoom(2, 50)
            self.c.pan(40)
            self.render(fine=True)
        self.assertFalse(self.c.set_data("Y", "1m", flat))
        self.assertTrue(self.c.set_error("X", "1m", "timeout " * 40))
        self.render()

    def test_live_candle(self):
        self.assertTrue(self.c.update_last("X", 500.0))
        self.assertEqual(self.c.candles[-1][2], 500.0)
        self.assertFalse(self.c.update_last("X", 500.0))
        self.c.candles[-1][6] = 0  # closed
        self.assertFalse(self.c.update_last("X", 501.0))


class Drawing(unittest.TestCase):
    def test_cards_of_all_kinds(self):
        try:
            import draw
        except ImportError:
            self.skipTest("Pillow is not installed")
        row = {"lastPrice": "1234567890.12345678", "priceChange": "-1234567.12345678", "priceChangePercent": "-99.99",
               "highPrice": "2234567890.12345678", "lowPrice": "0.00000001", "quoteVolume": "1e15", "volume": "1"}
        flat = dict.fromkeys(row, "0")
        for w, h, density in ((1080, 2190, 2.3), (2250, 980, 2.3), (480, 800, 3.0)):
            th = draw.Theme(w, h, density, 1.3)
            for sym in ("BTCUSDT", "PERP:1000000MOGUSDT", "币安人生USDT", "X"):
                for r in (row, flat, None):
                    for spark in (None, [1.0, 1.0], [3.0, 1.0, 2.0]):
                        im = draw.card(th, sym, None, r, spark, -1, r is None)
                        self.assertEqual(im.size, (w, th.px(draw.CARD_H)))
                draw.chart_header(th, sym, None, row, "x " * 200, draw.UP)
                draw.stats_bar(th, sym, None, row)
            _, zones = draw.sheet(th, "T", "word " * 60, [{"label": f"L{i}", "sub": "s"} for i in range(8)])
            self.assertEqual(len(zones), 9)
            self.assertLessEqual(zones[-1][1], h)
            _, zones = draw.chip_bar(th, [(str(i), f"chip {i}", i == 1, "up") for i in range(5)])
            self.assertLessEqual(zones[-1][1], w)
            draw.setting_row(th, "Label " * 9, "sub " * 90, value="v")


if __name__ == "__main__":
    unittest.main()
