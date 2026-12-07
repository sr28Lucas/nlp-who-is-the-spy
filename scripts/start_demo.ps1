<#
.SYNOPSIS
    誰是臥底 × AI 一鍵啟動腳本（支援 Cloudflare Tunnel / ngrok / 離線區網模式）
.EXAMPLE
    .\scripts\start_demo.ps1                        # 預設：Cloudflare Quick Tunnel + 本機伺服器
    .\scripts\start_demo.ps1 -Tunnel none           # 純本機／區網熱點模式（免反代）
    .\scripts\start_demo.ps1 -Tunnel none -Offline  # 100% 離線備援模式（強制本地靜態檔 + Ollama）
    .\scripts\start_demo.ps1 -Tunnel ngrok          # 改用 ngrok 反代
#>
param(
    [ValidateSet("cloudflare", "ngrok", "none")]
    [string]$Tunnel = "cloudflare",
    [int]$Port = 8000,
    [switch]$Offline,
    [switch]$NoBrowser,
    [switch]$Interactive
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$WorkspaceParent = Split-Path -Parent $ProjectRoot
$WorkspaceGrandParent = if ($WorkspaceParent) { Split-Path -Parent $WorkspaceParent } else { $null }

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  誰是臥底 × AI  一鍵 Demo 啟動器" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

if ($Interactive) {
    Write-Host "  [1] 現場 Demo 模式（Cloudflare Quick Tunnel，推薦免帳號）" -ForegroundColor Green
    Write-Host "  [2] 本機 / 區網熱點模式（無反代）" -ForegroundColor White
    Write-Host "  [3] 100% 離線備援模式（本地靜態資源 + Ollama）" -ForegroundColor Yellow
    Write-Host "  [4] ngrok 反代模式" -ForegroundColor White
    Write-Host "============================================================" -ForegroundColor Cyan
    $choice = Read-Host "請選擇模式 (直接按 Enter 預設 1)"
    if ([string]::IsNullOrWhiteSpace($choice)) { $choice = "1" }
    switch ($choice.Trim()) {
        "1" { $Tunnel = "cloudflare" }
        "2" { $Tunnel = "none" }
        "3" { $Tunnel = "none"; $Offline = $true }
        "4" { $Tunnel = "ngrok" }
        default { $Tunnel = "cloudflare" }
    }
}

# 1. 確保 .env 存在
$EnvFile = Join-Path $ProjectRoot ".env"
$EnvExample = Join-Path $ProjectRoot ".env.example"
if (-not (Test-Path -LiteralPath $EnvFile) -and (Test-Path -LiteralPath $EnvExample)) {
    Copy-Item -LiteralPath $EnvExample -Destination $EnvFile
    Write-Host "[設定] 已自動由 .env.example 建立 .env（預設使用本地 Ollama qwen3.5:9b）" -ForegroundColor Yellow
}

if ($Offline) {
    $env:OFFLINE_MODE = "true"
    $env:LLM_PROVIDER = "ollama"
    $env:ANALYZER_PROVIDER = "ollama"
    $Tunnel = "none"
    Write-Host "[離線] 已強制切換為 100% 離線模式（本地靜態資源 + Ollama）" -ForegroundColor Green
}

$env:APP_PORT = "$Port"

function Find-TunnelBinary {
    param(
        [string[]]$CommandNames,
        [string[]]$FilePatterns
    )

    # 1) 檢查系統 PATH
    foreach ($cmd in $CommandNames) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found) { return $found.Source }
    }

    # 2) 檢查專案內部與外部常見位置（專案根目錄、tools、bin、scripts、上層、上層 tools、上上層、Downloads）
    $searchDirs = @(
        (Join-Path $ProjectRoot "tools"),
        (Join-Path $ProjectRoot "bin"),
        $ProjectRoot,
        (Join-Path $ProjectRoot "scripts"),
        $WorkspaceParent,
        (Join-Path $WorkspaceParent "tools"),
        $WorkspaceGrandParent,
        (Join-Path $env:USERPROFILE "Downloads")
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -Unique

    foreach ($dir in $searchDirs) {
        foreach ($pattern in $FilePatterns) {
            $match = Get-ChildItem -LiteralPath $dir -Filter $pattern -File -ErrorAction SilentlyContinue |
                Sort-Object LastWriteTime -Descending |
                Select-Object -First 1
            if ($match) {
                return $match.FullName
            }
        }
    }
    return $null
}

$TunnelProc = $null
$TunnelLog = Join-Path $env:TEMP ("undercover_tunnel_" + [guid]::NewGuid().ToString("N").Substring(0, 8) + ".log")
$PublicUrl = ""

