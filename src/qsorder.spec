# PyInstaller build description:  pyinstaller --noconfirm --clean qsorder.spec
# Result: ONE file, dist/QSOrder(.exe). It is the GUI and, when started with
# --recorder, the console-less recorder. lame(.exe) in this folder is packed in.
import os
import sys

name = "lame.exe" if sys.platform == "win32" else "lame"
extra = [(name, ".")] if os.path.isfile(name) else []

a = Analysis(["qsorder_gui.py"], pathex=[SPECPATH], datas=[("qsorder.ico", ".")],
             binaries=extra, hiddenimports=["qsorder", "recordings", "dashboard", "theme", "theme_dialog",
                                  "cwdecoder", "cw_dock"],
             excludes=["tkinter"])
if sys.platform.startswith("linux"):
    # playback needs the system GStreamer, which matches the installed plugins
    a.binaries = [b for b in a.binaries if not b[0].startswith("libgst")]

EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, [], name="QSOrder",
    console=False, icon="qsorder.ico", upx=False)
