# 引脚契约与固件一致性 Agent（Pin Contract Agent）

`#嘉立创EDA AI生态热身赛`　`v0.6.0`

从嘉立创 EDA 工程出发，把**原理图 → 固件**之间那道每个人都在手工跨越的缝，
变成一条可验证、可复现、可进 CI 的自动链路。

> 一句话：**让板子自己证明它和设计一致，而不是让 AI 写的文档证明 AI 写的代码。**

---

## 1. 它解决什么问题

AI 画板已经能出图，但有件事它一直做不好，而且**PCB 的 DRC 永远查不出来**：

| 典型错误 | DRC | 打板后才发现 | 本项目 |
|---|---|---|---|
| 5V 器件输出接到 3.3V 引脚 | ✅ 通过 | 芯片烧了 / 整板不稳 | **打板前拦截** |
| SWD 脚 (PA13/PA14) 被当普通 IO | ✅ 通过 | **板子焊完烧不进去** | **打板前拦截** |
| I²C 总线漏了上拉电阻 | ✅ 通过 | 通信偶发失败，查几天 | **打板前拦截** |
| 引脚复用功能根本不支持 | ✅ 通过 | 该外设永远用不了 | **打板前拦截** |
| 固件引脚号与原理图不一致 | — | 调试时逐脚飞线核对 | **CI 自动比对** |

这些错误的共同点：**几何上完全合法，电气上是错的。**
本项目补的就是这一层。

---

## 2. 核心设计原则（也是与同类作品的差别）

**AI 不定义真值。**

这是整个项目最重要的一条，写在代码里，也写进每条告警的证据字段：

```
期望值 = 冻结网表 + 人工签核 + 器件知识库     ← 不含 AI 输出
观测值 = 板子实测（固件自报）                  ← 不含 AI 输出
比对   = 确定性脚本                            ← AI 只负责解释 diff
```

为什么必须这样：如果 AI 写文档、再让 AI 照着文档写测试，
**文档里的错误会被测试完整继承，最后全绿但板子是错的**。
那是自证循环，不是验证。

同理，本项目生成的那份文档叫 **引脚契约（Pin Contract）/ 板级接口规格书**，
**不叫 datasheet** —— datasheet 是原厂对器件的规定，是输入，不是我们编出来的产物。

---

## 3. 完整链路

```
.eprj3 / netlist.json
        │
        ▼
  ①  冻结网表 freeze      完整性自检 + 人工签核 + 哈希固化
        │
        ▼
  ②  静态校验 check       R1 电平域 / R2 复用冲突 / R3 上拉与悬空
        │                （不通电、不打板，秒级发现设计错误）
        ▼
  ③  生成契约 contract    引脚契约 .json / .md / .csv
        │
        ▼
  ④  生成固件 firmware    表驱动自检固件 + 期望结果表
        │
        ▼
  ⑤  Jenkins             编译 → 烧录 → 串口采集 → 逐脚比对 → 红/绿
        │
        ▼
      io_test_report.md + junit.xml
```

---

## 4. 快速开始

### 4.1 环境

```bash
python --version     # 3.9+，零第三方依赖
gcc --version        # 可选，仅用于验证生成固件能编译
```

安装（本项目不需要 pip 安装任何包，直接跑）：

```bash
cd pin-contract-agent
python -m pincontract.cli --version
```

### 4.2 一条命令跑完前四步

```bash
python -m pincontract.cli all \
  --input data/samples/sample_board_netlist.json \
  --sign 你的名字
```

v0.2 起，`--input` 也可以直接给真实的 `.eprj3` 文件夹工程索引：
工程目录里需要有一份嘉立创 EDA 导出的 `.enet` 网表。
图页 `.esch2` 不落盘引脚-网络表，缺少 `.enet` 时会显式报错，不会返回空网表。

### 4.3 联网 CI 里跑比对

```bash
# 采集日志（无实物时可用 mock HAL 验证链路）
gcc -std=c99 -I firmware/generated -I firmware/mock \
    firmware/generated/board_pins.c firmware/generated/main_selftest.c \
    firmware/mock/hal_mock.c -o build/selftest
./build/selftest > reports/serial.log

# 逐脚比对
python -m pincontract.cli compare --log reports/serial.log --board REV_A
```

