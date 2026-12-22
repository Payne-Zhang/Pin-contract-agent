@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
set "PYTHONIOENCODING=utf-8"

rem Works in both layouts:
rem   repo layout   : <repo>\install_all.bat  + <repo>\scripts\bootstrap.py
rem   parent layout : <dir>\install_all.bat   + <dir>\io-test-agent\scripts\bootstrap.py
cd /d "%~dp0"
set "PROJ="
if exist "scripts\bootstrap.py" set "PROJ=%CD%"
if not defined PROJ if exist "io-test-agent\scripts\bootstrap.py" set "PROJ=%CD%\io-test-agent"
if not defined PROJ (
    echo [ERROR] scripts\bootstrap.py not found.
    echo         Run this bat from the repository root, or from the folder above io-test-agent.
    goto fail
)
set "BOOT=%PROJ%\scripts\bootstrap.py"

echo ============================================================
echo   IO Test Agent - One-Click Deploy (new PC)
echo ============================================================
echo   Project: %PROJ%
echo.

rem ---------------- 1. Locate Python ----------------
set "PYEXE="
for /f "delims=" %%p in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%p"
if not defined PYEXE for /f "delims=" %%p in ('python -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%p"
if not defined PYEXE (
    echo [ERROR] Python 3 not found. Install Python 3.9+ and check "Add python.exe to PATH".
    goto fail
)
echo [Python] %PYEXE%
echo.

if /i "%~1"=="--check" goto do_check

"%PYEXE%" "%BOOT%"
if errorlevel 1 goto fail

echo.
echo Done. Open a NEW cmd window and type: autoF
echo If "command not found", log out / reboot once (PATH was updated).
goto done

:do_check
"%PYEXE%" "%BOOT%" --check
set "RC=%ERRORLEVEL%"
if not defined AUTOF_NO_PAUSE pause
exit /b %RC%

:done
if not defined AUTOF_NO_PAUSE pause
exit /b 0

:fail
echo.
echo [FAILED] Deployment incomplete. Fix the issue above and retry.
if not defined AUTOF_NO_PAUSE pause
exit /b 1
