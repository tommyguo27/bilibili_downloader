@echo off
setlocal
cd /d "%~dp0"

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

REM ---- Use embedded runtime if available ----
set "EMBEDDED_PYTHON=%~dp0runtime\python\python.exe"
set "EMBEDDED_FFMPEG=%~dp0runtime\ffmpeg"

if exist "%EMBEDDED_PYTHON%" (
    set "PYTHON_CMD=%EMBEDDED_PYTHON%"
    set "PATH=%EMBEDDED_FFMPEG%;%PATH%"
    echo [runtime] Using embedded Python and FFmpeg.
) else (
    where python >nul 2>nul
    if %errorlevel%==0 (
        set "PYTHON_CMD=python"
    ) else (
        where py >nul 2>nul
        if %errorlevel%==0 (
            set "PYTHON_CMD=py -3"
        ) else (
            echo Python was not found. Please install Python 3 and try again.
            pause
            exit /b 1
        )
    )
)

"%PYTHON_CMD%" scripts\bilibili_web.py
if not %errorlevel%==0 (
    echo.
    echo Web UI stopped with an error.
)
pause