退出码：`0` 全部一致，`1` 存在不一致，`2` 使用错误。Jenkins 可直接用。

### 4.4 手上只有一块 ESP8266

不需要 STM32、不需要额外下载器。静态层（冻结/校验/契约）纯 Python 就能跑；
真机层用 ESP8266 自带 USB 串口输出 JSON 日志即可比对。
完整步骤见 [`docs/ESP8266_实操指南.md`](../docs/ESP8266_实操指南.md)，摘要：

```bash
# 修复版：应 0 ERROR / 覆盖率 100%
python -m pincontract.cli freeze \
  --input data/samples/esp8266_fixed_netlist.json \
  --sign 你的名字 --build build_esp8266 --out build_esp8266/frozen.json
python -m pincontract.cli check --frozen build_esp8266/frozen.json \
  --build build_esp8266 --min-coverage 0.9

# 缺陷版：应命中 2 条 ERROR（5V 误接 + 启动脚 GPIO15 被占）
# 换 esp8266_defect_netlist.json 和另一个 --build 目录再跑一遍
```

> 真机适配层 `firmware/esp8266/` 尚未在实板验证，首次使用前必须人工核对引脚映射。

### 4.5 本地网页 GUI 与模型 API

```bash
python webgui/server.py
# 浏览器打开 http://127.0.0.1:8765
```

网页里可以选样例、签核、一键跑完整流水线、查看告警与覆盖率、粘贴串口日志比对、
配置多个模型 API（auto 自动跳转 / single 单选）并生成 LLM 决策建议。
配置写在 `config/model_api.json`，详见 [`docs/WebGUI与模型API配置说明.md`](../docs/WebGUI与模型API配置说明.md)。

**LLM 只做解释和编排，不碰真值**：不得改冻结网表、知识库、`expected.json` 或比对结论。
`pca advice` 唯一写出的文件是 `reports/agent_advice.md`。

---

## 4.5 开源 ESP-12F 工程（v0.5 新增）

`eda/esp12f-dev/PCA-ESP12F-DEV.eprj3` 是用嘉立创官方 `easyeda-eprj3-skill` 生成的
**MIT 许可** ESP-12F 最小系统原理图工程，可直接用专业版打开；它的网表由官方
`netlist.js` 导出，不是手写的假样例。另有立创开源平台的 GPL 3.0 社区工程可作对照。

工程链接、引脚真值冲突、完整命令见 [`docs/ESP12F_开源工程说明.md`](../docs/ESP12F_开源工程说明.md)。

---

## 5. 可运行测试案例

```bash
python tests/test_all.py
```

| 案例 | 验证什么 | 预期结果 |
|---|---|---|
| **T1** 缺陷板被捕获 | 校验器有效性 | 命中 7 条 ERROR，覆盖 R1/R2/R3 四类规则 |
| **T2** 修复版零告警 | 校验器可信度 | 0 ERROR，无假告警 |
| **T3** 比对识别不一致 | 闭环可靠性 | FAIL / MISSING / EXTRA 三种都能识别 |
| **T4** 端到端 | 不是纸面流程 | 生成固件→gcc 编译→运行→比对全部通过（无 gcc 时明确跳过） |
| **T5** `.eprj3` 文件夹 | 真工程入口 | 官方 `.enet` 抽取结果通过完整性自检，并从 MCU 表补出引脚名 |
| **T6** zip 内 `.enet` | 迁移数据兼容 | zip 容器内的官方网表可识别 |
| **T7** 缺网表失败 | 无静默失败 | 只有 `.esch2` 原理图时显式报错 |
| **T8** 覆盖率闸门 | 防假绿灯 | `--min-coverage 0.99` 时缺知识库的板子判 ERROR |
| **T9** ESP8266 修复版 | 跨 MCU 可移植 | 0 ERROR / 覆盖率 100% / 自检表 3 项 |
| **T10** ESP8266 缺陷版 | 跨 MCU 有效性 | 2 条 ERROR：TOUT 接 5V + GPIO15 启动脚被占 |
| **T11** 模型端点路由 | 自动跳转 | auto 遇 429 切下一个；single 不 fallback；密钥不回显 |
| **T12** LLM 边界 | 不碰真值 | 建议流程只写报告，不改 issues / frozen / expected |
| **T13** 真实 EDA 工程 | 不是手工拼的样例 | 从 `PCA-ESP12F-DEV.eprj3` 导出的 57 脚网表零 ERROR、覆盖 100% |
| **T14** 逐脚绝对额定 | DRC 抓不到的错 | 同一工程 ADC 误接 3.3V，命中 `R1.abs_max`（1.0V 额定） |
| **T15** 源码树 wiki | 给 AI 的上下文 | AST 抽出 17 模块的函数/类签名，AI 上下文非空、不写真值 |
| **T16** AI 引脚审查 | 需求1 | 读 `.eprj3`（回退导出网表），只写 draft、不改源网表 |
| **T17** AI 测试草稿 | 需求2 | 语法自检 + 真值写入守门 + 不覆盖真测试 |
| **T18** AI Jenkinsfile 草稿 | 需求4 | 草稿保留 freeze/check stage，不覆盖现有流水线 |

