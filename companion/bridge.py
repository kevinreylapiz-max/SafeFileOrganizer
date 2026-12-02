"""Safe subprocess boundary between the Qt companion and core CLI."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class BridgeError(RuntimeError):
    """A CLI, manifest, or journal operation could not be completed safely."""


VALID_STATUSES = {"Planned", "Completed", "Failed", "Skipped", "Reversed"}
RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]+\Z")


@dataclass(frozen=True)
class Operation:
    action_type: str
    source: str
    destination: str
    status: str
    reason: str
    error: str | None
    size_bytes: int | None = None


@dataclass(frozen=True)
class ManifestInfo:
    path: Path | None
    run_id: str
    mode: str
    operations: tuple[Operation, ...]

    def count(self, status: str) -> int:
        return sum(operation.status == status for operation in self.operations)


@dataclass(frozen=True)
class JournalInfo:
    entries: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class CliResult:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    new_manifests: tuple[Path, ...]


def parse_manifest_data(data: Any, path: Path | None = None) -> ManifestInfo:
    if not isinstance(data, dict):
        raise BridgeError("Manifest must contain a JSON object.")
    run_id = data.get("run_id")
    mode = data.get("mode")
    records = data.get("operations")
    if not isinstance(run_id, str) or not run_id:
        raise BridgeError("Manifest is missing a valid run_id.")
    if not isinstance(mode, str) or not mode:
        raise BridgeError("Manifest is missing a valid mode.")
    if not isinstance(records, list):
        raise BridgeError("Manifest is missing its operations list.")

    operations = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise BridgeError("Manifest operation %d is not an object." % index)
        status = record.get("status")
        source = record.get("source")
        destination = record.get("destination")
        if not isinstance(status, str) or status not in VALID_STATUSES:
            raise BridgeError("Manifest operation %d has an unknown status." % index)
        if not isinstance(source, str) or not isinstance(destination, str):
            raise BridgeError("Manifest operation %d has invalid paths." % index)
        action_type = record.get("action_type", "operation")
        reason = record.get("reason", "")
        error = record.get("error")
        size_bytes = record.get("size")
        if not isinstance(action_type, str) or not isinstance(reason, str):
            raise BridgeError("Manifest operation %d has invalid details." % index)
        if error is not None and not isinstance(error, str):
            raise BridgeError("Manifest operation %d has an invalid error." % index)
        if (size_bytes is not None
                and (not isinstance(size_bytes, int) or isinstance(size_bytes, bool)
                     or size_bytes < 0)):
            raise BridgeError("Manifest operation %d has an invalid size." % index)
        operations.append(Operation(
            action_type=action_type,
            source=source,
            destination=destination,
            status=status,
            reason=reason,
            error=error,
            size_bytes=size_bytes,
        ))
    return ManifestInfo(path, run_id, mode, tuple(operations))


def parse_manifest(path: Path) -> ManifestInfo:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise BridgeError("Cannot read manifest %s: %s" % (path, exc)) from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise BridgeError("Manifest is not valid JSON: %s" % exc) from exc
    return parse_manifest_data(data, path)


def parse_journal_text(text: str) -> JournalInfo:
    entries = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            raise BridgeError(
                "Journal line %d is not valid JSON: %s" % (line_number, exc)
            ) from exc
        if not isinstance(entry, dict):
            raise BridgeError("Journal line %d is not a JSON object." % line_number)
        status = entry.get("status")
        if not isinstance(status, str) or status not in VALID_STATUSES:
            raise BridgeError("Journal line %d has an unknown status." % line_number)
        entries.append(entry)
    return JournalInfo(tuple(entries))


class CoreBridge:
    """Runs the untouched engine without a shell or direct file operations."""

    def __init__(self, engine_path: Path | None = None) -> None:
        if engine_path is None:
            engine_path = self.resource_root() / "organize_cleanup.py"
        self.engine_path = Path(engine_path).resolve()

    @staticmethod
    def bundle_root() -> Path:
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        return Path(__file__).resolve().parents[1]

    @staticmethod
    def resource_root() -> Path:
        if getattr(sys, "frozen", False):
            return Path(getattr(sys, "_MEIPASS", CoreBridge.bundle_root()))
        return Path(__file__).resolve().parents[1]

    def output_directory(self) -> Path:
        config_path = self.engine_path.parent / "config.json"
        try:
            home = Path.home().resolve()
        except (OSError, RuntimeError) as exc:
            raise BridgeError("Cannot resolve the user home directory: %s" % exc) from exc
        default = home / ".organize_cleanup"
        if not config_path.is_file():
            return default.resolve()
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError) as exc:
            raise BridgeError("Cannot read config.json: %s" % exc) from exc
        except json.JSONDecodeError as exc:
            raise BridgeError("config.json is not valid JSON: %s" % exc) from exc
        if not isinstance(config, dict):
            raise BridgeError("config.json must contain a JSON object.")
        raw_output = config.get("output_dir", str(default))
        if not isinstance(raw_output, str) or not raw_output.strip():
            raise BridgeError("config.json output_dir must be a non-empty path.")
        output = Path(raw_output).expanduser()
        if not output.is_absolute():
            output = self.engine_path.parent / output
        try:
            resolved = output.resolve()
            resolved.relative_to(home)
        except (OSError, RuntimeError, ValueError) as exc:
            raise BridgeError(
                "config.json output_dir must resolve under the user home directory."
            ) from exc
        return resolved

    def manifest_files(self) -> tuple[Path, ...]:
        directory = self.output_directory()
        if not directory.exists():
            return ()
        try:
            return tuple(
                path for path in directory.glob("manifest_*.json")
                if path.is_file() and not path.is_symlink()
            )
        except OSError as exc:
            raise BridgeError("Cannot list output manifests: %s" % exc) from exc

    def validate_manifest_path(self, manifest_path: Path) -> Path:
        candidate = Path(manifest_path)
        if candidate.is_symlink():
            raise BridgeError("Manifest must not be a symbolic link.")
        try:
            resolved = candidate.resolve(strict=True)
            output = self.output_directory().resolve(strict=True)
            resolved.relative_to(output)
        except (OSError, RuntimeError, ValueError) as exc:
            raise BridgeError(
                "Choose a manifest inside the configured SafeFileOrganizer output folder."
            ) from exc
        if not resolved.is_file() or not resolved.name.startswith("manifest_"):
            raise BridgeError("The selected file is not a SafeFileOrganizer manifest.")
        return resolved

    def run(self, args: list[str]) -> CliResult:
        if getattr(sys, "frozen", False):
            if not self.engine_path.is_file():
                raise BridgeError(
                    "Bundled core engine not found: %s" % self.engine_path
                )
            config_path = self.engine_path.parent / "config.json"
            if not config_path.is_file():
                raise BridgeError("Bundled config.json not found: %s" % config_path)
            command = [
                sys.executable,
                "--core-cli",
                "--config",
                str(config_path),
                *args,
            ]
        else:
            if not self.engine_path.is_file():
                raise BridgeError("Core engine not found: %s" % self.engine_path)
            command = [sys.executable, str(self.engine_path), *args]
        before = {path.name for path in self.manifest_files()}
        try:
            completed = subprocess.run(
                command,
                cwd=str(self.engine_path.parent),
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except (OSError, ValueError) as exc:
            raise BridgeError("Could not start the core engine: %s" % exc) from exc
        after = self.manifest_files()
        created = tuple(path for path in after if path.name not in before)
        return CliResult(
            tuple(args),
            completed.returncode,
            completed.stdout,
            completed.stderr,
            created,
        )

    @staticmethod
    def _root_args(root: Path) -> list[str]:
        value = str(root).strip()
        if not value or "\0" in value:
            raise BridgeError("Select a scan folder first.")
        return ["--root", value]

    def preview(self, root: Path) -> CliResult:
        return self.run(self._root_args(root))

    def apply(self, root: Path, confirmation: str) -> CliResult:
        if confirmation != "MOVE FILES":
            raise BridgeError('Type the exact phrase "MOVE FILES" to authorize movement.')
        return self.run(self._root_args(root) + ["--apply", "--yes"])

    def preview_undo(self, manifest_path: Path) -> CliResult:
        manifest = self.validate_manifest_path(manifest_path)
        return self.run(["--undo", str(manifest)])

    def apply_undo(self, manifest_path: Path, confirmation: str) -> CliResult:
        if confirmation != "RESTORE FILES":
            raise BridgeError(
                'Type the exact phrase "RESTORE FILES" to authorize restoration.'
            )
        manifest = self.validate_manifest_path(manifest_path)
        return self.run(["--undo", str(manifest), "--apply", "--yes"])

    def journal_for(self, manifest: ManifestInfo) -> JournalInfo | None:
        if manifest.mode == "apply-aborted-journal-open-failure":
            return None
        if manifest.mode not in {"apply", "apply-interrupted",
                                 "apply-aborted-journal-write-failure"}:
            return None
        if not RUN_ID_PATTERN.fullmatch(manifest.run_id):
            raise BridgeError("Manifest run_id cannot be used to locate its journal.")
        journal_path = self.output_directory() / ("journal_%s.jsonl" % manifest.run_id)
        try:
            text = journal_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise BridgeError("Cannot read the run journal: %s" % exc) from exc
        return parse_journal_text(text)
