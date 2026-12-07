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
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$WorkspaceParent = Split-Path -Parent $ProjectRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  誰是臥底 × AI  一鍵 Demo 啟動器" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. 確保 .env 存在
$EnvFile = Join-Path $ProjectRoot ".env"
$EnvExample = Join-Path $ProjectRoot ".env.example"
if (-not (Test-Path $EnvFile) -and (Test-Path $EnvExample)) {
    Copy-Item $EnvExample $EnvFile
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

function Find-Binary([string[]]$Names) {
    foreach ($name in $Names) {
        $inPath = Get-Command $name -ErrorAction SilentlyContinue
        if ($inPath) { return $inPath.Source }
        foreach ($dir in @(
            (Join-Path $ProjectRoot "tools"),
            $ProjectRoot,
            $WorkspaceParent
        )) {
            $candidate = Join-Path $dir $name
            if (Test-Path $candidate) { return $candidate }
        }
    }
    return $null
}

$TunnelProc = $null
$TunnelLog = Join-Path $env:TEMP "undercover_tunnel_$([guid]::NewGuid().ToString('N').Substring(0,8)).log"
$PublicUrl = ""

try {
    # 2. 依選項啟動反代並擷取公開 HTTPS 網址
    if ($Tunnel -eq "cloudflare") {
        $cfExe = Find-Binary @("cloudflared.exe", "cloudflared-windows-amd64.exe", "cloudflared")
        if (-not $cfExe) {
            Write-Host "[警告] 找不到 cloudflared，將改以區網模式啟動（可下載 cloudflared-windows-amd64.exe 放專案或上層目錄）" -ForegroundColor Yellow
        } else {
            Write-Host "[反代] 啟動 Cloudflare Quick Tunnel ($cfExe)..." -ForegroundColor Cyan
            $TunnelProc = Start-Process -FilePath $cfExe `
                -ArgumentList @("tunnel", "--url", "http://127.0.0.1:$Port", "--no-autoupdate") `
                -RedirectStandardError $TunnelLog `
                -NoNewWindow -PassThru

            for ($i = 0; $i -lt 30; $i++) {
                Start-Sleep -Milliseconds 500
                if (Test-Path $TunnelLog) {
                    $content = Get-Content $TunnelLog -Raw -ErrorAction SilentlyContinue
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
        $ngrokExe = Find-Binary @("ngrok.exe", "ngrok")
        if (-not $ngrokExe) {
            Write-Host "[警告] 找不到 ngrok.exe，將改以區網模式啟動" -ForegroundColor Yellow
        } else {
            Write-Host "[反代] 啟動 ngrok ($ngrokExe)..." -ForegroundColor Cyan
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
                } catch {}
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

    Set-Location $ProjectRoot
    & uv run --no-sync uvicorn app.main:app --host 0.0.0.0 --port $Port --proxy-headers --forwarded-allow-ips="*"
}
finally {
    if ($TunnelProc -and -not $TunnelProc.HasExited) {
        Write-Host "`n[清理] 正在關閉反代進程..." -ForegroundColor Yellow
        Stop-Process -Id $TunnelProc.Id -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path $TunnelLog) {
        Remove-Item $TunnelLog -Force -ErrorAction SilentlyContinue
    }
}
