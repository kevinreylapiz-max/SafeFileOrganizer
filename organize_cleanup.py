"""SafeFileOrganizer -- SAFECLI v1.0 conformant organizer and cleaner.

SAFETY CONSTITUTION COMPLIANCE
    SC-01..SC-24: no deletion primitives; same-filesystem rename only;
    fail-closed skips; dry-run is default; explicit authorization required;
    append-only journal; output under Path.home().
    C1 (SKIPPED cross-FS): os.rename is used exclusively; EXDEV is Skipped.
    C2 (zero deletion): no remove/unlink/rmdir/rmtree/move/copy anywhere here.
    C3 (append-only journal): unique-per-run manifest files, never overwritten;
    POSIX moves refused outright in v0.1 (Windows-only per human ruling).
    C4 (output under home): output_dir/log path validated against Path.home().
    Q1 (top-level only): organize touches files whose parent is the root.
    Q2 (per-root): duplicate groups never cross roots.
    Q3 (temp default off): temp.enabled defaults to False in config.json.
    Q4 (empty folders included): detection + quarantine + undo supported.
    Q5 (os.startfile only): no webbrowser import anywhere.

Standard library only. Every function is complete.
"""
from __future__ import annotations

import argparse
import csv
import errno
import hashlib
import itertools
import json
import logging
import math
import os
import re
import sys
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

STATUS_PLANNED = "Planned"
STATUS_COMPLETED = "Completed"
STATUS_FAILED = "Failed"
STATUS_SKIPPED = "Skipped"
STATUS_REVERSED = "Reversed"

# Transient status used only inside the in-flight restore record; never
# appears in a written manifest (updated to Reversed or Failed before report).
STATUS_PENDING = "Pending"

REVIEW_PREFIX = "_Review_Delete_"
LOG_FILENAME = "organize_cleanup.log"
MANIFEST_PREFIX = "manifest_"
JOURNAL_PREFIX = "journal_"
DEFAULT_REPORT_NAME = "organize_cleanup_report"

MAX_SUFFIX_ATTEMPTS = 9999
DEFAULT_CHUNK_SIZE = 1048576

DEFAULT_FOLDER_MAPPING = {
    "Images": [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".heic"],
    "Videos": [".mp4", ".mkv", ".mov", ".avi", ".wmv", ".webm"],
    "Audio": [".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg"],
    "Documents": [".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt",
                  ".xls", ".xlsx", ".ppt", ".pptx", ".csv"],
    "Archives": [".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"],
    "Code": [".py", ".js", ".ts", ".html", ".css", ".java", ".kt",
             ".c", ".cpp", ".h", ".cs", ".go", ".rs", ".php", ".sql",
             ".json", ".xml", ".yaml", ".yml"],
    "Installers": [".exe", ".msi", ".apk", ".dmg", ".pkg", ".deb",
                   ".rpm", ".appimage"],
}

DEFAULT_CATEGORY_NAMES = set(DEFAULT_FOLDER_MAPPING.keys()) | {"Other"}

LOGGER_NAME = "organize_cleanup"

# MAJOR-03: set by _setup_logger; if False, callers must not return 0.
_LOG_OK = True


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class SkipFileError(Exception):
    """Fail-closed skip signal; str(exc) carries the human-readable reason."""


class ConfigError(Exception):
    """Invalid or unusable configuration (SC-23, C4)."""


class UsageError(Exception):
    """Invalid CLI usage (SC-07, SC-09)."""


# ---------------------------------------------------------------------------
# Data containers
# ---------------------------------------------------------------------------

@dataclass
class PlannedAction:
    """One planned or executed operation. Exact field order per contract."""
    action_id: Any
    action_type: str
    source: str
    destination: str
    size: Optional[int]
    mtime: Optional[float]
    sha256: Optional[str]
    reason: str
    status: str
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "action_id": self.action_id,
            "action_type": self.action_type,
            "source": str(self.source),
            "destination": str(self.destination),
            "size": self.size,
            "mtime": self.mtime,
            "sha256": self.sha256,
            "reason": self.reason,
            "status": self.status,
            "error": self.error,
        }


@dataclass
class RootValidation:
    accepted: List[Path] = field(default_factory=list)
    rejected: List[Tuple[Path, str]] = field(default_factory=list)


@dataclass
class WalkResult:
    files: List[Path] = field(default_factory=list)
    dirs: List[Path] = field(default_factory=list)
    skipped: List[Tuple[Path, str]] = field(default_factory=list)


@dataclass
class DuplicateGroup:
    paths: List[Path] = field(default_factory=list)
    size: int = 0
    sha256: str = ""


@dataclass
class RestoreResult:
    restored: List[dict] = field(default_factory=list)
    skipped: List[dict] = field(default_factory=list)
    failed: List[dict] = field(default_factory=list)
    would_restore: List[dict] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------

def _norm(p) -> str:
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(str(p))))
    except Exception:
        return str(p)


def _within(path: Path, root: Path) -> bool:
    p = _norm(path)
    r = _norm(root)
    return p == r or p.startswith(r + os.sep)


def _is_review_name(name: str) -> bool:
    if os.name == "nt":
        return name.lower().startswith(REVIEW_PREFIX.lower())
    return name.startswith(REVIEW_PREFIX)


def _safe_home() -> Optional[Path]:
    try:
        return Path.home()
    except (RuntimeError, OSError):
        return None


def _home_resolved() -> Path:
    home = _safe_home()
    if home is None:
        home = Path(os.path.expanduser("~"))
    try:
        return home.resolve(strict=False)
    except (OSError, RuntimeError):
        return home.absolute()


def _is_hidden(path: Path) -> bool:
    name = path.name
    if name.startswith(".") and name not in (".", ".."):
        return True
    if os.name == "nt":
        try:
            attrs = os.stat(path).st_file_attributes
        except (OSError, AttributeError):
            return False
        # Hidden (0x2) and System (0x4) both count as hidden.
        return bool(attrs & (0x2 | 0x4))
    return False


