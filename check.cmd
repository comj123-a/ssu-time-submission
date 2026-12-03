@echo off
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
    echo Please follow README.md to create .venv first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -B scripts\doctor.py
set "SSU_CHECK_EXIT_CODE=%errorlevel%"
pause
exit /b %SSU_CHECK_EXIT_CODE%
