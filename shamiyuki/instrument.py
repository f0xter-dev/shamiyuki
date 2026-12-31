"""Сямисэн из Akayuki: строй, клавиши и поиск нужной клавиши для ноты."""

import re
from dataclasses import dataclass

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Три струны: клавиша щипка и клавиши позиций ("" = открытая струна).
# В декабре 2026 в игре добавили по две позиции на струну (R T / F G / V N; B занята).
# Это раскладка по умолчанию — свою можно задать в настройках (config.load_keys).
STRINGS = [
    ("U", ["", "Q", "W", "E", "R", "T"]),
    ("I", ["", "A", "S", "D", "F", "G"]),
    ("O", ["", "Z", "X", "C", "V", "N"]),
]
FRETS_PER_STRING = len(STRINGS[0][1])  # открытая + 5 позиций

# MIDI-номера нот: строка = струна, столбец = открытая, 1…5 позиция.
# Новые позиции 4 и 5 продолжают по полутонам — проверь тюнером и поправь в настройках.
DEFAULT_TUNING = [
    [72, 73, 74, 75, 76, 77],  # U: C5 C#5 D5 D#5 E5 F5
    [65, 66, 67, 68, 69, 70],  # I: F4 F#4 G4 G#4 A4 A#4
    [60, 61, 62, 63, 64, 65],  # O: C4 C#4 D4 D#4 E4 F4
]

SHIFT_SEMITONES = 12


def note_name(midi: int) -> str:
    """60 -> 'C4'."""
    return f"{NOTE_NAMES[midi % 12]}{midi // 12 - 1}"


def parse_note(text: str) -> int | None:
    """'C#5', 'C5#', 'Db4' -> MIDI-номер. None, если не похоже на ноту."""
    match = re.fullmatch(r"\s*([A-Ga-g])([#b]?)(-?\d)(#?)\s*", text or "")
    if not match:
        return None
    letter, accidental, octave, late_sharp = match.groups()
    pitch = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}[letter.lower()]
    if accidental == "#" or late_sharp:
        pitch += 1
    elif accidental == "b":
        pitch -= 1
    return 12 * (int(octave) + 1) + pitch


@dataclass(frozen=True)
class Key:
    """Одно действие в игре: зажать позицию (или нет), дёрнуть струну, может с Shift."""

    midi: int
    string: int
    fret: str
    pluck: str
    shift: bool

    def text(self) -> str:
        return (
            ("⇧" if self.shift else "")
            + (f"{self.fret}+" if self.fret else "")
            + self.pluck
        )


class Instrument:
    def __init__(self, tuning: list[list[int]], strings=None):
        self.tuning = tuning
        self.strings = strings or STRINGS  # клавиши: своя раскладка или стандартная
        self.keys: list[Key] = []
        for shift in (False, True):
            for s, (pluck, frets) in enumerate(self.strings):
                for f, fret in enumerate(frets):
                    midi = tuning[s][f] + (SHIFT_SEMITONES if shift else 0)
                    self.keys.append(Key(midi, s, fret, pluck, shift))

    def exact(self, midi: int, allow_shift: bool) -> list[Key]:
        """Все клавиши, которые дают ровно эту ноту. Без Shift — первыми."""
        found = [
            k for k in self.keys if k.midi == midi and (allow_shift or not k.shift)
        ]
        return sorted(found, key=lambda k: k.shift)

    def nearest(self, midi: int, allow_shift: bool) -> Key:
        """Ближайшая по высоте клавиша, если точной нет."""
        allowed = [k for k in self.keys if allow_shift or not k.shift]
        return min(allowed, key=lambda k: (abs(k.midi - midi), k.shift, k.midi > midi))
