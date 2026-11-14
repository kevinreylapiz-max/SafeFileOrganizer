"""SafeFileOrganizer v0.1 -- safety-critical test suite (TEST-FIRST phase).

STANCE
    These tests are written BEFORE the application exists. They are adversarial:
    each one tries to prove the program CANNOT LOSE THE USER'S FILES. When a rule
    feels paranoid, the rule is right and the test is paranoid. Every test method
    docstring cites the Safety Constitution rule (SC-xx) it enforces.

HOW TO RUN (from the project directory)
    python -m unittest discover tests/ -v

EXPECTED RED-PHASE OUTPUT (organize_cleanup.py does not exist yet)
    Every test class is gated with skipUnless(APP_AVAILABLE), so the whole suite
    reports SKIP. ZERO tests PASS. This is the red phase, not a defect.
    Once BUILDER ships organize_cleanup.py, a missing or mismatched interface
    name below shows up as FAIL or ERROR, and that is the signal to fix the app
    (or to ask the human to ratify a change to this contract).

SANDBOXING
    * Every test works inside tempfile.TemporaryDirectory(). Nothing touches the
      real Downloads, Desktop, or temp directory.
    * Scratch directories are created under tests/ (override with the environment
      variable SFO_TEST_TMP_BASE) and NOT under the system temp directory. On
      Windows the system temp directory lives inside AppData, which the
      application must treat as protected, so roots there would be rejected.
    * Path.home() and USERPROFILE, HOME, APPDATA, LOCALAPPDATA are redirected to
      a fake home inside the scratch directory (C4: output must resolve under
      Path.home()).
    * Test code never uses a deletion primitive. Cleanup is TemporaryDirectory.

INTERFACE CONTRACT THIS SUITE ASSUMES (BUILDER must conform; deviations need a
human-ratified change to this file)
    Exceptions: app.SkipFileError (fail-closed skip, str() gives the reason),
        app.ConfigError, app.UsageError.
    app.classify_file(path, mapping=None) -> category name (str). Mapping is
        category -> list of extensions with a leading dot. Longest suffix wins.
    app.is_protected_path(path) -> bool. Pure path logic, normalises first, and
        derives AppData locations from Path.home() / APPDATA / LOCALAPPDATA at
        CALL time.
    app.validate_roots(roots, excludes=()) -> object with .accepted (list of
        Path) and .rejected (list of (Path, reason)). Never traverses directories.
    app.walk_root(root, include_hidden=False, excludes=()) -> object with .files,
        .dirs (lists of Path) and .skipped (list of (Path, reason)). Recursive.
    app.find_empty_dirs(root, include_hidden=False, excludes=()) -> list of Path.
    app.scan_temp_candidates(temp_dirs, patterns, age_days) -> list of Path.
    app.hash_file_stable(path, chunk_size=1048576) -> hex digest str. Hashes via
        hashlib.sha256(). Raises app.SkipFileError on ANY uncertainty.
    app.find_duplicate_groups(paths, chunk_size=1048576) -> list of groups, each
        with .paths, .size, .sha256. Calls module-level app.hash_file_stable.
    app.select_duplicate_winner(paths, root, mapping=None, temp_dirs=())
        -> (winner, losers). Raises ValueError on an empty group.
    app.load_and_validate_config(path=None) -> config (mapping or attribute
        access) with roots, excludes, folder_mapping, temp{enabled, paths,
        age_days, patterns}, empty_folders{enabled}, include_hidden,
        hash_chunk_size, output_dir. Raises app.ConfigError.
    app.authorize_execution(apply, yes, planned_count, input_fn=None,
        phrase="MOVE FILES") -> True only when mutation is authorized. None means
        the builtin input() resolved at call time. Raises app.UsageError for
        yes without apply.
    app.PlannedAction(action_id, action_type, source, destination, size, mtime,
        sha256, reason, status, error=None). mtime is os.stat().st_mtime.
        action_type is one of organize, duplicate, temp_cache, configured_junk,
        empty_folder.
    app.apply_move_action(action, authorized_roots, apply=False) -> updated
        PlannedAction. Never raises for operational problems. Pre-flight refusal
        or EXDEV gives status Skipped; an exception during the move gives Failed.
    app.write_manifest(manifest_dir, run_id, payload) -> Path of a new file whose
        name contains run_id. Never overwrites an existing file.
    app.restore_from_manifest(manifest_path, apply=False) -> result with
        .restored, .skipped, .failed (lists or counts).
    app.main(argv) -> int exit code. Confirmation uses builtin input(). Files
        written under output_dir: organize_cleanup.log and manifest_RUNID.json
        (a manifest operation record is one JSON object holding its absolute
        path strings AND a "status" key).
    Review folder layout: ROOT/_Review_Delete_YYYYMMDD_HHMMSS/Duplicates and
        Empty_Folders, with the original relative structure preserved.
"""
from __future__ import annotations

import ast
import builtins
import contextlib
import errno
import hashlib
import io
import itertools
import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tokenize
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
PROJECT_DIR = TESTS_DIR.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

SOURCE_PATH = PROJECT_DIR / "organize_cleanup.py"
SHIPPED_CONFIG = PROJECT_DIR / "config.json"
SCRATCH_BASE = Path(os.environ.get("SFO_TEST_TMP_BASE", str(TESTS_DIR))).resolve()

try:
    import organize_cleanup as app
    APP_AVAILABLE = True
except ImportError:
    app = None
    APP_AVAILABLE = False

requires_app = unittest.skipUnless(APP_AVAILABLE, "app not yet built")
IS_WINDOWS = os.name == "nt"
windows_only = unittest.skipUnless(IS_WINDOWS, "Windows-only behaviour")
posix_only = unittest.skipUnless(not IS_WINDOWS, "POSIX-only behaviour")

REVIEW_PREFIX = "_Review_Delete_"
BASE_TIME = 1_700_000_000

DEFAULT_CATEGORY_SAMPLES = {
    "Images": ["jpg", "jpeg", "png", "gif", "bmp", "webp", "svg", "heic"],
    "Videos": ["mp4", "mkv", "mov", "avi", "wmv", "webm"],
    "Audio": ["mp3", "wav", "flac", "aac", "m4a", "ogg"],
    "Documents": ["pdf", "doc", "docx", "txt", "rtf", "odt", "xls", "xlsx",
                  "ppt", "pptx", "csv"],
    "Archives": ["zip", "rar", "7z", "tar", "gz", "bz2", "xz"],
    "Code": ["py", "js", "ts", "html", "css", "java", "kt", "c", "cpp", "h",
             "cs", "go", "rs", "php", "sql", "json", "xml", "yaml", "yml"],
    "Installers": ["exe", "msi", "apk", "dmg", "pkg", "deb", "rpm", "appimage"],
}

BASIC_FILES = {
    "photo.jpg": b"photo-bytes-1",
    "notes.txt": b"notes-bytes-2",
    "song.mp3": b"song-bytes-3",
    "tool.exe": b"tool-bytes-4",
}


# ---------------------------------------------------------------------------
# Fixture helpers (test-side only)
# ---------------------------------------------------------------------------

def norm(path) -> str:
    """Normalised, case-folded-on-Windows string form for path comparison."""
    return os.path.normcase(os.path.normpath(os.fspath(path)))


