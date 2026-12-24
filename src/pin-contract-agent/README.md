# Pin Contract Agent（源码与运行目录）

`#嘉立创EDA AI生态热身赛`　`v0.6.0`

本目录是 Pin Contract Agent 的源码与运行目录；核心校验链路零第三方依赖（Python 3.9+）。
项目总览、安装部署、评测证据与 AI 能力说明见仓库根 [`README.md`](../../README.md)，
完整操作手册与证据文档见仓库 `docs/`（入口见文末）。

## 三步上手

```bash
cd src/pin-contract-agent
python -m pincontract doctor                               # 环境/基线自检：缺什么、怎么补
python tests/test_all.py                                   # 期望：32/32 通过
python -m pincontract all --input data/samples/esp8266_fixed_netlist.json --sign 你的名字
```

无板时 mock 自测；有板时一条命令完成真机采集 + 比对：

```bash
python scripts/mock_selftest.py --input build_web/esp8266_fixed/firmware/board_pins.c
python -m pincontract capture --compare --board ESP8266_NODEMCU   # 多个串口加 --port COM5
```

## 命令速查

| 命令 | 作用 | 产物 |
|---|---|---|
| `python -m pincontract doctor` | 环境与基线自检（只读；`--json` 机读） | 终端 / JSON |
| `python -m pincontract freeze --input <网表> --sign <签核人>` | 冻结网表 + 完整性自检 | `build/frozen_netlist.json` |
| `python -m pincontract check [--min-coverage 0.9]` | R1 电平域 / R2 复用冲突 / R3 上拉悬空 | `build/issues.{json,md}` |
| `python -m pincontract contract` | 引脚契约（人签核后才允许） | `pin_contract.{json,md,csv}` |
| `python -m pincontract firmware [--frozen ...]` | 表驱动自检固件 + 期望表 | `firmware/generated/` |
| `python -m pincontract sketch --firmware <产物> --out <目录>` | 拼装 Arduino sketch（排除 `main_selftest.c`，默认不覆盖） | `sketch/`（含 `sketch.ino`） |
| `python -m pincontract capture --compare` | 自动选串口采集，可一键比对 | `reports/serial.log` + 报告 |
| `python -m pincontract compare --log <log>` | 确定性比对（期望来自冻结契约） | `reports/io_test_report.md`、`junit.xml` |
| `python -m pincontract all --input <网表> --sign <签核人>` | freeze→check→contract→firmware | 上述全部 |
| `python -m pincontract wiki / review / gentest / jenkins-gen / advice / autopilot` | AI 扩展，全部落草稿，不碰真值 | `wiki/`、`reports_web/ai/` |

退出码：`0` 通过 / `1` 有 ERROR 或实测不一致 / `2` 使用错误。

## 真值边界

```
期望值 = 冻结网表 + 人工签核 + 器件知识库     ← 不含 AI 输出
观测值 = 板子实测（固件自报）                  ← 不含 AI 输出
比对   = 确定性脚本                            ← AI 只解释 diff
```

AI 不得修改冻结网表、知识库、`expected.json`、`tests/test_all.py`、`jenkins/Jenkinsfile`。
知识库（`data/device_library.json`、`data/mcu_af_table.json`）是真值来源，必须人工填写。

## 目录

- `pincontract/` 核心模块（`doctor`、`cli`、`extract`、`rules`、`contract`、`firmware`、`sketch`、`compare`、`serial_capture` 及 AI 工作流）
- `webgui/` 本地网页 GUI（`python webgui/server.py` → <http://127.0.0.1:8765>）
- `data/` 器件知识库、MCU 复用表与示例网表（`samples/`）
- `firmware/` 生成的自检固件与 mock HAL；`jenkins/` 赛事版 Jenkinsfile
- `tests/test_all.py` 可运行回归（32 项，零硬件零外网）
- `agent/` AI Agent 赛道技能说明与 manifest；`scripts/` 生成、烧录、采集脚本

## 文档入口

- [使用教程](../../docs/使用教程.md)（安装、网页操作、CLI、真机、Jenkins、FAQ）
- [目标验收表](../../docs/目标验收表.md)、[功能验证报告](../../docs/功能验证报告.md)、[功能试用清单](../../docs/功能试用清单.md)
- [ESP8266 实操指南](../../docs/ESP8266_实操指南.md)、[ESP8266 真机实测记录](../../docs/ESP8266_真机实测记录.md)
- [WebGUI 与模型 API 配置说明](../../docs/WebGUI与模型API配置说明.md)、[Jenkins 本地部署实测记录](../../docs/Jenkins本地部署实测记录.md)
- [ESP-12F 开源工程说明](../../docs/ESP12F_开源工程说明.md)

## 许可

MIT
