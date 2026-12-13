# Jenkins 本地部署实测记录（路线 B）

日期：2026-12-09
目标：在本地 Windows 环境跑通「代码变更 → 自动触发 → 引脚契约校验 → 自检 → 比对」闭环。

## 一、环境与资源

| 项目 | 实际值 | 说明 |
|---|---|---|
| 操作系统 | Windows | Git Bash 作为流水线 shell |
| JDK | Temurin 21.0.13.1 LTS（便携版，D:/jenkins/jdk21） | Jenkins 2.580.3 要求 Java 21+，JDK 17 会拒绝启动 |
| Jenkins | 2.580.3 LTS war（D:/jenkins/jenkins.war） | 仅监听 127.0.0.1:8080 |
| JENKINS_HOME | D:/jenkins/home | C 盘空间紧张，主目录放 D 盘 |
| 堆参数 | `-Xms512m -Xmx1500m -XX:MaxMetaspaceSize=384m` | 推荐档；实测 Jenkins 进程约 640MB |
| Python | 3.13.14 | CLI 在 `src/pin-contract-agent/` 下运行 |
| C 编译器 | 无 gcc / MinGW | 已改用 Python 等价 mock HAL，不依赖 C 编译器 |
| 内存结论 | 最低 4GB / 推荐 8GB / 宽裕 16GB | 本机 16GB，余量充足；云 API 不占本地内存 |

## 二、安装与启动要点（踩坑记录）

1. **JDK 版本**：war 最新版要求 Java 21；JDK 17 启动时直接报 `older than the minimum required version (Java 21)`。
2. **下载源**：Adoptium 官方 API 走代理极慢（7 分钟 17MB），改用清华镜像 `mirrors.tuna.tsinghua.edu.cn/Adoptium/21/...` 约 1 分钟完成。
3. **choco 代理 bug**：系统同时存在 `HTTPS_PROXY` 与 `https_proxy`，PowerShell 字典大小写冲突导致 choco 安装失败。最终放弃 choco，采用便携版解压。
4. **setup wizard**：用 `-Djenkins.install.runSetupWizard=false` 跳过；另用 `init.groovy.d/00-security.groovy` 配置 UNSECURED + Jenkins URL（仅限本机监听）。
5. **CLI 403**：需在 init 脚本里调用 `JenkinsLocationConfiguration.get().setUrl(...)`，否则 CLI 握手被拒。CLI 用 `-webSocket` 模式。
6. **本地 Git checkout**：GitSCM 默认拒绝本地路径仓库，启动参数加 `-Dhudson.plugins.git.GitSCM.ALLOW_LOCAL_CHECKOUT=true`。
7. **插件**：war 默认无插件，CLI 安装 `workflow-aggregator git junit timestamper`（含依赖共 68 个 jpi）。
8. **gcc 替代**：`scripts/mock_selftest.py` 严格照搬 `firmware/mock/hal_mock.c` 的 pin_hash 与判定逻辑，读取生成器产出的 `board_pins.c` 探针表（不是 expected.json），避免自证循环；支持 `--inject-fault`。
9. **`JENKINS_HOME` 必须导进环境，不能只当变量算**：写 `start_jenkins_local.bat` 时先算出 `JHOME=D:\jenkins\home` 却没 `set "JENKINS_HOME=%JHOME%"`，`start java -jar` 那行根本没带上它，Jenkins 退回默认主目录
   `%USERPROFILE%\.jenkins` 起了个**全新的空实例** —— 端口照样监听、首页照样 200 照样 Dashboard，但 `jobs: []`、`/job/io-test-agent/` 404、账号也不在，
   最容易被误判成"数据丢了"。判据就一条：`curl http://127.0.0.1:8080/api/json?tree=jobs%5Bname%5D` 必须能看到 `io-test-agent`；
   `.sh` 版本靠 `JENKINS_HOME="$HOME_DIR" "$JAVA" ...` 行内前缀天然正确，`.bat` 得显式 `set`。副作用是留下一个空的 `C:\Users\<用户>\.jenkins`。
