#!/usr/bin/env bash
# Быстрая установка: окружение .venv + ярлык в меню. Программа запускается прямо из этой папки.
set -euo pipefail
cd "$(dirname "$0")"
APP="$PWD"

[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

SRC_ICON="$APP/assets/icon.png"
# Значок: кладём в тему значков пользователя — тогда ярлык может звать его просто по имени «shamiyuki».
mkdir -p ~/.local/share/icons/hicolor/512x512/apps
cp "$SRC_ICON" ~/.local/share/icons/hicolor/512x512/apps/shamiyuki.png

mkdir -p ~/.local/bin ~/.local/share/applications
cat > ~/.local/bin/shamiyuki <<LAUNCHER
#!/bin/sh
exec "$APP/.venv/bin/python" "$APP/main.py" "\$@"
LAUNCHER
chmod +x ~/.local/bin/shamiyuki

cat > ~/.local/share/applications/shamiyuki.desktop <<DESKTOP
[Desktop Entry]
Name=ShamiYuki
Comment=Тренажёр сямисэна для Akayuki
Exec=$HOME/.local/bin/shamiyuki
Icon=shamiyuki
StartupWMClass=shamiyuki
Terminal=false
Type=Application
Categories=Audio;Utility;
DESKTOP

# Меню KDE держит кэш ярлыков — обновляем его, чтобы ярлык появился сразу.
command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 >/dev/null 2>&1 || true

echo "Готово. Запуск: shamiyuki или ярлык «ShamiYuki» в меню."
echo "Важно: папку $APP теперь не перемещай — программа запускается из неё."
