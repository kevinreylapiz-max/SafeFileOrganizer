# SafeFileOrganizer Companion

The Cute Army Companion is an optional, Windows-first desktop overlay for the
unchanged standard-library `organize_cleanup.py` CLI. Procedural Qt painting
keeps the characters, props, labels, and effects offline and asset-free.

## Quick Start (Windows)

1. Open the [SafeFileOrganizer GitHub Releases page](https://github.com/kevinreylapiz-max/SafeFileOrganizer/releases).
2. Download the matching `SafeFileOrganizerCompanion-...-windows-x64.zip`
   and `SHA256SUMS.txt` assets. Do not run a build whose source or checksum you
   cannot verify.
3. In PowerShell, check the downloaded archive against the matching line in
   `SHA256SUMS.txt`:

   ```powershell
   Get-FileHash .\SafeFileOrganizerCompanion-v0.1.2-windows-x64.zip -Algorithm SHA256
   ```

4. Extract the archive, then double-click
   `SafeFileOrganizerCompanion\SafeFileOrganizerCompanion.exe`.
5. These unsigned open-source builds may show Windows SmartScreen. First
   confirm the download source and checksum. If you choose to run it, use
   **More info → Run anyway**; cancel if anything does not match.

On Windows 11 with Smart App Control enabled, a packaged build may instead be
blocked with `WinError 4551`. Do not disable Smart App Control. After installing
the companion requirements, run from source with a trusted, signed Python
3.10+ runtime (`python companion/main.py`); source mode launches the untouched
CLI with that same Python interpreter.

The companion runs as your normal user. It does not install an application
service, request elevation, edit the registry, or connect to a network.

## Running from Source

Install Python 3.10 or later. The PySide6 dependency is isolated from the
standard-library-only core:

```powershell
py -3 -m venv companion\.venv
companion\.venv\Scripts\python.exe -m pip install -r companion\requirements.txt
companion\.venv\Scripts\python.exe companion\main.py
```

For an immediate, safe demonstration:

```powershell
companion\.venv\Scripts\python.exe companion\main.py --demo
```

`--demo` creates a new, uniquely named child folder under
`Path.home() / "SafeFileOrganizer_Sandbox"` and starts a dry-run preview. It
does not overwrite existing sandbox runs. The large examples use `truncate()`
to set logical sizes of 50 MB and 180 MB; actual disk allocation depends on
the filesystem.

## Interactive Controls and Safety

The normal workflow is **choose a folder → preview → review → authorize**.

- **Preview this folder** invokes the core without `--apply` or `--yes`. A
  preview does not move user files. Review cards show the manifest plan, and
  the animation begins only after the dry-run manifest is verified.
- The swarm uses operation sizes from the core manifest (`size`) to assign
  crews: one helper below 1 MB or for an empty folder, two below 20 MB, three
  through 100 MB, and four to six for larger items. Understaffed crews strain
  while idle helpers recruit. The props show file extensions, duplicate
  badges, empty-folder props, labels, and crew counts.
- The swarm is **visual only**. Agents do not search, open, carry, move, or
  inspect files. A review portal is a visual destination, not a file-system
  location. The core CLI remains the only component that can move or restore
  user files.
- Click a waiting or carried prop to rally a nearby helper and give its squad
  a short visual turbo boost. Click an idle agent for a hop and heart emote.
  Drag the **QUARANTINE / REVIEW** portal to reposition it. The optional
  Tap-Boost reticle and Chill/Swarm intensity setting only affect visuals.
- **Align portal to File Explorer** uses the first detected Explorer window.
  Its `GetWindowRect` values are normalized using Qt's device pixel ratio.
  With mixed-DPI displays, you can drag the portal to fine-tune its position.
- **Generate Test Sandbox** creates new dummy files only under the
  non-hidden `SafeFileOrganizer_Sandbox` folder in your home directory. It
  includes categorized examples, exact duplicate text files, an empty
  directory, and 50 MB / 180 MB `truncate()` examples. Existing paths are
  never overwritten; generated folders are intentionally left in place.
- The complete preview is applied as a whole; review cards do not select
  individual operations. To move files, use **Organize these files…** and
  type exactly `MOVE FILES`. The bridge checks that phrase again before it
  invokes the core with `--apply --yes`.
- To undo, select an apply manifest under **Advanced: restore a previous
  run**, preview it, then type exactly `RESTORE FILES`. The bridge invokes
  `--undo <manifest> --apply --yes` only after that confirmation.
- The undo and apply paths remain subject to the core's existing safety
  checks, including no overwrite and the review folder's quarantine role.
- Temp/cache scanning remains disabled. The companion never sets
  `"temp.enabled": true` or a custom `"log_path"` in configuration.

Back up important data, test on a small non-critical folder, and review the
dry-run report before authorizing movement. The review folder is a quarantine,
not a deletion target.

## Custom Offline Themes

Add a subfolder under `companion/themes/<theme-folder>/` with a UTF-8
`theme.json`. Themes are read from disk at startup and appear in the Offline
theme selector; no remote assets or downloads are used.

Schema:

| Field | Type | Requirement |
|---|---|---|
| `name` | string | Required; unique display name |
| `version` | integer | Required; theme schema version |
| `colors` | object of CSS color strings | Required |

Required color names are `soldier`, `outline`, `item`, and `caption`.
Optional colors default to the Cute Army palette:
`portal`, `base`, `crate`, `heavy`, `boss`, `sparkle`, `dust`, `emote`,
`ribbon_pdf`, `ribbon_image`, `ribbon_video`, `ribbon_archive`,
`ribbon_text`, `ribbon_default`, and `badge`. All values must be valid Qt
colors.

```json
{
  "name": "Mint Team",
  "version": 1,
  "colors": {
    "soldier": "#A7F3D0",
    "outline": "#14532D",
    "item": "#FEF3C7",
    "caption": "#F9FAFB",
    "portal": "#93C5FD",
    "ribbon_pdf": "#EF4444"
  }
}
```

Keep custom themes self-contained: no executable code, image downloads, or
network access are needed.

## Tests

From the repository root:

```powershell
python -m unittest discover tests -v
python -m unittest discover companion\tests -v
```

The core test file is frozen. Companion tests cover manifest parsing,
authorization, weighted crew assignment, rally behavior, DPI normalization,
and additive sandbox generation.

## Building and Publishing Windows Releases

From the repository root, install the runtime and pinned build dependencies in
an isolated environment:

```powershell
py -3 -m venv companion\.venv
companion\.venv\Scripts\python.exe -m pip install -r companion\requirements.txt -r companion\requirements-build.txt
powershell -NoProfile -File scripts\build_windows_release.ps1 -Version v0.1.2
```

The script runs both test suites, builds a PyInstaller `--onedir --windowed`
GUI, bundles the untouched CLI source and default safe `config.example.json`
as `config.json`, verifies resources and themes with `--smoke`, and exercises
the packaged CLI's `--core-cli --help` path. In frozen mode the bridge invokes
the bundled CLI source through the companion executable's early `--core-cli`
mode; no separate core executable is shipped. The script then writes:

- `dist\SafeFileOrganizerCompanion-v0.1.2-windows-x64.zip`
- `dist\SHA256SUMS.txt`

To publish through GitHub Actions, push the branch and then the version tag.
The workflow runs on `windows-latest`, repeats both test suites and the build,
and attaches the ZIP and checksum file to the tag's GitHub Release:

```powershell
git push origin main
git tag v0.1.2
git push origin v0.1.2
```

Do not publish a tag until the release assets and license materials have been
reviewed. Qt/PySide6 licensing information is included beside the bundled
application in `THIRD-PARTY-LICENSES.txt`.
