# 提供本地报告 JSON 文件读取辅助函数。
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
REPORT_DIR = ROOT / "data" / "reports"
REPORT_DIR.mkdir(parents=True, exist_ok=True)


def read_review_report(report_id: str) -> Dict[str, Any]:
    path = REPORT_DIR / (report_id + ".json")
    if not path.exists():
        raise FileNotFoundError(report_id)
    return json.loads(path.read_text(encoding="utf-8"))
