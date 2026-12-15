# CAVAI V1.1.7 — 工程评测生命周期修复

## 修复范围

针对夹具结构审查（CATPart）及转向节孔数统计（STL）实际记录中的 `ModelBehaviorError: Tool read_work_record not found in agent CAVAI Engineering Review`。1.1.6 的工具权限通过 SDK 动态启用回调改变工具集合，与按需回读历史记录的上下文机制存在冲突。

- 调查、整理阶段的 31 个工具保持稳定注册；在工具函数内部检查阶段权限。禁止操作返回 `tool_phase_restricted`，不执行几何计算，不登记虚假证据。同步和异步工具同样受守卫约束。
- 保留 12 轮调查上限及连续 2 轮无新证据/判断的停止策略。增加最多 3 轮整理工具调用；允许 `read_work_record`、`find_work_records`、`list_work_records`、`read_requirement_ledger`、`compare_evidence_values`、`record_finding`、`record_review_context`。自然返回正文不必耗尽预算。
- 整理预算耗尽时，通过 SDK 公共 tool_use_behavior 结束工具循环，然后使用独立、单次、无工具的 SDK Runner 生成正文。输入来自真实持久化判断与测量；若输入容量不足，显式标注省略数量，不伪造事实。用户主动停止、用户硬性请求/Token预算、API失败、模型截断仍优先处理；不能保证所有运行都生成完整报告。
- 模型自然返回正文却没有登记判断时，增加一次有界整理机会；最终仍无结构化判断时保留真实阶段档案，不生成虚假正式报告。
- 对孔数问题加强先登记确定性结果、明确拓扑/工程孔口径、基于候选位置补测的提示。连续空截面返回调查建议，保留原始测量，不硬性禁止合理的路径扫描。本版未实现 STL 全局孔特征识别算法，也不保证工程孔数等于拓扑通道数。
- Token 账本新增 `review_phase_changed`、`tool_phase_blocked` 事件和 `review_phase`、`tool_rounds`、`consolidation_rounds`、`advertised_tools`、`returned_tools` 字段。旧账本兼容；成本仍需要用户配置价格。
- 不修改 CAD 算法、CATIA COM 接入策略、数据库结构及历史任务/几何缓存身份版本。此前本机若有自定义 CATIA 连接补丁，升级时应单独保留并核对。包内不含用户私有模型、运行记录或 API 密钥。

## 修改位置

`agent/request_monitor.py`、`agent/tools.py`、`agent/context_engine.py`、`agent/sdk_agent.py`、`agent/review_engine.py`。补充回归 `verification/test_review_lifecycle.py`，更新 `verification/test_task_sdk.py`。同步更新版本和账本文件名。

## 验收与限制

在制作环境执行 Python 编译检查和 unittest 全套发现：共 37 个测试方法；33 个通过，4 个 SDK 集成测试方法（6 个失败子项）因未安装固定版本 `openai-agents==0.8.4` 而未能进入真实 SDK 测试流程。未调用付费 API；未在 Windows/CATIA V5 中进行真实端到端回归。新增生命周期测试 3/3 通过，验证 12 轮触发、连续无进展触发、只读回读、同步/异步拒绝、最终输入包含真实测量和阶段日志。此包为待本机验收修复版。

## Windows 验收

在已激活 `(CAVAI)` 的环境中，进入新版本 `CAVAI` 根目录：

```powershell
python -m pip show openai-agents openai
$env:CAVAI_TOKENIZER_OFFLINE = "1"
python -m unittest discover -s verification -v
Remove-Item Env:CAVAI_TOKENIZER_OFFLINE -ErrorAction SilentlyContinue
python run.py --open-browser
```

如依赖未满足，再运行 `python -m pip install -r requirements.txt`。原版固定依赖不变。

1. 从历史记录恢复夹具暂停任务，留空点击“继续评测”，核查已有证据是否复用。再以新会话进行一次相同问题的完整测试，避免将历史证据复用与冷启动成本混为一谈。
2. 上传相同转向节 STL，询问“这个零件有多少个孔”。检查报告中是否区分独立贯通通道与工程孔，是否登记实际测量证据；不能因为旧记录是 7 条通道就要求任何模型都答 7 个工程孔。
3. 若进入整理，账本中应出现 `review_phase_changed`；工具调用列表仍包含 `read_work_record`。被禁止的新测量应出现 `tool_phase_blocked`。如果整理耗尽，最终请求应为 `review_phase=finalization` 且 `advertised_tools=[]`。
4. 检查是否仍发生原始 `Tool read_work_record not found` 异常、是否返回有证据的完整或部分报告、是否存在无必要的重复查询。若运行失败，提供新版账本及阶段档案，不必先重装环境。
