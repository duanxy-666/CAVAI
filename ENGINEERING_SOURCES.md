# 工程方法与实现来源

本文归纳随原始代码包保留的来源声明，不表示本次发布重新验证了全部上游版本或授权。第三方声明见 [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt)。

| 领域 | 参考项目 / 文档 | 本项目使用方式 |
| --- | --- | --- |
| CAD 内核 | [Open CASCADE](https://dev.opencascade.org/) · [OCP](https://github.com/CadQuery/OCP) | OCP 为独立安装的几何运行依赖；本地调用 B-Rep、GProp、Extrema 等 API。 |
| CATIA 读取 | [pycatia](https://github.com/evereux/pycatia) | 可选 Windows COM 适配依赖。 |
| 几何测量方法 | [FreeCAD](https://github.com/FreeCAD/FreeCAD) · [pythonocc-utils](https://github.com/tpaviot/pythonocc-utils) · [CadQuery](https://github.com/CadQuery/cadquery) | 原代码注释列出的距离、交线与几何惯性参考；不是随包分发的完整求解器。 |
| 运动检查 | [FCL](https://github.com/flexible-collision-library/fcl) | 原代码引用距离与运动界原则，使用自身 B-Rep 姿态实现，未引入 FCL 网格求解器。 |
| Agent 运行时 | [OpenAI Agents SDK v0.8.4](https://github.com/openai/openai-agents-python/tree/v0.8.4) | 独立安装并通过公共 Agent / Runner、模型设置及输入过滤接口使用。 |
| 上下文管理参考 | [LlamaIndex](https://github.com/run-llama/llama_index) · [OpenCode](https://github.com/anomalyco/opencode) · [OpenHands SDK](https://github.com/OpenHands/software-agent-sdk) · [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) | 原第三方声明中列出的预算、压缩与工具结果管理思路；未随包引入这些完整 Agent 框架。 |
| DeepSeek 请求行为 | [Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/) · [上下文缓存](https://api-docs.deepseek.com/guides/kv_cache/) · [Responses](https://api-docs.deepseek.com/guides/responses_api/) | 依据实际模型线路配置容量、请求协议和缓存统计。 |
| 分词与模型目录 | [tiktoken](https://github.com/openai/tiktoken) · [tokenizers](https://github.com/huggingface/tokenizers) · [models.dev](https://github.com/anomalyco/models.dev) | 独立安装的分词依赖与公开模型目录；目录原始许可保留于 `agent/MODELS_DEV_LICENSE.txt`。 |

公开 DeepSeek tokenizer 的仓库名和修订号记录在 [agent/token_budget.py](agent/token_budget.py)；模型权重及完整 tokenizer 数据未随代码分发。

工程方法 Skill 的原始来源及许可位于各目录的 `SOURCE.json` 与 `LICENSE.upstream`。部分文档为公开文本转录，原始提交未固定且未验证字节一致性；不能声称为完整上游实现或经过工程认证的算法。请在进一步分发或更换文档前核查上游许可。
