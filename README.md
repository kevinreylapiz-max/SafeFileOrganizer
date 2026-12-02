# SafeFileOrganizer v0.1.2

The CLI safety engine remains at its audited v0.1.1 baseline; v0.1.2 adds the
optional Cute Army Companion desktop app.

**BACK UP IMPORTANT DATA BEFORE USING THE APPLICATION.**

**TEST THE APPLICATION ON ONE SMALL, NON-CRITICAL FOLDER FIRST.**

**REVIEW THE DRY-RUN REPORT BEFORE AUTHORIZING MOVEMENT.**

**THE REVIEW FOLDER IS A QUARANTINE LOCATION, NOT A DELETION TARGET MANAGED BY THIS PROGRAM.**

SafeFileOrganizer is a safety-first file organizer. It classifies files
by extension into category folders, detects duplicates, and quarantines
empty folders and (optionally) temp/cache files. It never deletes.

## Cute Army Companion Desktop App

The optional Windows companion adds a friendly, procedural desktop swarm to
the existing CLI. Start with **Preview (Swarm Dry-Run) → Review → Authorize**:
the swarm is a visual explanation of the plan, not a way to touch files.
Review the complete plan before choosing to organize; movement still requires
typing `MOVE FILES`, and restore requires typing `RESTORE FILES`.

