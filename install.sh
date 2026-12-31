#!/usr/bin/env bash
# Быстрая установка: окружение .venv + ярлык в меню. Программа запускается прямо из этой папки.
set -euo pipefail
cd "$(dirname "$0")"
APP="$PWD"

[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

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
Terminal=false
Type=Application
Categories=Audio;Utility;
DESKTOP

echo "Готово. Запуск: shamiyuki или ярлык «ShamiYuki» в меню."
echo "Важно: папку $APP теперь не перемещай — программа запускается из неё."
