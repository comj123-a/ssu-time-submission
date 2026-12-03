@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Follow the Python setup instructions in README.md first.
    pause
    exit /b 1
)
set "SSU_USAINT_PROVIDER=python"
set "SSU_ENABLE_USAINT=1"
set "SSU_FRONTEND_VARIANT=desktop"
echo School login is enabled only on this local PC. No external deployment.
echo Close the other SSU-Time server before starting this one.
echo Open http://127.0.0.1:8765/ and enter credentials yourself on the login page.
".venv\Scripts\python.exe" run.py
set "SSU_SERVER_EXIT_CODE=%errorlevel%"
pause
exit /b %SSU_SERVER_EXIT_CODE%
