"""Ярлык ShamiYuki в меню «Пуск» на Windows.

Человек скачал zip, распаковал куда угодно и запустил ShamiYuki.exe — после первого
запуска программа сама появляется в «Пуске» (Win → набрать «ShamiYuki»).
Если папку потом перенесли, ярлык при следующем запуске переделывается на новое место.
Работает только в собранной программе: при `python main.py` ничего не делает.
"""

import os
import subprocess
import sys
import threading
from pathlib import Path

from shamiyuki import config, updater

NAME = "ShamiYuki"


def _exe() -> Path | None:
    # У Nuitka путь к exe лежит в sys.argv[0], у PyInstaller — в sys.executable.
    for p in (sys.argv[0], sys.executable):
        if p and p.lower().endswith(".exe"):
            return Path(p).resolve()
    return None


def _link() -> Path:
    programs = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    return programs / f"{NAME}.lnk"


def _create(exe: Path, link: Path) -> bool:
    # .lnk — двоичный формат; проще всего его делает встроенный в Windows WScript.Shell.
    # Пути передаём через переменные окружения, чтобы не возиться с кавычками в команде.
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:SY_LINK);"
        "$s.TargetPath = $env:SY_EXE;"
        "$s.WorkingDirectory = Split-Path $env:SY_EXE;"
        "$s.Description = 'Shamisen trainer for Akayuki';"
        "$s.Save()"
    )
    env = dict(os.environ, SY_LINK=str(link), SY_EXE=str(exe))
    r = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        env=env,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # без мигающего окна консоли
        timeout=30,
    )
    return r.returncode == 0 and link.exists()


def _ensure() -> None:
    try:
        exe = _exe()
        if not exe:
            return
        link = _link()
        # Запоминаем, куда указывает ярлык, чтобы не запускать PowerShell на каждом старте.
        mark = config.app_dir("shamiyuki") / "start-menu.txt"
        if link.exists() and mark.exists() and mark.read_text(encoding="utf-8") == str(exe):
            return
        if _create(exe, link):
            mark.parent.mkdir(parents=True, exist_ok=True)
            mark.write_text(str(exe), encoding="utf-8")
    except Exception:
        pass  # ярлык — удобство; если не вышло, программа работает и без него


def ensure_start_menu() -> None:
    """Вызвать при запуске. Работает в фоне и не задерживает открытие окна."""
    if sys.platform == "win32" and updater.is_frozen():
        threading.Thread(target=_ensure, daemon=True).start()
