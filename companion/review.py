"""Plain-language labels for manifest-backed, virtual review cards."""

from __future__ import annotations

from pathlib import Path

from companion.bridge import Operation


def describe_operation(operation: Operation, mode: str) -> tuple[str, str]:
    name = Path(operation.source).name or operation.source
    destination = Path(operation.destination).parent.name

    if mode == "undo-preview" and operation.status == "Completed":
        return name, "Ready to restore · preview only"
    if operation.status == "Planned":
        return name, "Suggested folder: %s · preview only" % destination
    if operation.status == "Completed":
        return name, "Organized into %s" % destination
    if operation.status == "Reversed":
        return name, "Restored to %s" % destination
    if operation.status == "Skipped":
        return name, "Left in place"
    if operation.status == "Failed":
        return name, "Needs attention · see technical details"
    return name, "No action reported"
