"""App logic without any GUI: configuration, formatting, symbols and the
background workers. Ported from binance_viewer.py; the network code is net.py,
used unchanged."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import threading
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote

import net
from indicators import DEFAULT_INDICATORS, INDICATORS, INTERVALS
from net import (DNS_MODES, DNS_PROVIDERS, FUTURES_HOST, MIN_REFRESH_MS, PERP_PREFIX, PERP_SINGLE_MAX,
                 BinanceClient, ChartWorker, FuturesClient, PriceWorker, Resolver, is_perp,
                 normalize_symbol, raw_symbol)

APP_NAME = "Binance Price"
APP_VERSION = "1.3.0"
APP_URL = "https://github.com/richardyusan/py-binance-price"

API_HOSTS = ("data-api.binance.vision", "api.binance.com", "api1.binance.com",
             "api2.binance.com", "api3.binance.com", "api4.binance.com", "api.binance.us")

# Same keys as the desktop config.json, so a desktop file can be copied over.
# Desktop-only keys (tray, geometry...) are kept if present, but not used.
DEFAULT_CONFIG: dict = {
    "favorites": ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"],
    "refresh_ms": 1000,
    "api_host": "data-api.binance.vision",
    "dns_provider": "cloudflare",
    "dns_mode": "doh",
    "dns_custom": "",
    "dns_fallback": True,
    "proxy_type": "none",
    "proxy_host": "",
    "proxy_port": 8080,
    "proxy_user": "",
    "proxy_password": "",
    "proxy_remote_dns": True,
    "flash": True,
    "sort_column": None,
    "sort_reverse": False,
    "chart_interval": "15m",
    "chart_style": "candles",
    "chart_indicators": dict(DEFAULT_INDICATORS),
    # Termux version only
    "sparklines": True,
    "keep_screen_on": False,
}
SORT_FIELDS = {"price": "lastPrice", "change": "priceChange", "pct": "priceChangePercent",
               "high": "highPrice", "low": "lowPrice", "volume": "quoteVolume"}


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
def clean_config(data) -> dict:
    """Defaults + the valid parts of `data`. A damaged file never stops the app."""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if not isinstance(data, dict):
        return cfg
    for k, v in data.items():
        if k not in DEFAULT_CONFIG:
            cfg[k] = v  # desktop-only setting: keep it
        elif isinstance(DEFAULT_CONFIG[k], bool):
            if isinstance(v, bool):
                cfg[k] = v
        elif isinstance(DEFAULT_CONFIG[k], str) and isinstance(v, str):
            cfg[k] = v
    if isinstance(data.get("favorites"), list):
        favs = (normalize_symbol(s) for s in data["favorites"] if isinstance(s, str))
        cfg["favorites"] = list(dict.fromkeys(s for s in favs if s and s != PERP_PREFIX))
    for key, low, high in (("refresh_ms", MIN_REFRESH_MS, 3_600_000), ("proxy_port", 1, 65535)):
        try:
            cfg[key] = min(high, max(low, int(data.get(key, cfg[key]))))
        except (TypeError, ValueError, OverflowError):
            pass
    if data.get("sort_column") in ("symbol", *SORT_FIELDS):
        cfg["sort_column"] = data["sort_column"]
    ind = data.get("chart_indicators")
    if isinstance(ind, dict):
        cfg["chart_indicators"] = {k: bool(ind.get(k, DEFAULT_INDICATORS[k])) for k in INDICATORS}
    for key, allowed in (("dns_provider", DNS_PROVIDERS), ("dns_mode", DNS_MODES),
                         ("proxy_type", net.PROXY_TYPES), ("chart_interval", INTERVALS),
                         ("chart_style", ("candles", "line"))):
        if cfg[key] not in allowed:
            cfg[key] = DEFAULT_CONFIG[key]
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", cfg["api_host"]):
        cfg["api_host"] = DEFAULT_CONFIG["api_host"]
    return cfg


def load_config(path: Path) -> dict:
    try:
        return clean_config(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return clean_config(None)
    except (OSError, ValueError):
        try:  # unreadable JSON: keep a copy instead of overwriting it later
            os.replace(path, path.with_suffix(".broken.json"))
        except OSError:
            pass
        return clean_config(None)


def write_json(path: Path, data):
    """Atomic, readable by this app only (config.json may hold a proxy password)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def custom_servers(cfg: dict) -> list[str]:
    """The valid IPv4 addresses in the custom DNS field."""
    out = []
    for part in re.split(r"[,;\s]+", str(cfg.get("dns_custom") or "")):
        try:
            out.append(str(ipaddress.IPv4Address(part)))
        except ValueError:
            pass
    return out


