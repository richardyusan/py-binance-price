"""The Android app (APK) without a phone: the real app on a fake Gui.java. Fails if
the app sends a message that Gui.java does not know."""

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
ANDROID = ROOT / "android/app/src/main"
sys.path[:0] = [str(HERE.parent), str(ROOT), str(ANDROID / "python")]

try:
    import android_main
    import app
except ImportError as e:
    raise unittest.SkipTest(f"{e.name} is not installed")
import core  # noqa: E402

KNOWN = set(re.findall(r'case "(\w+)":|equals\("(\w+)"\)', next(ANDROID.glob("java/**/Gui.java")).read_text()))
KNOWN = {a or b for a, b in KNOWN}


class FakeHost:
    def __init__(self):
        self.last_id, self.fd, self.views, self.shown, self.used = 0, None, set(), {}, set()
        self.copied, self.urls = [], []

    def connect(self, fd):
        self.fd = os.dup(fd)

    def event(self, kind, **value):
        data = json.dumps({"type": kind, "value": {"aid": 0, **value}}).encode()
        os.write(self.fd, len(data).to_bytes(4, "big") + data)

    def send(self, text):
        msg = json.loads(text)
        self.used.add(msg["method"])
        if "id" in msg["params"]:
            assert msg["params"]["id"] in self.views, msg

    def request(self, text):
        msg = json.loads(text)
        self.used.add(msg["method"])
        if msg["method"].startswith("create"):
            self.last_id += 1
            self.views.add(self.last_id)
            return str(self.last_id)
        return {"newActivity": "[0, 0]", "getDimensions": "[1080, 2100]", "getScrollPosition": "[0, 40]",
                "getConfiguration": '{"density": 2.625, "fontscale": 1.0}'}[msg["method"]]

    def showPixels(self, view_id, w, h, rgba):
        assert len(rgba) == w * h * 4
        self.shown[view_id] = (w, h)

    def copy(self, text):
        self.copied.append(text)

    def openUrl(self, url):
        self.urls.append(url)
        return True


class Android(unittest.TestCase):
    def test_all_pages(self):
        host, tmp, logged = FakeHost(), tempfile.TemporaryDirectory(), []
        self.addCleanup(tmp.cleanup)
        worker = mock.Mock(return_value=mock.Mock(_paused=False))

        def use(a):
            """Runs in place of the first build, inside the main loop."""
            a.build()
            a.flush()
            a.on_tickers([{"symbol": "BTCUSDT", "lastPrice": "45000.5", "priceChange": "10", "volume": "1",
                           "priceChangePercent": "0.5", "highPrice": "46000", "lowPrice": "44000"}], 40.0)
            a.symbol_menu("BTCUSDT")
            labels = {i["label"]: i["do"] for i in a.sheet["items"]}
            labels["Copy price"]()
            labels["Open on binance.com"]()
            a.typed("btc")
            a.add("DOGEUSDT")
            for fn in [t[1] for t in a.timers._t.values()]:
                fn()
            a.open_chart("ETHUSDT")
            a.show_page("settings")
            a.draft.update(proxy_type="socks5", keep_screen_on=True)
            a._build_settings(100)
            a.timers._t["settings_scroll"][1]()
            a.tap_setting("about")
            a.show_page("list")
            a.remove("DOGEUSDT")
            a.pull_refresh()
            a.end_refresh()
            a.flush()
            host.event("resume")
            host.event("back")  # closes the sheet
            host.event("back")  # ends the app

        with mock.patch.dict(os.environ, HOME=tmp.name), mock.patch.object(app, "CONFIG", app.CONFIG), \
                mock.patch.object(app, "log", lambda *a: logged.append(" ".join(map(str, a)))), \
                mock.patch.multiple(core, Prices=worker, Candles=worker, Sparks=worker), \
                mock.patch.object(app.App, "guard", autospec=True, side_effect=lambda a, fn, *args: (
                    use(a) if fn == a.build else fn(*args))):
            android_main.main(host)
        os.close(host.fd)
        self.assertEqual(logged, [])
        self.assertEqual(host.used - KNOWN, set())
        self.assertIn("finishActivity", host.used)
        self.assertEqual(host.copied, ["45000.5"])
        self.assertEqual(host.urls, ["https://www.binance.com/en/trade/BTC_USDT?type=spot"])
        self.assertIn((1080, 2100), host.shown.values())
        saved = json.loads((Path(tmp.name) / "config.json").read_text())
        self.assertEqual((saved["proxy_type"], saved["keep_screen_on"]), ("socks5", True))


if __name__ == "__main__":
    unittest.main()
