# Binance Price for Termux:GUI

The desktop app as a native window on Android: live watchlist, candlestick charts, encrypted DNS and proxy
support. `net.py` is used unchanged; the user interface is new and made for touch.

| Watchlist | Chart | Settings |
|---|---|---|
| <img src="../docs/screenshots/termux-list.png" alt="Watchlist with live prices" width="260"> | <img src="../docs/screenshots/termux-chart.png" alt="Chart with Bollinger Bands, volume, RSI and MACD" width="260"> | <img src="../docs/screenshots/termux-settings.png" alt="Settings" width="260"> |

![Chart in landscape](../docs/screenshots/termux-landscape.png)

Without Termux: the same app as an [APK](../android/README.md).

## Install

Needs [Termux](https://github.com/termux/termux-app), [Termux:GUI](https://github.com/termux/termux-gui) and
[Termux:Widget](https://github.com/termux/termux-widget), all from the same source (GitHub or F-Droid). In Termux:

```bash
git clone https://github.com/richardyusan/py-binance-price.git
bash py-binance-price/termux/install.sh                  # or: install.sh "Another name"
```

The script installs `python`, `python-pillow` and `termuxgui` if they are missing, copies the app to
`~/binance-price` and creates the shortcut `tasks/Binance Price.sh` with its icon. Start it from the
Termux:Widget list on the home screen. Run the script again to update; coins and settings are kept.

## Use

| Action | How |
|---|---|
| Add a coin | Type `BTC`, `ETHBTC` or `PERP BTC` (futures), then tap a suggestion or **Add** |
| Open the chart | Tap a card |
| Move, remove, open on Binance, copy the price | Hold a card. Copying needs the `termux-api` package and app |
| Sort | Tap a name above the list, tap again to reverse |
| Refresh now | Pull the list down |
| Connection details | Tap the title |
| Chart: move / zoom | Drag / pinch. Double tap goes back to the latest candles |
| Chart: values of one candle | Hold, then move the finger |

Updates stop completely while the window is hidden or the screen is off: no network, no CPU.

## Different from the desktop app

- Settings are saved automatically, in `~/binance-price/config.json`. The keys are the same as on the desktop.
- An unknown symbol no longer stops all prices; it is shown as "Unavailable" and stays in the list.
- Symbols with non-Latin letters work.
- Updates slow down before Binance's rate limit is reached, and stop for as long as Binance asks after HTTP 429 / 418.
- The symbol list is cached for 12 hours, which saves about 170 KB per start.
- An empty or invalid custom DNS server means Cloudflare, not the system DNS.
- New: 24 h mini charts, moving through the chart history. Not included: system tray, always on top.

## Problems

The log is `~/.cache/binance-price.log`. If no window opens, open the Termux:GUI app once and try again.

To uninstall, delete `~/binance-price`, `~/.shortcuts/tasks/Binance Price.sh` and
`~/.shortcuts/icons/Binance Price.sh.png`.

## Files

| File | Content |
|---|---|
| `app.py` | Main loop, pages, touch handling |
| `draw.py`, `chartview.py` | Drawing with Pillow |
| `gui.py` | Safe layer over `termuxgui`. Read its comments before changing GUI calls |
| `core.py`, `indicators.py` | Logic without a user interface |

Tests, without a phone: `python -m unittest discover -s termux/tests`. The user interface tests are skipped if
`termuxgui` is not installed. The [APK](../android/README.md) is built from the same files.