def make_resolver(cfg: dict) -> Resolver:
    provider, custom = cfg.get("dns_provider", "cloudflare"), custom_servers(cfg)
    if provider == "custom" and not custom:
        provider = "cloudflare"  # net.py would silently use the (hijackable) system DNS
    return Resolver(provider, cfg.get("dns_mode", "doh"), custom, fallback=bool(cfg.get("dns_fallback", True)))


# --------------------------------------------------------------------------
# Formatting
# --------------------------------------------------------------------------
def fmt_price(value: str, tick: Decimal | None) -> str:
    d = Decimal(value)
    if tick is not None and tick > 0:
        places = max(0, -tick.as_tuple().exponent)
        return f"{d:,.{places}f}"
    s = f"{d:,.8f}"
    return s.rstrip("0").rstrip(".") or "0"


def fmt_chart_price(value: float, tick: Decimal | None) -> str:
    if tick is not None and tick > 0:
        return f"{value:,.{max(0, -tick.as_tuple().exponent)}f}"
    return f"{value:,.2f}" if value >= 100 else f"{value:,.6g}"


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.2f} GB"


def fmt_volume(value) -> str:
    v = float(value)
    for unit, div in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(v) >= div:
            return f"{v / div:,.2f}{unit}"
    return f"{v:,.2f}"


def fmt_every(ms: int) -> str:
    return f"{ms / 1000:g} s"


# --------------------------------------------------------------------------
# Symbols
# --------------------------------------------------------------------------
QUOTES = ("USDT", "USDC", "FDUSD", "TUSD", "BUSD", "USD1", "USD", "BTC", "ETH", "BNB", "TRY", "EUR",
          "BRL", "JPY", "IDR", "GBP", "AUD", "ARS", "MXN", "PLN", "ZAR", "UAH", "RON", "CZK", "COP")


def split_symbol(symbol: str, info: dict | None = None) -> tuple[str, str]:
    """BTCUSDT -> (BTC, USDT); uses the exchange data once it is loaded."""
    name = raw_symbol(symbol)
    if info and info.get("base") and info.get("quote") and name.startswith(info["base"]):
        return info["base"], info["quote"]
    for q in QUOTES:
        if name.endswith(q) and len(name) > len(q):
            return name[:-len(q)], q
    return name, ""


def autocomplete(text: str, exchange: dict, limit: int = 60) -> list[str]:
    q = normalize_symbol(text)
    if not q or not exchange:
        return []
    perp_only = is_perp(q)
    needle = raw_symbol(q)
    groups: tuple[list, ...] = ([], [], [], [])  # spot starts, perp starts, spot contains, perp contains
    for sym in sorted(exchange, key=lambda k: (is_perp(k), k)):
        perp = is_perp(sym)
        if perp_only and not perp:
            continue
        name = raw_symbol(sym)
        if name.startswith(needle):
            groups[1 if perp else 0].append(sym)
        elif needle in name:
            groups[3 if perp else 2].append(sym)
    top = [x for x in (needle, needle + "USDT", PERP_PREFIX + needle, PERP_PREFIX + needle + "USDT")
           if x in exchange and (is_perp(x) or not perp_only)]
    rest = [x for g in groups for x in g if x not in top]
    return (top + rest)[:limit]


