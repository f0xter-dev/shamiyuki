"""Чтение MIDI-файла в простые классы Song / Track / Note."""

from dataclasses import dataclass, field
from pathlib import Path

import mido

DRUM_CHANNEL = 9  # в MIDI 10-й канал (считая с нуля 9) — всегда барабаны


@dataclass
class Note:
    midi: int
    ticks: int  # когда началась, в тиках
    duration_ticks: int
    time: float = 0.0  # когда началась, в секундах
    duration: float = 0.0


@dataclass
class Track:
    """name — имя из файла (может быть пустым); подпись на нужном языке собирает интерфейс."""

    name: str
    notes: list[Note] = field(default_factory=list)
    number: int = 0  # номер трека в файле, с 1
    channel: int = 0  # MIDI-канал с 1; 0 — без канала (демо)


class NoNotesError(ValueError):
    """В файле нет нот (или только барабаны)."""


@dataclass
class Song:
    name: str
    ppq: int  # тиков на четвертную долю
    time_signature: tuple[int, int]
    tracks: list[Track]
    bpm: float = 0  # угаданный темп (для песен из аудио), 0 — не известен
    tempos: list[tuple[int, int]] = field(default_factory=list)  # смены темпа: (тик, мкс на долю)
    ready: bool = False  # сохранён этой программой: ноты уже на высоте сямисэна


class TempoMap:
    """Переводит тики в секунды с учётом смен темпа."""

    def __init__(self, ppq: int, changes: list[tuple[int, int]]):
        self.ppq = ppq
        changes = sorted(changes) or [(0, 500_000)]
        if changes[0][0] != 0:
            changes.insert(0, (0, 500_000))  # 120 BPM по умолчанию
        self.segments = []  # (тик, секунда на этом тике, темп)
        seconds = 0.0
        prev_tick, prev_tempo = 0, changes[0][1]
        for tick, tempo in changes:
            seconds += (tick - prev_tick) * prev_tempo / 1e6 / ppq
            self.segments.append((tick, seconds, tempo))
            prev_tick, prev_tempo = tick, tempo

    def ticks(self, seconds: float) -> int:
        """Обратно: секунды → тики."""
        seg = self.segments[0]
        for s in self.segments:
            if s[1] > seconds:
                break
            seg = s
        start_tick, start_sec, tempo = seg
        return round(start_tick + (seconds - start_sec) * 1e6 * self.ppq / tempo)

    def seconds(self, tick: int) -> float:
        seg = self.segments[0]
        for s in self.segments:
            if s[0] > tick:
                break
            seg = s
        start_tick, start_sec, tempo = seg
        return start_sec + (tick - start_tick) * tempo / 1e6 / self.ppq


def load_midi(path: str | Path) -> Song:
    path = Path(path)
    mid = mido.MidiFile(path)
    tempo_changes: list[tuple[int, int]] = []
    time_signature = None
    ready = False
    # Ноты раскладываем по (номер трека, канал): в MIDI типа 0 все инструменты в одном треке.
    buckets: dict[tuple[int, int], Track] = {}

    for t_index, midi_track in enumerate(mid.tracks):
        tick = 0
        open_notes: dict[tuple[int, int], list[int]] = {}
        for msg in midi_track:
            tick += msg.time
            if msg.type == "set_tempo":
                tempo_changes.append((tick, msg.tempo))
            elif msg.type == "text" and msg.text in READY_MARKS:
                ready = True
            elif msg.type == "time_signature" and time_signature is None:
                time_signature = (msg.numerator, msg.denominator)
            elif msg.type == "note_on" and msg.velocity > 0:
                open_notes.setdefault((msg.channel, msg.note), []).append(tick)
            elif msg.type in (
                "note_off",
                "note_on",
            ):  # note_on с velocity 0 = отпустили
                starts = open_notes.get((msg.channel, msg.note))
                if not starts or msg.channel == DRUM_CHANNEL:
                    continue
                start = starts.pop(0)
                key = (t_index, msg.channel)
                if key not in buckets:
                    buckets[key] = Track(
                        (midi_track.name or "").strip(),
                        number=t_index + 1,
                        channel=msg.channel + 1,
                    )
                buckets[key].notes.append(Note(msg.note, start, tick - start))

    tracks = [t for t in buckets.values() if t.notes]
    if not tracks:
        raise NoNotesError("no notes")

    tempo = TempoMap(mid.ticks_per_beat, tempo_changes)
    for track in tracks:
        track.notes.sort(key=lambda n: n.ticks)
        for note in track.notes:
            note.time = tempo.seconds(note.ticks)
            note.duration = tempo.seconds(note.ticks + note.duration_ticks) - note.time

    return Song(
        path.stem,
        mid.ticks_per_beat,
        time_signature or (4, 4),
        tracks,
        tempos=tempo_changes,
        ready=ready,
    )


