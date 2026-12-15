# CAVAI 1.1.8 — Python 3.9 兼容版

## 安装（Windows 10/11 x64）

需要 64 位 CPython 3.9。解压后进入 CAVAI 目录，双击 `start_windows.bat`。
脚本只选择 64 位 Python 3.9，创建 `.venv-py39`，不覆盖已有 `.venv`。
首次运行需要联网下载第三方依赖；本压缩包不包含 Python 安装程序或依赖 wheel。

已有 Python 3.9 Conda / PyCharm 环境可在项目根目录执行：

```powershell
python --version
python -m pip install --only-binary=cadquery-ocp -r requirements.txt
python -m pip check
python check_environment.py
python run.py --open-browser
```

如需原生 CATIA 文件读取，还需 Windows、已安装的 CATIA V5 与可用 COM 接口：

```powershell
python -m pip install --only-binary=cadquery-ocp -r requirements-catia.txt
```

## 兼容策略

- Python 3.9 固定 `cadquery-ocp==7.7.2`，该版本存在 CPython 3.9 Windows x64 wheel；原 7.8.1.1 版本无 cp39 wheel。Python 3.10–3.12 的手动启动路径保留原依赖范围。
- 保留 `openai-agents==0.8.4` 与 `openai==2.44.0`，两者的发布元数据支持 Python 3.9；避免破坏原 SDK 收尾修复。Pydantic 下限与 SDK 一致。
- Python 3.9 的可选 CATIA 适配器固定为 `pycatia==0.10.1`；其项目说明要求 Python >=3.9。
- 保留现有 CAD 算法、Agent 调度、前端、数据库结构和示例。没有删除几何功能或降低几何检查标准。
- 增加 Python 3.9 / 3.11 双版本 GitHub Actions 验证配置。
- Python 3.9 已结束官方安全维护；此版适用于必须使用该解释器的既有环境，建议仅在受控环境运行。

## 本次验证

| 项目 | 结果 |
| --- | --- |
| 全部 Python 源文件使用 3.9 语法解析 | 61/61 通过 |
| requirements 版本标记解析 | 3.9 与 3.11 均选中预期依赖 |
| 本地 Skill 校验 | 4/4 通过 |
| Plate9/P04.step STEP/BREP 往返 | 当前环境通过（Python 3.13.5 / OCP 7.9.3.1.1） |
| 完整 unittest 回归 | 本地执行超时，不能标为通过 |
| Python 3.9 / OCP 7.7.2 实际运行 | 当前环境无 Python 3.9 和对应 OCP，尚未验证 |
| Windows CATIA COM / 实际模型服务 | 尚未验证 |
| GitHub Actions | 已修改配置，尚未执行 |

未发送付费模型请求。完整 Windows Python 3.9 安装与测试仍需目标环境验收，特别是旧 OCP 内核的几何行为与 CATIA COM。
原发布验证记录是历史结果，不等同于此兼容版的验证结果。
如有历史数据，建议先备份 `.env` 与 `data/`，再迁移到新目录。

在实际 Python 3.9 环境中复测：

```powershell
$env:CAVAI_TOKENIZER_OFFLINE = "1"
$env:HF_HUB_OFFLINE = "1"
python -m unittest discover -s verification -v
python validate_skills.py
```

## 依赖来源

- https://pypi.org/project/cadquery-ocp/7.7.2/
- https://pypi.org/project/cadquery-ocp/7.8.1.1/
- https://pypi.org/project/openai-agents/0.8.4/
- https://pypi.org/project/openai/2.44.0/
- https://pypi.org/project/pycatia/0.10.1/
