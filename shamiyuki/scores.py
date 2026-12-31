"""Лучшие результаты тренировок по каждой песне."""

import json

from shamiyuki.config import app_dir

SCORES_PATH = app_dir("shamiyuki") / "scores.json"


def _load() -> dict:
    try:
        return json.loads(SCORES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def best(key: str) -> dict | None:
    return _load().get(key)


def submit(key: str, result: dict) -> dict:
    """Сохраняем, если результат лучше прежнего. Возвращает лучший и флаг рекорда."""
    data = _load()
    old = data.get(key)
    record = old is None or result.get("accuracy", 0) > old.get("accuracy", 0)
    if record:
        data[key] = result
        SCORES_PATH.parent.mkdir(parents=True, exist_ok=True)
        SCORES_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    return {"best": data.get(key), "record": record}
