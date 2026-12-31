"""Окно на pywebview: интерфейс на HTML/CSS (shamiyuki/ui), логика на Python.

Каждый публичный метод класса Api можно вызвать из JavaScript:
    const data = await pywebview.api.arrange({...})
Python возвращает словари и списки — pywebview сам превращает их в JSON.
Звук целиком в интерфейсе (WebAudio): так нажатие клавиши звучит без задержки.
"""

import base64
import hashlib
import io
import json
import os
import sys
import wave
from dataclasses import asdict, replace
from pathlib import Path

import miniaudio
import mido
import numpy as np
import webview
import webview.dom

from shamiyuki import audio_notes, config, samples, scores
from shamiyuki.tuner import Tuner
from shamiyuki import updater
from shamiyuki.shortcut import ensure_start_menu
from shamiyuki import __version__
from shamiyuki.config import bundle_dir
from shamiyuki.simplify import simplify, whole_melody
from shamiyuki.arranger import (
    arrange,
    auto_transpose,
    group_notes,
    pick_track,
    split_bars,
)
from shamiyuki.instrument import DEFAULT_TUNING, Instrument, note_name, parse_note
from shamiyuki.midi_loader import (
    NoNotesError,
    Song,
    TempoMap,
    demo_song,
    load_midi,
    save_midi,
)

AUDIO_EXT = {".mp3", ".wav", ".flac", ".ogg"}
WHOLE = -1  # «дорожка» = мелодия, собранная со всех дорожек
MIDI_EXT = {".mid", ".midi"}

# Единственный текст, который нельзя отдать интерфейсу: фильтры системного диалога.
FILE_FILTERS = {
    "ru": ("MIDI и аудио", "Все файлы", "MIDI"),
    "en": ("MIDI and audio", "All files", "MIDI"),
}


def song_key(path) -> str:
    """Отпечаток файла по содержимому: переименуешь или перенесёшь песню —
    её настройки всё равно найдутся."""
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def ui_path() -> Path:
    """Где лежит index.html: рядом с кодом или внутри собранной PyInstaller программы."""
    return bundle_dir() / "shamiyuki" / "ui" / "index.html"


