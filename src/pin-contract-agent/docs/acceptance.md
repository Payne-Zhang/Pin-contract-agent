# 目标验收表

> 赛事要求「提供中文 README 和目标验收表」。此表即验收依据，
> 每项都可用一条命令复现，不接受"看起来对"。

## A. 功能验收

| 编号 | 验收项 | 判定标准 | 复现命令 | 状态 |
|---|---|---|---|---|
| A1 | 网表可冻结 | 生成 `frozen_netlist.json`，含 sha256 与签核人 | `python -m pincontract.cli freeze --input data/samples/sample_board_netlist.json --sign 爽哥` | ✅ |
| A2 | 完整性自检能抓漏脚 | 删掉任一引脚后，自检报错且不写文件 | `python tests/test_all.py`（T2b） | ✅ |
| A3 | 未签核拒绝生成契约 | 无 `--sign` 时 `contract` 返回码 2 | `python -m pincontract.cli contract` | ✅ |
| A4 | 抓到电平域冲突 | 缺陷板报 `R1.abs_max` @ U1.11 | `python -m pincontract.cli check` | ✅ |
| A5 | 抓到 SWD 被占 | 缺陷板报 `R2.debug_pin` @ U1.34 与 U1.37 | 同上 | ✅ |
| A6 | 抓到缺上拉 | 缺陷板报 `R3.missing_pullup` @ I2C1_SCL/SDA | 同上 | ✅ |
| A7 | 抓到复用不支持 | 缺陷板报 `R2.af_unsupported` @ U1.27/U1.28 | 同上 | ✅ |
| A8 | 正确设计零误报 | 修复版 0 ERROR 0 WARN | `python tests/test_all.py`（T2） | ✅ |
| A9 | 每条告警可追溯 | 告警含 `table_ref`，指向知识库具体字段 | 查看 `build/issues.md` | ✅ |
| A10 | 契约三格式输出 | `.json` / `.md` / `.csv` 均非空 | `python -m pincontract.cli contract` | ✅ |
| A11 | 生成固件可编译 | gcc 零错误 | `gcc -std=c99 -I firmware/generated -I firmware/mock firmware/generated/board_pins.c firmware/generated/main_selftest.c firmware/mock/hal_mock.c -o build/selftest` | ✅ |
| A12 | 生成固件可运行 | 输出 `{"event":"end",...}` | `./build/selftest` | ✅ |
| A13 | 比对识别不一致 | FAIL / MISSING / EXTRA 均能报 | `python tests/test_all.py`（T3） | ✅ |
| A14 | 串口噪声容忍 | 混入启动打印仍能正确解析 | 同上（T3b） | ✅ |
| A15 | 失败退出码正确 | 不一致时退出码 1 | `python -m pincontract.cli compare --log <fault.log>` | ✅ |
| A16 | JUnit 可被 Jenkins 消费 | `reports/junit.xml` 结构合法 | `cat reports/junit.xml` | ✅ |
| A17 | `.eprj3` 文件夹工程可抽取 | 官方 `.enet` 抽取后通过完整性自检 | `python tests/test_all.py`（T5） | ✅ |
| A18 | zip 内 `.enet` 可抽取 | 迁移数据 zip 内官方网表可识别 | 同上（T6） | ✅ |
| A19 | 缺网表不静默失败 | 只有 `.esch2` 时显式报 `ExtractError` | 同上（T7） | ✅ |
| A20 | 覆盖率闸门 | `--min-coverage 0.99` 时覆盖率不足判 ERROR | 同上（T8） | ✅ |
| A21 | ESP8266 修复版零误报 | 0 ERROR / 覆盖率 100% / 自检表 3 项 | 同上（T9） | ✅ |
| A22 | ESP8266 缺陷版被捕获 | 2 条 ERROR：`R1.abs_max` + `R2.debug_pin` | 同上（T10） | ✅ |
| A23 | 本地网页 GUI | 六样例一键跑通，串口日志比对返回全部一致 | `python webgui/server.py` | ✅ |
| A24 | 真实 EDA 工程零误报 | `PCA-ESP12F-DEV.eprj3` 官方网表 57 脚，0 ERROR / 覆盖 100% | `python tests/test_all.py`（T13） | ✅ |
| A25 | 逐脚绝对额定 | ADC 误接 3.3V 命中 `R1.abs_max`（1.0V） | 同上（T14） | ✅ |
| A26 | 专业版可打开 | `.eprj3` 由官方 skill 生成并通过官方 validate | `node scripts/validate.js --dir eda/esp12f-dev/PCA-ESP12F-DEV.eprj3` | ✅ |
| A27 | 模型路由与 LLM 边界 | auto 遇 429 跳转、single 不 fallback；advice 不改真值 | 同上（T11/T12） | ✅ |
| A28 | 源码树 wiki | AST 抽 17 模块签名，AI 上下文非空、不写真值 | 同上（T15） | ✅ |
| A29 | AI 引脚表审查 | 读 `.eprj3`（回退导出网表），只写 draft、不改源 | 同上（T16） | ✅ |
| A30 | AI 测试草稿守门 | 语法自检 + 真值写入拒绝 + 不覆盖真测试 | 同上（T17） | ✅ |
| A31 | AI Jenkinsfile 草稿 | 保留 freeze/check stage，不覆盖现有流水线 | 同上（T18） | ✅ |
| A32 | 变更自动触发 | `pollSCM` + 按 git diff 路径条件执行 | `jenkins/Jenkinsfile` | ✅ |
| A33 | 本地部署内存评估 | 8 GB 推荐 / 4 GB 最低 / 16 GB 宽裕；云端 API 不吃本地内存 | `docs/Jenkins本地部署与内存评估.md` | ✅ |

