param([string]$Python = '', [switch]$Cli)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
if (!$Python) {
    $Python = $env:POCKETFLEET_PYTHON
}
if (!$Python) {
    $localPythonConfig = Join-Path $projectRoot '.local\python-path.txt'
    if (Test-Path -LiteralPath $localPythonConfig) {
        $Python = (Get-Content -LiteralPath $localPythonConfig -Raw).Trim()
    }
}
if (!$Python) {
    $pythonCommand = Get-Command py,python -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notmatch '\\WindowsApps\\' } |
        Select-Object -First 1
    if (!$pythonCommand) { throw 'Install Python 3.10+ with Tcl/Tk, or pass -Python path. See README.' }
    $Python = $pythonCommand.Source
}
Push-Location $projectRoot
try {
    if ($Cli) { & $Python -m pc.server --host 0.0.0.0 }
    else { & $Python -m pc.gui }
    if ($LASTEXITCODE -ne 0) { throw 'Could not start. Install Python 3.10+ (including tkinter), or pass -Python path.' }
} finally { Pop-Location }
