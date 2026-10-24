param([string]$Sdk = "$env:LOCALAPPDATA\Android\Sdk", [switch]$Lint)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
if (!(Test-Path -LiteralPath $Sdk)) { throw "Android SDK missing: $Sdk" }
$env:ANDROID_HOME = $Sdk
Push-Location (Join-Path $projectRoot 'android')
try {
    $buildArguments = @('--no-daemon', 'assembleDebug')
    if ($Lint) { $buildArguments += 'lintDebug' }
    & .\gradlew.bat @buildArguments
    if ($LASTEXITCODE -ne 0) { throw 'Android build failed' }
    $outputDir = Join-Path $projectRoot 'dist'
    New-Item -ItemType Directory -Force -Path $outputDir | Out-Null
    Copy-Item -LiteralPath '.\app\build\outputs\apk\debug\app-debug.apk' -Destination (Join-Path $outputDir 'pocketfleet-debug.apk')
    $apkPath = Join-Path $outputDir 'pocketfleet-debug.apk'
    $apkHash = (Get-FileHash -LiteralPath $apkPath -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath "$apkPath.sha256" -Value "$apkHash  pocketfleet-debug.apk" -Encoding ascii
    Write-Host "APK: $apkPath"
} finally { Pop-Location }
