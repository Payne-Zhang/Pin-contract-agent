# IO 测试 Agent 交付说明（v0.5.0）

对应赛题：嘉立创 EDA AI 生态热身赛 / AI Agent 赛道

## 这次交付了什么

一个能跑通全链路的 Agent：网表冻结 → 静态校验 → 生成引脚契约 → 生成自检固件 → 实测比对 → Jenkins 红/绿。
v0.5.0 新增**一个可直接用嘉立创EDA专业版打开的开源 ESP-12F 工程**，并把校验链路接到**从该工程导出的真实网表**上。

源码在 `pin-contract-agent-0.5.0-src.zip`。解压后运行 `python tests/test_all.py`，
可复现 **16/16 通过**（本机无 gcc，T4 明确标记跳过）。

## 核心设计：AI 不定义真值

期望值来自「冻结网表 + 人工签核 + 器件知识库」，观测值来自板子实测，
比对由确定性脚本完成。LLM 只做解释、排优先级和编排建议。

本轮遇到一次真实的来源冲突：安信可官方 ESP-12F 规格书与立创商城商品页给出的引脚编号
互相矛盾（GND 在第 15 脚还是第 9 脚等）。项目按官方手册入知识库，并标注 `_source` /
`_review`，保持「候选初稿、人工复核后签核」的状态。这件事本身就是这条硬约束的理由。

## 已验证的能力

| 项 | 结果 |
| --- | --- |
| 缺陷板捕获 | 7 条 ERROR，覆盖电平域冲突 / SWD 被占 / I²C 缺上拉 / 复用不支持 |
| 修复版误报 | 0 ERROR（证明不是靠乱报蒙对） |
| 生成固件 | gcc 编译通过，实跑输出 10 项 PASS |
| 故障注入 | 比对正确报 FAIL，退出码 1 |
| `.eprj3` 文件夹工程 | 官方 `.enet` 可抽取，缺网表时显式报错 |
| 覆盖率闸门 | `--min-coverage` 能拦住知识库缺口造成的假绿灯 |
| ESP8266 修复版 / 缺陷版 | 0 ERROR / 100% 覆盖；缺陷版 2 条 ERROR |
| 真实 EDA 工程 | `PCA-ESP12F-DEV.eprj3` 官方网表 57 脚，0 ERROR / 覆盖 100%（T13） |
| 逐脚绝对额定 | 同一工程 ADC 误接 3.3V 精确命中 `R1.abs_max`（1.0V）（T14） |
| 模型端点路由 | auto 遇 429 自动跳转、single 不 fallback、密钥不回显（T11） |
| LLM 边界 | `advice` 只写建议报告，不改 issues/frozen/expected（T12） |
| 本地网页 GUI | 六个样例均可一键跑通 |
| AI Agent 赛道交付 | `agent/SKILL.md` + `agent/manifest.json` |

## 开源工程

- 自带工程：`eda/esp12f-dev/PCA-ESP12F-DEV.eprj3`，MIT 许可，嘉立创官方 skill 生成，专业版可直接打开
- 社区对照工程：立创开源平台「ESP8266开发板」，GPL 3.0，
  https://pro.lceda.cn/editor#id=e3bdc8524d3c4f4a97ac6f89817d88dd
- 工程说明、真值冲突、完整命令：`docs/ESP12F_开源工程说明.md`

## 目录速览

```
pin-contract-agent-0.5.0-src.zip
├── pin-contract-agent/
│   ├── pincontract/     核心库（零第三方依赖）
│   ├── data/            器件知识库 + 示例板（STM32 / ESP8266 / ESP-12F）
│   ├── firmware/        自检固件 + 主机模拟 HAL + ESP8266 Arduino 适配层
│   ├── webgui/          本地网页 GUI
│   ├── config/          模型 API 多端点配置（example，不含密钥）
│   ├── jenkins/         Jenkinsfile
│   ├── agent/           AI Agent 赛道技能说明
│   ├── tests/           16 个测试案例
│   └── docs/            网表格式 / 验收表 / ESP8266 指南 / WebGUI 与 API 说明
├── eda/esp12f-dev/      MIT 开源 ESP-12F 原理图工程 + 设计声明 + 网表导出脚本
└── docs/                交付说明 / ESP8266 指南 / 开源工程说明 / API 配置说明
```

打包时不含 `tools/easyeda-eprj3-skill`（第三方工具，需自行从官方仓库获取）和下载的数据手册 PDF。

## 本轮新增（v0.5.0）

1. 用官方 `easyeda-eprj3-skill` 生成 MIT 许可的 ESP-12F 最小系统 `.eprj3` 工程（15 器件 / 57 脚 / 16 网络）
2. 从真实 `.eprj3` 用官方 `netlist.js` 导出网表，转成中间格式，形成 T13/T14
3. 知识库新增 ESP-12F 模块级条目（含 ADC 逐脚 1.0V 额定）与配套封装、排针、按键、LED
4. R1 支持 `pin_abs_max`；R2 只对复位/使能/启动/调试类受限脚告警，消除说明性文字造成的误报
5. 网页 GUI 新增两个真实工程样例；README / 验收表 / SKILL 同步更新

## 仍待真机或外部条件验证

- 真实板级烧录与逐脚串口实测（当前报告只能写「链路验证」）
- ESP8266 Arduino 适配层的引脚映射、ADC 系数、I²C 脚位人工核对
- ESP-12F 知识库条目的人工复核签核（官方手册已抄录，但尚未上板）
- PCB 布线与 Gerber（自带工程是原理图工程，不能打样）
- BGA 字母球号、L3 双向治具回环
