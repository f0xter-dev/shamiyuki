# ShamiYuki

<img width="1920" height="1080" alt="image" src="https://github.com/user-attachments/assets/9016618f-176a-462d-bf82-1b66e4102a7b" />

[Русский](README.ru.md)

A shamisen trainer for the Roblox game Akayuki (Windows and Linux). Load a MIDI or MP3 file and the app lays the melody out on the game's keys.
You can play it right inside the app, with the same keys and with sound recorded from the game itself. A quick tutorial:

https://github.com/user-attachments/assets/66e889a2-4eb0-498c-9ca0-4d44e38c0adc

## Install on Windows 10 / 11

1. Open the [Releases](../../releases/latest) page and download **`ShamiYuki-windows.zip`**.
2. Right-click the zip → **Extract All**. Put the folder anywhere, for example in Documents.
3. Open the folder and run **`ShamiYuki.exe`**.
4. If Windows says "Windows protected your PC", click **More info → Run anyway**. The app isn't signed with a paid certificate, and all of its code is right here.

If the window opens but stays blank, install Microsoft's free [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) (Windows 11 already has it).
Updates arrive by themselves: when a new version is out, the app offers **Update** when it starts.

## Install on Linux

**Ready-made build:** download **`ShamiYuki-linux.tar.gz`** from the [Releases](../../releases/latest) page, then:

```bash
tar xf ShamiYuki-linux.tar.gz
./shamiyuki/shamiyuki
```

**From source** (with a menu entry):

```bash
git clone https://github.com/f0xter-dev/shamiyuki.git && cd shamiyuki
./install.sh
```

This creates `.venv`, installs the dependencies (Qt WebEngine is about 300 MB, so the first time takes a couple of minutes)
and adds a "ShamiYuki" entry to the menu. To run it from a terminal: `shamiyuki`.
A standalone PyInstaller build (~600 MB): `./build.sh`. For development: `.venv/bin/python main.py`.

## Tabs

- **稽古 Practice**: **Learn** waits until you play the highlighted note; **Timed** slides the notes towards the red line,
  like a rhythm game (perfect / good / miss, combo, accuracy). At the end you get a seal grade 優 良 可 未 and a record for the song.
- **譜 Sheet**: the layout by bars, transpose, track, chord mode, and **Listen** with the recorded sounds.
- **自由 Free play**: just play; the app shows the notes and what you played.
- **音 Sounds**: recordings of the notes from the game (see below).
- **設 Settings**: always on top, volume, strict Shift, language (RU / EN), the instrument's tuning.

Keys work as in the game: frets `QWERT` / `ASDFG` / `ZXCVN`, strings `U I O`, `Shift` for one octave up. If the game changes its keys, reassign them in Settings. Don't know which notes the frets play? Settings → **Tune from the game**: play each key once in Roblox and the built-in tuner fills in the tuning by itself.
Space starts and stops, Esc stops, Ctrl+O opens a file.

## Easier to play

The Sheet tab has a **Difficulty** switch: **As original**, **Simpler** (no fast ornaments,
at most one note per half beat) and **Very simple** (roughly one note per beat, the backbone of the melody). It works for MIDI and audio,
and **Save as MIDI** saves the simplified version.

In a MIDI file with several tracks, **Melody from the whole song** is selected by default. In big files different instruments
take turns carrying the melody, so in every bar the app picks the track that is playing the melody right now
(the higher one, one note at a time) and fits the pieces together by octave. You can pick a specific track in the same list.
The track and the difficulty are remembered for each song.

## Extra notes

In the Sheet tab, right-click a note: **Remove this note** or **Remove every "…" in the song**.
The second one is handy when the app picked up a wrong pitch. Ctrl+Z brings back the last removed note, and the same menu
has **Bring back all removed**. Your edits are remembered for each song (MIDI and audio) and go into
**Save as MIDI**.

## My songs

The **My songs** button at the top lists the recently opened files (MIDI and audio) and a demo. On start the app
opens the last song by itself. You can also open a file just by dragging it into the window.

## MP3 → notes

You can open MP3, WAV, FLAC or OGG. The app pulls out the melody by itself, with no neural networks, just plain signal
processing (`shamiyuki/audio_notes.py`, details in the comment at the top of the file):

