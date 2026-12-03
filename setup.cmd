@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto use_venv
py -3.12 -c "import sys; assert sys.version_info[:2] == (3, 12)" >nul 2>&1
if not errorlevel 1 goto use_launcher
python -c "import sys; assert sys.version_info[:2] == (3, 12)" >nul 2>&1
if not errorlevel 1 goto use_path
echo Install Python 3.12 x64 and make it available through py -3.12 or python.
set "SSU_SETUP_EXIT_CODE=1"
goto done

:use_venv
".venv\Scripts\python.exe" scripts/setup_local.py %*
goto result

:use_launcher
py -3.12 scripts/setup_local.py %*
goto result

:use_path
python scripts/setup_local.py %*

:result
set "SSU_SETUP_EXIT_CODE=%errorlevel%"

:done
if not "%SSU_SETUP_EXIT_CODE%"=="0" echo Setup failed. Read the error above and docs/LOCAL_SETUP.md. No database was reset.
pause
exit /b %SSU_SETUP_EXIT_CODE%
