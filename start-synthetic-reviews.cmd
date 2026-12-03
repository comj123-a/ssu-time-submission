@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Follow the Python setup instructions in README.md first.
    pause
    exit /b 1
)
set "SSU_ENABLE_USAINT=0"
set "SSU_FRONTEND_VARIANT=desktop"
echo Synthetic review integration demo only. School login is disabled.
echo Existing school server and private database are not changed.
echo Open http://127.0.0.1:8768/login.html and select the demo button.
".venv\Scripts\python.exe" scripts/check_synthetic_reviews.py --serve
set "SSU_DEMO_EXIT_CODE=%errorlevel%"
pause
exit /b %SSU_DEMO_EXIT_CODE%