10. **启动器不能只靠 shell 会话**：Jenkins 若由某个 shell 后台任务拉起，该任务被结束（含 Windows `0x40010004` = 进程被外部终止）时
    java 会随进程树一起死。故提供 `scripts/start_jenkins_local.bat`，用 `start` 把 Jenkins 放进**独立控制台窗口**，
    启动器自身退出后服务仍在（实测启动器 13–19 秒完成并退出，之后 `curl /login` 仍 200）。
11. **`start` 可能静默失败，必须自证**：有一次性冷启动里 `start` 没报错却没真起 java，而等待循环随后撞上了
    别人已在跑的实例，于是打印"ready"—— 把不属于自己的服务当成自己启动的成功。现在 `start` 之后先循环 8 次
    `tasklist` 确认 `java.exe` 真的出现，没有就走到 `:nocons` 明确报错（并提示改用资源管理器双击），
    不再靠等待循环"猜"成功。冷启动、已运行两条分支均已复测通过。
12. **`returned status code 5` + stderr 全空 = 这个 java 进程废了，重启 Jenkins，别查仓库**：
    用 `start` 从后台/无控制台父进程拉起的实例，跑十来分钟后会开始无法创建子进程，所有 git 调用一律
    `returned status code 5`（`stdout:`/`stderr:` 后面都是空的）。症状分两种：pollSCM 轮询写
    `ERROR: polling failed ... status code 5`（`#14/#15` 曾正常，之后 09:57、10:02 连续失败），
    构建则在取 Jenkinsfile 阶段就 FAILURE —— `git init D:\jenkins\home\caches\git-<hash>` 返回 status 5（`#16`）。
    判据很干脆：**同一条 `git ls-remote` / `git init` 在 shell 里手跑正常，重启后实例里也正常**（`#17` SUCCESS）。
    所以遇到 status 5 先重启，别去查仓库权限、`.git` 锁、磁盘空间（都排查过，全正常：`caches` 可写、D 盘 104G 可用、无锁文件）。

## 三、构建结果

Job：`io-test-agent`（Pipeline script from SCM，脚本路径 `src/pin-contract-agent/jenkins/Jenkinsfile.local`）
参数：`NETLIST=esp8266_fixed_netlist.json`、`SIGNER=爽哥`、`BOARD=REV_A`、`USE_MOCK_HAL=true`、`RUN_AI_EXTRAS=false`

| 构建号 | 结果 | 说明 |
|---|---|---|
| #1 | FAILURE | 本地 Git checkout 被拒；post 段 `PKG` 变量解析失败 |
| #2 | SUCCESS（假绿灯） | 变更检测把 `null` 当 commit，所有核心 stage 被跳过 —— 已修复 |
| #3 | FAILURE | 新 workspace 缺 `reports/` 目录；junit 无报告误报配置错误 |
| #4 | **SUCCESS** | 全阶段跑通，结论 PASS |

构建 #4 控制台关键输出：

```
静态校验：esp8266_fixed_netlist.json (42 脚)
知识库覆盖：42/42 (100.0%)   ERROR 0 / WARN 0
引脚契约已生成：42 条
比对：期望 3 项，板子上报 3 项
PASS 3 / FAIL 0 / MISSING 0 / EXTRA 0   结论：PASS
```

产物：`D:/jenkins/home/jobs/io-test-agent/workspace/src/pin-contract-agent/reports/` 下有
`serial.log`、`io_test_report.md`、`junit.xml`、`diff.json`，均已在 Jenkins 归档。

后续构建：#6 / #9 / #11 / #14 均 **SUCCESS**。两笔失败都记在这儿，便于复现时对照：
`#8` 分支名写死 `*/master`（仓库已改 `main`）、`#13` 把 Job 的 SCM 地址改成 GitHub 远端后
`Error fetching remote repo 'origin'`（本机 Jenkins 进程没带代理参数，出网必须走代理）—— 所以 Job 保持指向**本地路径**仓库。

## 四、自动触发

