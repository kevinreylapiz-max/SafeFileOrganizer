$ErrorActionPreference = "Stop"

if (-not $env:GITHUB_ACTIONS) {
    throw "This helper is intended for GitHub Actions Windows runners."
}

$workspace = $env:GITHUB_WORKSPACE
$python = (Get-Command python -ErrorAction Stop).Source
$userName = "sfo-ci-user"
$randomBytes = New-Object byte[] 32
$random = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $random.GetBytes($randomBytes)
}
finally {
    $random.Dispose()
}

$alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
$password = (-join ($randomBytes | ForEach-Object {
    $alphabet[[int]$_ % $alphabet.Length]
})) + "aA1!"
$securePassword = ConvertTo-SecureString $password -AsPlainText -Force
New-LocalUser -Name $userName -Password $securePassword -AccountNeverExpires `
    -PasswordNeverExpires -UserMayNotChangePassword | Out-Null
$identity = "$env:COMPUTERNAME\$userName"

# Hosted images may enable Developer Mode, which lets ordinary users create
# symlinks and defeats the frozen suite's expected privilege-based skip.
$developerModeKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock"
if (Test-Path $developerModeKey) {
    $developerMode = Get-ItemProperty -Path $developerModeKey `
        -Name AllowDevelopmentWithoutDevLicense -ErrorAction SilentlyContinue
    if ($developerMode.AllowDevelopmentWithoutDevLicense -eq 1) {
        Set-ItemProperty -Path $developerModeKey `
            -Name AllowDevelopmentWithoutDevLicense -Value 0
    }
}

# Run the frozen suite as a standard user so symlink tests exercise the
# same restricted environment supported by ordinary desktop users.
& icacls.exe $workspace /grant "${identity}:(OI)(CI)M" /T /C /Q | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Could not grant the CI user access to the workspace."
}

$testTemp = Join-Path $env:RUNNER_TEMP "sfo-core-tests"
New-Item -ItemType Directory -Path $testTemp -Force | Out-Null
& icacls.exe $testTemp /grant "${identity}:(OI)(CI)M" /T /C /Q | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Could not grant the CI user access to its temporary directory."
}

$env:TEMP = $testTemp
$env:TMP = $testTemp
$stdout = Join-Path $testTemp "stdout.txt"
$stderr = Join-Path $testTemp "stderr.txt"
$credential = New-Object System.Management.Automation.PSCredential(
    $identity,
    $securePassword
)
$process = Start-Process -FilePath $python `
    -ArgumentList @("-m", "unittest", "discover", "tests", "-v") `
    -Credential $credential -LoadUserProfile `
    -WorkingDirectory $workspace `
    -RedirectStandardOutput $stdout -RedirectStandardError $stderr `
    -Wait -PassThru

if (Test-Path $stdout) {
    Get-Content $stdout
}
if (Test-Path $stderr) {
    Get-Content $stderr
}
if ($process.ExitCode -ne 0) {
    exit $process.ExitCode
}
