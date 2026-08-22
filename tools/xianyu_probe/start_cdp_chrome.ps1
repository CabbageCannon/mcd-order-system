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
        "$env:ProgramFiles(x86)\Google\Chrome\Application\chrome.exe",
        "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    throw "找不到 chrome.exe。请用 -ChromePath 指定完整路径。"
}

function Test-CdpPort {
    param([int]$Port)
    try {
        $response = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/json/version" -TimeoutSec 2
        return $null -ne $response.webSocketDebuggerUrl
    } catch {
        return $false
    }
}

$chrome = Find-Chrome -RequestedPath $ChromePath

if (Test-CdpPort -Port $Port) {
    Write-Host "Chrome DevTools 已可用：http://127.0.0.1:$Port"
    exit 0
}

$argsList = @(
    "--remote-debugging-port=$Port",
    "--remote-allow-origins=http://127.0.0.1:$Port",
    "--no-first-run",
    "--no-default-browser-check"
)

if ($UseDefaultProfile) {
    $existing = Get-Process chrome -ErrorAction SilentlyContinue
    if ($existing) {
        Write-Host "检测到已有 Chrome 正在运行。默认用户配置通常不会接受新的 remote-debugging-port。"
        Write-Host "请先关闭所有 Chrome，或不要使用 -UseDefaultProfile，让脚本打开独立调试配置目录。"
    }
} else {
    $profilePath = Join-Path (Get-Location) $ProfileDir
    New-Item -ItemType Directory -Force -Path $profilePath | Out-Null
    $argsList += "--user-data-dir=$profilePath"
    Write-Host "使用独立 Chrome 调试配置目录：$profilePath"
    Write-Host "这个窗口可能需要重新登录闲鱼。"
}

if (-not $NoOpenGoofish) {
    $argsList += "https://www.goofish.com/"
}

Write-Host "启动 Chrome DevTools 端口：$Port"
Start-Process -FilePath $chrome -ArgumentList $argsList

$deadline = (Get-Date).AddSeconds(20)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    if (Test-CdpPort -Port $Port) {
        Write-Host "Chrome DevTools 已启动：http://127.0.0.1:$Port"
        Write-Host "下一步运行：python tools\xianyu_probe\cdp_network_probe.py"
        exit 0
    }
}

Write-Host "没有检测到 9222 调试端口。"
Write-Host "如果你选择了 -UseDefaultProfile，请关闭所有 Chrome 后重试。"
exit 2
