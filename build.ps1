[CmdletBinding()]
param(
    [string]$Version = '0.2.0'
)

$ErrorActionPreference = 'Stop'
$Version = $Version -replace '^v', ''
if ($Version -notmatch '^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$') {
    throw 'Version must be a semantic version, optionally prefixed with v.'
}
if ($env:OS -ne 'Windows_NT') {
    throw 'The Windows package must be built on Windows.'
}

Push-Location $PSScriptRoot
try {
    $venv = Join-Path $PSScriptRoot 'build/venv'
    $python = Join-Path $venv 'Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        $launcher = Get-Command py -ErrorAction SilentlyContinue
        if ($launcher) {
            & $launcher.Source -3 -m venv $venv
        } else {
            & python -m venv $venv
        }
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the build environment.' }
    }
    & $python -m pip install --disable-pip-version-check 'PyInstaller==6.17.0'
    if ($LASTEXITCODE -ne 0) { throw 'Could not install PyInstaller.' }
    & $python -m PyInstaller --noconfirm --clean --onedir --windowed --name Macroscope run_macroscope.pyw
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }

    $command = Get-Command makensis.exe -ErrorAction SilentlyContinue
    $makensis = if ($command) { $command.Source } else { $null }
    if (-not $makensis) {
        $candidates = @(
            "${env:ProgramFiles(x86)}/NSIS/makensis.exe",
            "$env:ProgramFiles/NSIS/makensis.exe"
        )
        $makensis = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    }
    if (-not $makensis) {
        throw 'NSIS was not found. Install NSIS or add makensis.exe to PATH.'
    }
    & $makensis '/V3' "/DVERSION=$Version" 'installer/macroscope.nsi'
    if ($LASTEXITCODE -ne 0) { throw 'NSIS failed.' }
    Write-Output (Join-Path $PSScriptRoot 'dist/Macroscope-Setup.exe')
} finally {
    Pop-Location
}
