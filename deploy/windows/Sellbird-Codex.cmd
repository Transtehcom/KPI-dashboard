@echo off
setlocal
cd /d "%~dp0..\.."
chcp 65001 >nul
title TTK - Sellbird - Codex MCP
python -B -m app.sellbird_operator session
if errorlevel 1 pause
endlocal
