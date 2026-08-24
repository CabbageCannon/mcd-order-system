param(
    [int]$Port = 9222,
    [string]$ChromePath = "",
    [string]$ProfileDir = ".runtime\chrome-cdp-profile",
    [switch]$UseDefaultProfile,
    [switch]$NoOpenGoofish
)

$ErrorActionPreference = "Stop"

function Find-Chrome {
    param([string]$RequestedPath)
    if ($RequestedPath -and (Test-Path -LiteralPath $RequestedPath)) {
        return (Resolve-Path -LiteralPath $RequestedPath).Path
    }
    $candidates = @(
        "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
        "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    throw "chrome.exe was not found. Use -ChromePath with the full path."
}

function Test-CdpPort {
    param([int]$Port)
    try {
        $versionUrl = 'http://127.0.0.1:' + $Port + '/json/version'
        $response = Invoke-RestMethod -Uri $versionUrl -TimeoutSec 2
        return $null -ne $response.webSocketDebuggerUrl
    } catch {
        return $false
    }
}

$chrome = Find-Chrome -RequestedPath $ChromePath

if (Test-CdpPort -Port $Port) {
    Write-Host ('Chrome DevTools is already available: http://127.0.0.1:' + $Port)
    exit 0
}

$argsList = @(
    ('--remote-debugging-port=' + $Port),
    ('--remote-allow-origins=http://127.0.0.1:' + $Port),
    "--no-first-run",
    "--no-default-browser-check"
)

if ($UseDefaultProfile) {
    $existing = Get-Process chrome -ErrorAction SilentlyContinue
    if ($existing) {
        Write-Host "Existing Chrome processes were detected. The default profile may ignore a new remote-debugging-port."
        Write-Host "Close all Chrome windows first, or omit -UseDefaultProfile to open an isolated debug profile."
    }
} else {
    $profilePath = Join-Path (Get-Location) $ProfileDir
    New-Item -ItemType Directory -Force -Path $profilePath | Out-Null
    $argsList += "--user-data-dir=$profilePath"
    Write-Host "Using isolated Chrome debug profile: $profilePath"
    Write-Host "You may need to log in to XianYu again in this window."
}

if (-not $NoOpenGoofish) {
    $argsList += "https://www.goofish.com/"
}

Write-Host "Starting Chrome DevTools port: $Port"
Start-Process -FilePath $chrome -ArgumentList $argsList

$deadline = (Get-Date).AddSeconds(20)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    if (Test-CdpPort -Port $Port) {
        Write-Host ('Chrome DevTools started: http://127.0.0.1:' + $Port)
        Write-Host "Next run: python tools\xianyu_probe\cdp_network_probe.py"
        exit 0
    }
}

Write-Host "Chrome DevTools port was not detected."
Write-Host "If you used -UseDefaultProfile, close all Chrome windows and retry."
exit 2
