# Binance Price for Android (APK)

The [Termux version](../termux/README.md) as a normal Android app: one APK, no Termux and no plugins needed. It has
the same watchlist, charts, encrypted DNS and proxy settings. Python is included in the APK
([Chaquopy](https://chaquo.com/chaquopy/)).

| Watchlist | Chart |
|---|---|
| <img src="../docs/screenshots/android-list.png" alt="Watchlist with live prices" width="260"> | <img src="../docs/screenshots/android-chart.png" alt="Chart with Bollinger Bands and volume" width="260"> |

## Install

Needs Android 7 or newer on a 64-bit ARM phone (nearly all phones since 2017). Download
`BinancePrice-<version>-arm64.apk` from the
[latest release](https://github.com/richardyusan/py-binance-price/releases/latest), open it, and allow the
installation from this source when Android asks. An update is installed over the old version; coins and
settings are kept, as long as both APKs are signed with the same key.

The only permission is internet access. Updates stop while the app is not visible. See
[Use](../termux/README.md#use) for the gestures. Settings are kept in the private folder of the app and are not part
of Android backups, because they may hold a proxy password.

## Build

Needs JDK 17 or newer, Python 3.13 and the Android SDK (`ANDROID_HOME`) with `platforms;android-36`.

```bash
cd android
./gradlew assembleRelease          # app/build/outputs/apk/release/
```

For an emulator on a PC add `-Pabis=x86_64`. `assembleDebug` needs no signing key.

### Signing key

Android only installs signed APKs, and only accepts an update that is signed with the same key. Create a key once and
keep it safe; `release.jks` and `keystore.properties` are ignored by git and must never be published:

```bash
keytool -genkeypair -keystore release.jks -alias binance-price -keyalg RSA -keysize 4096 -validity 10950
```

Then create `android/keystore.properties`:

```properties
storeFile=release.jks
storePassword=...
keyAlias=binance-price
keyPassword=...
```

## How it works

| File | Content |
|---|---|
| `../termux/*.py`, `../net.py` | The app. The build copies these files; there is no second version of them |
| `app/src/main/python/android_main.py` | Start, clipboard and browser |
| `app/src/main/java/.../Gui.java` | Answers the messages that the Termux version sends to the Termux:GUI plugin |
| `app/src/main/java/.../MainActivity.java` | The window: system bars, back button, life cycle |

The version number comes from `APP_VERSION` in `termux/core.py`.

If the Python app starts to use another Termux:GUI message, add it to `Gui.java`. `termux/tests/test_android.py`
finds missing ones without a phone:

```bash
pip install pillow termuxgui
python -m unittest discover -s termux/tests
```

Errors are in the system log: `adb logcat -s BinancePrice python.stderr`.
