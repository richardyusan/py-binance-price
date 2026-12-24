"""Thin, defensive layer over the termuxgui library.

The library assumes that the plugin is always there and the window is always
visible. In practice:
- When the connection closes, its read loop spins forever at 100% CPU.
  Here every read detects the end of the stream and raises Disconnected.
- While the window is hidden the plugin queues every call, answers reads only
  after the window returns, and refuses to create views. So the app only talks
  to the plugin while visible; `on_stall` covers the short race in between.
"""

from __future__ import annotations

import base64
import collections
import json
import mmap
import os
import select
import socket
import struct
import time
import zlib

import termuxgui as tg
import termuxgui.msg as tgmsg


class Disconnected(Exception):
    """Termux:GUI is gone (closed, killed or crashed)."""


on_stall = None        # called with the seconds waited so far, every STALL_S without an answer
STALL_S = 3.0
MAX_MESSAGE = 64 << 20


def _read_exact(sock: socket.socket, n: int, fds: list | None = None) -> bytes:
    out = bytearray()
    while len(out) < n:
        waited = 0.0
        while not select.select([sock], [], [], STALL_S)[0]:
            waited += STALL_S
            if on_stall:
                on_stall(waited)
        if fds is None:
            part = sock.recv(n - len(out))
        else:
            part, new, _, _ = socket.recv_fds(sock, n - len(out), 4)
            fds.extend(new)
        if not part:
            raise Disconnected("connection closed by Termux:GUI")
        out += part
    return bytes(out)


def _read_msg(sock: socket.socket, fds: list | None = None):
    size = int.from_bytes(_read_exact(sock, 4, fds), "big")
    if size > MAX_MESSAGE:
        raise Disconnected("invalid message from Termux:GUI")
    return json.loads(_read_exact(sock, size, fds).decode("utf-8"))


tgmsg.read_msg = _read_msg  # used by Connection.send_read_msg through the module


class WakeQueue:
    """Queue whose put() wakes the select() of the main loop."""

    def __init__(self):
        self._items = collections.deque()
        self.r, self._w = os.pipe()
        os.set_blocking(self.r, False)
        os.set_blocking(self._w, False)

    def put(self, item):
        self._items.append(item)
        try:
            os.write(self._w, b"x")
        except BlockingIOError:
            pass  # pipe is full: the loop will wake up anyway

    def drain(self) -> list:
        try:
            while len(os.read(self.r, 4096)) == 4096:
                pass
        except BlockingIOError:
            pass
        out = []
        while self._items:
            out.append(self._items.popleft())
        return out


def next_events(conn: tg.Connection, wake: WakeQueue, timeout: float | None) -> list[tg.event.Event]:
    """Wait for events or a wake-up; returns all events that are ready."""
    ev = conn._event
    ready = select.select([ev, wake.r], [], [], timeout)[0]
    out = []
    while ev in ready and len(out) < 500:
        out.append(tg.event.Event(_read_msg(ev)))
        ready = select.select([ev], [], [], 0)[0]
    return out


# --------------------------------------------------------------------------
# Image views
# --------------------------------------------------------------------------
class BufferPool:
    """Memory shared with the plugin. In Termux:GUI 0.1.6 the call "deleteBuffer"
    breaks the connection, so buffers are never deleted: a buffer that is not
    needed any more is used again for the next view of the same size. The plugin
    releases all of them when the app ends."""

    LIMIT = 200 << 20   # bytes; beyond that new canvases send PNG images

    def __init__(self, conn: tg.Connection):
        self.c = conn
        self.used = 0
        self._free: dict[tuple[int, int], list] = {}

    def take(self, w: int, h: int) -> tuple[int, mmap.mmap] | None:
        """(buffer id, memory), or None if there is no shared memory."""
        if self._free.get((w, h)):
            return self._free[w, h].pop()
        size = w * h * 4
        if self.used + size > self.LIMIT:
            return None
        self.c.send_msg({"method": "addBuffer", "params": {"w": w, "h": h, "format": "ARGB888"}})
        fds: list[int] = []
        bid = _read_msg(self.c._main, fds)
        try:
            if bid == -1 or not fds:
                return None
            mem = mmap.mmap(fds[0], size)
        except (OSError, ValueError):
            return None
        finally:
            for fd in fds:
                os.close(fd)  # the mapping stays valid
        self.used += size
        return bid, mem

    def give_back(self, w: int, h: int, buffer):
        self._free.setdefault((w, h), []).append(buffer)


