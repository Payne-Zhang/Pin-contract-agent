@echo off
setlocal EnableExtensions
chcp 65001 >nul
rem ============================================================
rem  Start local Jenkins for pin-contract-agent (double-click me)
rem  Needs: D:\jenkins\jdk21\bin\java.exe + D:\jenkins\jenkins.war
rem  Jenkins runs in its OWN console window, so closing this
rem  window does NOT stop it. Close the Jenkins window to stop.
rem  Env overrides: PCA_JENKINS_HOME  JENKINS_PORT
rem  Pure ASCII on purpose (no code-page trouble on any Windows).
rem ============================================================

set "JHOME_ROOT=D:\jenkins"
if defined PCA_JENKINS_HOME set "JHOME_ROOT=%PCA_JENKINS_HOME%"
set "JAVA=%JHOME_ROOT%\jdk21\bin\java.exe"
set "WAR=%JHOME_ROOT%\jenkins.war"
set "JHOME=%JHOME_ROOT%\home"
set "JENKINS_HOME=%JHOME%"
set "PORT=8080"
if defined JENKINS_PORT set "PORT=%JENKINS_PORT%"
set "URL=http://127.0.0.1:%PORT%/"

echo [1/3] Checking files...
if not exist "%JAVA%" goto nojava
if not exist "%WAR%" goto nowar
echo      java : %JAVA%
echo      war  : %WAR%
echo      home : %JHOME%

echo [2/3] Checking port %PORT% ...
netstat -ano | findstr /C:"127.0.0.1:%PORT%" | findstr /C:"LISTENING" >nul 2>&1
if not errorlevel 1 goto already

echo      not running, starting a new Jenkins window...
if not exist "%JHOME%" mkdir "%JHOME%"
start "Jenkins %PORT%" "%JAVA%" ^
 -Djenkins.install.runSetupWizard=false ^
 -Dhudson.plugins.git.GitSCM.ALLOW_LOCAL_CHECKOUT=true ^
 -Dhttp.nonProxyHosts="localhost|127.0.0.1" ^
 -Xms512m -Xmx1500m -XX:MaxMetaspaceSize=384m ^
 -jar "%WAR%" --httpPort=%PORT% --httpListenAddress=127.0.0.1

rem If the parent has no console (e.g. launched from a headless shell),
rem "start" cannot create the new window and fails silently -> the wait
rem loop below would then pass off someone else's instance as ours.
rem So verify our own java is really there before waiting.
echo      verifying the new java process ...
set "GOTJAVA="
for /l %%i in (1,1,8) do (
  if not defined GOTJAVA (
    tasklist /FI "IMAGENAME eq java.exe" /NH 2>nul | findstr /I "java.exe" >nul && set "GOTJAVA=1"
    if not defined GOTJAVA ping -n 2 127.0.0.1 >nul 2>&1
  )
)
if not defined GOTJAVA goto nocons

echo      waiting up to 120s for http 200 ...
powershell -NoProfile -Command "$u='%URL%login'; for($i=0;$i -lt 60;$i++){ try{ $r=Invoke-WebRequest -Uri $u -UseBasicParsing -TimeoutSec 2; if($r.StatusCode -eq 200){ exit 0 } }catch{} Start-Sleep -Seconds 2 }; exit 1"
if errorlevel 1 goto timeout
echo      ready.
goto open

:already
echo      already listening on %PORT%, no second instance started.

:open
echo [3/3] Opening %URL%
start "" "%URL%"
echo.
echo Done. This window can be closed; Jenkins keeps running
echo in its own console window. To stop it, close that window.
rem pause 3s so the text can be read (ping instead of timeout:
rem Git for Windows ships a timeout.exe that shadows the System32 one)
ping -n 4 127.0.0.1 >nul 2>&1
exit /b 0

:nojava
echo [ERROR] java not found: %JAVA%
echo         Run install_all.bat once, or set PCA_JENKINS_HOME.
pause
exit /b 1

:nowar
echo [ERROR] jenkins.war not found: %WAR%
echo         Run install_all.bat once, or set PCA_JENKINS_HOME.
pause
exit /b 1

:timeout
echo [ERROR] Jenkins did not answer within 120s.
echo         Check the "Jenkins %PORT%" window and
echo         %JHOME_ROOT%\jenkins_bootstrap.log
pause
exit /b 1

:nocons
echo [ERROR] Could not launch the Jenkins window.
echo         This happens when the script runs without a console
echo         (e.g. started from a headless shell or a service).
echo         Fix: open Explorer and double-click this .bat file.
echo         The java.exe process never appeared, so nothing is
echo         running on port %PORT% because of this script.
pause
exit /b 1
