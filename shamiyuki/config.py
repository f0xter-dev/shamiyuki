"""Сохранение строя, языка и настроек разбора аудио в ~/.config."""

import json
import os
import sys
from pathlib import Path

from shamiyuki.instrument import DEFAULT_TUNING, FRETS_PER_STRING, STRINGS

def app_dir(name: str) -> Path:
    """Папка настроек: ~/.config/<name>, в Windows — %APPDATA%\\<name>."""
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / name
    return Path.home() / ".config" / name


def bundle_dir() -> Path:
    """Где лежат файлы программы: рядом с кодом или внутри собранной программы."""
    if getattr(sys, "_MEIPASS", None):  # PyInstaller
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent  # обычный запуск и Nuitka (файлы рядом с модулями)


def migrate_old_dirs() -> None:
    """Программа раньше называлась Shamisen Dōjō и хранила файлы в двух папках:
    строй и настройки — в shamisen-akayuki, записи и рекорды — в shamisen-dojo.
    Один раз переносим всё в общую папку shamiyuki, ничего не перезаписывая."""
    new = app_dir("shamiyuki")
    for old_name in ("shamisen-akayuki", "shamisen-dojo"):
        old = app_dir(old_name)
        if not old.is_dir():
            continue
        new.mkdir(parents=True, exist_ok=True)
        for item in old.iterdir():
            target = new / item.name
            if not target.exists():
                try:
                    item.rename(target)
                except OSError:
                    pass  # не вышло перенести (другой диск, занято) — старая копия останется


migrate_old_dirs()
CONFIG_PATH = app_dir("shamiyuki") / "tuning.json"
SETTINGS_PATH = CONFIG_PATH.parent / "settings.json"
LANGUAGES = ("ru", "en")


def load_tuning() -> list[list[int]]:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if len(data) == 3 and all(
            4 <= len(row) <= FRETS_PER_STRING and all(isinstance(x, int) for x in row)
            for row in data
        ):
            # Строй из старой версии (4 ноты на струну): новые позиции
            # продолжаем от последней ноты по полутонам.
            return [
                row + [row[-1] + i for i in range(1, FRETS_PER_STRING - len(row) + 1)]
                for row in data
            ]
    except (OSError, ValueError, TypeError):
        pass
    return [row[:] for row in DEFAULT_TUNING]


def save_tuning(tuning: list[list[int]]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(tuning), encoding="utf-8")


def reset_tuning() -> list[list[int]]:
    CONFIG_PATH.unlink(missing_ok=True)
    return [row[:] for row in DEFAULT_TUNING]


# Клавиши, которые можно назначить: буквы и цифры (так их видит браузер как KeyA / Digit1).
KEY_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")


def default_keys() -> list[list[str]]:
    """[[щипок, позиция1, …, позиция5], …] — по строке на струну."""
    return [[pluck, *frets[1:]] for pluck, frets in STRINGS]


def check_keys(rows) -> str | None:
    """Код ошибки, если раскладка не годится, иначе None."""
    if not (
        isinstance(rows, list)
        and len(rows) == 3
        and all(isinstance(r, list) and len(r) == FRETS_PER_STRING for r in rows)
    ):
        return "keys_shape"
    flat = [str(k).upper() for r in rows for k in r]
    if any(k not in KEY_CHARS for k in flat):
        return "keys_bad"
    if len(set(flat)) != len(flat):
        return "keys_dupe"
    return None


def load_keys() -> list[tuple[str, list[str]]]:
    """Раскладка в виде STRINGS: [(щипок, ["", позиция1, …]), …]."""
    rows = _load_settings().get("keys")
    if check_keys(rows) is not None:
        rows = default_keys()
    return [(str(r[0]).upper(), ["", *(str(k).upper() for k in r[1:])]) for r in rows]


def save_keys(rows: list[list[str]]) -> None:
    _save_settings(keys=[[str(k).upper() for k in r] for r in rows])


