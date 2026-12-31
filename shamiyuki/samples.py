"""Записи звука сямисэна: какие ноты записаны, запись прямо из игры, обрезка тишины.

Файлы лежат в ~/.config/shamiyuki/samples (в Windows — %APPDATA%/shamiyuki/samples)
и называются по клавишам игры:
    U.wav, Q.wav, W.wav ...      — без Shift (Q = зажать Q и дёрнуть U)
    shift_U.wav, shift_Q.wav ... — с Shift
Можно положить и файлы с названием ноты: C4.wav, F#4.wav — они тоже подхватятся.
Если какой-то ноты нет, интерфейс возьмёт ближайшую запись и подстроит высоту.
"""

import base64
import os
import shutil
import signal
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

from shamiyuki.instrument import (
    SHIFT_SEMITONES,
    STRINGS,
    Instrument,
    note_name,
    parse_note,
)

from shamiyuki.config import app_dir, bundle_dir

SAMPLES_DIR = app_dir("shamiyuki") / "samples"
# Звуки, которые идут вместе с программой: копируются к пользователю при первом запуске.
DEFAULT_SAMPLES = bundle_dir() / "shamiyuki" / "default_samples"
SEEDED_MARK = ".defaults-copied"
RECORD_SECONDS = 2.5
KEEP_SECONDS = 1.8
RATE = 44100


