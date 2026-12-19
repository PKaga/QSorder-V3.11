"""Find qsorder recordings on disk and read their metadata from the file names."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

QSO = "QSO"
HOTKEY = "Hotkey"
CONTINUOUS = "Continuous"
OTHER = "Other"

_TAIL = r"_(?P<date>\d{8})_(?P<time>\d{6})Z_(?P<band>[^_]+?)MHz(?:_\d+)?"
_QSO = re.compile(
    r"^(?P<call>.+?)_de_(?P<mycall>[^_]+)_(?P<contest>.+)_(?P<mode>[^_]+)" + _TAIL + "$")
_HOTKEY = re.compile(r"^HOTKEY_AUDIO_RF" + _TAIL + "$")
_CONTINUOUS = re.compile(r"^CONTEST_AUDIO_(?P<date>\d{8})_(?P<time>\d{4})Z(?:_\d+)?$")


@dataclass(frozen=True)
class Recording:
    path: Path
    kind: str
    time: datetime  # UTC
    size: int
    call: str = ""
    mycall: str = ""
    contest: str = ""
    mode: str = ""
    band: str = ""

    @property
    def search_text(self) -> str:
        return " ".join((self.call, self.mycall, self.contest, self.mode, self.band,
                         f"{self.time:%Y-%m-%d %H:%M}", self.path.name)).lower()


def parse_recording(path: Path, size: int = 0, mtime: float = 0.0) -> Recording:
    """Build a Recording from a file name. '/' in call signs was saved as '-'."""
    stem = path.stem
    try:
        if match := _HOTKEY.match(stem):
            return Recording(path, HOTKEY, _time(match, "%Y%m%d%H%M%S"), size)
        if match := _CONTINUOUS.match(stem):
            return Recording(path, CONTINUOUS, _time(match, "%Y%m%d%H%M"), size)
        if match := _QSO.match(stem):
            return Recording(
                path, QSO, _time(match, "%Y%m%d%H%M%S"), size,
                call=match["call"].replace("-", "/"),
                mycall=match["mycall"].replace("-", "/"),
                contest=match["contest"], mode=match["mode"], band=match["band"])
    except ValueError:  # impossible date in the file name
        pass
    changed = datetime.fromtimestamp(mtime, timezone.utc).replace(tzinfo=None, microsecond=0)
    return Recording(path, OTHER, changed, size)


def _time(match: re.Match, fmt: str) -> datetime:
    return datetime.strptime(match["date"] + match["time"], fmt)


def scan(root: str | os.PathLike) -> list[Recording]:
    """All mp3 and wav files below root. A WAV with an mp3 twin is skipped."""
    found: list[Recording] = []
    for folder, _, files in os.walk(root):
        mp3_stems = {Path(f).stem for f in files if f.lower().endswith(".mp3")}
        for name in files:
            path = Path(folder) / name
            suffix = path.suffix.lower()
            if suffix not in (".mp3", ".wav") or (suffix == ".wav" and path.stem in mp3_stems):
                continue
            try:
                info = path.stat()
            except OSError:
                continue
            found.append(parse_recording(path, info.st_size, info.st_mtime))
    return found
