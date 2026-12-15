"""Per-run, local-only observable operations. No SDK prompts, headers or hidden reasoning."""

from __future__ import annotations
import inspect
import json
import math
import re
import threading
import time
from functools import wraps
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "data" / "traces"
LOCK = threading.RLock()
ACTIVE = {}
SENSITIVE = re.compile(
    r"api[_-]?key|authorization|password|cookie|access_token|reasoning_content|^headers$|^instructions$|^system_prompt$",
    re.I,
)


def clean(obj, secret="", depth=0):
    if depth > 14:
        return "[层级过深]"
    if isinstance(obj, dict):
        return {
            str(k): clean(v, secret, depth + 1)
            for k, v in obj.items()
            if not SENSITIVE.search(str(k))
        }
    if isinstance(obj, (tuple, list)):
        return [clean(v, secret, depth + 1) for v in obj]
    if (
        obj is None
        or isinstance(obj, (bool, int))
        or isinstance(obj, float)
        and math.isfinite(obj)
    ):
        return obj
    s = str(obj)
    if secret:
        s = s.replace(secret, "[已隐藏]")
    return re.sub(
        r"(?i)Bearer\s+\S+|\bsk-[\w-]{8,}|(?:api[_-]?key|authorization|access_token|password)\s*[:=]\s*\S+",
        "[已隐藏]",
        s,
    )


def safe(value, key):
    try:
        obj = clean(value, key)
        raw = json.dumps(obj, ensure_ascii=False)
        if len(raw) > 18000:
            return {"truncated": True, "characters": len(raw), "preview": raw[:17500]}
        return obj
    except Exception:
        return "[无法显示该数据]"


def begin(uid, secret=""):
    if not uid or not re.fullmatch(r"[a-fA-F0-9]{16,64}", uid):
        return False
    with LOCK:
        if uid in ACTIVE or (ROOT / (uid + ".json")).exists():
            return False
        ACTIVE[uid] = dict(rows=[], rev=0, starts={}, key=secret)
        return True


def start(uid, kind, title, inputs=None, tool=""):
    with LOCK:
        run = ACTIVE.get(uid)
        if not run:
            return None
        idx = len(run["rows"]) + 1
        run["rev"] += 1
        run["starts"][idx] = time.monotonic()
        run["rows"].append(
            dict(
                id=idx,
                rev=run["rev"],
                kind=kind,
                title=clean(title, run["key"]),
                tool=tool,
                input=safe(inputs, run["key"]),
                status="running",
                at=time.time(),
            )
        )
        return idx


def end(uid, idx, output=None, status="ok", note=""):
    with LOCK:
        run = ACTIVE.get(uid)
        if not run or idx not in run["starts"]:
            return
        ms = round((time.monotonic() - run["starts"].pop(idx)) * 1000, 2)
        run["rev"] += 1
        run["rows"][idx - 1].update(
            rev=run["rev"],
            status=status,
            ms=ms,
            output=safe(output, run["key"]),
            note=clean(str(note)[:2000], run["key"]),
        )


def mark(uid, kind, title, inputs=None, output=None, status="ok", note=""):
    with LOCK:
        idx = start(uid, kind, title, inputs)
        if idx:
            end(uid, idx, output, status, note)
            ACTIVE[uid]["rows"][idx - 1].pop("ms", None)


def close(uid, reason=""):
    with LOCK:
        run = ACTIVE.get(uid)
        if not run:
            return
        for i in list(run["starts"]):
            end(
                uid,
                i,
                None,
                "error" if reason else "warning",
                reason or "步骤中断，未取得完整结果",
            )
        try:
            ROOT.mkdir(exist_ok=True, parents=True)
            tmp = ROOT / (uid + ".tmp")
            tmp.write_text(
                json.dumps(dict(rows=run["rows"], rev=run["rev"]), ensure_ascii=False),
                encoding="utf-8",
            )
            tmp.replace(ROOT / (uid + ".json"))
        except OSError:
            # Diagnostic storage must never trigger another paid request.
            return False
        finally:
            ACTIVE.pop(uid, None)
        return True


def snapshot(uid, after=0):
    if not re.fullmatch(r"[a-fA-F0-9]{16,64}", uid):
        return None
    with LOCK:
        data = ACTIVE.get(uid)
        if data is not None:
            return dict(
                done=False,
                rev=data["rev"],
                rows=[dict(r) for r in data["rows"] if r["rev"] > after],
            )
    try:
        data = json.loads((ROOT / (uid + ".json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return dict(
        done=True, rev=data["rev"], rows=[r for r in data["rows"] if r["rev"] > after]
    )


def observe_tool(box, fn):
    """Preserve the signature seen by Agents SDK, including async tools."""
    if box is None:
        return fn
    sig = inspect.signature(fn)

    def open_call(args, kw):
        bound = sig.bind(*args, **kw)
        bound.apply_defaults()
        uid = box.work.run_id
        return uid, start(uid, "tool", fn.__name__, dict(bound.arguments), fn.__name__)

    def complete(ticket, value):
        try:
            out = json.loads(value)
        except (TypeError, ValueError):
            out = value
        err = isinstance(out, dict) and out.get("error")
        msg = (out.get("message") or str(err)) if err else ""
        end(*ticket, out, "error" if err else "ok", msg)
        return value

    if inspect.iscoroutinefunction(fn):

        @wraps(fn)
        async def wrapped(*a, **kw):
            ticket = open_call(a, kw)
            try:
                return complete(ticket, await fn(*a, **kw))
            except BaseException as ex:
                end(*ticket, None, "error", type(ex).__name__ + " · " + str(ex))
                raise
    else:

        @wraps(fn)
        def wrapped(*a, **kw):
            ticket = open_call(a, kw)
            try:
                return complete(ticket, fn(*a, **kw))
            except BaseException as ex:
                end(*ticket, None, "error", type(ex).__name__ + " · " + str(ex))
                raise

    return wrapped
