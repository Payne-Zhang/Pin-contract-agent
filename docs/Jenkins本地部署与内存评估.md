# Jenkins 本地部署与内存评估

> 对应需求 4/5/6：AI 生成流水线、代码变动自动触发、本地部署正常运行需要多少内存。
> 结论先行：**跑通本项目这套链路，8 GB 内存够用，最低 4 GB 可跑，推荐 16 GB。**
> 关键点：模型 API 全部走云端免费端点，**本地不加载大模型，不需要显存，也不吃本地内存**。

---

## 1. 先说清楚：这 6 项功能里，谁真正吃内存

| 需求 | 组件 | 是否吃本地内存 | 量级 |
|---|---|---|---|
| 1 AI 检查引脚表 | Python 抽取 + 云端 API | 抽取吃一点，AI 推理在云端 | 抽取 < 80 MB |
| 2 AI 生成测试代码 | Python + 云端 API | 同上 + ast 解析 | < 80 MB |
| 3 代码树 wiki | Python AST 扫描 | 吃一点，扫完就释放 | < 100 MB |
| 4 AI 生成 Jenkinsfile | Python + 云端 API | 同上 | < 80 MB |
| 5 变更自动触发 | Jenkins 主进程（git diff） | 吃 Jenkins 堆 | 计入 JVM |
| 6 本地部署 | Jenkins JVM + 构建进程 | **主要内存开销** | 见下 |

**最容易误解的一点**：你薅的是免费云端 API（硅基流动/智谱/OpenRouter 等），
请求发出去、结果回来，模型在人家服务器上跑。
所以**不需要在本机部署 LLM，不需要显卡，不会多占几 GB 内存**。
本地只需要一个能发 HTTPS 请求的 Python 进程（标准库 `urllib`，几十 MB）。

---

## 2. 内存分账（自下而上算，含实测依据）

### 2.1 Jenkins 主进程（JVM）—— 大头

Jenkins 是 Java 程序，内存 = 堆（Heap）+ 元空间（Metaspace）+ 线程栈 + 直接内存。

| 场景 | JVM 堆 `-Xmx` | 元空间 | JVM 进程总占用（估） | 依据 |
|---|---|---|---|---|
| 最小可跑（试用/演示） | 768 MB | 192 MB | ~1.2 GB | 官方系统要求 2 GB RAM 起步 |
| **本项目推荐** | **1.5 GB** | **384 MB** | **~2.2 GB** | 单 Job、无大量插件、构建在主节点 |
| 插件多 / 并发 2~3 | 2 GB | 512 MB | ~3 GB | 小团队生产常见起点 `-Xms1g -Xmx2g` |
| 高并发 / 多 Agent | 4 GB+ | 1 GB | ~6 GB | 需分离 master/agent，非本项目场景 |

本项目 Jenkinsfile 里写的是 `JAVA_OPTS = '-Xms512m -Xmx1500m -XX:MaxMetaspaceSize=384m'`，
对应「推荐」档。堆不超过物理内存的 70%，给 OS 和构建进程留空间。

### 2.2 构建子进程（每个 stage 起一个，串行不叠加）

| 进程 | 峰值 RSS（估） | 说明 |
|---|---|---|
| `python -m pincontract.cli freeze/check/contract/firmware` | 40–80 MB | 纯 Python 标准库，无 numpy 之类大依赖 |
| `python -m pincontract.cli wiki`（AST 扫描） | 80–100 MB | 扫 16 个模块 + wiki 文本，扫完释放 |
| `python -m pincontract.cli review/gentest/jenkins-gen/advice` | 50–90 MB | 含一次 HTTPS 请求，云端推理不计本地 |
| `gcc` 编译自检固件 | 60–120 MB | 单文件小工程，峰值很短 |
| `git diff` 变更检测 | < 30 MB | 瞬时 |
| 网页 GUI `webgui/server.py`（若同时开） | 30–50 MB | 常驻，可与 Jenkins 并行 |

这些 stage 是**串行**的（Jenkinsfile 里 `disableConcurrentBuilds()`），
所以构建侧峰值通常 **不超过 150 MB**，不是全部相加。

### 2.3 操作系统与其他

| 项 | 占用 |
|---|---|
| Windows 10/11 系统本身 | 2–3 GB |
| 已开的应用（浏览器、IDE 等） | 视情况，1–3 GB |
| JDK（Jenkins 依赖，需先装） | Jenkins 装好后不需要额外的 IDE 级内存 |

---

## 3. 三档配置建议（直接给结论）

| 档位 | 总内存 | JDK 堆 | 能做什么 | 适合谁 |
|---|---|---|---|---|
| **最低可跑** | 4 GB | `-Xmx768m` | 跑通流水线、单构建、不常开浏览器 | 临时验证、比赛演示机 |
| **推荐** ✅ | **8 GB** | `-Xmx1500m` | 流畅跑全部 6 项功能，Jenkins + 网页 GUI + 浏览器同时开 | 你的 16 GB 机器绰绰有余 |
| **宽裕** | 16 GB+ | `-Xmx2g` | 多 Job、多插件、并发构建、留余量 | 长期开发机 |

