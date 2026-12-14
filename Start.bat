@echo off
setlocal
cd /d "%~dp0" || exit /b 1
where py >nul 2>&1
if errorlevel 1 (
    python -X utf8 start.py %*
) else (
    py -3 -X utf8 start.py %*
)
if errorlevel 1 (
    echo Check Python 3.11+ and the messages above. See README.md.
    pause
    exit /b 1
)
