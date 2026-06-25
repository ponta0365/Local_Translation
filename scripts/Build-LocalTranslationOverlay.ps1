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

    throw "Python 3.12 not found. Check py -3.12 or $fallbackPython."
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

function Get-VenvPythonVersion {
    param(
        [Parameter(Mandatory = $true)]
        [string]$VenvDir
    )

    $cfgPath = Join-Path $VenvDir 'pyvenv.cfg'
    if (-not (Test-Path $cfgPath)) {
        return $null
    }

    try {
        $cfg = Get-Content -Raw -Path $cfgPath
    } catch {
        return $null
    }

    if ($cfg -match '(?m)^version\s*=\s*(.+)$') {
        return $Matches[1].Trim()
    }
    return $null
}

$venvVersion = Get-VenvPythonVersion -VenvDir $venvDir
if (-not (Test-Path $venvPython) -or $venvVersion -notlike '3.12*') {
    if (Test-Path $venvDir) {
        Remove-Item -Recurse -Force -LiteralPath $venvDir
    }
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
