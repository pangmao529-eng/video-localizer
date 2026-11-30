"""Runtime discovery and non-overwriting publication for local media work."""
import os
from pathlib import Path
import re
import shutil

from .config import app_dir


def running_revision():
    for directory in Path(__file__).resolve().parents:
        if directory.parent.name == "versions" and re.fullmatch(r"[0-9a-f]{32}", directory.name):
            return directory.name
    return None


def runtime_paths():
    root = app_dir()
    roots = [root]
    # A running process uses its own payload, even after an update.
    revision = running_revision()
    active = root / "active.txt"
    if revision is None and active.is_file():
        candidate = active.read_text(encoding="ascii").strip()
        if re.fullmatch(r"[0-9a-f]{32}", candidate):
            revision = candidate
    if revision:
        roots.insert(0, root / "versions" / revision)

    def binary(name):
        override = os.environ.get("VIDEO_LOCALIZER_" + name.upper())
        if override:
            return Path(override)
        for base in roots:
            for directory in ("bin", "tools"):
                candidate = base / directory / (name + ".exe")
                if candidate.is_file():
                    return candidate
        found = shutil.which(name)
        return Path(found) if found else None

    return {"ffmpeg": binary("ffmpeg"), "ffprobe": binary("ffprobe")}


def publish(temporary, target):
    with temporary.open("r+b") as stream:
        os.fsync(stream.fileno())
    if os.name == "nt":
        os.rename(temporary, target)
    else:
        os.link(temporary, target)
        temporary.unlink()