class Api:
    def __init__(self):
        self._window = (
            None  # с подчёркиванием — чтобы pywebview не пытался отдать окно в JS
        )
        self._song: Song = demo_song()
        self._inst = Instrument(config.load_tuning(), config.load_keys())
        self._tuner = Tuner()
        self._updater = updater.Updater()
        self._events = []
        self._whole = None  # кэш: мелодия из всей песни
        self._simple = 0  # сложность: 0 — как в оригинале, 1 — проще, 2 — совсем просто
        self._track = self._default_track()
        self._audio = None  # путь к аудиофайлу, если песня из mp3
        self._path = None  # открытый файл (MIDI или аудио); None — пример
        self._edits_key = "demo-jingle"  # под каким ключом лежат убранные ноты этой песни
        self._edits: list[dict] = config.load_song_edits("demo-jingle")
        self._transpose = 0  # сдвиг последней раскладки
        self._song_key = None  # его отпечаток: под ним лежат настройки песни
        self._audio_opts = asdict(audio_notes.Options())
        self._auto = True  # настройки подобраны программой, а не тобой

    # ---------- песня ----------
    def open_dialog(self, lang="en"):
        music, all_files, _ = FILE_FILTERS.get(lang, FILE_FILTERS["en"])
        paths = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            file_types=(
                f"{music} (*.mid;*.midi;*.mp3;*.wav;*.flac;*.ogg)",
                f"{all_files} (*.*)",
            ),
        )
        return self.load(paths[0]) if paths else None

    def load(self, path):
        """Открыть песню; удачно открытая попадает в «Мои песни»."""
        if not Path(path).is_file():
            return {"error": "file_missing", "file": Path(path).name}
        result = self._load(path)
        if "error" not in result:
            config.add_recent(path, self._song.name)
            try:
                self._use_edits(song_key(path))
            except OSError:
                self._use_edits(None)
            result = self.song_info()
        return result

    def _use_edits(self, key):
        """Убранные ноты и выбранные дорожка/сложность — свои у каждой песни."""
        self._edits_key = key
        self._edits = config.load_song_edits(key) if key else []
        view = config.load_song_view(key) if key else {}
        self._simple = view.get("simple", 0) if view.get("simple") in (0, 1, 2) else 0
        track = view.get("track")
        if isinstance(track, int) and self._valid_track(track):
            self._track = track

    def _default_track(self) -> int:
        return WHOLE if len(self._song.tracks) > 1 else pick_track(self._song)

    def _valid_track(self, track: int) -> bool:
        return track == WHOLE and len(self._song.tracks) > 1 or 0 <= track < len(self._song.tracks)

    def _source(self):
        """Дорожка, из которой берём ноты (или собранная со всех)."""
        if self._track != WHOLE:
            return self._song.tracks[self._track]
        if self._whole is None:
            self._whole = whole_melody(self._song)[0]
        return self._whole

    def _take_view(self, opts):
        """Дорожка и сложность из интерфейса; запоминаем их для песни, если поменялись."""
        track = int(opts.get("track", self._track))
        simple = int(opts.get("simple", self._simple))
        changed = False
        if self._valid_track(track) and track != self._track:
            self._track, changed = track, True
        if simple in (0, 1, 2) and simple != self._simple:
            self._simple, changed = simple, True
        if changed and self._edits_key:
            config.save_song_view(self._edits_key, {"track": self._track, "simple": self._simple})

    def _load(self, path):
        if Path(path).suffix.lower() in AUDIO_EXT:
            try:
                key = song_key(path)
            except OSError as e:
                return {"error": "audio_decode", "detail": str(e)}
            previous = self._audio, self._song_key
            self._audio, self._song_key = path, key
            saved = config.load_song_opts(key)
            try:
                o = audio_notes.Options.from_dict(saved) if saved else None
            except (TypeError, ValueError):
                o = None  # испорченная запись: подберём заново
            result = self._analyze(o)
            if "error" in result:
                self._audio, self._song_key = previous  # открытая песня не поменялась
            else:
                self._path = path
            return result
        try:
            self._song = load_midi(path)
        except NoNotesError:
            return {"error": "midi_empty"}
        except (OSError, EOFError, ValueError, KeyError, IndexError) as e:
            return {"error": "midi_read", "detail": str(e)}
        self._audio, self._path = None, path
        self._whole = None
        self._track = self._default_track()
        return self.song_info()

    # ---------- мои песни ----------
    def recent(self):
        here = str(Path(self._path).resolve()) if self._path else None
        return [
            {
                **i,
                "kind": "audio" if Path(i["path"]).suffix.lower() in AUDIO_EXT else "midi",
                "exists": Path(i["path"]).is_file(),
                "open": i["path"] == here,
            }
            for i in config.load_recent()
        ]

    def forget_recent(self, path):
        config.forget_recent(path)
        return self.recent()

    def save_midi(self, lang="en"):
        """То, что сейчас в листике, — в MIDI-файл. Песня из mp3 после этого
        открывается мгновенно и всегда одинаково, и её можно отправить другу."""
        if not self._events:
            return {"error": "nothing_to_save"}
        *_, midi_filter = FILE_FILTERS.get(lang, FILE_FILTERS["en"])
        folder = str(Path(self._path).parent) if self._path else ""
        paths = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=folder,
            save_filename=f"{self._song.name}.mid",
            file_types=(f"{midi_filter} (*.mid)",),
        )
        if not paths:
            return None
        path = Path(paths if isinstance(paths, str) else paths[0])
        if path.suffix.lower() not in MIDI_EXT:
            path = path.with_suffix(".mid")
        song = self._song
        tempos = song.tempos or [(0, mido.bpm2tempo(song.bpm or 120))]
        tmap = TempoMap(song.ppq, tempos)
        notes = [
            (e.ticks, tmap.ticks(e.time + e.duration) - e.ticks, k.midi)
            for e in self._events
            for k in e.keys
        ]
        try:
            save_midi(path, song.name, song.ppq, tempos, song.time_signature, notes)
        except (OSError, ValueError) as e:
            return {"error": "midi_save", "detail": str(e)}
        config.add_recent(str(path), path.stem)
        return {"path": str(path), "file": path.name}

    # ---------- перетаскивание файла в окно ----------
    def _bind_drop(self):
        self._window.dom.document.events.drop += webview.dom.DOMEventHandler(
            self._on_drop, prevent_default=True
        )

    def _on_drop(self, event):
        files = event.get("dataTransfer", {}).get("files", [])
        path = files[0].get("pywebviewFullPath") if files else None
        if not path:
            return
        if Path(path).suffix.lower() not in AUDIO_EXT | MIDI_EXT:
            result = {"error": "file_type", "file": Path(path).name}
        else:
            self._window.evaluate_js("window.songDropping && window.songDropping()")
            result = self.load(path)
        payload = json.dumps(result)
        self._window.evaluate_js(f"window.songDropped && window.songDropped({payload})")

    def reanalyze(self, opts):
        """Достаём мелодию из аудио заново и запоминаем настройки для этой песни.

        opts — любые поля audio_notes.Options;
        {"nudge": 1} — «нот слишком мало», {"nudge": -1} — «много лишних нот»;
        {"reset": True} — забыть свои настройки, пусть программа подберёт сама.
        """
        if not self._audio:
            return {"error": "audio_not_open"}
        if opts.get("reset"):
            result = self._analyze(None)
            if "error" not in result:
                config.save_song_opts(self._song_key, None)
            return result
        try:
            o = audio_notes.Options.from_dict({**self._audio_opts, **opts})
            if opts.get("nudge"):
                o = audio_notes.nudge(o, int(opts["nudge"]))
        except (TypeError, ValueError):
            return {"error": "audio_opts"}
        result = self._analyze(o)
        if "error" not in result:
            config.save_song_opts(self._song_key, self._audio_opts)
        return result

    def _analyze(self, o):
        """Разбор открытого аудио; o=None — настройки подбирает программа.
        При ошибке ничего не меняем: открытая песня остаётся прежней."""
        notes = sorted({k.midi for k in self._inst.keys})  # что умеет сямисэн по строю
        try:
            auto = o is None
            if auto:
                o = audio_notes.auto_options(self._audio, notes)
            song = audio_notes.transcribe(self._audio, o, notes if o.game else None)
        except audio_notes.AudioError as e:
            return {"error": e.code}
        except (OSError, ValueError, miniaudio.DecodeError) as e:  # битый файл, кодек
            return {"error": "audio_decode", "detail": str(e)}
        self._song, self._track, self._whole = song, 0, None
        self._audio_opts, self._auto = asdict(o), auto
        return self.song_info()

    def audio_data(self):
        """Оригинал песни для сравнения на слух: WAV 22 кГц моно в base64.
        WAV, а не mp3: его WebAudio в Qt WebEngine декодирует всегда."""
        if not self._audio:
            return None
        try:
            pcm = audio_notes.decode(self._audio)
        except (OSError, miniaudio.DecodeError):
            return None
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(audio_notes.SR)
            w.writeframes((np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes())
        return {"b64": base64.b64encode(buf.getvalue()).decode()}

    def demo(self):
        self._audio = self._path = None
        self._song, self._whole = demo_song(), None
        self._track = self._default_track()
        self._use_edits("demo-jingle")
        return self.song_info()

    def song_info(self):
        return {
            "name": self._song.name,
            "tracks": [
                {
                    "name": t.name,
                    "number": t.number,
                    "channel": t.channel,
                    "notes": len(t.notes),
                }
                for t in self._song.tracks
            ],
            "track": self._track,
            "whole": len(self._song.tracks) > 1,
            "simple": self._simple,
            "audio": bool(self._audio),
            "opts": self._audio_opts,
            "auto": self._auto,
            "bpm": self._song.bpm,
            "edits": len(self._edits),
        }

    def _groups(self, chords, edited=True):
        """Ноты песни по моментам — без тех, что ты убрал (edited=False — все)."""
        track = self._source()
        edits = self._edits if edited else []
        pitches = {e["p"] for e in edits if "p" in e}
        moments = [e["t"] for e in edits if "t" in e]
        if pitches:
            track = replace(track, notes=[n for n in track.notes if n.midi not in pitches])

        def keep(groups):  # 30 мс: у песни из аудио ноты после нового разбора чуть сдвигаются
            return [g for g in groups if all(abs(g.time - t) > 0.03 for t in moments)]

        groups = keep(group_notes(track, self._song.ppq, melody_only=not chords))
        # Убранное до упрощения — не вернётся, убранное после — тоже (оно уже на доле).
        return keep(simplify(groups, self._simple, self._song)) if self._simple else groups

    # ---------- убрать ненужные ноты ----------
    def edit(self, op):
        """{"cut": i} — убрать событие i листика (ноту или аккорд);
        {"cut_pitch": [i, j]} — убрать по всей песне ноты такой же высоты, как клавиша j события i;
        {"undo": True} — вернуть последнее убранное; {"reset": True} — вернуть всё."""
        if op.get("reset"):
            self._edits = []
        elif op.get("undo"):
            self._edits = self._edits[:-1]
        else:
            try:
                if "cut" in op:
                    item = {"t": round(self._events[int(op["cut"])].time, 4)}
                else:
                    i, j = (int(x) for x in op["cut_pitch"])
                    e = self._events[i]
                    played = e.wanted if j == 0 else e.keys[j].midi  # заменённую берём по задуманной
                    item = {"p": played - self._transpose}
            except (KeyError, IndexError, TypeError, ValueError):
                return {"error": "edit_bad"}
            if item not in self._edits:
                self._edits.append(item)
        if self._edits_key:
            config.save_song_edits(self._edits_key, self._edits)
        return {"edits": len(self._edits)}

    def auto(self, opts):
        self._take_view(opts)
        if self._audio and self._audio_opts.get("game"):
            return 0  # запись из игры: уже на высоте сямисэна, сдвигать нельзя
        if self._song.ready:
            return 0  # сохранён здесь же: ноты уже такие, как были в листике
        return auto_transpose(
            self._groups(opts.get("chords")), self._inst, bool(opts.get("shift", True))
        )

    def arrange(self, opts):
        self._take_view(opts)
        chords, allow_shift = bool(opts.get("chords")), bool(opts.get("shift", True))
        transpose = max(-48, min(48, int(opts.get("transpose", 0))))
        self._transpose = transpose
        self._events = arrange(
            self._groups(chords), self._inst, transpose, allow_shift, chords
        )
        index_of = {id(e): i for i, e in enumerate(self._events)}
        bars = [
            {"num": b + 1, "events": [index_of[id(e)] for e in evs]}
            for b, evs in split_bars(self._events, self._song)
        ]
        events = [
            {
                "time": e.time,
                "dur": e.duration,
                "sub": e.substituted,
                "want": e.wanted,
                "keys": [
                    {
                        "fret": k.fret,
                        "pluck": k.pluck,
                        "string": k.string,
                        "shift": k.shift,
                        "midi": k.midi,
                    }
                    for k in e.keys
                ],
            }
            for e in self._events
        ]
        return {
            "name": self._song.name,
            "track": self._track,
            "transpose": transpose,
            "total": len(events),
            "subs": sum(e.substituted for e in self._events),
            "removed": len(self._groups(chords, edited=False)) - len(events)
            if self._edits
            else 0,
            "shifts": sum(e.keys[0].shift for e in self._events),
            "bars": bars,
            "events": events,
        }

    # ---------- строй ----------
    def tuning(self):
        return {
            "strings": [{"pluck": p, "frets": f} for p, f in self._inst.strings],
            "defaultKeys": config.default_keys(),
            "notes": [[note_name(m) for m in row] for row in self._inst.tuning],
            "midi": self._inst.tuning,
        }

    def set_tuning(self, rows):
        parsed = [[parse_note(x) for x in row] for row in rows]
        if any(v is None for row in parsed for v in row):
            return {"error": "tuning_bad"}
        config.save_tuning(parsed)
        self._inst = Instrument(parsed, self._inst.strings)
        return self.tuning()

    def reset_tuning(self):
        self._inst = Instrument(config.reset_tuning(), self._inst.strings)
        return self.tuning()

    def set_keys(self, rows):
        """Своя раскладка клавиш: [[щипок, позиция1, …, позиция5], …] на каждую струну."""
        error = config.check_keys(rows)
        if error:
            return {"error": error}
        config.save_keys(rows)
        self._inst = Instrument(self._inst.tuning, config.load_keys())
        return self.tuning()

    def reset_keys(self):
        self._inst = Instrument(self._inst.tuning, config.reset_keys())
        return self.tuning()

    # ---------- язык ----------
    def language(self):
        return config.load_language()

    def set_language(self, lang):
        config.save_language(lang)

    # ---------- записи звука ----------
    def sample_slots(self):
        return {"dir": str(samples.SAMPLES_DIR), "slots": samples.slots(self._inst)}

    def sample_data(self):
        return samples.all_samples(self._inst)

    def record(self, slot_id, delay=3.0):
        midi = next(
            (s["midi"] for s in samples.slots(self._inst) if s["id"] == slot_id), None
        )
        return samples.record(slot_id, float(delay), midi)

    def delete_sample(self, slot_id):
        samples.delete(slot_id)
        return self.sample_slots()

    def open_samples_folder(self):
        samples.open_folder()

    # ---------- рекорды ----------
    def best(self, key):
        return scores.best(key)

    def submit_score(self, key, result):
        return scores.submit(key, result)

    # ---------- окно ----------
    def minimize(self):
        self._window.minimize()

    def toggle_maximize(self, maximized):
        if maximized:
            self._window.restore()
        else:
            self._window.maximize()

    def set_on_top(self, value):
        if WINDOWS:
            # В pywebview на Windows on_top меняется не из того потока и роняет программу.
            # Делаем сами через WinAPI: SetWindowPos можно звать из любого потока.
            _win_topmost(self._window.title, bool(value))
        else:
            self._window.on_top = bool(value)

    # ---------- тюнер ----------
    def tuner_start(self, auto=False):
        """Слушаем колонки. auto=True — автонастройка: клетки строя по порядку."""
        targets = expected = None
        if auto:
            targets = [
                f"{fret}+{pluck}" if fret else pluck
                for pluck, frets in self._inst.strings
                for fret in frets
            ]
            # Октаву сверяем со стандартным строем игры, а не с сохранённым:
            # сохранённый мог сам оказаться ошибочным.
            expected = [m for row in DEFAULT_TUNING for m in row]
        return self._tuner.start(targets, expected=expected)

    def tuner_state(self):
        return self._tuner.state()

    def tuner_skip(self, step=1):
        return self._tuner.skip(int(step))

    def tuner_stop(self):
        self._tuner.stop()
        return self._tuner.state()

    # ---------- обновления ----------
    def app_version(self):
        return __version__

    def update_check(self):
        return self._updater.check()

    def update_download(self):
        return self._updater.start_download()

    def update_state(self):
        return self._updater.state()

    def update_apply(self):
        """Запускаем замену файлов и закрываем окно — скрипт дождётся и откроет новую версию."""
        res = self._updater.apply()
        if res.get("ok"):
            self.close()
        return res

    def update_open(self):
        info = self._updater.info or {}
        updater.open_page(info.get("page") or f"https://github.com/{updater.GITHUB_REPO}/releases")

    def update_git(self):
        return updater.git_pull(config.bundle_dir())

    def close(self):
        self._tuner.stop()
        self._window.destroy()


WINDOWS = sys.platform == "win32"


def _win_topmost(title, value):
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [ctypes.c_uint]
    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        return False
    after = wintypes.HWND(-1 if value else -2)  # HWND_TOPMOST / HWND_NOTOPMOST
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
    return bool(user32.SetWindowPos(hwnd, after, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE))


def _hide_own_titlebar(window):
    # На Windows окно с обычной системной рамкой: она даёт прилипание к краям (Win+стрелки,
    # перетаскивание к краю) и изменение размера. Свою полоску с кнопками тогда прячем.
    # Сетка .app рассчитана на 6 рядов, первый (32px) — под эту полоску. Убираем и полоску,
    # и её ряд, иначе всё съедет на ряд вверх.
    window.evaluate_js(
        "(() => { const t = document.querySelector('.tbar'), a = document.querySelector('.app');"
        " if (!t || !a) return; t.remove();"
        " a.style.gridTemplateRows = 'auto auto minmax(0,1fr) auto 26px'; })()"
    )


def _fit_to_screen(width, height):
    """Windows: не открывать окно больше рабочей области экрана.

    При масштабе экрана 125–150% окно 1220×820 «логических» пикселей бывает выше
    экрана, и низ интерфейса (гриф, строка состояния) уезжает за его край.
    """
    if not WINDOWS:
        return width, height
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        area = wintypes.RECT()
        user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)  # SPI_GETWORKAREA, без панели задач
        try:
            scale = user32.GetDpiForSystem() / 96  # 1.25 при 125% и т.д.
        except AttributeError:
            scale = 1
        free_w = (area.right - area.left) / scale
        free_h = (area.bottom - area.top) / scale
        return int(min(width, free_w * 0.95)), int(min(height, free_h * 0.92))
    except Exception:
        return width, height


