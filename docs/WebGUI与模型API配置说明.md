# 本地网页 GUI 与模型 API 配置（v0.6.2）

## 1. 启动网页

```bash
cd pin-contract-agent
python webgui/server.py
```

浏览器打开 **http://127.0.0.1:8765**。服务只监听本机，不对外暴露，数据不出机。
换端口：`PCA_WEB_PORT=9000 python webgui/server.py`。

装过 `autoF` 的话，任意目录打开 cmd 输入 `autoF` 即可（见 `install_autoF.bat`）。

页面共五块功能：

| 区块 | 能做什么 |
|---|---|
| 1. 运行校验流水线 | 选样例（6 块板，含 ESP-12F 真实工程）、填签核人、设覆盖率闸门，一键 freeze → check → contract → firmware，展示 ERROR/WARN/覆盖率/自检用例数 |
| 2. 实测日志比对 | 粘贴 ESP8266 串口 JSON 行，与契约逐脚比对，展示 diff 和报告路径 |
| 3. 模型 API 配置 | **平台与模型都用下拉框选**，选完自动带出 base_url 与候选模型；可增删端点；切换 auto / single；一键测试连通 |
| 4. AI 辅助工作流 | 五个入口：代码树 wiki / AI 审查引脚表 / AI 生成测试草稿 / AI 生成 Jenkinsfile 草稿 / 决策建议 |
| 5. （自动化） | Jenkins 流水线见 `jenkins/Jenkinsfile.local`，不在网页内 |

**安全边界**：后端只调用固定的 CLI 子命令，样例与审查目标都走白名单，不接受任意路径或任意命令。
模型密钥不回显原文，只给掩码。

## 2. 模型 API 配置在哪

主配置文件：`config/model_api.json`。赛事包里给的是 `model_api.example.json`
（防止把已填的密钥打包出去），首次使用复制一份：

```bash
cp config/model_api.example.json config/model_api.json
```

网页第 3 块改完点「保存配置」就是写这个文件。
也可以是 `pca advice --config <路径>` 指定别的位置。

### 为什么改成下拉框

手抄 `base_url` 是首次配置最常见的失败原因（少 `/v1`、端点写错、`compatible-mode` 漏掉）。
现在选平台即自动填充：

- **平台下拉框**：内置 8 个预设 + 「自定义」。选中后 `base_url` 自动写入并锁定（只读），
  换成「自定义」才可编辑（本地 Ollama / vLLM / LM Studio 等）。
- **模型下拉框**：该平台的候选模型列表；要填列表外的模型选「＋ 自定义模型…」手动输入。
- **密钥申请入口**：每个端点行下方直接给该平台的密钥页面链接。
- **增删端点**：「＋ 添加端点」逐个加，「删」移除；「恢复默认 7 个端点」一键回滚（保留同名端点已存的密钥）。

### 预设平台一览

| 平台 | base_url | 候选模型（下拉） | 备注 |
|---|---|---|---|
| 硅基流动 SiliconFlow | `https://api.siliconflow.cn/v1` | Qwen3-8B / Qwen2.5-7B / GLM-4-9B / DeepSeek-V3 / Qwen2.5-72B | 国内直连，部分模型长期免费 |
| 智谱 AI 开放平台 | `https://open.bigmodel.cn/api/paas/v4` | glm-4.7-flash / glm-4-flash / glm-4-plus | Flash 系列长期免费 |
| 阿里百炼 DashScope | `https://dashscope.aliyuncs.com/compatible-mode/v1` | qwen-plus / qwen-turbo / qwen-max / qwen3-8b | 新用户赠额 |
| OpenRouter | `https://openrouter.ai/api/v1` | deepseek-chat:free / llama-3.3-70b:free / qwen-2.5-72b:free | 模型名必须带 `:free` |
| Groq | `https://api.groq.com/openai/v1` | llama-3.3-70b-versatile / llama-3.1-8b-instant / qwen3-32b | 免费层约 30 rpm |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | gemini-2.0-flash / flash-lite / 1.5-flash | 结尾斜杠必须保留；国内通常需代理 |
| Mistral | `https://api.mistral.ai/v1` | mistral-small-latest / open-mistral-7b / mistral-large-latest | 免费层有限流 |
| DeepSeek 官方 | `https://api.deepseek.com/v1` | deepseek-chat / deepseek-reasoner | 按量计费，无免费层 |
| 自定义 | 自行填写 | 自行填写 | 本地 Ollama 形如 `http://127.0.0.1:11434/v1` |

免费额度与模型名变化很快，**以各平台控制台当前显示为准**。多家 fallback 叠加免费额度是正常做法，
但请遵守各平台条款：不要批量注册账号、不要绕过限额、不要把密钥转售或提交到公开仓库。

### 两种模式

- **auto（自动跳转）**：按 `priority` 从小到大逐个尝试。遇到 429（限流）、5xx、网络超时、
  返回结构不对，自动切到下一个；全部失败才报错。网页「测试连通」会显示出跳过了哪些端点及原因。
- **single（单选）**：只调用 `selected` 指定的端点，失败就失败，**不会偷偷切到别的**。
  适合固定某一家、或对比不同模型表现。

`api_key` 支持 `env:变量名` 写法，例如 `"env:SILICONFLOW_KEY"`，从环境变量读取，
配置文件里不出现明文。

### 密钥不会被掩码污染

网页保存时对密钥字段做了三层保护，避免把展示用掩码写回配置：

1. 未配置的端点密钥框**留空**（不再显示 `(未配置)` 占位符）；
2. 传入值与当前掩码完全相同 → 视为「不修改」；
3. 传入值含 `*` 或 `★` → 视为掩码，跳过。

已实测：填真实 key 保存 → 显示 `sk-t************1234`；再原样保存掩码 → 配置文件里的明文 key 不变。

