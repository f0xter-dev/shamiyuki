"""MP3/WAV → простая мелодия. Без нейросетей: только обработка сигнала на numpy.

Идея в четыре шага (по мотивам алгоритма Melodia):

1. Спектр. Режем звук на кусочки по ~93 мс (окна), каждые ~12 мс,
   и для каждого считаем БПФ: сколько энергии на каждой частоте.
2. «Заметность» нот (salience). Настоящая нота — это не одна частота,
   а основной тон f и обертоны 2f, 3f, 4f... Для каждой ноты-кандидата
   складываем энергию на её обертонах. У ноты, которая реально звучит,
   сумма большая.
3. Путь через время (алгоритм Витерби). Если в каждом кадре брать
   просто самую громкую ноту, мелодия будет дёргаться. Поэтому ищем путь,
   который одновременно громкий и плавный: скачки и выключения звука
   стоят «штраф».
4. Ноты. Склеиваем одинаковые кадры подряд в ноты, режем повторы
   одной ноты по атакам (резкий рост громкости), выкидываем мусор
   короче ~50 мс. Короткий кусок без атаки — это скольжение или вибрато,
   его приклеиваем к соседу; с атакой — настоящая нота (трель, форшлаг).
5. Темп. По периодичности атак угадываем доли, чтобы такты в листике
   совпадали с тактами песни.

Все «ручки» собраны в Options: их можно крутить из интерфейса.

Лучше всего работает на песнях, где мелодия громче остального
(вокал, соло-инструмент). Аккорды и барабаны частично мешают.
"""

from dataclasses import dataclass, fields, replace
from pathlib import Path

import miniaudio
import numpy as np

from shamiyuki.midi_loader import Note, Song, Track

SR = 22050  # частота дискретизации для анализа: выше 11 кГц мелодии не нужно
WIN = 2048  # длина окна в отсчётах: 2048/22050 ≈ 0.09 с — успевает за быстрыми нотами
N_FFT = (
    4096  # размер БПФ: если больше WIN — окно дополняется нулями (точнее интерполяция)
)
JUMP_COST = 0.15  # штраф Витерби за каждый полутон скачка
JUMP_BASE = 0.5  # штраф за саму смену ноты
HOP = 256  # шаг между кадрами: 256/22050 ≈ 12 мс
HARMONICS = 8
HARMONIC_DECAY = 0.84  # вес h-го обертона = 0.84^(h-1)
SUBSTEPS = 3  # 3 под-шага на полутон: поёт чуть мимо ноты — всё равно поймаем
N_SHORT = 1024  # короткое окно (~46 мс): плохо различает ноты, зато хорошо видит атаки
PPQ = 480


