"""Мелодия со всех дорожек и упрощение песни.

whole_melody — в больших MIDI мелодию ведут по очереди разные инструменты
(в Spear of Justice: сначала один, с 37-й секунды другой). Режем песню на такты,
в каждом такте оцениваем дорожки — «похожа ли на мелодию» — и выбираем путь
по тактам алгоритмом Витерби: переход на другую дорожку стоит штраф, поэтому
мелодия не скачет между инструментами без причины.

simplify — «Проще» / «Совсем просто»: не больше одной ноты на полдоли (или на долю).
Из нот, попавших к одной доле, остаётся самая весомая: ближе к доле, длиннее и выше.
"""

import math
from dataclasses import replace

import mido
import numpy as np

from shamiyuki.arranger import Group
from shamiyuki.midi_loader import Note, Song, TempoMap, Track

SWITCH_COST = 0.15  # штраф за смену дорожки между тактами (в долях лучшей оценки такта)
REST_BARS = 2  # сколько тактов паузы мелодия может «молчать», не теряя места
LEVELS = (0, 1, 2)  # как в оригинале, проще, совсем просто


def _bar_ticks(song: Song) -> int:
    num, den = song.time_signature
    return max(1, round(song.ppq * 4 * num / den))


def _melody_score(notes: list[Note], bar: int) -> float:
    """Насколько ноты дорожки в этом такте похожи на мелодию. Главное — высота:
    мелодия обычно выше аккомпанемента. Но дорожка должна в такте реально
    играть (хотя бы 2–3 ноты), а не держать одну ноту, и играть по одной ноте,
    а не аккордами."""
    if not notes:
        return 0.0
    starts = {}
    for n in notes:  # верхняя нота каждого момента
        starts[n.ticks] = max(starts.get(n.ticks, 0), n.midi)
    pitch = float(np.mean(list(starts.values())))
    together = 1 - len(starts) / len(notes)  # доля нот, звучащих разом с другими
    busy = min(1.0, len(starts) / 3)
    return max(1.0, pitch - 40) * busy * (1 - 0.5 * together)  # бас-рифф соло — тоже мелодия


def whole_melody(song: Song) -> tuple[Track, list[int]]:
    """Дорожка-мелодия, собранная со всех дорожек, и какая дорожка ведёт в каждом такте."""
    bar = _bar_ticks(song)
    last = max(n.ticks for t in song.tracks for n in t.notes)
    n_bars = last // bar + 1
    by_bar = [[[] for _ in range(n_bars)] for _ in song.tracks]
    for i, track in enumerate(song.tracks):
        for n in track.notes:
            by_bar[i][n.ticks // bar].append(n)
    score = np.array(
        [[_melody_score(by_bar[i][b], bar) for i in range(len(song.tracks))] for b in range(n_bars)]
    )
    norm = score / (score.max(axis=1, keepdims=True) + 1e-9)
    # Пауза в мелодии: если дорожка молчит такт-другой, а рядом играет, она всё ещё
    # ведёт — иначе на время паузы мелодию перехватил бы аккомпанемент.
    plays = score > 0
    for b in range(n_bars):
        near = plays[max(0, b - REST_BARS) : b].any(axis=0) & plays[b + 1 : b + 1 + REST_BARS].any(axis=0)
        norm[b] = np.where(~plays[b] & near, np.maximum(norm[b], 0.8), norm[b])
    # Витерби по тактам: смена дорожки стоит SWITCH_COST.
    n_tr = len(song.tracks)
    stay = np.eye(n_tr, dtype=bool)
    total = norm[0].copy()
    back = np.zeros((n_bars, n_tr), dtype=int)
    for b in range(1, n_bars):
        cand = total[:, None] - SWITCH_COST * ~stay  # (откуда, куда)
        back[b] = cand.argmax(axis=0)
        total = cand.max(axis=0) + norm[b]
    lead = [0] * n_bars
    lead[-1] = int(total.argmax())
    for b in range(n_bars - 1, 0, -1):
        lead[b - 1] = int(back[b, lead[b]])
    # Куски с разных дорожек часто звучат в разных октавах (флейта высоко,
    # виолончель низко). Двигаем каждый кусок на целые октавы к середине всей
    # мелодии: мелодия та же, а прыжков и нот за пределами сямисэна меньше.
    runs, start = [], 0
    for b in range(1, n_bars + 1):
        if b == n_bars or lead[b] != lead[start]:
            runs.append([n for k in range(start, b) for n in by_bar[lead[start]][k]])
            start = b
    centre = np.median([n.midi for run in runs for n in run]) if any(runs) else 60
    notes = []
    for run in runs:
        if not run:
            continue
        octaves = round((centre - np.median([n.midi for n in run])) / 12)
        notes += [replace(n, midi=n.midi + 12 * octaves) for n in run]
    notes.sort(key=lambda n: (n.ticks, -n.midi))
    return Track("", notes), lead


def tempo_map(song: Song) -> TempoMap:
    return TempoMap(song.ppq, song.tempos or [(0, mido.bpm2tempo(song.bpm or 120))])


def simplify(groups: list[Group], level: int, song: Song) -> list[Group]:
    """Не больше одной ноты на полдоли (level 1) или на долю (level 2)."""
    if level not in (1, 2) or not groups:
        return groups
    grid = song.ppq // 2 if level == 1 else song.ppq
    tmap = tempo_map(song)
    best: dict[int, tuple[float, Group]] = {}
    for g in groups:
        cell = round(g.ticks / grid)
        off = abs(g.ticks - cell * grid) / grid  # 0 — ровно на доле, 0.5 — посередине
        dur_ticks = max(1, tmap.ticks(g.time + g.duration) - g.ticks)
        weight = -2.0 * off + 0.6 * math.log(dur_ticks / grid + 0.25) + 0.02 * g.pitches[0]
        if cell not in best or weight > best[cell][0]:
            best[cell] = (weight, g)
    cells = sorted(best)
    out = []
    for k, cell in enumerate(cells):
        g = best[cell][1]
        ticks = cell * grid
        time = tmap.seconds(ticks)
        end = tmap.seconds(cells[k + 1] * grid) if k + 1 < len(cells) else time + g.duration
        # длина — до следующей ноты, но не длиннее, чем звучала (и хотя бы полдоли)
        length = min(end - time, max(g.duration, tmap.seconds(ticks + grid // 2) - time))
        out.append(Group(ticks, time, max(length, 0.02), g.pitches))
    return out