class Canvas:
    """ImageView that shows Pillow images pixel by pixel: through shared memory
    if it has a pool (fixed size, frequent updates), otherwise as PNG."""

    def __init__(self, act: tg.Activity, parent, w: int, h: int, pool: BufferPool | None = None):
        self.act, self.w, self.h, self.pool = act, w, h, pool
        self.view = tg.ImageView(act, parent)
        self.view.setlinearlayoutparams(0)
        self.view.setdimensions(w, h, px=True)
        self.visible = True
        self._buffer = None

    @property
    def id(self) -> int:
        return self.view.id

    def show(self, img):
        if img.size != (self.w, self.h):
            if self.pool:
                raise ValueError(f"image {img.size} for a canvas of {(self.w, self.h)}")
            self.w, self.h = img.size
            self.view.setdimensions(self.w, self.h, px=True)
        show_pixels = getattr(self.act.c, "show_pixels", None)
        if show_pixels:  # the APK (android/) has the views in its own process
            show_pixels(self.id, img)
            return
        first = self.pool is not None and self._buffer is None
        if first:
            self._buffer = self.pool.take(self.w, self.h)
        if self._buffer is None:
            self.pool = None
            self.view.setimage(to_png(img))
            return
        bid, mem = self._buffer
        mem[:] = img.tobytes()  # RGBA; opaque or black, so premultiplied alpha is the same
        self.act.c.send_msg({"method": "blitBuffer", "params": {"bid": bid}})
        if first:
            self.act.c.send_msg({"method": "setBuffer", "params": {
                "aid": self.act.aid, "id": self.id, "bid": bid}})
        self.view.refresh()

    def set_visible(self, on: bool):
        if on != self.visible:
            self.visible = on
            self.view.setvisibility(tg.View.VISIBLE if on else tg.View.GONE)

    def free(self):
        """Hand the buffer back; only call this after the view is gone."""
        if self._buffer is not None:
            self.pool.give_back(self.w, self.h, self._buffer)
            self._buffer = None

    def delete(self):
        self.view.delete()
        self.free()


def to_png(img) -> bytes:
    """Minimal PNG encoder for flat graphics: no row filters, fast compression.
    Pillow tries every filter on every row and takes about 8 times as long."""
    if img.mode == "RGBA" and img.getextrema()[3][0] == 255:
        img = img.convert("RGB")
    elif img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA")
    w, h = img.size
    raw, stride = img.tobytes(), w * len(img.mode)
    rows = b"".join([b"\0" + raw[i:i + stride] for i in range(0, len(raw), stride)])

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2 if img.mode == "RGB" else 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))


def to_base64_png(img) -> str:
    return base64.b64encode(to_png(img)).decode("ascii")


def touch_points(value: dict) -> list[dict]:
    """Pointers of a touch event. Plugin versions differ: a flat list, or a list
    of lists with the history of a move (newest last)."""
    p = value.get("pointers") or []
    while p and isinstance(p[0], list):
        p = p[-1]
    return p


class Timers:
    """Named one-shot timers for the main loop."""

    def __init__(self):
        self._t: dict[str, tuple[float, object]] = {}

    def set(self, name: str, seconds: float, fn):
        self._t[name] = (time.monotonic() + seconds, fn)

    def cancel(self, name: str):
        self._t.pop(name, None)

    def active(self, name: str) -> bool:
        return name in self._t

    def timeout(self) -> float | None:
        if not self._t:
            return None
        return max(0.0, min(t for t, _ in self._t.values()) - time.monotonic())

    def due(self) -> list:
        now = time.monotonic()
        names = [n for n, (t, _) in self._t.items() if t <= now]
        return [self._t.pop(n)[1] for n in names]
