#!/usr/bin/env python3
"""新电脑一键部署引导器 —— 装 pyserial + 注册 autoF + 安装 Jenkins 全套。

由上层 install_all.bat 调用；也可直接 `python scripts/bootstrap.py --check` 只体检。

设计原则：
  * 幂等：每一步先探测，已完成就跳过，可反复运行。
  * 可诊断：--check 只报告不改；失败给明确原因和下一步。
  * 不写真值：只动环境（pip / PATH / Jenkins 运行时），不碰项目里的 frozen/expected/issues。
  * 路径来自项目位置，不写死 C:/Users/...；jenkins job 的 SCM URL 自动生成。

安装内容：
  1) pyserial            —— 串口自动采集依赖（核心链路零三方依赖，仅此项需要）
  2) autoF 全局命令      —— 复用 install_autoF.bat 的注册逻辑
  3) Jenkins 运行时      —— JDK21(清华镜像) + war(清华镜像) + CLI + 管理员账号 + 4 插件 + job
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

# ---------- 路径与常量 ----------
SCRIPTS = Path(__file__).resolve().parent          # io-test-agent/scripts
PROJECT = SCRIPTS.parent                            # io-test-agent
ROOT = PROJECT.parent                               # 上层（bat 所在目录）
LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
CFGDIR = LOCAL / "autoF"
BINDIR = CFGDIR / "bin"
JPROTO = Path(os.environ.get("PCA_JENKINS_HOME", "D:/jenkins"))  # 可被环境变量覆盖
JHOME = JPROTO / "home"
JWAR = JPROTO / "jenkins.war"
JCLI = JPROTO / "jenkins-cli.jar"
JJDK = JPROTO / "jdk21"
JAVA = JJDK / "bin" / "java.exe"
JENKINS_URL = "http://127.0.0.1:8080"
JOB = "io-test-agent"

# 首个管理员账号：Jenkins 用户数为 0 时，首页会 302 到「创建第一个管理员」向导，
# 深链接（/job/xxx）却能匿名访问，容易让人误判成"登录坏了"。装完就直接建号，把这一步填掉。
ADMIN_USER = os.environ.get("PCA_JENKINS_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("PCA_JENKINS_ADMIN_PASSWORD", "pca-jenkins")
ADMIN_FULLNAME = os.environ.get("PCA_JENKINS_ADMIN_FULLNAME", "Local Admin")
ADMIN_EMAIL = os.environ.get("PCA_JENKINS_ADMIN_EMAIL", "admin@io-test-agent.local")
ADMIN_EMAIL_NEEDED = True   # 2.580 起首个账号表单对邮箱做格式校验，留空会被拒

MIRROR_ADOPTIUM = "https://mirrors.tuna.tsinghua.edu.cn/Adoptium/21/jdk/x64/windows/"
MIRROR_JENKINS = "https://mirrors.tuna.tsinghua.edu.cn/jenkins/war-stable/2.580.3/jenkins.war"
JDK_ZIP = "OpenJDK21U-jdk_x64_windows_hotspot_21.0.13.1_2.zip"
PLUGINS = ["workflow-aggregator", "git", "junit", "timestamper"]

STEP = 0
TOTAL_STEPS = 9   # 与 main() 里 ensure_* 的调用数一致，改一处要同步


def say(msg: str) -> None:
    print(msg, flush=True)


def header(title: str) -> None:
    global STEP
    STEP += 1
    say(f"\n[{STEP}/{TOTAL_STEPS}] {title}")


def run(cmd: list[str], *, capture: bool = False, check: bool = False,
        timeout: int = 120) -> subprocess.CompletedProcess:
    cp = subprocess.run(cmd, capture_output=capture, text=True, timeout=timeout,
                        encoding="utf-8", errors="replace")
    if check and cp.returncode != 0:
        raise RuntimeError(f"命令失败({' '.join(cmd)}): rc={cp.returncode}\n"
                           f"{(cp.stdout or '')[-800:]}\n{(cp.stderr or '')[-800:]}")
    return cp


def python_exe() -> str:
    return sys.executable


# ---------- 探测 ----------
def probe_pyserial() -> tuple[bool, str]:
    cp = run([python_exe(), "-c", "import serial;print(serial.VERSION)"], capture=True)
    if cp.returncode == 0:
        return True, f"pyserial {cp.stdout.strip()}"
    return False, "未安装"


def probe_autof() -> tuple[bool, str]:
    ok = ((CFGDIR / "project.txt").is_file()
          and (CFGDIR / "python.txt").is_file()
          and (BINDIR / "autoF.bat").is_file())
    return ok, f"配置目录 {CFGDIR}" if ok else "未注册"


def probe_java() -> tuple[bool, str]:
    if JAVA.is_file():
        cp = run([str(JAVA), "-version"], capture=True)
        m = re.search(r'version "(\d+)', cp.stderr or "")
        if m and int(m.group(1)) >= 21:
            return True, f"Temurin {m.group(1)} @ {JAVA}"
    for c in ("java",):
        p = shutil.which(c)
        if p:
            cp = run([p, "-version"], capture=True)
            m = re.search(r'version "(\d+)', cp.stderr or "")
            if m and int(m.group(1)) >= 21:
                return True, f"系统 Java {m.group(1)} @ {p}"
    return False, "无 Java 21"


def probe_war() -> tuple[bool, str]:
    if JWAR.is_file() and JWAR.stat().st_size > 40_000_000:
        return True, f"{JWAR.name} {JWAR.stat().st_size // 1024 // 1024}MB"
    return False, "未下载"


def probe_cli() -> tuple[bool, str]:
    return (JCLI.is_file() and JCLI.stat().st_size > 1_000_000,
            str(JCLI) if JCLI.is_file() else "未下载")


def probe_jenkins_up() -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(JENKINS_URL + "/api/json", timeout=3) as r:
            r.read(200)
            return True, JENKINS_URL
    except Exception:
        return False, "未运行"


def probe_plugins() -> tuple[bool, str]:
    if not JCLI.is_file() or not (JAVA.is_file() or shutil.which("java")):
        return False, "前置缺失"
    jv = str(JAVA) if JAVA.is_file() else shutil.which("java")
    cp = run([jv, "-jar", str(JCLI), "-s", JENKINS_URL, "-webSocket",
              "list-plugins"], capture=True, timeout=60)
    if cp.returncode != 0:
        return False, "Jenkins 未就绪或 CLI 失败"
    missing = [p for p in PLUGINS if not re.search(rf"(?m)^{re.escape(p)}\s", cp.stdout or "")]
    return (not missing), ("全部已装" if not missing else "缺: " + ", ".join(missing))


def probe_job() -> tuple[bool, str]:
    cfg = JHOME / "jobs" / JOB / "config.xml"
    if not cfg.is_file():
        return False, "未创建"
    up, _ = probe_jenkins_up()
    if not up:
        return True, f"{cfg}（Jenkins 未运行，未在线校验）"
    try:
        with urllib.request.urlopen(f"{JENKINS_URL}/job/{JOB}/api/json", timeout=3) as r:
            r.read(200)
        return True, "在线可见"
    except Exception:
        return False, "配置文件存在但 Jenkins 未识别"


def human_users() -> list[str]:
    """JENKINS_HOME/users 下有哪几个真人账号（忽略 Jenkins 自建的 agent_* 目录）。"""
    d = JHOME / "users"
    if not d.is_dir():
        return []
    names = []
    for p in sorted(d.iterdir()):
        if p.is_dir() and not p.name.startswith("agent_"):
            names.append(p.name.split("_")[0])
    return names


def probe_admin() -> tuple[bool, str]:
    users = human_users()
    if users:
        return True, "账号: " + ", ".join(users)
    up, _ = probe_jenkins_up()
    if not up:
        return False, "无账号（Jenkins 未运行，未在线校验）"
    return False, "无账号：首页会跳到「创建第一个管理员」向导"


def emit(name: str, ok: bool, detail: str) -> None:
    say(f"  {'[OK]  ' if ok else '[MISS]'} {name:<12} {detail}")


# ---------- 安装步骤 ----------
def ensure_pyserial() -> None:
    header("pyserial（串口自动采集依赖）")
    ok, d = probe_pyserial()
    emit("pyserial", ok, d)
    if ok:
        return
    say("  → pip install pyserial ...")
    run([python_exe(), "-m", "pip", "install", "pyserial"], check=True, timeout=300)
    ok, d = probe_pyserial()
    if not ok:
        raise RuntimeError("pyserial 安装后仍无法导入")
    emit("pyserial", True, d)


def ensure_autof() -> None:
    header("autoF 全局命令（任意 cmd 输入 autoF 打开 GUI）")
    ok, d = probe_autof()
    emit("autoF", ok, d)
    if ok:
        # 已注册也校正一次路径（项目可能被拷贝）
        pass
    BINDIR.mkdir(parents=True, exist_ok=True)
    (CFGDIR / "project.txt").write_text(str(PROJECT) + "\n", encoding="utf-8")
    (CFGDIR / "python.txt").write_text(python_exe() + "\n", encoding="utf-8")
    shutil.copyfile(SCRIPTS / "autoF.bat", BINDIR / "autoF.bat")
    ps = ("$bin=" + repr(str(BINDIR)).replace("'", '"') + ";"
          "$p=[Environment]::GetEnvironmentVariable('Path','User');"
          "if(-not $p){$p=''};"
          "$parts=@($p -split ';' | Where-Object {$_ -ne ''});"
          "if($parts -notcontains $bin){"
          "[Environment]::SetEnvironmentVariable('Path',(($parts + $bin) -join ';'),'User');"
          "Write-Host 'added'}else{Write-Host 'exists'}")
    run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        capture=True)
    refresh = SCRIPTS / "refresh_env.ps1"
    if refresh.is_file():
        run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(refresh)],
            capture=True)
    emit("autoF", True, f"已注册到 {BINDIR}（新开 cmd 生效）")


def download(url: str, dst: Path, min_size: int = 0) -> None:
    tmp = dst.with_suffix(dst.suffix + ".part")
    if tmp.exists():
        tmp.unlink()
    say(f"  → 下载 {url}")
    say(f"    到 {dst}（首次约 1-2 分钟，请耐心）")

    def hook(block: int, bsize: int, total: int) -> None:
        if total > 0 and block % 200 == 0:
            say(f"    {min(100, block * bsize * 100 // total)}%")

    urllib.request.urlretrieve(url, str(tmp), hook)
    if min_size and tmp.stat().st_size < min_size:
        raise RuntimeError(f"下载文件过小：{tmp.stat().st_size} < {min_size}")
    tmp.replace(dst)


def ensure_java() -> None:
    header("JDK 21（Jenkins 2.580 要求 Java 21+）")
    ok, d = probe_java()
    emit("Java21", ok, d)
    if ok:
        return
    JPROTO.mkdir(parents=True, exist_ok=True)
    zpath = JPROTO / JDK_ZIP
    if not zpath.is_file() or zpath.stat().st_size < 100_000_000:
        download(MIRROR_ADOPTIUM + JDK_ZIP, zpath, 100_000_000)
    say("  → 解压 JDK ...")
    with zipfile.ZipFile(zpath) as z:
        top = sorted({n.split("/")[0] for n in z.namelist() if "/" in n})[0]
        target = JPROTO / "jdk21_extract"
        if target.exists():
            shutil.rmtree(target)
        z.extractall(target)
    src = target / top
    if not (src / "bin" / "java.exe").is_file():
        cand = next((p for p in target.rglob("java.exe")), None)
        if cand:
            src = cand.parent.parent
        else:
            raise RuntimeError("JDK 解压后找不到 java.exe")
    if JJDK.exists():
        shutil.rmtree(JJDK)
    src.replace(JJDK)
    shutil.rmtree(target, ignore_errors=True)
    ok, d = probe_java()
    if not ok:
        raise RuntimeError("JDK 安装后仍不可用")
    emit("Java21", True, d)


def ensure_war() -> None:
    header("Jenkins 2.580.3 war")
    ok, d = probe_war()
    emit("jenkins.war", ok, d)
    if ok:
        return
    JPROTO.mkdir(parents=True, exist_ok=True)
    download(MIRROR_JENKINS, JWAR, 40_000_000)
    emit("jenkins.war", True, f"{JWAR.stat().st_size // 1024 // 1024}MB")


def jvm_args() -> list[str]:
    """把环境代理传给 JVM（插件安装要走代理）。"""
    args = [
        "-Djenkins.install.runSetupWizard=false",
        "-Dhudson.plugins.git.GitSCM.ALLOW_LOCAL_CHECKOUT=true",
        "-Dhudson.model.DownloadService.noSignatureCheck=true",
    ]
    proxy = (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "")
    if proxy:
        u = proxy.replace("http://", "").replace("https://", "").rstrip("/")
        host, _, port = u.partition(":")
        args += [f"-Dhttps.proxyHost={host}", f"-Dhttps.proxyPort={port or '80'}",
                 f"-Dhttp.proxyHost={host}", f"-Dhttp.proxyPort={port or '80'}"]
    return args


def start_jenkins() -> None:
    jv = str(JAVA) if JAVA.is_file() else shutil.which("java")
    env = dict(os.environ)
    env["JENKINS_HOME"] = str(JHOME)
    JHOME.mkdir(parents=True, exist_ok=True)
    log = JPROTO / "jenkins_bootstrap.log"
    cmd = [jv] + jvm_args() + ["-jar", str(JWAR), "--httpPort=8080"]
    with open(log, "ab") as f:
        subprocess.Popen(cmd, env=env, stdout=f, stderr=subprocess.STDOUT,
                         creationflags=subprocess.CREATE_NEW_CONSOLE
                         if os.name == "nt" else 0)
    say(f"  → 启动中，日志 {log}")
    for i in range(90):
        up, _ = probe_jenkins_up()
        if up:
            return
        time.sleep(2)
    raise RuntimeError(f"Jenkins 90 秒内未就绪，请查看日志 {log}")


def ensure_jenkins() -> None:
    header("Jenkins 服务（初始化 + 启动）")
    # init.groovy：跳过向导 + 关闭本机鉴权
    init = JHOME / "init.groovy.d" / "00-security.groovy"
    init.parent.mkdir(parents=True, exist_ok=True)
    init.write_text(
        "// 一键部署生成：本机演示，仅监听 127.0.0.1\n"
        "import jenkins.model.*\nimport hudson.security.*\n"
        "import jenkins.model.JenkinsLocationConfiguration\n"
        "def jenkins = Jenkins.getInstanceOrNull()\n"
        "if (jenkins != null) {\n"
        "  jenkins.setAuthorizationStrategy(new AuthorizationStrategy.Unsecured())\n"
        "  jenkins.setSecurityRealm(new HudsonPrivateSecurityRealm(false))\n"
        "  jenkins.save()\n"
        "  def loc = JenkinsLocationConfiguration.get()\n"
        "  loc.setUrl('http://127.0.0.1:8080/')\n"
        "  loc.setAdminAddress('local@io-test-agent')\n"
        "  loc.save()\n"
        "  println '[IO测试] 本机安全策略与 URL 已初始化'\n}\n",
        encoding="utf-8")
    ok, d = probe_jenkins_up()
    emit("Jenkins", ok, d)
    if not ok:
        start_jenkins()
    ok, d = probe_jenkins_up()
    emit("Jenkins", ok, d)
    if not ok:
        raise RuntimeError("Jenkins 未能启动")


def post_first_account() -> None:
    """调 Jenkins 自带的「首个管理员」接口建号（等价于点那个表单）。"""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    with opener.open(JENKINS_URL + "/crumbIssuer/api/json", timeout=15) as resp:
        crumb = json.loads(resp.read().decode("utf-8", "replace"))
    payload = urllib.parse.urlencode({
        "username": ADMIN_USER,
        "password1": ADMIN_PASSWORD,
        "password2": ADMIN_PASSWORD,
        "fullname": ADMIN_FULLNAME,
        "email": ADMIN_EMAIL if ADMIN_EMAIL_NEEDED else "",
        "Submit": "",
    }).encode()
    req = urllib.request.Request(
        JENKINS_URL + "/securityRealm/createFirstAccount",
        data=payload,
        headers={
            "Jenkins-Crumb": crumb.get("crumb", ""),
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    with opener.open(req, timeout=30) as resp:
        body = resp.read().decode("utf-8", "replace")
    # 校验失败时 Jenkins 会 200 回渲染同一张表单，错误信息在 class="error ..." 里
    err = re.search(r'class="error[^"]*">\s*([^<]+)', body)
    if err:
        raise RuntimeError(err.group(1).strip())


def ensure_admin() -> None:
    """确保存在一个真人账号，否则首页永远停在「创建第一个管理员」向导。"""
    header("Jenkins 管理员账号")
    ok, d = probe_admin()
    emit("admin", ok, d)
    if ok:
        return
    up, _ = probe_jenkins_up()
    if not up:
        raise RuntimeError("Jenkins 未运行，无法创建管理员账号（请先完成上一步）")
    try:
        post_first_account()
    except Exception as exc:  # noqa: BLE001 - 统一转成可操作提示
        raise RuntimeError(
            f"创建管理员失败：{type(exc).__name__}: {exc}\n"
            f"  可手动打开 {JENKINS_URL}/ 完成向导"
        ) from exc
    ok, d = probe_admin()
    emit("admin", ok, d)
    if not ok:
        raise RuntimeError(f"提交成功但账号未生效，请手动打开 {JENKINS_URL}/ 完成向导")
    say(f"  → 账号 {ADMIN_USER} / 密码 {ADMIN_PASSWORD}")
    say("  → 该账号用于占掉「首个管理员」，让首页不再跳向导；"
        "本机只监听 127.0.0.1 且授权策略为 Unsecured。")
    say(f"  → 想换成自己的：登录后访问 {JENKINS_URL}/user/{ADMIN_USER}/configure ，"
        "或用 PCA_JENKINS_ADMIN_USER / PCA_JENKINS_ADMIN_PASSWORD 重装")



def ensure_cli() -> None:
    header("Jenkins CLI")
    ok, d = probe_cli()
    emit("jenkins-cli.jar", ok, d)
    if ok:
        return
    if not JPROTO.exists():
        JPROTO.mkdir(parents=True, exist_ok=True)
    tmp = JPROTO / "jenkins-cli.jar.part"
    urllib.request.urlretrieve(JENKINS_URL + "/jnlpJars/jenkins-cli.jar", str(tmp))
    tmp.replace(JCLI)
    emit("jenkins-cli.jar", True, "已下载")


def cli(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    jv = str(JAVA) if JAVA.is_file() else shutil.which("java")
    return run([jv, "-jar", str(JCLI), "-s", JENKINS_URL, "-webSocket", *args],
               capture=True, timeout=timeout)


def ensure_plugins() -> None:
    header("插件（workflow-aggregator / git / junit / timestamper）")
    ok, d = probe_plugins()
    emit("plugins", ok, d)
    if ok:
        return
    cp = cli("install-plugin", *PLUGINS, "-deploy", timeout=600)
    say((cp.stdout or "")[-1200:])
    say("  → 重启 Jenkins 使插件生效 ...")
    JHOME.mkdir(parents=True, exist_ok=True)
    (JHOME / "restart_required").write_text("", encoding="utf-8")
    cli("safe-restart", timeout=60)
    # 等下线再等上线
    for _ in range(30):
        up, _ = probe_jenkins_up()
        if not up:
            break
        time.sleep(2)
    for _ in range(90):
        up, _ = probe_jenkins_up()
        if up:
            break
        time.sleep(2)
    ok, d = probe_plugins()
    emit("plugins", ok, d)
    if not ok:
        raise RuntimeError(f"插件安装后仍不完整：{d}")


def current_branch() -> str:
    """仓库当前分支名。Jenkins 的 BranchSpec 必须与之一致，否则 fetch 必然 128。"""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(PROJECT), capture_output=True, text=True, timeout=10,
        )
        name = (out.stdout or "").strip()
        if out.returncode == 0 and name and name != "HEAD":
            return name
    except (OSError, subprocess.SubprocessError):
        pass
    return "main"


def render_job_config() -> str:
    # 与现有 config.xml 等价，仓库路径替换为当前项目绝对路径（正斜杠）
    repo = str(PROJECT).replace("\\", "/")
    branch = current_branch()
    return f'''<?xml version='1.1' encoding='UTF-8'?>
<flow-definition plugin="workflow-job">
  <description>IO测试 Agent - 本机链路验证流水线（脚本来自 git 仓库）</description>
  <displayName>IO测试-契约流水线</displayName>
  <keepDependencies>false</keepDependencies>
  <properties>
    <org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty>
      <triggers>
        <hudson.triggers.SCMTrigger><spec>H/5 * * * *</spec></hudson.triggers.SCMTrigger>
      </triggers>
    </org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty>
    <hudson.model.ParametersDefinitionProperty>
      <parameterDefinitions>
        <hudson.model.StringParameterDefinition>
          <name>NETLIST</name><description>网表文件（相对 src/pin-contract-agent）</description>
          <defaultValue>data/samples/esp8266_fixed_netlist.json</defaultValue><trim>false</trim>
        </hudson.model.StringParameterDefinition>
        <hudson.model.StringParameterDefinition>
          <name>SIGNER</name><description>网表签核人，禁止留空</description>
          <defaultValue>web-user</defaultValue><trim>false</trim>
        </hudson.model.StringParameterDefinition>
        <hudson.model.StringParameterDefinition>
          <name>BOARD</name><description>板子标识</description>
          <defaultValue>REV_A</defaultValue><trim>false</trim>
        </hudson.model.StringParameterDefinition>
        <hudson.model.BooleanParameterDefinition>
          <name>USE_MOCK_HAL</name><description>主机模拟 HAL（非板级实测）</description>
          <defaultValue>true</defaultValue>
        </hudson.model.BooleanParameterDefinition>
        <hudson.model.BooleanParameterDefinition>
          <name>RUN_AI_EXTRAS</name><description>AI 扩展（需先填 config/model_api.json 的 key）</description>
          <defaultValue>false</defaultValue>
        </hudson.model.BooleanParameterDefinition>
      </parameterDefinitions>
    </hudson.model.ParametersDefinitionProperty>
    <jenkins.model.BuildDiscarderProperty>
      <strategy class="hudson.tasks.LogRotator">
        <daysToKeep>-1</daysToKeep><numToKeep>30</numToKeep>
        <artifactDaysToKeep>-1</artifactDaysToKeep><artifactNumToKeep>-1</artifactNumToKeep>
      </strategy>
    </jenkins.model.BuildDiscarderProperty>
  </properties>
  <definition class="org.jenkinsci.plugins.workflow.cps.CpsScmFlowDefinition" plugin="workflow-cps">
    <scm class="hudson.plugins.git.GitSCM" plugin="git">
      <configVersion>2</configVersion>
      <userRemoteConfigs>
        <hudson.plugins.git.UserRemoteConfig><url>{repo}</url></hudson.plugins.git.UserRemoteConfig>
      </userRemoteConfigs>
      <branches><hudson.plugins.git.BranchSpec><name>*/{branch}</name></hudson.plugins.git.BranchSpec></branches>
      <doGenerateSubmoduleConfigurations>false</doGenerateSubmoduleConfigurations>
      <submoduleCfg class="list"/><extensions/>
    </scm>
    <scriptPath>src/pin-contract-agent/jenkins/Jenkinsfile.local</scriptPath>
    <lightweight>true</lightweight>
  </definition>
  <triggers/>
  <quietPeriod>5</quietPeriod>
  <disabled>false</disabled>
</flow-definition>
'''


def ensure_job() -> None:
    header("Jenkins Job（自动触发 + 脚本路径）")
    ok, d = probe_job()
    emit("job", ok, d)
    cfg = JHOME / "jobs" / JOB / "config.xml"
    repo = str(PROJECT).replace("\\", "/")
    if cfg.is_file():
        # 幂等：仅当仓库路径与当前项目不一致时，原样替换 URL，
        # 不重建 config.xml —— 保留用户改过的签核人/参数与构建历史。
        original = cfg.read_text(encoding="utf-8", errors="replace")
        branch = current_branch()
        stale_branch = re.search(r"<name>\*/([^<]+)</name>", original)
        need_branch = bool(stale_branch) and stale_branch.group(1) != branch
        if f"<url>{repo}</url>" in original and not need_branch:
            say("  → 已存在且仓库路径/分支一致，保持不变")
            return
        patched = original
        if f"<url>{repo}</url>" not in patched:
            patched = re.sub(r"(<url>).*?(</url>)",
                             lambda m: m.group(1) + repo + m.group(2), patched, count=1)
        if need_branch:
            patched = re.sub(r"<name>\*/[^<]+</name>",
                             f"<name>*/{branch}</name>", patched, count=1)
            say(f"  → 分支规格 {stale_branch.group(1)} 已失效，改为 {branch}")
        cfg.write_text(patched, encoding="utf-8")
        say(f"  → 已校正配置（保留其余设置）")
        try:
            cli("reload-configuration", timeout=60)
        except Exception:
            pass
        return
    # 全新安装：写入标准配置
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(render_job_config(), encoding="utf-8")
    try:
        cli("reload-configuration", timeout=60)
    except Exception:
        pass
    ok, d = probe_job()
    emit("job", ok, d)


def check_all() -> int:
    say("=== 一键部署检测（--check 只报告，不修改任何东西）===")
    say(f"项目目录: {PROJECT}")
    say(f"Jenkins 根: {JPROTO}（可用 PCA_JENKINS_HOME 覆盖）\n")
    checks = [
        ("pyserial", *probe_pyserial()),
        ("autoF", *probe_autof()),
        ("Java21", *probe_java()),
        ("jenkins.war", *probe_war()),
        ("jenkins-cli", *probe_cli()),
        ("Jenkins", *probe_jenkins_up()),
        ("admin", *probe_admin()),
        ("plugins", *probe_plugins()),
        ("job", *probe_job()),
    ]
    for name, ok, d in checks:
        emit(name, ok, d)
    return 0 if all(c[1] for c in checks) else 1


def main() -> int:
    args = set(sys.argv[1:])
    if "--check" in args:
        return check_all()
    say("=" * 60)
    say("  IO 测试 Agent —— 新电脑全包一键部署")
    say("=" * 60)
    say(f"项目目录: {PROJECT}")
    say(f"Jenkins 根: {JPROTO}（设置 PCA_JENKINS_HOME 可改）")
    say("依赖网络下载 JDK21(~205MB) 与 jenkins.war(~54MB)，请耐心。\n")
    ensure_pyserial()
    ensure_autof()
    ensure_java()
    ensure_war()
    ensure_jenkins()
    ensure_admin()
    ensure_cli()
    ensure_plugins()
    ensure_job()
    say("\n" + "=" * 60)
    say("  部署完成！")
    say("  · GUI：新开 cmd 输入 autoF → http://127.0.0.1:8765")
    users = human_users()
    if users:
        say(f"  · Jenkins：{JENKINS_URL}/ （已有账号 {', '.join(users)}，本次未改动）")
    else:
        say(f"  · Jenkins：{JENKINS_URL}/ （账号 {ADMIN_USER} / {ADMIN_PASSWORD}）")
    say(f"  · 流水线：{JENKINS_URL}/job/{JOB}/")
    say("  · 脚本：src/pin-contract-agent/jenkins/Jenkinsfile.local")
    say("=" * 60)
    return 0


if __name__ == "__main__":
    import os, time  # noqa: E402
    PROJECT = Path(__file__).resolve().parent.parent
    raise SystemExit(main())
