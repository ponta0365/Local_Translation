param(
    [switch]$SkipInstall
)

$ErrorActionPreference = 'Stop'

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$venvDir = Join-Path $repoRoot '.venv'
$venvPython = Join-Path $venvDir 'Scripts\python.exe'
$fallbackPython = 'C:\Users\keymi\AppData\Local\Programs\Python\Python312\python.exe'
$specPath = Join-Path $repoRoot 'LocalTranslationOverlay.spec'
$pyprojectPath = Join-Path $repoRoot 'pyproject.toml'
$stampPath = Join-Path $venvDir '.dev-deps-stamp.json'

function Invoke-Python312 {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )

    try {
        & py -3.12 @Arguments
        if ($LASTEXITCODE -eq 0) {
            return
        }
    } catch {
        # Try the explicit path below.
    }

    if (Test-Path $fallbackPython) {
        & $fallbackPython @Arguments
        if ($LASTEXITCODE -eq 0) {
            return
        }
    }

    throw "Python 3.12 が見つかりません。py -3.12 か $fallbackPython を確認してください。"
}

function Get-FileFingerprint {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    if (-not (Test-Path $Path)) {
        return $null
    }

    return (Get-FileHash -Algorithm SHA256 -Path $Path).Hash
}

if (-not (Test-Path $venvPython)) {
    New-Item -ItemType Directory -Force -Path $venvDir | Out-Null
    Invoke-Python312 -Arguments @('-m', 'venv', $venvDir)
}

$currentStamp = [ordered]@{
    pyproject = Get-FileFingerprint -Path $pyprojectPath
    spec = Get-FileFingerprint -Path $specPath
}

$needsInstall = $true
if (Test-Path $stampPath) {
    try {
        $previousStamp = Get-Content -Raw -Path $stampPath | ConvertFrom-Json
        if ($previousStamp.pyproject -eq $currentStamp.pyproject -and $previousStamp.spec -eq $currentStamp.spec) {
            $needsInstall = $false
        }
    } catch {
        $needsInstall = $true
    }
}

if (-not $SkipInstall -and $needsInstall) {
    Push-Location $repoRoot
    try {
        & $venvPython -m pip install --upgrade pip
        & $venvPython -m pip install -e '.[dev]'
        $currentStamp | ConvertTo-Json | Set-Content -Encoding UTF8 -Path $stampPath
    } finally {
        Pop-Location
    }
}

& $venvPython -m PyInstaller --clean -y $specPath
exit $LASTEXITCODE
