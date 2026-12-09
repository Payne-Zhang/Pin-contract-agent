@echo off
setlocal EnableExtensions

rem ============================================================
rem  autoF - 启动 IO 测试 Agent 的本地网页 GUI
rem  由 install_autoF.bat 安装到 %LOCALAPPDATA%\autoF\bin
rem ============================================================

set "CFGDIR=%LOCALAPPDATA%\autoF"
if not exist "%CFGDIR%\project.txt" (
    echo [autoF] 尚未安装，请先运行项目上层的 install_autoF.bat
    exit /b 1
)

set /p "PROJ="<"%CFGDIR%\project.txt"
set /p "PYEXE="<"%CFGDIR%\python.txt"

if not exist "%PYEXE%" (
    echo [autoF] Python 路径失效：%PYEXE%
    echo [autoF] 请重新运行 install_autoF.bat
    exit /b 1
)

set "SERVER=%PROJ%\src\pin-contract-agent\webgui\server.py"
if not exist "%SERVER%" (
    echo [autoF] 找不到 WebGUI 程序：%SERVER%
    echo [autoF] 项目可能被移动，请重新运行 install_autoF.bat
    exit /b 1
)

set "PORT=8765"

rem ---------- 已有实例在跑就直接开浏览器 ----------
powershell -NoProfile -Command "try{$c=New-Object Net.Sockets.TcpClient;$c.Connect('127.0.0.1',%PORT%);$c.Close();exit 0}catch{exit 1}" >nul 2>&1
if not errorlevel 1 (
    echo [autoF] GUI 已在运行，正在打开浏览器...
    start "" "http://127.0.0.1:%PORT%/"
    exit /b 0
)

rem ---------- 冷启动：后台拉起服务 ----------
echo [autoF] 正在启动 WebGUI...
powershell -NoProfile -Command "Start-Process -WindowStyle Minimized -FilePath '%PYEXE%' -ArgumentList '%SERVER%' -WorkingDirectory '%PROJ%\src\pin-contract-agent'" >nul 2>&1

for /l %%i in (1,1,25) do (
    powershell -NoProfile -Command "try{$c=New-Object Net.Sockets.TcpClient;$c.Connect('127.0.0.1',%PORT%);$c.Close();exit 0}catch{exit 1}" >nul 2>&1
    if not errorlevel 1 goto ready
    timeout /t 1 /nobreak >nul
)

echo [autoF] 启动超时。请检查任务栏最小化的窗口，或手动运行：
echo         cd /d "%PROJ%\src\pin-contract-agent"
echo         "%PYEXE%" webgui\server.py
exit /b 1

:ready
start "" "http://127.0.0.1:%PORT%/"
echo [autoF] 已就绪：http://127.0.0.1:%PORT%/
exit /b 0
