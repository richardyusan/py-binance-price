#!/data/data/com.termux/files/usr/bin/bash
# Installs Binance Price for Termux:GUI with a Termux:Widget shortcut. Run it in Termux:
#   bash termux/install.sh [NAME]
# NAME is the name of the shortcut (default "Binance Price"). Running it again updates the
# app; favorites and settings are kept.
set -euo pipefail

NAME="${1:-Binance Price}"
[[ "$NAME" =~ ^[A-Za-z0-9][A-Za-z0-9\ ._-]*$ ]] || { echo "Name: letters, digits, space . _ - only" >&2; exit 1; }
[[ "${PREFIX:-}" == */com.termux/files/usr ]] || { echo "Run this inside Termux." >&2; exit 1; }

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SLUG="$(printf '%s' "$NAME" | tr 'A-Z ' 'a-z-')"
APP="$HOME/$SLUG"
SHORTCUT="$HOME/.shortcuts/tasks/$NAME.sh"
ICON="$HOME/.shortcuts/icons/$NAME.sh.png"
MARK="# binance-price termux shortcut"

if [ -e "$SHORTCUT" ] && ! grep -qF "$MARK" "$SHORTCUT"; then
  echo "A different shortcut named \"$NAME\" exists. Choose another name: bash install.sh \"My name\"" >&2; exit 1
fi
if [ -e "$APP" ] && [ ! -f "$APP/chartview.py" ]; then
  echo "$APP exists and is not this app. Choose another name: bash install.sh \"My name\"" >&2; exit 1
fi

command -v python >/dev/null || pkg install -y python
python -c 'import PIL.ImageFont' 2>/dev/null || pkg install -y python-pillow
python -c 'import termuxgui' 2>/dev/null || pip install termuxgui
/system/bin/pm path com.termux.gui >/dev/null 2>&1 ||
  echo "Note: the Termux:GUI app was not found. Install it from https://github.com/termux/termux-gui/releases"

mkdir -p "$APP" "$HOME/.shortcuts/tasks" "$HOME/.shortcuts/icons" "$HOME/.cache"
chmod 700 "$APP"
for f in app.py chartview.py core.py draw.py gui.py indicators.py ../net.py ../icon.png; do
  install -m 600 "$SRC/$f" "$APP/$(basename "$f")"
done
python -m compileall -q "$APP"

cat > "$SHORTCUT.tmp" <<LAUNCHER
#!$PREFIX/bin/bash
$MARK
export PREFIX="$PREFIX" HOME="$HOME" TMPDIR="$PREFIX/tmp"
# ~/bin/gui-shim may hold a termux-am that also wakes a stopped Termux:GUI
export PATH="\$HOME/bin/gui-shim:\$PREFIX/bin:/system/bin"
LOG="\$HOME/.cache/$SLUG.log"
[ -f "\$LOG" ] && [ "\$(stat -c %s "\$LOG")" -gt 200000 ] && mv -f "\$LOG" "\$LOG.1"
exec >> "\$LOG" 2>&1 < /dev/null
echo "\$(date '+%F %T') start"
exec python "$APP/app.py"
LAUNCHER
chmod 700 "$SHORTCUT.tmp"
mv -f "$SHORTCUT.tmp" "$SHORTCUT"
install -m 600 "$SRC/../icon.png" "$ICON"

echo "Installed in $APP"
echo "Start it from the Termux:Widget list: tasks/$NAME.sh"
