<#
.SYNOPSIS
    Starts the MCD order system and initializes local dependencies when needed.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\start.ps1
    powershell -ExecutionPolicy Bypass -File .\start.ps1 -OpenBrowser
    powershell -ExecutionPolicy Bypass -File .\start.ps1 -Restart
#>
[CmdletBinding()]
param(
    [switch]$OpenBrowser,
    [switch]$Restart
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$backendDir = Join-Path $projectRoot 'backend'
$frontendDir = Join-Path $projectRoot 'frontend'
$runtimeDir = Join-Path $projectRoot '.runtime'
$backendPython = Join-Path $backendDir '.venv\Scripts\python.exe'
$backendPidFile = Join-Path $runtimeDir 'backend.pid'
$frontendPidFile = Join-Path $runtimeDir 'frontend.pid'

function Get-LocalPortProcess([int]$Port) {
    $pattern = "^\s*TCP\s+\S+:$Port\s+\S+\s+LISTENING\s+(\d+)\s*$"
    foreach ($line in (& netstat -ano -p tcp)) {
        if ($line -match $pattern) {
            return Get-Process -Id ([int]$Matches[1]) -ErrorAction SilentlyContinue
        }
    }
    return $null
}

function Test-LocalPort([int]$Port) {
    return $null -ne (Get-LocalPortProcess $Port)
}

function Wait-ForPortRelease([int]$Port) {
    for ($attempt = 0; $attempt -lt 25; $attempt++) {
        if (-not (Test-LocalPort $Port)) { return $true }
        Start-Sleep -Milliseconds 200
    }
    return -not (Test-LocalPort $Port)
}

function Wait-ForLocalPortProcess([int]$Port) {
    for ($attempt = 0; $attempt -lt 50; $attempt++) {
        $process = Get-LocalPortProcess $Port
        if ($process) { return $process }
        Start-Sleep -Milliseconds 200
    }
    return $null
}

function Get-ManagedProcess([string]$PidFile, [string]$Role) {
    if (-not (Test-Path -LiteralPath $PidFile)) { return $null }
    try {
        $record = Get-Content -LiteralPath $PidFile -Raw | ConvertFrom-Json
        if (-not ($record.PSObject.Properties.Name -contains 'port')) {
            Write-Warning "$Role PID record uses the legacy format; refusing to manage it automatically."
            return $null
        }
        $managedPid = [int]$record.pid
        $process = Get-Process -Id $managedPid -ErrorAction SilentlyContinue
        if (-not $process) { return $null }
        if ([Int64]$record.start_ticks -ne $process.StartTime.ToUniversalTime().Ticks) {
            Write-Warning "$Role PID record does not match the current process; refusing to manage it."
            return $null
        }
        $listener = Get-LocalPortProcess ([int]$record.port)
        if (-not $listener -or $listener.Id -ne $process.Id) {
            Write-Warning "$Role PID record does not match the current listening process; refusing to manage it."
            return $null
        }
        return $process
    } catch {
        Write-Warning "Unable to validate $Role PID record; refusing to manage it."
        return $null
    }
}

function Save-ManagedProcess([System.Diagnostics.Process]$Process, [string]$PidFile, [string]$Role, [int]$Port) {
    [ordered]@{
        pid = $Process.Id
        start_ticks = $Process.StartTime.ToUniversalTime().Ticks
        role = $Role
        port = $Port
        project_root = $projectRoot
    } | ConvertTo-Json -Compress | Set-Content -LiteralPath $PidFile -Encoding utf8
}

function Stop-ManagedProcess([string]$PidFile, [string]$Role) {
    $process = Get-ManagedProcess $PidFile $Role
    if (-not $process) {
        if (Test-Path -LiteralPath $PidFile) { Remove-Item -LiteralPath $PidFile -Force }
        return $false
    }
    Write-Host "Stopping managed $Role process $($process.Id)..."
    Stop-Process -Id $process.Id -Force
    Remove-Item -LiteralPath $PidFile -Force
    return $true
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
$managedBackend = $null
$managedFrontend = $null

if ($Restart) {
    if (Stop-ManagedProcess $backendPidFile 'Backend') { [void](Wait-ForPortRelease 8000) }
    if (Stop-ManagedProcess $frontendPidFile 'Frontend') { [void](Wait-ForPortRelease 5173) }
} else {
    $managedBackend = Get-ManagedProcess $backendPidFile 'Backend'
    $managedFrontend = Get-ManagedProcess $frontendPidFile 'Frontend'
}

if (Test-LocalPort 8000) {
    $portProcess = Get-LocalPortProcess 8000
    if ($managedBackend) {
        Write-Warning 'Backend is already running. Environment changes will NOT take effect until restart. Run: .\start.ps1 -Restart'
    } else {
        Write-Warning "Port 8000 is in use by unrecognized process PID $($portProcess.Id) ($($portProcess.ProcessName)). It will not be stopped automatically."
    }
} else {
    $launchStarted = Get-Date
    $backendLaunch = Start-Process -FilePath $backendPython -WorkingDirectory $backendDir -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeDir 'backend.log') -RedirectStandardError (Join-Path $runtimeDir 'backend.error.log') -PassThru
    $backendProcess = Wait-ForLocalPortProcess 8000
    if ($backendProcess -and $backendProcess.StartTime -ge $launchStarted.AddSeconds(-1)) {
        Save-ManagedProcess $backendProcess $backendPidFile 'Backend' 8000
    } else {
        Write-Warning 'Backend did not become a newly verified listener; no PID was recorded. Review .runtime/backend.error.log.'
        $backendProcess = $null
    }
}

if (Test-LocalPort 5173) {
    $portProcess = Get-LocalPortProcess 5173
    if ($managedFrontend) {
        Write-Warning 'Frontend is already running. Run: .\start.ps1 -Restart to restart only this project frontend.'
    } else {
        Write-Warning "Port 5173 is in use by unrecognized process PID $($portProcess.Id) ($($portProcess.ProcessName)). It will not be stopped automatically."
    }
} else {
    $nodeDir = Split-Path -Parent (Get-Command node).Source
    $npmCommand = Join-Path $nodeDir 'npm.cmd'
    $launchStarted = Get-Date
    $frontendLaunch = Start-Process -FilePath $env:ComSpec -WorkingDirectory $frontendDir -ArgumentList @('/c', "`"$npmCommand`" run dev -- --host 127.0.0.1 --port 5173") -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeDir 'frontend.log') -RedirectStandardError (Join-Path $runtimeDir 'frontend.error.log') -PassThru
    $frontendProcess = Wait-ForLocalPortProcess 5173
    if ($frontendProcess -and $frontendProcess.StartTime -ge $launchStarted.AddSeconds(-1)) {
        Save-ManagedProcess $frontendProcess $frontendPidFile 'Frontend' 5173
    } else {
        Write-Warning 'Frontend did not become a newly verified listener; no PID was recorded. Review .runtime/frontend.error.log.'
        $frontendProcess = $null
    }
}

Write-Host ''
Write-Host 'System status:'
Write-Host '  Admin UI: http://localhost:5173/admin/agent'
Write-Host '  API health check: http://localhost:8000/health'
if ($backendProcess) { Write-Host "  Backend process: $($backendProcess.Id)" }
if ($frontendProcess) { Write-Host "  Frontend process: $($frontendProcess.Id)" }
Write-Host '  Runtime logs: .runtime/'

if ($OpenBrowser) {
    Start-Process 'http://localhost:5173/admin/agent'
}
