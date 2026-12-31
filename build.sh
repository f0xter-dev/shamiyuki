#!/usr/bin/env bash
# Отдельная сборка через PyInstaller: папка с программой, которую можно унести куда угодно (~600 МБ из-за Qt WebEngine).
set -euo pipefail
cd "$(dirname "$0")"

[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt pyinstaller
.venv/bin/pyinstaller --onedir --windowed --name shamiyuki --noconfirm --clean \
  --add-data "shamiyuki/ui:shamiyuki/ui" \
  --add-data "shamiyuki/default_samples:shamiyuki/default_samples" main.py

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

mkdir -p ~/.local/bin ~/.local/share/applications
ln -sf "$DEST/shamiyuki" ~/.local/bin/shamiyuki
cat > ~/.local/share/applications/shamiyuki.desktop <<DESKTOP
[Desktop Entry]
Name=ShamiYuki
Comment=Тренажёр сямисэна для Akayuki
Exec=$DEST/shamiyuki
Terminal=false
Type=Application
Categories=Audio;Utility;
DESKTOP
echo "Готово: $DEST"