def reset_keys() -> list[tuple[str, list[str]]]:
    _save_settings(keys=None)
    return load_keys()


def _load_settings() -> dict:
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_language() -> str | None:
    """Сохранённый язык интерфейса или None — тогда интерфейс берёт язык системы."""
    lang = _load_settings().get("language")
    return lang if lang in LANGUAGES else None


def _save_settings(**changes) -> None:
    data = _load_settings()
    data.update(changes)
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(data), encoding="utf-8")


def save_language(lang: str) -> None:
    if lang in LANGUAGES:
        _save_settings(language=lang)


SONGS_KEEP = 300  # сколько песен помнить: старые настройки забываются первыми


def load_song_opts(key: str) -> dict | None:
    """Настройки разбора, которые ты выставил для этой песни, или None —
    тогда программа подбирает их сама (проверяет их audio_notes.Options)."""
    songs = _load_settings().get("songs")
    opts = songs.get(key) if isinstance(songs, dict) else None
    return opts if isinstance(opts, dict) else None


def save_song_opts(key: str, opts: dict | None) -> None:
    """Запомнить настройки песни; None — забыть (вернуться к автоподбору)."""
    songs = _load_settings().get("songs")
    songs = songs if isinstance(songs, dict) else {}
    songs.pop(key, None)  # заново в конец: порядок = давность
    if opts is not None:
        songs[key] = opts
    _save_settings(songs=dict(list(songs.items())[-SONGS_KEEP:]))


RECENT_KEEP = 30  # сколько последних песен показывать в «Моих песнях»


def load_recent() -> list[dict]:
    """Последние открытые песни, новые первыми: [{"path", "name"}]."""
    items = _load_settings().get("recent")
    if not isinstance(items, list):
        return []
    return [
        {"path": i["path"], "name": str(i.get("name") or Path(i["path"]).stem)}
        for i in items
        if isinstance(i, dict) and isinstance(i.get("path"), str)
    ]


def add_recent(path: str, name: str) -> None:
    path = str(Path(path).resolve())
    items = [i for i in load_recent() if i["path"] != path]
    items.insert(0, {"path": path, "name": name})
    _save_settings(recent=items[:RECENT_KEEP])


def forget_recent(path: str) -> None:
    _save_settings(recent=[i for i in load_recent() if i["path"] != path])


EDITS_KEEP = 300  # у скольких песен помнить убранные ноты


def load_song_edits(key: str) -> list[dict]:
    """Ноты, которые ты убрал из песни: [{"t": секунда}] — одна нота (или аккорд)
    в этот момент, [{"p": нота}] — все ноты такой высоты."""
    edits = _load_settings().get("edits")
    items = edits.get(key) if isinstance(edits, dict) else None
    if not isinstance(items, list):
        return []
    return [
        i
        for i in items
        if isinstance(i, dict)
        and (isinstance(i.get("t"), (int, float)) or isinstance(i.get("p"), int))
    ]


def save_song_edits(key: str, items: list[dict]) -> None:
    edits = _load_settings().get("edits")
    edits = edits if isinstance(edits, dict) else {}
    edits.pop(key, None)  # заново в конец: порядок = давность
    if items:
        edits[key] = items
    _save_settings(edits=dict(list(edits.items())[-EDITS_KEEP:]))


def load_song_view(key: str) -> dict:
    """Как ты смотришь на песню: дорожка (-1 — мелодия из всей песни) и сложность."""
    views = _load_settings().get("views")
    view = views.get(key) if isinstance(views, dict) else None
    return view if isinstance(view, dict) else {}


def save_song_view(key: str, view: dict) -> None:
    views = _load_settings().get("views")
    views = views if isinstance(views, dict) else {}
    views.pop(key, None)  # заново в конец: порядок = давность
    views[key] = view
    _save_settings(views=dict(list(views.items())[-EDITS_KEEP:]))
