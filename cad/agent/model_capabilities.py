# 读取模型能力目录和手动容量配置，计算模型输入输出规划预算。
"""Model metadata, independent of the engineering scheduler.

The public Models.dev v1 catalog (MIT) is consumed as data, not executable code.
Exact IDs only; a relay alias may select an explicit catalog profile.  A catalog
limit is a planning assumption, not proof of the relay's actual serving limit.
No model inference is used to discover capacities.
"""
from functools import lru_cache
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

ROOT=Path(__file__).resolve().parent.parent
CATALOG_CACHE=ROOT/"data"/"model_catalog.json"
CATALOG_SEED=Path(__file__).with_name("model_catalog_seed.json")
CATALOG_URL="https://models.dev/api.json"
MAX_CATALOG_BYTES=24*1024*1024


def _host(url):
    try:return (urlsplit(url or "").hostname or "").lower()
    except (ValueError,TypeError,AttributeError):return ""


def _positive(value):
    return value if type(value) is int and 0<value<=10000000 else None


@lru_cache(maxsize=4)
def _read_catalog(path,mtime):
    try:
        if Path(path).stat().st_size>MAX_CATALOG_BYTES:return {}
        data=json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError):return {}


def _catalog(path):
    try:return _read_catalog(str(path),path.stat().st_mtime_ns)
    except OSError:return {}


def refresh_catalog(transport=None):
    """Public GET only: no credentials, CAD data, model ID or prompt sent."""
    import httpx
    with httpx.Client(timeout=8.0,follow_redirects=False,transport=transport) as client:
        with client.stream("GET",CATALOG_URL) as response:
            response.raise_for_status()
            chunks=[];total=0
            for chunk in response.iter_bytes():
                total+=len(chunk)
                if total>MAX_CATALOG_BYTES:raise ValueError("模型目录过大")
                chunks.append(chunk)
    raw=b"".join(chunks);data=json.loads(raw)
    if not isinstance(data,dict) or not any(isinstance(v,dict) and isinstance(v.get("models"),dict) for v in data.values()):
        raise ValueError("模型目录格式无效")
    CATALOG_CACHE.parent.mkdir(parents=True,exist_ok=True)
    tmp=CATALOG_CACHE.with_name(CATALOG_CACHE.name+"."+str(os.getpid())+".tmp")
    try:
        tmp.write_bytes(raw);tmp.replace(CATALOG_CACHE)
    finally:
        if tmp.exists():tmp.unlink()
    _read_catalog.cache_clear()


def _rows(catalog,source):
    for provider,p in catalog.items():
        if not isinstance(p,dict) or not isinstance(p.get("models"),dict):continue
        for model,m in p["models"].items():
            if not isinstance(m,dict):continue
            limit=m.get("limit")
            if not isinstance(limit,dict):continue
            context=_positive(limit.get("context"));output=_positive(limit.get("output"))
            if not context or not output or output>=context:continue
            modalities=m.get("modalities") or {}
            modalities=modalities.get("input",[]) if isinstance(modalities,dict) else []
            if not isinstance(modalities,list):modalities=[]
            yield {"profile":provider+"/"+model,"id":model,"host":_host(p.get("api")),
                "context":context,"output":output,"input":_positive(limit.get("input")),
                "vision":any(x=="image" or str(x).startswith("image/") for x in modalities),
                "tools":m.get("tool_call") if type(m.get("tool_call")) is bool else None,
                "source":m.get("source") or source}


def catalog_profiles():
    rows={r["profile"]:r for r in _rows(_catalog(CATALOG_SEED),"models.dev seed")}
    rows.update({r["profile"]:r for r in _rows(_catalog(CATALOG_CACHE),CATALOG_URL)})
    return rows

