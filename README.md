# Pin Contract Agent — 从嘉立创 EDA 工程到真机验证的引脚契约闭环

`#嘉立创EDA AI生态热身赛`　`AI Agent 赛道`

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![tests](https://github.com/Payne-Zhang/Pin-contract-agent/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/Payne-Zhang/Pin-contract-agent/actions/workflows/tests.yml)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-blue.svg)](src/pin-contract-agent)
[![零硬件依赖可复现](https://img.shields.io/badge/reproducible-no%20hardware%20needed-lightgrey.svg)](docs/目标验收表.md)

> **一句话**：让板子自己证明它和设计一致，而不是让 AI 写的文档证明 AI 写的代码。

面向「原理图改了、固件没跟上」这个每个人都在手工跨越的缝：以嘉立创 EDA 专业版
`.eprj3` 工程导出的网表为起点，冻结引脚契约 → 静态校验 → 固件自检 → 串口真机比对 →
AI 审查/测试草稿/Jenkins 闭环。全程以**人工签核的冻结网表**为真值，AI 只做编排与草稿。

### 评委 3 分钟核验（零硬件，纯 Python 3.9+）

```bash
cd src/pin-contract-agent
python -m pincontract doctor                                # 环境/基线自检：缺什么、怎么补，一条一行
python tests/test_all.py                                   # 期望：32/32 通过

# 缺陷版：期望 ERROR 2（R1.abs_max TOUT 接 5V、R2.debug_pin GPIO15 启动脚被占），退出码 1
python -m pincontract all --input data/samples/esp8266_defect_netlist.json --sign judge

# 修复版：期望 0 ERROR、知识库 42/42，退出码 0
python -m pincontract all --input data/samples/esp8266_fixed_netlist.json --sign judge
```

（`all` = freeze → check → contract → firmware 一条命令；必须先签核才出契约，这是本项目的真值边界）

一差一好、数字可核对——**校验器既能抓错也不误报**，这是本项目全部结论的地基。
逐项证据（含真机、Jenkins、AI 五项的运行记录）见 [`docs/目标验收表.md`](docs/目标验收表.md)。

---

## 1. 解决的问题（DRC 查不出来的一类错）

| 典型错误 | 电气 DRC | 打板后 | 本项目 |
|---|---|---|---|
| 5V 器件输出接到 3.3V 引脚 | 通过 | 芯片烧、整板不稳 | 打板前拦截 |
| SWD 脚 PA13/PA14 被当普通 IO | 通过 | 焊完烧不进去 | 打板前拦截 |
| I²C 漏上拉电阻 | 通过 | 通信偶发失败 | 打板前拦截 |
| 固件引脚号与原理图不一致 | — | 逐脚飞线核对 | CI 自动比对 |

这些错误**几何上完全合法、电气上是错的**，正是几何 DRC 的盲区。

## 2. 核心设计原则：AI 不定义真值

```
期望值 = 冻结网表 + 人工签核 + 器件知识库     ← 不含 AI 输出
观测值 = 板子实测（固件自报）                  ← 不含 AI 输出
比对   = 确定性脚本                            ← AI 只解释 diff
```

若让 AI 写文档、再让 AI 照着文档写测试，文档里的错误会被测试完整继承——最后全绿但板子是错的。
这是**自证循环**，不是验证。所以本项目的产物叫**引脚契约 / 板级接口规格书**，不叫 datasheet
（datasheet 是原厂给的输入，不是我们编的）。

## 3. 完整链路

```
.eprj3 / netlist.json
  → ① freeze        完整性自检 + 人工签核 + 哈希固化
  → ② check         R1 电平域 / R2 复用冲突 / R3 上拉悬空
  → ③ contract      引脚契约 .json / .md / .csv
  → ④ firmware      表驱动自检固件 + 期望结果表
  → ⑤ compare       串口实测逐脚比对（MISSING 也算失败）
  → ⑥ AI 工作流     wiki / 引脚审查 / 测试草稿 / Jenkinsfile / 决策建议（全是草稿）
  → ⑦ 自愈闭环      门禁 + 实测通过后才提升常驻脚本，可一键回滚
```

---

## 4. 安装与运行（新电脑照做）

前置：**Python 3.9+**（安装时勾 "Add python.exe to PATH"）、**Git**。

### 方式 A：一键部署（含 Jenkins，约 250MB 下载）

克隆或解压后，**双击仓库根目录的 `install_all.bat`**，自动装 pyserial、注册 `autoF` 全局命令、
下载 JDK 21 + Jenkins 2.580.3、创建管理员账号、装插件并建 job。每步幂等，重复运行安全。
Jenkins 装完即可打开 <http://127.0.0.1:8080/>（默认 `admin` / `pca-jenkins`）。

之后每次要起 Jenkins，双击 `scripts/start_jenkins_local.bat`（Windows；已在运行则只打开页面，
不会起第二个实例）。它把 Jenkins 放进**独立控制台窗口**，关掉启动窗口不影响服务；Git Bash 下等价命令是
`bash scripts/start_jenkins_local.sh`。
体检模式：`install_all.bat --check`（只读，逐项 `[OK]/[MISS]`，共 9 项）。

改安装位置：设环境变量 `PCA_JENKINS_HOME`（默认 `D:/jenkins`）。

### 方式 B：只要 GUI（轻量，不下载 250MB）

双击仓库根目录的 `install_autoF.bat`，之后任意目录输入 `autoF`，浏览器打开 http://127.0.0.1:8765 。
或手动：

```bash
cd src/pin-contract-agent
python -m pip install pyserial        # 仅串口自动采集需要
python webgui/server.py               # 只监听 127.0.0.1，数据不出本机
```

> 核心校验链路零第三方依赖；**无外网也能跑第 1/2 节、CLI 全流程、回归测试**。
> 只有第 4 节 AI 功能需要至少一个模型端点可用。模型 Key 只存本地，
> `config/model_api.json` 已在 `.gitignore`，不会进仓库。

完整安装核对清单、离线边界、目录速查见 [`docs/使用教程.md`](docs/使用教程.md) 第 1 节。

---

## 5. 三个可运行测试案例（评委复现用）

```bash
cd src/pin-contract-agent
export PYTHONPATH="$PWD"     # Windows: set PYTHONPATH=%CD%
```

| # | 命令 | 预期结果 | 离线 |
|---|---|---|---|
| 1 | `python tests/test_all.py` | **32/32 通过**（本机无 gcc 时 T4 按设计跳过，其余 31 项实跑） | ✅ |
| 2 | `python scripts/mock_selftest.py --input build_web/esp8266_fixed/firmware/board_pins.c` | `PASS 3 / FAIL 0`；加 `--inject-fault` 应变 FAIL（证明不是假绿灯） | ✅ |
| 3 | 网页第 1 节选 `esp8266_fixed` 点「运行」，再第 2 节点「自动采集并比对」 | 修复版 0 ERROR / 知识库 42/42；串口（端口以页面枚举为准，本例 COM3）自动采集 7 行 → 3 观测 → **PASS 3/0/0/0** | ✅（有板时） |

<!-- 案例 2 的 build_web 目录是运行产物，评委可先用案例 1 或网页第 1 节生成；也可直接跑:
     python -m pincontract all --input data/samples/esp8266_fixed_netlist.json --sign judge -->

> 两种目录布局都自动识别：脚本在仓库根目录（推荐，克隆下来即是）或在 `io-test-agent` 的
> 上一层目录（旧打包方式）都能直接运行。

**有板子时，一条命令完成真机采集 + 比对**（需 `pip install pyserial`）：

```bash
cd src/pin-contract-agent
python -m pincontract capture --compare --board ESP8266_NODEMCU   # 自动选唯一 USB 串口，实时打印进度
# 期望：采集 7 行 → 3 观测 → PASS 3 / FAIL 0 / MISSING 0 / EXTRA 0，退出码 0
```

多个串口时加 `--port COM5`，或按桥接芯片消歧加 `--prefer CH340`；不加 `--compare` 则只采集并保存 `reports/serial.log`。
期望表里的用例**全部采到即提前结束**（通常 1–3 秒，不必等满 12 秒），采集过程每约 1 秒打印一次进度；有缺项时照旧读满时长，
缺项交给 `compare` 判 `MISSING`，不会被提前结束掩盖。
`python -m pincontract doctor` 可从仓库根或任意子目录直接运行（自动定位知识库），网页第 1 节也提供「环境自检」按钮。

**换网表后要重烧固件？一条命令拼好 Arduino sketch**（自动排除带 `main()` 的 `main_selftest.c`，默认不覆盖非空目录）：

```bash
cd src/pin-contract-agent
python -m pincontract sketch --firmware ../../build_esp_fixed/firmware --out ../../sketch --force
```

串口选择规则：只有恰好一个 USB 串口（CH340 / CP210x / FTDI / PL2303 等桥接芯片优先）才自动选口；
多个 USB 串口时按优先级列出候选并要求 `--port`（知道桥接芯片可用 `--prefer CH340` 自动消歧），主板 `COM1` 永不参与自动选择。

**故障注入是必要证据**：把样例换成 `esp8266_defect` 应命中 **ERROR 2**
（`U1.6/TOUT` 接 5V、`U1.13/GPIO15` 启动脚被占）。只证明能抓错不够，还要证明不乱叫。

完整逐项实测数据见 [`docs/使用教程.md`](docs/使用教程.md) 第 10 节。

## 6. AI Agent 能力（五项，产物全是草稿）

前提：网页第 3 节填好模型 API Key（默认折叠，点标题展开）。

| 功能 | 入口 | 产物 |
|---|---|---|
| 代码树 Wiki + **3D 球状星图**（搜索高亮 / 依赖路径） | 第 4 节① | `wiki/code_tree.*`，星图零外部 CDN、离线可用 |
| AI 审查引脚表（`.eprj3`，只送功能器件，不送 R/C/L） | 第 4 节② | `reports_web/ai/review/pin_review.draft.md` |
| AI 生成测试代码（落盘前语法+真值守门，自动自测回修 3 轮） | 第 4 节③ | `reports_web/ai/tests/test_generated_draft.py`，自测 3/3 |
| AI 生成 Jenkinsfile（守门保留 freeze/check，不覆盖赛事版） | 第 4 节④ | `reports_web/ai/jenkins/Jenkinsfile.draft` |
| Agent 决策建议 | 第 4 节⑤ | `reports_web/agent_advice.md` |

进阶：第 5 节 **AI Jenkins 自愈闭环**（生成 → 门禁 → 实测 → 失败回喂重生成 → 通过后备份并提升
`Jenkinsfile.local` 常驻，一键回滚）+ **文件变动自动触发测试**。

**真值边界**：AI 常规产出只在 `reports_web/ai/` 与 `wiki/`，不改
`frozen/`、`expected.json`、`issues.json`、知识库、`tests/test_all.py`、`jenkins/Jenkinsfile`。
唯一受控例外是第 5 节闭环：只有通过门禁 + 实测的草稿才提升为 `Jenkinsfile.local`，且可回滚。

## 7. 模型接入与兼容性验证

AI Agent 赛道须接入模型。本项目支持 7 家 OpenAI 兼容端点，auto 模式遇 429/5xx/网络错误
自动切换，single 模式不 fallback。已实测两家厂商（同一作品版本、同一组测试样例）：

| 厂商 | 模型名 + 版本 | 测试样例 | 预期 / 实测结果 | 运行命令 | 延迟 |
|---|---|---|---|---|---|
| 硅基流动 SiliconFlow | `deepseek-ai/DeepSeek-V3` | 五项 AI 工作流（wiki/审查/测试草稿/Jenkinsfile/建议） | 审查抽取 57 脚；测试草稿自测 3/3；Jenkinsfile 保留 freeze/check | 网页第 3 节填 Key → 第 4 节点按钮；或 `python -m pincontract review --input ../eda/esp12f-dev/PCA-ESP12F-DEV.eprj3` | 689 ms |
| 智谱 AI | `glm-4-flash` | 端点连通 + 长文生成 | 状态「可用」，与 auto fallback 联动正常 | 网页第 3 节选 zhipu / glm-4-flash →「测试连通」 | 565 ms |

复现详见 [`docs/真实模型联调记录.md`](docs/真实模型联调记录.md)。可复现运行记录（含 Key 配置步骤）
见 `config/model_api.example.json`；真实密钥不入库。

## 8. 开源工程与证据

- `eda/esp12f-dev/PCA-ESP12F-DEV.eprj3`：MIT 许可的 ESP-12F 最小系统工程，嘉立创官方
  `easyeda-eprj3-skill` 生成，专业版可直接打开；网表由官方 `netlist.js` 导出，非手写假样例。
  见 [`docs/ESP12F_开源工程说明.md`](docs/ESP12F_开源工程说明.md)。
- **项目演示视频**：[`docs/demo-video/PinContractAgent-演示视频.mp4`](docs/demo-video/PinContractAgent-演示视频.mp4)
  （35 秒，真实 GUI 操作：修复版 → 缺陷版 ERROR 2 → COM3 自动采集 → 3D 星图搜索；
  章节时间点见 [`docs/demo-video/README.md`](docs/demo-video/README.md)）。
- 演示截图：`docs/screenshots/01`–`10`（含自动采集、闭环、文件监控、3D 星图）。
- 真机实测记录：[`docs/ESP8266_真机实测记录.md`](docs/ESP8266_真机实测记录.md)。
- Jenkins 实测记录：[`docs/Jenkins本地部署实测记录.md`](docs/Jenkins本地部署实测记录.md)。
- **目标验收表**：[`docs/目标验收表.md`](docs/目标验收表.md)（立项目标 → 已实现 → 可核验证据逐项对照）。
- **功能验证报告**：[`docs/功能验证报告.md`](docs/功能验证报告.md)（37 项逐项实测：命令、输出、退出码、耗时；含 6 个修复项与 1 项受限说明）。
- **逐项试用清单**：[`docs/功能试用清单.md`](docs/功能试用清单.md)（照表勾选即可复跑）。
- 完整使用手册：[`docs/使用教程.md`](docs/使用教程.md)（网页右上角「使用教程」实时渲染该文档）。
- **报名与提交材料**：[`submission/报名填写.md`](submission/报名填写.md)（可直接粘贴的表单文案）、
  [`submission/提交核查清单.md`](submission/提交核查清单.md)（对照官方要求的逐项证据）。

> 复现提示：`tools/easyeda-eprj3-skill` 是第三方工具，未随仓库分发；如需重新生成 `.eprj3`
> 请从嘉立创官方仓库获取。仓库内已包含导出的网表与样例，直接跑测试不受影响。

## 9. 开源许可与自动化

- **许可证：MIT**（见 [`LICENSE`](LICENSE)），可自由用于商业与非商业场景，仅需保留版权声明。
- **持续集成**：[`.github/workflows/tests.yml`](.github/workflows/tests.yml) 在每次 push 时
  以 Ubuntu + **Python 3.9 / 3.11 / 3.13** 矩阵跑完整回归（3.9 固定 `ubuntu-22.04`，因新版镜像已无 3.9 预编译包）；
  串口与模型调用均用注入的假实现替代，**不需要任何硬件**。
- **密钥边界**：真实 API Key 不入库；[`config/model_api.example.json`](src/pin-contract-agent/config/model_api.example.json)
  的 `api_key` 全为空串，可用 `env:变量名` 从环境变量读取。

---

`#嘉立创EDA AI生态热身赛`
