#!/usr/bin/env bash
# Выпустить обновление: создаёт релиз vX.Y.Z на GitHub и прикладывает архивы.
# У всех, кто скачал программу, при следующем запуске появится «Вышла версия X.Y.Z — Обновить».
#
#   1. Увеличь __version__ в shamiyuki/__init__.py (например 1.0.0 → 1.1.0).
#   2. Собери архивы: ./build.sh (Linux) и build_windows.bat (на Windows),
#      положи ShamiYuki-windows.zip в папку dist/ рядом с ShamiYuki-linux.tar.gz.
#   3. ./release.sh "Что нового: новые лады, тюнер"
set -euo pipefail
cd "$(dirname "$0")"
VER=$(python3 -c "import shamiyuki; print(shamiyuki.__version__)")
NOTES=${1:-"ShamiYuki $VER"}
files=()
for f in dist/ShamiYuki-windows.zip dist/ShamiYuki-linux.tar.gz; do
  if [ -f "$f" ]; then files+=("$f"); else echo "Нет $f — у этой системы не будет автообновления в v$VER"; fi
done
[ ${#files[@]} -gt 0 ] || { echo "Нечего выкладывать: сначала собери архивы."; exit 1; }
command -v gh >/dev/null || { echo "Нужен GitHub CLI: sudo pacman -S github-cli, потом gh auth login"; exit 1; }
gh release create "v$VER" "${files[@]}" --title "ShamiYuki $VER" --notes "$NOTES"
echo "Готово: релиз v$VER опубликован."