关键设计：**T1/T2、T9/T10、T13/T14 都是共用一套知识库、两块只差几处的板子。**
这证明了校验器既能抓错、又不会乱叫 —— 只证明前者是没用的。

### v0.6.0 新增的 AI 工作流（产物全是草稿，不碰真值）

```bash
# 1. 生成源码树 wiki（给 AI 的上下文）
python -m pincontract.cli wiki

# 2. AI 根据 .eprj3 检查引脚表 -> reports/ai_review/pin_review.draft.md
python -m pincontract.cli review --input ../eda/esp12f-dev/PCA-ESP12F-DEV.eprj3

# 3. AI 生成测试代码草稿 -> reports/ai_tests/test_generated_draft.py
python -m pincontract.cli gentest

# 4. AI 生成 Jenkinsfile 草稿 -> reports/ai_jenkins/Jenkinsfile.draft
python -m pincontract.cli jenkins-gen
```

三条硬边界（代码里写死，不靠自觉）：
- AI 产出只落 `reports/ai_*` 草稿，**不覆盖** `tests/test_all.py`、`jenkins/Jenkinsfile`、任何 `build/` 真值
- 测试草稿过 `ast.parse` 语法自检；含 `expected.json` 等真值文件写入的代码直接拒绝落盘
- Jenkinsfile 草稿必须保留 `freeze`/`check` stage，否则拒绝落盘

需求 5（变更自动触发）已写进 `jenkins/Jenkinsfile`：`pollSCM` + 按 `git diff` 路径条件执行。
需求 6（本地部署与内存）见 [`docs/Jenkins本地部署与内存评估.md`](../docs/Jenkins本地部署与内存评估.md)：
**8 GB 推荐 / 4 GB 最低 / 16 GB 宽裕；模型走云端 API 不吃本地内存；本机先装 JDK 17。**

---

## 6. 三条校验规则详解

### R1 电平域冲突

5V 器件输出高电平时，电流经 3.3V 引脚上侧的 ESD 二极管**灌入 VDD 轨**，
把整条 3.3V 电源抬到约 4.3V。后果不是"这个脚坏了"，而是
**挂在同一路电源上的所有器件一起遭殃**，表现为整板不稳定，极难定位。

规则：
```
网络电压 = 电源网络查表；信号网络取其上所有驱动源的 VDD 最大值
if 网络电压 > 引脚 abs_max           → ERROR（会烧）
elif 网络电压 > 引脚 VDD 域 且非5V容忍 → ERROR（需电平转换）
```

### R2 复用功能冲突

两类错误：
- **调试口/启动脚被占用**：`PA13/PA14` 是 SWD，被当普通 GPIO 用 →
  板子焊完**烧不进去也调不了**，只能飞线救。这条优先级最高，
  所以在代码里**先于**角色推断执行 —— 否则推断不出角色就漏掉了。
- **功能族不支持**：引脚被要求做 I²C，但它压根没有 I²C 功能。
  这是 AI 画板最高频的错误。

角色推断**不看网络名**（可能叫 `NET_12`），而是看网络上对端器件在其
知识库里的引脚角色。串阻会穿透到另一侧 —— 但**只穿透电阻**：
晶振两脚分别接 `OSC_IN`/`OSC_OUT`，穿透会把两个网络错误短接成一片。

### R3 上拉与悬空

I²C 是开漏，**没有上拉一定不通**。这类错误的现场表现是"有时能用"，
排查成本极高。

