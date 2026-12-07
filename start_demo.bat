@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"

echo ============================================================
echo   誰是臥底 x AI  一鍵啟動選單
echo ============================================================
echo   [1] 現場 Demo 模式（Cloudflare Quick Tunnel，推薦免帳號）
echo   [2] 本機 / 區網熱點模式（無反代）
echo   [3] 100%% 離線備援模式（本地靜態資源 + Ollama）
echo   [4] ngrok 反代模式
echo ============================================================
set "CHOICE="
set /p "CHOICE=請選擇模式 (直接按 Enter 預設 1): "

if "%CHOICE%"=="" set "CHOICE=1"
if "%CHOICE%"=="1" powershell -NoProfile -ExecutionPolicy Bypass -File ".\scripts\start_demo.ps1" -Tunnel cloudflare
if "%CHOICE%"=="2" powershell -NoProfile -ExecutionPolicy Bypass -File ".\scripts\start_demo.ps1" -Tunnel none
if "%CHOICE%"=="3" powershell -NoProfile -ExecutionPolicy Bypass -File ".\scripts\start_demo.ps1" -Tunnel none -Offline
if "%CHOICE%"=="4" powershell -NoProfile -ExecutionPolicy Bypass -File ".\scripts\start_demo.ps1" -Tunnel ngrok

popd
pause
