# QSOrder 3.0 – Python 3.11/3.12 port with a PyQt5 interface

Contest QSO recorder for N1MM Logger+ / TR4W. Based on
[k3it/qsorder](https://github.com/k3it/qsorder) v2.15 by Vasiliy Gokoyev, K3IT.
License: GPL-3.0 (see `LICENSE`).

## Install (Windows)

1. Install Python 3.12 or 3.11.
2. Put `lame.exe` into this folder. Without lame, WAV files are saved and
   continuous recording is not possible.
3. Double-click `start_gui.bat`. On the first run it creates `.venv` and installs
   the packages (internet required).

## Install (Linux)

    sudo apt install lame libportaudio2 libpulse-mainloop-glib0 \
         gstreamer1.0-plugins-good gstreamer1.0-plugins-ugly gstreamer1.0-libav
    python3 -m venv .venv        # Python 3.12 or 3.11
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python qsorder_gui.py

## Standalone exe

See [BUILD_EXE.md](BUILD_EXE.md) (short version: run `build_exe.bat`; the
result is the single file `dist\QSOrder.exe`).

## Set up N1MM

*Config -> Configure Ports ... -> Broadcast Data*: enable **Contact**, target
`127.0.0.1:12060`. To play recordings from N1MM's log window, use
`Documents\N1MM Logger+\QsoRecording` as the recording folder.

## Using the program

The window consists of the dashboard in the middle and three dock widgets. Drag
them by their title bars, tab them together, float them or close them; use the
**View** menu to bring one back or to reset the layout. The layout is remembered.

- **QSOrder:** UDP port, station number, output folder, lame path, hotkey, debug log.
- **Radio:** audio input device, sample rate, buffer length, post-roll, radio number,
  SO2R and continuous recording.
- **Recorder:** *Start recording* launches `qsorder.py` as a separate process and shows
  the command line passed to it plus the live log. *Send test QSO* checks the chain
  without a logger (it creates a real file in the folder `TEST_<year>`).
  *Save buffer now* is the same as the hotkey. The settings docks are locked while the
  recorder runs.
- **Dashboard:** search (several terms are AND-ed), filters for contest, band, mode,
  type and period, sorting by column header. Double-click or Enter plays, Space pauses.
  Call signs containing `/` are searched as you write them (`EA8/OH4KA`); the file name
  stores `/` as `-`, and all details come from the file name.

Number fields: type a value or use the mouse wheel.

## CW decoder

The **CW Decoder** dock decodes Morse code (pure Python, no extra packages).

- **Source: Dashboard file** - when you play a recording in the dashboard, it is decoded
  (mp3 files are converted with lame first). With *Follow playback* the text appears in
  step with what you hear, the rest is shown dimmed; switch it off to see everything.
  *Decode selected file* decodes the highlighted row without playing it. Tone and speed
  are measured over the whole file first, so the first characters are decoded too.
- **Source: Sound card** - decodes a live input. Tone and speed adapt continuously.
  Some sound cards cannot be opened by two programs at once; if the recorder uses the
  same input, use a second input or decode recorded files instead.
- **Channel** selects Mix, Left or Right (SO2R recordings: left = radio 1, right = radio 2).
- **Auto tone** finds the CW pitch (300-1500 Hz); untick it to fix the pitch.

The decoder works best on clean, machine-sent or well-sent CW. Heavy noise, QRM,
fading and hand-sent irregular timing cause errors; unknown patterns appear as `*`.
Files longer than 5 minutes are decoded like live audio.

## Themes

The **Theme** menu offers three built-in themes: *Dark*, *Light* and *Colorblind*
(based on the Okabe-Ito palette: blue/orange/yellow, no red/green distinction;
the recorder status is always shown as text as well). The choice is remembered.

- **Edit theme ...** opens an editor with a colour picker for every colour and live
  preview. Buttons load/save XML or reset to a built-in theme.
- **Save theme as XML ...** writes the current theme to a file;
  **Load theme from XML ...** reads one. `themes/example-amber.xml` is a complete
  example with a comment for each colour.
- Colours missing from a file are taken from the theme named in its `base` attribute
  (`Dark`, `Light` or `Colorblind`), so a theme file may list only the colours it
  changes. Colours are written as `#RRGGBB`. Hover, pressed and disabled colours are
  derived automatically.

Minimal theme file:

    <qsorder-theme version="1" name="Pink accent" base="Dark">
      <color name="accent" value="#ff00aa"/>
    </qsorder-theme>

## Command line

`qsorder.py` still works without the GUI, with the same options as before:

| Option | Meaning | Default |
|---|---|---|
| `-d` | Seconds to keep recording after the log entry | 20 |
| `-i` | Input device index (`-q` lists them) | default device |
| `-k` | Hotkey Ctrl+Alt+key | O |
| `-l` | Buffer length in seconds | 45 |
| `-C` | Continuous recording | off |
| `-P` | UDP port | 12060 |
| `-p` | Recording folder | current folder |
| `-q` | List input devices | |
| `-S` | SO2R: radio 1 left, radio 2 right | off |
| `-s` | Only this station number | all |
| `-r` | Only this radio number | all |
| `-R` | Sample rate | 11025 |
| `-D` | Debug log | off |
| `--lame` | Path of the encoder (new) | auto-detect |

The global hotkey needs the `keyboard` package (Linux: root only).

## Tests

    pip install pytest
    python -m pytest tests

The tests use a simulated sound card; the MP3 tests need `lame`.

## Info

The **Info** menu shows credits and the upload reminder for https://qsorder.hamradiomap.com.