## B. 工程规范验收

| 编号 | 验收项 | 判定标准 | 状态 |
|---|---|---|---|
| B1 | 零第三方依赖 | `pincontract/` 仅用标准库 | ✅ |
| B2 | 无静默失败 | 抽取失败必抛 `ExtractError`，不返回空网表 | ✅ |
| B3 | 真值与 AI 隔离 | 期望值来自冻结网表+知识库，代码中无 AI 生成路径 | ✅ |
| B4 | 配置与代码分离 | 器件参数在 JSON，不在 Python 里硬编码 | ✅ |
| B5 | 表驱动，非代码生成 | 改板只改契约表，不改解释器逻辑 | ✅ |

## C. 待实物验证（如实标注）

| 编号 | 验收项 | 当前状态 | 说明 |
|---|---|---|---|
| C1 | 真板烧录后逐脚实测 | ⬜ 未验证 | 需实物板；ESP8266 路径见 `docs/ESP8266_实操指南.md`，适配层待上板核对 |
| C2 | L3 双向治具回环 | ⬜ 未实现 | 需外部治具（继电器/回环板） |
| C3 | `.eprj3` 真实工程解析 | ✅ 文件夹 + `.enet` 已验证 | 需工程内导出 `.enet`；BGA 字母球号待扩展 |
| C4 | 多 MCU 型号覆盖 | ⚠️ STM32F103 + ESP8266EX | ESP8266 条目为按手册抄录的候选初稿，需人工复核签核 |
| C5 | 模型 API 真机连通 | ⬜ 未验证 | 本机无 API 密钥；路由逻辑已用 mock 测通（T11），填 key 后可测 |

> `firmware/mock/hal_mock.c` 是主机模拟层，**明确不代表板级实测**。
> 它的作用是验证"固件生成器 + 比对链路"的正确性，而非冒充真实结果。
> 流水线中启用时会打印显式提示。

## D. 评审自查（对照赛事四维度）

| 维度 | 本项目的应对 |
|---|---|
| AI 评审 | 代码可读、注释说明"为什么"而非"做什么"、无魔法数字 |
| 社区影响力 | 缺陷板/修复版对照演示，30 秒讲清价值 |
| 大众评审 | "板子烧了/烧不进去/通信偶发失败"是所有人都懂的痛 |
| 专家评审 | 双源比对架构、知识库可追溯、如实列出限制 |