class SampleError(ValueError):
    """Ошибка записи с кодом: текст по коду собирает интерфейс."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def clean_env() -> dict[str, str]:
    """Окружение для системных программ (в собранной PyInstaller версии убираем её библиотеки)."""
    env = os.environ.copy()
    if getattr(sys, "frozen", False):
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original:
            env["LD_LIBRARY_PATH"] = original
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


def slots(inst: Instrument) -> list[dict]:
    """36 ячеек: 18 клавиш × (без Shift, с Shift).

    Файл называется по стандартной клавише позиции (Q.wav, shift_T.wav), а подпись —
    по твоей раскладке. Так записи не теряются, если переназначить клавиши."""
    out = []
    for shift in (False, True):
        for s, (pluck, frets) in enumerate(inst.strings):
            for f, fret in enumerate(frets):
                std_pluck, std_frets = STRINGS[s]
                slot_id = ("shift_" if shift else "") + (std_frets[f] or std_pluck)
                label = ("⇧" if shift else "") + (f"{fret}+{pluck}" if fret else pluck)
                midi = inst.tuning[s][f] + (SHIFT_SEMITONES if shift else 0)
                path = SAMPLES_DIR / f"{slot_id}.wav"
                out.append(
                    {
                        "id": slot_id,
                        "label": label,
                        "string": s,
                        "midi": midi,
                        "note": note_name(midi),
                        "has": path.exists(),
                    }
                )
    return out


def seed_defaults() -> None:
    """Один раз кладём звуки из комплекта, если своих записей ещё нет.
    Метка не даёт вернуть их снова, если человек потом удалил записи сам."""
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    mark = SAMPLES_DIR / SEEDED_MARK
    if mark.exists() or not DEFAULT_SAMPLES.is_dir():
        return
    if not any(SAMPLES_DIR.glob("*.wav")):
        for src in DEFAULT_SAMPLES.glob("*.wav"):
            shutil.copyfile(src, SAMPLES_DIR / src.name)
    mark.touch()


def all_samples(inst: Instrument) -> list[dict]:
    """Все записи с высотой ноты и содержимым в base64 — для WebAudio в интерфейсе."""
    seed_defaults()
    by_id = {s["id"]: s["midi"] for s in slots(inst)}
    out = []
    seen = set()
    # Ряд ⇧O (C5–F5) звучит на тех же нотах, что и струна U, а ⇧U/⇧I тоже совпадают
    # с соседями. На одну ноту оставляем одну запись — без Shift (их пишут напрямую).
    # Порядок задаём сами: на Windows сортировка путей не различает регистр, и раньше
    # shift_O.wav вставал перед U.wav и подменял его (U звучал с шумом записи ⇧O).
    paths = sorted(SAMPLES_DIR.glob("*.wav"), key=lambda p: (p.stem.startswith("shift_"), p.stem))
    for path in paths:
        midi = by_id.get(path.stem)
        if midi is None:
            midi = parse_note(path.stem)  # файл вида C#4.wav
        if midi is None or midi in seen:
            continue
        seen.add(midi)
        out.append(
            {
                "midi": midi,
                "file": path.name,
                "b64": base64.b64encode(path.read_bytes()).decode(),
            }
        )
    return out


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width != 2:
        raise SampleError("wav_16bit")
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def write_wav(data: np.ndarray, rate: int, path: Path) -> None:
    pcm = (np.clip(data, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def trim(data: np.ndarray, rate: int) -> np.ndarray:
    """Отрезаем тишину до щипка, оставляем ~1.8 с, плавно глушим хвост, выравниваем громкость."""
    peak = float(np.max(np.abs(data))) if len(data) else 0.0
    if peak < 0.01:
        raise SampleError("record_silent")
    start = int(np.argmax(np.abs(data) > peak * 0.12))
    start = max(0, start - int(0.005 * rate))
    cut = data[start : start + int(KEEP_SECONDS * rate)].copy()
    fade = min(len(cut), int(0.25 * rate))
    cut[-fade:] *= np.linspace(1, 0, fade)
    return cut / np.max(np.abs(cut)) * 0.9


def detect_pitch(data: np.ndarray, rate: int, near: int | None = None) -> float | None:
    """Частота ноты в записи (по середине звука, где он уже ровный).
    near — ожидаемая нота: из неё берём октаву (см. Tuner._fix_octave)."""
    from shamiyuki.tuner import WINDOW, freq_to_midi, yin  # тюнер импортирует этот модуль

    freqs = []
    for start in (0.08, 0.16, 0.24, 0.32):
        seg = data[int(start * rate) : int(start * rate) + WINDOW]
        if len(seg) == WINDOW:
            f, conf = yin(seg, rate)
            if f and conf > 0.6:
                freqs.append(f)
    if not freqs:
        return None
    f = float(np.median(freqs))
    if near is not None:
        midi, _ = freq_to_midi(f)
        f *= 2.0 ** round((near - midi) / 12)
    return f


def clean(data: np.ndarray, rate: int, midi: int | None) -> tuple[np.ndarray, float]:
    """Убираем из записи всё, что не похоже на ноту: птиц, шаги, шум.

    У струны энергия сидит только на обертонах f, 2f, 3f… — узких «полосках» спектра.
    Птица щебечет как попало, в основном МЕЖДУ этими полосками. Поэтому режем звук
    на кусочки по 46 мс, в каждом оставляем частоты рядом с обертонами, а остальное
    приглушаем в 4 раза, а короткие всплески (щебет) — почти до нуля. Возвращаем чистый звук и «чистоту» исходной записи 0..1:
    какая доля энергии была на обертонах (меньше ~0.6 — запись шумная)."""
    # Опираемся на ноту клетки; запись лишь уточняет её (струна бывает чуть расстроена).
    # Если запись «услышала» что-то далёкое — это шум, ему не верим.
    target = 440.0 * 2 ** ((midi - 69) / 12) if midi is not None else None
    heard = detect_pitch(data, rate, midi)
    if target and heard and abs(12 * np.log2(heard / target)) < 0.6:
        f0 = heard
    else:
        f0 = target or heard
    if f0 is None:
        return data, 0.0
    n_fft, hop = 4096, 512
    window = np.hanning(n_fft).astype(np.float32)
    pad = np.concatenate([np.zeros(n_fft), data, np.zeros(n_fft)]).astype(np.float32)
    starts = range(0, len(pad) - n_fft, hop)
    spec = np.array([np.fft.rfft(pad[i : i + n_fft] * window) for i in starts])
    freqs = np.fft.rfftfreq(n_fft, 1 / rate)
    harmonic = np.maximum(np.round(freqs / f0), 1)
    # 1) Полоски обертонов: ±1% частоты обертона (струна чуть «плывёт»),
    #    но не уже 1.5 бина и не шире 15% расстояния между обертонами.
    width = np.clip(0.01 * harmonic * f0, 1.5 * rate / n_fft, 0.15 * f0)
    near = (np.abs(freqs - harmonic * f0) < width) & (freqs > f0 * 0.7)
    mask = np.where(near, 1.0, 1 / 4).astype(np.float32)
    power = np.abs(spec) ** 2
    quality = float((power * near).sum() / max(power.sum(), 1e-12))
    # 2) Короткие всплески: обертон струны звучит долго и ровно затухает, а щебет
    #    проносится по частоте за пару кусочков. Медиана по времени (9 кусочков ≈ 0.1 с)
    #    у каждой частоты — это «ровная» часть; всё, что сильно выше неё, — всплеск.
    mag = np.abs(spec)
    half = 4
    padded = np.pad(mag, ((half, half), (0, 0)), mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * half + 1, axis=0)
    steady = np.median(windows, axis=-1)
    mask = mask * np.clip(steady / np.maximum(mag, 1e-9), 0, 1) ** 2
    mask[: int(0.03 * rate / hop) + n_fft // hop] = np.maximum(
        mask[: int(0.03 * rate / hop) + n_fft // hop], near * 1.0
    )  # начало щипка медиана бы «съела» — там оставляем обертоны целиком
    out = np.zeros(len(pad), dtype=np.float32)
    norm = np.zeros(len(pad), dtype=np.float32)
    for k, i in enumerate(starts):
        out[i : i + n_fft] += np.fft.irfft(spec[k] * mask[k], n_fft).astype(np.float32) * window
        norm[i : i + n_fft] += window**2
    out = (out / np.maximum(norm, 1e-6))[n_fft : n_fft + len(data)]
    # Первые 15 мс — сам щипок, у него широкий спектр; его оставляем как есть.
    attack = int(0.015 * rate)
    blend = np.linspace(0, 1, attack)
    out[:attack] = data[:attack] * (1 - blend) + out[:attack] * blend
    return out / max(float(np.max(np.abs(out))), 1e-9) * 0.9, quality


def finish(data: np.ndarray, rate: int, slot_id: str, midi: int | None) -> dict:
    """Обрезать и сохранить. Ответ: нота записи и не шумно ли было вокруг."""
    cut = trim(data, rate)
    # Сам звук не трогаем: очистка делала его ненатуральным. clean() нужна только,
    # чтобы оценить, было ли вокруг шумно, и предложить переиграть.
    _, quality = clean(cut, rate, midi)
    write_wav(cut, rate, SAMPLES_DIR / f"{slot_id}.wav")
    f0 = detect_pitch(cut, rate, midi)
    heard = None
    if f0:
        from shamiyuki.tuner import freq_to_midi

        heard = note_name(freq_to_midi(f0)[0])
    return {"ok": True, "quality": round(quality, 2), "noisy": quality < 0.55, "heard": heard}


def recorder_command(out: Path) -> list[str] | None:
    """Чем записывать звук, который сейчас идёт в колонки (монитор вывода)."""
    if shutil.which("parecord"):
        return [
            "parecord",
            "--device=@DEFAULT_MONITOR@",
            "--file-format=wav",
            "--channels=1",
            f"--rate={RATE}",
            str(out),
        ]
    if shutil.which("pw-record"):
        return [
            "pw-record",
            "-P",
            "{ stream.capture.sink=true }",
            "--channels=1",
            f"--rate={RATE}",
            str(out),
        ]
    return None


def record_windows() -> tuple[np.ndarray, int]:
    """Windows: пишем то, что идёт в колонки, через WASAPI loopback (PyAudioWPatch).
    Пока звука нет, Windows не присылает данных, поэтому собираем их в фоне и ждём по часам."""
    import pyaudiowpatch as pyaudio

    with pyaudio.PyAudio() as pa:
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            dev = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        except OSError:
            raise SampleError("recorder_missing")
        if not dev.get("isLoopbackDevice"):
            dev = next(
                (lb for lb in pa.get_loopback_device_info_generator() if dev["name"] in lb["name"]),
                None,
            )
            if dev is None:
                raise SampleError("recorder_missing")
        rate, channels = int(dev["defaultSampleRate"]), max(1, int(dev["maxInputChannels"]))
        chunks: list[bytes] = []

        def grab(data, frames, time_info, status):
            chunks.append(data)
            return (None, pyaudio.paContinue)

        stream = pa.open(
            format=pyaudio.paFloat32,
            channels=channels,
            rate=rate,
            input=True,
            input_device_index=dev["index"],
            frames_per_buffer=1024,
            stream_callback=grab,
        )
        time.sleep(RECORD_SECONDS)
        stream.stop_stream()
        stream.close()
    data = np.frombuffer(b"".join(chunks), dtype=np.float32)
    return data.reshape(-1, channels).mean(axis=1), rate


def record(slot_id: str, delay: float, midi: int | None = None) -> dict:
    """Ждём delay секунд (успеть переключиться в игру), пишем звук, обрезаем, сохраняем."""
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        time.sleep(delay)
        try:
            data, rate = record_windows()
            return finish(data, rate, slot_id, midi)
        except SampleError as e:
            return {"error": e.code}
        except Exception as e:  # драйвер звука, занятое устройство
            return {"error": "record_failed", "detail": str(e)}
    raw = SAMPLES_DIR / f".raw_{slot_id}.wav"
    cmd = recorder_command(raw)
    if cmd is None:
        return {"error": "recorder_missing"}
    time.sleep(delay)
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=clean_env()
    )
    time.sleep(RECORD_SECONDS)
    proc.send_signal(signal.SIGINT)  # SIGINT — запись корректно закрывает файл
    try:
        _, err = proc.communicate(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        _, err = proc.communicate()
    try:
        data, rate = read_wav(raw)
        result = finish(data, rate, slot_id, midi)
    except (OSError, EOFError, ValueError, wave.Error) as e:
        lines = (err or b"").decode(errors="ignore").strip().splitlines()
        stderr = lines[-1] if lines else ""
        if isinstance(e, SampleError):
            return {"error": e.code, "detail": stderr}
        return {
            "error": "record_failed",
            "detail": f"{e}" + (f" ({stderr})" if stderr else ""),
        }
    finally:
        raw.unlink(missing_ok=True)
    return result


def delete(slot_id: str) -> None:
    (SAMPLES_DIR / f"{slot_id}.wav").unlink(missing_ok=True)


def open_folder() -> None:
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(SAMPLES_DIR)  # noqa: S606 — открыть папку в Проводнике
    elif shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", str(SAMPLES_DIR)], env=clean_env())
