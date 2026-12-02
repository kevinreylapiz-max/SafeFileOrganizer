param(
    [string]$Version = "v0.1.2",
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"

if ($env:OS -ne "Windows_NT") {
    throw "This release builder is for Windows."
}

$RepositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPython = Join-Path $RepositoryRoot "companion\.venv\Scripts\python.exe"
if (Test-Path -LiteralPath $VenvPython) {
    $Python = $VenvPython
} else {
    $PythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $PythonCommand) {
        throw "Python 3.10+ was not found. Create companion\.venv or add Python to PATH."
    }
    $Python = $PythonCommand.Source
}

& $Python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 'Python 3.10+ is required')"
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.10 or later is required."
}
& $Python -c "import PyInstaller, PySide6"
if ($LASTEXITCODE -ne 0) {
    throw "Build dependencies are missing. Install companion\requirements.txt and companion\requirements-build.txt."
}

if (-not $SkipTests) {
    & $Python -m unittest discover tests -v
    if ($LASTEXITCODE -ne 0) {
        throw "The frozen core test suite failed."
    }
    & $Python -m unittest discover companion\tests -v
    if ($LASTEXITCODE -ne 0) {
        throw "The companion test suite failed."
    }
}

$BuildRoot = Join-Path $RepositoryRoot "build\windows-release"
$PayloadDir = Join-Path $BuildRoot "payload"
$GuiDist = Join-Path $BuildRoot "gui-dist"
$GuiWork = Join-Path $BuildRoot "gui-work"
$GuiSpec = Join-Path $BuildRoot "gui-spec"
$DistDir = Join-Path $RepositoryRoot "dist"
$BundleDir = Join-Path $GuiDist "SafeFileOrganizerCompanion"

New-Item -ItemType Directory -Force -Path $PayloadDir, $GuiDist, $DistDir | Out-Null
Copy-Item -LiteralPath (Join-Path $RepositoryRoot "organize_cleanup.py") `
    -Destination (Join-Path $PayloadDir "organize_cleanup.py") -Force
Copy-Item -LiteralPath (Join-Path $RepositoryRoot "config.example.json") `
    -Destination (Join-Path $PayloadDir "config.json") -Force

$GuiArguments = @(
    "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed",
    "--name", "SafeFileOrganizerCompanion",
    "--distpath", $GuiDist,
    "--workpath", $GuiWork,
    "--specpath", $GuiSpec,
    "--paths", $RepositoryRoot,
    "--hidden-import", "organize_cleanup",
    "--add-data", ("{0};." -f (Join-Path $PayloadDir "organize_cleanup.py")),
    "--add-data", ("{0};." -f (Join-Path $PayloadDir "config.json")),
    "--add-data", ("{0};companion\themes" -f (Join-Path $RepositoryRoot "companion\themes")),
    (Join-Path $RepositoryRoot "companion\main.py")
)
& $Python @GuiArguments
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed to build the Qt companion."
}

Copy-Item -LiteralPath (Join-Path $PayloadDir "organize_cleanup.py") `
    -Destination (Join-Path $BundleDir "organize_cleanup.py") -Force
Copy-Item -LiteralPath (Join-Path $PayloadDir "config.json") `
    -Destination (Join-Path $BundleDir "config.json") -Force
Copy-Item -LiteralPath (Join-Path $RepositoryRoot "LICENSE") `
    -Destination (Join-Path $BundleDir "LICENSE") -Force
Copy-Item -LiteralPath (Join-Path $RepositoryRoot "THIRD-PARTY-LICENSES.txt") `
    -Destination (Join-Path $BundleDir "THIRD-PARTY-LICENSES.txt") -Force
Copy-Item -LiteralPath (Join-Path $RepositoryRoot "companion\README_COMPANION.md") `
    -Destination (Join-Path $BundleDir "README_COMPANION.md") -Force

$QtBuildInfo = & $Python -c "import importlib.metadata; from PySide6.QtCore import qVersion; print('PySide6: ' + importlib.metadata.version('PySide6')); print('Qt: ' + qVersion())"
if ($LASTEXITCODE -ne 0) {
    throw "Could not read the bundled PySide6/Qt versions."
}
Add-Content -LiteralPath (Join-Path $BundleDir "THIRD-PARTY-LICENSES.txt") `
    -Value ("`r`nBuild versions:`r`n" + ($QtBuildInfo -join "`r`n")) -Encoding UTF8

$CompanionExecutable = Join-Path $BundleDir "SafeFileOrganizerCompanion.exe"
& $CompanionExecutable --smoke
if ($LASTEXITCODE -ne 0) {
    throw "Packaged executable smoke test failed (exit code $LASTEXITCODE)."
}

$CoreSmokeScript = @'
import subprocess
import sys

result = subprocess.run(
    [sys.argv[1], "--core-cli", "--help"],
    capture_output=True,
    text=True,
    timeout=30,
    check=False,
)
if result.returncode != 0 or "usage:" not in result.stdout.lower():
    detail = result.stderr.strip() or result.stdout.strip()
    raise SystemExit("Packaged core CLI smoke test failed: " + detail)
'@
$CoreSmokeScript | & $Python - $CompanionExecutable
if ($LASTEXITCODE -ne 0) {
    throw "Packaged core-cli invocation failed."
}

& $Python (Join-Path $PSScriptRoot "package_windows_release.py") `
    --bundle-dir $BundleDir --output-dir $DistDir --version $Version
if ($LASTEXITCODE -ne 0) {
    throw "Could not create the release ZIP and SHA-256 manifest."
}

Write-Host "Windows release package is ready in $DistDir"
