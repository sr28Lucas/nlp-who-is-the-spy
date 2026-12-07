@echo off
setlocal
pushd "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File ".\scripts\start_demo.ps1" -Interactive
popd
pause
