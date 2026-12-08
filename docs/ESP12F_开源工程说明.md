# ESP8266 开源工程与接入说明（v0.5.0）

这份文档回答三件事：**用哪个工程**、**怎么用嘉立创EDA专业版打开**、**怎么接进 pin-contract-agent 开发**。

---

## 1. 两个可选工程

### A. 本项目自带的 ESP-12F 最小开发板（推荐用于开发）

| 项目 | 内容 |
|---|---|
| 位置 | `eda/esp12f-dev/PCA-ESP12F-DEV.eprj3` |
| 许可 | MIT（见 `eda/esp12f-dev/LICENSE`） |
| 生成方式 | 嘉立创官方 `easyeda-eprj3-skill` v2.2.11 |
| 内容 | 15 个器件、57 个引脚、16 个网络；ESP-12F 主控 + 启动/复位电路 + USB 串口排针 + GPIO 扩展排针 + LED |
| 范围 | **仅原理图**（`--schematic-only`），不含 PCB 布线 |

这是本项目自己生成、自己签核的工程，网表完全可控，适合作为回归测试基座。

### B. 立创开源硬件平台的真实社区工程（适合对照/复刻）

| 项目 | 内容 |
|---|---|
| 名称 | ESP8266开发板（支持 ESP-07/12E/12F/12S） |
| 作者 | xzb1436056045 |
| 许可 | GPL 3.0 |
| 项目页 | https://oshwhub.com/xzb1436056045/esp8266-12e-12f-12s-kai-fa-ban |
| 专业版直接打开 | https://pro.lceda.cn/editor#id=e3bdc8524d3c4f4a97ac6f89817d88dd |
| 元数据接口 | https://oshwhub.com/api/project/e3bdc8524d3c4f4a97ac6f89817d88dd |

这个工程公开、免费、专业版原生（`origin: pro`），已有近万次浏览。打开后点「克隆工程」复制到自己账号，再在专业版里导出 `.enet` 网表，即可按本文第 4 节接入。

> 另一个候选是 Public Domain 许可的「桌面智能小狗狗」：https://oshwhub.com/eda_jdvfhmert/make-a-fine-dog. ，但它外设多、网表复杂，不适合做第一块验证板。

---

## 2. 用嘉立创EDA专业版打开

**在线版**：直接打开第 1 节 B 的 `pro.lceda.cn/editor#id=...` 链接，登录后即可编辑。

**桌面客户端打开 A 工程**：

1. 下载安装专业版（免费）：https://lceda.cn/page/download （v4.1.118+ 推荐）
2. 文件 → 打开工程 → 选择文件夹 `eda/esp12f-dev/PCA-ESP12F-DEV.eprj3`
   （`.eprj3` 是**文件夹**，不是单个文件；里面含 `PCA-ESP12F-DEV.eprj3` 索引和 `sch/Schematic1/*.esch2` 图页）
3. 打开后可见 `Schematic1` 原理图页

**导出网表**：在专业版里打开工程后，用「文件 → 导出 → 网表」导出 `.enet`；或用命令行：

```bash
cd tools/easyeda-eprj3-skill
node scripts/netlist.js --dir ../../eda/esp12f-dev/PCA-ESP12F-DEV.eprj3 --json
```

> 原理图上有些短引线末端是悬空的，这是**命名网络短引线**画法：同名标签在 EDA 中电气连通，
> 官方 lint 会给出 L010 视觉告警（构建时以 `--allow-lint` 放行）。ERC 是 0 error。

---

## 3. 引脚真值：一次真实的来源冲突

查 ESP-12F 引脚时，网上至少有两套互相矛盾的编号：

| 脚号 | 8 | 9 | 15 | 16 | 17 | 18 |
|---|---|---|---|---|---|---|
| 安信可官方规格书表 2（本项目采用） | VCC | CS0(Flash) | GND | GPIO15 | GPIO2 | GPIO0 |
| 立创商城商品页引脚图（另一种排序） | VCC | GND | IO15 | IO2 | IO0 | IO4 |

本项目以**安信可《ESP-12F 规格书》**（`docs/datasheets/ESP-12F-01.pdf`）表 2、表 3 为准：

