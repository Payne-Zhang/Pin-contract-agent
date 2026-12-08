# 网表中间格式（netlist.json）

本项目接受三种输入，推荐第三种。

## 嘉立创 EDA 官方网表（v0.2 新增）

`.eprj3` 文件夹工程里导出 `.enet` 后，可直接作为 `--input` 传入 `freeze`。
官方网表结构为：

```json
{
  "U1": {
    "props": {
      "Designator": "U1",
      "DeviceName": "STM32F103C8T6",
      "Value": "STM32F103C8T6",
      "Footprint": "LQFP48"
    },
    "pins": { "30": "USART1_TX", "34": "NC" }
  }
}
```

抽取器会：
- 从 `Designator` 取位号，从 `DeviceName`/`Value` 取型号，从 `Footprint` 取封装；
- 把 `NC` / 空串统一归一化为未连接；
- 若 `--af` 指向的 MCU 表登记了引脚号，自动补出 `PA9` 这类引脚名；
- 多部件位号 `U1.1` 归并到 `U1`；
- 引脚键无法映射为整数物理脚号时显式报错，不猜、不留空表。

只有 `.esch2` 原理图而没有 `.enet` 时会显式报错：图页引脚由符号模板运行时派生，
盘上没有落盘的引脚-网络表。

## 推荐路径

```
.eprj3  --(lceda-pro 导出 / 自写脚本)-->  netlist.json  -->  冻结
```

`.eprj3` 是 zip + JSON，内部结构随版本变化。直接把解析器绑死在某个版本上，
升级一次就全盘失效，而且**容易静默返回空网表** —— 那样整条流水线会变成绿灯生成器。
因此本项目把稳定的中间格式作为接口边界。

## 格式定义

```json
{
  "schema": "pincontract.netlist/1",
  "devices": [
    { "ref": "U1", "part": "STM32F103C8T6", "package": "LQFP48" }
  ],
  "pins": [
    {
      "ref": "U1",
      "package": "LQFP48",
      "number": 42,
      "name": "PB6",
      "net": "I2C1_SCL"
    }
  ]
}
```

### 字段说明

| 字段 | 必填 | 说明 |
|---|---|---|
| `devices[].ref` | ✅ | 位号，如 `U1` / `R5` |
| `devices[].part` | ✅ | **型号**，用于查知识库电气属性。缺失会导致该器件无法校验 |
| `devices[].package` | ✅ | 封装名，需在 `device_library.json:packages` 登记脚数 |
| `pins[].ref` | ✅ | 位号，需与 devices 对应 |
| `pins[].number` | ✅ | **物理脚号**（不是 GPIO 编号） |
| `pins[].name` | ✅ | 引脚名，如 `PA9`。MCU 靠它查复用功能表 |
| `pins[].net` | ✅ | 网络名；未连接填 `null` |

### 三条硬规则

1. **`number` 必须是物理脚号**，不是 GPIO 序号。
   `PA9` 在 LQFP48 上是第 30 脚，`number` 应为 `30`。
   混淆这两者是本项目最常见的接入错误。

2. **`net` 为 `null` 表示未连接**。
   字符串 `"NC"`、`""`、`"nc"` 也会被归一化为 `null`。

3. **引脚条数必须等于封装脚数**。
   自检会检查这一点 —— 少一条就说明解析漏了，冻结会被拒绝。

## 从 .eprj3 导出的可行做法

在装有嘉立创 EDA 专业版（4.1.70+）的机器上：

```bash
lceda-pro doctor                       # 先确认端点连通
lceda-pro open --project board.eprj3    # 打开工程
# 再用 lceda-pro 的导出/查询命令取网表，转成上述 JSON
```

或用后端 CLI 直接读取工程后逐器件导出引脚表。

> 本仓库的 `pincontract/extract.py:load_eprj3()` 提供了一个**实验性**的
> 结构探测适配器，能识别部分版本的 `.eprj3`。它失败时**显式抛错**
> 并列出待识别的 JSON 文件，不会静默返回空表。
> 生产使用请走上面的导出路径。

## 完整性自检清单

冻结前逐项验证（`extract.selfcheck()`），这就是「人签核」要看的证据：

- [ ] 每个器件引脚条数 == 封装脚数
- [ ] 脚号无重复
- [ ] 脚号连续（1..N 无缺口）
- [ ] 每个器件都有型号（`part` 非空）
- [ ] 存在 GND 网络
- [ ] 存在电源网络（VDD / 3V3 / 5V / VCC 任一）

人不需要逐个看 48 个脚，但必须确认这 6 条成立。
**看完全部 48 脚在实践中不会发生，看这 6 条证据才可执行。**