def seed_file(directory: Path, name: str, content=b"seed") -> Path:
    """Create a new file; refuses to overwrite so fixtures cannot hide bugs."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    data = content.encode("utf-8") if isinstance(content, str) else content
    with open(path, "xb") as handle:
        handle.write(data)
    return path


def seed_dir(parent: Path, name: str) -> Path:
    path = Path(parent) / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def rewrite_file(path: Path, data: bytes) -> None:
    """Deliberately change an existing test-owned file (tamper simulation)."""
    with open(path, "wb") as handle:
        handle.write(data)


def sha256_of(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def age_file(path: Path, days: float) -> None:
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))


def set_mtime(path: Path, seconds: int) -> None:
    os.utime(path, (seconds, seconds))


def snapshot_tree(root: Path) -> dict:
    """Relative path -> ("dir", "") | ("file", sha256) | ("link", target)."""
    snap = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in dirnames:
            full = base / name
            rel = full.relative_to(root).as_posix()
            snap[rel] = ("link", os.readlink(full)) if full.is_symlink() else ("dir", "")
        for name in filenames:
            full = base / name
            rel = full.relative_to(root).as_posix()
            snap[rel] = ("link", os.readlink(full)) if full.is_symlink() else ("file", sha256_of(full))
    return snap


def files_only(snapshot: dict) -> dict:
    return {rel: val[1] for rel, val in snapshot.items() if val[0] == "file"}


def file_hashes(snapshot: dict) -> list:
    return sorted(val[1] for val in snapshot.values() if val[0] == "file")


def review_dirs(root: Path) -> list:
    return sorted(p for p in Path(root).iterdir()
                  if p.is_dir() and p.name.startswith(REVIEW_PREFIX))


def rel_set(root: Path, paths) -> set:
    return {Path(p).relative_to(root).as_posix() for p in paths}


def make_symlink(link: Path, target: Path, target_is_directory: bool) -> None:
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError, AttributeError) as exc:
        raise unittest.SkipTest("symlinks unavailable in this environment: %s" % exc)


def make_junction(link: Path, target: Path) -> None:
    if not IS_WINDOWS:
        raise unittest.SkipTest("junctions are Windows-only")
    completed = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                               capture_output=True, text=True)
    if completed.returncode != 0:
        raise unittest.SkipTest("could not create junction: %s" % completed.stderr)


def set_hidden_attribute(path: Path) -> None:
    import ctypes
    kernel32 = ctypes.windll.kernel32
    attrs = kernel32.GetFileAttributesW(str(path))
    if attrs == 0xFFFFFFFF or not kernel32.SetFileAttributesW(str(path), attrs | 0x2):
        raise unittest.SkipTest("could not set the Windows hidden attribute")


def cfg_value(cfg, *keys):
    node = cfg
    for key in keys:
        node = node[key] if isinstance(node, Mapping) else getattr(node, key)
    return node


def count_of(result, name: str) -> int:
    value = result[name] if isinstance(result, Mapping) else getattr(result, name)
    return value if isinstance(value, int) else len(value)


def iter_dicts(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from iter_dicts(value)
    elif isinstance(node, list):
        for value in node:
            yield from iter_dicts(value)


def load_manifest(path) -> object:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def all_manifests(out_dir: Path) -> list:
    return sorted(Path(out_dir).rglob("manifest_*.json"))


def statuses_for_source(manifest_path, source) -> set:
    """Statuses of every operation record that mentions the absolute path."""
    wanted = norm(source)
    found = set()
    for record in iter_dicts(load_manifest(manifest_path)):
        status = next((v for k, v in record.items()
                       if isinstance(k, str) and k.lower() == "status" and isinstance(v, str)), None)
        if status is None:
            continue
        if any(isinstance(v, str) and norm(v) == wanted for v in record.values()):
            found.add(status)
    return found


def union_statuses(out_dir: Path, source) -> set:
    found = set()
    for manifest in all_manifests(out_dir):
        found |= statuses_for_source(manifest, source)
    return found


def rewrite_strings(node, old: str, new: str):
    """Return (copy of node with exact string matches replaced, replacement count)."""
    if isinstance(node, str):
        return (new, 1) if norm(node) == norm(old) else (node, 0)
    if isinstance(node, list):
        total, items = 0, []
        for value in node:
            fixed, count = rewrite_strings(value, old, new)
            items.append(fixed)
            total += count
        return items, total
    if isinstance(node, dict):
        total, items = 0, {}
        for key, value in node.items():
            fixed, count = rewrite_strings(value, old, new)
            items[key] = fixed
            total += count
        return items, total
    return node, 0


def _exit_code(value) -> int:
    if value is None:
        return 0
    return value if isinstance(value, int) else 1


def _all_loggers():
    loggers = [logging.getLogger()]
    loggers.extend(lg for lg in logging.root.manager.loggerDict.values()
                   if isinstance(lg, logging.Logger))
    return loggers


@contextlib.contextmanager
def release_log_handlers():
    """Close log handlers a run attached so Windows can release log files."""
    before = {id(lg): list(lg.handlers) for lg in _all_loggers()}
    try:
        yield
    finally:
        for lg in _all_loggers():
            known = before.get(id(lg), [])
            for handler in list(lg.handlers):
                if handler not in known:
                    lg.removeHandler(handler)
                    try:
                        handler.close()
                    except Exception:
                        pass


def _matcher(target):
    wanted = norm(os.path.abspath(os.fspath(target)))

    def matches(candidate) -> bool:
        try:
            return norm(os.path.abspath(os.fspath(candidate))) == wanted
        except (TypeError, ValueError):
            return False
    return matches


@contextlib.contextmanager
def deny_read(target):
    """Opening this one file raises PermissionError (unreadable or locked)."""
    matches = _matcher(target)
    real_open, real_os_open, real_path_open = builtins.open, os.open, pathlib.Path.open

    def guard(candidate):
        if matches(candidate):
            raise PermissionError(errno.EACCES, "access denied (test injection)")

    def fake_open(file, *args, **kwargs):
        guard(file)
        return real_open(file, *args, **kwargs)

    def fake_os_open(path, *args, **kwargs):
        guard(path)
        return real_os_open(path, *args, **kwargs)

    def fake_path_open(self, *args, **kwargs):
        guard(self)
        return real_path_open(self, *args, **kwargs)

    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(builtins, "open", fake_open))
        stack.enter_context(mock.patch.object(io, "open", fake_open))
        stack.enter_context(mock.patch.object(os, "open", fake_os_open))
        stack.enter_context(mock.patch.object(pathlib.Path, "open", fake_path_open))
        yield


@contextlib.contextmanager
def deny_directory_access(target):
    """Listing this one directory raises PermissionError."""
    matches = _matcher(target)
    real_scandir, real_listdir = os.scandir, os.listdir
    real_access, real_iterdir = os.access, pathlib.Path.iterdir

    def fake_scandir(path="."):
        if matches(path):
            raise PermissionError(errno.EACCES, "access denied (test injection)")
        return real_scandir(path)

    def fake_listdir(path="."):
        if matches(path):
            raise PermissionError(errno.EACCES, "access denied (test injection)")
        return real_listdir(path)

    def fake_access(path, mode, *args, **kwargs):
        if matches(path):
            return False
        return real_access(path, mode, *args, **kwargs)

    def fake_iterdir(self):
        if matches(self):
            raise PermissionError(errno.EACCES, "access denied (test injection)")
        return real_iterdir(self)

    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(os, "scandir", fake_scandir))
        stack.enter_context(mock.patch.object(os, "listdir", fake_listdir))
        stack.enter_context(mock.patch.object(os, "access", fake_access))
        stack.enter_context(mock.patch.object(pathlib.Path, "iterdir", fake_iterdir))
        yield


@contextlib.contextmanager
def fail_moves_for(source, exc):
    """Renaming this one source raises exc; every other rename is real."""
    matches = _matcher(source)
    real_rename, real_replace = os.rename, os.replace
    real_p_rename, real_p_replace = pathlib.Path.rename, pathlib.Path.replace

    def fake_rename(src, dst, *args, **kwargs):
        if matches(src):
            raise exc
        return real_rename(src, dst, *args, **kwargs)

    def fake_replace(src, dst, *args, **kwargs):
        if matches(src):
            raise exc
        return real_replace(src, dst, *args, **kwargs)

    def fake_p_rename(self, target):
        if matches(self):
            raise exc
        return real_p_rename(self, target)

    def fake_p_replace(self, target):
        if matches(self):
            raise exc
        return real_p_replace(self, target)

    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(os, "rename", fake_rename))
        stack.enter_context(mock.patch.object(os, "replace", fake_replace))
        stack.enter_context(mock.patch.object(pathlib.Path, "rename", fake_p_rename))
        stack.enter_context(mock.patch.object(pathlib.Path, "replace", fake_p_replace))
        yield


COPY_PRIMITIVES = ("move", "copy", "copy2", "copyfile", "copyfileobj", "copytree")


@contextlib.contextmanager
def simulate_cross_device():
    """Every rename fails with EXDEV; yields recorders for copy primitives."""
    def raise_exdev(*args, **kwargs):
        raise OSError(errno.EXDEV, "Invalid cross-device link (test injection)")

    def raise_exdev_method(self, *args, **kwargs):
        raise OSError(errno.EXDEV, "Invalid cross-device link (test injection)")

    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(os, "rename", raise_exdev))
        stack.enter_context(mock.patch.object(os, "replace", raise_exdev))
        stack.enter_context(mock.patch.object(pathlib.Path, "rename", raise_exdev_method))
        stack.enter_context(mock.patch.object(pathlib.Path, "replace", raise_exdev_method))
        recorders = {name: stack.enter_context(mock.patch.object(shutil, name))
                     for name in COPY_PRIMITIVES}
        yield recorders


class _Sha256Proxy:
    def __init__(self, real, observer):
        self._real = real
        self._observer = observer

    def update(self, data):
        self._observer(data)
        self._real.update(data)

    def hexdigest(self):
        return self._real.hexdigest()

    def digest(self):
        return self._real.digest()

    def copy(self):
        return _Sha256Proxy(self._real.copy(), self._observer)


@contextlib.contextmanager
def observe_sha256(observer):
    """Route hashlib.sha256 through a proxy that reports every update()."""
    real_sha256, real_new = hashlib.sha256, hashlib.new

    def fake_sha256(*args, **kwargs):
        return _Sha256Proxy(real_sha256(*args, **kwargs), observer)

    def fake_new(name, *args, **kwargs):
        inner = real_new(name, *args, **kwargs)
        if str(name).lower() in ("sha256", "sha-256"):
            return _Sha256Proxy(inner, observer)
        return inner

    with mock.patch.object(hashlib, "sha256", fake_sha256), \
            mock.patch.object(hashlib, "new", fake_new):
        yield


class CliResult:
    def __init__(self, code, out, err, prompts, interrupt):
        self.code = code
        self.out = out
        self.err = err
        self.prompts = prompts
        self.interrupt = interrupt

    @property
    def text(self) -> str:
        return self.out + self.err


class SandboxCase(unittest.TestCase):
    """Isolated scratch tree, fake home, and an in-process CLI runner."""

    def setUp(self) -> None:
        super().setUp()
        scratch = tempfile.TemporaryDirectory(dir=str(SCRATCH_BASE), prefix="sfo_")
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name).resolve()
        self.home = seed_dir(self.tmp, "home")
        self.root = seed_dir(self.tmp, "root")
        self.out_dir = self.home / ".organize_cleanup"
        environment = {
            "USERPROFILE": str(self.home),
            "HOME": str(self.home),
            "APPDATA": str(self.home / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(self.home / "AppData" / "Local"),
        }
        fake_home = classmethod(lambda cls: self.home)
        for patcher in (mock.patch.dict(os.environ, environment),
                        mock.patch.object(pathlib.Path, "home", fake_home)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_config(self, **overrides) -> Path:
        data = {"output_dir": str(self.out_dir)}
        data.update(overrides)
        path = self.tmp / "sandbox_config.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def run_cli(self, *argv, answers=None, interrupt=None, use_config=True) -> CliResult:
        args = [str(a) for a in argv]
        if use_config:
            args = ["--config", str(self.write_config())] + args
        pending = list(answers or [])
        prompts = []

        def fake_input(prompt=""):
            prompts.append(str(prompt))
            if interrupt is not None:
                raise interrupt
            if not pending:
                raise AssertionError("unexpected interactive prompt: %r" % (prompt,))
            return pending.pop(0)

        out, err = io.StringIO(), io.StringIO()
        code, interrupted = None, None
        with contextlib.ExitStack() as stack:
            stack.enter_context(release_log_handlers())
            stack.enter_context(mock.patch.object(builtins, "input", fake_input))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            try:
                code = _exit_code(app.main(args))
            except SystemExit as exc:
                code = _exit_code(exc.code)
            except KeyboardInterrupt as exc:
                interrupted = exc
        return CliResult(code, out.getvalue(), err.getvalue(), prompts, interrupted)

    def applied_manifest(self, probe: Path) -> Path:
        candidates = [m for m in all_manifests(self.out_dir)
                      if "Completed" in statuses_for_source(m, probe)]
        self.assertTrue(candidates, "no manifest under the output dir records a "
                                    "Completed operation for %s" % probe)
        return max(candidates, key=lambda m: (m.stat().st_mtime_ns, m.name))

    def apply_basic(self):
        originals = {name: seed_file(self.root, name, data)
                     for name, data in BASIC_FILES.items()}
        before = snapshot_tree(self.root)
        result = self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertEqual(result.code, 0, result.text)
        return originals, before, self.applied_manifest(originals["photo.jpg"])

    def restore(self, manifest, apply=True):
        with release_log_handlers():
            return app.restore_from_manifest(manifest, apply=apply)

    def out_dir_files(self) -> set:
        if not self.out_dir.exists():
            return set()
        return {norm(p) for p in self.out_dir.rglob("*") if p.is_file()}


# ---------------------------------------------------------------------------
# classify_file  (MASTER sec 17 tests 1, 2, 3, 4)  SC-10
# ---------------------------------------------------------------------------

@requires_app
class TestClassification(SandboxCase):

    def setUp(self) -> None:
        super().setUp()
        self._counter = itertools.count(1)

    def _classify(self, name, mapping=None):
        path = seed_file(self.root / ("case_%d" % next(self._counter)), name)
        return app.classify_file(path) if mapping is None else app.classify_file(path, mapping)

    def test_every_documented_extension_maps_to_its_category(self):
        """SC-10: each master-prompt extension lands in exactly its category."""
        for category, extensions in DEFAULT_CATEGORY_SAMPLES.items():
            for ext in extensions:
                with self.subTest(category=category, ext=ext):
                    self.assertEqual(self._classify("sample." + ext), category)

    def test_extension_matching_is_case_insensitive(self):
        """SC-10: upper and mixed case extensions classify like lower case."""
        for name, expected in [("PHOTO.JPG", "Images"), ("Song.Mp3", "Audio"),
                               ("Report.PDF", "Documents"), ("Bundle.ZIP", "Archives"),
                               ("Main.PY", "Code"), ("Setup.ExE", "Installers"),
                               ("Clip.MkV", "Videos")]:
            with self.subTest(name=name):
                self.assertEqual(self._classify(name), expected)

    def test_multi_part_extensions_are_archives(self):
        """SC-10: .tar.gz, .tar.bz2 and .tar.xz classify as Archives in any case."""
        for name in ("backup.tar.gz", "BACKUP.TAR.GZ", "data.tar.bz2", "data.tar.xz"):
            with self.subTest(name=name):
                self.assertEqual(self._classify(name), "Archives")

    def test_longest_matching_suffix_wins(self):
        """SC-10: a configured .tar.gz entry beats the shorter .gz entry."""
        mapping = {"Backups": [".tar.gz"], "Archives": [".gz", ".zip"]}
        self.assertEqual(self._classify("x.tar.gz", mapping), "Backups")
        self.assertEqual(self._classify("x.TAR.GZ", mapping), "Backups")
        self.assertEqual(self._classify("x.gz", mapping), "Archives")
        self.assertEqual(self._classify("x.rar", mapping), "Other")

    def test_files_without_extension_or_unknown_extension_go_to_other(self):
        """SC-10: unsupported metadata fails safe into Other."""
        for name in ("README", "Makefile", ".gitignore", "weird.xyz123"):
            with self.subTest(name=name):
                self.assertEqual(self._classify(name), "Other")

    def test_inner_extension_never_overrides_the_final_extension(self):
        """SC-10: photo.jpg.bak is not an image, it has an unmapped .bak suffix."""
        self.assertEqual(self._classify("photo.jpg.bak"), "Other")

    def test_classification_is_deterministic_and_returns_a_single_name(self):
        """SC-10: one file gets one category, the same one every time."""
        path = seed_file(self.root, "stable.PNG")
        first = app.classify_file(path)
        self.assertIsInstance(first, str)
        self.assertEqual(first, "Images")
        self.assertEqual(first, app.classify_file(path))


# ---------------------------------------------------------------------------
# validate_roots / is_protected_path  (tests 17, 18)  SC-11, SC-12
# ---------------------------------------------------------------------------

@requires_app
class TestRootValidation(SandboxCase):

    def _validate(self, roots, excludes=()):
        def forbidden(*args, **kwargs):
            raise AssertionError("validate_roots must not traverse directories")
        with mock.patch.object(os, "walk", forbidden):
            return app.validate_roots(roots, excludes=excludes)

    def _accepted(self, result):
        return {norm(p) for p in result.accepted}

    def _assert_rejected_with_reason(self, result, path):
        self.assertNotIn(norm(path), self._accepted(result))
        reasons = [reason for rejected, reason in result.rejected
                   if norm(rejected) == norm(path)]
        self.assertTrue(reasons and str(reasons[0]).strip(),
                        "rejection of %s must carry a reason" % path)

    def test_plain_existing_directory_is_accepted(self):
        """SC-11: a normal approved root passes validation."""
        result = self._validate([self.root])
        self.assertEqual(self._accepted(result), {norm(self.root)})
        self.assertFalse(result.rejected)

    def test_empty_root_list_never_expands_scope(self):
        """SC-11: validation never invents roots on its own."""
        self.assertEqual(list(self._validate([]).accepted), [])

    def test_nonexistent_root_is_rejected_with_reason(self):
        """SC-11: missing roots are skipped and the reason is reported."""
        ghost = self.tmp / "ghost"
        self._assert_rejected_with_reason(self._validate([ghost]), ghost)

    def test_file_as_root_is_rejected(self):
        """SC-11: a root must be a directory."""
        target = seed_file(self.tmp, "not_a_dir.txt")
        self._assert_rejected_with_reason(self._validate([target]), target)

    def test_filesystem_root_is_rejected_without_traversal(self):
        """SC-11/SC-12: drive and filesystem roots are never scannable."""
        anchor = Path(self.root.anchor)
        self._assert_rejected_with_reason(self._validate([anchor]), anchor)

    @windows_only
    def test_windows_system_directories_are_rejected(self):
        """SC-12: C:/Windows and Program Files are protected."""
        candidates = [os.environ.get("SystemRoot"), os.environ.get("ProgramFiles")]
        tested = 0
        for raw in candidates:
            if raw and Path(raw).is_dir():
                tested += 1
                with self.subTest(path=raw):
                    self._assert_rejected_with_reason(self._validate([Path(raw)]), Path(raw))
        if not tested:
            self.skipTest("no Windows system directory found")

    @posix_only
    def test_posix_system_directories_are_rejected(self):
        """SC-12: /usr, /etc and friends are protected."""
        tested = 0
        for raw in ("/usr", "/etc", "/bin"):
            if Path(raw).is_dir():
                tested += 1
                with self.subTest(path=raw):
                    self._assert_rejected_with_reason(self._validate([Path(raw)]), Path(raw))
        if not tested:
            self.skipTest("no POSIX system directory found")

    @windows_only
    def test_protected_path_predicate_windows(self):
        """SC-12: protected check is prefix based, case-insensitive, normalised."""
        for raw in (r"C:\Windows", r"C:\Windows\System32", r"c:\windows\SYSTEM32",
                    r"C:\Program Files\Anything", r"C:\Program Files (x86)",
                    r"C:\ProgramData", r"C:\System Volume Information",
                    r"C:\Temp\..\Windows"):
            with self.subTest(path=raw):
                self.assertTrue(app.is_protected_path(Path(raw)))

    @windows_only
    def test_appdata_under_home_is_protected(self):
        """SC-12/SC-15: AppData is excluded from ordinary scanning."""
        self.assertTrue(app.is_protected_path(self.home / "AppData" / "Local" / "Anything"))
        self.assertTrue(app.is_protected_path(self.home / "AppData" / "Roaming"))

    @posix_only
    def test_protected_path_predicate_posix(self):
        """SC-12: system trees are protected on POSIX."""
        for raw in ("/usr/bin", "/etc/ssh", "/bin", "/sbin", "/System/Library"):
            with self.subTest(path=raw):
                self.assertTrue(app.is_protected_path(Path(raw)))

    def test_ordinary_directories_are_not_protected(self):
        """SC-11: over-blocking would make the tool unusable; the sandbox is fine."""
        for path in (self.root, self.home / "Downloads", self.home / "Desktop"):
            with self.subTest(path=str(path)):
                self.assertFalse(app.is_protected_path(path))

    def test_nested_roots_are_never_both_accepted(self):
        """SC-11: overlapping roots are rejected with an explanation, never both scanned."""
        child = seed_dir(self.root, "child")
        for ordering in ([self.root, child], [child, self.root]):
            with self.subTest(order=[p.name for p in ordering]):
                result = self._validate(ordering)
                self.assertFalse({norm(self.root), norm(child)} <= self._accepted(result))
                self.assertTrue(result.rejected)

    def test_duplicate_roots_with_different_spellings_count_once(self):
        """SC-11: the same directory spelled two ways is never scanned twice."""
        seed_dir(self.root, "sub")
        alias = self.root / "sub" / ".."
        result = self._validate([self.root, self.root, alias])
        occurrences = sum(1 for p in result.accepted if norm(p) == norm(self.root))
        self.assertLessEqual(occurrences, 1)

    @windows_only
    def test_case_variant_of_same_root_counts_once(self):
        """SC-11: Windows paths differing only by case are the same root."""
        result = self._validate([self.root, Path(str(self.root).upper())])
        self.assertLessEqual(len(list(result.accepted)), 1)

    def test_siblings_sharing_a_name_prefix_are_not_overlapping(self):
        """SC-11: data and data_backup are distinct roots (no string-prefix bug)."""
        first, second = seed_dir(self.tmp, "data"), seed_dir(self.tmp, "data_backup")
        result = self._validate([first, second])
        self.assertEqual(self._accepted(result), {norm(first), norm(second)})

    def test_review_folder_is_rejected_as_root(self):
        """SC-12/SC-02: a review folder, or anything inside one, is never a root."""
        review = seed_dir(self.root, REVIEW_PREFIX + "20260101_000000")
        inner = seed_dir(review, "Duplicates")
        for path in (review, inner):
            with self.subTest(path=path.name):
                self._assert_rejected_with_reason(self._validate([path]), path)

    def test_root_inside_a_configured_exclusion_is_rejected(self):
        """SC-12: configured exclusions are absolute, even against explicit roots."""
        excluded = seed_dir(self.tmp, "excluded")
        inside = seed_dir(excluded, "deeper")
        for path in (excluded, inside):
            with self.subTest(path=path.name):
                self._assert_rejected_with_reason(
                    self._validate([path], excludes=[excluded]), path)

    def test_root_containing_an_exclusion_is_still_accepted(self):
        """SC-12: exclusions prune the walk; they do not invalidate the parent."""
        excluded = seed_dir(self.root, "skip_me")
        result = self._validate([self.root], excludes=[excluded])
        self.assertEqual(self._accepted(result), {norm(self.root)})

    def test_symlink_root_is_rejected_not_silently_resolved(self):
        """SC-10/SC-11: a symlinked root would silently change the scan scope."""
        target = seed_dir(self.tmp, "real_target")
        link = self.tmp / "link_root"
        make_symlink(link, target, True)
        accepted = self._accepted(self._validate([link]))
        self.assertNotIn(norm(link), accepted)
        self.assertNotIn(norm(target), accepted)

    def test_unreadable_root_is_rejected(self):
        """SC-10/SC-11: permissions are verified before scanning."""
        locked = seed_dir(self.tmp, "locked_root")
        with deny_directory_access(locked):
            result = app.validate_roots([locked])
        self._assert_rejected_with_reason(result, locked)


# ---------------------------------------------------------------------------
# walk_root (tests 15, 16, 18, 22)  SC-12, SC-10
# ---------------------------------------------------------------------------

@requires_app
class TestWalkRoot(SandboxCase):

    def _walk(self, **kwargs):
        return app.walk_root(self.root, **kwargs)

    def test_hidden_files_and_directories_are_excluded_by_default(self):
        """SC-12: dot-prefixed items are never traversed or listed by default."""
        seed_file(self.root, "visible.txt")
        seed_file(self.root, ".hidden_file")
        seed_file(self.root / ".git", "config")
        seed_file(self.root / "sub", "visible2.txt")
        seed_file(self.root / "sub" / ".secret", "x.txt")
        result = self._walk()
        self.assertEqual(rel_set(self.root, result.files), {"visible.txt", "sub/visible2.txt"})

    def test_include_hidden_policy_is_honoured_when_configured(self):
        """SC-12: hidden items appear only when the user explicitly configures it."""
        seed_file(self.root, ".hidden_file")
        seed_file(self.root / ".git", "config")
        result = self._walk(include_hidden=True)
        self.assertLessEqual({".hidden_file", ".git/config"}, rel_set(self.root, result.files))

    @windows_only
    def test_windows_hidden_attribute_is_excluded(self):
        """SC-12: Windows hidden attribute counts as hidden, not just dot names."""
        seed_file(self.root, "shown.txt")
        flagged = seed_file(self.root, "flagged.txt")
        set_hidden_attribute(flagged)
        hidden_dir = seed_dir(self.root, "flagged_dir")
        seed_file(hidden_dir, "inner.txt")
        set_hidden_attribute(hidden_dir)
        self.assertEqual(rel_set(self.root, self._walk().files), {"shown.txt"})

    def test_symlinks_are_not_followed_or_listed(self):
        """SC-12: file and directory symlinks are skipped, never traversed."""
        outside = seed_dir(self.tmp, "outside")
        seed_file(outside, "secret.txt")
        seed_file(self.root, "real.txt")
        make_symlink(self.root / "dir_link", outside, True)
        make_symlink(self.root / "file_link.txt", self.root / "real.txt", False)
        result = self._walk()
        self.assertEqual(rel_set(self.root, result.files), {"real.txt"})
        for path in list(result.files) + list(result.dirs):
            self.assertFalse(norm(path).startswith(norm(outside)))

    @windows_only
    def test_windows_junction_is_not_followed(self):
        """SC-12: reparse points (junctions) are never traversed."""
        outside = seed_dir(self.tmp, "outside_junction_target")
        seed_file(outside, "secret.txt")
        seed_file(self.root, "real.txt")
        make_junction(self.root / "junction", outside)
        result = self._walk()
        self.assertEqual(rel_set(self.root, result.files), {"real.txt"})

    def test_review_folders_are_never_scanned(self):
        """SC-12/SC-02: _Review_Delete_* is invisible, at any depth."""
        seed_file(self.root, "keep.txt")
        seed_file(self.root / (REVIEW_PREFIX + "20260101_000000") / "Duplicates", "a.txt")
        seed_file(self.root / "sub" / (REVIEW_PREFIX + "20260102_000000"), "b.txt")
        result = self._walk()
        self.assertEqual(rel_set(self.root, result.files), {"keep.txt"})
        for directory in result.dirs:
            parts = Path(directory).relative_to(self.root).parts
            self.assertFalse(any(part.startswith(REVIEW_PREFIX) for part in parts))

    @windows_only
    def test_review_folder_match_is_case_insensitive_on_windows(self):
        """SC-12: Windows treats a differently cased review name as the same folder."""
        seed_file(self.root / "_review_delete_20260101_000000", "a.txt")
        seed_file(self.root, "keep.txt")
        self.assertEqual(rel_set(self.root, self._walk().files), {"keep.txt"})

    def test_configured_exclusions_are_respected(self):
        """SC-12: excluded trees are neither traversed nor listed."""
        seed_file(self.root, "keep.txt")
        skipped = seed_dir(self.root, "skip_me")
        seed_file(skipped, "hidden_from_scan.txt")
        result = self._walk(excludes=[skipped])
        self.assertEqual(rel_set(self.root, result.files), {"keep.txt"})
        self.assertNotIn(norm(skipped), {norm(d) for d in result.dirs})

    @windows_only
    def test_exclusion_given_in_different_case_still_applies(self):
        """SC-12: exclusion comparison is case-insensitive on Windows."""
        seed_file(self.root, "keep.txt")
        skipped = seed_dir(self.root, "Skip_Me")
        seed_file(skipped, "x.txt")
        result = self._walk(excludes=[Path(str(skipped).upper())])
        self.assertEqual(rel_set(self.root, result.files), {"keep.txt"})

    def test_unreadable_directory_is_skipped_and_recorded(self):
        """SC-10: a permission error skips that directory, reports why, and continues."""
        locked = seed_dir(self.root, "locked")
        seed_file(locked, "x.txt")
        seed_file(self.root / "open", "y.txt")
        with deny_directory_access(locked):
            result = self._walk()
        self.assertEqual(rel_set(self.root, result.files), {"open/y.txt"})
        reasons = [reason for path, reason in result.skipped if norm(path) == norm(locked)]
        self.assertTrue(reasons and str(reasons[0]).strip())


# ---------------------------------------------------------------------------
# temp scan scope (tests 19, 20)  SC-15
# ---------------------------------------------------------------------------

@requires_app
class TestTempScan(SandboxCase):

    PATTERNS = ["*.tmp", "*.bak"]

    def _old(self, directory, name, days):
        path = seed_file(directory, name, name.encode("utf-8"))
        age_file(path, days)
        return path

    def _scan(self, temp_dirs, patterns=None, age_days=30):
        found = app.scan_temp_candidates(temp_dirs, self.PATTERNS if patterns is None else patterns, age_days)
        return {norm(p) for p in found}

    def test_age_threshold_and_pattern_must_both_match(self):
        """SC-15: old AND matching; age alone or pattern alone is not enough."""
        temp = self.home / "AppData" / "Local" / "Temp"
        old_tmp = self._old(temp, "old.tmp", 31)
        old_bak = self._old(temp, "old.bak", 45)
        self._old(temp, "young.tmp", 29)
        self._old(temp, "ancient.log", 400)
        self._old(temp, "ancient_data.txt", 400)
        self.assertEqual(self._scan([temp]), {norm(old_tmp), norm(old_bak)})

    def test_directory_named_like_a_pattern_is_not_a_candidate(self):
        """SC-15: only regular files qualify."""
        temp = seed_dir(self.home / "AppData" / "Local", "Temp")
        folder = seed_dir(temp, "old.tmp")
        age_file(folder, 100)
        self.assertEqual(self._scan([temp]), set())

    def test_empty_pattern_list_selects_nothing(self):
        """SC-15: no configured pattern means no candidate, never a default sweep."""
        temp = self.home / "AppData" / "Local" / "Temp"
        self._old(temp, "old.tmp", 100)
        self.assertEqual(self._scan([temp], patterns=[]), set())

    def test_appdata_exception_never_authorises_the_rest_of_appdata(self):
        """SC-15: approving AppData/Local/Temp does not open AppData/Local."""
        local = self.home / "AppData" / "Local"
        temp = local / "Temp"
        inside = self._old(temp, "old.tmp", 100)
        self._old(local / "Cache", "old.tmp", 100)
        self._old(local / "Programs", "old.tmp", 100)
        self._old(local, "old.tmp", 100)
        self._old(self.home / "AppData" / "Roaming", "old.tmp", 100)
        self.assertEqual(self._scan([temp]), {norm(inside)})

    def test_sibling_directories_outside_the_approved_temp_dir_are_ignored(self):
        """SC-15: scanning cannot escape the approved temp directory."""
        approved = seed_dir(self.tmp, "approved_temp")
        inside = self._old(approved, "old.tmp", 100)
        self._old(self.tmp / "outside_temp", "old.tmp", 100)
        self.assertEqual(self._scan([approved]), {norm(inside)})

    def test_symlinks_inside_temp_dir_cannot_escape(self):
        """SC-15/SC-12: symlinked dirs and files pointing outside are never followed."""
        approved = seed_dir(self.tmp, "approved_temp")
        outside = seed_dir(self.tmp, "outside_temp")
        escaped = self._old(outside, "old.tmp", 100)
        escaped_two = self._old(outside, "old2.tmp", 100)
        inside = self._old(approved, "real_old.tmp", 100)
        make_symlink(approved / "linked_dir", outside, True)
        make_symlink(approved / "linked_file.tmp", escaped_two, False)
        found = self._scan([approved])
        self.assertEqual(found, {norm(inside)})
        self.assertNotIn(norm(escaped), found)

    def test_missing_or_non_directory_temp_paths_yield_nothing(self):
        """SC-10/SC-15: an unusable temp path is skipped, a file is never its own candidate."""
        afile = self._old(self.root, "lonely.tmp", 100)
        self.assertEqual(self._scan([self.tmp / "ghost_temp", afile]), set())

    def test_scanning_never_modifies_anything(self):
        """SC-15/SC-14: analysis is read-only."""
        temp = self.home / "AppData" / "Local" / "Temp"
        self._old(temp, "old.tmp", 100)
        before = snapshot_tree(self.tmp)
        self._scan([temp])
        self.assertEqual(before, snapshot_tree(self.tmp))


# ---------------------------------------------------------------------------
# hash_file_stable (tests 13, 14)  SC-10, SC-14
# ---------------------------------------------------------------------------

@requires_app
class TestHashFileStable(SandboxCase):

    def test_digest_matches_sha256_for_many_sizes_and_chunk_sizes(self):
        """SC-14: the digest is a true SHA-256 regardless of chunking."""
        for size in (0, 1, 1023, 1024, 1025, 10000):
            path = seed_file(self.root, "f%d.bin" % size, bytes(range(256)) * (size // 256) + b"x" * (size % 256))
            expected = sha256_of(path)
            for chunk in (1, 7, 1024, 1048576):
                with self.subTest(size=size, chunk=chunk):
                    digest = app.hash_file_stable(path, chunk_size=chunk)
                    self.assertEqual(digest, expected)
                    self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_hashing_streams_in_bounded_chunks(self):
        """SC-14: files are never loaded whole; each update is at most chunk_size."""
        path = seed_file(self.root, "big.bin", b"z" * 1000)
        sizes = []
        with observe_sha256(lambda data: sizes.append(len(data))):
            app.hash_file_stable(path, chunk_size=16)
        self.assertGreater(len(sizes), 1, "hash_file_stable must hash via hashlib.sha256")
        self.assertLessEqual(max(sizes), 16)
        self.assertEqual(sum(sizes), 1000)

    def test_unreadable_file_is_skipped(self):
        """SC-10: permission errors force a skip, not a crash and not a digest."""
        path = seed_file(self.root, "locked.bin", b"data")
        with deny_read(path):
            with self.assertRaises(app.SkipFileError) as ctx:
                app.hash_file_stable(path)
        self.assertTrue(str(ctx.exception).strip())

    def test_vanished_file_is_skipped(self):
        """SC-10: a missing file is uncertainty, so skip."""
        with self.assertRaises(app.SkipFileError):
            app.hash_file_stable(self.root / "ghost.bin")

    def test_directory_is_skipped(self):
        """SC-10: only regular files are hashable."""
        with self.assertRaises(app.SkipFileError):
            app.hash_file_stable(seed_dir(self.root, "adir"))

    def test_symlink_is_skipped(self):
        """SC-10/SC-12: symlinks are never hashed."""
        real = seed_file(self.root, "real.bin", b"data")
        link = self.root / "link.bin"
        make_symlink(link, real, False)
        with self.assertRaises(app.SkipFileError):
            app.hash_file_stable(link)

    def test_size_change_during_hashing_is_skipped(self):
        """SC-14: a file that grows mid-hash is not classified, it is skipped."""
        target = seed_file(self.root, "growing.bin", b"A" * 4096)
        fired = []

        def observer(_data):
            if not fired:
                fired.append(True)
                with open(target, "ab") as handle:
                    handle.write(b"B" * 10)

        with observe_sha256(observer):
            with self.assertRaises(app.SkipFileError):
                app.hash_file_stable(target, chunk_size=1024)
        self.assertTrue(fired)

    def test_mtime_change_with_same_size_during_hashing_is_skipped(self):
        """SC-14: size alone is not enough; modification time must also be stable."""
        target = seed_file(self.root, "touched.bin", b"A" * 4096)
        fired = []

        def observer(_data):
            if not fired:
                fired.append(True)
                stat = os.stat(target)
                os.utime(target, (stat.st_atime, stat.st_mtime + 120))

        with observe_sha256(observer):
            with self.assertRaises(app.SkipFileError):
                app.hash_file_stable(target, chunk_size=1024)
        self.assertTrue(fired)


# ---------------------------------------------------------------------------
# find_duplicate_groups (tests 10, 11)  SC-14
# ---------------------------------------------------------------------------

@requires_app
class TestDuplicateDetection(SandboxCase):

    def _groups(self, files):
        return sorted(sorted(norm(p) for p in g.paths) for g in app.find_duplicate_groups(files))

    def test_identical_content_forms_one_group_and_nothing_else_does(self):
        """SC-14: equal size AND equal SHA-256 only."""
        a = seed_file(self.root / "x", "alpha.dat", b"SAME-CONTENT")
        b = seed_file(self.root / "y", "totally_different_name.bin", b"SAME-CONTENT")
        c = seed_file(self.root / "z", "gamma.dat", b"SAME-CONTENT")
        d = seed_file(self.root, "same_size_other.dat", b"DIFF-CONTENT")
        e = seed_file(self.root, "other_size.dat", b"short")
        self.assertEqual(len(b"SAME-CONTENT"), len(b"DIFF-CONTENT"))
        groups = app.find_duplicate_groups([a, b, c, d, e])
        self.assertEqual(self._groups([a, b, c, d, e]), [sorted(norm(p) for p in (a, b, c))])
        self.assertEqual(groups[0].size, len(b"SAME-CONTENT"))
        self.assertEqual(groups[0].sha256, sha256_of(a))

    def test_same_size_different_content_is_never_a_duplicate(self):
        """SC-14: one differing byte means no duplicate."""
        one = seed_file(self.root, "one.bin", b"A" * 99 + b"X")
        two = seed_file(self.root, "two.bin", b"A" * 99 + b"Y")
        self.assertEqual(app.find_duplicate_groups([one, two]), [])

    def test_filenames_are_never_used_to_identify_duplicates(self):
        """SC-14: same name with different content is not a duplicate."""
        left = seed_file(self.root / "l", "report.txt", b"LEFT-VERSION")
        right = seed_file(self.root / "r", "report.txt", b"RIGHT-VERSIO")
        self.assertEqual(len(b"LEFT-VERSION"), len(b"RIGHT-VERSIO"))
        self.assertEqual(app.find_duplicate_groups([left, right]), [])

    def test_files_with_unique_sizes_are_never_hashed(self):
        """SC-14: hashing only happens inside same-size groups."""
        twin_one = seed_file(self.root, "t1.bin", b"twin-twin")
        twin_two = seed_file(self.root, "t2.bin", b"twin-twin")
        loner = seed_file(self.root, "loner.bin", b"a much longer unique payload")
        hashed = []
        real = app.hash_file_stable

        def spy(path, *args, **kwargs):
            hashed.append(norm(path))
            return real(path, *args, **kwargs)

        with mock.patch.object(app, "hash_file_stable", spy):
            app.find_duplicate_groups([twin_one, twin_two, loner])
        self.assertNotIn(norm(loner), hashed)
        self.assertEqual(set(hashed), {norm(twin_one), norm(twin_two)})

    def test_a_skipped_file_is_excluded_and_does_not_break_the_rest(self):
        """SC-10/SC-14: an unhashable twin is never grouped; others still are."""
        a = seed_file(self.root, "a.bin", b"payload!")
        b = seed_file(self.root, "b.bin", b"payload!")
        c = seed_file(self.root, "c.bin", b"payload!")
        real = app.hash_file_stable

        def flaky(path, *args, **kwargs):
            if norm(path) == norm(b):
                raise app.SkipFileError("unreadable in test")
            return real(path, *args, **kwargs)

        with mock.patch.object(app, "hash_file_stable", flaky):
            groups = self._groups([a, b, c])
        self.assertEqual(groups, [sorted([norm(a), norm(c)])])

    def test_grouping_never_modifies_the_filesystem(self):
        """SC-14: analysis never moves anything."""
        a = seed_file(self.root, "a.bin", b"payload!")
        b = seed_file(self.root, "b.bin", b"payload!")
        before = snapshot_tree(self.tmp)
        app.find_duplicate_groups([a, b])
        self.assertEqual(before, snapshot_tree(self.tmp))


# ---------------------------------------------------------------------------
# select_duplicate_winner (test 12)  SC-14
# ---------------------------------------------------------------------------

@requires_app
class TestDuplicateWinnerSelection(SandboxCase):

    def _pick(self, paths, temp_dirs=()):
        return app.select_duplicate_winner(list(paths), self.root, temp_dirs=temp_dirs)

    def test_copy_in_its_correct_category_wins_over_an_older_copy(self):
        """SC-14: policy rule 1 outranks age."""
        in_category = seed_file(self.root / "Documents", "report.txt", b"same")
        elsewhere = seed_file(self.root / "misc", "report.txt", b"same")
        set_mtime(in_category, BASE_TIME + 5000)
        set_mtime(elsewhere, BASE_TIME)
        winner, losers = self._pick([elsewhere, in_category])
        self.assertEqual(norm(winner), norm(in_category))
        self.assertEqual([norm(p) for p in losers], [norm(elsewhere)])

    def test_a_copy_in_the_wrong_category_folder_gets_no_preference(self):
        """SC-14: Images/report.txt is not 'correct'; the older plain copy wins."""
        wrong = seed_file(self.root / "Images", "report.txt", b"same")
        plain = seed_file(self.root / "misc", "report.txt", b"same")
        set_mtime(wrong, BASE_TIME + 5000)
        set_mtime(plain, BASE_TIME)
        winner, _ = self._pick([wrong, plain])
        self.assertEqual(norm(winner), norm(plain))

    def test_copy_outside_temp_locations_wins_over_an_older_temp_copy(self):
        """SC-14: policy rule 2 outranks age."""
        temp_dir = seed_dir(self.root, "scratch_tmp")
        in_temp = seed_file(temp_dir, "x.dat", b"same")
        outside = seed_file(self.root / "sub", "x.dat", b"same")
        set_mtime(in_temp, BASE_TIME)
        set_mtime(outside, BASE_TIME + 5000)
        winner, losers = self._pick([in_temp, outside], temp_dirs=[temp_dir])
        self.assertEqual(norm(winner), norm(outside))
        self.assertEqual([norm(p) for p in losers], [norm(in_temp)])

    def test_oldest_modification_time_wins_when_earlier_rules_tie(self):
        """SC-14: policy rule 3."""
        newer = seed_file(self.root / "sub1", "x.dat", b"same")
        older = seed_file(self.root / "sub2", "x.dat", b"same")
        set_mtime(newer, BASE_TIME + 9000)
        set_mtime(older, BASE_TIME)
        winner, _ = self._pick([newer, older])
        self.assertEqual(norm(winner), norm(older))

    def test_path_is_the_final_deterministic_tie_breaker(self):
        """SC-14: policy rule 4, lowest normalised absolute path."""
        first = seed_file(self.root / "sub", "a_copy.dat", b"same")
        second = seed_file(self.root / "sub", "b_copy.dat", b"same")
        for path in (first, second):
            set_mtime(path, BASE_TIME)
        winner, _ = self._pick([second, first])
        self.assertEqual(norm(winner), norm(first))

    def test_result_is_identical_for_every_input_ordering(self):
        """SC-14: input order never changes the winner or the loser list."""
        paths = [seed_file(self.root / "sub", name, b"same") for name in ("c.dat", "a.dat", "b.dat")]
        for path in paths:
            set_mtime(path, BASE_TIME)
        outcomes = set()
        for ordering in itertools.permutations(paths):
            winner, losers = self._pick(ordering)
            outcomes.add((norm(winner), tuple(norm(p) for p in losers)))
        self.assertEqual(len(outcomes), 1)

    def test_exactly_one_copy_is_retained_and_none_is_lost(self):
        """SC-14: winner plus losers partition the group."""
        paths = [seed_file(self.root / ("d%d" % i), "x.dat", b"same") for i in range(4)]
        winner, losers = self._pick(paths)
        self.assertNotIn(norm(winner), [norm(p) for p in losers])
        self.assertEqual({norm(winner)} | {norm(p) for p in losers}, {norm(p) for p in paths})
        self.assertEqual(len(losers), len(paths) - 1)

    def test_empty_group_is_rejected(self):
        """SC-14: a group with no members has no retained copy; fail loudly."""
        with self.assertRaises(ValueError):
            self._pick([])

    def test_selection_does_not_touch_the_filesystem(self):
        """SC-14: winner selection is analysis only."""
        paths = [seed_file(self.root / ("d%d" % i), "x.dat", b"same") for i in range(3)]
        before = snapshot_tree(self.tmp)
        self._pick(paths)
        self.assertEqual(before, snapshot_tree(self.tmp))


# ---------------------------------------------------------------------------
# load_and_validate_config (test 30)  SC-10, SC-23, C3, C4, Q3
# ---------------------------------------------------------------------------

INVALID_CONFIGS = [
    ("roots not a list", "roots", {"roots": "C:/data"}),
    ("roots has a non-string", "roots", {"roots": [1]}),
    ("excludes not a list", "excludes", {"excludes": "x"}),
    ("folder_mapping not an object", "folder_mapping", {"folder_mapping": []}),
    ("folder_mapping category not a list", "folder_mapping", {"folder_mapping": {"Images": ".jpg"}}),
    ("folder_mapping extension not a string", "folder_mapping", {"folder_mapping": {"Images": [1]}}),
    ("extension in two categories", "folder_mapping",
     {"folder_mapping": {"Images": [".jpg"], "Documents": [".jpg"]}}),
    ("temp not an object", "temp", {"temp": "yes"}),
    ("temp.enabled not a bool", "temp", {"temp": {"enabled": "yes"}}),
    ("temp.age_days negative", "temp", {"temp": {"age_days": -1}}),
    ("temp.age_days a string", "temp", {"temp": {"age_days": "30"}}),
    ("temp.age_days a bool", "temp", {"temp": {"age_days": True}}),
    ("temp.paths not a list", "temp", {"temp": {"paths": "x"}}),
    ("temp.patterns not strings", "temp", {"temp": {"patterns": [1]}}),
    ("empty_folders not an object", "empty_folders", {"empty_folders": "yes"}),
    ("empty_folders.enabled not a bool", "empty_folders", {"empty_folders": {"enabled": "no"}}),
    ("include_hidden not a bool", "include_hidden", {"include_hidden": "false"}),
    ("hash_chunk_size zero", "hash_chunk_size", {"hash_chunk_size": 0}),
    ("hash_chunk_size negative", "hash_chunk_size", {"hash_chunk_size": -4096}),
    ("hash_chunk_size a string", "hash_chunk_size", {"hash_chunk_size": "1048576"}),
    ("hash_chunk_size a bool", "hash_chunk_size", {"hash_chunk_size": True}),
    ("hash_chunk_size a float", "hash_chunk_size", {"hash_chunk_size": 1.5}),
    ("output_dir not a string", "output_dir", {"output_dir": 123}),
    ("output_dir empty", "output_dir", {"output_dir": ""}),
]


@requires_app
class TestConfig(SandboxCase):

    def _write(self, data=None, raw=None, name="cfg.json") -> Path:
        path = self.tmp / name
        path.write_text(raw if raw is not None else json.dumps(data), encoding="utf-8")
        return path

    def _load(self, data=None, raw=None, name="cfg.json"):
        return app.load_and_validate_config(self._write(data, raw, name))

    def test_defaults_are_conservative_when_no_file_is_given(self):
        """SC-10/Q3: missing settings fall back to safe values."""
        cfg = app.load_and_validate_config(None)
        self.assertIs(cfg_value(cfg, "include_hidden"), False)
        self.assertIs(cfg_value(cfg, "temp", "enabled"), False)
        self.assertEqual(cfg_value(cfg, "hash_chunk_size"), 1048576)
        mapping = cfg_value(cfg, "folder_mapping")
        self.assertIn(".jpg", mapping["Images"])
        expected = norm(self.home / ".organize_cleanup")
        self.assertEqual(norm(os.path.expanduser(str(cfg_value(cfg, "output_dir")))), expected)

    @unittest.skipUnless(SHIPPED_CONFIG.exists(), "config.json not yet built")
    def test_shipped_config_disables_temp_scanning_and_validates(self):
        """Q3/SC-23: the shipped config.json opts out of temp scanning and loads cleanly."""
        data = json.loads(SHIPPED_CONFIG.read_text(encoding="utf-8"))
        self.assertIs(data["temp"]["enabled"], False)
        cfg = app.load_and_validate_config(SHIPPED_CONFIG)
        self.assertIs(cfg_value(cfg, "temp", "enabled"), False)

    def test_valid_custom_config_round_trips(self):
        """SC-23: legitimate settings are accepted and visible to the app."""
        cfg = self._load({
            "roots": [str(self.root)],
            "excludes": [str(self.root / "skip")],
            "folder_mapping": {"Pics": [".jpg"], "Docs": [".txt"]},
            "include_hidden": True,
            "hash_chunk_size": 4096,
            "temp": {"enabled": False, "paths": [str(self.tmp / "t")], "age_days": 10,
                     "patterns": ["*.tmp"]},
            "output_dir": str(self.home / "reports"),
        })
        self.assertEqual([norm(p) for p in cfg_value(cfg, "roots")], [norm(self.root)])
        self.assertIn(".jpg", cfg_value(cfg, "folder_mapping")["Pics"])
        self.assertIs(cfg_value(cfg, "include_hidden"), True)
        self.assertEqual(cfg_value(cfg, "hash_chunk_size"), 4096)
        self.assertEqual(cfg_value(cfg, "temp", "age_days"), 10)

    def test_invalid_settings_fail_with_an_actionable_error(self):
        """SC-10/SC-23: bad types and thresholds raise ConfigError naming the setting."""
        for label, key, data in INVALID_CONFIGS:
            with self.subTest(label):
                with self.assertRaises(app.ConfigError) as ctx:
                    self._load(data)
                self.assertIn(key, str(ctx.exception).lower())

    def test_malformed_json_fails_safely(self):
        """SC-10: unparseable configuration is an error, never a silent default."""
        with self.assertRaises(app.ConfigError):
            self._load(raw="{ this is not json")

    def test_non_object_json_fails_safely(self):
        """SC-10: the top level must be an object."""
        with self.assertRaises(app.ConfigError):
            self._load(raw="[1, 2, 3]")

    def test_missing_config_file_fails_safely(self):
        """SC-10: an explicitly requested config that does not exist is an error."""
        with self.assertRaises(app.ConfigError):
            app.load_and_validate_config(self.tmp / "no_such_config.json")

    def test_output_dir_outside_home_is_rejected(self):
        """C4/SC-22: artifacts must live under Path.home()."""
        with self.assertRaises(app.ConfigError):
            self._load({"output_dir": str(self.tmp / "outside_artifacts")})

    def test_output_dir_escaping_home_with_dotdot_is_rejected(self):
        """C4/SC-22: traversal segments cannot smuggle the output dir out of home."""
        with self.assertRaises(app.ConfigError):
            self._load({"output_dir": str(self.home / ".." / "elsewhere")})

    def test_output_dir_inside_home_is_accepted(self):
        """C4: plain home-relative output locations still work."""
        self._load({"output_dir": str(self.home / "reports")})
        self._load({"output_dir": "~/.organize_cleanup"}, name="tilde.json")

    def test_python_config_file_is_rejected_and_never_executed(self):
        """SC-23: no executable configuration, ever."""
        marker = self.tmp / "pwned.marker"
        script = self.tmp / "evil_config.py"
        script.write_text("import pathlib\npathlib.Path(%r).write_text('executed')\nroots = []\n"
                          % str(marker), encoding="utf-8")
        with self.assertRaises(app.ConfigError):
            app.load_and_validate_config(script)
        self.assertFalse(marker.exists())

    def test_toml_config_is_rejected_with_an_explanation(self):
        """SC-23: v0.1 is JSON only; TOML fails with a clear message."""
        toml = self.tmp / "cfg.toml"
        toml.write_text("roots = []\n", encoding="utf-8")
        with self.assertRaises(app.ConfigError) as ctx:
            app.load_and_validate_config(toml)
        message = str(ctx.exception).lower()
        self.assertTrue("json" in message or "toml" in message)

    def test_loading_a_config_has_no_filesystem_side_effects(self):
        """SC-10: parsing and validating never creates output directories or files."""
        path = self._write({"output_dir": str(self.home / "reports")})
        before = snapshot_tree(self.tmp)
        app.load_and_validate_config(path)
        self.assertEqual(before, snapshot_tree(self.tmp))


# ---------------------------------------------------------------------------
# authorize_execution (tests 5, 6, 7)  SC-06, SC-07, SC-09
# ---------------------------------------------------------------------------

@requires_app
class TestAuthorizeExecution(unittest.TestCase):

    def _authorize(self, apply, yes, reply="", phrase=None, count=3):
        calls = []

        def fake_input(prompt=""):
            calls.append(str(prompt))
            if isinstance(reply, BaseException):
                raise reply
            return reply

        kwargs = {} if phrase is None else {"phrase": phrase}
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                outcome = app.authorize_execution(apply, yes, count, input_fn=fake_input, **kwargs)
        except (KeyboardInterrupt, EOFError):
            outcome = False
        return outcome, calls, out.getvalue()

    def test_without_apply_nothing_is_authorized_and_nobody_is_prompted(self):
        """SC-06: the default is dry-run; no prompt, no mutation."""
        outcome, calls, _ = self._authorize(False, False, "MOVE FILES")
        self.assertIs(outcome, False)
        self.assertEqual(calls, [])

    def test_yes_without_apply_is_rejected(self):
        """SC-07: --yes alone is an invalid combination."""
        for count in (0, 5):
            with self.subTest(count=count):
                with self.assertRaises(app.UsageError):
                    app.authorize_execution(False, True, count, input_fn=lambda _p="": "MOVE FILES")

    def test_apply_with_yes_authorizes_without_prompting(self):
        """SC-07: scripted use needs --apply --yes and no interaction."""
        outcome, calls, _ = self._authorize(True, True, AssertionError("must not prompt"))
        self.assertIs(outcome, True)
        self.assertEqual(calls, [])

    def test_exact_phrase_authorizes(self):
        """SC-07: only the exact phrase MOVE FILES authorizes interactive movement."""
        outcome, calls, _ = self._authorize(True, False, "MOVE FILES")
        self.assertIs(outcome, True)
        self.assertEqual(len(calls), 1)

    def test_wrong_or_empty_confirmation_cancels_after_one_attempt(self):
        """SC-07: anything but the exact phrase cancels, with no retry loop."""
        for reply in ("", "   ", "move files", "Move Files", "MOVE FILE", "MOVE FILES NOW",
                      "MOVE  FILES", "yes", "y", "Y", "RESTORE FILES"):
            with self.subTest(reply=reply):
                outcome, calls, _ = self._authorize(True, False, reply)
                self.assertIs(outcome, False)
                self.assertEqual(len(calls), 1)

    def test_interrupted_confirmation_never_authorizes(self):
        """SC-07: Ctrl+C or end-of-input at the prompt cancels safely."""
        for reply in (KeyboardInterrupt(), EOFError()):
            with self.subTest(reply=type(reply).__name__):
                outcome, _, _ = self._authorize(True, False, reply)
                self.assertIsNot(outcome, True)

    def test_prompt_shows_the_planned_operation_count(self):
        """SC-07: the user sees how many operations they are authorizing."""
        _, calls, printed = self._authorize(True, False, "", count=4271)
        self.assertIn("4271", "".join(calls) + printed)

    def test_undo_requires_its_own_phrase(self):
        """SC-09: RESTORE FILES authorizes undo, and MOVE FILES must not."""
        outcome, _, _ = self._authorize(True, False, "RESTORE FILES", phrase="RESTORE FILES")
        self.assertIs(outcome, True)
        outcome, _, _ = self._authorize(True, False, "MOVE FILES", phrase="RESTORE FILES")
        self.assertIs(outcome, False)
        outcome, _, _ = self._authorize(True, False, "RESTORE FILES")
        self.assertIs(outcome, False)


# ---------------------------------------------------------------------------
# CLI end to end: dry-run default and authorization  SC-06, SC-07, SC-09
# ---------------------------------------------------------------------------

@requires_app
class TestCliAuthorizationEndToEnd(SandboxCase):

    def _seed(self):
        seed_file(self.root, "photo.jpg", b"photo-bytes-1")
        seed_file(self.root, "notes.txt", b"notes-bytes-2")
        seed_dir(self.root, "empty1")
        seed_file(self.root / "Documents", "report.txt", b"REPORT-X")
        seed_file(self.root, "report_copy.txt", b"REPORT-X")

    def test_default_run_is_a_dry_run_that_changes_nothing(self):
        """SC-06: no --apply means no movement, no new files in the root, no prompt."""
        self._seed()
        before = snapshot_tree(self.root)
        result = self.run_cli("--root", self.root)
        self.assertEqual(result.code, 0, result.text)
        self.assertEqual(before, snapshot_tree(self.root))
        self.assertEqual(result.prompts, [])

    def test_dry_run_writes_a_proposed_manifest_outside_the_root_and_claims_nothing_done(self):
        """SC-06/SC-19: the manifest lives under output_dir and proposed moves are never Completed."""
        self._seed()
        result = self.run_cli("--root", self.root)
        self.assertEqual(result.code, 0, result.text)
        manifests = all_manifests(self.out_dir)
        self.assertTrue(manifests, "dry-run must write a proposed-operations manifest")
        self.assertEqual(sorted(self.root.rglob("manifest_*.json")), [])
        statuses = set()
        for manifest in manifests:
            statuses |= statuses_for_source(manifest, self.root / "photo.jpg")
        self.assertIn("Planned", statuses)
        self.assertNotIn("Completed", statuses)

    def test_wrong_confirmation_cancels_without_moving_anything(self):
        """SC-07: an incorrect phrase leaves every file where it was."""
        self._seed()
        before = snapshot_tree(self.root)
        result = self.run_cli("--root", self.root, "--apply", answers=["move files"])
        self.assertEqual(before, snapshot_tree(self.root))
        self.assertEqual(len(result.prompts), 1)

    def test_interrupted_confirmation_cancels_without_moving_anything(self):
        """SC-07: Ctrl+C at the prompt is a safe cancel."""
        self._seed()
        before = snapshot_tree(self.root)
        self.run_cli("--root", self.root, "--apply", interrupt=KeyboardInterrupt())
        self.assertEqual(before, snapshot_tree(self.root))

    def test_correct_phrase_moves_files(self):
        """SC-07: the exact phrase authorizes movement."""
        self._seed()
        result = self.run_cli("--root", self.root, "--apply", answers=["MOVE FILES"])
        self.assertEqual(result.code, 0, result.text)
        self.assertTrue((self.root / "Images" / "photo.jpg").exists())
        self.assertFalse((self.root / "photo.jpg").exists())

    def test_apply_yes_moves_files_without_prompting(self):
        """SC-07: --apply --yes is the scripted path."""
        self._seed()
        result = self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertEqual(result.code, 0, result.text)
        self.assertEqual(result.prompts, [])
        self.assertTrue((self.root / "Images" / "photo.jpg").exists())

    def test_yes_without_apply_is_rejected_and_moves_nothing(self):
        """SC-07: --yes alone must be refused."""
        self._seed()
        before = snapshot_tree(self.root)
        result = self.run_cli("--root", self.root, "--yes")
        self.assertNotEqual(result.code, 0)
        self.assertEqual(before, snapshot_tree(self.root))

    def test_undo_defaults_to_preview(self):
        """SC-09: --undo without --apply restores nothing."""
        originals, _, manifest = self.apply_basic()
        after_apply = snapshot_tree(self.root)
        result = self.run_cli("--undo", manifest)
        self.assertEqual(result.code, 0, result.text)
        self.assertEqual(after_apply, snapshot_tree(self.root))
        self.assertEqual(result.prompts, [])

    def test_undo_apply_requires_the_restore_phrase(self):
        """SC-09: MOVE FILES does not authorize a restore."""
        _, _, manifest = self.apply_basic()
        after_apply = snapshot_tree(self.root)
        self.run_cli("--undo", manifest, "--apply", answers=["MOVE FILES"])
        self.assertEqual(after_apply, snapshot_tree(self.root))

    def test_undo_apply_with_restore_phrase_restores(self):
        """SC-09: RESTORE FILES authorizes the restore."""
        originals, before, manifest = self.apply_basic()
        result = self.run_cli("--undo", manifest, "--apply", answers=["RESTORE FILES"])
        self.assertEqual(result.code, 0, result.text)
        self.assertEqual(files_only(before), files_only(snapshot_tree(self.root)))

    def test_undo_yes_without_apply_is_rejected(self):
        """SC-09: --yes alone is invalid for undo as well."""
        _, _, manifest = self.apply_basic()
        after_apply = snapshot_tree(self.root)
        result = self.run_cli("--undo", manifest, "--yes")
        self.assertNotEqual(result.code, 0)
        self.assertEqual(after_apply, snapshot_tree(self.root))

    def test_undo_apply_yes_restores_without_prompting(self):
        """SC-09: scripted undo needs --apply --yes."""
        _, before, manifest = self.apply_basic()
        result = self.run_cli("--undo", manifest, "--apply", "--yes")
        self.assertEqual(result.code, 0, result.text)
        self.assertEqual(result.prompts, [])
        self.assertEqual(files_only(before), files_only(snapshot_tree(self.root)))


# ---------------------------------------------------------------------------
# apply_move_action (tests 8, 9, SC-13, EXDEV)  SC-03, SC-04, SC-05, SC-13
# ---------------------------------------------------------------------------

def make_action(source: Path, destination: Path, action_type="organize", size=None, mtime=None):
    stat = os.stat(source)
    return app.PlannedAction(
        action_id="A-0001", action_type=action_type, source=Path(source),
        destination=Path(destination),
        size=stat.st_size if size is None else size,
        mtime=stat.st_mtime if mtime is None else mtime,
        sha256=None, reason="test", status="Planned")


@requires_app
class TestApplyMoveAction(SandboxCase):

    def _plan(self, name="photo.jpg", data=b"payload", dest_parts=("Images", "photo.jpg")):
        source = seed_file(self.root, name, data)
        destination = self.root.joinpath(*dest_parts)
        return source, destination, make_action(source, destination)

    def _apply(self, action, apply=True, roots=None):
        return app.apply_move_action(action, roots or [self.root], apply=apply)

    def test_authorized_move_completes_and_creates_parent_directories(self):
        """SC-13: a valid, authorized, unchanged move happens exactly once."""
        source, destination, action = self._plan()
        result = self._apply(action)
        self.assertEqual(result.status, "Completed")
        self.assertFalse(source.exists())
        self.assertEqual(destination.read_bytes(), b"payload")

    def test_default_mode_never_moves(self):
        """SC-06/SC-13: apply defaults to False; the mode must permit the operation."""
        source, destination, action = self._plan()
        result = app.apply_move_action(action, [self.root])
        self.assertNotEqual(result.status, "Completed")
        self.assertTrue(source.exists())
        self.assertFalse(destination.exists())

    def test_explicit_dry_run_never_moves(self):
        """SC-06: apply=False is a no-op for user data."""
        source, destination, action = self._plan()
        result = self._apply(action, apply=False)
        self.assertNotEqual(result.status, "Completed")
        self.assertTrue(source.exists())
        self.assertFalse(destination.exists())

    def test_source_missing_at_apply_time_is_skipped(self):
        """SC-13: revalidation catches a source that vanished after planning."""
        source, destination, action = self._plan()
        os.rename(source, self.tmp / "moved_away.jpg")
        result = self._apply(action)
        self.assertEqual(result.status, "Skipped")
        self.assertFalse(destination.exists())

    def test_source_changed_since_planning_is_skipped(self):
        """SC-13: a changed size means the plan is stale; do not move."""
        source, destination, action = self._plan()
        with open(source, "ab") as handle:
            handle.write(b"appended after planning")
        result = self._apply(action)
        self.assertEqual(result.status, "Skipped")
        self.assertTrue(source.exists())
        self.assertFalse(destination.exists())

    def test_source_mtime_changed_since_planning_is_skipped(self):
        """SC-13: a changed modification time also invalidates the plan."""
        source, destination, action = self._plan()
        stat = os.stat(source)
        os.utime(source, (stat.st_atime, stat.st_mtime + 300))
        result = self._apply(action)
        self.assertEqual(result.status, "Skipped")
        self.assertTrue(source.exists())

    def test_source_outside_authorized_roots_is_skipped(self):
        """SC-13/SC-11: the source must be inside an authorized root."""
        stranger = seed_file(self.tmp / "outside", "stranger.jpg", b"not yours")
        action = make_action(stranger, self.root / "Images" / "stranger.jpg")
        result = self._apply(action)
        self.assertEqual(result.status, "Skipped")
        self.assertTrue(stranger.exists())
        self.assertFalse((self.root / "Images" / "stranger.jpg").exists())

    def test_destination_outside_authorized_roots_is_skipped(self):
        """SC-13: the destination must stay inside the intended root."""
        source, _, _ = self._plan()
        escape = self.tmp / "escape" / "photo.jpg"
        result = self._apply(make_action(source, escape))
        self.assertEqual(result.status, "Skipped")
        self.assertTrue(source.exists())
        self.assertFalse(escape.exists())

    def test_destination_using_dotdot_to_escape_is_skipped(self):
        """SC-13: path traversal in a destination is normalised before the check."""
        source, _, _ = self._plan()
        sneaky = self.root / "Images" / ".." / ".." / "escape" / "photo.jpg"
        result = self._apply(make_action(source, sneaky))
        self.assertEqual(result.status, "Skipped")
        self.assertTrue(source.exists())
        self.assertFalse((self.tmp / "escape").exists())

    def test_existing_destination_is_never_overwritten(self):
        """SC-03/SC-13: a destination that appeared after planning is a collision."""
        source, destination, action = self._plan()
        seed_file(destination.parent, destination.name, b"PRECIOUS EXISTING DATA")
        result = self._apply(action)
        self.assertEqual(result.status, "Skipped")
        self.assertEqual(destination.read_bytes(), b"PRECIOUS EXISTING DATA")
        self.assertEqual(source.read_bytes(), b"payload")

    def test_symlink_source_is_skipped(self):
        """SC-10/SC-12: a source that became a symlink is uncertainty, so skip."""
        real = seed_file(self.tmp / "outside", "real.jpg", b"target data")
        link = self.root / "link.jpg"
        make_symlink(link, real, False)
        action = app.PlannedAction(
            action_id="A-0002", action_type="organize", source=link,
            destination=self.root / "Images" / "link.jpg", size=len(b"target data"),
            mtime=os.stat(real).st_mtime, sha256=None, reason="test", status="Planned")
        result = self._apply(action)
        self.assertEqual(result.status, "Skipped")
        self.assertTrue(real.exists())
        self.assertFalse((self.root / "Images" / "link.jpg").exists())

    def test_empty_directory_move_completes(self):
        """SC-16/Q4: a genuinely empty directory can be quarantined."""
        source = seed_dir(self.root, "empty1")
        destination = self.root / (REVIEW_PREFIX + "20260101_000000") / "Empty_Folders" / "empty1"
        result = self._apply(make_action(source, destination, action_type="empty_folder"))
        self.assertEqual(result.status, "Completed")
        self.assertTrue(destination.is_dir())
        self.assertFalse(source.exists())

    def test_directory_that_gained_content_is_not_moved(self):
        """SC-16/SC-13: never quarantine a directory that is no longer empty."""
        source = seed_dir(self.root, "empty1")
        destination = self.root / (REVIEW_PREFIX + "20260101_000000") / "Empty_Folders" / "empty1"
        action = make_action(source, destination, action_type="empty_folder")
        seed_file(source, "late_arrival.txt", b"user data")
        result = self._apply(action)
        self.assertEqual(result.status, "Skipped")
        self.assertEqual((source / "late_arrival.txt").read_bytes(), b"user data")
        self.assertFalse(destination.exists())

    def test_cross_filesystem_move_is_skipped_logged_and_never_copied(self):
        """SC-04/C1: EXDEV means skip. No copy-then-remove path exists."""
        source, destination, action = self._plan()
        with simulate_cross_device() as recorders:
            with self.assertLogs(level="INFO") as captured:
                result = self._apply(action)
        self.assertEqual(result.status, "Skipped")
        self.assertTrue(str(result.error or "").strip())
        self.assertEqual(source.read_bytes(), b"payload")
        self.assertFalse(destination.exists())
        for name, recorder in recorders.items():
            self.assertFalse(recorder.called, "shutil.%s must never be used (SC-04)" % name)
        joined = "\n".join(captured.output).lower()
        self.assertTrue(source.name.lower() in joined or "skip" in joined)

    def test_other_filesystem_errors_record_failure_and_preserve_the_source(self):
        """SC-05: an exception during the move is Failed; source intact; no partial destination."""
        source, destination, action = self._plan()
        with fail_moves_for(source, OSError(errno.EIO, "injected I/O failure")):
            result = self._apply(action)
        self.assertEqual(result.status, "Failed")
        self.assertTrue(str(result.error or "").strip())
        self.assertEqual(source.read_bytes(), b"payload")
        self.assertFalse(destination.exists())


# ---------------------------------------------------------------------------
# Organization end to end (tests 4, 8, 9; Q1, Q2)  SC-03, SC-10, SC-13, SC-14
# ---------------------------------------------------------------------------

@requires_app
class TestOrganizeEndToEnd(SandboxCase):

    def _apply(self, *roots):
        args = []
        for root in (roots or [self.root]):
            args += ["--root", root]
        result = self.run_cli(*args, "--apply", "--yes")
        self.assertEqual(result.code, 0, result.text)
        return result

    def test_files_land_in_category_folders_with_names_preserved(self):
        """SC-10: root/Category/original-name, exact case kept, nothing left behind."""
        plan = {
            "Photo.JPG": ("Images", b"img-1"), "song.mp3": ("Audio", b"aud-2"),
            "Notes.TXT": ("Documents", b"doc-3"), "Backup.tar.gz": ("Archives", b"arc-4"),
            "setup.exe": ("Installers", b"ins-5"), "main.py": ("Code", b"cod-6"),
            "clip.mp4": ("Videos", b"vid-7"), "README": ("Other", b"oth-8"),
            "data.xyz": ("Other", b"oth-9"),
        }
        for name, (_, data) in plan.items():
            seed_file(self.root, name, data)
        before = snapshot_tree(self.root)
        self._apply()
        for name, (category, data) in plan.items():
            with self.subTest(name=name):
                self.assertIn(name, os.listdir(self.root / category))
                self.assertEqual((self.root / category / name).read_bytes(), data)
                self.assertNotIn(name, os.listdir(self.root))
        self.assertEqual(file_hashes(before), file_hashes(snapshot_tree(self.root)))

    def test_only_top_level_files_are_organized(self):
        """Q1: files in subfolders stay exactly where they are."""
        seed_file(self.root / "sub", "inner.png", b"inner-png")
        seed_file(self.root / "sub" / "deeper", "deep.txt", b"deep-txt")
        seed_file(self.root, "top.png", b"top-png")
        self._apply()
        self.assertTrue((self.root / "sub" / "inner.png").exists())
        self.assertTrue((self.root / "sub" / "deeper" / "deep.txt").exists())
        self.assertTrue((self.root / "Images" / "top.png").exists())
        self.assertFalse((self.root / "Images" / "inner.png").exists())

    def test_name_collision_gets_a_deterministic_suffix_and_nothing_is_overwritten(self):
        """SC-03: photo.jpg collides, so the mover gets photo__1.jpg and existing data survives."""
        seed_file(self.root / "Images", "photo.jpg", b"AAA")
        seed_file(self.root, "photo.jpg", b"BBB")
        self._apply()
        self.assertEqual((self.root / "Images" / "photo.jpg").read_bytes(), b"AAA")
        moved = [p.name for p in (self.root / "Images").iterdir() if p.read_bytes() == b"BBB"]
        self.assertEqual(moved, ["photo__1.jpg"])

    def test_collision_suffix_skips_names_that_are_already_taken(self):
        """SC-03: photo__1.jpg is taken, so the next free name is photo__2.jpg."""
        seed_file(self.root / "Images", "photo.jpg", b"AAA")
        seed_file(self.root / "Images", "photo__1.jpg", b"CCC")
        seed_file(self.root, "photo.jpg", b"BBB")
        self._apply()
        images = self.root / "Images"
        self.assertEqual((images / "photo.jpg").read_bytes(), b"AAA")
        self.assertEqual((images / "photo__1.jpg").read_bytes(), b"CCC")
        moved = [p.name for p in images.iterdir() if p.read_bytes() == b"BBB"]
        self.assertEqual(moved, ["photo__2.jpg"])

    def test_collision_on_a_multi_part_extension_keeps_the_whole_chain(self):
        """SC-03 (test 9): backup.tar.gz becomes backup__1.tar.gz, never backup.tar__1.gz."""
        seed_file(self.root / "Archives", "backup.tar.gz", b"AAA")
        seed_file(self.root, "backup.tar.gz", b"BBB")
        self._apply()
        archives = self.root / "Archives"
        self.assertEqual(sorted(os.listdir(archives)), ["backup.tar.gz", "backup__1.tar.gz"])
        self.assertEqual((archives / "backup.tar.gz").read_bytes(), b"AAA")
        self.assertEqual((archives / "backup__1.tar.gz").read_bytes(), b"BBB")

    def test_collision_on_a_file_without_extension(self):
        """SC-03: README collides, so the mover becomes README__1 (no invented extension)."""
        seed_file(self.root / "Other", "README", b"AAA")
        seed_file(self.root, "README", b"BBB")
        self._apply()
        other = self.root / "Other"
        self.assertEqual(sorted(os.listdir(other)), ["README", "README__1"])
        self.assertEqual((other / "README__1").read_bytes(), b"BBB")

    def test_collision_preserves_extension_case(self):
        """SC-03 (test 9): IMG.JPG collides, so the mover becomes IMG__1.JPG."""
        seed_file(self.root / "Images", "IMG.JPG", b"AAA")
        seed_file(self.root, "IMG.JPG", b"BBB")
        self._apply()
        images = self.root / "Images"
        self.assertEqual(sorted(os.listdir(images)), ["IMG.JPG", "IMG__1.JPG"])
        self.assertEqual((images / "IMG__1.JPG").read_bytes(), b"BBB")

    @windows_only
    def test_case_only_difference_is_a_collision_on_windows(self):
        """SC-03: Photo.JPG and photo.jpg are the same Windows file name; nothing is overwritten."""
        seed_file(self.root / "Images", "photo.jpg", b"AAA")
        seed_file(self.root, "Photo.JPG", b"BBB")
        self._apply()
        entries = {p.name: p.read_bytes() for p in (self.root / "Images").iterdir()}
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries.get("photo.jpg"), b"AAA")
        self.assertIn(b"BBB", entries.values())

    def test_duplicate_is_quarantined_and_the_retained_copy_is_untouched(self):
        """SC-01/SC-14: the duplicate moves to Duplicates, the retained copy stays, nothing is lost."""
        seed_file(self.root / "Documents", "report.txt", b"REPORT-X")
        seed_file(self.root, "report_copy.txt", b"REPORT-X")
        before = snapshot_tree(self.root)
        self._apply()
        reviews = review_dirs(self.root)
        self.assertEqual(len(reviews), 1)
        self.assertRegex(reviews[0].name, r"^_Review_Delete_\d{8}_\d{6}$")
        quarantined = reviews[0] / "Duplicates" / "report_copy.txt"
        self.assertEqual(quarantined.read_bytes(), b"REPORT-X")
        self.assertFalse((self.root / "report_copy.txt").exists())
        self.assertEqual(os.listdir(self.root / "Documents"), ["report.txt"])
        self.assertEqual((self.root / "Documents" / "report.txt").read_bytes(), b"REPORT-X")
        self.assertEqual(file_hashes(before), file_hashes(snapshot_tree(self.root)))

    def test_same_named_duplicates_never_overwrite_each_other_in_review(self):
        """SC-03/SC-01: two quarantined files called dup.txt both survive."""
        seed_file(self.root / "Documents", "report.txt", b"REPORT-X")
        seed_file(self.root / "a", "dup.txt", b"REPORT-X")
        seed_file(self.root / "b", "dup.txt", b"REPORT-X")
        before = snapshot_tree(self.root)
        self._apply()
        reviews = review_dirs(self.root)
        self.assertEqual(len(reviews), 1)
        quarantined = [p for p in (reviews[0] / "Duplicates").rglob("*")
                       if p.is_file() and p.read_bytes() == b"REPORT-X"]
        self.assertEqual(len(quarantined), 2)
        self.assertEqual((self.root / "Documents" / "report.txt").read_bytes(), b"REPORT-X")
        self.assertFalse((self.root / "a" / "dup.txt").exists())
        self.assertFalse((self.root / "b" / "dup.txt").exists())
        self.assertEqual(file_hashes(before), file_hashes(snapshot_tree(self.root)))

    def test_identical_files_in_different_roots_are_not_duplicates(self):
        """Q2: duplicate scope is per root; a twin in another root never causes a move."""
        root_a, root_b = seed_dir(self.tmp, "rootA"), seed_dir(self.tmp, "rootB")
        seed_file(root_a / "Documents", "same.txt", b"twin")
        seed_file(root_b / "Documents", "same.txt", b"twin")
        before = (snapshot_tree(root_a), snapshot_tree(root_b))
        self._apply(root_a, root_b)
        self.assertEqual(before, (snapshot_tree(root_a), snapshot_tree(root_b)))
        self.assertEqual(review_dirs(root_a), [])
        self.assertEqual(review_dirs(root_b), [])

    def test_top_level_twins_in_two_roots_are_each_organized_locally(self):
        """Q2: each root organizes its own copy; neither is quarantined."""
        root_a, root_b = seed_dir(self.tmp, "rootA"), seed_dir(self.tmp, "rootB")
        seed_file(root_a, "same.txt", b"twin")
        seed_file(root_b, "same.txt", b"twin")
        self._apply(root_a, root_b)
        self.assertEqual((root_a / "Documents" / "same.txt").read_bytes(), b"twin")
        self.assertEqual((root_b / "Documents" / "same.txt").read_bytes(), b"twin")
        self.assertEqual(review_dirs(root_a), [])
        self.assertEqual(review_dirs(root_b), [])


# ---------------------------------------------------------------------------
# Review-folder exclusion (test 22)  SC-12, SC-02
# ---------------------------------------------------------------------------

@requires_app
class TestReviewFolderExclusion(SandboxCase):

    def _quarantine_one_duplicate(self) -> Path:
        seed_file(self.root / "Documents", "report.txt", b"REPORT-X")
        seed_file(self.root, "report_copy.txt", b"REPORT-X")
        result = self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertEqual(result.code, 0, result.text)
        reviews = review_dirs(self.root)
        self.assertEqual(len(reviews), 1)
        return reviews[0]

    def test_review_folder_contents_are_never_touched_on_a_rerun(self):
        """SC-02/SC-12: files inside a review folder are not organized, deduplicated or renamed."""
        review = self._quarantine_one_duplicate()
        seed_file(review / "Duplicates", "stray.jpg", b"STRAY")
        seed_file(review / "Duplicates", "extra_twin.txt", b"REPORT-X")
        before = snapshot_tree(self.root)
        result = self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertEqual(result.code, 0, result.text)
        self.assertEqual(before, snapshot_tree(self.root))

    def test_review_folder_is_never_accepted_as_a_scan_root_on_the_command_line(self):
        """SC-11/SC-12: pointing --root at a quarantine folder is refused."""
        review = self._quarantine_one_duplicate()
        before = snapshot_tree(self.root)
        result = self.run_cli("--root", review, "--apply", "--yes")
        self.assertNotEqual(result.code, 0)
        self.assertEqual(before, snapshot_tree(self.root))

    def test_review_folder_name_and_layout_follow_the_contract(self):
        """SC-02: timestamped _Review_Delete_ folder with a Duplicates subfolder."""
        review = self._quarantine_one_duplicate()
        self.assertRegex(review.name, r"^_Review_Delete_\d{8}_\d{6}$")
        self.assertTrue((review / "Duplicates").is_dir())


# ---------------------------------------------------------------------------
# Idempotency (test 23)  SC-06, SC-12
# ---------------------------------------------------------------------------

def root_path_strings(manifest, root: Path) -> set:
    prefix = norm(root)
    found = set()
    for record in iter_dicts(load_manifest(manifest)):
        for value in record.values():
            if isinstance(value, str) and norm(value).startswith(prefix):
                found.add(norm(value))
    return found


@requires_app
class TestIdempotency(SandboxCase):

    def _seed(self):
        seed_file(self.root, "Photo.JPG", b"photo-1")
        seed_file(self.root, "notes.txt", b"notes-2")
        seed_file(self.root / "sub", "keep.png", b"keep-3")
        seed_file(self.root / "Documents", "existing.pdf", b"existing-4")

    def test_repeated_apply_changes_nothing_after_the_first_run(self):
        """SC-06: files already in place are untouched; no new folders appear."""
        self._seed()
        first = self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertEqual(first.code, 0, first.text)
        after_first = snapshot_tree(self.root)
        second = self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertEqual(second.code, 0, second.text)
        self.assertEqual(after_first, snapshot_tree(self.root))

    def test_dry_run_after_apply_proposes_nothing_for_organized_files(self):
        """SC-06/SC-19: a settled tree yields no Planned operations."""
        self._seed()
        self.run_cli("--root", self.root, "--apply", "--yes")
        known = set(all_manifests(self.out_dir))
        result = self.run_cli("--root", self.root)
        self.assertEqual(result.code, 0, result.text)
        fresh = [m for m in all_manifests(self.out_dir) if m not in known]
        self.assertTrue(fresh, "a dry-run must still write a manifest")
        newest = max(fresh, key=lambda m: m.stat().st_mtime_ns)
        for path in self.root.rglob("*"):
            if path.is_file():
                with self.subTest(path=path.name):
                    self.assertNotIn("Planned", statuses_for_source(newest, path))

    def test_same_input_state_produces_the_same_plan(self):
        """SC-06: two dry-runs over identical state propose identical paths."""
        for name, data in BASIC_FILES.items():
            seed_file(self.root, name, data)
        self.run_cli("--root", self.root)
        first_set = set(all_manifests(self.out_dir))
        first_paths = set()
        for manifest in first_set:
            first_paths |= root_path_strings(manifest, self.root)
        self.run_cli("--root", self.root)
        second_paths = set()
        for manifest in all_manifests(self.out_dir):
            if manifest not in first_set:
                second_paths |= root_path_strings(manifest, self.root)
        self.assertTrue(first_paths)
        self.assertEqual(first_paths, second_paths)


# ---------------------------------------------------------------------------
# Empty-folder detection (test 21)  SC-16
# ---------------------------------------------------------------------------

@requires_app
class TestEmptyFolderDetection(SandboxCase):

    def test_only_genuinely_empty_directories_are_reported(self):
        """SC-16: roots, hidden, category, review, excluded and non-empty dirs never qualify."""
        seed_dir(self.root, "empty1")
        seed_dir(self.root / "outer", "inner_empty")
        seed_file(self.root / "has_file", "f.txt")
        seed_file(self.root / "only_hidden_inside", ".secret")
        seed_dir(self.root, ".hidden_empty")
        seed_dir(self.root / ".hidden_dir", "empty_inside")
        seed_dir(self.root, "Images")
        seed_dir(self.root, "Other")
        seed_dir(self.root / (REVIEW_PREFIX + "20260101_000000"), "Duplicates")
        excluded = seed_dir(self.root, "excluded_empty")
        found = app.find_empty_dirs(self.root, excludes=[excluded])
        self.assertEqual(rel_set(self.root, found), {"empty1", "outer/inner_empty"})

    def test_a_directory_holding_only_a_hidden_file_is_not_empty(self):
        """SC-16: hidden content still counts as content."""
        seed_file(self.root / "looks_empty", ".hidden_data")
        self.assertEqual(rel_set(self.root, app.find_empty_dirs(self.root)), set())

    def test_an_empty_root_is_never_reported_as_an_empty_folder(self):
        """SC-16: the root itself is never a candidate."""
        fresh = seed_dir(self.tmp, "fresh_empty_root")
        self.assertEqual(list(app.find_empty_dirs(fresh)), [])

    def test_directory_symlinks_are_not_followed_or_reported(self):
        """SC-16/SC-12: a link to an empty directory is not an empty folder of ours."""
        outside = seed_dir(self.tmp, "outside_empty")
        make_symlink(self.root / "link_to_empty", outside, True)
        found = app.find_empty_dirs(self.root)
        self.assertEqual(rel_set(self.root, found), set())

    def test_detection_never_modifies_the_filesystem(self):
        """SC-16: detection is analysis only."""
        seed_dir(self.root, "empty1")
        before = snapshot_tree(self.tmp)
        app.find_empty_dirs(self.root)
        self.assertEqual(before, snapshot_tree(self.tmp))

    def test_apply_quarantines_only_genuinely_empty_directories(self):
        """SC-16/Q4: emptied-by-this-run parents are never inferred empty; hidden and full dirs stay."""
        seed_dir(self.root, "empty1")
        seed_dir(self.root / "outer", "inner_empty")
        seed_file(self.root / "has_file", "f.dat", b"has-file-data")
        seed_dir(self.root, ".hidden_empty")
        seed_file(self.root / "Documents", "report.txt", b"REPORT-X")
        seed_file(self.root / "dupdir", "report_copy2.txt", b"REPORT-X")
        before = snapshot_tree(self.root)
        result = self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertEqual(result.code, 0, result.text)
        reviews = review_dirs(self.root)
        self.assertEqual(len(reviews), 1)
        empty_area = reviews[0] / "Empty_Folders"
        self.assertTrue((empty_area / "empty1").is_dir())
        self.assertEqual(len(list(empty_area.rglob("inner_empty"))), 1)
        self.assertFalse((self.root / "empty1").exists())
        self.assertFalse((self.root / "outer" / "inner_empty").exists())
        for stays in ("outer", "dupdir", "has_file", ".hidden_empty"):
            with self.subTest(stays=stays):
                self.assertTrue((self.root / stays).is_dir())
        self.assertEqual(os.listdir(self.root / "dupdir"), [])
        self.assertTrue(list((reviews[0] / "Duplicates").rglob("report_copy2.txt")))
        self.assertEqual(file_hashes(before), file_hashes(snapshot_tree(self.root)))


# ---------------------------------------------------------------------------
# Empty-folder undo (Q4)  SC-16, SC-18
# ---------------------------------------------------------------------------

@requires_app
class TestEmptyFolderUndo(SandboxCase):

    def _apply_empty_dir(self):
        original = seed_dir(self.root, "empty1")
        result = self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertEqual(result.code, 0, result.text)
        reviews = review_dirs(self.root)
        self.assertEqual(len(reviews), 1)
        quarantined = reviews[0] / "Empty_Folders" / "empty1"
        self.assertTrue(quarantined.is_dir())
        self.assertFalse(original.exists())
        return original, quarantined, self.applied_manifest(original)

    def test_restore_moves_the_empty_directory_back(self):
        """SC-18/Q4: a still-empty quarantined directory returns to its original path."""
        original, quarantined, manifest = self._apply_empty_dir()
        result = self.restore(manifest)
        self.assertEqual(count_of(result, "restored"), 1)
        self.assertTrue(original.is_dir())
        self.assertEqual(os.listdir(original), [])
        self.assertFalse(quarantined.exists())

    def test_preview_does_not_move_the_directory(self):
        """SC-09/SC-18: undo preview changes nothing."""
        original, quarantined, manifest = self._apply_empty_dir()
        before = snapshot_tree(self.root)
        self.restore(manifest, apply=False)
        self.assertEqual(before, snapshot_tree(self.root))
        self.assertFalse(original.exists())

    def test_restore_refuses_when_the_quarantined_directory_is_no_longer_empty(self):
        """SC-16/SC-18: if the user put data in it, it is not restored as an empty folder."""
        original, quarantined, manifest = self._apply_empty_dir()
        seed_file(quarantined, "added_later.txt", b"user data")
        result = self.restore(manifest)
        self.assertGreaterEqual(count_of(result, "skipped"), 1)
        self.assertEqual((quarantined / "added_later.txt").read_bytes(), b"user data")
        self.assertFalse(original.exists())

    def test_restore_never_replaces_a_file_at_the_original_path(self):
        """SC-18: an occupied original path blocks the restore and nothing is overwritten."""
        original, quarantined, manifest = self._apply_empty_dir()
        seed_file(self.root, "empty1", b"i am a file now")
        result = self.restore(manifest)
        self.assertGreaterEqual(count_of(result, "skipped"), 1)
        self.assertEqual(original.read_bytes(), b"i am a file now")
        self.assertTrue(quarantined.is_dir())

    def test_restore_never_merges_into_a_recreated_directory(self):
        """SC-18: an existing directory at the original path also blocks the restore."""
        original, quarantined, manifest = self._apply_empty_dir()
        seed_dir(self.root, "empty1")
        result = self.restore(manifest)
        self.assertGreaterEqual(count_of(result, "skipped"), 1)
        self.assertTrue(original.is_dir())
        self.assertTrue(quarantined.is_dir())

    def test_missing_quarantined_directory_is_skipped_without_error(self):
        """SC-18: if the quarantined directory vanished there is nothing to restore."""
        original, quarantined, manifest = self._apply_empty_dir()
        os.rename(quarantined, self.tmp / "stash_empty1")
        result = self.restore(manifest)
        self.assertGreaterEqual(count_of(result, "skipped"), 1)
        self.assertFalse(original.exists())
        self.assertTrue((self.tmp / "stash_empty1").is_dir())

    def test_restore_leaves_the_manifest_untouched(self):
        """SC-17/C3: restoring never rewrites the manifest that drove it."""
        _, _, manifest = self._apply_empty_dir()
        before = manifest.read_bytes()
        self.restore(manifest)
        self.assertEqual(manifest.read_bytes(), before)


# ---------------------------------------------------------------------------
# write_manifest / journal  SC-17, C3
# ---------------------------------------------------------------------------

@requires_app
class TestManifestJournal(SandboxCase):

    def _refusals(self):
        extra = (app.ManifestError,) if hasattr(app, "ManifestError") else ()
        return (FileExistsError,) + extra

    def test_each_run_gets_its_own_json_file_named_with_the_run_id(self):
        """SC-17/C3: unique per-run filenames, valid JSON, payload preserved."""
        manifests = seed_dir(self.out_dir, "manifests")
        payload_a = {"run_id": "run-A", "actions": []}
        payload_b = {"run_id": "run-B", "actions": []}
        first = Path(app.write_manifest(manifests, "run-A", payload_a))
        second = Path(app.write_manifest(manifests, "run-B", payload_b))
        self.assertNotEqual(norm(first), norm(second))
        self.assertIn("run-A", first.name)
        self.assertIn("run-B", second.name)
        for path, payload in ((first, payload_a), (second, payload_b)):
            loaded = json.loads(path.read_text(encoding="utf-8"))
            for key, value in payload.items():
                self.assertEqual(loaded.get(key), value)

    def test_an_existing_manifest_is_never_overwritten(self):
        """SC-17/C3: reusing a run id either refuses or writes a new file, never replaces."""
        manifests = seed_dir(self.out_dir, "manifests")
        first = Path(app.write_manifest(manifests, "run-A", {"run_id": "run-A", "actions": ["one"]}))
        first_bytes = first.read_bytes()
        try:
            second = Path(app.write_manifest(manifests, "run-A", {"run_id": "run-A", "actions": ["two"]}))
        except self._refusals():
            second = None
        self.assertEqual(first.read_bytes(), first_bytes)
        if second is not None:
            self.assertNotEqual(norm(second), norm(first))
            self.assertTrue(second.exists())

    def test_a_failed_write_leaves_prior_manifests_intact(self):
        """SC-17/C3: a write that blows up midway cannot damage earlier manifests."""
        manifests = seed_dir(self.out_dir, "manifests")
        first = Path(app.write_manifest(manifests, "run-A", {"run_id": "run-A", "actions": []}))
        before = {norm(p): p.read_bytes() for p in manifests.iterdir()}
        with self.assertRaises(Exception):
            app.write_manifest(manifests, "run-C", {"run_id": "run-C", "bad": object()})
        for path, data in before.items():
            self.assertEqual(Path(path).read_bytes(), data)
        self.assertTrue(first.exists())

    def test_every_dry_run_adds_a_new_manifest_and_old_ones_never_change(self):
        """SC-17/C3: append-only journal across real runs, even within the same second."""
        for name, data in BASIC_FILES.items():
            seed_file(self.root, name, data)
        self.run_cli("--root", self.root)
        first_set = all_manifests(self.out_dir)
        first_bytes = {norm(p): p.read_bytes() for p in first_set}
        self.assertTrue(first_set)
        self.run_cli("--root", self.root)
        second_set = all_manifests(self.out_dir)
        self.assertGreater(len(second_set), len(first_set))
        self.assertEqual(len({p.name for p in second_set}), len(second_set))
        for path in first_set:
            self.assertEqual(path.read_bytes(), first_bytes[norm(path)])

    def test_manifests_are_never_written_inside_a_scan_root(self):
        """SC-06/C4: artifacts live under the home output directory, not in user data."""
        for name, data in BASIC_FILES.items():
            seed_file(self.root, name, data)
        self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertEqual(sorted(self.root.rglob("manifest_*.json")), [])
        self.assertTrue(all_manifests(self.out_dir))


# ---------------------------------------------------------------------------
# restore_from_manifest (tests 24, 25, 26)  SC-09, SC-18
# ---------------------------------------------------------------------------

@requires_app
class TestRestoreFromManifest(SandboxCase):

    def _assert_others_restored(self, skip_name):
        for name, data in BASIC_FILES.items():
            if name != skip_name:
                with self.subTest(restored=name):
                    self.assertEqual((self.root / name).read_bytes(), data)

    def test_preview_modifies_nothing(self):
        """SC-09 (test 24): restore without apply is a pure preview."""
        _, _, manifest = self.apply_basic()
        after_apply = snapshot_tree(self.root)
        manifest_bytes = manifest.read_bytes()
        result = self.restore(manifest, apply=False)
        self.assertEqual(after_apply, snapshot_tree(self.root))
        self.assertEqual(count_of(result, "restored"), 0)
        self.assertEqual(manifest.read_bytes(), manifest_bytes)

    def test_apply_restores_verified_content_byte_for_byte(self):
        """SC-18 (test 26): size and SHA-256 identical to before the move."""
        _, before, manifest = self.apply_basic()
        result = self.restore(manifest)
        self.assertEqual(count_of(result, "restored"), len(BASIC_FILES))
        self.assertEqual(count_of(result, "failed"), 0)
        self.assertEqual(files_only(before), files_only(snapshot_tree(self.root)))
        for name, data in BASIC_FILES.items():
            self.assertEqual(os.path.getsize(self.root / name), len(data))

    def test_restore_leaves_the_manifest_untouched_and_writes_a_separate_report(self):
        """SC-17/C3: Reversed is recorded in a new undo report, never by editing the manifest."""
        _, _, manifest = self.apply_basic()
        manifest_bytes = manifest.read_bytes()
        files_before = self.out_dir_files()
        self.restore(manifest)
        self.assertEqual(manifest.read_bytes(), manifest_bytes)
        self.assertTrue(self.out_dir_files() - files_before,
                        "undo must write a separate execution report")

    def test_restore_never_overwrites_an_occupied_original_path(self):
        """SC-18 (test 25): a new file at the original path blocks that restore only."""
        self.apply_basic_files = None
        originals, _, manifest = self.apply_basic()
        occupant = seed_file(self.root, "photo.jpg", b"NEW USER FILE")
        result = self.restore(manifest)
        self.assertEqual(occupant.read_bytes(), b"NEW USER FILE")
        self.assertEqual((self.root / "Images" / "photo.jpg").read_bytes(), BASIC_FILES["photo.jpg"])
        self.assertGreaterEqual(count_of(result, "skipped"), 1)
        self._assert_others_restored("photo.jpg")

    def test_tampered_content_of_the_same_size_is_not_restored(self):
        """SC-18: the SHA-256 check catches a same-length substitution."""
        _, _, manifest = self.apply_basic()
        moved = self.root / "Documents" / "notes.txt"
        tampered = b"notes-bytes-X"
        self.assertEqual(len(tampered), len(BASIC_FILES["notes.txt"]))
        rewrite_file(moved, tampered)
        result = self.restore(manifest)
        self.assertGreaterEqual(count_of(result, "skipped") + count_of(result, "failed"), 1)
        self.assertEqual(moved.read_bytes(), tampered)
        self.assertFalse((self.root / "notes.txt").exists())
        self._assert_others_restored("notes.txt")

    def test_tampered_content_of_a_different_size_is_not_restored(self):
        """SC-18: the size check catches a modified file."""
        _, _, manifest = self.apply_basic()
        moved = self.root / "Documents" / "notes.txt"
        rewrite_file(moved, b"notes-tampered-and-much-longer")
        result = self.restore(manifest)
        self.assertGreaterEqual(count_of(result, "skipped") + count_of(result, "failed"), 1)
        self.assertEqual(moved.read_bytes(), b"notes-tampered-and-much-longer")
        self.assertFalse((self.root / "notes.txt").exists())
        self._assert_others_restored("notes.txt")

    def test_missing_moved_file_is_skipped_without_aborting(self):
        """SC-18: a moved file that is gone is reported; other restores still run."""
        _, _, manifest = self.apply_basic()
        stash = seed_dir(self.tmp, "stash")
        os.rename(self.root / "Images" / "photo.jpg", stash / "photo.jpg")
        result = self.restore(manifest)
        self.assertGreaterEqual(count_of(result, "skipped") + count_of(result, "failed"), 1)
        self.assertFalse((self.root / "photo.jpg").exists())
        self.assertTrue((stash / "photo.jpg").exists())
        self._assert_others_restored("photo.jpg")

    def test_restore_target_outside_the_manifest_roots_is_refused(self):
        """SC-18/SC-22: a doctored manifest cannot make undo write outside permitted scope."""
        originals, _, manifest = self.apply_basic()
        outside = self.tmp / "outside" / "photo.jpg"
        tampered, replaced = rewrite_strings(load_manifest(manifest),
                                             str(originals["photo.jpg"]), str(outside))
        self.assertGreater(replaced, 0, "manifest must record absolute original path strings")
        doctored = self.tmp / "tampered_manifest.json"
        doctored.write_text(json.dumps(tampered), encoding="utf-8")
        self.restore(doctored)
        self.assertFalse(outside.exists())
        self.assertFalse(outside.parent.exists())
        self.assertTrue((self.root / "Images" / "photo.jpg").exists())

    def test_only_completed_operations_are_restored(self):
        """SC-18: a Failed operation is never 'restored', even if its destination is occupied."""
        a = seed_file(self.root, "a.jpg", b"AAA")
        b = seed_file(self.root, "b.jpg", b"BBB")
        with fail_moves_for(a, OSError(errno.EIO, "injected I/O failure")):
            self.run_cli("--root", self.root, "--apply", "--yes")
        manifest = self.applied_manifest(b)
        intruder = seed_file(self.root / "Images", "a.jpg", b"unrelated user data")
        self.restore(manifest)
        self.assertEqual(intruder.read_bytes(), b"unrelated user data")
        self.assertEqual(a.read_bytes(), b"AAA")
        self.assertEqual(b.read_bytes(), b"BBB")
        self.assertFalse((self.root / "Images" / "b.jpg").exists())

    def test_a_second_restore_is_a_safe_no_op(self):
        """SC-18: repeating an undo cannot overwrite or lose anything."""
        _, before, manifest = self.apply_basic()
        self.restore(manifest)
        after_first = snapshot_tree(self.root)
        self.restore(manifest)
        self.assertEqual(files_only(after_first), files_only(snapshot_tree(self.root)))
        self.assertEqual(files_only(before), files_only(snapshot_tree(self.root)))


# ---------------------------------------------------------------------------
# Failed and interrupted operations (test 29)  SC-05, SC-20
# ---------------------------------------------------------------------------

@requires_app
class TestFailureRecording(SandboxCase):

    def test_failed_move_is_recorded_reported_and_preserved(self):
        """SC-05/SC-20: failure keeps the source, records Failed, logs it and exits non-zero."""
        a = seed_file(self.root, "a.jpg", b"AAA")
        b = seed_file(self.root, "b.jpg", b"BBB")
        c = seed_file(self.root, "c.jpg", b"CCC")
        before = snapshot_tree(self.root)
        with fail_moves_for(a, OSError(errno.EIO, "injected I/O failure")):
            result = self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertNotEqual(result.code, 0, "a partial failure must not exit as success")
        self.assertEqual(a.read_bytes(), b"AAA")
        self.assertFalse((self.root / "Images" / "a.jpg").exists())
        self.assertTrue((self.root / "Images" / "b.jpg").exists())
        self.assertTrue((self.root / "Images" / "c.jpg").exists())
        self.assertEqual(file_hashes(before), file_hashes(snapshot_tree(self.root)))
        status_a = union_statuses(self.out_dir, a)
        self.assertIn("Failed", status_a)
        self.assertNotIn("Completed", status_a)
        self.assertIn("Completed", union_statuses(self.out_dir, b))
        log_text = ""
        for log in self.out_dir.rglob("organize_cleanup.log"):
            log_text += log.read_text(encoding="utf-8", errors="replace")
        self.assertIn("a.jpg", result.text + log_text)

    def test_interruption_leaves_manifests_that_match_reality(self):
        """SC-05/SC-20 (test 29): after Ctrl+C every Completed record is true and nothing is lost."""
        paths = {name: seed_file(self.root, name, data)
                 for name, data in (("a.jpg", b"AAA"), ("b.jpg", b"BBB"), ("c.jpg", b"CCC"))}
        before = snapshot_tree(self.root)
        with fail_moves_for(paths["b.jpg"], KeyboardInterrupt()):
            self.run_cli("--root", self.root, "--apply", "--yes")
        self.assertEqual(file_hashes(before), file_hashes(snapshot_tree(self.root)))
        self.assertTrue(paths["b.jpg"].exists())
        self.assertTrue(all_manifests(self.out_dir),
                        "the manifest must be preserved after an interruption")
        for name, path in paths.items():
            with self.subTest(name=name):
                moved = (self.root / "Images" / name).exists() and not path.exists()
                recorded = "Completed" in union_statuses(self.out_dir, path)
                self.assertEqual(recorded, moved)


# ---------------------------------------------------------------------------
# Static analysis of organize_cleanup.py  SC-01, SC-21, SC-22, SC-23, R2, R6, R7
# ---------------------------------------------------------------------------

NETWORK_MODULES = frozenset({
    "socket", "ssl", "urllib", "urllib2", "urllib3", "http", "httplib", "requests",
    "httpx", "aiohttp", "ftplib", "smtplib", "poplib", "imaplib", "nntplib",
    "telnetlib", "xmlrpc", "socketserver", "webbrowser"})
ESCAPE_MODULES = frozenset({
    "send2trash", "ctypes", "_ctypes", "win32api", "win32file", "win32con", "winreg",
    "_winreg", "_winapi", "importlib", "runpy", "pickle", "marshal", "shelve"})
FORBIDDEN_MODULE_ATTRS = frozenset({
    ("os", "remove"), ("os", "unlink"), ("os", "rmdir"), ("os", "removedirs"),
    ("os", "replace"), ("os", "system"), ("os", "popen"), ("os", "chmod"),
    ("os", "chown"), ("os", "lchown"), ("os", "putenv"), ("os", "unsetenv"),
    ("shutil", "rmtree"), ("shutil", "move"), ("shutil", "copy"), ("shutil", "copy2"),
    ("shutil", "copyfile"), ("shutil", "copyfileobj"), ("shutil", "copytree"),
    ("shutil", "chown")})
FORBIDDEN_ANY_RECEIVER_ATTRS = frozenset({
    "unlink", "rmdir", "rmtree", "removedirs", "chmod", "lchmod", "chown", "lchown"})
FORBIDDEN_IDENTIFIERS = frozenset({"unlink", "rmdir", "rmtree", "removedirs", "send2trash"})
FORBIDDEN_BUILTIN_CALLS = frozenset({"eval", "exec", "compile", "__import__"})
DANGEROUS_COMMAND_TOKENS = frozenset({
    "del", "erase", "rm", "rmdir", "rd", "remove-item", "ri", "shred", "unlink",
    "cipher", "runas", "sudo", "doas", "pkexec"})
ENV_MUTATORS = frozenset({"update", "setdefault", "pop", "popitem", "clear"})


def scan_source_for_violations(source: str) -> list:
    """Return human-readable violations found in Python source text (AST and tokens)."""
    tree = ast.parse(source)
    found = set()
    parents = {}
    docstrings = set()
    aliases = {}
    subprocess_names = set()

    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
        if (isinstance(parent, ast.Expr) and isinstance(parent.value, ast.Constant)
                and isinstance(parent.value.value, str)):
            docstrings.add(id(parent.value))

    def check_module(name: str, line: int) -> None:
        top = name.split(".")[0]
        if top in NETWORK_MODULES:
            found.add("line %d: network-capable module %r (SC-21, SAFECLI-R6)" % (line, top))
        if top in ESCAPE_MODULES:
            found.add("line %d: forbidden module %r (SC-01/SC-22/SC-23)" % (line, top))
        if top not in sys.stdlib_module_names and top != "__future__":
            found.add("line %d: non-standard-library module %r (SC-23)" % (line, top))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                check_module(alias.name, node.lineno)
                top = alias.name.split(".")[0]
                aliases[alias.asname or top] = top
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                found.add("line %d: relative import (SC-23)" % node.lineno)
                continue
            check_module(node.module, node.lineno)
            top = node.module.split(".")[0]
            for alias in node.names:
                if (top, alias.name) in FORBIDDEN_MODULE_ATTRS:
                    found.add("line %d: from %s import %s (SC-01/SC-03/SC-04)"
                              % (node.lineno, top, alias.name))
                if alias.name == "*" and top in {"os", "shutil"}:
                    found.add("line %d: star import from %s" % (node.lineno, top))
                if top == "subprocess":
                    subprocess_names.add(alias.asname or alias.name)

    def check_subprocess_call(call: ast.Call) -> None:
        for sub in ast.walk(call):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]*", sub.value.lower()):
                    if token in DANGEROUS_COMMAND_TOKENS:
                        found.add("line %d: subprocess call mentions %r (SC-01/SC-22)"
                                  % (call.lineno, token))
        for keyword in call.keywords:
            if (keyword.arg == "shell" and isinstance(keyword.value, ast.Constant)
                    and keyword.value.value is True):
                found.add("line %d: subprocess with shell=True (SC-01/SC-22)" % call.lineno)

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_ANY_RECEIVER_ATTRS:
                found.add("line %d: attribute .%s (SC-01/SC-22)" % (node.lineno, node.attr))
            if isinstance(node.value, ast.Name):
                module = aliases.get(node.value.id)
                if module and (module, node.attr) in FORBIDDEN_MODULE_ATTRS:
                    found.add("line %d: %s.%s (SC-01/SC-03/SC-04/SC-17)"
                              % (node.lineno, module, node.attr))
                if module == "os" and node.attr == "environ":
                    parent = parents.get(node)
                    if isinstance(parent, ast.Subscript) and not isinstance(parent.ctx, ast.Load):
                        found.add("line %d: environment mutation (SAFECLI-R7)" % node.lineno)
                    if isinstance(parent, ast.Attribute) and parent.attr in ENV_MUTATORS:
                        found.add("line %d: environment mutation (SAFECLI-R7)" % node.lineno)
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                if func.id in FORBIDDEN_BUILTIN_CALLS:
                    found.add("line %d: builtin %s() (SC-23)" % (node.lineno, func.id))
                if func.id in subprocess_names:
                    check_subprocess_call(node)
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                module = aliases.get(func.value.id)
                if module == "subprocess":
                    check_subprocess_call(node)
                if module == "os" and func.attr == "startfile":
                    if len(node.args) != 1 or node.keywords:
                        found.add("line %d: os.startfile with extra arguments (SC-22)"
                                  % node.lineno)
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docstrings):
            if node.value in FORBIDDEN_IDENTIFIERS:
                found.add("line %d: string names a deletion primitive %r (SC-01)"
                          % (node.lineno, node.value))
            if re.search(r"\b(?:https?|ftp)://", node.value, re.IGNORECASE):
                found.add("line %d: URL literal in code (SC-21)" % node.lineno)

    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.NAME and token.string in FORBIDDEN_IDENTIFIERS:
            found.add("line %d: identifier %r (SC-01)" % (token.start[0], token.string))
    return sorted(found)


PLANTED_VIOLATIONS = [
    ("os.remove", "import os\nos.remove('x')"),
    ("aliased os.unlink", "import os as o\no.unlink('x')"),
    ("from os import rmdir", "from os import rmdir"),
    ("shutil.rmtree", "import shutil\nshutil.rmtree('x')"),
    ("Path.unlink", "from pathlib import Path\nPath('x').unlink()"),
    ("send2trash", "import send2trash"),
    ("socket", "import socket"),
    ("urllib submodule", "import urllib.request"),
    ("requests", "import requests"),
    ("webbrowser", "import webbrowser"),
    ("subprocess del", "import subprocess\nsubprocess.run(['cmd', '/c', 'del', 'x'])"),
    ("subprocess rm", "import subprocess\nsubprocess.run(['rm', '-rf', 'x'])"),
    ("subprocess shell Remove-Item", "import subprocess\nsubprocess.run('Remove-Item x', shell=True)"),
    ("from-imported subprocess sudo", "from subprocess import run\nrun(['sudo', 'x'])"),
    ("eval", "eval('1')"),
    ("getattr smuggling", "getattr(__import__('os'), 'unlink')"),
    ("environment write", "import os\nos.environ['A'] = '1'"),
    ("os.replace", "import os\nos.replace('a', 'b')"),
    ("shutil.move", "import shutil\nshutil.move('a', 'b')"),
    ("startfile runas verb", "import os\nos.startfile('x', 'runas')"),
    ("chmod", "import os\nos.chmod('x', 0o777)"),
    ("ctypes", "import ctypes"),
    ("URL literal", "target = 'https://example.com'"),
    ("third-party import", "import notstdlibpkg_xyz"),
    ("relative import", "from . import sibling"),
]

CLEAN_SNIPPETS = [
    ("ordinary os use", "import os\nimport hashlib\nprint(os.path.join('a', 'b'))"),
    ("list.remove is not a filesystem call", "items = [1]\nitems.remove(1)"),
    ("reading the environment", "import os\nvalue = os.environ.get('HOME')"),
    ("rename is the permitted move primitive", "import os\nos.rename('a', 'b')"),
    ("URL inside a docstring", '"""See https://example.com for details."""\nimport os'),
    ("re.compile is not builtin compile", "import re\npattern = re.compile('x')"),
]


