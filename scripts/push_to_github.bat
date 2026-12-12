@echo off
chcp 65001 >nul 2>&1
setlocal EnableExtensions
title Push Pin Contract Agent to GitHub

echo ============================================================
echo   Push Pin Contract Agent to GitHub
echo ============================================================
echo.
echo   PREREQUISITE (do this once in your browser):
echo     1. Go to https://github.com/new
echo     2. Repository name:   pin-contract-agent
echo     3. Choose PUBLIC (required by the competition)
echo     4. DO NOT check "Add a README" / .gitignore / license
echo        (keep it completely EMPTY)
echo     5. Click "Create repository"
echo.
echo   Then paste your GitHub username below.
echo.

set /p GHUSER="Your GitHub username: "
if "%GHUSER%"=="" goto fail

set "REPO=https://github.com/%GHUSER%/pin-contract-agent.git"
set "PROJ=%~dp0.."
cd /d "%PROJ%"

echo.
echo   Working dir : %CD%
echo   Remote URL  : %REPO%
echo   Commits     :
git rev-list --count HEAD
echo.

rem --- remove old remote if any, then set the new one ---
git remote remove origin 2>nul
git remote add origin "%REPO%"

rem --- make sure default branch is main (GitHub default) ---
git branch -M main

echo.
echo   Pushing. If a GitHub sign-in window pops up, log in with
echo   the SAME account you used in the browser (browser login
echo   does NOT auto-login the git command line).
echo.

git push -u origin main
if errorlevel 1 goto pushfail

echo.
echo ============================================================
echo   DONE. Repository: %REPO%
echo   Verify in browser: %REPO%
echo ============================================================
goto done

:pushfail
echo.
echo [PUSH FAILED] Common causes:
echo   - Repository not created / not empty on github.com/new
echo   - Wrong username in URL
echo   - Sign-in window declined or wrong account
echo   - Network/proxy issue (retry)
echo   Fix the above and run this script again (it is idempotent).
goto done

:fail
echo [ERROR] No username entered.
:done
echo.
pause
exit /b 0
