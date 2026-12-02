# Contributing

Thanks for helping improve SafeFileOrganizer. The project keeps the
standard-library CLI safety boundary separate from the optional Qt companion.

## Architecture and safety

- Keep changes to `companion/` unless a separately reviewed task explicitly
  changes the frozen CLI contract.
- `organize_cleanup.py` and `tests/test_organize_cleanup.py` are the frozen
  v0.1.1 baseline. Do not edit them to make a companion test pass.
- The companion must delegate every file movement and restore to the CLI.
  Do not add code that directly moves, renames, deletes, or mutates user files.
- Keep runtime behavior offline: no network requests, telemetry, update
  checks, or remotely downloaded themes.
- Preserve dry-run as the default. Keep the exact `MOVE FILES` and
  `RESTORE FILES` confirmations at the UI and bridge boundary.
- Never enable temp/cache scanning or add a custom `log_path` to the v0.1.1
  configuration.

## Tests

Run both suites from the repository root:

```powershell
python -m unittest discover tests -v
python -m unittest discover companion\tests -v
```

Add focused companion tests for new behavior. Do not rewrite or relax the
frozen core tests.

## Offline themes

Add a folder at `companion/themes/<theme-folder>/` containing a valid
`theme.json`. Use the schema in
[`companion/README_COMPANION.md`](./companion/README_COMPANION.md). Draw assets
procedurally; do not download images, fonts, or theme files at runtime.

## Windows release checks

Install `companion/requirements.txt` and
`companion/requirements-build.txt`, then run
`scripts/build_windows_release.ps1`. Review the generated checksum, bundled
theme, smoke-test result, and third-party notices before creating or pushing a
release tag.
