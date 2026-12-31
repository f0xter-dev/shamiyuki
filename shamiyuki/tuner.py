"""Тюнер: слушает звук, который идёт в колонки (то есть игру), и определяет ноту.

Два режима:
  • просто тюнер — показывает, какая нота звучит и насколько она «мимо» (в центах);
  • автонастройка — ты по очереди играешь в игре клавиши из списка, а тюнер
    на каждый щипок записывает ноту в свою клетку строя.

Как определяется высота — алгоритм YIN (de Cheveigné & Kawahara, 2002):
звук сравнивается сам с собой, сдвинутым на τ отсчётов. Когда τ равно периоду
ноты, сдвинутая копия почти совпадает с оригиналом — разность близка к нулю.
Частота = частота дискретизации / τ. Плюс две хитрости: разность нормируется
(иначе всегда выигрывают маленькие τ) и берётся ПЕРВЫЙ провал ниже порога
(иначе ловим октаву ниже — у периода 2τ разность тоже маленькая).

Анализ идёт в фоновом потоке на Python, а не в окне: пока ты в Roblox, окно
программы скрыто, и браузерный движок притормаживает его таймеры.
"""

import math
import shutil
import subprocess
import sys
import threading
import time
from collections import deque

import numpy as np

from shamiyuki.instrument import note_name
from shamiyuki.samples import clean_env

RATE = 44100
WINDOW = 4096  # ~93 мс звука на один замер: хватает на 10+ периодов даже у C4
STEP = 0.05  # замер каждые 50 мс
FMIN, FMAX = 70.0, 2000.0
YIN_THRESHOLD = 0.15
SILENCE_RMS = 0.002  # тише этого — считаем, что ничего не звучит


def yin(x: np.ndarray, rate: int = RATE) -> tuple[float, float]:
    """Частота (Гц) и уверенность 0..1. (0, 0) — периодичности не нашли."""
    x = x - x.mean()
    n = len(x)
    tau_min, tau_max = int(rate / FMAX), min(int(rate / FMIN), n // 2)
    # Разность d(τ) = Σ (x[i] − x[i+τ])² через автокорреляцию на БПФ — в сотни раз быстрее цикла.
    w = n - tau_max  # сравниваем окна одной длины: x[0:w] и x[τ:τ+w]
    size = 1 << (n + w).bit_length()
    acf = np.fft.irfft(np.fft.rfft(x, size) * np.conj(np.fft.rfft(x[:w], size)), size)
    acf = acf[: tau_max + 1]  # acf[τ] = Σ x[i]·x[i+τ] по i < w
    energy = np.cumsum(x * x)
    e0 = energy[w - 1]
    e_tau = energy[np.arange(tau_max + 1) + w - 1] - np.concatenate(
        ([0.0], energy[: tau_max])
    )
    d = e0 + e_tau - 2 * acf
    # Нормировка: d'(τ) = d(τ) / среднее d до τ. Убирает перекос в сторону малых τ.
    cmnd = np.ones_like(d)
    running = np.cumsum(d[1:])
    cmnd[1:] = d[1:] * np.arange(1, tau_max + 1) / np.maximum(running, 1e-12)
    below = np.flatnonzero(cmnd[tau_min:] < YIN_THRESHOLD)
    if len(below):
        tau = tau_min + below[0]
        while tau + 1 <= tau_max and cmnd[tau + 1] < cmnd[tau]:
            tau += 1  # спускаемся на дно провала
    else:
        tau = tau_min + int(np.argmin(cmnd[tau_min:]))
        if cmnd[tau] > 0.35:
            return 0.0, 0.0
    # Параболой уточняем дно между отсчётами — так точность лучше одного цента.
    if 1 <= tau < tau_max:
        a, b, c = cmnd[tau - 1], cmnd[tau], cmnd[tau + 1]
        shift = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) else 0.0
    else:
        shift = 0.0
    return rate / (tau + shift), float(max(0.0, 1.0 - cmnd[tau]))


def freq_to_midi(freq: float) -> tuple[int, float]:
    """440 Гц → (69, 0.0): ближайшая нота и отклонение в центах."""
    exact = 69 + 12 * math.log2(freq / 440.0)
    midi = round(exact)
    return midi, (exact - midi) * 100


