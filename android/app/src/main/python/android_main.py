"""Start of the Android app (APK). The app itself is termux/app.py; Gui.java takes
the place of the Termux:GUI plugin."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path

import app


class Connection:
    """What app.py and termuxgui need from termuxgui.Connection."""

    def __init__(self, host):
        self._host = host
        self._event, other_end = socket.socketpair()
        with other_end:
            host.connect(other_end.fileno())  # Java keeps a duplicate

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._event.close()

    def send_msg(self, msg: dict):
        self._host.send(json.dumps(msg))

    def send_read_msg(self, msg: dict):
        return json.loads(self._host.request(json.dumps(msg)))

    def toast(self, text: str, long: bool = False):
        self.send_msg({"method": "toast", "params": {"text": text, "long": long}})

    def show_pixels(self, view_id: int, img):
        self._host.showPixels(view_id, img.width, img.height, img.convert("RGBA").tobytes())

    def copy(self, text: str):
        self._host.copy(text)

    def open_url(self, url: str) -> bool:
        return self._host.openUrl(url)


class AndroidApp(app.App):
    EDITION = "Android"
    ABOUT_NOTE = ""

    @staticmethod
    def can_copy() -> bool:
        return True

    def copy(self, text: str):
        self.c.copy(text)

    def open_url(self, url: str):
        if not self.c.open_url(url):
            self.c.toast("Cannot open the browser")


def main(host):
    app.CONFIG = Path(os.environ["HOME"]) / "config.json"  # the private folder of the app
    with Connection(host) as conn:
        a = AndroidApp(conn)
        try:
            a.run()
        finally:
            a.close()
