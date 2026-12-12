@echo off
chcp 65001 >nul 2>&1
setlocal EnableExtensions
title Push Pin Contract Agent to GitHub

set "GHUSER=%~1"
if "%GHUSER%"=="" set "GHUSER=Payne-Zhang"

echo ============================================================
echo   Push Pin Contract Agent to GitHub
echo ============================================================
echo.
echo   STEP 1 (browser, do this first):
echo     Open  https://github.com/new
echo     Repository name : pin-contract-agent
echo     Visibility      : Public
echo     Initialization  : leave ALL unchecked (README/.gitignore/license OFF)
echo     Click "Create repository"
echo.
echo   STEP 2: after the repo page loads, come back and press any key.
echo.
pause >nul

set "REPO=https://github.com/%GHUSER%/pin-contract-agent.git"
set "PROJ=%~dp0.."
cd /d "%PROJ%"

echo.
echo   Working dir : %CD%
echo   Remote URL  : %REPO%
echo   Commits     :
git rev-list --count HEAD
echo.

git remote remove origin 2>nul
git remote add origin "%REPO%"
git branch -M main

echo.
echo   Pushing 23 commits. If a GitHub sign-in window pops up,
echo   log in with the SAME account you use in the browser.
echo.

git push -u origin main
if errorlevel 1 goto pushfail

echo.
echo ============================================================
echo   DONE.  %REPO%
echo   Also available over SSH:
echo     git@github.com:%GHUSER%/pin-contract-agent.git
echo ============================================================
goto done

:pushfail
echo.
echo [PUSH FAILED] Common causes:
echo   - Repo not created yet, or it was created WITH a README
echo   - Username mismatch: %GHUSER%
echo   - Sign-in window cancelled / wrong account
echo   - Network issue: retry
echo   Fix and run again (idempotent).
goto done

:done
echo.
pause
exit /b 0