class Capture:
    """Поток звука из колонок. Linux — parec / pw-record, Windows — WASAPI loopback."""

    def __init__(self, on_chunk):
        self.on_chunk = on_chunk  # вызывается с кусками float32 моно
        self.proc = None
        self.stream = None
        self.pa = None
        self.thread = None
        self.alive = False

    def start(self) -> None:
        self.alive = True
        if sys.platform == "win32":
            self._start_windows()
        else:
            self._start_linux()

    def _linux_command(self) -> list[str] | None:
        common = ["--channels=1", f"--rate={RATE}"]
        if shutil.which("parec"):
            return ["parec", "--device=@DEFAULT_MONITOR@", "--format=float32le", *common]
        if shutil.which("pw-record"):
            return ["pw-record", "-P", "{ stream.capture.sink=true }", "--format=f32", *common, "-"]
        return None

    def _start_linux(self) -> None:
        cmd = self._linux_command()
        if cmd is None:
            raise RuntimeError("recorder_missing")
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=clean_env()
        )

        def pump():
            while self.alive:
                raw = self.proc.stdout.read(4096)  # 1024 отсчёта float32
                if not raw:
                    break
                usable = len(raw) - len(raw) % 4
                self.on_chunk(np.frombuffer(raw[:usable], dtype="<f4"))

        self.thread = threading.Thread(target=pump, daemon=True)
        self.thread.start()

    def _start_windows(self) -> None:
        import pyaudiowpatch as pyaudio

        self.pa = pyaudio.PyAudio()
        wasapi = self.pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        dev = self.pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        if not dev.get("isLoopbackDevice"):
            dev = next(
                (lb for lb in self.pa.get_loopback_device_info_generator() if dev["name"] in lb["name"]),
                None,
            )
            if dev is None:
                raise RuntimeError("recorder_missing")
        channels = max(1, int(dev["maxInputChannels"]))
        self.rate = int(dev["defaultSampleRate"])

        def grab(data, frames, time_info, status):
            x = np.frombuffer(data, dtype=np.float32).reshape(-1, channels).mean(axis=1)
            self.on_chunk(x)
            return (None, pyaudio.paContinue)

        self.stream = self.pa.open(
            format=pyaudio.paFloat32,
            channels=channels,
            rate=self.rate,
            input=True,
            input_device_index=dev["index"],
            frames_per_buffer=1024,
            stream_callback=grab,
        )

    def stop(self) -> None:
        self.alive = False
        if self.proc:
            self.proc.kill()
            self.proc = None
        if self.stream:
            self.stream.stop_stream()
            self.stream.close()
            self.stream = None
        if self.pa:
            self.pa.terminate()
            self.pa = None