**对你的具体情况**：本机 15.85 GB 物理内存、当前可用约 8.26 GB。
装好 JDK + Jenkins 后，按「推荐」档配置，**剩余内存完全够同时开网页 GUI 和浏览器**。
唯一缺的是 **Java/JDK**（`java: command not found`），Jenkins 必须先装它。

---

## 4. 本地部署步骤（Windows）

### 4.1 装 JDK

Jenkins 当前 LTS 需要 Java 17 或 21。二选一：
- **JDK 17（稳）**：Eclipse Temurin 17，装完确认 `java -version` 有输出。
- 或用 Jenkins 自带的 `jenkins.war` + 系统已装 JDK。

### 4.2 启动 Jenkins（两种方式）

**方式 A：war 包（最简单，适合本机验证）**
```bash
# 下载 jenkins.war 后
set JAVA_OPTS=-Xms512m -Xmx1500m -XX:MaxMetaspaceSize=384m
java %JAVA_OPTS% -jar jenkins.war --httpPort=8080
```
浏览器打开 `http://localhost:8080`，按提示解锁、装建议插件。

**方式 B：Windows 服务/MSI 安装包**
装完后改 Jenkins 安装目录下的 `jenkins.xml`（或环境变量 `JENKINS_JAVA_OPTIONS`）里的 `<arguments>`，
加入 `-Xms512m -Xmx1500m -XX:MaxMetaspaceSize=384m`，重启服务。

### 4.3 配置 Job

1. 新建 **Pipeline** 任务，Pipeline script from SCM，指向你的仓库。
2. Script Path 填 `jenkins/Jenkinsfile`（本文件已包含变更触发和 AI 扩展 stage）。
3. 全局工具配置里配好 Python 3（`python` 命令能跑）和 gcc。
4. 若在 Windows 上，Jenkinsfile 里的 `sh` 需改成 `bat`（或用 Git Bash 作为 shell）。
   本项目默认按 Git Bash / Linux shell 写。

### 4.4 变更自动触发（需求5）

Jenkinsfile 里已配 `triggers { pollSCM('H/5 * * * *') }`（每 5 分钟轮询）。
更推荐 **webhook 实时触发**，二选一：

- **GitHub/Gitee**：仓库 Settings → Webhooks，URL 填 `http://<你的机器>:8080/github-webhook/`，
  装 GitHub Integration 插件。
- **通用 webhook**：装 Generic Webhook Trigger 插件，用 token 鉴权（token 放 Jenkins 凭据，不写进文件）。
- **轮询**：不装任何插件，已有的 pollSCM 就够，只是有最多 5 分钟延迟。

变更检测 stage 会用 `git diff --name-only $GIT_PREVIOUS_COMMIT $GIT_COMMIT` 判断改了什么：
- 改了网表/知识库（`.enet`/`.eprj3`/`device_library`/`mcu_af_table`）→ 跑完整真值流水线
- 改了源码（`pincontract/`/`webgui/`/`tests/`）→ 跑完整流水线
- 只改文档 → 跳过重校验，省时间

---

## 5. 怎么实测你自己的内存占用

别只信估算，装好后用这几条看真实值：

```bash
# 看 Jenkins JVM 进程内存（任务管理器 → 详细信息 → java.exe，看"工作集"）
# 或命令行：
tasklist /FI "IMAGENAME eq java.exe" /FO TABLE

# 看某个 Python 构建进程的峰值（构建时另开一个终端）
# Windows 用 PowerShell：
Get-Process python | Select-Object Id, @{N='MB';E={[math]::Round($_.WorkingSet64/1MB,1)}}

# Jenkins 内置监控：Manage Jenkins → System Information → Memory
```

判断标准：
- JVM 堆长期 > 80% `-Xmx` 且频繁 GC → 调大 `-Xmx`（本机 16 GB 可给到 2g）
- 出现 `OutOfMemoryError` 或构建被 OS 杀掉 → 内存不足，先减并发
- 构建时系统可用内存 < 1 GB → 该加内存或减少同时开的应用

---

## 6. 省钱提醒（和你薅免费 API 直接相关）

1. **别把 `-Xmx` 设太大**。16 GB 机器给 Jenkins 2g 足够；设到 8g 只会浪费，
   且大堆会让 GC 停顿变长。
2. **网页 GUI 和 Jenkins 不必同时常开**。GUI 用于本地调试，Jenkins 用于自动触发，
   同时开也就多 50 MB，但没必要的话关掉网页服务。
3. **免费 API 有速率限制**（如 30 rpm），Jenkins 的 AI 扩展 stage 在流水线末尾、
   失败不阻断主校验（`unstable`），不会因 API 限流把整个构建搞挂。
4. **构建历史会涨磁盘**（不是内存）：`buildDiscarder(logRotator(numToKeepStr: '30'))`
   已限制保留 30 次，磁盘建议留 20 GB+。

---

## 7. 一句话总结

> **本机 16 GB 完全够用，8 GB 是推荐档，4 GB 是最低档。**
> 装 Jenkins 前先装 JDK 17；堆设 `-Xmx1500m`；模型走云端 API 不吃本地内存；
> 变更触发用 webhook（实时）或已有的 pollSCM（5 分钟轮询）。
> 真正占内存的只有 Jenkins JVM（~2 GB），Python 构建进程都是几十 MB 级、串行不叠加。
