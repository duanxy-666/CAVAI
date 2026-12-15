# CAVAI V1.1.8 — 最终正文交付修复

## 实际故障与修复

V1.1.7 的转向节 STL 用途识别阶段档案显示最终正文为 `<object object at 0x...>`，且没有登记工程判断。旧 `execute_sdk()` 用 `object()` 作为 SDK `ToolsToFinalOutputResult.final_output` 的内部信号，并通过 `is` 判断是否进入无工具最终请求。如果 SDK 返回的值不再是同一对象，信号会越过正文边界，被 `str()` 写入阶段档案。当前记录能确认占位符泄漏，不能独立证明 SDK 内部具体何处复制或转换对象。

- `agent/sdk_agent.py`：收尾控制采用本地回调状态，不依赖 SDK 返回对象身份；通过 SDK 公共接口停止工具循环，随后独立无工具 Runner 输出真实正文。新增 `sdk_finalization_handoff` 账本事件。
- `agent/output_contract.py`、`agent/review_engine.py`、`agent/review_work.py`：拒绝非字符串、空正文、内部标记以及旧版对象占位符。旧数据库不删除；恢复时不把污染的窗口结果当作模型结论，保留实际几何证据和历史 API 输出。
- 如果真实正文已经返回但未登记工程判断，仍保留暂停状态，不生成虚假正式报告；界面同时展示明确标注“尚未登记工程判断”的实际阶段分析。没有真实正文时不编造回答。若已登记有效判断仍按原策略生成部分报告。
- 用途问题强调整体形态、安装接口、轴座等区分性几何，孔数本身不足以证明用途。文件名仅作线索。保留 V1.1.7 的工具注册、调查及整理预算和几何证据守卫。
- 无依赖版本、数据库结构、任务身份、CATIA 接入及几何算法改动。保留原本机 CATIA 自定义补丁。

## 验收结果

制作环境：新增 3 个 SDK 边界模拟测试通过；与既有 SDK 轮次边界和生命周期测试合计 7/7 通过。全套发现共 41 个测试方法，36 个通过；5 个依赖官方 SDK 的测试方法（8 个失败子项）未进入真实 SDK 流程，因为当前环境无 `agents`，且安装固定版本 `openai-agents==0.8.4` 未成功。新增真实 SDK 脚本化双协议回归用例用于核验未登记判断时的真实部分正文交付。未调用付费 API，未在用户 Windows 环境运行原 STL 或 CATPart。此版本为针对已定位源码缺陷的待验收修复版。

## Windows 升级与复测

1. 停止 V1.1.7 服务，备份 `data/` 与 `.env`。解压到新目录，按需迁移历史数据和配置。依旧使用现有 Conda 环境。
2. 在新 `CAVAI` 根目录运行：

```powershell
conda activate CAVAI
python -m pip show openai-agents openai
$env:CAVAI_TOKENIZER_OFFLINE = "1"
python -m unittest discover -s verification -p "test_sdk_handoff.py" -v
python -m unittest discover -s verification -p "test_task_sdk.py" -v
Remove-Item Env:CAVAI_TOKENIZER_OFFLINE -ErrorAction SilentlyContinue
python run.py --open-browser
```

3. 在独立会话上传原 `A_Steering_Knuckle.stl`，询问“这个零件的用途是什么”。预期不再保存对象占位符；如果走到最终阶段，账本出现 `sdk_finalization_handoff`，随后实际无工具请求。应得到有证据的用途判断或明确的未知范围，而不是仅根据文件名或 7 条独立通道判定用途。
4. 再测试“这个零件有多少个孔”和之前的夹具案例；最后测试历史记录继续评测是否复用原证据。若仍失败，请提供 1.1.8 阶段文件和同步 Token 账本，尤其是 `review_phase_changed`、`sdk_finalization_handoff`、最终 `api_request_completed`。