def resolve_symbol(text: str, exchange: dict, loaded: set[str]) -> tuple[str | None, str | None]:
    """User input -> (symbol, None) or (None, reason). "BTC" becomes BTCUSDT."""
    s = normalize_symbol(text)
    if not s or s == PERP_PREFIX:
        return None, "Type a symbol first, for example BTC"
    market = "futures" if is_perp(s) else "spot"
    if market in loaded and s not in exchange:
        if s + "USDT" in exchange:
            return s + "USDT", None
        kind = "futures (perpetual)" if market == "futures" else "spot"
        return None, f"Unknown {kind} symbol: {raw_symbol(s)}"
    return s, None


def sort_symbols(symbols: list[str], rows: dict[str, dict], column: str | None, reverse: bool) -> list[str]:
    if not column:
        return list(symbols)

    def key(sym):
        if column == "symbol":
            return raw_symbol(sym), is_perp(sym)
        try:
            return float(rows[sym][SORT_FIELDS[column]])
        except (KeyError, TypeError, ValueError):
            return float("-inf")
    return sorted(symbols, key=key, reverse=reverse)


def binance_url(symbol: str, info: dict | None) -> str:
    if is_perp(symbol):
        return "https://www.binance.com/en/futures/" + quote(raw_symbol(symbol))
    base, quote_asset = split_symbol(symbol, info)
    return f"https://www.binance.com/en/trade/{quote(base)}_{quote(quote_asset)}?type=spot"


def parse_ticker(t: dict) -> dict | None:
    """The ticker with every number checked, or None if something is missing."""
    try:
        for k in ("lastPrice", "priceChange", "highPrice", "lowPrice"):
            if not Decimal(t[k]).is_finite():
                return None
        float(t["priceChangePercent"]), float(t.get("quoteVolume", "0"))
        return t
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return None


# --------------------------------------------------------------------------
# REST clients: net.py plus fixes for problems the desktop app still has
# --------------------------------------------------------------------------
class _Polite:
    """After HTTP 429 / 418 (rate limit) no request goes to that host until the
    limit is over: continuing would turn it into an IP ban."""

    _blocked: dict[str, float] = {}

    def _get(self, path: str):
        wait = self._blocked.get(self.host, 0) - time.time()
        if wait > 0:
            raise RuntimeError(f"rate limited by Binance, waiting {wait:.0f} s")
        try:
            return super()._get(path)
        except RuntimeError as e:
            if str(e).startswith(("HTTP 429", "HTTP 418")):
                self._blocked[self.host] = time.time() + ban_seconds(str(e))
            raise

    def _klines(self, base: str, symbol: str, interval: str, limit: int) -> list[tuple]:
        rows = self._get(f"{base}?symbol={quote(raw_symbol(symbol))}&interval={interval}&limit={limit}")
        return [(r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]), r[6]) for r in rows]


def ban_seconds(message: str, now: float | None = None) -> float:
    """"... IP banned until 1659146400000 ..." -> seconds left; 60 if not given."""
    m = re.search(r"until (\d{13})", message)
    if not m:
        return 60.0
    return max(5.0, int(m.group(1)) / 1000 - (time.time() if now is None else now))


