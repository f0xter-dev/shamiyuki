"""Превращение нот песни в клавиши сямисэна."""

from dataclasses import dataclass

from shamiyuki.instrument import Instrument, Key
from shamiyuki.midi_loader import Song, Track

TRANSPOSE_RANGE = range(-36, 37)


@dataclass
class Group:
    """Ноты, которые звучат одновременно."""

    ticks: int
    time: float
    duration: float
    pitches: list[int]  # от высокой к низкой


@dataclass
class Event:
    """Одно действие в листике: одна клавиша или аккорд."""

    ticks: int
    time: float
    duration: float
    keys: list[Key]
    wanted: int  # какая нота мелодии была нужна (после сдвига)

    @property
    def substituted(self) -> bool:
        return self.keys[0].midi != self.wanted

    def text(self) -> str:
        if len(self.keys) == 1:
            return self.keys[0].text()
        return "[" + " ".join(k.text() for k in self.keys) + "]"


def pick_track(song: Song) -> int:
    """Угадываем трек с мелодией: самый высокий из тех, где достаточно нот."""
    most = max(len(t.notes) for t in song.tracks)
    candidates = [i for i, t in enumerate(song.tracks) if len(t.notes) >= most * 0.1]
    return max(
        candidates,
        key=lambda i: (
            sum(n.midi for n in song.tracks[i].notes) / len(song.tracks[i].notes)
        ),
    )


def group_notes(track: Track, ppq: int, melody_only: bool) -> list[Group]:
    """Склеиваем ноты, которые начинаются почти одновременно (с точностью до 1/32)."""
    step = max(ppq // 8, 1)
    buckets: dict[int, list] = {}
    for note in track.notes:
        buckets.setdefault(round(note.ticks / step), []).append(note)

    groups = []
    for _, notes in sorted(buckets.items()):
        notes.sort(key=lambda n: -n.midi)
        pitches = (
            [notes[0].midi]
            if melody_only
            else list(dict.fromkeys(n.midi for n in notes))
        )
        groups.append(
            Group(
                ticks=notes[0].ticks,
                time=min(n.time for n in notes),
                duration=max(n.duration for n in notes),
                pitches=pitches,
            )
        )
    return groups


def auto_transpose(groups: list[Group], inst: Instrument, allow_shift: bool) -> int:
    """Перебираем все сдвиги и берём тот, где меньше всего недоступных нот.

    При равенстве — где реже нужен Shift, потом — сдвиг поменьше.
    """

    def score(t: int) -> tuple[int, int, int]:
        missing = shifts = 0
        for g in groups:
            keys = inst.exact(g.pitches[0] + t, allow_shift)
            if not keys:
                missing += 1
            elif keys[0].shift:
                shifts += 1
        return missing, shifts, abs(t)

    return min(TRANSPOSE_RANGE, key=score)


def arrange(
    groups: list[Group],
    inst: Instrument,
    transpose: int,
    allow_shift: bool,
    chords: bool,
) -> list[Event]:
    events = []
    for g in groups:
        top = g.pitches[0] + transpose
        exact = inst.exact(top, allow_shift)
        main = exact[0] if exact else inst.nearest(top, allow_shift)
        keys = [main]
        if chords:
            # Остальные ноты аккорда: только точные, на свободной струне и с тем же Shift.
            used = {main.string}
            for pitch in g.pitches[1:]:
                for k in inst.exact(pitch + transpose, allow_shift):
                    if k.shift == main.shift and k.string not in used:
                        keys.append(k)
                        used.add(k.string)
                        break
                if len(used) == 3:
                    break
        events.append(Event(g.ticks, g.time, g.duration, keys, top))
    return events


def split_bars(events: list[Event], song: Song) -> list[tuple[int, list[Event]]]:
    num, den = song.time_signature
    bar_ticks = song.ppq * 4 * num / den
    bars: dict[int, list[Event]] = {}
    for e in events:
        bars.setdefault(int(e.ticks // bar_ticks), []).append(e)
    return sorted(bars.items())
