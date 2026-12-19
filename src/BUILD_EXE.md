# Building QSOrder as an exe (Windows)

The result is the single file `dist\QSOrder.exe`, which runs without an installed
Python. It must be built **on Windows**: PyInstaller only produces programs for the
system it runs on.

## 1. Prerequisites (once)

1. **Python 3.12 or 3.11**, 64 bit. An existing Python 3.12.5 is fine.
2. Check in a command prompt: `py -3.12 --version` or `python --version`.
   `build_exe.bat` finds either.
3. Put **lame.exe** into the project folder (next to `build_exe.bat`), together with
   `lame_enc.dll` if your lame package contains it.
4. Internet access for the first build.

## 2. Build

Unpack the ZIP into a normal folder (e.g. `C:\Projects\qsorder311`) and double-click
`build_exe.bat`. The first run takes a few minutes. At the end the script lists the
audio inputs and reports **Done**.

### By hand

    cd C:\Projects\qsorder311
    py -3.12 -m venv .venv-build      (without the launcher: python -m venv .venv-build)
    .venv-build\Scripts\activate
    pip install -r requirements-build.txt
    pyinstaller --noconfirm --clean qsorder.spec

## 3. Result

One file: `dist\QSOrder.exe` (about 60 MB). `lame.exe` is packed into it if it was in
the project folder during the build. The file can be copied on its own. The recorder is
inside as well: at *Start recording* the exe starts itself with `--recorder`.

Drawbacks of a single file: starting takes a few seconds longer (it unpacks into
`%TEMP%`), and virus scanners report it falsely more often.

## 4. On the station computer

1. Copy `QSOrder.exe`, e.g. to `C:\QSOrder`. A `lame.exe` next to it takes precedence
   over the built-in one.
2. Shortcut: right-click `QSOrder.exe` -> *Send to -> Desktop*.
3. If the Windows firewall asks about QSOrder, allow access on your own network
   (needed when the logger runs on another computer).
4. Check:
   - Choose the input, click *Start recording*; the status turns green.
   - *Send test QSO*; after the post-roll time `WAV:` appears in the log.
   - Play it in the dashboard: is there sound?
   - Log a QSO in N1MM and check it the same way.
   - Test the hotkey Ctrl+Alt+O.

## 5. After code changes

Close the program and run `build_exe.bat` again.

## Troubleshooting

| Problem | Solution |
|---|---|
| Python is not found | `python --version` must report 3.12 or 3.11; otherwise choose "Add python.exe to PATH" in the installer or install the `py` launcher too |
| `Access denied` while building | End QSOrder.exe in the Task Manager |
| Antivirus reports or deletes the exe | False alarms happen with PyInstaller programs. Check your own build and add an exception deliberately |
| Windows SmartScreen warns (after a download) | The exe is not signed: *More info -> Run anyway*, only for your own build |
| Device list is empty | Run `QSOrder.exe --recorder -q` in a command prompt and read the message |
| The GUI does not start | Set `console=True` in `qsorder.spec`, rebuild, and start it from a command prompt |
| No playback | Test the MP3 with another player. If it plays there, note the message in the player area |
| MP3 missing, only WAV | Put `lame.exe` next to `QSOrder.exe` (or rebuild), restart the recorder |

## License when passing it on

QSOrder is under GPL-3.0 (the free PyQt5 variant as well). Whoever passes the exe on
must also supply or offer the source code, most simply as a ZIP of this project folder.
`lame.exe` has its own license terms.
