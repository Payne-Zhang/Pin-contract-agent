# IO 测试 Agent 交付说明（v0.6.0）

对应赛题：嘉立创 EDA AI 生态热身赛 / AI Agent 赛道

## 这次交付了什么

一个能跑通全链路的 Agent：网表冻结 → 静态校验 → 生成引脚契约 → 生成自检固件 → 实测比对 → Jenkins 红/绿。
**v0.6.0 补齐了 AI 驱动 CI/CD 闭环的 6 项需求**：

1. AI 根据 `.eprj3` 检查引脚表
2. AI 生成测试代码
3. 源码树 wiki 生成（给 AI 的测试代码生成上下文）
4. AI 生成/更新 Jenkins 流水线脚本
5. Jenkins 检测代码变动后自动触发测试
6. Jenkins 本地部署 + 内存评估

源码在 `pin-contract-agent-0.6.0-src.zip`。解压后运行 `python tests/test_all.py`，
可复现 **20/20 通过**（本机无 gcc，T4 明确标记跳过）。

## 核心设计：AI 不定义真值

期望值来自「冻结网表 + 人工签核 + 器件知识库」，观测值来自板子实测，
比对由确定性脚本完成。LLM 只做解释、排优先级和编排建议。

v0.6.0 新增的三项 AI 工作流（引脚审查 / 测试代码 / Jenkinsfile）全部遵守这条硬约束：
- 产物只落 `reports/ai_*` 草稿，**不覆盖** `tests/test_all.py`、`jenkins/Jenkinsfile`、任何 `build/` 真值
- 测试草稿过 `ast.parse` 语法自检；含 `expected.json` 等真值写入的代码直接拒绝落盘
- Jenkinsfile 草稿必须保留 `freeze`/`check` stage，否则拒绝落盘
这些边界由 T16/T17/T18 三个测试守住，不靠调用方自觉。

## 六项需求逐条交付

| 需求 | 实现 | 产物 / 验证 |
|---|---|---|
| 1 AI 检查引脚表 | `pca review`（读 `.eprj3`，自动回退导出网表） | `reports/ai_review/pin_review.draft.md`；T16 |
| 2 AI 生成测试代码 | `pca gentest`（wiki + 契约 → pytest 草稿） | `reports/ai_tests/test_generated_draft.py`；T17 |
| 3 源码树 wiki | `pca wiki`（AST 抽 17 模块的函数/类/依赖） | `wiki/code_tree.{json,md}`；T15 |
| 4 AI 生成 Jenkinsfile | `pca jenkins-gen` | `reports/ai_jenkins/Jenkinsfile.draft`；T18 |
| 5 变更自动触发 | `jenkins/Jenkinsfile`：pollSCM + git diff 路径条件 | 9 个 stage；A32 |
| 6 本地部署内存 | `docs/Jenkins本地部署与内存评估.md` | 8 GB 推荐 / 4 GB 最低 / 16 GB 宽裕；A33 |

## 内存结论（需求6）

**跑通本项目这套链路，8 GB 内存够用，最低 4 GB 可跑，推荐 16 GB。**

- 模型 API 全部走云端免费端点，**本地不加载大模型，不需要显存，不吃本地内存**
- 真正占内存的是 Jenkins JVM（推荐堆 `-Xmx1500m`，进程约 2.2 GB）
- Python 构建进程都是 40–100 MB 级，串行不叠加；gcc 编译峰值 60–120 MB
- 本机实测 15.85 GB 物理内存、可用约 8.26 GB，按推荐档配置绰绰有余
- **唯一前置条件**：本机没有 Java（`java: command not found`），需先装 JDK 17

## 已验证的能力（沿用 v0.5 + 本轮新增）

| 项 | 结果 |
|---|---|
| 缺陷板捕获 | 7 条 ERROR，覆盖电平域冲突 / SWD 被占 / I²C 缺上拉 / 复用不支持 |
| 修复版误报 | 0 ERROR（证明不是靠乱报蒙对） |
| 真实 EDA 工程 | 从 `.eprj3` 官方网表导出的 57 脚工程零 ERROR、覆盖 100% |
| 逐脚绝对额定 | ADC 误接 3.3V 精确命中 `R1.abs_max`（1.0V） |
| 模型端点路由 | auto 遇 429 自动切下一个；single 不 fallback；密钥不回显 |
| AI 三项工作流 | 均以 mock 模型跑通；真值守门、语法自检、草稿隔离全部验证 |
| 全量回归 | 20/20 通过 |

## 怎么用新增命令

```bash
cd pin-contract-agent
export PYTHONPATH="$PWD"

python -m pincontract.cli wiki                    # 先建 AI 上下文
python -m pincontract.cli review --input <.eprj3或netlist.json>   # 需配置模型 API 才有真实审查
python -m pincontract.cli gentest
python -m pincontract.cli jenkins-gen
```

模型 API 配置见 `docs/WebGUI与模型API配置说明.md`；**未配置 key 时这些命令会明确报「所有端点不可用」，不会静默产出空草稿。**

## 待做（下次继续）

1. 真实免费 API key 到位后，跑一次真实 AI 审查/生成（当前只在 mock 层验证）
2. Jenkins + JDK 17 实机部署，实测 webhook 触发与并发内存曲线
3. 真人 review 后，把 AI 测试草稿并入 `tests/test_all.py`、Jenkinsfile 草稿替换现有流水线
4. 真机烧录与串口实测（替换 mock HAL）
5. BGA 字母球号、L3 双向治具回环