def _is_symlink_or_reparse(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    import stat as _stat
    if _stat.S_ISLNK(st.st_mode):
        return True
    if os.name == "nt":
        try:
            attrs = st.st_file_attributes
        except AttributeError:
            return False
        return bool(attrs & 0x400)
    return False


def _has_symlink_ancestor(path, stop_at=None):
    """True when any ancestor of path (up to stop_at inclusive) is a symlink."""
    try:
        current = Path(path).parent
    except (TypeError, ValueError):
        return True
    while True:
        if _is_symlink_or_reparse(current):
            return True
        if stop_at is not None and _norm(current) == _norm(stop_at):
            break
        p = current.parent
        if p == current:
            break
        current = p
    return False


def _has_symlink_in_chain(path):
    """True when path or any ancestor up to filesystem root is a symlink.

    Used for temp-root ancestry (C1): a temp scan or temp move must never
    traverse a symlinked/reparse ancestor anywhere up to the filesystem root.
    """
    try:
        current = Path(str(path))
    except (TypeError, ValueError):
        return True
    while True:
        if _is_symlink_or_reparse(current):
            return True
        p = current.parent
        if p == current:
            break
        current = p
    return False


def _is_filesystem_root(path: Path) -> bool:
    try:
        p = Path(os.path.abspath(str(path)))
    except Exception:
        return False
    try:
        return p.parent == p
    except Exception:
        return False


def _excluded(path: Path, excludes_norm) -> bool:
    p = _norm(path)
    for ex in excludes_norm:
        if p == ex or p.startswith(ex + os.sep):
            return True
    return False


def _has_review_ancestor(path: Path) -> bool:
    try:
        parents = Path(path).parents
    except (TypeError, ValueError):
        return False
    for parent in parents:
        if _is_review_name(parent.name):
            return True
    return False


def _win_protected_roots():
    """MAJOR-04: derive Windows system paths from environment, not C: assumption."""
    roots = []
    for var in ("SystemRoot", "WINDIR"):
        v = os.environ.get(var)
        if v:
            roots.append(v)
    for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        v = os.environ.get(var)
        if v:
            roots.append(v)
    if not any(os.environ.get(v) for v in ("SystemRoot", "WINDIR")):
        roots.append("C:\\Windows")
    if not os.environ.get("ProgramFiles"):
        roots.append("C:\\Program Files")
    if not os.environ.get("ProgramFiles(x86)"):
        roots.append("C:\\Program Files (x86)")
    if not os.environ.get("ProgramData"):
        roots.append("C:\\ProgramData")
    roots.append("C:\\System Volume Information")
    return roots


def _is_protected_win(path: Path, home: Optional[Path]) -> bool:
    norm = _norm(path)
    protected_roots = list(_win_protected_roots())
    for env_name in ("APPDATA", "LOCALAPPDATA"):
        val = os.environ.get(env_name)
        if val:
            protected_roots.append(val)
    if home is not None:
        protected_roots.append(str(home / "AppData"))
        protected_roots.append(str(home / "AppData" / "Local"))
        protected_roots.append(str(home / "AppData" / "Roaming"))
        protected_roots.append(str(home / "AppData" / "LocalLow"))
    for prot in protected_roots:
        prot_n = _norm(prot)
        if norm == prot_n or norm.startswith(prot_n + os.sep):
            return True
    return False


def _is_forbidden_temp_root(path):
    """Reject OS-level protected roots but allow explicit AppData subdirs (SC-15)."""
    try:
        p = Path(str(path)).resolve(strict=False)
    except (OSError, RuntimeError, TypeError, ValueError):
        return True
    norm = _norm(p)
    if os.name == "nt":
        hard = list(_win_protected_roots())
        for h in hard:
            hn = _norm(h)
            if norm == hn or norm.startswith(hn + os.sep):
                return True
        home = _safe_home()
        if home is not None:
            for sub in ("AppData", "AppData\\Local", "AppData\\Roaming",
                        "AppData\\LocalLow"):
                sn = _norm(str(home / sub))
                if norm == sn:
                    return True
        return False
    hard = ["/etc", "/usr", "/var", "/bin", "/sbin", "/boot",
            "/dev", "/proc", "/sys", "/lib", "/lib64", "/root"]
    for h in hard:
        hn = _norm(h)
        if norm == hn or norm.startswith(hn + os.sep):
            return True
    return False


def _is_protected_posix(path: Path) -> bool:
    norm = _norm(path)
    protected = ["/etc", "/usr", "/var", "/bin", "/sbin", "/boot",
                 "/dev", "/proc", "/sys", "/lib", "/lib64", "/root"]
    for prot in protected:
        prot_n = _norm(prot)
        if norm == prot_n or norm.startswith(prot_n + os.sep):
            return True
    return False


def is_protected_path(path) -> bool:
    """Return True when path lies inside a protected OS location.

    Pure path logic; normalises first; derives AppData from Path.home()
    and APPDATA/LOCALAPPDATA at call time (never cached at import).
    """
    try:
        p = Path(path)
    except (TypeError, ValueError):
        return True
    try:
        p = p.resolve(strict=False)
    except (OSError, RuntimeError):
        try:
            p = p.absolute()
        except Exception:
            return True
    if os.name == "nt":
        return _is_protected_win(p, _safe_home())
    return _is_protected_posix(p)


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def classify_file(path, mapping=None):
    """Classify by longest matching dot-prefixed suffix; unmatched -> 'Other'."""
    if mapping is None:
        mapping = DEFAULT_FOLDER_MAPPING
    name = Path(path).name.lower()
    best_cat, best_len = "Other", 0
    for cat, exts in mapping.items():
        if not isinstance(cat, str):
            continue
        if exts is None:
            continue
        for ext in exts:
            e = str(ext).lower()
            if not e.startswith("."):
                e = "." + e
            if name.endswith(e) and len(e) > best_len:
                best_cat, best_len = cat, len(e)
    return best_cat


def _is_category_name(name: str) -> bool:
    if os.name == "nt":
        return name.lower() in {c.lower() for c in DEFAULT_CATEGORY_NAMES}
    return name in DEFAULT_CATEGORY_NAMES


# ---------------------------------------------------------------------------
# Root validation (C1a)
# ---------------------------------------------------------------------------

def validate_roots(roots, excludes=()):
    """Validate roots without traversing. Never widens scope silently."""
    result = RootValidation()
    excludes_norm = {_norm(e) for e in excludes or ()}
    seen: List[Path] = []
    for raw in roots or ():
        try:
            original = Path(str(raw))
        except (TypeError, ValueError) as exc:
            result.rejected.append((Path(str(raw)), "invalid path: %s" % exc))
            continue

        # C1a: reject symlink/reparse roots on the ORIGINAL path before
        # resolving. Never follow a symlink at the root itself.
        if _is_symlink_or_reparse(original):
            result.rejected.append((original, "symlink/reparse root"))
            continue
        # C1a: reject when any ancestor of the original is a symlink.
        if _has_symlink_ancestor(original):
            result.rejected.append((original, "symlink ancestor"))
            continue

        try:
            resolved = original.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            result.rejected.append((original, "resolve failed: %s" % exc))
            continue

        # C1a: defensive check on the resolved path as well.
        if _has_symlink_ancestor(resolved):
            result.rejected.append((resolved, "symlink ancestor"))
            continue

        if _excluded(resolved, excludes_norm):
            result.rejected.append((resolved, "excluded"))
            continue
        try:
            exists = resolved.exists()
        except OSError as exc:
            result.rejected.append((resolved, "stat failed: %s" % exc))
            continue
        if not exists:
            result.rejected.append((resolved, "does not exist"))
            continue
        try:
            is_dir = resolved.is_dir()
        except OSError as exc:
            result.rejected.append((resolved, "is_dir failed: %s" % exc))
            continue
        if not is_dir:
            result.rejected.append((resolved, "not a directory"))
            continue
        if _is_filesystem_root(resolved):
            result.rejected.append((resolved, "filesystem root rejected"))
            continue
        if is_protected_path(resolved):
            result.rejected.append((resolved, "protected path"))
            continue
        if _is_review_name(resolved.name):
            result.rejected.append((resolved, "review folder root"))
            continue
        if _has_review_ancestor(resolved):
            result.rejected.append((resolved, "inside review folder"))
            continue
        if not os.access(str(resolved), os.R_OK | os.X_OK):
            result.rejected.append((resolved, "not readable"))
            continue
        resolved_n = _norm(resolved)
        dup = False
        for prior in seen:
            prior_n = _norm(prior)
            if resolved_n == prior_n:
                result.rejected.append((resolved, "duplicate root"))
                dup = True
                break
            if (resolved_n.startswith(prior_n + os.sep)
                    or prior_n.startswith(resolved_n + os.sep)):
                result.rejected.append((resolved, "overlaps another root"))
                dup = True
                break
        if dup:
            continue
        seen.append(resolved)
        result.accepted.append(resolved)
    return result


# ---------------------------------------------------------------------------
# Walking
# ---------------------------------------------------------------------------

def walk_root(root, include_hidden=False, excludes=()):
    """Recursive walk; skips hidden/symlink/protected/review/excluded."""
    result = WalkResult()
    try:
        root_p = Path(root)
    except (TypeError, ValueError) as exc:
        result.skipped.append((Path(str(root)), "invalid path: %s" % exc))
        return result
    if not root_p.is_dir():
        result.skipped.append((root_p, "root not a directory"))
        return result
    excludes_norm = {_norm(e) for e in excludes or ()}
    try:
        children = sorted(root_p.iterdir())
    except OSError as exc:
        result.skipped.append((root_p, "iterdir failed: %s" % exc))
        return result
    stack: List[Path] = list(children)
    while stack:
        current = stack.pop()
        try:
            if _excluded(current, excludes_norm):
                continue
            if _is_review_name(current.name):
                continue
            # C2a: protected-path enforcement inside walk.
            if is_protected_path(current):
                result.skipped.append((current, "protected path"))
                continue
            if _is_symlink_or_reparse(current):
                result.skipped.append((current, "symlink/reparse"))
                continue
            if not include_hidden and _is_hidden(current):
                result.skipped.append((current, "hidden"))
                continue
            is_dir = current.is_dir()
        except OSError as exc:
            result.skipped.append((current, "stat failed: %s" % exc))
            continue
        if is_dir:
            result.dirs.append(current)
            try:
                stack.extend(sorted(current.iterdir()))
            except OSError as exc:
                result.skipped.append((current, "iterdir failed: %s" % exc))
        else:
            try:
                if current.is_file():
                    result.files.append(current)
            except OSError as exc:
                result.skipped.append((current, "is_file failed: %s" % exc))
    return result


def find_empty_dirs(root, include_hidden=False, excludes=(), category_names=None):
    """Return directories genuinely empty at scan time (SC-16).

    Uses topdown=True so that restricted subtrees (excluded, review
    folders, category folders, protected paths, symlinks/reparse points,
    hidden directories) are PRUNED from dirnames[:] BEFORE descent --
    SC-12 forbids traversal, not just selection.
    """
    empties: List[Path] = []
    try:
        root_p = Path(root)
    except (TypeError, ValueError):
        return empties
    if not root_p.is_dir():
        return empties
    excludes_norm = {_norm(e) for e in excludes or ()}
    for dirpath, dirnames, filenames in os.walk(root_p, topdown=True,
                                                followlinks=False):
        here = Path(dirpath)
        # M1: prune restricted children IN PLACE before each descent.
        pruned: List[str] = []
        _extra_cats = {c.lower() for c in category_names} if category_names else set()
        for name in dirnames:
            child = here / name
            if _excluded(child, excludes_norm):
                continue
            if _is_review_name(name):
                continue
            if _is_category_name(name) or (name.lower() in _extra_cats):
                continue
            if is_protected_path(child):
                continue
            if _is_symlink_or_reparse(child):
                continue
            if not include_hidden and _is_hidden(child):
                continue
            pruned.append(name)
        dirnames[:] = pruned
        # Now decide whether "here" itself qualifies as an empty directory.
        if here == root_p:
            continue
        if filenames:
            continue
        try:
            entries = list(here.iterdir())
        except OSError:
            continue
        if entries:
            continue
        empties.append(here)
    return empties


# ---------------------------------------------------------------------------
# Temp scanning (SC-15; wave-5 C1)
# ---------------------------------------------------------------------------

def _matches_pattern(name: str, patterns: Sequence[str]) -> bool:
    if not patterns:
        return False
    lower = name.lower()
    for pat in patterns:
        pat_s = str(pat)
        try:
            if re.fullmatch(pat_s, name, flags=re.IGNORECASE):
                return True
        except re.error:
            pass
        try:
            if re.fullmatch(pat_s, lower, flags=re.IGNORECASE):
                return True
        except re.error:
            pass
        if lower.endswith(pat_s.lower().lstrip("*")):
            return True
    return False


def scan_temp_candidates(temp_dirs, patterns, age_days, include_hidden=False):
    """Return direct children of temp_dirs matching patterns older than age_days."""
    result: List[Path] = []
    try:
        cutoff = time.time() - float(age_days) * 86400.0
    except (TypeError, ValueError):
        return result
    seen = set()
    for raw in temp_dirs or ():
        try:
            base = Path(str(raw))
        except (TypeError, ValueError):
            continue
        # Wave-4: use SC-15 semantics -- hard OS roots forbidden, explicit
        # AppData subtrees (e.g. AppData/Local/Temp) permitted.
        if _is_forbidden_temp_root(base):
            continue
        # C1: reject if the temp root OR any ancestor up to fs root is a
        # symlink/reparse point -- never traverse through a symlinked chain.
        if _has_symlink_in_chain(base):
            continue
        try:
            if not base.is_dir():
                continue
        except OSError:
            continue
        try:
            children = list(base.iterdir())
        except OSError:
            continue
        for child in children:
            if _is_forbidden_temp_root(child):
                continue
            if _is_symlink_or_reparse(child):
                continue
            if not include_hidden and _is_hidden(child):
                continue
            try:
                if child.is_dir():
                    continue
            except OSError:
                continue
            if not _matches_pattern(child.name, patterns):
                continue
            try:
                st = child.stat()
            except OSError:
                continue
            if st.st_mtime > cutoff:
                continue
            key = _norm(child)
            if key in seen:
                continue
            seen.add(key)
            result.append(child)
    return result


# ---------------------------------------------------------------------------
# Hashing (M7)
# ---------------------------------------------------------------------------

def _mtime_ns(stat_result):
    ns = getattr(stat_result, "st_mtime_ns", None)
    if ns is not None:
        return int(ns)
    try:
        return int(stat_result.st_mtime * 1_000_000_000)
    except (TypeError, ValueError, AttributeError):
        return None


def hash_file_stable(path, chunk_size=1048576):
    """SHA-256 of a file with stability check. Raises SkipFileError on uncertainty."""
    try:
        p = Path(path)
    except (TypeError, ValueError) as exc:
        raise SkipFileError("invalid path: %s" % exc)
    try:
        st_before = p.stat()
    except OSError as exc:
        raise SkipFileError("stat failed before hash: %s" % exc)
    digest = hashlib.sha256()
    try:
        with open(p, "rb") as handle:
            while True:
                chunk = handle.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError as exc:
        raise SkipFileError("read failed during hash: %s" % exc)
    try:
        st_after = p.stat()
    except OSError as exc:
        raise SkipFileError("stat failed after hash: %s" % exc)

    before_size = st_before.st_size
    after_size = st_after.st_size
    before_mtime = _mtime_ns(st_before)
    after_mtime = _mtime_ns(st_after)
    before_ino = getattr(st_before, "st_ino", None)
    after_ino = getattr(st_after, "st_ino", None)

    if before_size != after_size:
        raise SkipFileError("size changed during hash")
    if before_mtime is not None and after_mtime is not None \
            and before_mtime != after_mtime:
        raise SkipFileError("mtime changed during hash")
    if before_ino is not None and after_ino is not None \
            and before_ino != after_ino:
        raise SkipFileError("inode changed during hash")
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Duplicates
# ---------------------------------------------------------------------------

def find_duplicate_groups(paths, chunk_size=1048576):
    """Group by (size, sha256). Uses module-level hash_file_stable (patchable)."""
    buckets: dict = defaultdict(list)
    for raw in paths or ():
        try:
            p = Path(raw)
        except (TypeError, ValueError):
            continue
        try:
            if not p.is_file():
                continue
            st = p.stat()
        except OSError:
            continue
        buckets[st.st_size].append(p)
    groups: List[DuplicateGroup] = []
    for size, bucket in buckets.items():
        if len(bucket) < 2:
            continue
        by_hash: dict = defaultdict(list)
        for p in bucket:
            try:
                digest = hash_file_stable(p, chunk_size=chunk_size)
            except SkipFileError:
                continue
            by_hash[digest].append(p)
        for digest, members in by_hash.items():
            if len(members) >= 2:
                groups.append(DuplicateGroup(paths=sorted(members),
                                             size=size,
                                             sha256=digest))
    groups.sort(key=lambda g: (g.size, g.sha256))
    return groups


def select_duplicate_winner(paths, root, mapping=None, temp_dirs=()):
    """Return (winner, losers) with priority: correct category, non-temp,
    oldest mtime, alphabetical normalized path."""
    members = [Path(p) for p in (paths or ())]
    if not members:
        raise ValueError("empty duplicate group")
    root_p = Path(root)
    temp_norms = {_norm(t) for t in (temp_dirs or ())}

    def _in_temp(p: Path) -> bool:
        p_n = _norm(p)
        return any(p_n == t or p_n.startswith(t + os.sep) for t in temp_norms)

    def _mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return float("inf")

    def _key(p: Path):
        try:
            category = classify_file(p, mapping)
        except (TypeError, ValueError):
            category = "Other"
        in_correct = 1 if p.parent.name == category else 0
        return (
            0 if in_correct else 1,
            1 if _in_temp(p) else 0,
            _mtime(p),
            _norm(p),
        )

    ordered = sorted(members, key=_key)
    return ordered[0], ordered[1:]


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def _coerce_path_list(values, label):
    if values is None:
        return []
    if isinstance(values, (str, bytes)):
        raise ConfigError("%s must be a list, not a bare string" % label)
    if not isinstance(values, list):
        raise ConfigError("%s must be a list" % label)
    out = []
    for v in values:
        if not isinstance(v, str):
            raise ConfigError("%s entries must be strings" % label)
        out.append(v)
    return out


def _load_json_config(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise ConfigError("config file not found: %s" % path)
    except OSError as exc:
        raise ConfigError("cannot read config: %s" % exc)
    except json.JSONDecodeError as exc:
        raise ConfigError("invalid JSON in config: %s" % exc)
    if not isinstance(data, dict):
        raise ConfigError("config root must be a JSON object")
    return data


def _is_under_home(path: Path) -> bool:
    home = _home_resolved()
    return _within(path, home)


def _validate_output_path(raw, label):
    if raw is None:
        raise ConfigError("%s is required" % label)
    if not isinstance(raw, str) or not raw:
        raise ConfigError("%s must be a non-empty string" % label)
    try:
        p = Path(raw).expanduser()
    except (TypeError, ValueError) as exc:
        raise ConfigError("%s invalid: %s" % (label, exc))
    try:
        resolved = p.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise ConfigError("%s resolve failed: %s" % (label, exc))
    if not _is_under_home(resolved):
        raise ConfigError("%s must resolve under the user's home directory"
                          % label)
    return resolved


def _default_output_dir() -> Path:
    try:
        home = Path.home()
    except (RuntimeError, OSError):
        home = Path(os.path.expanduser("~"))
    return home / ".organize_cleanup"


def _default_config() -> dict:
    output_dir = _default_output_dir()
    return {
        "roots": [],
        "excludes": [],
        "folder_mapping": {k: list(v) for k, v in DEFAULT_FOLDER_MAPPING.items()},
        "temp": {
            "enabled": False,
            "paths": [],
            "age_days": 30,
            "patterns": ["*.tmp", "*.bak"],
        },
        "empty_folders": {"enabled": True},
        "include_hidden": False,
        "hash_chunk_size": DEFAULT_CHUNK_SIZE,
        "output_dir": str(output_dir),
        "log_path": str(output_dir / LOG_FILENAME),
        "configured_junk": [],
    }


def _validate_folder_mapping(raw) -> dict:
    if not isinstance(raw, dict):
        raise ConfigError("folder_mapping must be an object")
    mapping = {}
    seen_ext: dict = {}
    for cat, exts in raw.items():
        if not isinstance(cat, str):
            raise ConfigError("folder_mapping keys must be strings")
        if not isinstance(exts, list):
            raise ConfigError("folder_mapping values must be lists")
        if not all(isinstance(e, str) for e in exts):
            raise ConfigError("folder_mapping values must be string lists")
        mapping[cat] = list(exts)
        for ext in exts:
            e = ext.lower()
            if not e.startswith("."):
                e = "." + e
            prior = seen_ext.get(e)
            if prior is not None and prior != cat:
                raise ConfigError(
                    "folder_mapping duplicate extension %s mapped to %s and %s"
                    % (e, prior, cat))
            seen_ext[e] = cat
    return mapping


def load_and_validate_config(path=None):
    """Load config.json and return a validated plain dict.

    When path is None, return conservative defaults without reading any file.
    Called with a concrete path from main(), which resolves config.json.
    """
    if path is None:
        return _default_config()

    config_path = Path(str(path))
    data = _load_json_config(config_path)
    out = _default_config()

    if "roots" in data:
        out["roots"] = _coerce_path_list(data.get("roots"), "roots")
    if "excludes" in data:
        out["excludes"] = _coerce_path_list(data.get("excludes"), "excludes")

    if "folder_mapping" in data:
        out["folder_mapping"] = _validate_folder_mapping(data.get("folder_mapping"))

    temp_raw = data.get("temp")
    if temp_raw is not None:
        if not isinstance(temp_raw, dict):
            raise ConfigError("temp must be an object")
        temp = dict(out["temp"])
        if "enabled" in temp_raw:
            enabled = temp_raw.get("enabled")
            if not isinstance(enabled, bool):
                raise ConfigError("temp.enabled must be a bool")
            if enabled:
                raise ConfigError("temp_cache is deferred to v0.2 due to a known undo defect; keep temp.enabled=false")
            temp["enabled"] = enabled
        if "paths" in temp_raw:
            temp["paths"] = _coerce_path_list(temp_raw.get("paths"), "temp.paths")
        if "age_days" in temp_raw:
            age = temp_raw.get("age_days")
            if isinstance(age, bool) or not isinstance(age, (int, float)):
                raise ConfigError(
                    "temp.age_days must be a positive number (got %r)" % (age,))
            # M3: reject non-finite floats. NaN/inf would bypass the
            # age cutoff and let recent files pass the filter (SC-15/SC-23).
            # m1: very large ints overflow float conversion in isnan/isinf,
            # so OverflowError must be caught as well (SC-10/SC-23).
            try:
                if math.isnan(age) or math.isinf(age):
                    raise ConfigError(
                        "temp.age_days must be finite (got %r)" % (age,))
            except (TypeError, ValueError, OverflowError):
                raise ConfigError(
                    "temp.age_days must be finite (got %r)" % (age,))
            if age <= 0:
                raise ConfigError(
                    "temp.age_days must be a positive number (got %r)" % (age,))
            temp["age_days"] = age
        if "patterns" in temp_raw:
            temp["patterns"] = _coerce_path_list(temp_raw.get("patterns"),
                                                 "temp.patterns")
        out["temp"] = temp

    empty_raw = data.get("empty_folders")
    if empty_raw is not None:
        if not isinstance(empty_raw, dict):
            raise ConfigError("empty_folders must be an object")
        empty = dict(out["empty_folders"])
        if "enabled" in empty_raw:
            enabled = empty_raw.get("enabled")
            if not isinstance(enabled, bool):
                raise ConfigError("empty_folders.enabled must be a bool")
            empty["enabled"] = enabled
        out["empty_folders"] = empty

    if "include_hidden" in data:
        hidden = data.get("include_hidden")
        if not isinstance(hidden, bool):
            raise ConfigError("include_hidden must be a bool")
        out["include_hidden"] = hidden

    if "hash_chunk_size" in data:
        chunk = data.get("hash_chunk_size")
        if (isinstance(chunk, bool) or not isinstance(chunk, int)
                or chunk <= 0):
            raise ConfigError("hash_chunk_size must be a positive integer")
        out["hash_chunk_size"] = chunk

    if "output_dir" in data:
        out["output_dir"] = str(_validate_output_path(data.get("output_dir"),
                                                      "output_dir"))
    if "log_path" in data:
        raise ConfigError("custom log_path is deferred to v0.2; remove log_path from config to use safe default")
    out["log_path"] = str(Path(out["output_dir"]) / LOG_FILENAME)

    if "configured_junk" in data:
        out["configured_junk"] = _coerce_path_list(data.get("configured_junk"),
                                                   "configured_junk")

    return out


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------

def authorize_execution(apply, yes, planned_count, input_fn=None,
                        phrase="MOVE FILES"):
    """Return True only when mutation is authorized; raise UsageError for misuse."""
    if yes and not apply:
        raise UsageError("--yes requires --apply")
    if not apply:
        return False
    if planned_count == 0:
        return True
    if yes:
        return True
    ask = input_fn if input_fn is not None else input
    prompt = "Type %r to authorize %d operations: " % (phrase, planned_count)
    try:
        answer = ask(prompt)
    except (EOFError, KeyboardInterrupt):
        return False
    if answer is None:
        return False
    return str(answer).strip() == phrase


# ---------------------------------------------------------------------------
# Move execution (SC-01..SC-05, SC-10, SC-13; C1c, C2, C3, M3)
# ---------------------------------------------------------------------------

def _suffix_variant(dest: Path, i: int) -> Path:
    """Insert __N before the full extension chain, e.g. photo__1.jpg."""
    name = dest.name
    if name.startswith("."):
        idx = name.find(".", 1)
    else:
        idx = name.find(".")
    if idx > 0:
        base = name[:idx]
        ext = name[idx:]
    else:
        base = name
        ext = ""
    return dest.with_name("%s__%d%s" % (base, i, ext))


def _skip_action(action: PlannedAction, reason: str) -> PlannedAction:
    action.status = STATUS_SKIPPED
    action.error = reason
    logging.getLogger(LOGGER_NAME).info("move skipped: %s %s",
                                        reason, action.source)
    return action


def _fail_action(action: PlannedAction, reason: str) -> PlannedAction:
    action.status = STATUS_FAILED
    action.error = reason
    return action


def _matching_root(path: Path, roots) -> Optional[Path]:
    for r in roots or ():
        try:
            if _within(path, r):
                return Path(r)
        except (TypeError, ValueError):
            continue
    return None


def apply_move_action(action, authorized_roots, apply=False):
    """Same-FS move with full revalidation. Never raises for operational problems."""
    if not apply:
        return action
    # POSIX moves refused outright in v0.1 (Windows-only per human ruling).
    if os.name != "nt":
        return _skip_action(action, "POSIX moves not yet supported in v0.1")

    roots = []
    for r in authorized_roots or ():
        try:
            roots.append(Path(str(r)))
        except (TypeError, ValueError):
            continue
    try:
        src = Path(str(action.source))
        dst = Path(str(action.destination))
    except (TypeError, ValueError) as exc:
        return _skip_action(action, "invalid path: %s" % exc)

    try:
        src.lstat()
    except OSError as exc:
        return _skip_action(action, "source missing: %s" % exc)

    if _is_symlink_or_reparse(src):
        return _skip_action(action, "source is symlink/reparse")

    # C2: independent final protection on the source side -- never move
    # anything from a protected OS location, regardless of planning.
    # M3: temp_cache is EXEMPT -- scan_temp_candidates() already vetted the
    # path via _is_forbidden_temp_root (permits explicit AppData subdirs
    # like AppData/Local/Temp) and _has_symlink_in_chain. Both are
    # re-verified below at move time, so the exemption is safe.
    if action.action_type != "temp_cache" and is_protected_path(str(src)):
        return _skip_action(action, "protected source")

    src_root = _matching_root(src, roots)
    if src_root is None:
        return _skip_action(action, "source outside authorized roots")
    # C1c: symlink ancestor check inside the authorized root.
    if _has_symlink_ancestor(src, stop_at=src_root):
        return _skip_action(action, "source has symlink ancestor")
    # C1: temp_cache moves additionally verify the full ancestor chain up to
    # the filesystem root -- no symlinked chain above the temp root either.
    if action.action_type == "temp_cache":
        if _is_forbidden_temp_root(src):
            return _skip_action(action, "temp source forbidden root at apply")
        if _has_symlink_in_chain(src):
            return _skip_action(action,
                                "temp source has symlink in ancestor chain")

    if action.action_type == "empty_folder":
        try:
            if not src.is_dir():
                return _skip_action(action, "source is not a directory")
            entries = list(src.iterdir())
        except OSError as exc:
            return _skip_action(action, "iterdir failed: %s" % exc)
        if entries:
            return _skip_action(action, "folder no longer empty")
    else:
        try:
            src_stat = src.stat()
        except OSError as exc:
            return _skip_action(action, "source stat failed: %s" % exc)
        if action.sha256:
            try:
                current = hash_file_stable(src)
            except SkipFileError as exc:
                return _skip_action(action, "source rehash failed: %s" % exc)
            if current != action.sha256:
                return _skip_action(action,
                                    "source content changed since planning")
        else:
            if action.size is not None and src_stat.st_size != action.size:
                return _skip_action(action, "source size changed since planning")
            if action.mtime is not None:
                try:
                    if abs(src_stat.st_mtime - action.mtime) > 1.0:
                        return _skip_action(
                            action, "source mtime changed since planning")
                except (TypeError, ValueError):
                    pass

    dst_root = _matching_root(dst, roots)
    if dst_root is None:
        return _skip_action(action, "destination outside authorized roots")
    # C1c: symlink ancestor check inside the destination root.
    if _has_symlink_ancestor(dst, stop_at=dst_root):
        return _skip_action(action, "destination has symlink ancestor")
    # C1: temp_cache destinations also verify the full ancestor chain.
    if action.action_type == "temp_cache":
        if _is_forbidden_temp_root(dst):
            return _skip_action(action, "temp destination forbidden root at apply")
        if _has_symlink_in_chain(dst):
            return _skip_action(action,
                                "temp destination has symlink in ancestor chain")

    try:
        if dst.exists():
            return _skip_action(action, "destination exists")
    except OSError as exc:
        return _skip_action(action, "destination stat failed: %s" % exc)

    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _fail_action(action, "cannot create parent dir: %s" % exc)

    try:
        os.rename(str(src), str(dst))
    except OSError as exc:
        code = getattr(exc, "errno", None)
        if code == errno.EXDEV:
            return _skip_action(action,
                                "cross-filesystem move refused (EXDEV)")
        if isinstance(exc, FileExistsError) or code in (errno.EEXIST,
                                                        errno.ENOTEMPTY):
            return _skip_action(action, "destination exists (race)")
        return _fail_action(action, "rename failed: %s" % exc)

    action.status = STATUS_COMPLETED
    action.error = None
    return action


# ---------------------------------------------------------------------------
# Manifest (append-only journal, C3)
# ---------------------------------------------------------------------------

def _json_default(obj):
    if isinstance(obj, Path):
        return str(obj)
    iso = getattr(obj, "isoformat", None)
    if callable(iso):
        return iso()
    raise TypeError("not JSON serializable: %r" % type(obj))


def write_manifest(manifest_dir, run_id, payload):
    """Write a new manifest_<runid>.json under manifest_dir. Never overwrites."""
    try:
        base = Path(str(manifest_dir))
    except (TypeError, ValueError) as exc:
        raise ConfigError("invalid manifest directory: %s" % exc)
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError("cannot create manifest dir: %s" % exc)
    safe_run = re.sub(r"[^A-Za-z0-9._-]", "_", str(run_id)) or "run"
    # Serialize first so a TypeError from an unserializable payload aborts
    # before any file is created (test_a_failed_write_leaves_prior_manifests_intact).
    text = json.dumps(payload, indent=2, default=_json_default)
    text += "\n"
    for i in range(MAX_SUFFIX_ATTEMPTS):
        if i == 0:
            name = "%s%s.json" % (MANIFEST_PREFIX, safe_run)
        else:
            name = "%s%s_%d.json" % (MANIFEST_PREFIX, safe_run, i)
        candidate = base / name
        if candidate.exists():
            continue
        try:
            with open(candidate, "x", encoding="utf-8") as handle:
                handle.write(text)
            return candidate
        except FileExistsError:
            continue
        except OSError as exc:
            raise ConfigError("manifest write failed: %s" % exc)
    raise ConfigError("could not allocate a unique manifest filename")


def _extract_operations(node):
    """Find every dict that carries a status key and at least one path string."""
    ops: List[dict] = []
    if isinstance(node, dict):
        if "status" in node and ("source" in node or "destination" in node):
            ops.append(node)
        for value in node.values():
            ops.extend(_extract_operations(value))
    elif isinstance(node, list):
        for value in node:
            ops.extend(_extract_operations(value))
    return ops


# ---------------------------------------------------------------------------
# Restore (SC-17, SC-18, Q4, C1d, C3, M2, M3, M6, m2)
# ---------------------------------------------------------------------------

def _op_with_reason(op, reason, status=None):
    out = dict(op)
    out["reason"] = reason
    if status:
        out["status"] = status
    return out


def _durable_journal_append(op, status):
    """MINOR-04: best-effort durable journal so intent survives abrupt kill."""
    try:
        home = _safe_home()
        if home is None:
            home = _home_resolved()
        jdir = home / ".organize_cleanup"
        jdir.mkdir(parents=True, exist_ok=True)
        jf = jdir / "undo_journal.jsonl"
        entry = dict(op) if isinstance(op, dict) else {"op": op}
        entry["status"] = status
        entry["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(jf, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=_json_default) + "\n")
    except Exception:
        pass


def _write_undo_report(result: RestoreResult) -> Optional[Path]:
    try:
        try:
            home = Path.home()
        except (RuntimeError, OSError):
            home = _home_resolved()
        base = home / ".organize_cleanup"
        base.mkdir(parents=True, exist_ok=True)
        name = "undo_report_%s_%s.json" % (
            time.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex)
        path = base / name
        payload = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "restored": result.restored,
            "skipped": result.skipped,
            "failed": result.failed,
        }
        text = json.dumps(payload, indent=2, default=_json_default) + "\n"
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(text)
        return path
    except OSError as exc:
        logging.getLogger(LOGGER_NAME).warning("undo report write failed: %s", exc)
        return None


def _manifest_roots(data) -> List[Path]:
    roots: List[Path] = []
    if not isinstance(data, dict):
        return roots
    raw = data.get("roots")
    if not isinstance(raw, list):
        return roots
    for item in raw:
        try:
            roots.append(Path(str(item)))
        except (TypeError, ValueError):
            continue
    return roots


def restore_from_manifest(manifest_path, apply=False):
    """Restore Completed operations from a manifest, in reverse order."""
    result = RestoreResult()
    try:
        raw = Path(str(manifest_path)).read_text(encoding="utf-8")
    except OSError as exc:
        raise SkipFileError("cannot read manifest: %s" % exc)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SkipFileError("invalid manifest JSON: %s" % exc)

    # MAJOR-01: read declared temp scopes so temp_cache src validation can
    # permit them separately from the accepted-root containment check.
    temp_roots_raw = data.get("temp_roots") if isinstance(data, dict) else None
    temp_roots = [str(p) for p in temp_roots_raw] if isinstance(temp_roots_raw, list) else []

    # M3a: validate manifest roots before any restore is considered.
    raw_roots = _manifest_roots(data)
    validation = validate_roots(raw_roots)
    roots = list(validation.accepted)
    ops = _extract_operations(data)
    to_restore = [op for op in ops
                  if str(op.get("status", "")) == STATUS_COMPLETED]
    to_restore.reverse()

    if not roots:
        for op in to_restore:
            result.skipped.append(
                _op_with_reason(op, "manifest roots invalid", status=STATUS_SKIPPED))
        if apply:
            _write_undo_report(result)
        return result

    try:
        for op in to_restore:
            try:
                src = Path(str(op.get("source")))
                dst = Path(str(op.get("destination")))
            except (TypeError, ValueError) as exc:
                result.skipped.append(
                    _op_with_reason(op, "invalid paths: %s" % exc,
                                    status=STATUS_SKIPPED))
                continue

            # MAJOR-01: temp_cache src may live outside accepted roots but
            # inside a declared temp_root. Non-temp_cache ops still require
            # src inside accepted roots. dst (quarantine) always accepted only.
            if op.get("action_type") == "temp_cache":
                src_scope = list(roots) + [
                    Path(p) for p in temp_roots
                    if not _is_forbidden_temp_root(Path(p))
                    and not _has_symlink_in_chain(Path(p))
                ]
            else:
                src_scope = list(roots)
            if not any(_within(src, r) for r in src_scope):
                result.skipped.append(
                    _op_with_reason(op, "restore target outside manifest roots",
                                    status=STATUS_SKIPPED))
                continue
            if not any(_within(dst, r) for r in roots):
                result.skipped.append(
                    _op_with_reason(op, "source outside manifest roots",
                                    status=STATUS_SKIPPED))
                continue

            # C1d: symlink ancestor checks on both sides.
            src_root = _matching_root(src, roots)
            dst_root = _matching_root(dst, roots)
            if src_root is not None and _has_symlink_ancestor(src, stop_at=src_root):
                result.skipped.append(
                    _op_with_reason(op, "source has symlink ancestor",
                                    status=STATUS_SKIPPED))
                continue
            if dst_root is not None and _has_symlink_ancestor(dst, stop_at=dst_root):
                result.skipped.append(
                    _op_with_reason(op, "destination has symlink ancestor",
                                    status=STATUS_SKIPPED))
                continue

            # M2: protected nested targets and leaf symlinks must be rejected.
            # A wide permitted root (e.g. user home) is NOT sufficient -- a
            # doctor'd manifest can steer a restore into ~/AppData (SC-12/SC-22).
            # A symlinked leaf dst would be hash-followed while os.rename
            # renames the leaf, leaving the actual file stranded (SC-18).
            if is_protected_path(str(src)):
                # Narrow temp_cache exception (SC-15): the ONLY action type permitted
                # to restore into a protected path. Two conditions must hold:
                #   1) the manifest op was recorded with action_type == "temp_cache"
                #   2) the target src is NOT inside a hard OS-protected root
                #      (_is_forbidden_temp_root rejects Windows/Program Files/Program
                #      Data/etc.; permits explicitly-configured AppData subtrees)
                # Plus a mirror of the wave-5 C1 full-chain symlink check for temp
                # restores, since src may live outside the manifest roots.
                is_temp_cache = op.get("action_type") == "temp_cache"
                if not is_temp_cache or _is_forbidden_temp_root(src):
                    result.skipped.append(
                        _op_with_reason(op, "protected source path",
                                        status=STATUS_SKIPPED))
                    continue
                if _has_symlink_in_chain(src):
                    result.skipped.append(
                        _op_with_reason(op, "temp restore src has symlink in ancestor chain",
                                        status=STATUS_SKIPPED))
                    continue
            if is_protected_path(str(dst)):
                result.skipped.append(
                    _op_with_reason(op, "protected destination path",
                                    status=STATUS_SKIPPED))
                continue
            if _is_symlink_or_reparse(src):
                result.skipped.append(
                    _op_with_reason(op, "source leaf is symlink/reparse",
                                    status=STATUS_SKIPPED))
                continue
            if _is_symlink_or_reparse(dst):
                result.skipped.append(
                    _op_with_reason(op, "destination leaf is symlink/reparse",
                                    status=STATUS_SKIPPED))
                continue

            try:
                dst_exists = dst.exists()
            except OSError as exc:
                result.skipped.append(
                    _op_with_reason(op, "stat failed: %s" % exc,
                                    status=STATUS_SKIPPED))
                continue
            if not dst_exists:
                result.skipped.append(
                    _op_with_reason(op, "moved file missing",
                                    status=STATUS_SKIPPED))
                continue
            try:
                src_free = not src.exists()
            except OSError as exc:
                result.skipped.append(
                    _op_with_reason(op, "stat failed: %s" % exc,
                                    status=STATUS_SKIPPED))
                continue
            if not src_free:
                result.skipped.append(
                    _op_with_reason(op, "original path occupied",
                                    status=STATUS_SKIPPED))
                continue

            try:
                if dst.is_dir():
                    entries = list(dst.iterdir())
                    if entries:
                        result.skipped.append(
                            _op_with_reason(op, "folder no longer empty",
                                            status=STATUS_SKIPPED))
                        continue
                else:
                    # M3b: require sha256 and size for file restores.
                    sha = op.get("sha256")
                    size = op.get("size")
                    if not sha or size is None:
                        result.skipped.append(
                            _op_with_reason(op,
                                            "manifest missing sha256 or size",
                                            status=STATUS_SKIPPED))
                        continue
                    try:
                        if hash_file_stable(dst) != sha:
                            result.skipped.append(
                                _op_with_reason(op, "hash mismatch",
                                                status=STATUS_SKIPPED))
                            continue
                    except SkipFileError as exc:
                        result.skipped.append(
                            _op_with_reason(op, "hash failed: %s" % exc,
                                            status=STATUS_SKIPPED))
                        continue
                    try:
                        if dst.stat().st_size != size:
                            result.skipped.append(
                                _op_with_reason(op, "size mismatch",
                                                status=STATUS_SKIPPED))
                            continue
                    except OSError as exc:
                        result.skipped.append(
                            _op_with_reason(op, "stat failed: %s" % exc,
                                            status=STATUS_SKIPPED))
                        continue
            except OSError as exc:
                result.skipped.append(
                    _op_with_reason(op, "inspect failed: %s" % exc,
                                    status=STATUS_SKIPPED))
                continue

            if not apply:
                result.would_restore.append(op)
                result.skipped.append(
                    _op_with_reason(op, "dry-run preview",
                                    status=STATUS_SKIPPED))
                continue

            # POSIX restore refused outright in v0.1.
            if os.name != "nt":
                result.skipped.append(
                    _op_with_reason(op,
                                    "POSIX moves not yet supported in v0.1",
                                    status=STATUS_SKIPPED))
                continue

            try:
                src.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                result.failed.append(
                    _op_with_reason(op, "parent create failed: %s" % exc,
                                    status=STATUS_FAILED))
                continue

            # m2: pre-append a Pending record BEFORE os.rename so that an
            # interrupt landing between rename success and record finalisation
            # cannot lose a completed restoration. The record is downgraded
            # to Reversed on success, to Failed on OSError, or (if interrupted
            # mid-rename) to Failed with reason "outcome unknown".
            record = dict(op)
            record["status"] = STATUS_PENDING
            result.restored.append(record)
            _durable_journal_append(op, STATUS_PENDING)
            try:
                os.rename(str(dst), str(src))
                record["status"] = STATUS_REVERSED
                record.pop("reason", None)
                _durable_journal_append(op, STATUS_REVERSED)
            except OSError as exc:
                # Roll back the pre-appended record and reclassify.
                try:
                    idx = next(i for i, r in enumerate(result.restored)
                               if r is record)
                    del result.restored[idx]
                except StopIteration:
                    pass
                if getattr(exc, "errno", None) == errno.EXDEV:
                    result.skipped.append(
                        _op_with_reason(op, "cross-FS on restore",
                                        status=STATUS_SKIPPED))
                else:
                    result.failed.append(
                        _op_with_reason(op, "rename failed: %s" % exc,
                                        status=STATUS_FAILED))
                continue
            except KeyboardInterrupt:
                # Interrupt during/after rename: mark outcome as unknown and
                # re-raise so the outer handler records the report.
                if record.get("status") == STATUS_PENDING:
                    record["status"] = STATUS_FAILED
                    record["reason"] = "interrupted during rename; outcome unknown"
                raise
    except KeyboardInterrupt:
        # M6: persist whatever we have before propagating the interrupt.
        if apply:
            _write_undo_report(result)
        raise

    if apply:
        _write_undo_report(result)
    return result


# ---------------------------------------------------------------------------
# Reports (SC-19, SC-20; M2, m1)
# ---------------------------------------------------------------------------

def _csv_neutralize(value):
    s = "" if value is None else str(value)
    if not s:
        return s
    # m1: strip CR and LF prefixes as well so "\r=1+1" cannot bypass the
    # formula-injection guard (SC-20).
    stripped = s.lstrip(" \t\r\n")
    if stripped and stripped[0] in "=+-@":
        return "'" + s
    return s


def _html_escape(value) -> str:
    s = "" if value is None else str(value)
    return (s.replace("&", "&amp;")
             .replace("<", "&lt;")
             .replace(">", "&gt;")
             .replace('"', "&quot;"))


def _write_csv_report(output_dir: Path, run_id: str, actions) -> List[Path]:
    fields = ["action_id", "action_type", "source", "destination",
              "size", "mtime", "sha256", "reason", "status", "error"]
    targets = [Path(output_dir) / ("report_%s.csv" % run_id),
               Path(output_dir) / ("%s.csv" % DEFAULT_REPORT_NAME)]
    written: List[Path] = []
    for path in targets:
        try:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                for a in actions:
                    row = a.to_dict() if hasattr(a, "to_dict") else dict(a)
                    safe_row = {k: _csv_neutralize(row.get(k)) for k in fields}
                    writer.writerow(safe_row)
            written.append(path)
        except OSError as exc:
            logging.getLogger(LOGGER_NAME).warning(
                "csv report write failed: %s", exc)
    return written


def _write_html_report(output_dir: Path, run_id: str, actions) -> List[Path]:
    row_fields = ("action_id", "action_type", "source", "destination",
                  "status", "reason", "error")
    rows = []
    for a in actions:
        row = a.to_dict() if hasattr(a, "to_dict") else dict(a)
        rows.append("<tr>" + "".join(
            "<td>%s</td>" % _html_escape(row.get(k, "")) for k in row_fields
        ) + "</tr>")
    html = (
        "<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
        "<title>SafeFileOrganizer Report</title>\n"
        "<style>body{font-family:sans-serif;margin:1em}"
        "table{border-collapse:collapse}"
        "td,th{border:1px solid #ccc;padding:4px 8px;vertical-align:top}"
        "th{background:#eee}</style></head><body>\n"
        "<h1>SafeFileOrganizer Report</h1>\n"
        "<p>Run ID: %s<br>Generated: %s</p>\n"
        "<table>\n<tr><th>ID</th><th>Type</th><th>Source</th>"
        "<th>Destination</th><th>Status</th><th>Reason</th><th>Error</th></tr>\n"
        "%s\n</table>\n</body></html>\n"
    ) % (_html_escape(run_id),
         _html_escape(time.strftime("%Y-%m-%d %H:%M:%S")),
         "\n".join(rows))
    targets = [Path(output_dir) / ("report_%s.html" % run_id),
               Path(output_dir) / ("%s.html" % DEFAULT_REPORT_NAME)]
    written: List[Path] = []
    for path in targets:
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(html)
            written.append(path)
        except OSError as exc:
            logging.getLogger(LOGGER_NAME).warning(
                "html report write failed: %s", exc)
    return written


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def _setup_logger(log_path: Path) -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    global _LOG_OK
    _LOG_OK = True
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        _LOG_OK = False
    try:
        file_handler = logging.FileHandler(str(log_path), mode="a",
                                           encoding="utf-8", delay=False)
        file_handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(file_handler)
    except OSError:
        _LOG_OK = False
    stream = logging.StreamHandler(stream=sys.stderr)
    stream.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    logger.addHandler(stream)
    return logger


def _close_logger(logger: logging.Logger) -> None:
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def _plan_actions(cfg, accepted_roots, logger, next_id):
    """Build the full planned-action list. Pure planning; no mutations."""
    include_hidden = bool(cfg.get("include_hidden", False))
    mapping = cfg.get("folder_mapping") or DEFAULT_FOLDER_MAPPING
    chunk_size = int(cfg.get("hash_chunk_size", DEFAULT_CHUNK_SIZE))
    excludes = list(cfg.get("excludes") or [])
    empty_enabled = bool(cfg.get("empty_folders", {}).get("enabled", True))
    junk_patterns = list(cfg.get("configured_junk") or [])
    temp_paths = list((cfg.get("temp") or {}).get("paths") or [])

    run_stamp = time.strftime("%Y%m%d_%H%M%S")
    planned_dests = set()
    review_folder_by_root: dict = {}

    def reserve(dest: Path) -> Path:
        candidate = dest
        i = 0
        while True:
            if _norm(candidate) not in planned_dests and not candidate.exists():
                planned_dests.add(_norm(candidate))
                return candidate
            i += 1
            if i > MAX_SUFFIX_ATTEMPTS:
                planned_dests.add(_norm(candidate))
                return candidate
            candidate = _suffix_variant(dest, i)

    def get_review(root: Path) -> Path:
        if root in review_folder_by_root:
            return review_folder_by_root[root]
        base = root / (REVIEW_PREFIX + run_stamp)
        i = 1
        candidate = base
        while candidate.exists():
            candidate = root / ("%s%s_%d" % (REVIEW_PREFIX, run_stamp, i))
            i += 1
        review_folder_by_root[root] = candidate
        return candidate

    actions: List[PlannedAction] = []

    for root in accepted_roots:
        walk = walk_root(root, include_hidden=include_hidden, excludes=excludes)
        review = get_review(root)

        # 1) Duplicates (Q2: per-root; recursive scan)
        groups = find_duplicate_groups(walk.files, chunk_size=chunk_size)
        planned_dup: set = set()
        for group in groups:
            try:
                winner, losers = select_duplicate_winner(
                    group.paths, root, mapping=mapping, temp_dirs=temp_paths)
            except ValueError:
                continue
            for loser in losers:
                try:
                    st = loser.stat()
                except OSError as exc:
                    logger.warning("stat failed for duplicate %s: %s",
                                   loser, exc)
                    continue
                try:
                    rel = loser.relative_to(root)
                except ValueError:
                    rel = Path(loser.name)
                dest = reserve(review / "Duplicates" / rel)
                planned_dup.add(_norm(loser))
                actions.append(PlannedAction(
                    action_id=next(next_id),
                    action_type="duplicate",
                    source=str(loser),
                    destination=str(dest),
                    size=st.st_size,
                    mtime=st.st_mtime,
                    sha256=group.sha256,
                    reason="duplicate of %s" % winner,
                    status=STATUS_PLANNED))

        # 2) Configured junk (recursive; skip if already planned)
        planned_junk: set = set()
        if junk_patterns:
            for f in walk.files:
                if _norm(f) in planned_dup:
                    continue
                if not _matches_pattern(f.name, junk_patterns):
                    continue
                try:
                    st = f.stat()
                    digest = hash_file_stable(f, chunk_size=chunk_size)
                except (OSError, SkipFileError) as exc:
                    logger.info("skip junk hashing for %s: %s", f, exc)
                    continue
                try:
                    rel = f.relative_to(root)
                except ValueError:
                    rel = Path(f.name)
                dest = reserve(review / "Configured_Junk" / rel)
                planned_junk.add(_norm(f))
                actions.append(PlannedAction(
                    action_id=next(next_id),
                    action_type="configured_junk",
                    source=str(f),
                    destination=str(dest),
                    size=st.st_size,
                    mtime=st.st_mtime,
                    sha256=digest,
                    reason="matches configured junk pattern",
                    status=STATUS_PLANNED))

        # 3) Organize (Q1: top-level only; skip already-planned)
        for entry in walk.files:
            try:
                if entry.parent != root:
                    continue
            except Exception:
                continue
            if _norm(entry) in planned_dup or _norm(entry) in planned_junk:
                continue
            category = classify_file(entry, mapping)
            try:
                st = entry.stat()
            except OSError as exc:
                logger.warning("stat failed for %s: %s", entry, exc)
                continue
            try:
                digest = hash_file_stable(entry, chunk_size=chunk_size)
            except SkipFileError as exc:
                actions.append(PlannedAction(
                    action_id=next(next_id),
                    action_type="organize",
                    source=str(entry),
                    destination=str(entry.parent / category / entry.name),
                    size=st.st_size,
                    mtime=st.st_mtime,
                    sha256=None,
                    reason="hash failed: %s" % exc,
                    status=STATUS_SKIPPED,
                    error=str(exc)))
                continue
            dest = reserve(root / category / entry.name)
            actions.append(PlannedAction(
                action_id=next(next_id),
                action_type="organize",
                source=str(entry),
                destination=str(dest),
                size=st.st_size,
                mtime=st.st_mtime,
                sha256=digest,
                reason="classify -> %s" % category,
                status=STATUS_PLANNED))

        # 4) Empty folders (Q4)
        if empty_enabled:
            empty_dirs = find_empty_dirs(root, include_hidden=include_hidden,
                                          excludes=excludes,
                                          category_names=set(mapping.keys()) | {"Other"})
            for d in empty_dirs:
                try:
                    rel = d.relative_to(root)
                except ValueError:
                    rel = Path(d.name)
                dest = reserve(review / "Empty_Folders" / rel)
                actions.append(PlannedAction(
                    action_id=next(next_id),
                    action_type="empty_folder",
                    source=str(d),
                    destination=str(dest),
                    size=None,
                    mtime=None,
                    sha256=None,
                    reason="empty folder",
                    status=STATUS_PLANNED))

    # 5) Temp/cache (Q3: disabled by default; only runs when enabled)
    temp_cfg = cfg.get("temp") or {}
    if temp_cfg.get("enabled"):
        temp_paths = list(temp_cfg.get("paths") or [])
        patterns = list(temp_cfg.get("patterns") or [])
        age_days = temp_cfg.get("age_days", 30)
        candidates = scan_temp_candidates(temp_paths, patterns, age_days,
                                          include_hidden=include_hidden)
        if candidates and accepted_roots:
            target_root = accepted_roots[0]
            review = get_review(target_root)
            for c in candidates:
                try:
                    st = c.stat()
                    digest = hash_file_stable(c, chunk_size=chunk_size)
                except (OSError, SkipFileError) as exc:
                    logger.info("skip temp hashing for %s: %s", c, exc)
                    continue
                dest = reserve(review / "Temp_Cache" / c.name)
                actions.append(PlannedAction(
                    action_id=next(next_id),
                    action_type="temp_cache",
                    source=str(c),
                    destination=str(dest),
                    size=st.st_size,
                    mtime=st.st_mtime,
                    sha256=digest,
                    reason="temp/cache older than %s days" % age_days,
                    status=STATUS_PLANNED))

    return actions


# ---------------------------------------------------------------------------
# Command implementations
# ---------------------------------------------------------------------------

def _run_organize(args, cfg, output_dir: Path, logger: logging.Logger) -> int:
    roots = list(args.root) if args.root else list(cfg.get("roots") or [])
    if not roots:
        home = _home_resolved()
        candidate = home / "Downloads"
        if candidate.exists():
            roots = [str(candidate)]
    excludes = list(cfg.get("excludes") or [])
    # MAJOR-02: never scan our own output directory.
    try:
        excludes.append(str(Path(cfg["output_dir"])))
    except Exception:
        pass
    validation = validate_roots(roots, excludes=excludes)
    for path, reason in validation.rejected:
        logger.warning("Root rejected: %s (%s)", path, reason)
    accepted = list(validation.accepted)
    if not accepted:
        print("ERROR: no valid roots to scan", file=sys.stderr)
        return 2
    # MAJOR-02: output_dir must not overlap any accepted root.
    _out_n = _norm(Path(cfg["output_dir"]))
    for _r in accepted:
        _rn = _norm(_r)
        if _out_n == _rn or _out_n.startswith(_rn + os.sep) or _rn.startswith(_out_n + os.sep):
            print("ERROR: output_dir overlaps accepted root: %s" % _r, file=sys.stderr)
            return 2

    run_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    next_id = itertools.count(1)
    actions = _plan_actions(cfg, accepted, logger, next_id)

    print("Planned actions: %d" % len(actions))
    for a in actions[:200]:
        print("  [%s] %s -> %s" % (a.status, a.source, a.destination))
    if len(actions) > 200:
        print("  ... (%d more)" % (len(actions) - 200))

    authorized = authorize_execution(args.apply, args.yes, len(actions))
    if not authorized:
        payload = {
            "run_id": run_id,
            "mode": "dry-run",
            "roots": [str(r) for r in accepted],
            "operations": [a.to_dict() for a in actions],
        }
        manifest_path = write_manifest(output_dir, run_id, payload)
        logger.info("Dry-run manifest: %s", manifest_path)
        _csv_w = _write_csv_report(output_dir, run_id, actions)
        _html_w = _write_html_report(output_dir, run_id, actions)
        if not _LOG_OK or len(_csv_w) < 2 or len(_html_w) < 2:
            print("ERROR: one or more required outputs failed to write",
                  file=sys.stderr)
            return 1
        print("Dry-run complete. Use --apply to execute.")
        _maybe_open_report(args, output_dir)
        return 0

    # Wave-4: SC-15 semantics for temp scope -- hard OS roots forbidden but
    # explicit AppData subtrees (AppData/Local/Temp etc.) permitted.
    # Wave-5 C1: any symlink/reparse anywhere up to fs root disqualifies the
    # temp path entirely.
    all_scopes = list(accepted)
    for t in (cfg.get("temp", {}).get("paths") or []):
        try:
            tp = Path(str(t))
        except (TypeError, ValueError):
            continue
        if _is_forbidden_temp_root(tp) or _has_symlink_in_chain(tp):
            logger.warning("skipping forbidden temp path: %s", tp)
            continue
        all_scopes.append(tp)
    # MAJOR-01: record temp scopes on every apply-path manifest so restore
    # can validate temp_cache src against the same declared scope.
    _accepted_strs = {str(r) for r in accepted}
    _temp_roots_list = [str(t) for t in all_scopes if str(t) not in _accepted_strs]

    # M1: journal is a HARD precondition for movement. If it cannot be opened
    # we abort before any file is touched, still writing a manifest so SC-17
    # is preserved (the aborted attempt is recorded).
    journal_path = output_dir / ("%s%s.jsonl" % (JOURNAL_PREFIX, run_id))
    try:
        journal_handle = open(journal_path, "a", encoding="utf-8")
    except OSError as exc:
        print("ERROR: cannot open journal, movement aborted: %s" % exc,
              file=sys.stderr)
        logger.error("Journal open failed: %s", exc)
        abort_payload = {
            "run_id": run_id,
            "mode": "apply-aborted-journal-open-failure",
            "roots": [str(r) for r in accepted],
            "temp_roots": _temp_roots_list,
            "operations": [a.to_dict() for a in actions],
        }
        try:
            write_manifest(output_dir, run_id, abort_payload)
        except Exception as exc2:
            logger.error("Abort manifest write failed: %s", exc2)
        return 1

    completed = failed = skipped = 0
    updated: List[PlannedAction] = []
    journal_failure = False
    try:
        for a in actions:
            if a.status != STATUS_PLANNED:
                updated.append(a)
                if a.status == STATUS_SKIPPED:
                    skipped += 1
                elif a.status == STATUS_FAILED:
                    failed += 1
                continue
            result = apply_move_action(a, all_scopes, apply=True)
            updated.append(result)
            if result.status == STATUS_COMPLETED:
                completed += 1
                logger.info("Completed: %s -> %s",
                            result.source, result.destination)
            elif result.status == STATUS_SKIPPED:
                skipped += 1
                logger.info("Skipped: %s (%s)", result.source, result.error)
            elif result.status == STATUS_FAILED:
                failed += 1
                logger.warning("Failed: %s (%s)",
                               result.source, result.error)
            # M1: journal write is a hard postcondition for continuing. A
            # write failure finishes the current in-flight move, then aborts.
            try:
                journal_handle.write(
                    json.dumps(result.to_dict(),
                               default=_json_default) + "\n")
                journal_handle.flush()
            except OSError as exc:
                logger.error("Journal write failed, aborting movement: %s", exc)
                journal_failure = True
                break
    except KeyboardInterrupt:
        updated_ids = {id(x) for x in updated}
        for rem in actions:
            if id(rem) not in updated_ids:
                updated.append(rem)
        payload = {
            "run_id": run_id,
            "mode": "apply-interrupted",
            "roots": [str(r) for r in accepted],
            "temp_roots": _temp_roots_list,
            "operations": [a.to_dict() for a in updated],
        }
        try:
            write_manifest(output_dir, run_id, payload)
        except Exception as exc:
            logger.error("Interrupted manifest write failed: %s", exc)
        raise
    finally:
        try:
            journal_handle.close()
        except Exception:
            pass

    if journal_failure:
        # Record the aborted state so SC-17/SC-20 are satisfied.
        updated_ids = {id(x) for x in updated}
        combined = list(updated)
        for a in actions:
            if id(a) not in updated_ids:
                combined.append(a)
        payload = {
            "run_id": run_id,
            "mode": "apply-aborted-journal-write-failure",
            "roots": [str(r) for r in accepted],
            "temp_roots": _temp_roots_list,
            "operations": [a.to_dict() for a in combined],
        }
        try:
            write_manifest(output_dir, run_id, payload)
        except Exception as exc:
            logger.error("Post-abort manifest write failed: %s", exc)
        print("ERROR: journal write failed; movement aborted after "
              "current operation", file=sys.stderr)
        return 1

    payload = {
        "run_id": run_id,
        "mode": "apply",
        "roots": [str(r) for r in accepted],
        "temp_roots": _temp_roots_list,
        "operations": [a.to_dict() for a in updated],
    }
    manifest_path = write_manifest(output_dir, run_id, payload)
    logger.info("Manifest: %s", manifest_path)
    _csv_w = _write_csv_report(output_dir, run_id, updated)
    _html_w = _write_html_report(output_dir, run_id, updated)

    print("Completed: %d, Skipped: %d, Failed: %d"
          % (completed, skipped, failed))
    _maybe_open_report(args, output_dir)

    if failed or skipped:
        return 1
    if not _LOG_OK or len(_csv_w) < 2 or len(_html_w) < 2:
        print("ERROR: one or more required outputs failed to write",
              file=sys.stderr)
        return 1
    return 0


def _run_undo(args, cfg, output_dir: Path, logger: logging.Logger) -> int:
    if args.undo is None:
        print("ERROR: --undo requires a manifest path", file=sys.stderr)
        return 2
    manifest_path = Path(str(args.undo))
    if not manifest_path.exists():
        print("ERROR: manifest not found: %s" % manifest_path, file=sys.stderr)
        return 2

    planned = restore_from_manifest(manifest_path, apply=False)
    restorable = len(planned.would_restore)

    # M2: ALWAYS emit an undo-preview manifest on every --undo, even when
    # restorable==0 -- the attempt itself must be auditable (SC-20).
    run_id_preview = (time.strftime("%Y%m%d_%H%M%S")
                      + "_undo_preview_" + uuid.uuid4().hex[:8])
    preview_payload = {
        "run_id": run_id_preview,
        "mode": "undo-preview",
        "manifest_source": str(manifest_path),
        "restorable_count": restorable,
        "operations": ([dict(r) for r in planned.would_restore]
                       + [dict(r) for r in planned.skipped]
                       + [dict(r) for r in planned.failed]),
    }
    # M4: a preview-manifest write failure makes the run a failure; exit-code
    # honesty is required by SC-17 (every-run manifest) and SC-20 (no partial
    # run reported as success).
    preview_failed = False
    try:
        write_manifest(output_dir, run_id_preview, preview_payload)
    except ConfigError as exc:
        logger.error("undo preview manifest write failed: %s", exc)
        preview_failed = True

    print("Restorable operations: %d" % restorable)
    if restorable == 0:
        # M2: a manifest that could not produce any restorable operation but
        # DID produce skip/fail reasons must not silently exit 0.
        if planned.skipped or planned.failed:
            print("ERROR: nothing restorable; reasons below.", file=sys.stderr)
            for rec in planned.skipped:
                print("  SKIP: %s - %s"
                      % (rec.get("source", "<unknown>"),
                         rec.get("reason", "")),
                      file=sys.stderr)
            for rec in planned.failed:
                print("  FAIL: %s - %s"
                      % (rec.get("source", "<unknown>"),
                         rec.get("reason", "")),
                      file=sys.stderr)
            return 1
        print("Nothing to restore.")
        return 1 if (preview_failed or not _LOG_OK) else 0

    authorized = authorize_execution(args.apply, args.yes, restorable,
                                     phrase="RESTORE FILES")
    if not authorized:
        print("Dry-run complete. Use --apply to restore.")
        return 1 if (preview_failed or not _LOG_OK) else 0

    # M6: catch KeyboardInterrupt during the apply phase and report.
    try:
        result = restore_from_manifest(manifest_path, apply=True)
    except KeyboardInterrupt:
        print("Undo interrupted. Partial restore report written.",
              file=sys.stderr)
        return 1

    restored = len(result.restored)
    skipped = len(result.skipped)
    failed = len(result.failed)
    print("Restored: %d, Skipped: %d, Failed: %d"
          % (restored, skipped, failed))

    run_id = time.strftime("%Y%m%d_%H%M%S") + "_undo_" + uuid.uuid4().hex[:8]
    payload = {
        "run_id": run_id,
        "mode": "undo",
        "manifest_source": str(manifest_path),
        "operations": [r for r in result.restored]
                      + [r for r in result.skipped]
                      + [r for r in result.failed],
    }
    write_manifest(output_dir, run_id, payload)

    # M4: any skip/fail or an all-fail apply means the run is not a clean
    # success. Also, a preview-manifest write failure is itself a failure.
    if failed > 0 or skipped > 0 or (restored == 0 and restorable > 0):
        return 1
    if preview_failed:
        return 1
    if not _LOG_OK:
        return 1
    return 0


def _maybe_open_report(args, output_dir: Path) -> None:
    if not getattr(args, "open_report", False):
        return
    if os.name != "nt":
        return
    report = Path(output_dir) / ("%s.html" % DEFAULT_REPORT_NAME)
    if not report.exists():
        return
    try:
        os.startfile(str(report))
    except (OSError, AttributeError) as exc:
        logging.getLogger(LOGGER_NAME).warning("open-report failed: %s", exc)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="organize_cleanup",
        description="SafeFileOrganizer -- SAFECLI v1.0 conformant.",
    )
    parser.add_argument("--root", action="append", default=[],
                        help="Authorized scan root (repeat for multiple).")
    parser.add_argument("--config", default=None,
                        help="Path to config.json (defaults beside this file).")
    parser.add_argument("--apply", action="store_true",
                        help="Perform moves (default is dry-run).")
    parser.add_argument("--yes", action="store_true",
                        help="Skip confirmation phrase (requires --apply).")
    parser.add_argument("--undo", default=None, metavar="MANIFEST",
                        help="Restore from the given manifest path.")
    parser.add_argument("--open-report", dest="open_report", action="store_true",
                        help="Open the generated HTML report (Windows only).")
    parser.add_argument("--output-dir", dest="output_dir", default=None,
                        help="Override output directory (must resolve under home).")
    return parser


def main(argv=None):
    """Programmatic entry point. Returns an integer exit code."""
    if argv is None:
        argv = sys.argv[1:]
    try:
        parser = _build_arg_parser()
        args = parser.parse_args(list(argv))
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        try:
            return int(code)
        except (TypeError, ValueError):
            return 2

    if args.yes and not args.apply:
        print("ERROR: --yes requires --apply", file=sys.stderr)
        return 2

    # M1: when no --config was passed, resolve the shipped config.json so
    # normal execution actually reads it. load_and_validate_config(None)
    # still returns defaults, preserving test_defaults_are_conservative.
    effective_config = args.config
    if effective_config is None:
        default_path = Path(__file__).resolve().parent / "config.json"
        if default_path.is_file():
            effective_config = str(default_path)

    try:
        cfg = load_and_validate_config(effective_config)
    except ConfigError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2

    if args.output_dir:
        try:
            override = _validate_output_path(args.output_dir, "output_dir")
        except ConfigError as exc:
            print("ERROR: %s" % exc, file=sys.stderr)
            return 2
        cfg["output_dir"] = str(override)
        cfg["log_path"] = str(override / LOG_FILENAME)

    output_dir = Path(cfg["output_dir"])
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print("ERROR: cannot create output dir: %s" % exc, file=sys.stderr)
        return 2

    log_path = Path(cfg.get("log_path") or (output_dir / LOG_FILENAME))
    logger = _setup_logger(log_path)
    try:
        if args.undo is not None:
            return _run_undo(args, cfg, output_dir, logger)
        return _run_organize(args, cfg, output_dir, logger)
    except UsageError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:
        logger.exception("Unhandled error: %s", exc)
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    finally:
        _close_logger(logger)


if __name__ == "__main__":
    sys.exit(main())