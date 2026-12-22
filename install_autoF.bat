@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1

rem Works in both layouts:
rem   repo layout   : <repo>\install_autoF.bat + <repo>\src\pin-contract-agent\webgui\server.py
rem   parent layout : <dir>\install_autoF.bat  + <dir>\io-test-agent\src\pin-contract-agent\webgui\server.py
cd /d "%~dp0"
set "PROJ="
if exist "src\pin-contract-agent\webgui\server.py" set "PROJ=%CD%"
if not defined PROJ if exist "io-test-agent\src\pin-contract-agent\webgui\server.py" set "PROJ=%CD%\io-test-agent"
if not defined PROJ (
    echo [错误] 没找到 src\pin-contract-agent\webgui\server.py
    echo        请把本 bat 放在仓库根目录（或 io-test-agent 的上一层目录）下运行。
    goto fail
)
set "CFGDIR=%LOCALAPPDATA%\autoF"
set "BINDIR=%CFGDIR%\bin"

echo ============================================================
echo   autoF 安装器：注册全局命令，一键打开 IO 测试 Agent 的 GUI
echo ============================================================
echo   项目目录: %PROJ%
echo.

rem ---------------- 1. 定位 Python ----------------
set "PYEXE="
for /f "delims=" %%p in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%p"
if not defined PYEXE for /f "delims=" %%p in ('python -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%p"
if not defined PYEXE (
    echo [错误] 没找到 Python 3。请先安装 Python，并勾选 "Add python.exe to PATH"。
    goto fail
)
echo [1/4] Python: %PYEXE%

rem ---------------- 2. 写入配置并安装命令 ----------------
if not exist "%BINDIR%" mkdir "%BINDIR%" >nul 2>&1
> "%CFGDIR%\project.txt" echo %PROJ%
> "%CFGDIR%\python.txt" echo %PYEXE%
copy /y "%PROJ%\scripts\autoF.bat" "%BINDIR%\autoF.bat" >nul 2>&1
if not exist "%BINDIR%\autoF.bat" (
    echo [错误] 复制 autoF.bat 失败。
    goto fail
)
echo [2/4] 命令已安装: %BINDIR%\autoF.bat

rem ---------------- 3. 追加用户 PATH（PowerShell 写法，避免 setx 1024 截断） ----------------
powershell -NoProfile -ExecutionPolicy Bypass -Command "$bin=Join-Path $env:LOCALAPPDATA 'autoF\bin'; $p=[Environment]::GetEnvironmentVariable('Path','User'); if(-not $p){$p=''}; $parts=@($p -split ';' | Where-Object {$_ -ne ''}); if($parts -notcontains $bin){[Environment]::SetEnvironmentVariable('Path',(($parts + $bin) -join ';'),'User'); Write-Host '[3/4] 已加入用户 PATH'} else {Write-Host '[3/4] 用户 PATH 已包含 autoF'}"
if errorlevel 1 echo [3/4] PATH 写入失败，请手动把 %BINDIR% 加入用户 PATH

rem ---------------- 4. 广播环境变量变更 ----------------
powershell -NoProfile -ExecutionPolicy Bypass -File "%PROJ%\scripts\refresh_env.ps1" >nul 2>&1
echo [4/4] 环境变量已刷新

echo.
echo 安装完成。请新开一个 cmd 窗口，输入: autoF
echo 若新窗口仍提示找不到命令，注销或重启一次即可。
echo.

if defined AUTOF_NO_PAUSE goto done
set "RUN=N"
set /p "RUN=现在启动一次 GUI 验证？[y/N] "
if /i not "%RUN%"=="Y" goto done
set "PATH=%PATH%;%BINDIR%"
call "%BINDIR%\autoF.bat"

:done
if not defined AUTOF_NO_PAUSE pause
exit /b 0

:fail
if not defined AUTOF_NO_PAUSE pause
exit /b 1