class SpotClient(_Polite, BinanceClient):
    """One unknown symbol makes Binance reject the whole batch (HTTP 400). Find
    it by halving, remember it, and still return the prices of all others."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.bad: set[str] = set()

    def tickers(self, symbols: list[str]) -> list[dict]:
        good = [s for s in symbols if s not in self.bad]
        out = []
        for i in range(0, len(good), net.MAX_SYMBOLS_PER_REQUEST):
            out += self._batch(good[i:i + net.MAX_SYMBOLS_PER_REQUEST])
        return out

    def _batch(self, symbols: list[str]) -> list[dict]:
        arr = quote(json.dumps(symbols, separators=(",", ":"), ensure_ascii=False))
        try:
            return self._get(f"/api/v3/ticker/24hr?symbols={arr}&type=FULL")
        except RuntimeError as e:
            if not str(e).startswith("HTTP 400"):
                raise
        if len(symbols) == 1:
            self.bad.add(symbols[0])
            return []
        mid = len(symbols) // 2
        return self._batch(symbols[:mid]) + self._batch(symbols[mid:])

    def klines(self, symbol: str, interval: str, limit: int = 500) -> list[tuple]:
        return self._klines("/api/v3/klines", symbol, interval, limit)


class PerpClient(_Polite, FuturesClient):
    def tickers(self, symbols: list[str]) -> list[dict]:
        raw = [raw_symbol(s) for s in symbols]
        rows = []
        if len(raw) <= PERP_SINGLE_MAX:
            for sym in raw:
                try:
                    rows.append(self._get(f"/fapi/v1/ticker/24hr?symbol={quote(sym)}"))
                except RuntimeError as e:
                    if not str(e).startswith("HTTP 400"):
                        raise
        else:
            want = set(raw)
            rows = [r for r in self._get("/fapi/v1/ticker/24hr") if r.get("symbol") in want]
        return [dict(r, symbol=PERP_PREFIX + r["symbol"]) for r in rows]

    def klines(self, symbol: str, interval: str, limit: int = 500) -> list[tuple]:
        return self._klines("/fapi/v1/klines", symbol, interval, limit)


def safe_interval_ms(symbols: list[str], wanted_ms: int) -> int:
    """Polling stays below half of Binance's limits (6000 / 2400 weight a minute)."""
    spot = sum(not is_perp(s) for s in symbols)
    perp = len(symbols) - spot
    full, rest = divmod(spot, net.MAX_SYMBOLS_PER_REQUEST)
    spot_weight = full * 40 + (40 if rest > 20 else 2 if rest else 0)
    perp_weight = 40 if perp > PERP_SINGLE_MAX else perp
    return max(MIN_REFRESH_MS, int(wanted_ms), spot_weight * 60_000 // 3000, perp_weight * 60_000 // 1200)


# --------------------------------------------------------------------------
# Workers
# --------------------------------------------------------------------------
class _SafeClients:
    """Makes a net.py worker use the clients above."""

    def _get_client(self, market: str = "spot"):
        client = super()._get_client(market)
        cls = PerpClient if market == "futures" else SpotClient
        if type(client) is not cls:  # fresh and not connected yet
            client = self._clients[market] = cls(client.host, client.resolver, proxy=client.proxy)
        return client


class Prices(_SafeClients, PriceWorker):
    """PriceWorker with a symbol list cached on disk (it is a 6 MB download)."""

    CACHE_AGE = 12 * 3600

    def __init__(self, out_q, host, resolver, proxy=None, cache_dir: Path | None = None):
        super().__init__(out_q, host, resolver, proxy)
        self.cache_dir = cache_dir

    def _cache_file(self, host: str) -> Path | None:
        return self.cache_dir / f"symbols-{host}.json" if self.cache_dir else None

    def _read_cache(self, host: str) -> tuple[float, dict]:
        """(age in seconds, exchange info), or (inf, {}) without a usable cache."""
        path = self._cache_file(host)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            info = {s: {"tick": Decimal(t) if t else None, "base": b, "quote": q}
                    for s, (t, b, q) in raw["symbols"].items()}
            age = time.time() - float(raw["time"])
            return (age if age >= 0 else float("inf")), info
        except (AttributeError, OSError, KeyError, TypeError, ValueError, InvalidOperation):
            return float("inf"), {}

    def _write_cache(self, host: str, info: dict):
        path = self._cache_file(host)
        if path is None:
            return
        try:
            write_json(path, {"time": time.time(), "symbols": {
                s: [str(i["tick"]) if i["tick"] is not None else "", i["base"], i["quote"]]
                for s, i in info.items()}})
        except OSError:
            pass

    def _load_exchange_info(self, gen: int, host: str, resolver: Resolver, proxy):
        """Cached lists first, then the network; failures are retried with a
        growing delay (the desktop app retries on every price update)."""
        todo = []
        for market, cls, h in (("spot", SpotClient, host), ("futures", PerpClient, FUTURES_HOST)):
            age, info = self._read_cache(h)
            if info and gen == self._client_gen:
                self.out_q.put(("exchange_info", market, info))
            if not info or age > self.CACHE_AGE:
                todo.append((market, cls, h))
        delay = 5
        while todo and gen == self._client_gen and not self._stop_evt.is_set():
            if self._paused:
                self._stop_evt.wait(1)
                continue
            for item in list(todo):
                market, cls, h = item
                client = cls(h, resolver, timeout=20, proxy=proxy)
                try:
                    info = client.exchange_info()
                    if not info:
                        raise RuntimeError("empty symbol list")
                    todo.remove(item)
                    self._write_cache(h, info)
                    if gen == self._client_gen:
                        self.out_q.put(("exchange_info", market, info))
                except Exception as e:
                    if gen == self._client_gen:
                        self.out_q.put(("exchange_info_failed", market, str(e)))
                finally:
                    client.close()
            if todo:
                self._stop_evt.wait(delay)
                delay = min(300, delay * 2)


class Candles(_SafeClients, ChartWorker):
    pass


class Sparks(_SafeClients, net._Worker):
    """Closing prices of the last 24 hours for the small chart on each card."""

    EVERY, RETRY = 300, 60
    INTERVAL, COUNT = "30m", 48

    def __init__(self, out_q, host, resolver, proxy=None):
        super().__init__(out_q, host, resolver, proxy)
        self._symbols: list[str] = []
        self._due: dict[str, float] = {}

    def set_symbols(self, symbols: list[str]):
        with self._lock:
            self._symbols = list(symbols)
        self._wake.set()

    def run(self):
        while not self._stop_evt.is_set():
            if self._idle_while_paused():
                continue
            with self._lock:
                symbols = list(self._symbols)
            now = time.monotonic()
            due = [s for s in symbols if self._due.get(s, 0) <= now]
            if due:
                s = due[0]  # one per round, so pausing and list changes act at once
                client = self._get_client("futures" if is_perp(s) else "spot")
                try:
                    closes = [c[4] for c in client.klines(s, self.INTERVAL, self.COUNT)]
                    self._due[s] = now + self.EVERY
                    self.out_q.put(("spark", s, closes))
                except Exception:  # decoration only: try again later
                    self._due[s] = now + self.RETRY
                    client.close()
                continue
            self._close_clients()  # nothing to do for minutes: drop the connection
            self._sleep(max(1.0, min((self._due[s] for s in symbols), default=now + 3600) - now))
        self._close_clients()


def test_connection(cfg: dict, done):
    """Try the network settings of `cfg` in the background; done(ok, message)."""
    def run():
        started = time.perf_counter()
        client = None
        try:
            proxy, _ = net.make_proxy(cfg, cfg["api_host"])
            client = SpotClient(cfg["api_host"], make_resolver(cfg), timeout=10, proxy=proxy)
            client._get("/api/v3/ping")
            info = client.conn_info or {}
            route = info.get("ip") or ""
            if info.get("proxy"):
                route = (route + " " if route else "") + f"via {info['proxy']}"
            done(True, f"OK in {1000 * (time.perf_counter() - started):.0f} ms  ·  {route}  ·  {info.get('dns', '')}")
        except Exception as e:
            done(False, str(e) or type(e).__name__)
        finally:
            if client:
                client.close()
    threading.Thread(target=run, daemon=True).start()
