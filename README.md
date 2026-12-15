# CAVAI · CAD 工程评测 Agent

**上传三维 CAD 模型，用自然语言提出工程问题，在工作台查看几何证据、工具调用与评测报告。**

例如，上传一个安装支架，询问「这两个限位面之间能否装入宽 22.7 mm 的舵机？」CAVAI 会围绕用户给出的约束调用本地几何工具，取得尺寸、空间关系等证据，再形成有依据的判断。也可以继续追问孔道数量、装配间隙或运动路径，并查看证据对应的模型位置。

`Python` · `OpenAI Agents SDK` · `Open CASCADE (OCP)` · `PyCATIA` · `FastAPI` · `SQLite`

[快速开始](#快速开始) · [演示场景](#演示场景) · [执行架构](#执行架构) · [测试与评测](#测试与评测) · [项目目录](#项目目录)

当前源码版本为 **1.1.8**。本项目面向机械 CAD 工程分析与辅助评测，不替代实际装配、制造验证或工程签审。

## 快速开始

本兼容版面向 **Windows 10/11、64 位 CPython 3.9**；启动脚本自动使用独立的 `.venv-py39` 环境。Python 3.9 使用 `cadquery-ocp==7.7.2`；Python 3.10–3.12 仍可手动启动并使用原 OCP 依赖范围。STEP/STL 不需要安装 CATIA；原生 CATIA 文件读取需要 Windows、已安装且可运行的 CATIA V5 及 COM 接口。首次安装需要联网。

将本仓库下载或克隆到本地，在项目根目录运行：

```bash
py -3.9 -m venv .venv-py39
```

在 Windows PowerShell 中：

```powershell
.\.venv-py39\Scripts\python.exe -m pip install --only-binary=cadquery-ocp -r requirements.txt
.\.venv-py39\Scripts\python.exe run.py --open-browser
```

也可以双击 `start_windows.bat`，自动查找 64 位 Python 3.9、创建独立虚拟环境、安装依赖并启动服务。已有 Python 3.9 Conda 环境的用户可以直接在激活环境后执行 `python -m pip install --only-binary=cadquery-ocp -r requirements.txt` 和 `python run.py --open-browser`。

默认打开 [工程评测工作台](http://127.0.0.1:8000) 或 [API 文档](http://127.0.0.1:8000/docs)。如果端口被占用，以终端输出的实际端口为准。前端为原生 HTML/CSS/JavaScript，无需单独安装 Node.js 或构建前端。

### 配置模型服务

在工作台的「API 设置」中填写 API Base URL、API Key、模型 ID 与 API 协议，也可以将 [.env.example](.env.example) 复制为根目录 `.env` 后配置：

```dotenv
LLM_BASE_URL=https://your-model-provider.example/v1
LLM_API_KEY=your-private-api-key
LLM_MODEL=your-tool-calling-model
LLM_API_FORMAT=chat
```

支持 OpenAI 兼容的 Chat Completions 和 Responses（`LLM_API_FORMAT=responses`）。模型必须支持工具调用；若使用第三方转发服务或未识别的模型 ID，需要根据实际服务填写上下文容量与单次最大输出容量。已在网页保存的模型配置优先于环境配置。

模型评测会产生 API 请求和可能的费用。未配置模型时仍可尝试本地几何读取和预览，但不能运行完整 Agent 推理。API Key、历史记录、上传文件和测量数据均不应提交到 GitHub。

### 可选 · 启用 CATIA 原生文件读取

在同一个 Python 环境中安装可选依赖：

```powershell
.\.venv-py39\Scripts\python.exe -m pip install -r requirements-catia.txt
```

确保 CATIA V5 已正确安装并可通过 COM 自动化访问，再上传 `.CATPart` / `.CATProduct`。含引用件的装配可以使用 ZIP 上传，保留原有目录关系；程序优先识别 CATProduct 主文件。其他环境可尝试 STEP/STL 路径，但本项目没有宣称已完成全平台验证。

## 演示场景

仓库内附带 [Plate9 STEP 示例](examples/Plate9/models/)，可以用于体验本地解析和几何问答。以下为操作示例，不是对任意 CAD 文件的预先认证结果。

| 想验证什么 | 怎么操作 | 在工作台看什么 |
| --- | --- | --- |
| 模型读取与预览 | 上传 `examples/Plate9/models/P04.step` | 查看几何概况、三维预览与四视图。 |
| 几何与拓扑 | 询问「这个模型有多少条独立贯通通道？请给出几何依据。」 | 查看拓扑测量、工具返回值与证据编号。 |
| 工程约束 | 针对具有相应限位结构的模型，询问「指定两限位面之间能否装入宽 22.7 mm 的配合件？」 | 查看距离测量、约束比较及待验证项。需指明适用位置和姿态。 |
| 装配与运动 | 上传具有多个实体的装配模型，明确移动实体、固定实体及运动路径 | 查看实体距离、重叠或指定刚体路径的检查结果。 |
| 多轮评测 | 补充配合件尺寸、追问已取得的证据，或在暂停后继续评测 | 查看对话历史、已有证据复用和阶段状态。 |
| 调用与用量 | 在评测时查看调用明细及 Token 账本 | 查看工具输入输出、实际 API 用量、缓存统计和估算来源。 |

报告支持 HTML、Markdown 和 JSON 下载。当报告证据包含可关联的面编号且测量源一致时，可通过「定位证据面」在模型预览中高亮对应面。暂停的任务可以在原目标与模型仍可用时继续评测；新建对话则保留当前模型、开启独立会话。

## 执行架构

CAVAI 使用官方 OpenAI Agents SDK 的 Agent / Runner 处理模型与工具交互，自研 Harness 管理任务生命周期、上下文、几何工具、证据记录和最终交付。

```mermaid
flowchart TD
    U[Web 工作台 / 用户工程约束] --> A[FastAPI / 会话与文件管理]
    A --> G[CAD 格式路由]
    G --> B[OCCT B-Rep / CATIA COM / STL]
    B --> D[结构化几何与拓扑索引]
    A --> H[Agent Harness / Review Engine]
    D --> H
    H --> C[Context Engine / 输入预算与证据检索]
    C --> L[OpenAI Agents SDK / 模型服务]
    L --> T[几何工具 / 工程方法 Skills]
    T --> D
    T --> E[Evidence / Findings / SQLite]
    E --> C
    L --> M[Request Monitor / Token Ledger]
    E --> R[收尾与报告生成]
    R --> U
    M --> U
```

- **结构化 CAD 几何。** STEP 经 OCP 读取；CATIA 由 COM 访问并取得测量源；STL 以分面闭合实体处理。几何层保留实体、面、边、拓扑关系及空间信息，支持距离、截面、占据、壁厚与运动检查等按需查询。[格式路由](cad/format_router.py) · [B-Rep 解析](cad/brep_analyzer.py) · [工程几何](cad/engineering_geometry.py)
- **目标驱动的 Agent Harness。** 保留用户原始要求，将几何查询与工程判断分离。工具调用按目标推进，默认最多 12 轮调查，或连续两轮无新证据/判断后进入整理阶段；整理阶段最多 3 轮工具调用，随后通过无工具模型请求生成正文。用户设置的预算可提前停止。[SDK 编排](agent/sdk_agent.py) · [评测引擎](agent/review_engine.py) · [工具集](agent/tools.py)
- **上下文管理与证据复用。** 首轮传递几何概况与工具定义，细节按需分页读取。完整工具交互与证据保留在本地；后续请求保留相关记忆和服务商协议所需状态。相同测量结果复用证据编号，减少重复几何查询。[上下文引擎](agent/context_engine.py) · [证据工作区](agent/review_work.py) · [SQLite 存储](agent/record_store.py)
- **工程方法与可追溯报告。** 工程方法 Skills 提供设计评审、工艺分析与技术对标参考；实际判断必须回到几何证据、用户约束及已知限制。有效判断与证据可在最终 API 失败时保留并生成部分报告。[Skills](skills/) · [报告](reports/)
- **用量监控。** 请求监控记录 API 调用、Token 预算及服务商返回的输入、输出和缓存用量；区分本地估算与实际用量，支持成本信息记录（如有可靠数据）。[请求监控](agent/request_monitor.py) · [Token 预算](agent/token_budget.py) · [用量账本](agent/usage_ledger.py)

完整 CAD 文件在本地解析，模型服务接收按任务选取的结构化数据、工具结果、用户文本，以及启用视觉时的视图。详见 [数据与安全说明](docs/privacy.md)。

## 测试与评测

### 本地回归

在安装主依赖的同一个环境中，于项目根目录运行：

```powershell
$env:CAVAI_TOKENIZER_OFFLINE = "1"
python -m unittest discover -s verification -v
python validate_skills.py
```

测试覆盖真实 OCP 几何运算、上下文预算、DeepSeek 请求策略、证据边界、评测生命周期与基于脚本化 HTTP 响应的 SDK 双协议交互，不需要付费模型请求。GitHub Actions 已配置 Windows / Python 3.9 和 3.11 双版本回归工作流（需在 GitHub 上实际执行）。

本次发布整理环境发现 **41 项测试方法，其中 36 项通过、5 项因缺少官方 Agents SDK 未通过（8 个失败子项）**。当前完整 SDK 回归、Windows CATIA COM 和真实模型服务仍需在具备对应依赖的环境中验证。上述为原发布环境记录；本兼容版的验证范围与限制另见 [Python 3.9 兼容说明](docs/PYTHON39_COMPATIBILITY.md)。详见 [发布验证记录](docs/release-verification.md)。

### EV-CADBench 工程评测基准

自建 EV-CADBench 用于评估 CAD 工程推理能力，覆盖 **5 类工程场景、10 项 CAD 工程推理任务**，采用基于几何证据与工程约束的百分制细粒度评分。

| 方案 | 十题工程推理初评得分 |
| --- | ---: |
| DeepSeek Harness 对照 | 47 / 100 |
| CAVAI 自研 Agent Harness | **68 / 100** |
| 得分增益 | **+21 分（相对提升 44.7%）** |

以上为项目已有的十题历史初评记录，并非本次发布对 V1.1.8 的在线复测。两组模型配置、逐题评分和完整运行日志尚未随代码公开，因此不将该结果表述为独立可复现实验或同模型受控消融。

### Token 效率

通过请求级 Token 账本比较输入、输出、缓存与 API 用量。项目另有 **74.4% Token 节约**的历史记录；其对照对象、分母以及是否与上述十题得分来自同批实验尚待核对，暂不将其作为该十题对照的已验证指标。缓存命中率、上下文压缩率、总 Token 降幅和实际 API 费用降幅是不同指标。

评测口径及复核步骤见 [EV-CADBench 评测说明](evaluation/README.md)；历史窗口策略的离线预算审计见 [Token 优化说明](docs/TOKEN_OPTIMIZATION.md)。完整十题原始 CAD、答卷及评分材料未随本代码包分发。

## 项目目录

| 路径 | 内容 |
| --- | --- |
| [agent/](agent/) | SDK 运行、评测 Harness、上下文、证据、工具与用量监控 |
| [cad/](cad/) | STEP、STL、CATIA 解析与几何拓扑、空间测量 |
| [skills/](skills/) | 工程方法文档、技能检索与经验管理 |
| [reports/](reports/) | 工程判断、证据与报告生成 |
| [frontend/](frontend/) · [main.py](main.py) | 工程评测工作台及 FastAPI 接口 |
| [examples/](examples/) | Plate9 STEP 示例模型 |
| [verification/](verification/) · [tools/](tools/) | 回归测试与离线预算审计 |
| [evaluation/](evaluation/) · [docs/](docs/) | 评测口径、变更、发布验证及数据说明 |

## 使用边界与第三方声明

STEP 导出几何不等于原始参数化建模历史；当前 STL 路径支持 16 MiB 以内的单闭合壳并按毫米解释，测量精度受分面影响。拓扑独立通道数不直接等于加工孔数；单一截面、静态间隙或指定运动路径不足以证明完整装配及制造可行性。实际工程仍需材料、公差、载荷和工艺等必要输入及实物验证。

工作台为单用户本机应用，默认仅绑定 `127.0.0.1`，不建议直接部署到公网。第三方方法文档与许可保留在各 Skill 目录；见 [第三方声明](THIRD_PARTY_NOTICES.txt) 与 [工程来源说明](ENGINEERING_SOURCES.md)。项目自身许可尚未由维护者指定，公开源码不等于授予开源许可。

版本变更：[1.1.8](docs/CHANGELOG_1.1.8.md) · [1.1.7](docs/CHANGELOG_1.1.7.md)
