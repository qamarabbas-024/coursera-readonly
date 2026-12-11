@echo off
setlocal
chcp 65001 >nul 2>nul
set "PYTHONUTF8=1"
cd /d "%~dp0"

set "NEED_SETUP=0"
if not exist ".venv\Scripts\python.exe" set "NEED_SETUP=1"
if "%NEED_SETUP%"=="0" (
    ".\.venv\Scripts\python.exe" -c "import tkinter, customtkinter, playwright, requests, rich, pydantic, click; tkinter.Tcl().eval('info patchlevel')" >nul 2>nul
    if errorlevel 1 set "NEED_SETUP=1"
)
if "%NEED_SETUP%"=="1" (
    echo Missing environment or packages. Running setup.bat...
    call "%~dp0setup.bat" --no-pause --skip-ffmpeg
    if errorlevel 1 (
        echo.
        echo [ERROR] Setup failed. Please review the message above.
        pause
        exit /b 1
    )
)

if exist ".\.venv\Scripts\pythonw.exe" (
    start "" ".\.venv\Scripts\pythonw.exe" "main.py" --auto-complete-only
) else (
    start "" ".\.venv\Scripts\python.exe" "main.py" --auto-complete-only
)
exit /b 0
