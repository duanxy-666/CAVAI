# 发布整理与验证记录

基线：`CAVAI_v1.1.8_Finalization_Fix.zip`（源码版本 1.1.8）。本次为 GitHub 发布整理，保留原 Agent、CAD、Web、模型依赖及测试代码；不改变几何算法、协议、SQLite 数据格式或模型版本。

| 检查 | 本次结果 |
| --- | --- |
| Python 源码编译检查 | 通过 |
| JavaScript 语法检查（Node.js 22） | 通过 |
| Plate9/P04.step OCP 几何读取 | `status: ok` |
| 本地 Skill 登记检查 | 4/4 通过 |
| 本地 unittest 发现 | 41 个测试方法，36 个通过；5 个依赖官方 SDK 的方法未通过（8 个失败子项，缺少 `agents`） |
| 固定 SDK 依赖安装检查 | 当前环境无法取得 `openai-agents==0.8.4`，未更改原依赖锁定 |
| GitHub Actions | 已配置；尚未在 GitHub 执行 |
| Windows/CATIA COM、在线模型服务 | 本次未验证 |
| EV-CADBench 完整十题 | 本次未重新运行；历史初评另见 `evaluation/README.md` |

本次没有调用付费模型服务。测试依赖补齐后应复跑 `python -m unittest discover -s verification -v`，再按 [1.1.8 修复记录](CHANGELOG_1.1.8.md) 在 Windows 实际验收。不要将当前结果写成全量回归通过。

## 公开前检查

- 确认 Plate9 示例、品牌图片及第三方方法文档可以公开分发。
- 由维护者决定项目自身的许可；本次未替维护者指定 MIT 或其他许可证。上游许可证按原包保留。
- 确认 `.env`、`data/`、私有 CAD、日志与导出的报告不在 Git 暂存区或历史中。若历史已包含凭据，应吊销并更换凭据，而非仅添加 `.gitignore`。
- GitHub 工作流首次执行后，核查固定依赖是否能够安装且完整 SDK 测试是否通过。