def _unblock_downloaded_files():
    """Снять с файлов программы метку «скачано из интернета» (Mark of the Web).

    Windows вешает её на всё, что распаковано из скачанного zip, а .NET отказывается
    грузить такие DLL — и окно не открывается: «Failed to resolve
    Python.Runtime.Loader.Initialize». Метка хранится в скрытом потоке файла
    «имя:Zone.Identifier» (только на дисках NTFS); удаляем его у своих DLL/PYD/EXE.
    Делать это нужно до webview.start(): там pywebview и подгружает .NET.
    """
    if not (WINDOWS and updater.is_frozen()):
        return
    base = Path(sys.argv[0]).resolve().parent
    for path in base.rglob("*"):
        if path.suffix.lower() in (".dll", ".pyd", ".exe"):
            try:
                os.remove(f"{path}:Zone.Identifier")
            except OSError:
                pass  # метки нет — и хорошо


def run():
    _unblock_downloaded_files()
    ensure_start_menu()  # Windows: сам появляется в меню «Пуск» после первого запуска
    # Звук в окне без ожидания клика: иначе Chromium глушит WebAudio до первого «жеста».
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (
        flags + " --autoplay-policy=no-user-gesture-required"
    ).strip()
    api = Api()
    win_w, win_h = _fit_to_screen(1220, 820)
    # Экран меньше окна (часто при масштабе 125–150%): сразу открываем развёрнутым.
    # Интерфейс подстраивается под ширину, а pywebview на Windows с масштабом иногда
    # раздувает окно сильнее, чем мы попросили, — развёрнутое окно всегда ровно по экрану.
    start_maximized = WINDOWS and (win_w < 1220 or win_h < 820)
    window = webview.create_window(
        "ShamiYuki",
        url=str(ui_path()),
        js_api=api,
        width=win_w,
        height=win_h,
        min_size=(min(860, win_w), min(620, win_h)),
        maximized=start_maximized,
        # Linux: своя рамка в стиле приложения. Windows: системная — у безрамочного окна
        # WinForms нет ни прилипания к краям, ни изменения размера мышкой.
        frameless=not WINDOWS,
        easy_drag=False,
        background_color="#f3eee3",
    )
    api._window = window
    window.events.loaded += api._bind_drop
    if WINDOWS:
        window.events.loaded += lambda: _hide_own_titlebar(window)
    # Linux — Qt WebEngine; Windows — встроенный в систему Edge WebView2 (лёгкий, без Qt).
    icon = ui_path().parent / "icon.png"
    if sys.platform.startswith("linux"):
        # На Wayland панель задач ищет значок по «имени приложения» — пусть оно совпадает
        # с файлом ярлыка shamiyuki.desktop, иначе вместо штампа будет значок Python.
        try:
            from PyQt6.QtGui import QGuiApplication

            QGuiApplication.setDesktopFileName("shamiyuki")
        except ImportError:
            pass
    webview.start(
        gui="qt" if sys.platform.startswith("linux") else None,
        icon=str(icon) if icon.exists() and not WINDOWS else None,
    )
