@echo off
setlocal
cd /d "%~dp0..\.."
chcp 65001 >nul
title TTK - Sellbird - Codex Login
python -B -m app.sellbird_operator browser
if errorlevel 1 pause
endlocal
