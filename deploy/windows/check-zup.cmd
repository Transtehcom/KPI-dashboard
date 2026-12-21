@echo off
setlocal
cd /d "%~dp0..\.."
chcp 65001 >nul
if exist "python\python.exe" (
    "python\python.exe" -B manage.py check-zup
) else (
    python -B manage.py check-zup
)
set "result=%errorlevel%"
pause
exit /b %result%