Jenkinsfile 内 `triggers { pollSCM('H/5 * * * *') }` 已写入 Job 配置并生效：

```
<hudson.triggers.SCMTrigger><spec>H/5 * * * *</spec></hudson.triggers.SCMTrigger>
```

本地仓库 `io-test-agent/` 已初始化 git 并提交基线。修改 `pincontract/`、`webgui/`、`tests/`、`firmware/`、`jenkins/` 或网表/知识库文件后提交，5 分钟内自动触发构建；变更检测按路径决定是否跑真值流水线。

实测两次真实触发（都是 push 之后由定时轮询发现，不是手工点构建）：

| 构建 | 触发时间 | 耗时 | cause |
|---|---|---|---|
| #11 | 12-12 23:12:06 | 43s | Started by an SCM change |
| #14 | 12-13 09:42:08 | 27s | Started by an SCM change |

排查轮询有两个坑，都踩过：

1. **手动 `POST /job/io-test-agent/polling/` 会失败**，日志是 `git.exe ls-remote -h <本地路径> returned status code 5`，
   stdout/stderr 全空；同一命令在 shell 里手跑正常，同一时刻的**定时**轮询也正常（#11/#14 就是它触发的）。
   所以看到这段 status 5 别急着怀疑仓库或 git —— 用定时轮询的结果判断可达性。
2. **轮询日志不在网页上**（`/polling/` 只接受 POST）。直接读文件：
   `D:/jenkins/home/jobs/io-test-agent/scm-polling.log`，每次轮询覆盖写，含 `Last Built Revision` 与 ls-remote 结果。

> Job 的 SCM 地址保持 `C:/Users/.../io-test-agent`（本地路径）。改成 `https://github.com/...` 会让构建在
> `Error fetching remote repo 'origin'` 挂掉（#13 实测），因为 Jenkins 进程没带 `-Dhttps.proxyHost`。
> 要改成远端，得同时把代理参数加进启动命令。

## 五、真值边界（未改变）

- 冻结网表必须签核（SIGNER 非空），`check` 失败直接让流水线失败，不加 `|| true`。
- AI 扩展默认关闭；无 API key 时不会把构建标 unstable。
- mock 自检只验证「生成 → 采集 → 比对」链路，**不代表板级实测**。板级结论以 `docs/ESP8266_真机实测记录.md` 为准。

## 六、重启方式

Windows 双击（推荐，Jenkins 进独立控制台窗口，关掉启动窗口不影响服务）：

```bat
scripts\start_jenkins_local.bat
```

Git Bash：

```bash
bash scripts/start_jenkins_local.sh
```

两者都幂等：8080 已在监听时只打开页面、不起第二个实例。

浏览器打开 `http://127.0.0.1:8080`，进入 `io-test-agent` → Build with Parameters。

> **首个管理员**：`install_all.bat` / `bootstrap.py` 会建一个 `admin` 账号（默认口令 `pca-jenkins`，
> 可用 `PCA_JENKINS_ADMIN_USER` / `PCA_JENKINS_ADMIN_PASSWORD` 覆盖）。原因是 Jenkins 用户数为 0 时，
> 首页 `GET /` 会 302 到「Create First Admin User」向导，而 `/job/...` 这类深链接在 `Unsecured`
> 策略下仍能匿名访问 —— 表现为"job 页正常、首页却像要登录"。用 `bash scripts/start_jenkins_local.sh`
> 手工启动而不跑安装脚本时，需自己在浏览器里完成一次建号。
Jenkins 命令行（WebSocket 模式）：

```bash
JAVA="D:/jenkins/jdk21/bin/java.exe"; JAR="D:/jenkins/jenkins-cli.jar"; S="http://127.0.0.1:8080"
"$JAVA" -jar "$JAR" -s "$S" -webSocket build io-test-agent -f -v \
  -p NETLIST=data/samples/esp8266_fixed_netlist.json -p SIGNER=爽哥 \
  -p BOARD=REV_A -p USE_MOCK_HAL=true -p RUN_AI_EXTRAS=false
```
