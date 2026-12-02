"""Create a disposable-looking demo set without overwriting existing files."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path


SAMPLE_FILES = {
    "vacation_photo.jpg": "Demo image placeholder for SafeFileOrganizer.\n",
    "meeting_notes.txt": "Demo notes placeholder for SafeFileOrganizer.\n",
    "tiny_script.py": "print('SafeFileOrganizer sandbox sample')\n",
    "archive_sample.zip": "This is a text placeholder, not a real archive.\n",
    "music_sample.mp3": "Demo audio placeholder for SafeFileOrganizer.\n",
    "video_sample.mp4": "Demo video placeholder for SafeFileOrganizer.\n",
}


def create_sandbox(parent: Path) -> Path:
    parent_path = Path(parent).expanduser().resolve(strict=True)
    if not parent_path.is_dir():
        raise NotADirectoryError("Choose an existing folder for the sandbox.")
    stem = "SafeFileOrganizer_Sandbox_%s" % datetime.now().strftime("%Y%m%d_%H%M%S")
    for suffix in range(1000):
        name = stem if suffix == 0 else "%s_%d" % (stem, suffix)
        sandbox = parent_path / name
        try:
            sandbox.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError("Could not allocate a unique sandbox folder.")

    for filename, content in SAMPLE_FILES.items():
        with (sandbox / filename).open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
    return sandbox


def create_demo_sandbox(home: Path | None = None) -> Path:
    """Create a fresh, additive swarm demo under the user's home directory."""
    home_path = Path.home() if home is None else Path(home)
    home_path = home_path.expanduser().resolve(strict=True)
    if not home_path.is_dir():
        raise NotADirectoryError("The user's home path is not a directory.")
    parent = home_path / "SafeFileOrganizer_Sandbox"
    parent.mkdir(exist_ok=True)
    if parent.is_symlink() or not parent.is_dir():
        raise NotADirectoryError("SafeFileOrganizer_Sandbox is not a directory.")

    stem = "Demo_%s" % datetime.now().strftime("%Y%m%d_%H%M%S")
    for suffix in range(1000):
        name = stem if suffix == 0 else "%s_%d" % (stem, suffix)
        sandbox = parent / name
        try:
            sandbox.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError("Could not allocate a unique demo sandbox.")

    samples = {
        "quarterly_report.pdf": b"SafeFileOrganizer demo PDF placeholder.\n",
        "vacation_photo.jpg": b"SafeFileOrganizer demo JPG placeholder.\n",
        "family_clip.mp4": b"SafeFileOrganizer demo MP4 placeholder.\n",
        "archive_bundle.zip": b"SafeFileOrganizer demo ZIP placeholder.\n",
        "meeting_notes.txt": b"These are made-up demo notes.\n",
        "duplicate_copy_a.txt": b"Exact duplicate fixture for SafeFileOrganizer.\n",
        "duplicate_copy_b.txt": b"Exact duplicate fixture for SafeFileOrganizer.\n",
    }
    for filename, content in samples.items():
        with (sandbox / filename).open("xb") as handle:
            handle.write(content)
    (sandbox / "empty_folder").mkdir()
    for filename, size_bytes in (
        ("medium_50MB.bin", 50 * 1024 * 1024),
        ("boss_180MB.bin", 180 * 1024 * 1024),
    ):
        with (sandbox / filename).open("xb") as handle:
            handle.truncate(size_bytes)
    return sandbox