class Tuner:
    """Фоновый тюнер. Окно раз в ~200 мс спрашивает state() и рисует результат."""

    def __init__(self):
        self.lock = threading.Lock()
        self.ring = np.zeros(RATE, dtype=np.float32)  # последняя секунда звука
        self.filled = 0
        self.rate = RATE
        self.capture = None
        self.worker = None
        self.running = False
        self.error = None
        self.reading = None
        self.levels = deque(maxlen=4)  # громкость последних замеров (~0.2 с)
        self.auto = None
        self.expected = None

    # ---------- звук ----------
    def _push(self, x: np.ndarray) -> None:
        with self.lock:
            n = len(x)
            if n >= len(self.ring):
                self.ring[:] = x[-len(self.ring) :]
            else:
                self.ring = np.roll(self.ring, -n)
                self.ring[-n:] = x
            self.filled += n

    def _window(self) -> np.ndarray | None:
        with self.lock:
            if self.filled < WINDOW:
                return None
            return self.ring[-WINDOW:].copy()

    # ---------- управление ----------
    def start(self, targets: list[str] | None = None, source=None, expected=None) -> dict:
        """targets — подписи клеток для автонастройки (["U", "Q+U", …]) или None.
        expected — примерные ноты клеток (MIDI): из них берём только ОКТАВУ.
        source — свой источник звука (для тестов) вместо колонок."""
        self.expected = expected
        self.stop()
        self.error = None
        self.reading = None
        self.levels.clear()
        self.filled = 0
        self.auto = (
            {"targets": targets, "found": [None] * len(targets), "index": 0, "onset": None}
            if targets
            else None
        )
        self.capture = source or Capture(self._push)
        try:
            self.capture.start()
        except Exception as e:  # noqa: BLE001 — нет программы записи, занят драйвер звука
            self.capture = None
            code = str(e) if str(e) == "recorder_missing" else "tuner_failed"
            return {"error": code, "detail": "" if code == "recorder_missing" else str(e)}
        self.rate = getattr(self.capture, "rate", RATE)
        self.running = True
        self.worker = threading.Thread(target=self._loop, daemon=True)
        self.worker.start()
        return self.state()

    def stop(self) -> None:
        self.running = False
        if self.capture:
            self.capture.stop()
            self.capture = None

    def skip(self, step: int) -> dict:
        """Пропустить клетку (+1) или вернуться к прошлой (−1) в автонастройке."""
        a = self.auto
        if a:
            a["index"] = max(0, min(len(a["targets"]), a["index"] + step))
            a["onset"] = None
        return self.state()

    # ---------- анализ ----------
    def _loop(self) -> None:
        while self.running:
            t0 = time.monotonic()
            x = self._window()
            if x is not None:
                self._analyze(x, t0)
            time.sleep(max(0.0, STEP - (time.monotonic() - t0)))

    def _analyze(self, x: np.ndarray, now: float) -> None:
        level = float(np.sqrt(np.mean(x * x)))
        # Атака (новый щипок): громкость резко выросла по сравнению с тем, что было
        # 100 мс назад. Сравниваем именно с недавним прошлым, а не с тишиной:
        # иначе вся затухающая нота казалась бы одной длинной «атакой».
        before = self.levels[-2] if len(self.levels) >= 2 else 0.0
        self.levels.append(level)
        a = self.auto
        auto_on = a is not None and a["index"] < len(a["targets"])
        # Атаку отмечаем до поиска высоты: в первые миллисекунды щипок шумный
        # и высоты у него ещё нет, а пропустить атаку нельзя.
        fresh_onset = a and a["onset"] and now - a["onset"]["t"] < 0.15
        if auto_on and not fresh_onset and level > max(before * 1.5, SILENCE_RMS * 3):
            a["onset"] = {"t": now, "votes": []}  # новый щипок — начинаем голосование
        if level < SILENCE_RMS:
            self.reading = None
            return
        freq, conf = yin(x, self.rate)
        if not freq or conf < 0.6:
            self.reading = None
            return
        midi, cents = freq_to_midi(freq)
        self.reading = {
            "midi": midi,
            "note": note_name(midi),
            "cents": round(cents),
            "freq": round(freq, 1),
            "level": level,
            "t": now,
        }
        if not auto_on:
            return
        onset = a["onset"]
        if onset is None:
            return
        onset["votes"].append(midi)
        votes = onset["votes"]
        # Нота принята, когда 3 замера подряд после атаки (~150 мс) дали одно и то же.
        if len(votes) >= 3 and votes[-1] == votes[-2] == votes[-3]:
            a["found"][a["index"]] = self._fix_octave(midi, a["index"])
            a["index"] += 1
            a["onset"] = None  # следующая клетка ждёт следующего щипка
        elif now - onset["t"] > 1.2:
            a["onset"] = None  # звук так и не устоялся — ждём новый щипок

    def _fix_octave(self, midi: int, index: int) -> int:
        """У струны U сильный второй обертон: тюнер (и любой тюнер на телефоне тоже)
        иногда слышит C6 вместо C5. Буква ноты определяется надёжно, а октава —
        нет, поэтому октаву берём ту, что ближе к ожидаемой ноте этой клетки.
        Настоящая нота, отличающаяся от ожидания меньше чем на 6 полутонов,
        от этого не меняется."""
        exp = self.expected[index] if self.expected and index < len(self.expected) else None
        if exp is None:
            return midi
        return midi + 12 * round((exp - midi) / 12)

    def state(self) -> dict:
        r = self.reading
        fresh = r is not None and time.monotonic() - r["t"] < 0.4
        out = {
            "running": self.running,
            "reading": {k: v for k, v in r.items() if k != "t"} if fresh else None,
        }
        if self.auto:
            a = self.auto
            out["auto"] = {
                "index": a["index"],
                "total": len(a["targets"]),
                "found": [note_name(m) if m is not None else None for m in a["found"]],
                "done": a["index"] >= len(a["targets"]),
            }
        return out
