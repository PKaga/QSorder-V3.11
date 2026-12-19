# Changes compared with qsorder 2.15

## Fixed
- Recordings were empty: `dump_audio` did not write the audio data into the WAV file
  (the `w.write(__data)` line has been missing since commit 11d6364).
- The PortAudio buffer is now copied (`bytes(in_data)`); before, only a reference to a
  reused buffer was stored.
- Continuous recording: `time.clock()` no longer exists since Python 3.8.
- Hourly files are closed properly instead of killing lame.
- `-s 0`, `-r 0` and `-i 0` were ignored.
- UDP receive buffer enlarged from 2048 to 65535 bytes.
- An unavailable UDP port now gives an error message and exits.
- A missing ReplayGain line is no longer treated as a conversion failure.

## Changed behaviour
- On exit, QSOs that are still waiting for their post-roll are saved immediately.
- Existing files are never overwritten (suffix `_2`, `_3`, ...).
- Characters that are invalid in file names are replaced by `-`.
- UDP packets containing a DTD are discarded.
- The folder given with `-p` is created if necessary.

## New
- Runs with Python 3.11 and 3.12.
- PyQt5 interface with a dashboard (search, filters, playback) and dock widgets
  (QSOrder, Radio, Recorder); English user interface.
- CW decoder dock: decodes the file chosen in the dashboard (in step with playback) or a
  live sound card input.
- Selectable colour themes (Dark, Light, Colorblind), theme editor and XML theme files
  (`themes/example-amber.xml`).
- Option `--lame`.
- Build as a single Windows exe with PyInstaller (`qsorder.spec`, `build_exe.bat`).
- No more dependency on `bs4` and `chardet` (they were not used).

## Info menu

A new **Info** entry in the menu bar opens a box with credits to Vasiliy K3IT, a reminder to upload contest recordings to https://qsorder.hamradiomap.com, and contact details. The large application icon is shown faintly as its background.

## CW decoder: better with QSB (fading)

The key detector now follows the signal level within about a third of a second (fast peak tracker) instead of only a slow, global peak, and measures the noise spread to keep pauses free of stray characters. On a synthetic fading benchmark (24 cases, fade periods 1.5-12 s, depth 60-95 percent) the errors dropped by about half. Very deep fast fades (over 85 percent at periods of 3 s or less) are still difficult. 7 new tests.
