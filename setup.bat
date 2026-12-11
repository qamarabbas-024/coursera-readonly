@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"

set "NO_PAUSE=0"
set "SKIP_FFMPEG=0"
for %%A in (%*) do (
    if /i "%%~A"=="--no-pause" set "NO_PAUSE=1"
    if /i "%%~A"=="--skip-ffmpeg" set "SKIP_FFMPEG=1"
    if /i "%%~A"=="--readonly" set "SKIP_FFMPEG=1"
)
if not exist "%~dp0start.bat" set "SKIP_FFMPEG=1"

echo ==================================================
echo  Universal Coursera Study Manager - Environment Setup
echo ==================================================

echo.
echo [1/6] Scanning for Python 3.10+ (with tkinter)...
set "PY_CMD="
call :find_python
if defined PY_CMD goto python_ready

echo Real Python 3.10+ not found on PATH or standard install folders.
where winget >nul 2>nul
if not errorlevel 1 (
    echo Attempting to install Python 3.12 via winget...
    winget install --id Python.Python.3.12 -e --source winget --scope user --silent --accept-source-agreements --accept-package-agreements
    call :refresh_path
    call :find_python
    if defined PY_CMD goto python_ready
)

echo Downloading official Python 3.12.9 installer directly from python.org...
set "PY_INSTALLER=%TEMP%\csm_python_312.exe"
curl.exe -fSL --retry 3 --retry-delay 2 "https://www.python.org/ftp/python/3.12.9/python-3.12.9-amd64.exe" -o "%PY_INSTALLER%"
if errorlevel 1 (
    echo ERROR: Failed to download Python 3.12 installer from python.org.
    echo Download manually from https://www.python.org/downloads/windows/ and check "Add python.exe to PATH".
    goto setup_error
)
echo Installing Python 3.12 silently (no admin needed, includes tkinter and pip)...
"%PY_INSTALLER%" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_tcltk=1 Include_pip=1 SimpleInstall=1
set "PY_INST_RC=%errorlevel%"
del /f /q "%PY_INSTALLER%" >nul 2>nul
call :refresh_path
call :find_python
if not defined PY_CMD (
    echo ERROR: Python 3.10+ could not be detected after silent install ^(exit=%PY_INST_RC%^).
    echo Please install Python 3.12 from https://www.python.org/downloads/windows/ and re-run setup.bat.
    goto setup_error
)

:python_ready
set "PY_EXE_PATH="
for /f "delims=" %%E in ('call %PY_CMD% -c "import sys; print(sys.executable)"') do set "PY_EXE_PATH=%%E"
echo Found Python: "%PY_EXE_PATH%"
call %PY_CMD% --version
if defined PY_EXE_PATH call :ensure_user_path_for_exe "%PY_EXE_PATH%"

echo.
echo [2/6] Checking virtual environment (.venv) and pip...
if exist ".venv\Scripts\python.exe" (
    ".\.venv\Scripts\python.exe" -c "import sys, tkinter; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
    if errorlevel 1 (
        echo Existing .venv is broken or incompatible; rebuilding cleanly...
        rmdir /s /q ".venv"
    ) else (
        echo Valid .venv found, reusing it.
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating .venv using %PY_EXE_PATH%...
    call %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo ERROR: Failed to create virtual environment.
        goto setup_error
    )
)

".\.venv\Scripts\python.exe" -m pip --version >nul 2>nul
if errorlevel 1 (
    echo Repairing pip inside .venv...
    ".\.venv\Scripts\python.exe" -m ensurepip --upgrade
    if errorlevel 1 goto setup_error
)

echo.
echo [3/6] Installing/updating required Python libraries (requirements.txt)...
if exist "wheels\*.whl" (
    echo Local wheels cache detected; trying offline install first...
    ".\.venv\Scripts\python.exe" -m pip install --no-index --find-links="wheels" -r requirements.txt
    if not errorlevel 1 goto libs_ready
    echo Offline wheel install incomplete for this Python build; reusing local wheels with online PyPI...
    ".\.venv\Scripts\python.exe" -m pip install --prefer-binary --retries 3 --timeout 60 --find-links="wheels" -r requirements.txt
    if errorlevel 1 goto setup_error
) else (
    ".\.venv\Scripts\python.exe" -m pip install --upgrade pip --retries 2 --timeout 30 >nul 2>nul
    ".\.venv\Scripts\python.exe" -m pip install --prefer-binary --retries 3 --timeout 60 -r requirements.txt
    if errorlevel 1 goto setup_error
)
:libs_ready

echo.
echo [4/6] Scanning Playwright Chromium browser runtime...
".\.venv\Scripts\python.exe" -c "import os; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); exe=p.chromium.executable_path; p.stop(); raise SystemExit(0 if exe and os.path.exists(exe) else 1)" >nul 2>nul
if errorlevel 1 (
    echo Playwright Chromium browser missing; installing...
    ".\.venv\Scripts\python.exe" -m playwright install chromium
    if errorlevel 1 (
        echo Retrying Playwright Chromium install...
        ".\.venv\Scripts\python.exe" -m playwright install chromium
        if errorlevel 1 goto setup_error
    )
    ".\.venv\Scripts\python.exe" -c "import os; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); exe=p.chromium.executable_path; p.stop(); raise SystemExit(0 if exe and os.path.exists(exe) else 1)"
    if errorlevel 1 (
        echo ERROR: Playwright Chromium verification failed after install.
        goto setup_error
    )
) else (
    echo Playwright Chromium runtime verified OK.
)