try {
    # 2. 依選項啟動反代並擷取公開 HTTPS 網址
    if ($Tunnel -eq "cloudflare") {
        $cfExe = Find-TunnelBinary -CommandNames @("cloudflared", "cloudflared.exe") -FilePatterns @("cloudflared*.exe")
        if (-not $cfExe) {
            Write-Host "[警告] 找不到 cloudflared 執行檔（已搜尋 PATH、專案內外與 Downloads），改以區網模式啟動" -ForegroundColor Yellow
        } else {
            Write-Host "[反代] 找到 Cloudflare：$cfExe" -ForegroundColor Cyan
            Write-Host "[反代] 啟動 Cloudflare Quick Tunnel..." -ForegroundColor Cyan
            $TunnelProc = Start-Process -FilePath $cfExe `
                -ArgumentList @("tunnel", "--url", "http://127.0.0.1:$Port", "--no-autoupdate") `
                -RedirectStandardError $TunnelLog `
                -NoNewWindow -PassThru

            for ($i = 0; $i -lt 30; $i++) {
                Start-Sleep -Milliseconds 500
                if (Test-Path -LiteralPath $TunnelLog) {
                    $content = Get-Content -LiteralPath $TunnelLog -Raw -ErrorAction SilentlyContinue
                    if ($content -match "https://[a-zA-Z0-9-]+\.trycloudflare\.com") {
                        $PublicUrl = $Matches[0]
                        break
                    }
                }
            }
            if ($PublicUrl) {
                $env:PUBLIC_BASE_URL = $PublicUrl
                Write-Host "[反代] Cloudflare 公開網址就緒：$PublicUrl" -ForegroundColor Green
                Write-Host "       （已自動注入 PUBLIC_BASE_URL，房間 QR Code 將直接使用此 HTTPS 網址！）" -ForegroundColor Green
            } else {
                Write-Host "[警告] 15 秒內尚未取得 trycloudflare 網址，可稍後於主控台手動貼上更新 QR" -ForegroundColor Yellow
            }
        }
    } elseif ($Tunnel -eq "ngrok") {
        $ngrokExe = Find-TunnelBinary -CommandNames @("ngrok", "ngrok.exe") -FilePatterns @("ngrok*.exe")
        if (-not $ngrokExe) {
            Write-Host "[警告] 找不到 ngrok.exe（已搜尋 PATH、專案內外與 Downloads），改以區網模式啟動" -ForegroundColor Yellow
        } else {
            Write-Host "[反代] 找到 ngrok：$ngrokExe" -ForegroundColor Cyan
            $TunnelProc = Start-Process -FilePath $ngrokExe `
                -ArgumentList @("http", "$Port") `
                -NoNewWindow -PassThru
            for ($i = 0; $i -lt 20; $i++) {
                Start-Sleep -Milliseconds 500
                try {
                    $tunnels = Invoke-RestMethod -Uri "http://127.0.0.1:4040/api/tunnels" -TimeoutSec 2
                    $httpsTunnel = $tunnels.tunnels | Where-Object { $_.public_url -like "https://*" } | Select-Object -First 1
                    if ($httpsTunnel) {
                        $PublicUrl = $httpsTunnel.public_url
                        break
                    }
                } catch {
                    # 等待 ngrok 本地 API 就緒
                }
            }
            if ($PublicUrl) {
                $env:PUBLIC_BASE_URL = $PublicUrl
                Write-Host "[反代] ngrok 公開網址就緒：$PublicUrl" -ForegroundColor Green
                Write-Host "       （提醒：ngrok 免費版首次連線會顯示 Visit Site 警告頁）" -ForegroundColor Yellow
            }
        }
    }

    # 3. 延遲 2 秒自動用預設瀏覽器開啟本機入口頁（127.0.0.1）
    if (-not $NoBrowser) {
        Start-Job -ScriptBlock {
            param($p)
            Start-Sleep -Seconds 2
            Start-Process "http://127.0.0.1:$p"
        } -ArgumentList $Port | Out-Null
    }

    Write-Host ""
    Write-Host "[伺服器] 啟動 FastAPI（按 Ctrl+C 可同時關閉伺服器與反代）..." -ForegroundColor Cyan
    Write-Host "  本機瀏覽器：http://127.0.0.1:$Port" -ForegroundColor White
    if ($PublicUrl) {
        Write-Host "  公開反代：  $PublicUrl" -ForegroundColor Green
    }
    Write-Host ""

    Set-Location -LiteralPath $ProjectRoot
    & uv run --no-sync uvicorn app.main:app --host 0.0.0.0 --port $Port --proxy-headers --forwarded-allow-ips="*"
}
finally {
    if ($TunnelProc -and -not $TunnelProc.HasExited) {
        Write-Host ""
        Write-Host "[清理] 正在關閉反代進程..." -ForegroundColor Yellow
        Stop-Process -Id $TunnelProc.Id -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $TunnelLog) {
        Remove-Item -LiteralPath $TunnelLog -Force -ErrorAction SilentlyContinue
    }
}