1. the sound's spectrum, in slices of about 0.2 s;
2. for each note, the sum of the energy on its overtones (f, 2f, 3f…): a note that is actually playing scores high;
3. the Viterbi algorithm picks a smooth path through the notes, without jitter;
4. equal frames are glued into notes, and repeated notes are split at their attacks.

It works best on songs where the melody is louder than everything else: vocals, a solo instrument.

The app picks the analysis settings for each song by itself. For example, it recognises a recording of the Akayuki shamisen
(almost all notes fit the tuning) and then takes only notes from the tuning, without shifting the pitch. If it sounds wrong,
the Sheet tab has the buttons **Too few notes** and **Too many extra notes**, and **Compare with the song** plays
the original next to the shamisen. Each song remembers its settings (by the file's content, so renaming
doesn't matter); **Back to auto** under **Fine tuning** forgets them.

When it sounds right, press **Save as MIDI**: the notes are saved exactly as they are in the sheet now.
Such a file opens right away, without analysis, always the same and without a pitch shift. You can share it,
and any music notation editor can open it too.

## Sound: recordings from the game

In the Sounds tab, press **Record** next to a note → switch to Roblox within 3 seconds → play that note and wait.
The app records what plays in your speakers (`parecord` or `pw-record`), trims the silence and saves it
to `~/.config/shamiyuki/samples/`. One recording is enough: the other notes are pitch-shifted from it,
but the more you record, the more natural it sounds.

You can also put your own WAV files (16-bit) into that folder: `Q.wav`, `shift_Q.wav`, `U.wav` by key, or `C#5.wav` by note.

## If something goes wrong

- **The window can't be dragged by its title** (Wayland): `QT_QPA_PLATFORM=xcb shamiyuki`
  (if it complains about xcb-cursor: `sudo pacman -S xcb-util-cursor`).
- **"It recorded silence"**: the game's sound has to go to the default speakers; check that Sober isn't muted.

## How the code is organised

```
main.py                  entry point
shamiyuki/
  webapp.py              the pywebview window and the Api class, whose methods are called from JavaScript
  ui/index.html          the interface: layout, styles, keyboard play, WebAudio, the trainer
  samples.py             note recordings: recording from the game, trimming silence, the file list
  scores.py              practice records
  instrument.py          tuning, keys, finding the key for a note
  midi_loader.py         reading and writing MIDI with mido
  audio_notes.py         MP3/WAV → melody notes (numpy only)
  arranger.py            grouping notes, choosing the transpose, laying out keys and bars
  simplify.py            the melody from all tracks, "Simpler" / "Very simple"
  config.py              tuning, language, per-song settings, "My songs"
```

All the sound lives in the interface (WebAudio), so a key press sounds without delay. A note that has no recording
is played from the nearest recording at a different playback speed: +1 semitone = ×2^(1/12).

## Building for Windows

It is built on a computer with Windows 10/11:

1. Install Python 3.12 from python.org (64-bit, tick "Add python.exe to PATH").
2. Copy the app's folder to Windows (without `.venv`).
3. Run `build_windows.bat`. The first build takes 10–20 minutes.
4. Send testers `dist\ShamiYuki-windows.zip`: they unzip it and run `ShamiYuki.exe`.

The Python code is compiled to machine code by Nuitka, so the build contains no source code. The interface page
(`shamiyuki/ui/index.html`) is inside as it is. On Windows the window runs on the Edge WebView2 built into the system,
and the game's sound is recorded through WASAPI loopback. The sounds from `shamiyuki/default_samples` are copied for the tester on first start.

## Updates

On start the app checks GitHub for a new version (you can turn this off in Settings). If there is one, an **Update** card appears: the built app downloads the new version by itself, replaces its files and restarts. Your recordings, tuning and records are kept in the settings folder and won't be lost. When running from source, the app offers `git pull` or the release page instead.

### Releasing an update (for the author)

1. Bump `__version__` in `shamiyuki/__init__.py` (for example `1.0.0` → `1.1.0`). Once, also set `GITHUB_REPO = "your-name/shamiyuki"` there.
2. Build the archives: on Windows `build_windows.bat` → `dist\ShamiYuki-windows.zip`, on Linux `./build.sh` → `dist/ShamiYuki-linux.tar.gz`.
3. Put both into `dist/` and run `./release.sh "What's new"` (needs GitHub CLI and `gh auth login`). Or create the release `v1.1.0` on the GitHub website and attach these two files with exactly these names.