def lookup(settings):
    if "_profile" in settings:return settings["_profile"]
    rows=catalog_profiles()
    requested=str(settings.get("model_profile") or "").strip()
    name=str(settings.get("model") or "").strip()
    if requested:return rows.get(requested)
    host=_host(settings.get("base_url"))
    exact=[r for r in rows.values() if r["id"]==name]
    local=[r for r in exact if r["host"]==host and host]
    if len(local)==1:return local[0]
    # Full provider/model IDs are useful for gateways; bare ambiguous IDs
    # are never resolved by arbitrary minimum/maximum or substring matching.
    if name in rows:return rows[name]
    candidates=local or exact
    if candidates and len({(r["context"],r["output"],r["input"]) for r in candidates})==1:
        return sorted(candidates,key=lambda r:r["profile"])[0]
    return None


def resolve_model_settings(settings,fetch=False):
    """Freeze one profile per review; no metadata lookup inside an Agent round."""
    cfg=dict(settings)
    profile=lookup(cfg)
    if fetch and not profile and not (cfg.get("context_window_tokens") and cfg.get("max_output_tokens")):
        try:refresh_catalog()
        except Exception:pass  # unavailable public catalog is not a paid request
        profile=lookup(cfg)
    cfg["_profile"]=profile
    # Validate before any geometry window or paid request is scheduled.
    planning(cfg)
    return cfg


# Official non-thinking request default (not the maximum model output).
# https://api-docs.deepseek.com/api/create-chat-completion/
DEEPSEEK_REQUEST_OUTPUT = 8192
_DEEPSEEK_IDS = frozenset({
    "deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro",
    "deepseek-v4.1-flash", "deepseek-b-v4.1-flash",
    "deepseek-ai/deepseek-v4.1-flash", "deepseek-ai/deepseek-v4-flash",
    "deepseek-ai/deepseek-v4-pro",
})

def deepseek_profile(settings, profile=None):
    p = profile if profile is not None else (lookup(settings) or {})
    # An explicitly selected non-DeepSeek profile takes precedence.
    if settings.get("model_profile"):
        return bool(p.get("profile", "").startswith("deepseek/") or
                    str(p.get("id", "")).lower() in _DEEPSEEK_IDS)
    return bool(p.get("profile", "").startswith("deepseek/") or
                str(p.get("id", "")).lower() in _DEEPSEEK_IDS or
                str(settings.get("model", "")).lower() in _DEEPSEEK_IDS)


def planning(settings):
    p=lookup(settings) or {}
    window=_positive(settings.get("context_window_tokens")) or p.get("context")
    cap=_positive(settings.get("max_output_tokens")) or p.get("output")
    if not window or not cap:
        raise ValueError("未取得该模型的容量信息。请在API设置中手动填写实际上下文及单次输出容量，或选择对应的公开模型档案；不会按未知模型自动切出大量窗口。")
    explicit=settings.get("max_output_tokens") or 0
    out=explicit or (min(cap, DEEPSEEK_REQUEST_OUTPUT) if deepseek_profile(settings,p) else cap)
    if out<1 or window-out<1:
        raise ValueError("模型输出容量必须大于0，并且必须为输入保留正数容量")
    # A user-provided context is an explicit serving-limit override.
    available=window-out
    if not settings.get("context_window_tokens") and p.get("input"):
        available=min(available,p["input"])
    origin="user_configured" if settings.get("context_window_tokens") else "models_dev_planning_assumption"
    return window,out,available,origin


def detect_model_capabilities(base_url,model,vision_mode="auto",profile=None):
    p=profile or lookup({"base_url":base_url,"model":model})
    if vision_mode in ("text","vision"):
        return {"vision":vision_mode=="vision","status":"user_configured","reason":"按用户配置","tools":(p or {}).get("tools")}
    # Auto-image only for a known endpoint with matching model metadata.
    # Relays may not implement image transport even for a multimodal model.
    known=bool(p and p.get("host") and p["host"]==_host(base_url))
    return {"vision":bool(known and p.get("vision")),"status":"catalog" if known else "unknown",
            "reason":"公开模型目录；实际线路能力须验证" if known else "中转线路图像能力未确认，使用精确文本几何",
            "tools":p.get("tools") if known else None}