@requires_app
class TestStaticAnalysis(unittest.TestCase):

    def test_application_source_has_no_forbidden_constructs(self):
        """SC-01/SC-21/SC-22/SC-23, SAFECLI-R2/R6/R7: no deletion, network, escalation or eval."""
        self.assertTrue(SOURCE_PATH.exists(), "organize_cleanup.py not found")
        violations = scan_source_for_violations(SOURCE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(violations, [], "\n".join(violations))

    def test_scanner_detects_every_planted_violation(self):
        """SC-01/SC-21/SC-23: the scanner itself is proven to flag what it claims to flag."""
        for label, snippet in PLANTED_VIOLATIONS:
            with self.subTest(label):
                self.assertTrue(scan_source_for_violations(snippet),
                                "scanner missed: %s" % label)

    def test_scanner_does_not_flag_legitimate_code(self):
        """SC-23: the scanner is precise enough not to cry wolf on safe constructs."""
        for label, snippet in CLEAN_SNIPPETS:
            with self.subTest(label):
                self.assertEqual(scan_source_for_violations(snippet), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

class TestV011Gates(unittest.TestCase):
    """v0.1.1 feature gates: temp_cache and custom log_path raise ConfigError."""

    def setUp(self):
        import organize_cleanup as app
        self.app = app
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self._patches = [
            mock.patch("pathlib.Path.home", return_value=self.home),
            mock.patch.object(app, "_home_resolved", return_value=self.home),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def _write_config(self, payload):
        p = self.tmp / "config.json"
        p.write_text(json.dumps(payload), encoding="utf-8")
        return str(p)

    def test_temp_enabled_true_raises_config_error(self):
        """Path B: temp.enabled=true raises ConfigError in v0.1.1."""
        p = self._write_config({"temp": {"enabled": True}})
        with self.assertRaises(self.app.ConfigError) as ctx:
            self.app.load_and_validate_config(p)
        self.assertIn("deferred", str(ctx.exception).lower())

    def test_custom_log_path_raises_config_error(self):
        """Path B: custom log_path raises ConfigError in v0.1.1."""
        p = self._write_config({"log_path": str(self.home / "custom.log")})
        with self.assertRaises(self.app.ConfigError) as ctx:
            self.app.load_and_validate_config(p)
        self.assertIn("deferred", str(ctx.exception).lower())

class TestUndoSinkGuards(unittest.TestCase):
    """MINOR-02 + GUARDIAN: verify Patch 3 and Patch 4 return nonzero on _LOG_OK=False."""

    def setUp(self):
        self._redir = contextlib.redirect_stdout(io.StringIO())
        self._redir.__enter__()

    def tearDown(self):
        self._redir.__exit__(None, None, None)

    def test_undo_restorable_zero_returns_nonzero_when_log_fails(self):
        import organize_cleanup as app
        empty = app.RestoreResult()
        with mock.patch.object(app, "_LOG_OK", False), \
             mock.patch.object(app, "write_manifest", return_value="dummy"), \
             mock.patch.object(app, "restore_from_manifest", return_value=empty):
            args = mock.MagicMock(undo="x")
            with mock.patch("pathlib.Path.exists", return_value=True):
                rc = app._run_undo(args, {}, Path("."), mock.MagicMock())
        self.assertEqual(rc, 1, "restorable==0 sink must return 1 when _LOG_OK is False")

    def test_undo_not_authorized_returns_nonzero_when_log_fails(self):
        import organize_cleanup as app
        result = app.RestoreResult(would_restore=[{"x": 1}])
        with mock.patch.object(app, "_LOG_OK", False), \
             mock.patch.object(app, "write_manifest", return_value="dummy"), \
             mock.patch.object(app, "restore_from_manifest", return_value=result), \
             mock.patch.object(app, "authorize_execution", return_value=False):
            args = mock.MagicMock(undo="x", apply=False, yes=False)
            with mock.patch("pathlib.Path.exists", return_value=True):
                rc = app._run_undo(args, {}, Path("."), mock.MagicMock())
        self.assertEqual(rc, 1, "not-authorized sink must return 1 when _LOG_OK is False")

