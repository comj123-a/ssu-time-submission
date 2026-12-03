@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run setup.cmd --mode basic for the recording demo or setup.cmd --mode full for vector and school modes.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" scripts/serve_recording_demo.py %*
set "SSU_EXIT_CODE=%errorlevel%"
pause
exit /b %SSU_EXIT_CODE%
