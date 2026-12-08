# 本地网页 GUI 与模型 API 配置（v0.4.0）

## 1. 启动网页

```bash
cd pin-contract-agent
python webgui/server.py
```

浏览器打开 **http://127.0.0.1:8765**。服务只监听本机，不对外暴露，数据不出机。
换端口：`PCA_WEB_PORT=9000 python webgui/server.py`。

页面上四块功能：

| 区块 | 能做什么 |
|---|---|
| 1. 运行校验流水线 | 选样例（4 块板）、填签核人、设覆盖率闸门，一键 freeze → check → contract → firmware，展示 ERROR/WARN/覆盖率/自检用例数 |
| 2. 实测日志比对 | 粘贴 ESP8266 串口 JSON 行，与契约逐脚比对，展示 diff 和报告路径 |
| 3. 模型 API 配置 | 可视化编辑端点、模型、密钥、优先级；切换 auto / single；一键测试连通 |
| 4. Agent 决策建议 | 基于最近一次运行的确定性产物，让 LLM 给下一步建议 |

**安全边界**：后端只调用固定的 CLI 子命令，样例走白名单，不接受任意路径或任意命令。

## 2. 模型 API 配置在哪

主配置文件：`config/model_api.json`。赛事包里给的是 `model_api.example.json`
（防止把已填的密钥打包出去），首次使用复制一份：

```bash
cp config/model_api.example.json config/model_api.json
```

网页第 3 块改完点「保存配置」就是写这个文件。
也可以是 `pca advice --config <路径>` 指定别的位置。

配置结构：

```json
{
  "mode": "auto",
  "selected": "siliconflow",
  "request": {"timeout": 20, "max_tokens": 1200, "temperature": 0.2},
  "providers": [
    {
      "name": "siliconflow",
      "base_url": "https://api.siliconflow.cn/v1",
      "api_key": "",
      "model": "Qwen/Qwen3-8B",
      "enabled": true,
      "priority": 1,
      "note": "硅基流动，国内直连"
    }
  ]
}
```

### 两种模式

- **auto（自动跳转）**：按 `priority` 从小到大逐个尝试。遇到 429（限流）、5xx、网络超时、
  返回结构不对，自动切到下一个；全部失败才报错。网页「测试连通」会显示出跳过了哪些端点。
- **single（单选）**：只调用 `selected` 指定的端点，失败就失败，**不会偷偷切到别的**。
  适合你想固定用某一家、或者对比不同模型表现的时候。

`api_key` 支持 `env:变量名` 写法，例如 `"env:SILICONFLOW_KEY"`，从环境变量读取，
这样配置文件里可以不出现密钥明文。网页上密钥只显示掩码，不会回显原文。

## 3. 可用的免费 OpenAI 兼容端点

下面这些端点都支持 `/v1/chat/completions`，改 base_url + model 就能接。
**免费额度和模型名变化很快，以各平台控制台当前显示为准**；这里只给接入地址参考。

| 平台 | base_url | 示例模型 | 备注 |
|---|---|---|---|
| 硅基流动 | `https://api.siliconflow.cn/v1` | `Qwen/Qwen3-8B` | 国内直连，部分模型长期免费 |
| 智谱 GLM | `https://open.bigmodel.cn/api/paas/v4` | `glm-4.7-flash` | Flash 系列长期免费 |
| 阿里百炼 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` | 新用户有赠送额度 |
| OpenRouter | `https://openrouter.ai/api/v1` | `deepseek/deepseek-chat:free` | `:free` 模型每天有免费次数 |
| Groq | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` | 免费开发者层约 30 rpm |
| Google AI Studio | `https://generativelanguage.googleapis.com/v1beta/openai/` | `gemini-2.0-flash` | OpenAI 兼容端点，免费层 |
| Mistral | `https://api.mistral.ai/v1` | `mistral-small-latest` | 免费层有限流 |
| 火山方舟 | `https://ark.cn-beijing.volces.com/api/v3` | 控制台查免费模型 | Doubao Lite 有永久免费档 |

多家 fallback 叠加免费额度是正常做法，但请遵守各平台条款：
不要批量注册账号、不要绕过限额、不要把密钥转售或提交到公开仓库。
国际端点（Groq / OpenRouter / Gemini / Mistral）国内直连情况各不相同，需要自行确认网络与合规。

## 4. 命令行用法

```bash
export PYTHONPATH="$PWD"

# 跑流水线（网页背后就是这几步）
python -m pincontract.cli freeze \
  --input data/samples/esp8266_fixed_netlist.json \
  --sign 你的名字 --build build_esp8266 --out build_esp8266/frozen.json
python -m pincontract.cli check --frozen build_esp8266/frozen.json --build build_esp8266
python -m pincontract.cli contract --frozen build_esp8266/frozen.json --build build_esp8266
python -m pincontract.cli firmware --frozen build_esp8266/frozen.json --build build_esp8266 --out build_esp8266/firmware

# 让 LLM 给建议（只写 reports/agent_advice.md）
python -m pincontract.cli advice --build build_esp8266 --reports reports
```

## 5. LLM 决策的边界（重要）

你选的是「驱动 Agent 决策」，这里把边界写死在代码里，不靠调用方自觉：

**LLM 可以做**：解释告警、排修复优先级、建议下一步跑什么、指出证据不足的地方。

**LLM 不可以做**：
- 修改冻结网表（`frozen_netlist.json`）或签核人
- 修改器件知识库（`device_library.json` / `mcu_af_table.json`）
- 修改期望结果表（`expected.json`）让测试变绿
- 修改校验结果（`issues.json`）或比对结论（`diff.json` / `junit.xml`）
- 建议跳过签核、降低覆盖率闸门

`advice` 唯一写出的文件是 `reports/agent_advice.md`，里面会明确标注
「本建议不修改任何真值文件」。测试 T12 专门验证这一点。

这么设计的理由和项目核心一致：**期望值不能来自 AI**。
如果让 LLM 既写期望又写测试，最后一定是全绿但板子是错的——那就是自证循环。

## 6. 常见问题

| 现象 | 原因与处理 |
|---|---|
| 测试连通全部失败 | 密钥没填，或模型名不对；看「已跳过」里每家的错误码 |
| 一直 429 | 免费层 RPM/TPM 限流；把该端点 priority 调后、加更多端点、或稍后再试 |
| single 模式失败 | 不会自动切换，这是设计行为；想容错就切回 auto |
| 网页打不开 | 端口被占用，设 `PCA_WEB_PORT` 换一个 |
| 密钥疑似泄露 | 改成 `env:变量名`，并把 config 文件从提交包里排除 |

## 7. 真值来源 reminder

网页和 LLM 都只是编排与解释层。真正决定结论的始终是：

```
期望值 = 冻结网表 + 人工签核 + 器件知识库
观测值 = 板子实测（固件自报）
比对   = 确定性脚本
```