## 3. AI 辅助工作流怎么用

第 4 块五个按钮，对应比赛要求的能力。**前提是先在第 3 块填好至少一个端点的 API Key**，
否则所有按钮都会报 `所有模型端点失败：... 401`——这正说明代码是通的，只是没有凭据。

| 按钮 | 对应需求 | 做什么 | 产物 |
|---|---|---|---|
| ① 扫描源码树 | 需求 3 | 纯 AST 扫描（**不调模型**），抽模块/类/函数/依赖 | `wiki/code_tree.md`、`wiki/code_tree.json` |
| ② AI 审查引脚表 | 需求 1 | 从 `.eprj3`/网表确定性抽取引脚表，交给模型找可疑点 | `reports_web/ai/review/pin_review.draft.md` |
| ③ AI 生成测试草稿 | 需求 2 | 基于 ① 的 wiki 生成 pytest 草稿 | `reports_web/ai/tests/test_generated_draft.py` |
| ④ AI 生成 Jenkinsfile | 需求 4 | 保留 freeze/check 边界，追加变更触发与资源限制 | `reports_web/ai/jenkins/Jenkinsfile.draft` |
| ⑤ 生成建议 | 决策建议 | 基于最近一次流水线结果给下一步建议 | `reports_web/agent_advice.md` |

**② 的审查目标下拉框**包含：ESP-12F 真实工程 `.eprj3`（优先解析原理图，解析不到自动回退到同目录
导出的 `netlist.json`，并在产物里注明「回退到导出网表」）+ 6 个样例网表。不接受任意路径。

**③ 的契约下拉框**可选某个样例的 `pin_contract.json` 作为附加输入，不选则仅基于 wiki 生成。

### AI 产物的三道守门（实测有效）

这三条写死在 `pincontract/aiwork.py` 里，不靠调用方自觉：

| 守门 | 触发条件 | 实测结果 |
|---|---|---|
| 语法自检 | 生成的 Python 草稿 `ast.parse` 失败 | 已拦截：`AI 生成的测试代码语法错误，拒绝落盘` |
| 真值写入拦截 | 草稿里出现 `expected.json` / `frozen.json` / `device_library.json` 等关键词 | 已拦截：`疑似写入真值文件 'expected.json'，拒绝落盘` |
| 流水线完整性 | 生成的 Jenkinsfile 缺 `freeze` 或 `check` 阶段 | 已拦截：`缺少 freeze/check 阶段，拒绝落盘` |

**绝不覆盖** `tests/test_all.py`、`jenkins/Jenkinsfile`、任何 `build*/` 下的真值文件。
AI 写的是「候选」，人 review 后才进主干。

### 用 mock 端点做过端到端验证

没有真实 key 时，可以起一个本地 OpenAI 兼容 mock 来验证链路是否真的通：
把某个端点 `base_url` 指向本地服务、`mode` 设 `single`，即可让②③④真实产出草稿文件。
本次验证中三个接口全部成功落盘，产物内标注了「使用端点：mocklocal / mock-1」，
与真实 AI 输出可区分。**mock 仅用于验证链路，不能作为比赛演示的 AI 效果。**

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

# AI 五件事（对应网页第 4 块）
python -m pincontract.cli wiki
python -m pincontract.cli review --input ../../eda/esp12f-dev/PCA-ESP12F-DEV.eprj3
python -m pincontract.cli gentest
python -m pincontract.cli jenkins-gen
python -m pincontract.cli advice --build build_esp8266 --reports reports
```

## 5. LLM 决策的边界（重要）

**LLM 可以做**：解释告警、排修复优先级、建议下一步跑什么、指出证据不足的地方、
审查引脚可疑点、起草测试代码与流水线。

**LLM 不可以做**：
- 修改冻结网表（`frozen_netlist.json`）或签核人
- 修改器件知识库（`device_library.json` / `mcu_af_table.json`）
- 修改期望结果表（`expected.json`）让测试变绿
- 修改校验结果（`issues.json`）或比对结论（`diff.json` / `junit.xml`）
- 建议跳过签核、降低覆盖率闸门
- 覆盖现有 `Jenkinsfile` 或 `tests/test_all.py`

这么设计的理由和项目核心一致：**期望值不能来自 AI**。
如果让 LLM 既写期望又写测试，最后一定是全绿但板子是错的——那就是自证循环。

## 6. 常见问题

| 现象 | 原因与处理 |
|---|---|
| 点 AI 按钮报「所有端点均失败… HTTP 401」 | 没填 API Key。去第 3 块填，再点「测试连通」 |
| 测试连通全部失败 | 看「已跳过」里每家的错误码：401=密钥无效，404=base_url 或模型名错 |
| 测试连通里显示「限流」 | 429 只代表额度/频率到了，**密钥本身是好的**；等一两分钟再测，或让 auto 模式切到别的端点 |
| 一直 429 | 免费层 RPM/TPM 限流；把该端点 priority 调后、加更多端点、或稍后再试 |
| single 模式失败 | 不会自动切换，这是设计行为；想容错就切回 auto |
| 点「③ 生成测试草稿」报「未找到 wiki」 | 先点「① 扫描源码树」 |
| 平台下拉里找不到想用的 | 选「自定义」，手填 base_url（OpenAI 兼容，含 `/v1`） |
| 网页打不开 | 端口被占用，设 `PCA_WEB_PORT` 换一个 |
| 密钥疑似泄露 | 改成 `env:变量名`，并把 config 文件从提交包里排除 |

## 7. 真值来源 reminder

网页和 LLM 都只是编排与解释层。真正决定结论的始终是：

```
期望值 = 冻结网表 + 人工签核 + 器件知识库
观测值 = 板子实测（固件自报）
比对   = 确定性脚本
```
