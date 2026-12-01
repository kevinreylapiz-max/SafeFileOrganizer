"""Run a visible, non-destructive integration smoke test of the core bridge."""

from __future__ import annotations

import hashlib
from pathlib import Path

from companion.bridge import BridgeError, CoreBridge, parse_manifest
from companion.sandbox import SAMPLE_FILES, create_sandbox


def snapshot(folder: Path) -> dict[str, tuple[str, str]]:
    entries = {}
    for path in sorted(folder.rglob("*")):
        relative = str(path.relative_to(folder))
        if path.is_symlink():
            entries[relative] = ("symlink", "")
        elif path.is_dir():
            entries[relative] = ("directory", "")
        elif path.is_file():
            entries[relative] = (
                "file",
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        else:
            entries[relative] = ("other", "")
    return entries


def fail(message: str) -> int:
    print("QA FAILED: %s" % message)
    return 1


def main() -> int:
    print("SafeFileOrganizer Companion QA")
    print("Mode: DRY-RUN ONLY (no apply, no undo, no cleanup)")
    print("The QA sample folder is intentionally left in place.")
    default_parent = CoreBridge.bundle_root()
    answer = input(
        "Parent folder for a new QA sample folder [%s]: " % default_parent
    ).strip()
    parent = Path(answer).expanduser() if answer else default_parent

    try:
        sandbox = create_sandbox(parent)
        print("\n[1/4] Created fresh sample folder: %s" % sandbox)
        before = snapshot(sandbox)
        if len(before) != len(SAMPLE_FILES):
            return fail("sample folder contents do not match the expected fixture")

        bridge = CoreBridge()
        result = bridge.preview(sandbox)
        print("\n[2/4] Core CLI dry-run output:")
        print(result.stdout.rstrip() or "(no stdout)")
        if result.stderr:
            print("CLI stderr:")
            print(result.stderr.rstrip())
        if result.returncode != 0:
            return fail("core CLI exited with code %d" % result.returncode)

        if len(result.new_manifests) != 1:
            return fail(
                "expected one newly written manifest; found %d"
                % len(result.new_manifests)
            )
        manifest_path = result.new_manifests[0]
        manifest = parse_manifest(manifest_path)
        if manifest.mode != "dry-run":
            return fail("manifest mode is %r, expected dry-run" % manifest.mode)
        if len(manifest.operations) != len(SAMPLE_FILES):
            return fail(
                "expected %d planned operations; found %d"
                % (len(SAMPLE_FILES), len(manifest.operations))
            )
        if manifest.count("Planned") != len(SAMPLE_FILES):
            return fail(
                "expected all sample operations to remain Planned; found "
                "%d Planned, %d Completed, %d Skipped, %d Failed"
                % (
                    manifest.count("Planned"),
                    manifest.count("Completed"),
                    manifest.count("Skipped"),
                    manifest.count("Failed"),
                )
            )
        if manifest.count("Completed") != 0:
            return fail("dry-run manifest unexpectedly reports completed moves")
        print(
            "\n[3/4] Manifest verified: %s (%d Planned, 0 Completed)"
            % (manifest_path, manifest.count("Planned"))
        )

        output_dir = bridge.output_directory()
        for extension in ("csv", "html"):
            report = output_dir / ("report_%s.%s" % (manifest.run_id, extension))
            if not report.is_file():
                return fail("expected report was not written: %s" % report)
            print("      Report verified: %s" % report)

        after = snapshot(sandbox)
        if after != before:
            return fail("sample folder changed during dry-run")
        print("\n[4/4] Sample files unchanged: %d verified" % len(after))
        print("\nQA PASSED. No files were moved, restored, or removed.")
        print("Review or manually manage the persistent QA folder when ready.")
        return 0
    except (BridgeError, OSError, RuntimeError, ValueError) as exc:
        return fail(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
