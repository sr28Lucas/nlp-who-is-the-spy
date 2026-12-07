@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"
uv run python scripts\start_demo.py --interactive
popd
pause
