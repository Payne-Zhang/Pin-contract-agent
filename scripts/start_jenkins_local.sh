#!/usr/bin/env bash
# 本机 Jenkins 启动脚本（Windows + Git Bash）
# 前置：JDK 21 与 jenkins.war 在 D:/jenkins/；JENKINS_HOME 在 D 盘（C 盘空间紧张）
set -u
JAVA="D:/jenkins/jdk21/bin/java.exe"
WAR="D:/jenkins/jenkins.war"
HOME_DIR="D:/jenkins/home"
PORT="${JENKINS_PORT:-8080}"

if [ ! -x "$JAVA" ] || [ ! -f "$WAR" ]; then
    echo "[错误] 缺少 $JAVA 或 $WAR" >&2
    exit 1
fi

echo "[Jenkins] http://127.0.0.1:${PORT}  JENKINS_HOME=${HOME_DIR}"
JENKINS_HOME="$HOME_DIR" "$JAVA" \
  -Djenkins.install.runSetupWizard=false \
  -Dhudson.plugins.git.GitSCM.ALLOW_LOCAL_CHECKOUT=true \
  -Dhttp.proxyHost=127.0.0.1 -Dhttp.proxyPort=61043 \
  -Dhttps.proxyHost=127.0.0.1 -Dhttps.proxyPort=61043 \
  -Dhttp.nonProxyHosts='localhost|127.0.0.1' \
  -Xms512m -Xmx1500m -XX:MaxMetaspaceSize=384m \
  -jar "$WAR" --httpPort="$PORT" --httpListenAddress=127.0.0.1
