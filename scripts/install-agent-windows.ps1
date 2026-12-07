# Create a virtual environment and install the Windows capture extra.
# WASAPI loopback is implemented and UNTESTED on real Windows.
$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Repo

$VenvPython = Join-Path $Repo ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv (Join-Path $Repo ".venv")
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        & python -m venv (Join-Path $Repo ".venv")
    } else {
        Write-Error "Python 3.11 or newer is required."
    }
}

& $VenvPython -m pip install --upgrade pip
& $VenvPython -m pip install ".[windows]"

Write-Host ""
Write-Host "Installed dictaphone[windows] into $Repo\.venv"
Write-Host "WASAPI capture is UNTESTED on real Windows."
Write-Host ""
Write-Host "Run the agent against your server:"
Write-Host "  .\.venv\Scripts\dictaphone.exe agent --server URL --token T"
