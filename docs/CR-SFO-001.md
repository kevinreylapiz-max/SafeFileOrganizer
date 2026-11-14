# CR-SFO-001: SafeFileOrganizer v0.1 -- Build
Date opened: 2026-11-14
Module: SAFECLI v1.0
Status: WAVE 2 CLOSED -- 159/159 GREEN, AUDITOR IN PROGRESS

## Shipped artifacts (final)
| File | Bytes | SHA256 (12) |
|---|---|---|
| organize_cleanup.py | 67,995 | 49b35d3b2aa5 |
| config.json | 985 | 070290d116d6 |
| organize_cleanup.bat | 1,549 | 651d10efbb35 |
| organize_cleanup.sh | 1,111 | a60d6a72f2cf |
| README.md | 9,501 | 6ace400bf682 |

## Process artifacts
| File | Bytes | SHA256 (12) |
|---|---|---|
| SAFETY.md | 10,872 | 11012a62033c |
| tests/test_organize_cleanup.py | 130,682 | 02ae8e6fe53a |

## Test evidence
exit=0 ok=159 fail=0 skip=8
2 test amendments ratified (RULE-019): O1, O2
SC-08 precise scan: BAT_EXEC=0, SH_EXEC=0
README: 17/17 sections, 4/4 warnings, Windows-only disclosure present

## Phase tracking
[x] ARCHITECT (Claude external)
[x] Ratification (RULE-001)
[x] TEST_AUTHOR test-first (167 methods)
[x] BUILDER fix wave 1 (14 root causes, 36 -> 0)
[x] BUILDER wave 2 (4 remaining files, fence-emission)
[ ] AUDITOR five-pass (ChatGPT) -- in progress
[ ] GUARDIAN SAFECLI-R1..R7 (Claude)
[ ] DEPLOYER package
[ ] Human dry-run on small folder
[ ] Human --apply

## Wave 2 pattern decision
BUILDER-emits-fence pattern. Zero Notepad for files 1-2 of 4.
README fence broke due to nested triple-backticks; ARBITER re-emitted in 3 parts
with 4-backtick outer fence. Logged as OBS-014.

## Next action
AUDITOR prompt on disk. Chunked 4-part delivery. ChatGPT tab needed.
## AUDIT RESULT (ChatGPT AUDITOR, 2026-11-14)
VERDICT: REJECT
Findings: CRITICAL=3, MAJOR=7, MINOR=3
Violations: SC-01, SC-03, SC-10, SC-12, SC-13, SC-15, SC-17, SC-18, SC-20, SC-22

### Critical
C1: Symlink and path containment bypass (validate_roots resolve order; no ancestor check)
C2: Protected paths not enforced on descendants; temp roots unvalidated; no System attribute
C3: No-overwrite not atomic on POSIX (check-then-rename; os.rename can replace on POSIX)

### Major
M1: config.json not loaded by default (launcher ignores user config)
M2: CSV formula injection (cells not neutralized for = + - @ prefixes)
M3: Restore trusts manifest roots + skips sha/size if absent; statuses wrong
M4: Undo returns 0 when skipped>0 but failed==0
M5: Apply manifest written after loop; crash window = no recovery record
M6: Undo has no KeyboardInterrupt handler; interrupted undo may lose records
M7: hash_file_stable uses int(st_mtime); same-second modification escapes check

### Minor
m1: Audit pack missing BUILDER/TEST_AUTHOR prompt copies (ARBITER fix)
m2: README 20-topic mapping not explicit (17 numbered sections + mapping table needed)
m3: Large-directory memory (in-memory file/dir/plan/HTML lists)

## HUMAN RULINGS (RULE-001, 2026-11-14)
A: Full fix wave 3 (all 3 C + all 7 M + m2 mapping + m3 documented)
C3: POSIX moves REFUSED in v0.1 (option A). Windows os.rename unchanged.
M5: Append-only journal writes during movement loop
m3: Document as v0.1 known limitation (v0.2 refactor)

## NEXT PHASE
Fix wave 3 -> BUILDER emits complete organize_cleanup.py (10 code fixes)
ARBITER appends README mapping section + limitation bullets
Full test suite re-run (must stay 159/159 or higher)
AUDITOR re-audit with complete pack (including prompt copies for m1)
On APPROVE -> GUARDIAN -> DEPLOYER -> human dry-run

## RULE-037 check
Sessions since last feature CR (SafeFileOrganizer ship attempt): this is session 2 of SAFECLI.
Protocol work: minimal (RULE-019 amendments O1/O2 only). Feature work dominant. No pruning required.
## FIX WAVE 3 RESULT (2026-11-14)
organize_cleanup.py wave 3: 75,726 bytes, sha12=9a05c8593287, AST OK
TESTS: exit=1 ok=157 fail=2 skip=8

### Failures (2)
- test_age_threshold_and_pattern_must_both_match (TestTempScan)
- test_appdata_exception_never_authorises_the_rest_of_appdata (TestTempScan)

### Root cause
ARBITER's wave-3 instruction C2c was over-broad: told BUILDER to use
is_protected_path() in scan_temp_candidates. That function returns True
for ALL AppData subdirs, but SC-15 explicitly permits an approved temp
dir inside AppData. Wave-3 rejected the SC-15 case.

Correct semantics: reject OS-level protected roots and their descendants;
reject AppData ROOT and first-level subdirs as temp roots; ALLOW deeper
AppData subdirs (the SC-15 exception).

### Fix wave 4 scope
- New helper _is_forbidden_temp_root() (narrower than is_protected_path)
- 3 call sites changed in temp scanning (scan_temp_candidates base + child,
  _run_organize scope filter)
- walk_root's is_protected_path UNCHANGED (C2a is correct there)
- All other wave-3 fixes intact

No new findings. No test amendments. Regression is ARBITER's fault.
## FIX WAVE 4 RESULT (2026-11-14)
organize_cleanup.py wave 4: 77,050 bytes, sha12=1f98d89edd50
TESTS: exit=0 ok=159 fail=0 skip=8
Verification: _is_forbidden_temp_root helper present (True), old
is_protected_path(base) call removed (False). All wave-3 fixes intact.

## AUDIT ROUND 1 FINDINGS -- CLOSED IN CODE
C1: symlink/ancestor bypass -- fixed (wave 3)
C2: protected path/System attribute/temp root -- fixed (wave 3+4)
C3: POSIX moves refused -- fixed (wave 3)
M1: config.json loaded by default -- fixed (wave 3, main() resolves path)
M2: CSV formula neutralization -- fixed (wave 3, _csv_neutralize)
M3: manifest root validation + mandatory sha/size -- fixed (wave 3)
M4: undo partial failure non-zero exit -- fixed (wave 3)
M5: append-only journal during loop + undo preview manifest -- fixed (wave 3)
M6: undo KeyboardInterrupt handler -- fixed (wave 3)
M7: nanosecond mtime + inode stability -- fixed (wave 3)
m1: audit pack prompts -- ARBITER, fixed in round 2 pack
m2: README MASTER-section mapping -- ARBITER, fixed in README append
m3: large-dir memory -- documented in README sec 19

## NEXT
AUDITOR round 2 (full pack including prompt evidence for m1)
On APPROVE -> GUARDIAN -> DEPLOYER -> human dry-run