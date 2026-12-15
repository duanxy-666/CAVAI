# EV-CADBench · 工程评测说明

## 评测范围

EV-CADBench 是本项目自建 CAD 工程推理基准，历史初评覆盖 5 类真实工程场景、10 项工程推理任务。采用基于几何证据与工程约束的百分制细粒度评分。任务涉及零件几何、结构关系、配合约束及装配等工程问题。

公开代码包仅附带 Plate9 示例与软件回归测试；它们不等同于完整 EV-CADBench 十题。完整题目、原始模型、逐题评分标准、答卷和运行日志没有随本次发布分发，因此不能仅依靠本仓库复算完整基准分数。

## 历史初评记录

| 方案 | 总分 | 满分 |
| --- | ---: | ---: |
| DeepSeek Harness | 47 | 100 |
| CAVAI Agent Harness | 68 | 100 |

绝对增益：68 - 47 = 21 分。相对增益：(68 - 47) / 47 = 44.7%（四舍五入至一位小数）。

以上为维护者提供的历史初评汇总，未在本次 GitHub 发布过程中复跑。原始记录未随包取得，无法确认两个 Harness 的模型、采样参数、调用预算和评审协议是否完全一致。不能用该表证明同模型条件下的因果增益，也不代表新版本的保证得分。

## Token 账本与复核口径

运行后本机 `data/usage/events.jsonl` 保留请求级事件。在可比较的实验中，汇总 `api_request_completed` 的服务商实际用量；不要把估算值与实际值混合。记录失败请求和缺失用量，失败但未返回 usage 的请求可能仍产生费用。

- 总 Token = 输入 Token + 输出 Token（以服务商口径为准；不要重复累加已计入输入的缓存 Token）。
- 缓存命中率 = 已报告的缓存输入 Token / 相应的输入 Token。
- Token 降幅 = (基线总 Token - 优化方案总 Token) / 基线总 Token。
- API 费用应以服务商账单或在明确计费口径下的估算为准，不直接等同于 Token 降幅。

维护者提供的另一个历史指标为 74.4% Token 节约。目前缺少对应的两组原始总量、统计范围和对照配置，不确认其与十题得分同批，也不据此推导费用降幅。

## 完整复现实验建议

1. 冻结题目、CAD 文件及其版本、逐题评分标准和证据口径。
2. 记录模型 ID、服务商、协议、采样参数、调用预算、Harness 版本和任务输入。对照任务的外部条件尽量相同。
3. 对每个任务保存真实答卷、几何证据与执行日志，按统一标准评分；记录无法回答和失败项。
4. 分别汇总得分与请求级输入、输出、缓存 Token，报告分母、缺失数据和实际费用口径。不要只筛选成功任务。
5. 对外发布时先脱敏并确认原始 CAD、评分材料和截图的分发权限。

本地软件回归命令（不等于十题基准）：

```powershell
$env:CAVAI_TOKENIZER_OFFLINE = "1"
python -m unittest discover -s verification -v
```

离线预算审计使用本机保存的 evidence JSON / geometry JSON，比较历史窗口规划策略：

```powershell
python tools/offline_token_audit.py --source path/to/geometry.json --output data/offline_audit.json
```

该命令不执行 CAD 工程推理，也不会产生新的付费 API 调用；结果仅用于预算分析。更多说明见 [Token 优化](../docs/TOKEN_OPTIMIZATION.md)。