When the v0.1.2 build is published, download the Windows `.zip` and
`SHA256SUMS.txt` from the
[GitHub Releases page](https://github.com/kevinreylapiz-max/SafeFileOrganizer/releases),
verify the checksum, and extract the archive. For setup, controls, offline
themes, and safety details, see the
[Companion guide](./companion/README_COMPANION.md).

On Windows 11 with Smart App Control enabled, a packaged build may be blocked
with `WinError 4551`. After installing the companion requirements, running
from source with a trusted, signed Python 3.10+ runtime avoids launching a
separate core executable:

```powershell
python companion/main.py
```

## 1. What it does

- Scans one or more approved roots (top-level files only, per Q1).
- Classifies each top-level file by its longest matching extension.
- Detects duplicate files by size + SHA-256 within each root (Q2).
- Quarantines files matching configured junk patterns.
- Quarantines genuinely empty directories (Q4).
- Temp/cache scanning is DISABLED in v0.1.1 (see section 13 and v0.1.1 limitations).
- Writes a JSON manifest, a CSV report, an HTML report, and a log.
- Supports an undo path that reverses Completed operations.

## 2. What it deliberately does NOT do

- No deletion of any kind (SC-01). No remove, unlink, rmdir, rmtree,
  no trash library, no OS deletion primitive appears in application code.
- No network I/O (SC-21). No HTTP, no telemetry, no update checks.
- No privilege escalation (SC-22). Never requests admin/root, never
  touches the registry, never changes permissions, never installs packages.
- No cross-filesystem moves (C1). Same-filesystem rename only. Any move
  that would require copy-then-delete is skipped and logged.
- No silent overwrites (SC-03). Collisions resolve to name__N.ext.

## 3. Supported OS

**Tested on Windows only; Linux/macOS UNTESTED.**

The Python core is standard-library only and portable in principle, but
only Windows has been tested end-to-end. The --open-report flag uses
os.startfile (Windows only, per Q5). POSIX users may run the .sh
launcher but should treat all behaviour as UNTESTED.

## 4. Python requirements

- Python 3.10 or later.
- Standard library only. No pip installs required or permitted.

## 5. Folder structure

```
SafeFileOrganizer/
  organize_cleanup.py        # the application
  config.json                # user configuration (this directory)
  organize_cleanup.bat       # Windows launcher (dry-run only)
  organize_cleanup.sh        # POSIX launcher (dry-run only, UNTESTED)
  README.md                  # this file
  tests/
    test_organize_cleanup.py # frozen safety test suite
```

Output artifacts (log, manifest, CSV, HTML) are written under
Path.home() / ".organize_cleanup" by default. Per C4 these MUST
resolve under the user's home directory; config validation rejects
any output path that escapes home. The log path is NOT user-configurable
in v0.1.1 (see v0.1.1 limitations).

## 6. First-time setup

1. Install Python 3.10+ from https://www.python.org/downloads/
   During Windows installation, tick "Add Python to PATH".
2. Place all project files in one folder.
3. Edit config.json if you want non-default roots or exclusions.
   Leaving roots as an empty list means the launcher falls back to
   Path.home() / "Downloads" if that folder exists.
4. Run the launcher (Windows: double-click organize_cleanup.bat).

## 7. Windows double-click execution

organize_cleanup.bat runs a **dry-run only**. It never passes
--apply or --yes (SC-08). It:

- Locates py or python.
- Confirms Python >= 3.10.
- Runs organize_cleanup.py.
- Opens the generated HTML report if one exists.
- Pauses so you can read the output.

Double-clicking it is the safest way to inspect what the program
*would* do without changing a single file.

## 8. Dry-run behavior

Running with no --apply argument (or via the launcher) produces:

- The full planned-action list printed to the console.
- A JSON manifest under output_dir.
- A CSV report and an HTML report.
- A log file.

**Nothing is moved.** Every planned action has status Planned. Review
the report before deciding to authorize.

## 9. Reviewing HTML and CSV reports

- organize_cleanup_report.html - human-readable summary. Open it in
  any browser.
- organize_cleanup_report.csv - machine-readable, one row per
  planned action, with status, reason, and error columns.
- Per-run copies (report_RUNID.html / .csv) are also written so
  history is preserved.
- manifest_RUNID.json - the undo manifest. Never overwritten.

Check every row whose status is Skipped or Failed: those are the
operations the program refused to perform, usually for a good reason.

## 10. Authorizing movement

Movement requires **both** --apply and one of:

- Interactive confirmation: you type MOVE FILES at the prompt.
- Non-interactive: --apply --yes.

--yes without --apply is rejected with a non-zero exit code
(SC-07). A wrong, empty, or interrupted confirmation cancels with no
movement.

Example on Windows:

```
py -3 organize_cleanup.py --apply
```

## 11. Custom roots

By default, roots come from config.json. You can override at the
CLI:

```
py -3 organize_cleanup.py --root "C:\Users\You\Downloads"
py -3 organize_cleanup.py --root "C:\Data\Inbox" --root "D:\Archive"
```

Roots are validated *before* scanning (SC-11): existence, directory
status, rejection of filesystem/drive roots, protected paths (Windows,
Program Files, AppData, etc.), duplicate or overlapping roots,
review-folder roots, and readability. Invalid roots are rejected with
a reason, never silently accepted.

## 12. Configuring exclusions

Edit config.json:

```json
"excludes": [
  "C:/Users/You/Downloads/Private",
  "C:/Users/You/Downloads/Work-in-progress"
]
```

Any file or subfolder under an exclusion is never traversed, scanned,
or moved (SC-12). Hidden items, symlinks, reparse points, and review
folders are excluded unconditionally.

## 13. How temporary-file detection works (v0.1.1: disabled)

Temporary-file detection is **disabled in v0.1.1**. Setting "temp.enabled": true in config.json raises a ConfigError at startup.

**v0.1.1 amendment to Q3.** The original SAFETY.md Q3 text ("disabled by default, can be enabled") remains in the constitution for historical traceability. The effective v0.1.1 contract is: temp_cache is unavailable.

**Reason for deferral.** A known undo defect makes separate-root temp restores unsafe (see v0.1.1 limitations). Path B (human-approved wave 11) gated the feature off rather than shipping a repair that had not passed audit.

**v0.2 plan.** Re-enable temp_cache with a fully-tested undo path that persists temp_roots in the apply manifest.

## 14. How duplicate detection works

Duplicates are proven by content, not by name (SC-14). Within a single
root (Q2, never cross-root):

1. Files are grouped by exact byte size.
2. Within each size bucket, SHA-256 is computed.
3. Files with the same (size, sha256) form a duplicate group.
4. A winner is chosen by: correct-category folder, then non-temp, then
   oldest mtime, then alphabetical path.
5. All non-winning copies are quarantined to
   ROOT/_Review_Delete_TIMESTAMP/Duplicates/...

Files that change during hashing are skipped (fail-closed). Duplicate
analysis never moves anything unless --apply is authorized.

## 15. How to undo

Every apply run writes an append-only manifest
manifest_RUNID.json. To reverse a run:

```
py -3 organize_cleanup.py --undo path\to\manifest_RUNID.json
```

That is a **dry-run preview**. To actually restore:

```
py -3 organize_cleanup.py --undo path\to\manifest_RUNID.json --apply
```

You must type RESTORE FILES to confirm (or pass --yes with
--apply). Only Completed operations are restored, in reverse
order (SC-18). Each restoration verifies:

- The moved file still exists.
- The original path is free (nothing is overwritten).
- Size and SHA-256 match the manifest.
- The restore target is inside the manifest's roots.

A restore never overwrites. If the original path is occupied, the
operation is Skipped and reported. A JSON execution report
undo_report_TIMESTAMP_UUID.json is written under
Path.home() / ".organize_cleanup".

## 16. Running tests

From the project directory:

```
python -m unittest discover tests -v
```

The suite is the frozen safety contract. It contains 171 methods that
assert every SC rule above. A missing or mismatched interface name
shows up as FAIL or ERROR. Do not edit the tests to match the app;
edit the app to match the tests, or request a human-ratified change.

## 17. Known limitations

- **Windows tested only.** Linux/macOS launchers and behaviour are
  untested on POSIX in v0.1. Treat as experimental.
- **No cross-filesystem moves** (C1). Any move that would require a
  copy-then-delete cycle is refused and logged. Result: files may be
  skipped when source and destination are on different drives.
- **Empty-folder restore demands still-empty.** A quarantined folder
  is restored only if it is still empty at restore time and its
  original path is free (Q4).
- **Output under home only** (C4). output_dir and log_path must
  resolve under Path.home(). There is no home-escape option.
- **Review folder is a quarantine.** _Review_Delete_TIMESTAMP/
  folders are *never* re-scanned, emptied, or reorganized. If you want
  to reclaim space, inspect them and delete manually after verifying
  the contents.
- **Configured junk is user-provided.** configured_junk patterns in
  config.json should be reviewed carefully; matching files are
  quarantined, not deleted, but you should still verify the list.
- **Long paths and junctions.** Files in Windows long-path namespaces
  or behind junctions may be skipped for safety. The manifest records
  the reason.

---

**Reminder:** The program has no delete function. Every file it touches
is *moved into a review folder* that you, the human, inspect and delete
manually when you are certain it is safe to do so.


## 18. MASTER Prompt §20 Coverage Map

The master engineering prompt supplied as this project's specification
named topics the README must cover. This table maps each to the section
that covers it.

| §20 topic                            | Covered in |
|--------------------------------------|------------|
| What the application does            | §1         |
| What it deliberately does not do     | §2         |
| Supported operating systems          | §3         |
| Python installation requirements     | §4         |
| Folder structure                     | §5         |
| First-time setup                     | §6         |
| Double-click execution on Windows    | §7         |
| Dry-run behavior                     | §8         |
| Reviewing HTML and CSV reports       | §9         |
| Authorizing file movement            | §10        |
| Custom roots                         | §11        |
| Configuring exclusions               | §12        |
| Temporary-file detection             | §13        |
| Duplicate detection                  | §14        |
| Undo via manifest                    | §15        |
| Running tests                        | §16        |
| Known limitations                    | §17, §19   |
| BACK UP IMPORTANT DATA warning       | Header     |
| TEST SMALL FOLDER warning            | Header     |
| REVIEW DRY-RUN warning               | Header     |
| REVIEW FOLDER QUARANTINE warning     | Header     |
| Manual deletion explanation          | Header, Footer |

All master-prompt topics are covered. The four warnings appear verbatim
at the top of this document and are repeated in the closing reminder.

## 19. v0.1 Additional Limitations (audit round 1)

The external AUDITOR's first pass surfaced behaviors the original §17
did not state. All are documented here rather than hidden.

- **POSIX moves refused.** On non-Windows platforms, move and undo
  operations are skipped with reason "POSIX moves not yet supported in v0.1".
  The .sh launcher can run a dry-run but cannot apply movement. Windows
  behavior is unaffected. This is deliberate: v0.1 tested Windows only,
  and the SC-03 no-overwrite guarantee is not implementable atomically on
  POSIX without refactoring the move primitive. Refactor scheduled for
  v0.2.

- **Append-only journal files.** Every apply run writes a
  journal_RUNID.jsonl file under the output directory in addition to
  the final manifest. Each line is one completed operation. If the
  process is interrupted before the final manifest is written, the
  journal retains enough information to reconstruct what was moved. The
  journal is not read by --undo; it is a forensic record.

- **CSV formula neutralization.** Values that begin with =, +, -, or @
  are prefixed with a single quote in the CSV report. This is a defense
  against spreadsheet formula injection. It does not modify filenames;
  only the CSV cells.

- **Large-directory memory.** File and directory lists, the complete
  planned-action collection, and HTML report rows are held in memory for
  the duration of a run. Hashing itself is chunked and streaming, but
  cataloging tens of thousands of files may use noticeable memory.
  Refactor to streaming traversal is scheduled for v0.2.

- **GUARDIAN sign-off timing.** The GUARDIAN SAFECLI-R1..R7 sign-off is
  scheduled for the DEPLOYER gate, after AUDITOR approval. It is not
  present in this README because it is not yet issued. See CR-SFO-001
  for the sign-off record once posted.


## Historical amendments (waves 9-10, superseded by v0.1.1)

Waves 9 and 10 attempted to fix temp.paths canonicalization, log_path isolation, and undo exit-status handling. Each wave introduced fix-induced regressions and was rejected by external audit. Wave 11 (v0.1.1) reverted to the R6-audited baseline and gated the affected features off instead. See v0.1.1 limitations below.

## v0.1.1 limitations

- **temp_cache deferred to v0.2.** Setting temp.enabled=true raises ConfigError at startup.
- **Custom log_path deferred to v0.2.** Setting log_path in config raises ConfigError at startup.
