CAVAI | CAD Validation AI
一种基于外部api的CAD模型评测智能体

1.研究背景：自动化工具绘制的较复杂的模型普遍存在结构耦合错误、根据图片逆向建模时把打光或阴影误识别成筋或肋板、外形满足视觉效果而功能无法实现等问题，人工评测时间成本高，或因特征之间互相嵌套、关联而难以定位异常；使用Chat模型评测对提示词要求较高。

2.技术路线：基于OpenAI Agents SDK构建工程评测Harness。在Python3.10环境中使用pycatia提取模型的尺寸、拓扑等，生成结构化JSON数据；用户自行配置外部API，协议为OpenAI Responses；根据API的上下文容量和视觉能力，智能划分几何数据窗口及辅助三视图；调用LLM识别模型用途、工作原理与设计意图；自主检索和加载开源的专业Skill，针对模型功能正确性、装配合理性、自由度及原动件个数、制造可行性进行评测；输出模型的评测报告，对错误处提出修改方案。

3.Token管理：通过请求哈希检测重复输入与是否出现死循环；输出Token账本，记录API输入输出及命中率；建立断点续评的机制。

代码目录：
CAVAI/
├── TOKEN_OPTIMIZATION_NOTES.md    ← 本版 Token 优化修改说明
├── run.py                         ← 本地启动入口
├── main.py                        ← FastAPI 服务入口
├── settings_store.py              ← 模型/API 配置
├── workspace_store.py             ← 上传、会话、工作区和报告状态
├── check_environment.py           ← 环境检查
├── import_reviewed_skill.py       ← 导入已审核 Skill
├── validate_skills.py             ← Skill 文件校验
├── agent/                         ← Agent Runtime、Scheduler、Context、Memory、Tool
├── cad/                           ← CAD 读取、B-Rep 拓扑、几何计算、数据分窗
├── skills/                        ← 专业 Skill、能力检索、可复用经验
├── reports/                       ← 工程证据报告生成及读取
├── frontend/                      ← Web 界面
├── verification/                  ← 单元及回归测试
├── data/                          ← 运行记录、SQLite、输入和报告
├── static/                        ← 静态图片资源
├── requirements.txt               ← Python 核心依赖
├── requirements-catia.txt         ← CATIA 接入依赖
└── start_windows.bat / .ps1       ← Windows 启动脚本
