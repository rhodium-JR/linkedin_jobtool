@echo off
setlocal
rem Start from the repository directory, even when double-clicked.
cd /d "%~dp0" || (
    echo Could not open the Job Scraper repository directory.
    pause
    exit /b 1
)
rem Reuse the repository's existing virtual environment.
if not exist ".venv\Scripts\python.exe" (
    echo Missing .venv\Scripts\python.exe. See README.md for setup instructions.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "launch_jobtool.py"
set "result=%errorlevel%"
if not "%result%"=="0" (
    echo Job Scraper exited with error code %result%. Review the message above.
    pause
)
exit /b %result%
