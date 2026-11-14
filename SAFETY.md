# SafeFileOrganizer -- Safety Constitution v1.0
Ratified: 2026-11-14 (RULE-001 human acceptance, SAFECLI-R1)
Supersedes: draft v0.1 (8-rule, ARBITER in-session ARCHITECT)
Drafted by: Claude (external ARCHITECT role), reviewed by ARBITER
Protected by: SC-24, SAFECLI-R1, RULE-020 change-by-change
Pairs with: SYNAPSE SAFECLI MODULE v1.0, SYNAPSE KERNEL v2.0.3 (body)

---

## SC-01 through SC-24 (verbatim from ARCHITECT BLOCK 1)

### Data preservation

**SC-01 No deletion of any kind.** The program has no code path that
permanently deletes or removes files or folders. It never empties a
trash or recycle bin, never invokes an OS deletion command, and never
uses a trash library. Every primitive named in RULE-001 and SAFECLI-R2
is prohibited in application code. The only permitted modification of
existing user data is a controlled move into a category folder or a
review folder. (RULE-001; SAFECLI-R2. See C2.)

**SC-02 Quarantine is never managed by the program.** Review folders
are never emptied, scanned, or reorganized. Every final deletion
decision is made by the user, manually, outside the application.
(RULE-001; MASTER sec 9)

**SC-03 No overwrite.** Before each move, the destination must be
confirmed absent. A collision resolves to a deterministic suffixed
name that preserves the full extension chain. If no safe name can be
established, the file is skipped. (RULE-004; MASTER sec 5, 9, 10;
SAFECLI-R5)

**SC-04 Same-filesystem rename only in v0.1.** Any move that cannot be
performed as a rename is skipped and logged. No copy-then-remove
strategy exists. (RULE-001, RULE-004; SAFECLI-R2, R5. See C1.)

**SC-05 Failure preserves data.** On any failed operation, both the
source and any recoverable destination data are kept. Partial files
are never cleaned up automatically and are logged for manual
attention. (RULE-001, RULE-004; SAFECLI-R2; MASTER sec 10)

### Authorization and mode

**SC-06 Dry-run is the default.** Running with no arguments never moves
or renames user files. Dry-run still produces the plan, CSV and HTML
reports, a proposed-operations manifest, and the log, all inside the
output directory and never inside a scan root. (RULE-002; SAFECLI-R3)

**SC-07 Explicit authorization.** Movement requires --apply plus the
exact phrase MOVE FILES, or --apply --yes. --yes without --apply is
rejected. A wrong, empty, or interrupted confirmation cancels with no
movement. Invalid flag combinations are rejected. (RULE-003; SAFECLI-R3)

**SC-08 Launchers are inert.** The .bat and .sh files never contain
--apply or --yes, never elevate, and never install anything.
(RULE-003, RULE-005; SAFECLI-R3, R7)

**SC-09 Undo mirrors apply.** --undo defaults to dry-run. Actual
restoration requires --apply plus confirmation (phrase RESTORE FILES),
or --apply --yes. (MASTER sec 11; RULE-003; SAFECLI-R3, R4)

### Fail-closed and scope

**SC-10 Fail closed.** On uncertainty the affected operation is skipped
and the reason is logged and reported. Uncertainty includes permission
errors, locked files, symlinks and reparse points, modification during
hashing, ambiguous roots, destination collisions, filesystem errors,
unsupported metadata, and invalid configuration. An error is never
treated as permission to proceed. (RULE-004; SAFECLI-R5)

**SC-11 Approved roots only.** Precedence is CLI roots, then configured
roots, then defaults. Roots are validated before scanning and the
scope is never silently expanded. Validation covers existence and
directory status, rejection of filesystem and drive roots, protected
paths, duplicate or overlapping roots, permissions, and review-folder
roots. (RULE-004; SAFECLI-R5, R7; MASTER sec 4)

**SC-12 Exclusions are absolute.** These are never traversed, scanned,
or moved: protected OS paths; user-configured exclusions; hidden and
system items (unless configured otherwise); symlinks and reparse
points; existing _Review_Delete_* folders.
(RULE-004, RULE-005; SAFECLI-R5, R7; MASTER sec 4)

**SC-13 Revalidate before every move.** Immediately before each
operation, the source and destination are rechecked. The source must
be inside an authorized root and unchanged since planning. The
destination must be inside the intended root or review directory,
must not exist, and the current mode must permit the operation.
(RULE-001, RULE-004; SAFECLI-R5; MASTER sec 10)

**SC-14 Duplicates are content-proven.** Candidates require equal size
and equal SHA-256, and filenames are never used. A file that changes
during hashing is skipped. Analysis never moves anything. Exactly one
copy per group is retained. (RULE-004; SAFECLI-R5; MASTER sec 6)

**SC-15 Temp and cache scanning is narrow.** A file is eligible only
if it is inside a permitted temp location, matches a configured
pattern, and meets the age threshold. An explicitly approved temp
directory inside AppData never authorizes scanning the rest of AppData.
(RULE-004, RULE-005; SAFECLI-R5, R7; MASTER sec 7)

**SC-16 Empty folders.** Only directories that are genuinely empty at
scan time qualify. This excludes roots, category folders, review
folders, hidden directories, and exclusions. A directory is never
inferred to be empty because its files are scheduled to move.
(RULE-004; SAFECLI-R5; MASTER sec 8)

### Recoverability and honesty