规则：
```
网络上有开漏/双向角色 → 必须存在一端接电源的电阻，否则 ERROR
知识库标为 NC 的脚却被接网络 → WARN（可能是知识库错了，也可能是多连了一根线）
```

---

## 7. 知识库是真值来源，且必须人工填写

三张表，全部在 `data/` 下，**AI 不得代笔**：

| 文件 | 内容 | 为什么不能 AI 生成 |
|---|---|---|
| `device_library.json` | 电源网络电压、封装脚数、每颗料的 VDD / abs_max / 引脚角色 / 5V 容忍 | 抄错一个数字，整条链路都在校验错误的前提 |
| `mcu_af_table.json` | MCU 每脚可用的复用功能、哪些是调试/启动脚 | 这是从数据手册逐脚抄录的苦活，也是本项目真正的壁垒 |

本项目在开发过程中就**因为知识库写错而产生了 20 多条假告警**
（把未登记的引脚当成 NC）。这恰好说明：知识库的小错误会放大成噪音，
所以「人工签核」这一环不能省。

---

## 8. 产物说明

| 产物 | 用途 |
|---|---|
| `build/frozen_netlist.json` | 冻结网表（含 sha256 + 签核人），后续所有环节的唯一真值输入 |
| `build/issues.md` / `.json` | 静态校验报告，每条带位置/依据/建议/知识库出处 |
| `build/pin_contract.{json,md,csv}` | 引脚契约，人可核对，也可给工厂 |
| `firmware/generated/board_pins.{h,c}` | 表驱动自检固件（数据 + 解释器） |
| `firmware/generated/pin_hal.h` | 平台适配层声明，**实现由人写** |
| `firmware/generated/expected.json` | 期望结果表 —— 即「目标验收表」 |
| `reports/io_test_report.md` | 实测 vs 契约的比对报告 |
| `reports/junit.xml` | Jenkins 直接展示红/绿 |

---

## 9. Jenkins 流水线

见 `jenkins/Jenkinsfile`。九个 stage，关键设计：

- **变更自动触发（需求5）**：`pollSCM('H/5 * * * *')` 定时轮询 + webhook 实时触发；
  变更检测 stage 用 `git diff --name-only` 判断改了网表/知识库/源码还是仅文档，按路径条件执行
- **静态校验失败就停**：设计有电气错误，不该浪费打板钱
- **比对 stage 的退出码就是全流水线结论**
- **AI 扩展 stage（需求4）**：末尾跑 wiki/review/gentest/jenkins-gen/advice，
  产物全是 `reports/ai_*` 草稿；失败只标 `unstable`，不推翻主校验结论
- 支持 `USE_MOCK_HAL`：无实物板子时验证链路（会明确标注"不代表板级实测"）

本地部署 + 内存评估见 [`docs/Jenkins本地部署与内存评估.md`](../docs/Jenkins本地部署与内存评估.md)。

---

## 10. 已知限制（如实列出）

| 限制 | 说明 | 后续计划 |
|---|---|---|
| `.eprj3` 文件夹工程 | v0.2 已支持：读取工程内官方 `.enet` 网表；zip 容器兼容保留 | BGA 字母球号需把中间格式扩展为字符串脚号 |
| 原理图 `.esch2` 不能直接推网表 | 图页引脚由符号模板运行时派生，盘上没有落盘的引脚-网络表 | 必须在 EDA 中导出 `.enet`；缺网表时显式报错 |
| 知识库需人工维护 | 覆盖 STM32F103C8T6、ESP8266EX + 6 类常见器件；ESP8266 条目为按手册抄录的候选初稿，需人工复核 | 用 `--min-coverage` 闸门暴露缺口，再人工补录 |
| ESP8266 真机适配层未实机验证 | `firmware/esp8266/` 在无硬件环境下编写 | 首次上板前按指南最后的人工确认清单核对 |
| 未做 SPICE 仿真 | 与官方 CLI 的限制一致 | 不在本版范围 |
| L3 双向回环未实现 | 需要外部治具 | 硬件到位后补 |
| 不做热/EMC 分析 | 超出范围 | — |

---

## 11. 实测等级定义

