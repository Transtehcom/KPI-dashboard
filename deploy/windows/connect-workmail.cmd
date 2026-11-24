@echo off
setlocal
cd /d "%~dp0..\.."
if exist "python\python.exe" (
    "python\python.exe" -B -m app.mail_credentials
) else (
    python -B -m app.mail_credentials
)
pause