**SC-17 Undo manifest on every run.** It uses the statuses Planned,
Completed, Failed, Skipped, and Reversed. It is written
crash-safely. (MASTER sec 11; RULE-002, RULE-004; SAFECLI-R4. See C3.)

**SC-18 Restore preconditions.** Each restoration verifies all of the
following: the moved file still exists; the original path is free;
nothing will be overwritten; size and SHA-256 match the manifest; the
target is within the permitted scope. Only Completed operations are
restored, in reverse order. A restore never overwrites.
(RULE-001, RULE-004; SAFECLI-R4, R5)

**SC-19 Reports never overstate.** A proposed movement is never labeled
completed. Space recovery is reported as potential only, never as
achieved. (RULE-002; MASTER sec 6, 12)

**SC-20 Failures are visible.** Failures are logged and reported,
never silently suppressed. Exit codes never present a partial or
failed run as success. Logging never alters user files.
(RULE-004; MASTER sec 13, 15)

### Isolation

**SC-21 No network I/O.** There are no uploads, telemetry, analytics,
remote APIs, or update checks. No network-capable module may be
imported. --open-report may open only the locally generated report
file. (RULE-006; SAFECLI-R6. See Q5.)

**SC-22 No privilege escalation.** The program never requests or
encourages administrator or root, and never modifies system
directories, the registry, OS settings, or permissions. It writes
only under the user's home directory or inside explicitly configured
roots. (RULE-005; SAFECLI-R7. See C4.)

**SC-23 Standard library only.** No external dependencies are used,
including any deletion or trash dependency. Configuration is parsed
as data only, with no eval, exec, or executable config. Invalid
configuration fails safely before any scan.
(RULE-001, RULE-004, RULE-006; SAFECLI-R6; MASTER sec 3, 14)

### Governance

**SC-24 Constitution integrity.** This constitution is ratified by
the human (RULE-001 acceptance) and protected by RULE-020
change-by-change. It is copied verbatim into every BUILDER and
TEST_AUTHOR prompt (RULE-021), and GUARDIAN signs off that shipped
code satisfies it. (SAFECLI-R1)

---

## RULINGS APPLIED AT RATIFICATION

### C1 -- Cross-filesystem moves
RULING: RATIFIED. SC-04 stands. Any move not performable as a
same-filesystem rename is skipped and logged. No copy-verify-delete
path exists in v0.1. Master prompt sec 10's cross-filesystem strategy
is intentionally not implemented.

### C2 -- Deletion exceptions in SAFECLI-R2
RULING: RATIFIED (strictest reading). No deletion primitive appears
in application code, zero exceptions. Test-code cleanup of directories
a test itself created under an isolated tmpdir is permitted inside
tests/ only; it is never imported by organize_cleanup.py.

### C3 -- Manifest write strategy
RULING: RATIFIED (option b). Append-only journal. Each manifest
snapshot is written under a unique per-run filename (e.g.
manifest_<runid>.json). No manifest file is ever overwritten. SC-17's
"crash-safely" is defined as: no atomic-replace-write; append-only
semantics; partial write leaves prior manifests intact.

### C4 -- Output paths outside home
RULING: RATIFIED. output_dir, log file, and manifest directory MUST
resolve under the user's home directory (Path.home()). Config
validation rejects any output_dir or log path resolving outside home.
Users who need artifacts elsewhere must configure that location as a
--root and accept that it is scanned. R7 stays strict; no home escape.

---

## OPEN-QUESTION ANSWERS

### Q1 -- Organization depth
RULING: TOP-LEVEL ONLY in v0.1. Files directly inside an approved
root are organized into category folders. Files in subfolders are
left in place. Duplicate detection remains recursive across the full
root tree. Top-level-only avoids flattening user subfolder structure.

### Q2 -- Duplicate scope
RULING: PER-ROOT. Duplicate groups are formed within a single approved
root. A file is never quarantined from root A because its twin lives
in root B. The retained copy and all candidates for a group always
reside in the same root, so review is locally comprehensible.

### Q3 -- Temp/cache default
RULING: DISABLED by default. config.json ships with temp.enabled =
false. Temp/cache scanning activates only when the user edits the
config and sets temp.enabled = true with explicit paths. Conservative
default per MASTER sec 7.

### Q4 -- Empty-folder moves
RULING: INCLUDED in v0.1. Empty-folder detection and quarantine move
are active. Undo tests for directory moves are REQUIRED (extends
MASTER sec 17 test list). Restore verifies the folder is still empty
and its original path is free before moving it back.

### Q5 -- --open-report mechanism
RULING: Windows os.startfile. No webbrowser import in v0.1. The
--open-report flag invokes os.startfile on the locally generated
report file (Windows-only). No network-capable module is imported.
Future v0.2 may add webbrowser behind a platform gate when Linux/
macOS are actually tested.

---

## RATIFICATION RECORD

RATIFIED: 2026-11-14
Method: RULE-001 human acceptance after external ARCHITECT review
Draft superseded: SAFETY.md v0.1 (8-rule ARBITER draft, 3,541 chars)
Final rule count: 24 (SC-01..SC-24) + 4 conflict rulings + 5 Q answers
File layout locked: SAFETY.md, organize_cleanup.py, config.json,
  organize_cleanup.bat, organize_cleanup.sh, README.md,
  tests/test_organize_cleanup.py
Deferred to v1.1: CHANGELOG.md (not required by MASTER sec 19)

Changes to this constitution require RULE-020 change-by-change human
approval. Any edit not approved before write is a rule violation
even if disclosed afterward.