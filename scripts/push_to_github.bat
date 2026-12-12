@echo off
chcp 65001 >nul 2>&1
setlocal EnableExtensions
title Push Pin Contract Agent to GitHub

set "GHUSER=%~1"
if "%GHUSER%"=="" set "GHUSER=Payne-Zhang"
set "REPO=https://github.com/%GHUSER%/Pin-contract-agent.git"
set "PROJ=%~dp0.."
cd /d "%PROJ%"

set "EXIST="
for /f "delims=" %%r in ('git remote get-url origin 2^>nul') do set "EXIST=%%r"

if defined EXIST goto pushnow

echo ============================================================
echo   Push Pin Contract Agent to GitHub
echo ============================================================
echo.
echo   STEP 1 (browser): open https://github.com/new
echo     name = Pin-contract-agent, visibility = Public,
echo     leave README / .gitignore / license UNCHECKED
echo   STEP 2: press any key here after the repo page loads.
echo.
pause >nul

:pushnow
echo.
echo   Working dir : %CD%
echo   Remote      : %REPO%
echo   Commits     :
git rev-list --count HEAD
echo.

git remote remove origin 2>nul
git remote add origin "%REPO%"
git branch -M main

echo   Pushing. If a GitHub sign-in window opens, log in with the
echo   SAME account as your browser. Slow network may take minutes.
echo.

git push -u origin main
if errorlevel 1 goto pushfail

echo.
echo ============================================================
echo   DONE.  %REPO%
echo   SSH also:  git@github.com:%GHUSER%/Pin-contract-agent.git
echo ============================================================
goto done

:pushfail
echo.
echo [PUSH FAILED] Check:
echo   - Repo exists and is EMPTY (no README added)
echo   - Signed in with the right account in the popup
echo   - Network to github.com is unstable: simply run again
echo   Everything is idempotent, safe to re-run.
goto done

:done
echo.
pause
exit /b 0
