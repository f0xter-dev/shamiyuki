"""Обновления через интернет — из релизов на GitHub.

Как это работает:
1. При запуске программа спрашивает у GitHub, какой релиз последний
   (api.github.com/repos/<репозиторий>/releases/latest — это обычный JSON).
2. Если его номер (тег v1.2.0) больше нашего __version__, в окне появляется
   плашка «Вышла версия 1.2.0 — Обновить».
3. «Обновить» скачивает архив для своей системы (ShamiYuki-windows.zip или
   ShamiYuki-linux.tar.gz), распаковывает во временную папку и запускает
   маленький скрипт. Скрипт ждёт, пока программа закроется (файлы запущенной
   программы на Windows заменить нельзя), копирует новые файлы поверх старых
   и запускает программу снова.

Записи звуков, строй и рекорды лежат в папке настроек (~/.config/shamiyuki,
%APPDATA%\\shamiyuki), а не рядом с программой, — обновление их не трогает.

Если программа запущена из исходников (python main.py), заменять файлы мы
не берёмся: предлагаем `git pull` или скачать новую версию со страницы релиза.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path

from shamiyuki import GITHUB_REPO, __version__

API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
TIMEOUT = 8


def parse_version(text: str) -> tuple[int, ...]:
    """'v1.10.2' → (1, 10, 2). Сравниваем числами: строками «1.10» оказалось бы меньше «1.9»."""
    return tuple(int(x) for x in re.findall(r"\d+", text)[:3]) or (0,)


def asset_name() -> str:
    return "ShamiYuki-windows.zip" if sys.platform == "win32" else "ShamiYuki-linux.tar.gz"


def is_frozen() -> bool:
    """Собранная программа (Nuitka или PyInstaller), а не python main.py."""
    main = sys.modules.get("__main__")
    return bool(getattr(sys, "frozen", False) or "__compiled__" in vars(main or sys))


def app_dir() -> Path:
    """Папка, где лежит запущенная программа (её мы и заменяем)."""
    return Path(sys.executable).resolve().parent


def _get(url: str):
    req = urllib.request.Request(
        url, headers={"User-Agent": f"ShamiYuki/{__version__}", "Accept": "application/vnd.github+json"}
    )
    return urllib.request.urlopen(req, timeout=TIMEOUT)  # noqa: S310 — адрес наш, https


class Updater:
    def __init__(self):
        self.info = None  # последний ответ check()
        self.progress = None  # {"done": байт, "total": байт} во время скачивания
        self.error = None
        self.ready = False  # скачано и распаковано — можно перезапускаться
        self._staged = None
        self._work = None  # временная папка обновления — её удаляем целиком

    # ---------- проверка ----------
    def check(self) -> dict:
        """Есть ли новая версия. Без интернета — просто «нет», без ошибок на экране."""
        try:
            with _get(API) as r:
                data = json.load(r)
        except Exception as e:  # noqa: BLE001 — нет сети, GitHub недоступен, лимит запросов
            return {"available": False, "current": __version__, "offline": True, "detail": str(e)}
        latest = data.get("tag_name", "")
        asset = next((a for a in data.get("assets", []) if a.get("name") == asset_name()), None)
        self.info = {
            "available": parse_version(latest) > parse_version(__version__),
            "current": __version__,
            "latest": latest.lstrip("v"),
            "notes": (data.get("body") or "")[:4000],
            "page": data.get("html_url", f"https://github.com/{GITHUB_REPO}/releases"),
            "asset": asset and asset["browser_download_url"],
            "size": asset and asset.get("size"),
            # Заменять файлы умеем только у собранной программы, и только если есть архив.
            "auto": bool(asset) and is_frozen(),
            "git": (app_dir().parent / ".git").is_dir() or (Path(__file__).resolve().parent.parent / ".git").is_dir(),
        }
        return self.info

    # ---------- скачивание ----------
    def start_download(self) -> dict:
        if not self.info or not self.info.get("auto"):
            return {"error": "update_manual"}
        self.progress, self.error, self.ready = {"done": 0, "total": self.info.get("size") or 0}, None, False
        threading.Thread(target=self._download, daemon=True).start()
        return self.state()

    def _download(self) -> None:
        try:
            work = self._work = Path(tempfile.mkdtemp(prefix="shamiyuki-update-"))
            archive = work / asset_name()
            with _get(self.info["asset"]) as r, open(archive, "wb") as out:
                total = int(r.headers.get("Content-Length") or 0) or self.progress["total"]
                self.progress["total"] = total
                while chunk := r.read(256 * 1024):
                    out.write(chunk)
                    self.progress["done"] += len(chunk)
            unpacked = work / "new"
            if archive.suffix == ".zip":
                with zipfile.ZipFile(archive) as z:
                    z.extractall(unpacked)
            else:
                with tarfile.open(archive) as t:
                    t.extractall(unpacked, filter="data")  # filter — защита от «../» в архиве
            # В архиве одна папка ShamiYuki/ — берём её; если файлы лежат сразу — сам корень.
            inner = [p for p in unpacked.iterdir()]
            self._staged = inner[0] if len(inner) == 1 and inner[0].is_dir() else unpacked
            self.ready = True
        except Exception as e:  # noqa: BLE001 — оборвалась сеть, битый архив, нет места
            self.error = str(e)

    def state(self) -> dict:
        return {"progress": self.progress, "ready": self.ready, "error": self.error}

    # ---------- замена файлов и перезапуск ----------
    def apply(self) -> dict:
        """Запускает скрипт-заменитель и возвращается; окно после этого надо закрыть."""
        if not self.ready or not self._staged:
            return {"error": "update_not_ready"}
        target, exe, pid = app_dir(), Path(sys.executable).resolve(), os.getpid()
        script_dir = Path(tempfile.mkdtemp(prefix="shamiyuki-swap-"))
        if sys.platform == "win32":
            script = script_dir / "update.bat"
            # Ждём, пока процесс закроется, зеркалим новую папку поверх старой и запускаем снова.
            script.write_text(
                "@echo off\r\n"
                f":wait\r\ntasklist /FI \"PID eq {pid}\" | find \"{pid}\" >nul && (timeout /t 1 >nul & goto wait)\r\n"
                f'robocopy "{self._staged}" "{target}" /MIR /R:5 /W:1 /NFL /NDL /NJH /NJS >nul\r\n'
                f'start "" "{exe}"\r\n'
                f'rmdir /s /q "{self._work}"\r\n'
                '(goto) 2>nul & del "%~f0"\r\n',
                encoding="utf-8",
            )
            subprocess.Popen(
                ["cmd", "/c", str(script)],
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
                close_fds=True,
            )
        else:
            script = script_dir / "update.sh"
            script.write_text(
                "#!/bin/sh\n"
                f"while kill -0 {pid} 2>/dev/null; do sleep 0.5; done\n"
                f'cp -a "{self._staged}/." "{target}/"\n'
                f'rm -rf "{self._work}"\n'
                f'nohup "{exe}" >/dev/null 2>&1 &\n'
                'rm -- "$0"\n',
                encoding="utf-8",
            )
            script.chmod(0o755)
            from shamiyuki.samples import clean_env  # без LD_LIBRARY_PATH сборки

            subprocess.Popen(["/bin/sh", str(script)], start_new_session=True, env=clean_env())
        return {"ok": True}


def open_page(url: str) -> None:
    import webbrowser

    webbrowser.open(url)


def git_pull(repo: Path) -> dict:
    """Для запуска из исходников с git: подтянуть новую версию."""
    if not shutil.which("git"):
        return {"error": "update_no_git"}
    r = subprocess.run(["git", "-C", str(repo), "pull", "--ff-only"], capture_output=True, text=True)
    if r.returncode:
        return {"error": "update_git_failed", "detail": (r.stderr or r.stdout).strip()[-300:]}
    return {"ok": True, "detail": r.stdout.strip()[-300:]}
