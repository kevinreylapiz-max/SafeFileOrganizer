"""Create a stable ZIP and SHA-256 manifest for a Windows onedir bundle."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import stat
import zipfile
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def package(bundle_dir: Path, output_dir: Path, version: str) -> tuple[Path, Path]:
    bundle = bundle_dir.resolve(strict=True)
    if not bundle.is_dir():
        raise NotADirectoryError("Bundle path is not a directory: %s" % bundle)
    required = (
        "SafeFileOrganizerCompanion.exe",
        "organize_cleanup.py",
        "config.json",
        "THIRD-PARTY-LICENSES.txt",
    )
    missing = [name for name in required if not (bundle / name).is_file()]
    if missing:
        raise FileNotFoundError("Bundle is missing required files: %s" % ", ".join(missing))

    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    archive_path = output / (
        "SafeFileOrganizerCompanion-%s-windows-x64.zip" % version
    )
    files = sorted(
        (path for path in bundle.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(bundle).as_posix().casefold(),
    )
    if not files:
        raise FileNotFoundError("Bundle contains no files.")
    if any(path.is_symlink() for path in files):
        raise ValueError("Bundle must not contain symbolic links.")

    with zipfile.ZipFile(
        archive_path,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for source in files:
            relative = Path(bundle.name) / source.relative_to(bundle)
            info = zipfile.ZipInfo(relative.as_posix(), date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 0
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            info.flag_bits |= 0x800
            with source.open("rb") as source_file:
                with archive.open(info, mode="w", force_zip64=True) as target_file:
                    shutil.copyfileobj(source_file, target_file, length=1024 * 1024)

    sums_path = output / "SHA256SUMS.txt"
    sums_path.write_text(
        "%s  %s\n" % (sha256_file(archive_path), archive_path.name),
        encoding="ascii",
        newline="\n",
    )
    return archive_path, sums_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    if not args.version or any(character in args.version for character in r'\/:*?"<>|'):
        parser.error("version must be a non-empty filename-safe value")
    archive, sums = package(args.bundle_dir, args.output_dir, args.version)
    print("Created %s" % archive)
    print("Created %s" % sums)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