| 级别 | 手段 | 能证明什么 | 状态 |
|---|---|---|---|
| L0 | MCU 内部上下拉自回环 | 引脚复用生效、未被短路 | ✅ 已实现 |
| L1 | 输出翻转 + 外部负载 | 输出通路通 | ✅ 已实现 |
| L2 | 器件 ID 回读（I²C 扫地址） | **总线语义正确** | ✅ 已实现 |
| L3 | 外部治具双向回环 | 双向通路 | ⬜ 需治具 |

**L2 是分水岭**：I²C 扫到从机 ACK，同时证明了 SCL/SDA 两根线、
上拉、地址、器件在位全部正确。比"读到高电平"强一个量级。

---

## 12. 目录结构

```
pin-contract-agent/
├── pincontract/            核心库（零第三方依赖）
│   ├── model.py            引脚/网络/问题条目数据模型
│   ├── knowledge.py        知识库加载与查询
│   ├── extract.py          网表抽取 + 完整性自检
│   ├── rules.py            R1/R2/R3 三条校验规则
│   ├── contract.py         引脚契约生成
│   ├── firmware.py         表驱动固件生成
│   ├── compare.py          实测 vs 期望比对
│   ├── wiki.py             源码树 wiki 生成（给 AI 的上下文）
│   ├── aiwork.py           AI 三项工作流（审查/测试草稿/Jenkins草稿）
│   ├── apihub.py           多端点模型 API 路由
│   ├── advice.py           LLM 决策建议（不碰真值）
│   └── cli.py              命令行入口
├── jenkins/Jenkinsfile     变更自动触发 + AI 扩展 stage
├── wiki/                   生成的源码树 wiki（AI 上下文）
├── reports/ai_*/           AI 草稿产物（审查/测试/Jenkinsfile）
├── data/
│   ├── device_library.json 器件知识库（人工填）
│   ├── mcu_af_table.json   MCU 复用功能表（人工填）
│   └── samples/            示例板：缺陷版 + 修复版
├── firmware/
│   ├── generated/          生成产物
│   ├── mock/hal_mock.c     主机模拟 HAL（可选故障注入）
│   └── esp8266/            ESP8266 Arduino 适配层（人写，需实机核对）
├── jenkins/Jenkinsfile
├── agent/                  AI Agent 赛道技能说明与 manifest
├── scripts/                示例生成、烧录采集
├── webgui/                 本地网页 GUI（server.py + index.html）
├── config/model_api.json   模型 API 多端点配置
├── tests/test_all.py       20 个测试案例
└── docs/
    ├── ESP8266_实操指南.md  只有 ESP8266 时的完整操作步骤
    ├── WebGUI与模型API配置说明.md
    └── ...
```

---

## 13. 复现验证清单

评委可按此逐项核对：

- [ ] `python -m pincontract.cli --version` 能跑
- [ ] `python tests/test_all.py` → 20/20 通过（无 gcc 时 T4 明确标记跳过）
- [ ] 缺陷板命中 7 条 ERROR，且**包含** SWD 被占、I²C 缺上拉、电平域冲突
- [ ] 修复版 0 ERROR（说明不是靠"什么都报错"蒙对的）
- [ ] `.eprj3` 文件夹 + `.enet` 可冻结；缺网表时显式报错而非空表
- [ ] `check --min-coverage 0.99` 能把覆盖率不足判为 ERROR
- [ ] `firmware/generated/board_pins.c` 能被 gcc 编译通过
- [ ] 注入故障后比对结论为 FAIL，退出码 1
- [ ] 每条告警都带「知识库出处」字段，可追溯到具体表格行
- [ ] ESP8266 修复版 0 ERROR / 100% 覆盖，缺陷版命中 2 条 ERROR
- [ ] 真机报告与 mock 报告能明确区分（见 `docs/ESP8266_实操指南.md`）
- [ ] `python webgui/server.py` 能打开，六个样例均可一键跑通
- [ ] `eda/esp12f-dev/PCA-ESP12F-DEV.eprj3` 能在嘉立创EDA专业版打开
- [ ] 真实 EDA 工程网表 57/57 覆盖、0 ERROR；ADC 误接 3.3V 命中 `R1.abs_max`
- [ ] 模型 API auto 遇 429 自动跳转、single 不 fallback，密钥不回显
- [ ] `pca advice` 只写 `reports/agent_advice.md`，不改任何真值文件

---

## 14. 许可

MIT