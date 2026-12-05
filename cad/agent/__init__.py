# 工程 Harness 包入口，说明 Agent 执行、上下文、工程状态、工具与模型接入的职责关系。
"""CAVAI engineering Harness (application code around OpenAI Agents SDK).

Runtime entry: sdk_agent -> review_engine -> SDK Runner.
Input: context_engine; task state/evidence/cache: review_work + record_store.
Tools: tools, using cad spatial/geometry functions and skills capability library.
Connection/capability: model_client and model_capabilities.
Observation: request_monitor, usage_ledger, live_progress.
Delivery: reports.agent_report and reports.output_engineering.
"""
