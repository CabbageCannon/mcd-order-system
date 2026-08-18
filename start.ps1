<#
.SYNOPSIS
    Starts the MCD order system and initializes local dependencies when needed.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\start.ps1
    powershell -ExecutionPolicy Bypass -File .\start.ps1 -OpenBrowser
#>
[CmdletBinding()]
param(
    [switch]$OpenBrowser
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$backendDir = Join-Path $projectRoot 'backend'
$frontendDir = Join-Path $projectRoot 'frontend'
$runtimeDir = Join-Path $projectRoot '.runtime'
$backendPython = Join-Path $backendDir '.venv\Scripts\python.exe'

function Test-LocalPort([int]$Port) {
    return $null -ne (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | Select-Object -First 1)
}

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw 'Python was not found. Install Python 3.12 or later and try again.'
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw 'npm was not found. Install Node.js 20 or later and try again.'
}

New-Item -ItemType Directory -Force -Path $runtimeDir | Out-Null

if (-not (Test-Path -LiteralPath $backendPython)) {
    Write-Host 'Creating Python virtual environment...'
    & python -m venv (Join-Path $backendDir '.venv')
}

if (-not (Test-Path -LiteralPath (Join-Path $backendDir '.env'))) {
    Copy-Item -LiteralPath (Join-Path $projectRoot '.env.example') -Destination (Join-Path $backendDir '.env')
    Write-Warning 'Created backend/.env. Change the admin password and JWT_SECRET before production use.'
}

Write-Host 'Checking backend dependencies...'
& $backendPython -m pip install -q -r (Join-Path $backendDir 'requirements.txt')
Push-Location $backendDir
try {
    & $backendPython -m alembic upgrade head
    & $backendPython -m app.seed
} finally {
    Pop-Location
}

if (-not (Test-Path -LiteralPath (Join-Path $frontendDir 'node_modules'))) {
    Write-Host 'Installing frontend dependencies...'
    Push-Location $frontendDir
    try { & npm install } finally { Pop-Location }
}

$backendProcess = $null
$frontendProcess = $null
if (Test-LocalPort 8000) {
    Write-Warning 'Port 8000 is already in use; skipping backend startup.'
} else {
    $backendProcess = Start-Process -FilePath $backendPython -WorkingDirectory $backendDir -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeDir 'backend.log') -RedirectStandardError (Join-Path $runtimeDir 'backend.error.log') -PassThru
}

if (Test-LocalPort 5173) {
    Write-Warning 'Port 5173 is already in use; skipping frontend startup.'
} else {
    $nodeDir = Split-Path -Parent (Get-Command node).Source
    $npmCommand = Join-Path $nodeDir 'npm.cmd'
    $frontendProcess = Start-Process -FilePath $env:ComSpec -WorkingDirectory $frontendDir -ArgumentList @('/c', "`"$npmCommand`" run dev -- --host 127.0.0.1 --port 5173") -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeDir 'frontend.log') -RedirectStandardError (Join-Path $runtimeDir 'frontend.error.log') -PassThru
}

Write-Host ''
Write-Host 'System started:'
Write-Host '  Admin UI: http://localhost:5173/admin'
Write-Host '  API health check: http://localhost:8000/health'
if ($backendProcess) { Write-Host "  Backend process: $($backendProcess.Id)" }
if ($frontendProcess) { Write-Host "  Frontend process: $($frontendProcess.Id)" }
Write-Host '  Runtime logs: .runtime/'

if ($OpenBrowser) {
    Start-Process 'http://localhost:5173/admin'
}
