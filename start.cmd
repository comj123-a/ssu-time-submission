@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Please follow the Python setup instructions in README.md first.
    pause
    exit /b 1
)
set "SSU_FRONTEND_VARIANT=desktop"
set "SSU_ENABLE_USAINT=0"
echo When the server starts, open http://127.0.0.1:8765/
echo Use demo mode first. Press Ctrl+C in this window to stop the server.
".venv\Scripts\python.exe" run.py
set "SSU_SERVER_EXIT_CODE=%errorlevel%"
pause
exit /b %SSU_SERVER_EXIT_CODE%