READY_MARK = "ShamiYuki: ready to play"  # метка «сохранено здесь, уже готово к игре»
# MIDI, сохранённые до переименования, несут старую метку — узнаём и её.
READY_MARKS = (READY_MARK, "Shamisen Dojo: ready to play")
SHAMISEN_PROGRAM = 106  # «Shamisen» в общем наборе инструментов General MIDI (107-й, с нуля 106)


def save_midi(
    path: str | Path,
    name: str,
    ppq: int,
    tempos: list[tuple[int, int]],
    time_signature: tuple[int, int],
    notes: list[tuple[int, int, int]],
) -> None:
    """Записываем ноты (начало в тиках, длина в тиках, нота) в обычный MIDI-файл.

    tempos — смены темпа (тик, мкс на долю). Файл открывается и в любом нотном
    редакторе; здесь метка READY_MARK говорит, что сдвигать ноты по высоте не надо.
    """
    mid = mido.MidiFile(ticks_per_beat=ppq)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    num, den = time_signature
    head = [
        (0, mido.MetaMessage("track_name", name=name[:120])),
        (0, mido.MetaMessage("text", text=READY_MARK)),
        (0, mido.MetaMessage("time_signature", numerator=num, denominator=den)),
        (0, mido.Message("program_change", program=SHAMISEN_PROGRAM)),
    ] + [(t, mido.MetaMessage("set_tempo", tempo=v)) for t, v in sorted(tempos or [(0, 500_000)])]
    # Одна и та же нота не должна наезжать сама на себя: иначе её «отпускание»
    # обрежет следующую. Укорачиваем до начала следующей такой же.
    notes = sorted(notes)
    next_start: dict[int, int] = {}
    clipped = []
    for start, length, pitch in reversed(notes):
        end = min(start + max(length, 1), next_start.get(pitch, 1 << 31))
        clipped.append((start, max(end, start + 1), pitch))
        next_start[pitch] = start
    # (тик, 0 — отпустили / 1 — нажали, нота): при равном тике сначала отпускание
    msgs = sorted(
        [(s, 1, p) for s, _, p in clipped] + [(e, 0, p) for _, e, p in clipped]
    )
    timeline = [(t, -1, i) for i, (t, _) in enumerate(head)]  # служебное — до нот
    timeline += [(at, on, (on, pitch)) for at, on, pitch in msgs]
    tick = 0
    for at, order, item in sorted(timeline, key=lambda x: (x[0], x[1])):
        if order < 0:
            msg = head[item][1]
        else:
            on, pitch = item
            kind = "note_on" if on else "note_off"
            msg = mido.Message(kind, note=pitch, velocity=90 if on else 0)
        track.append(msg.copy(time=at - tick))
        tick = at
    track.append(mido.MetaMessage("end_of_track", time=0))
    mid.save(str(path))


def demo_song() -> Song:
    """Jingle Bells (куплет и припев) в до мажоре — чтобы программа работала и без файла.
    Мелодия: (нота MIDI, длительность в долях)."""
    ppq, bpm = 480, 120
    melody = [
        (67, 1), (76, 1), (74, 1), (72, 1), (67, 3), (67, 0.5), (67, 0.5), (67, 1),
        (76, 1), (74, 1), (72, 1), (69, 4), (69, 1), (77, 1), (76, 1), (74, 1), (71,
        4), (79, 1), (79, 1), (77, 1), (74, 1), (76, 4), (67, 1), (76, 1), (74, 1),
        (72, 1), (67, 4), (67, 1), (76, 1), (74, 1), (72, 1), (69, 3), (69, 1), (69,
        1), (77, 1), (76, 1), (74, 1), (79, 1), (79, 1), (79, 1), (79, 1), (81, 1),
        (79, 1), (77, 1), (74, 1), (72, 2), (79, 2), (76, 1), (76, 1), (76, 2), (76,
        1), (76, 1), (76, 2), (76, 1), (79, 1), (72, 1.5), (74, 0.5), (76, 4), (77,
        1), (77, 1), (77, 1.5), (77, 0.5), (77, 1), (76, 1), (76, 1), (76, 0.5),
        (76, 0.5), (76, 1), (74, 1), (74, 1), (76, 1), (74, 2), (79, 2), (76, 1),
        (76, 1), (76, 2), (76, 1), (76, 1), (76, 2), (76, 1), (79, 1), (72, 1.5),
        (74, 0.5), (76, 4), (77, 1), (77, 1), (77, 1.5), (77, 0.5), (77, 1), (76,
        1), (76, 1), (76, 0.5), (76, 0.5), (79, 1), (79, 1), (77, 1), (74, 1), (72,
        4)
    ]
    sec_per_tick = 60 / bpm / ppq
    tick = 0
    notes = []
    for midi, beats in melody:
        length = int(beats * ppq)
        sound = max(1, int(length * 0.9))  # чуть короче доли, чтобы повторы не сливались
        notes.append(Note(midi, tick, sound, tick * sec_per_tick, sound * sec_per_tick))
        tick += length
    tempos = [(0, mido.bpm2tempo(bpm))]
    return Song("Jingle Bells", ppq, (4, 4), [Track("", notes)], tempos=tempos)