class AudioError(ValueError):
    """Ошибка разбора с кодом: текст по коду собирает интерфейс (как SampleError)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class Options:
    """Настройки разбора. Значения по умолчанию подобраны на тестовом стенде."""

    lo: int = 52  # нижняя граница мелодии (MIDI): ниже — бас и аккомпанемент
    hi: int = 88  # верхняя граница мелодии (MIDI)
    sensitivity: float = 0.5  # 0..1: насколько тихие места ещё считать мелодией
    min_note: float = 0.05  # самая короткая нота, с
    blip: float = 0.07  # куски короче и без атаки приклеиваем к соседу, с
    split: float = 0.5  # 0..1: как охотно резать повторы одной ноты
    smooth: float = 1.0  # множитель штрафа за скачки: больше — плавнее, меньше — живее
    bpm: float = 0  # темп для тактов; 0 — угадать по атакам
    game: bool = False  # запись игрового сямисэна: только ноты из его строя

    @classmethod
    def from_dict(cls, data: dict) -> "Options":
        """Из словаря от интерфейса: лишние ключи игнорируем, значения ограничиваем."""
        o = cls(**{f.name: data[f.name] for f in fields(cls) if f.name in data})
        o.lo = int(max(36, min(76, int(o.lo))))
        o.hi = int(max(o.lo + 12, min(96, int(o.hi))))
        o.sensitivity = max(0.0, min(1.0, float(o.sensitivity)))
        o.min_note = max(0.03, min(0.3, float(o.min_note)))
        o.blip = max(o.min_note, min(0.3, float(o.blip)))
        o.split = max(0.0, min(1.0, float(o.split)))
        o.smooth = max(0.25, min(4.0, float(o.smooth)))
        o.bpm = 0.0 if not o.bpm else max(40.0, min(240.0, float(o.bpm)))
        o.game = bool(o.game)
        return o


def decode(path: str | Path) -> np.ndarray:
    """Любой mp3/wav/flac/ogg → моно float32 на SR Гц. miniaudio — маленькая
    библиотека на C, ей не нужен ffmpeg."""
    sound = miniaudio.decode_file(
        str(path),
        output_format=miniaudio.SampleFormat.FLOAT32,
        nchannels=1,
        sample_rate=SR,
    )
    return np.frombuffer(sound.samples, dtype=np.float32)


def frames_spectrum(audio: np.ndarray):
    """Генератор кусков спектра (чтобы 5-минутная песня не съела гигабайт памяти)."""
    # Кадр k центрирован на k*HOP: так видно и самое начало, и самый конец файла.
    audio = np.pad(audio, (WIN // 2, WIN // 2))
    window = np.hanning(WIN).astype(np.float32)
    short_window = np.hanning(N_SHORT).astype(np.float32)
    centre = (WIN - N_SHORT) // 2  # короткое окно — в центре длинного
    n_frames = 1 + (len(audio) - WIN) // HOP
    chunk = 512
    for start in range(0, n_frames, chunk):
        idx = np.arange(start, min(start + chunk, n_frames))[:, None] * HOP
        frames = audio[idx + np.arange(WIN)] * window
        short = audio[idx + centre + np.arange(N_SHORT)] * short_window
        yield (
            np.abs(np.fft.rfft(frames, n=N_FFT, axis=1)).astype(np.float32),
            np.abs(np.fft.rfft(short, axis=1)).astype(np.float32),
        )


def candidate_grid(lo: int, hi: int):
    """Частоты кандидатов (с под-шагами) и номера бинов БПФ для их обертонов."""
    # Под-шаги симметрично вокруг ноты: для 76 это 75.67, 76.0, 76.33.
    pitches = (
        np.arange(lo * SUBSTEPS, (hi + 1) * SUBSTEPS) / SUBSTEPS
        - (SUBSTEPS // 2) / SUBSTEPS
    )
    f0 = 440.0 * 2 ** ((pitches - 69) / 12)
    h = np.arange(1, HARMONICS + 1)
    bins = f0[:, None] * h[None, :] * N_FFT / SR  # дробный номер бина
    weights = HARMONIC_DECAY ** (h - 1) * np.ones_like(bins)
    weights[bins >= N_FFT // 2 - 1] = 0  # обертон выше Найквиста — не считаем
    bins = np.minimum(bins, N_FFT // 2 - 2)
    return bins, weights


def salience(audio: np.ndarray, lo: int, hi: int):
    """Заметность нот (кадры × полутоны), спектральный поток
    и короткий спектр (для поиска атак)."""
    bins, weights = candidate_grid(lo, hi)
    b0 = np.floor(bins).astype(int)
    frac = (bins - b0).astype(np.float32)
    sal_parts, flux, shorts = [], [], []
    prev = None
    for mag, short in frames_spectrum(audio):
        comp = np.sqrt(mag)  # сжатие: громкий бас не забивает всё
        # Значение спектра в дробном бине — линейная интерполяция соседей.
        val = comp[:, b0] * (1 - frac) + comp[:, b0 + 1] * frac
        s = (val * weights).sum(axis=2)  # (кадры, кандидаты)
        # Из 3 под-шагов полутона берём лучший.
        s = s.reshape(len(s), -1, SUBSTEPS).max(axis=2)
        sal_parts.append(s)
        # Спектральный поток: насколько (короткий) спектр вырос с прошлого кадра.
        sc = np.sqrt(short)
        first = sc[:1] if prev is None else prev
        flux.append(np.maximum(sc - np.vstack([first, sc[:-1]]), 0).sum(axis=1))
        prev = sc[-1:]
        shorts.append(sc)
    return (
        np.vstack(sal_parts),
        np.concatenate(flux),
        np.vstack(shorts),
    )


def viterbi(
    sal: np.ndarray,
    sensitivity: float,
    smooth: float = 1.0,
    allowed: np.ndarray | None = None,
    lo: int = 52,
) -> np.ndarray:
    """Плавный путь по нотам. Возвращает индекс полутона на кадр или -1 (тишина).
    allowed — маска разрешённых полутонов: остальные ноты путь не выбирает."""
    n_frames, n_pitch = sal.shape
    # Нормируем заметность в каждом кадре: доля от самой заметной ноты.
    peak = sal.max(axis=1, keepdims=True) + 1e-9
    rel = sal / peak
    # «Звучит ли мелодия»: кадр достаточно громкий и есть явный пик.
    # Громкость — по обертонам самой заметной ноты, а не по всему спектру:
    # иначе щелчки и барабаны (шум на всех частотах) кажутся «громче» мелодии,
    # задают порог, и настоящие ноты проваливаются в «тишину».
    loud = peak[:, 0] / (np.percentile(peak, 95) + 1e-9)
    contrast = peak[:, 0] / (np.median(sal, axis=1) + 1e-9)
    # Чувствительность двигает порог «тут тихо, мелодии нет».
    voiced = np.clip((loud - (0.16 - 0.14 * sensitivity)) * 4, 0, 1) * np.clip(
        (contrast - 1.3) / 1.2, 0, 1
    )
    # Небольшой бонус высоким нотам: мелодия обычно выше аккомпанемента.
    # Бонус задан на полутон (0.8 на 3 октавы от E3), а не растянут на диапазон:
    # иначе при узком диапазоне он растёт, и путь перескакивает на октаву выше.
    tilt = (lo + np.arange(n_pitch) - 52) * (0.8 / 36)

    # Состояния 0..n_pitch-1 — ноты, n_pitch — тишина. Всё в логарифмах.
    emit = np.empty((n_frames, n_pitch + 1), dtype=np.float32)
    emit[:, :n_pitch] = np.log(rel + 0.05) + tilt + np.log(voiced[:, None] + 1e-3)
    if allowed is not None:
        emit[:, :n_pitch][:, ~allowed] = -1e4  # такой ноты у инструмента нет
    emit[:, n_pitch] = np.log(1 - voiced + 1e-3) + np.log(
        0.35 + 0.3 * (1 - sensitivity)
    )

    jump = np.abs(np.arange(n_pitch)[:, None] - np.arange(n_pitch)[None, :])
    trans = np.zeros((n_pitch + 1, n_pitch + 1), dtype=np.float32)
    trans[:n_pitch, :n_pitch] = (
        -(np.minimum(jump, 12) * JUMP_COST + (jump > 0) * JUMP_BASE) * smooth
    )
    trans[:n_pitch, n_pitch] = -1.5  # нота → тишина
    trans[n_pitch, :n_pitch] = -1.5  # тишина → нота

    back = np.empty((n_frames, n_pitch + 1), dtype=np.int16)
    score = emit[0].copy()
    for t in range(1, n_frames):
        cand = score[:, None] + trans  # (откуда, куда)
        back[t] = cand.argmax(axis=0)
        score = cand.max(axis=0) + emit[t]
    path = np.empty(n_frames, dtype=int)
    path[-1] = int(score.argmax())
    for t in range(n_frames - 1, 0, -1):
        path[t - 1] = back[t, path[t]]
    path[path == n_pitch] = -1
    return path


def onsets(flux: np.ndarray, min_gap: float = 0.06) -> set[int]:
    """Кадры, где начинается новый звук: пик потока выше местного среднего.
    Окна заданы в секундах, чтобы не зависеть от HOP. Из пиков ближе min_gap
    друг к другу оставляем сильнейший: одна атака часто даёт два-три пика."""
    sec = HOP / SR
    k = max(1, round(0.16 / sec))
    local = np.convolve(flux, np.ones(2 * k + 1) / (2 * k + 1), mode="same")
    thr = local * 1.5 + np.median(flux) * 0.5
    peaks = (flux > thr) & (flux >= np.roll(flux, 1)) & (flux >= np.roll(flux, -1))
    gap = max(1, round(min_gap / sec))
    kept: list[int] = []
    for i in sorted(np.flatnonzero(peaks).tolist(), key=lambda i: -flux[i]):
        if all(abs(i - j) >= gap for j in kept):
            kept.append(i)
    return set(kept)


def note_band(short: np.ndarray, midi: int) -> np.ndarray:
    """Громкость первых трёх обертонов ноты в коротком спектре (по кадрам)."""
    f0 = 440.0 * 2 ** ((midi - 69) / 12)
    out = np.zeros(len(short), dtype=np.float32)
    for h in (1, 2, 3):
        b = round(f0 * h * N_SHORT / SR)
        if b + 1 < short.shape[1]:
            out += short[:, b - 1 : b + 2].max(axis=1)
    return out


def path_to_notes(
    path: np.ndarray, short: np.ndarray, flux: np.ndarray, opts: Options
) -> list[tuple[int, float, float]]:
    """Кадры → ноты (midi, начало в секундах, длина в секундах)."""
    lo = opts.lo
    sec = HOP / SR

    def frames(seconds: float) -> int:
        return max(1, round(seconds / sec))

    min_frames = max(3, frames(opts.min_note))
    blip = max(2, frames(opts.blip))
    near = frames(0.025)  # атака «рядом», если до неё не дальше ~25 мс
    dip_span, recent_span, rise_span = frames(0.035), frames(0.23), frames(0.07)
    # Порог роста громкости ноты при повторе: split=0.5 → 1.13×.
    # Барабан или вибрато дают ≈1.0×, настоящий повтор — от ~1.2× (по стенду).
    rise_need = 1.25 - 0.24 * opts.split
    starts = onsets(flux)
    bands: dict[int, np.ndarray] = {}

    def band(p: int) -> np.ndarray:
        if p not in bands:
            bands[p] = note_band(short, lo + p)
        return bands[p]

    def attack_at(j: int) -> bool:
        return any(k in starts for k in range(j - near, j + near + 1))

    def reattack(j: int, p: int) -> bool:
        """Повтор той же ноты: всплеск в спектре И громкость именно этой ноты
        снова выросла после затухания. Спектр уже сжат корнем, поэтому
        пороги мягкие: 1.13× здесь — это ≈1.28× по амплитуде."""
        # Режем ровно в кадре атаки: проверка идёт по каждому кадру, так что
        # одна атака сработает один раз (с допуском она резала бы ноту дважды).
        if j < dip_span + 1 or j not in starts:
            return False
        b = band(p)
        dip = b[j - dip_span : j + 1].min()
        recent = b[max(0, j - recent_span) : j - 1].max()
        rise = b[j : j + rise_span].max()
        return dip < recent * 0.95 and rise > dip * rise_need

    segs, i = [], 0
    while i < len(path):
        p = path[i]
        j = i + 1
        while (
            j < len(path)
            and path[j] == p
            and not (p >= 0 and j - i >= min_frames and reattack(j, p))
        ):
            j += 1
        segs.append([int(p), i, j])
        i = j

    # Короткие «блипы» приклеиваем к соседу слева. Блип — это скольжение голоса
    # или смесь двух нот в одном окне. Но если у короткого куска есть своя
    # атака, это настоящая нота: трель, форшлаг, быстрый пассаж.
    merged: list[list[int]] = []
    for seg in segs:
        p, a, b = seg
        short_seg = b - a < blip or (
            b - a < blip * 1.4 and merged and abs(p - merged[-1][0]) == 1
        )
        if (
            merged
            and merged[-1][2] == a
            and merged[-1][0] >= 0
            and p >= 0
            and short_seg
            and not (b - a >= min_frames and attack_at(a))
        ):
            merged[-1][2] = b
        else:
            merged.append(seg)
    # Кадры центрированы (см. frames_spectrum): кадр a — это момент a*sec.
    return [
        (lo + p, a * sec, (b - a) * sec)
        for p, a, b in merged
        if p >= 0 and b - a >= min_frames
    ]


def estimate_bpm(flux: np.ndarray) -> float:
    """Темп по автокорреляции атак: период, с которым повторяются удары.
    Ищем в разумных пределах 70–180 BPM, чтобы не спутать долю с тактом."""
    sec = HOP / SR
    f = flux - flux.mean()
    if len(f) < 4 or not f.any():
        return 120.0
    ac = np.correlate(f, f, mode="full")[len(f) - 1 :]
    lags = np.arange(len(ac)) * sec
    ok = (lags >= 60 / 180) & (lags <= 60 / 70)
    if not ok.any():
        return 120.0
    # Небольшой вес в пользу ~120 BPM: из двух равных кандидатов берём «обычный» темп.
    weight = np.exp(-0.5 * (np.log2(lags[ok] * 2) / 1.0) ** 2)
    period = lags[ok][int(np.argmax(ac[ok] * weight))]
    return round(60 / period, 1)


def transcribe(
    path: str | Path,
    opts: Options | None = None,
    allowed: list[int] | None = None,
    **kwargs,
) -> Song:
    """Главная функция: файл → Song с одной дорожкой-мелодией.

    Настройки — объектом Options или ключами: transcribe(f, lo=57, split=0.8).
    allowed — MIDI-ноты, которые умеет инструмент. Для записи игрового сямисэна
    это его строй: другие ноты там звучать не могут, и путь их не выбирает,
    а диапазон берётся по ним (вместо lo/hi).
    Угаданный темп кладём в song.bpm: интерфейс показывает его в поле «темп».
    """
    opts = opts or Options.from_dict(kwargs)
    return _transcribe(path, _load(path), opts, allowed)


def _load(path: str | Path) -> np.ndarray:
    audio = decode(path)
    if len(audio) < SR // 2:
        raise AudioError("audio_short")
    return audio / (np.abs(audio).max() + 1e-9)


def _melody(audio: np.ndarray, opts: Options, allowed: list[int] | None):
    """Сырые ноты (midi, начало, длина в с) и поток атак для темпа."""
    mask = None
    if allowed:
        opts = replace(opts, lo=min(allowed), hi=max(allowed))
        mask = np.isin(np.arange(opts.lo, opts.hi + 1), allowed)
    sal, flux, short = salience(audio, opts.lo, opts.hi)
    path_ = viterbi(sal, opts.sensitivity, opts.smooth, mask, opts.lo)
    return path_to_notes(path_, short, flux, opts), flux


def auto_options(path: str | Path, instrument: list[int] | None = None) -> Options:
    """Подбирает настройки под песню, чтобы ползунки не нужно было трогать.

    Пробный разбор с настройками по умолчанию, а по нему:
    - запись игрового сямисэна: на исходной высоте почти все ноты (85%+)
      есть у инструмента (instrument), и никакой сдвиг не подходит лучше —
      включаем режим «из игры». Считаем по числу нот, а не по длительности:
      ошибки распознавания обычно длинные (хвосты, гул), а их мало;
      и разных нот должно быть хотя бы 5;
    - быстрая песня (ноты идут чаще ~7 в секунду) — ловим ноты от 30 мс.
    """
    o = Options()
    raw, _ = _melody(_load(path), o, None)
    if len(raw) < 8:
        return o
    midi = np.array([m for m, _, _ in raw])
    starts = np.array([t for _, t, _ in raw])
    if instrument:
        fit = {k: np.isin(midi + k, instrument).mean() for k in range(-12, 13)}
        # 5+ разных нот: в мелодии из двух-трёх нот «всё влезло» бывает случайно
        varied = len(set(midi.tolist())) >= 5
        o.game = bool(varied and fit[0] >= 0.85 and fit[0] >= max(fit.values()))
    if np.median(np.diff(starts)) < 0.15:
        o.min_note, o.blip = 0.03, 0.05
    return o


def nudge(opts: Options, step: int) -> Options:
    """Кнопки «Нот слишком мало» (step=+1) и «Много лишних нот» (step=-1):
    сдвигают сразу несколько ручек в одну сторону, без музыкальных терминов."""
    step = 1 if step > 0 else -1
    return Options.from_dict(
        {
            **{f.name: getattr(opts, f.name) for f in fields(Options)},
            "sensitivity": round(opts.sensitivity + 0.15 * step, 2),
            "min_note": round(opts.min_note - 0.015 * step, 3),
            "blip": round(opts.blip - 0.015 * step, 3),
            "split": round(opts.split + 0.15 * step, 2),
        }
    )


def _transcribe(path, audio: np.ndarray, opts: Options, allowed) -> Song:
    raw, flux = _melody(audio, opts, allowed)
    if not raw:
        raise AudioError("audio_no_melody")
    bpm = opts.bpm or estimate_bpm(flux)
    ticks_per_sec = PPQ * bpm / 60
    notes = [
        Note(m, round(t * ticks_per_sec), max(1, round(d * ticks_per_sec)), t, d)
        for m, t, d in raw
    ]
    # Имя пустое: подпись «Мелодия из аудио» на нужном языке собирает интерфейс.
    return Song(Path(path).stem, PPQ, (4, 4), [Track("", notes)], bpm=bpm)