echo.
echo [5/6] Checking FFmpeg / FFprobe and User PATH...
if "%SKIP_FFMPEG%"=="1" (
    echo Read-Only mode active; skipping FFmpeg install.
    goto verify_imports
)
call :find_ffmpeg
if defined FFMPEG_EXE goto ffmpeg_found

where winget >nul 2>nul
if errorlevel 1 (
    echo WARNING: FFmpeg/FFprobe missing and winget unavailable. Install FFmpeg manually for local downloads.
    goto verify_imports
)

echo FFmpeg/FFprobe missing; installing Gyan.FFmpeg via winget...
winget install --id Gyan.FFmpeg -e --source winget --accept-source-agreements --accept-package-agreements
call :refresh_path
call :find_ffmpeg
if not defined FFMPEG_EXE (
    echo WARNING: Could not auto-locate FFmpeg after winget install. Restart terminal or install manually if using Download mode.
    goto verify_imports
)

:ffmpeg_found
echo Found FFmpeg: %FFMPEG_EXE%
for %%F in ("%FFMPEG_EXE%") do call :add_dir_to_user_path "%%~dpF"
call :refresh_path
ffmpeg -version | findstr /B /C:"ffmpeg version"
ffprobe -version | findstr /B /C:"ffprobe version"

:verify_imports
echo.
echo [6/6] Running final environment verification...
".\.venv\Scripts\python.exe" -c "import tkinter, customtkinter, playwright, requests, rich, pydantic, click, main; tkinter.Tcl().eval('info patchlevel'); print('Setup verified OK')"
if errorlevel 1 goto setup_error

echo.
echo ==================================================
echo  Setup complete!
echo  - start_autocomplete_only.bat : No-download auto-complete mode
echo  - start_manual.bat            : Choose courses manually
echo  - start.bat                   : Universal full mode (all courses; download + auto-complete)
echo ==================================================
if "%NO_PAUSE%"=="0" pause
exit /b 0

:find_python
set "PY_CMD="
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys, tkinter; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PY_CMD=py -3"
        exit /b 0
    )
)
where python >nul 2>nul
if not errorlevel 1 (
    python -c "import os, sys, tkinter; exe=sys.executable.lower(); raise SystemExit(0 if (sys.version_info >= (3, 10) and 'windowsapps' not in exe) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "PY_CMD=python"
        exit /b 0
    )
)
for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
    "C:\Program Files\Python314\python.exe"
    "C:\Program Files\Python313\python.exe"
    "C:\Program Files\Python312\python.exe"
    "C:\Program Files\Python311\python.exe"
    "C:\Python314\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
) do (
    if exist "%%~P" (
        "%%~P" -c "import sys, tkinter; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
        if not errorlevel 1 (
            set PY_CMD="%%~P"
            exit /b 0
        )
    )
)
exit /b 0

:find_ffmpeg
set "FFMPEG_EXE="
for /f "delims=" %%F in ('where ffmpeg 2^>nul') do (
    if not defined FFMPEG_EXE set "FFMPEG_EXE=%%F"
)
if defined FFMPEG_EXE exit /b 0
for /f "delims=" %%F in ('powershell -NoProfile -Command "$roots=@(\"$env:LOCALAPPDATA\Microsoft\WinGet\Links\",\"$env:LOCALAPPDATA\Microsoft\WinGet\Packages\",\"C:\ffmpeg\bin\",\"C:\Program Files\ffmpeg\bin\"); foreach($r in $roots){ if(Test-Path $r){ $hit=Get-ChildItem -Path $r -Filter ffmpeg.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName; if($hit){ $hit; break } } }"') do (
    if not defined FFMPEG_EXE set "FFMPEG_EXE=%%F"
)
exit /b 0

:refresh_path
for /f "delims=" %%P in ('powershell -NoProfile -Command "$m=[Environment]::GetEnvironmentVariable('Path','Machine'); $u=[Environment]::GetEnvironmentVariable('Path','User'); ($m + ';' + $u).Trim(';')"') do set "PATH=%%P"
exit /b 0

:ensure_user_path_for_exe
set "EXE_DIR="
for %%I in ("%~1") do set "EXE_DIR=%%~dpI"
if not defined EXE_DIR exit /b 0
call :add_dir_to_user_path "%EXE_DIR%"
if exist "%EXE_DIR%Scripts\" call :add_dir_to_user_path "%EXE_DIR%Scripts"
call :refresh_path
exit /b 0

:add_dir_to_user_path
set "CSM_ADD_DIR=%~1"
powershell -NoProfile -Command "$dir=($env:CSM_ADD_DIR).TrimEnd('\'); if(-not $dir){ exit 0 }; $cur=[Environment]::GetEnvironmentVariable('Path','User'); $parts=@(); if($cur){ $parts=$cur -split ';' | Where-Object { $_ -and $_.Trim() } }; if($parts | Where-Object { $_.TrimEnd('\').Equals($dir, [System.StringComparison]::OrdinalIgnoreCase) }){ exit 0 }; $next=(@($parts + $dir) -join ';'); [Environment]::SetEnvironmentVariable('Path', $next, 'User'); Write-Host ('Added to User PATH: ' + $dir)" >nul 2>nul
set "CSM_ADD_DIR="
exit /b 0

:setup_error
echo.
echo ERROR: Environment setup failed. Review the error above.
if "%NO_PAUSE%"=="0" pause
exit /b 1
