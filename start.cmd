@echo off
rem Jeruy: housing and sport. One command starts the service.
rem   start.cmd           - start the server (port 8000, or JERUY_PORT)
rem   start.cmd --check   - show which Python and which packages are used, then exit
rem Messages of this file are ASCII on purpose; Russian text is printed by tools\banner.py.
setlocal
cd /d "%~dp0"
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not defined JERUY_PORT set "JERUY_PORT=8000"
if not defined JERUY_HOST set "JERUY_HOST=0.0.0.0"
set "PYTHONNOUSERSITE=1"
set "PYTHONIOENCODING=utf-8"

if not exist "%ROOT%\runtime\python.exe" goto source
rem Release kit: bundled runtime and packages only.
set "PY=%ROOT%\runtime\python.exe"
set "PYTHONHOME="
set "PYTHONPATH=%ROOT%\vendor;%ROOT%"
goto run

:source
rem Running from sources: python from PATH must already have the dependencies.
set "PY=python"
where python >nul 2>nul
if errorlevel 1 (
    echo ERROR: runtime\python.exe not found and "python" is not in PATH.
    pause
    exit /b 1
)
set "PYTHONPATH=%ROOT%;%PYTHONPATH%"

:run
if /i "%~1"=="--check" (
    "%PY%" "%ROOT%\tools\banner.py" --check
    exit /b %errorlevel%
)
"%PY%" "%ROOT%\tools\banner.py"
"%PY%" -m uvicorn app.main:app --host %JERUY_HOST% --port %JERUY_PORT%
set "RC=%errorlevel%"
if not "%RC%"=="0" (
    echo Server stopped with exit code %RC%.
    echo If port %JERUY_PORT% is already in use, choose another one and start again:
    echo   cmd:        set JERUY_PORT=8123  then  start.cmd
    echo   PowerShell: $env:JERUY_PORT=8123; .\start.cmd
    pause
)
exit /b %RC%