- 1 RST / 2 ADC(0~1V) / 3 EN / 4 GPIO16 / 5 GPIO14 / 6 GPIO12 / 7 GPIO13 / 8 VCC
- 9 CS0 / 10 MISO / 11 IO9 / 12 IO10 / 13 MOSI / 14 SCLK（**这 6 脚接板载 Flash，必须 NC**）
- 15 GND / 16 GPIO15 / 17 GPIO2 / 18 GPIO0 / 19 GPIO4 / 20 GPIO5 / 21 RXD / 22 TXD

启动模式（官方表 3）：UART 下载 = GPIO15 低 / GPIO0 低 / GPIO2 高；Flash 启动 = GPIO15 低 / GPIO0 高 / GPIO2 高。

**这正是项目硬约束「AI 不定义真值」的现实理由**：两处来源冲突时，必须有人拍板写进知识库并签核，
不能让模型凭记忆挑一个。知识库条目已标注 `_source` 和 `_review`：ESP-12F 目前仍是**候选初稿，真机前需人工复核签核**。

---

## 4. 从真实工程接到校验链路

```bash
cd io-test-agent/eda/esp12f-dev

# 1) 由设计声明重建 .eprj3（可选；工程已在仓库里）
python3 generate_design.py
cd ../../tools/easyeda-eprj3-skill
node scripts/build.js \
  --design ../../eda/esp12f-dev/design.json \
  --dir ../../eda/esp12f-dev/PCA-ESP12F-DEV.eprj3 \
  --schematic-only --force --allow-lint

# 2) 从真实 .eprj3 导出官方网表 -> 中间格式（同时生成缺陷版）
cd ../../eda/esp12f-dev
python3 export_netlist.py

# 3) 冻结 + 校验
export PYTHONPATH="../../src/pin-contract-agent"
python3 -m pincontract.cli freeze \
  --input netlist.json \
  --lib ../../src/pin-contract-agent/data/device_library.json \
  --af ../../src/pin-contract-agent/data/mcu_af_table.json \
  --build build_good --out build_good/frozen.json --sign "你的名字"

python3 -m pincontract.cli check \
  --lib ../../src/pin-contract-agent/data/device_library.json \
  --af ../../src/pin-contract-agent/data/mcu_af_table.json \
  --frozen build_good/frozen.json --build build_good --min-coverage 0.95
```

预期：`57/57 (100%)` 覆盖，**ERROR 0 / WARN 0**。

缺陷版只改一处：`U1.2` 的 ADC（官方手册 0~1V）误接 `VDD_3V3`。把 `netlist.json` 换成
`netlist_defect.json`、另开 `--build build_defect`，应命中：

```
[ERROR] R1.abs_max  U1.2 (ADC)
  网络 VDD_3V3 (3.3V) 超过 ESP-12F 引脚 2 绝对最大额定 1.0V
```

这是 DRC 抓不到、但一上电就可能损坏 ADC 的错误类型。

网页 GUI 里也加了两个样例：`ESP-12F 真实 EDA 工程` 和 `ESP-12F 真实工程缺陷版`。

---

## 5. 本轮为此做的代码改动

| 文件 | 改动 |
|---|---|
| `data/device_library.json` | 新增 ESP-12F 模块级器件（含 `pin_abs_max.2 = 1.0`）、SW_PUSH、HDR4/HDR7、LED_0603 及对应封装 |
| `data/mcu_af_table.json` | 新增 ESP-12F 模块级复用表，脚号按官方手册 |
| `pincontract/knowledge.py` | `DeviceInfo` 支持逐脚 `pin_abs_max` |
| `pincontract/rules.py` | R1 用逐脚额定；R2 仅对复位/使能/启动/调试类受限脚告警，说明性文字不再误报 |
| `webgui/server.py` | 增加两个真实工程样例 |
| `tests/test_all.py` | 新增 T13/T14：真实工程零误报 + ADC 过压被抓 |

---

## 6. 边界与未验证项

- `.eprj3` 是**原理图工程**，没有 PCB 布线和 Gerber；不能拿去打样
- 原理图使用命名短引线，lint 有视觉告警；电气 ERC 为 0 error
- ESP-12F 知识库是按官方手册抄录的候选初稿，**未经真机复核签核**
- 未做真实板级烧录/串口实测；报告只能写「链路验证」，不能写「板级实测」
- 社区工程（B）的网表未在本仓库内保存；需要你克隆后自行导出，避免把别人的 GPL 工程内容混进 MIT 包
