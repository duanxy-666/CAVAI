# 追加记录实际 API 与工具事件，脱敏并汇总 Token 用量及可取得的费用信息。
"""Append-only, local API usage ledger. Never writes keys, raw prompts or CAD geometry.

Important: provider usage and prices are authoritative only at the provider. A request
that timed out may have been charged even when no usage was returned.
"""
from __future__ import annotations

import json
import re
import threading
from collections import deque
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, Optional

from settings_store import ROOT

LEDGER_PATH = ROOT / "data" / "usage" / "events.jsonl"
_LOCK = threading.Lock()


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def scrub(value: Any, api_key: str = "") -> str:
    text = str(value)
    if api_key:
        text = text.replace(api_key, "[REDACTED_API_KEY]")
    text = re.sub(r"(?i)Bearer\s+[^\s,;'\"]+", "Bearer [REDACTED]", text)
    text = re.sub(r"\bsk-[a-zA-Z0-9_-]{8,}\b", "[REDACTED_KEY]", text)
    text = re.sub(r"(?i)(api[_-]?key|token|authorization)(=|\s*:\s*)[^&\s,;'\"]+", r"\1\2[REDACTED]", text)
    return text[:550]


def record(event: Dict[str, Any]) -> None:
    entry = {"time_utc": now_utc(), **event}
    try:
        stamp = datetime.fromisoformat(entry["time_utc"])
        if stamp.tzinfo is not None:
            entry["time_beijing"] = stamp.astimezone(timezone(timedelta(hours=8))).isoformat(timespec="milliseconds")
    except (TypeError, ValueError):
        pass
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Flush AND fsync so a later network/API failure doesn't erase previous calls.
    with _LOCK:
        with LEDGER_PATH.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, default=str, separators=(",", ":")) + "\n")
            stream.flush()
            import os
            os.fsync(stream.fileno())
    if entry.get("event") in {"api_request_started", "api_request_completed", "api_request_failed",
                              "budget_blocked", "local_tool_executed", "local_review_blocked", "turn_finished"}:
        status = entry.get("error_kind") or entry.get("reason") or entry.get("stop_reason") or entry.get("message") or entry.get("result") or ""
        print("[CAVAI 0.7.9账本] {} {} turn={} request={} input={} output={} cost_CNY={} {}".format(
            entry.get("time_beijing", entry["time_utc"]), entry["event"], entry.get("turn_id", ""), entry.get("request_id", ""),
            entry.get("prompt_tokens", entry.get("estimated_input_tokens", "?")),
            entry.get("completion_tokens", "?"), entry.get("estimated_cost_cny", "?"),
            str(status)[:95]), flush=True)


def money_estimate(settings: Dict[str, Any], prompt: Optional[int], output: Optional[int], cached: Optional[int] = None) -> Optional[float]:
    """CNY / million tokens, configured by user; never invent a vendor price."""
    if prompt is None or output is None:
        return None
    ip = settings.get("price_input_cny_million")
    op = settings.get("price_output_cny_million")
    if ip is None or op is None:
        return None
    cached = min(int(cached or 0), prompt)
    cp = settings.get("price_cached_cny_million")
    if cp is None:
        cp = ip  # conservative estimate if the special cache discount is unspecified
    return round(((prompt - cached) * ip + cached * cp + output * op) / 1_000_000, 8)


def get_ledger_summary(limit: int = 60) -> Dict[str, Any]:
    latest = deque(maxlen=max(1, min(int(limit), 250)))
    completed, failed, blocked, pending = 0, 0, 0, set()
    prompt, completion, cost, unknown = 0, 0, 0.0, 0
    cached, uncached, cache_known, geometry_cache_hits = 0, 0, 0, 0
    if LEDGER_PATH.exists():
        with LEDGER_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                try:
                    x = json.loads(line)
                except ValueError:
                    continue
                latest.append(x)
                if x.get("event") == "api_request_started":
                    pending.add(x.get("request_id"))
                elif x.get("event") == "api_request_completed":
                    pending.discard(x.get("request_id"))
                    completed += 1
                    prompt += x.get("prompt_tokens") or 0
                    completion += x.get("completion_tokens") or 0
                    if x.get("cached_input_tokens") is not None:
                        cached += x["cached_input_tokens"]
                    if x.get("uncached_input_tokens") is not None:
                        uncached += x["uncached_input_tokens"]
                        cache_known += 1
                    value = x.get("estimated_cost_cny")
                    if value is None:
                        unknown += 1
                    else:
                        cost += value
                elif x.get("event") == "api_request_failed":
                    pending.discard(x.get("request_id"))
                    failed += 1
                    unknown += 1
                elif x.get("event") == "budget_blocked":
                    blocked += 1
                elif x.get("event") == "local_tool_executed" and x.get("from_disk_cache"):
                    geometry_cache_hits += 1
    return {
        "path": str(LEDGER_PATH), "all_time": {
            "completed_requests": completed, "failed_requests": failed,
            "blocked_before_send": blocked, "pending_or_interrupted": len(pending),
            "prompt_tokens_reported": prompt, "completion_tokens_reported": completion,
            "cached_input_tokens_reported": cached, "uncached_input_tokens_reported": uncached,
            "cache_usage_known_requests": cache_known,
            "cache_hit_rate": round(cached / prompt, 4) if prompt else None,
            "local_geometry_cache_hits": geometry_cache_hits,
            "known_portion_cost_cny": round(cost, 6), "unknown_cost_requests": unknown,
        }, "events": list(reversed(latest)),
        "disclaimer": "只记录本版本运行后的请求；API返回Token用量不等于实际账单。未知费用不能当成0，超时请求也可能被计费。",
    }
