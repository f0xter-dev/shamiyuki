#!/usr/bin/env bash
# Отдельная сборка через PyInstaller: папка с программой, которую можно унести куда угодно (~600 МБ из-за Qt WebEngine).
set -euo pipefail
cd "$(dirname "$0")"

[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt pyinstaller

# Звуков из игры в репозитории нет — кладём папку, только если она есть.
EXTRA=""
if [ -d shamiyuki/default_samples ]; then EXTRA="--add-data shamiyuki/default_samples:shamiyuki/default_samples"; fi
.venv/bin/pyinstaller --onedir --windowed --name shamiyuki --noconfirm --clean \
  --add-data "shamiyuki/ui:shamiyuki/ui" \
  --hidden-import _cffi_backend --collect-all miniaudio \
  $EXTRA main.py

# Архив для релиза на GitHub: его скачивает автообновление у пользователей Linux.
VER=$(.venv/bin/python -c "import shamiyuki; print(shamiyuki.__version__)")
tar czf dist/ShamiYuki-linux.tar.gz -C dist shamiyuki
echo "Архив для релиза v$VER: dist/ShamiYuki-linux.tar.gz"

# Подменяем установленную версию через переименование — работает, даже если программа сейчас открыта.
DEST=~/.local/share/shamiyuki
rm -rf "$DEST.new" "$DEST.old"
cp -r dist/shamiyuki "$DEST.new"
[ -d "$DEST" ] && mv "$DEST" "$DEST.old"
mv "$DEST.new" "$DEST"
rm -rf "$DEST.old"

SRC_ICON="assets/icon.png"
# Значок: кладём в тему значков пользователя — тогда ярлык может звать его просто по имени «shamiyuki».
mkdir -p ~/.local/share/icons/hicolor/512x512/apps
cp "$SRC_ICON" ~/.local/share/icons/hicolor/512x512/apps/shamiyuki.png

mkdir -p ~/.local/bin ~/.local/share/applications
ln -sf "$DEST/shamiyuki" ~/.local/bin/shamiyuki
cat > ~/.local/share/applications/shamiyuki.desktop <<DESKTOP
[Desktop Entry]
Name=ShamiYuki
Comment=Тренажёр сямисэна для Akayuki
Exec=$DEST/shamiyuki
Icon=shamiyuki
StartupWMClass=shamiyuki
Terminal=false
Type=Application
Categories=Audio;Utility;
DESKTOP
command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 >/dev/null 2>&1 || true
echo "Готово: $DEST"
