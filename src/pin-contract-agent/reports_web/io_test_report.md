# IO 测试报告（板子实测 vs 引脚契约）

- build_number：`-`
- git_commit：`-`
- board：`ESP8266_NODEMCU`
- 契约来源哈希：`b9f8a5e783c01e3e…`
- 签核人：`web-user`

## 结论：✅ PASS

| 通过 | 失败 | 缺失 | 多余 | 合计 |
|---|---|---|---|---|
| 3 | 0 | 0 | 0 | 3 |

## 全部一致

契约内 3 项全部 PASS，无缺失、无多余上报。

## 明细

| 引脚 | 网络 | 角色 | 级别 | 状态 |
|---|---|---|---|---|
| D1.1 | LED_STATUS | indicator | L1 | ✅ PASS |
| U1.6 | ADC_A0 | analog_in | L0 | ✅ PASS |
| U1.16 | LED_STATUS | gpio_out | L0 | ✅ PASS |

---

期望值来自冻结网表 + 人工签核 + 器件知识库；观测值来自板子实测。
两者独立，比对结果具备验证意义。