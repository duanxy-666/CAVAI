# 提供 FastAPI 应用接口，协调文件上传、模型检查、评测、配置、进度及报告访问。
from __future__ import annotations

import json
import os
import re
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agent.sdk_agent import run_review, run_intent
from agent import live_progress,timeline
from agent.model_capabilities import detect_model_capabilities
from cad.format_router import inspect_model
from cad.evidence_store import save_inspection_evidence
from skills.registry import list_skills
from settings_store import get_llm_settings, save_llm_settings, public_settings, validate_limits, normalize_base_url
from agent.usage_ledger import get_ledger_summary, scrub
from agent import usage_ledger
import workspace_store as ws_store

load_dotenv()

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
REPORT_DIR = DATA_DIR / "reports"
FRONTEND_DIR = ROOT / "frontend"
STATIC_DIR = ROOT / "static"

for folder in (UPLOAD_DIR, REPORT_DIR):
    folder.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="CAVAI", version="1.1.8")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/frontend", StaticFiles(directory=str(FRONTEND_DIR)), name="frontend")

UPLOADS: Dict[str, Dict[str, Any]] = {}

ALLOWED_EXTENSIONS = {".catpart", ".catproduct", ".step", ".stp", ".stl", ".zip"}


class ChatRequest(BaseModel):
    session_id: Optional[str] = None
    message: str
    file_id: Optional[str] = None
    mode: str = "review"  # review / intent / continue (continue a previously saved Agent report)
    trace_id: Optional[str] = None  # Browser-generated UUID, local progress polling only


class SettingsRequest(BaseModel):
    base_url: str
    api_key: str = ""
    model: str
    api_format: str = "chat"
    model_profile: str = ""
    limits_enabled: bool = False
    staged_review_enabled: bool = False
    vision_mode: str = "auto"
    skill_online: bool = False
    context_window_tokens: int = 0
    max_output_tokens: int = 0
    max_requests: int = 8
    max_turn_est_tokens: int = 90000


class SettingsTestRequest(SettingsRequest):
    test_mode: str = "tools"


def safe_extract_zip(zip_path: Path, destination: Path) -> List[Path]:
    """Extract a user ZIP while rejecting path traversal entries."""
    extracted: List[Path] = []
    destination_resolved = destination.resolve()
    with zipfile.ZipFile(zip_path, "r") as archive:
        if len(archive.infolist())>5000 or sum(m.file_size for m in archive.infolist())>2*1024**3:
            raise HTTPException(status_code=413,detail="压缩包超过本机解压上限（5000 项或 2 GiB）。")
        for member in archive.infolist():
            if member.is_dir():
                continue
            target = (destination / member.filename).resolve()
            if destination_resolved not in target.parents and target != destination_resolved:
                raise HTTPException(status_code=400, detail="ZIP中包含不安全的路径，已拒绝解压。")
            archive.extract(member, destination)
            extracted.append(target)
    return extracted


@app.get("/", response_class=HTMLResponse)
@app.get("/advanced", response_class=HTMLResponse)
def home():
    return FileResponse(FRONTEND_DIR / "index.html", headers={"Cache-Control": "no-cache"})

@app.get("/settings", response_class=HTMLResponse)
def settings_page():
    return FileResponse(FRONTEND_DIR / "settings.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/traces/{trace_id}")
def trace_rows(trace_id: str, after: int=0):
    return timeline.snapshot(trace_id,after) or {"rows":[],"rev":0,"done":False,"missing":True}



@app.get("/api/health")
def health():
    from importlib.metadata import version, PackageNotFoundError
    try:
        sdk_version = version("openai-agents")
    except PackageNotFoundError:
        sdk_version = None
    return {
        "ok": True,
        "app": "CAVAI",
        "version": "1.1.8",
        "python_note": "Windows: CPython 3.9–3.12 x64; Python 3.9 uses OCP 7.7.2; openai-agents==0.8.4",
        "llm_configured": public_settings()["configured"],
        "llm_model": public_settings()["model"],
        "catia_adapter": "CATIA COM + OCP; STEP direct OCP; STL faceted solid",
        "agent_runtime": "OpenAI Agents SDK Runner",
        "agent_sdk_expected_version": "0.8.4",
        "agent_sdk_installed_version": sdk_version,
        "agent_sdk_installed": sdk_version is not None,
        "python_version": os.sys.version.split()[0],
        "pycatia_installed": __import__("importlib.util").util.find_spec("pycatia") is not None,
        "pywin32_installed": __import__("importlib.util").util.find_spec("win32com") is not None,
        "catia_available_check": "not_checked",
        "skills_count": len(list_skills())
    }


@app.get("/api/skills")
def get_skills():
    from skills.library import CapabilityLibrary
    lib=CapabilityLibrary()
    return {"skills":lib.usable(),"counts":lib.counts()}


@app.get("/api/capabilities")
def get_capabilities():
    from skills.library import CapabilityLibrary
    lib=CapabilityLibrary()
    disabled=lib.all("disabled")
    # Only user-facing metadata; no model, key or raw CAD is transmitted.
    skills=[dict(r,disabled=r["id"] in disabled) for r in lib.inventory()]
    experiences=list(lib.all("experience").values())
    return {"skills":skills,"counts":lib.counts(),"experiences":experiences,
            "usage":list(lib.all("usage").values())[-40:],
            "online_enabled":public_settings().get("skill_online",False)}


class CapabilityChange(BaseModel):
    identifier: str
    action: str
    reason: str=""


@app.post("/api/capabilities/skill")
def change_skill(request: CapabilityChange):
    from skills.library import CapabilityLibrary
    lib=CapabilityLibrary()
    try:
        if request.action=="disable":lib.disable(request.identifier,request.reason)
        elif request.action=="enable":
            if not any(r["id"]==request.identifier for r in lib.inventory()):
                raise ValueError("未知Skill")
            lib.enable(request.identifier)
        else:raise ValueError("未知操作")
    except (ValueError,KeyError) as exc:raise HTTPException(status_code=400,detail=str(exc))
    return {"ok":True}


@app.post("/api/capabilities/experience")
def review_experience(request: CapabilityChange):
    from skills.library import CapabilityLibrary
    from skills.experience import review
    try:
        row=review(CapabilityLibrary(),request.identifier,request.action,request.reason)
    except (ValueError,KeyError) as exc:raise HTTPException(status_code=400,detail=str(exc))
    return {"ok":True,"experience":row}


@app.get("/api/settings")
def get_settings():
    data=public_settings()
    from agent.model_capabilities import planning,lookup
    cfg=get_llm_settings()
    try:
        window,out,_,origin=planning(cfg)
        data.update(effective_context_tokens=window,effective_max_output_tokens=out,capacity_source=origin)
    except ValueError:
        data.update(effective_context_tokens=None,effective_max_output_tokens=None,capacity_source="unknown")
    data["model_capabilities"]=detect_model_capabilities(cfg["base_url"],cfg["model"],cfg.get("vision_mode","auto"),lookup(cfg))
    return data


@app.get("/api/model-catalog")
def model_catalog(refresh: bool = False, base_url: str = "", model: str = ""):
    from agent.model_capabilities import catalog_profiles,lookup,refresh_catalog
    warning=""
    if refresh:
        try:refresh_catalog()
        except Exception:warning="公开模型目录暂不可达，仍可使用本地档案或手动容量。"
    rows=sorted(catalog_profiles().values(),key=lambda r:r["profile"])
    return {"profiles":rows,"matched":lookup({"base_url":base_url,"model":model}),"warning":warning}


def _request_settings(request):
    existing=get_llm_settings()
    options=request.model_dump(exclude={"base_url","api_key","model","test_mode"})
    base=normalize_base_url(request.base_url)
    key=request.api_key.strip()
    if not key:
        if base!=existing["base_url"]:raise ValueError("更换API地址时请填写该供应商的Key")
        key=existing["api_key"]
    if not all((base,key,request.model.strip())):raise ValueError("请填写API地址、Key和模型ID")
    cfg={**existing,**options,"base_url":base,"api_key":key,"model":request.model.strip()}
    if (base,cfg["model"])!=(existing["base_url"],existing["model"]):
        for name in ("full_endpoint","proxy","max_tokens_field","_profile"):cfg.pop(name,None)
    validate_limits(cfg)
    return cfg,options


@app.post("/api/settings")
def update_settings(request: SettingsRequest):
    try:
        cfg,options=_request_settings(request)
        save_llm_settings(cfg["base_url"],cfg["api_key"],cfg["model"],**options)
    except ValueError as exc:
        raise HTTPException(status_code=400,detail=str(exc))
    return {"ok":True,"settings":public_settings()}


@app.post("/api/settings/test")
def test_settings(request: SettingsTestRequest):
    """Explicit paid diagnostic, maximum two requests, no CAD upload."""
    import asyncio
    from types import SimpleNamespace
    from agent.request_monitor import Meter
    from agent.sdk_agent import diagnose_sdk
    try:cfg,_=_request_settings(request)
    except ValueError as exc:raise HTTPException(status_code=400,detail=str(exc))
    if request.test_mode not in ("basic","tools"):raise HTTPException(status_code=400,detail="未知测试模式")
    rid=uuid.uuid4().hex;phase="connectivity_test_"+request.test_mode
    live_progress.begin(rid,"API诊断")
    probe=SimpleNamespace(run_id=rid,cache_hits=0,plan=[],coverage=lambda:{"read":0},received=lambda *args:None,revision=0)
    meter=Meter(cfg,probe,diagnostic=True);meter.start_phase(phase)
    usage_ledger.record({"event":"turn_started","turn_id":rid,"stage":phase,"model":cfg["model"],"api_format":cfg["api_format"]})
    try:
        ok,text=asyncio.run(diagnose_sdk(cfg,meter,request.test_mode))
        usage=meter.finish("completed" if ok else "incomplete")
        message=("短上下文工具闭环已验证" if ok and request.test_mode=="tools" else
                 "基础响应已验证" if ok else "未取得有效诊断结果，不能确认Agent可用")
        return {"ok":ok,"tool_calling_verified":ok if request.test_mode=="tools" else None,
                "usage":usage,"message":message+"；实际发送 {} 次请求，用量见账本。".format(usage["calls"])}
    except Exception as exc:
        reason=meter.reason(exc);usage=meter.finish("failed",reason)
        raise HTTPException(status_code=400,detail="API测试失败："+reason+"；实际发送 {} 次请求，详见账本。".format(usage["calls"]))


@app.get("/api/usage/summary")
def usage_summary(limit: int = 70):
    return get_ledger_summary(limit=limit)


@app.get("/api/usage/download")
def usage_download():
    ledger = usage_ledger.LEDGER_PATH
    if not ledger.exists():
        raise HTTPException(status_code=404, detail="还没有产生API调用日志。")
    return FileResponse(ledger, media_type="application/x-ndjson", filename="CAVAI_1.1.8_Token_Ledger.jsonl")


@app.get("/api/reports/{report_id}/download")
def download_report(report_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}", report_id):
        raise HTTPException(status_code=400, detail="无效报告ID")
    report_path = REPORT_DIR / (report_id + ".json")
    if not report_path.is_file():
        raise HTTPException(status_code=404, detail="报告不存在。")
    return FileResponse(
        report_path,
        media_type="application/json",
        filename="CAVAI_Report_{}.json".format(report_id[:8])
    )


@app.get("/api/reports/{report_id}/download/markdown")
def download_markdown_report(report_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}", report_id):
        raise HTTPException(status_code=400, detail="无效报告ID")
    target = REPORT_DIR / f"{report_id}.md"
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Agent Markdown报告不存在")
    return FileResponse(target, media_type="text/markdown; charset=utf-8",
                        filename=f"CAVAI_Agent_Report_{report_id[:8]}.md")


@app.get("/api/reports/{report_id}/download/html")
def download_html_report(report_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}",report_id):
        raise HTTPException(status_code=400,detail="无效报告ID")
    target=REPORT_DIR/(report_id+".html")
    if not target.is_file():raise HTTPException(status_code=404,detail="此报告没有HTML版本")
    return FileResponse(target,media_type="text/html; charset=utf-8",
                        filename=f"CAVAI_Report_{report_id[:8]}.html")


@app.get("/api/reports/{report_id}/download/original")
def download_original_report(report_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}",report_id):
        raise HTTPException(status_code=400,detail="无效报告ID")
    target=REPORT_DIR/(report_id+".original.md")
    if target.is_file():
        return FileResponse(target,media_type="text/markdown; charset=utf-8",
                            filename=f"CAVAI_Original_{report_id[:8]}.md")
    # Older saved report formats remain readable without embedding old source code.
    source=REPORT_DIR/(report_id+".json")
    if source.is_file():
        value=json.loads(source.read_text("utf8")).get("model_markdown_original")
        if isinstance(value,str) and value:
            return Response(value,media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition":f'attachment; filename="CAVAI_Original_{report_id[:8]}.md"'})
    raise HTTPException(status_code=404,detail="原始模型正文不存在")


def _get_upload(file_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Recover uploaded CAD file after process restart, without network access."""
    if not file_id or not ws_store.valid_id(file_id):
        return None
    cached = UPLOADS.get(file_id)
    if cached is not None:
        return cached
    restored = ws_store.load_upload(file_id)
    if restored is not None:
        UPLOADS[file_id] = restored
    return restored


@app.get('/api/history')
def list_review_history(limit: int = 80):
    """Pure local filesystem operation; this must never call the model API."""
    return {'items': ws_store.list_workspaces(limit)}


@app.get('/api/history/{session_id}')
def read_review_history(session_id: str):
    snapshot = ws_store.get_workspace(session_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail='找不到本地评测历史')
    upload = _get_upload(snapshot.get('file_id'))
    if upload is not None:
        # Geometry preview is from an already generated image; never re-run CAD on opening history.
        snapshot['model_available'] = True
        snapshot['preview_url'] = ('/api/models/{}/preview'.format(snapshot['file_id'])
                                   if upload.get('auto_view_path') else None)
        snapshot['model_size'] = upload.get('size', 0)
    else:
        snapshot['model_available'] = False
        snapshot['preview_url'] = None
    return snapshot


@app.post("/api/models/{file_id}/view")
async def upload_model_view(file_id: str, file: UploadFile = File(...)):
    """Optional local screenshot. Never sent by default; only with verified vision provider."""
    upload = _get_upload(file_id)
    if upload is None:
        raise HTTPException(status_code=404, detail="模型不存在")
    if Path(file.filename or '').suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp'}:
        raise HTTPException(status_code=400, detail="仅支持PNG/JPG/WebP视图")
    raw = await file.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="视图超过4MB")
    try:
        from PIL import Image
        from io import BytesIO
        im = Image.open(BytesIO(raw))
        im.verify()
        im = Image.open(BytesIO(raw)).convert('RGB')
        im.thumbnail((720, 720))
        out = Path(upload['original_path']).parent / 'cad_view_preview.jpg'
        im.save(out, format='JPEG', quality=68, optimize=True)
        upload['view_path'] = str(out)
        ws_store.save_upload(upload)
    except Exception:
        raise HTTPException(status_code=400, detail="无法读取视图图像")
    caps = detect_model_capabilities(get_llm_settings()['base_url'], get_llm_settings()['model'],get_llm_settings().get('vision_mode','auto'))
    return {'ok': True, 'stored_locally': True,
            'vision_usable': caps['vision'], 'capability_status': caps['status'],
            'note': '识别用途或评测时，对已确认视觉能力的模型进行单次视图观察，随后仅传文本摘要；不发送原始CAD文件。'}


@app.post("/api/upload")
async def upload_model(file: UploadFile = File(...)):
    filename = Path(file.filename or "uploaded_model").name
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="目前支持 .CATPart、.CATProduct、.STEP/.STP、.STL 和包含模型的 .ZIP。"
        )

    file_id = uuid.uuid4().hex
    session_dir = UPLOAD_DIR / file_id
    session_dir.mkdir(parents=True, exist_ok=True)
    target = session_dir / filename

    size = 0
    with target.open("wb") as out:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > 500 * 1024 * 1024:
                shutil.rmtree(session_dir, ignore_errors=True)
                raise HTTPException(status_code=413, detail="文件超过500MB限制。")
            out.write(chunk)

    extracted_files: List[str] = []
    primary_document: Optional[Path] = None

    if suffix == ".zip":
        try:
            extracted = safe_extract_zip(target, session_dir / "extracted")
        except zipfile.BadZipFile:
            shutil.rmtree(session_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail="上传文件不是有效ZIP。")
        cad_files = [p for p in extracted if p.suffix.lower() in ws_store.CAD_SUFFIXES]
        products = [p for p in cad_files if p.suffix.lower() == ".catproduct"]
        primary_document = products[0] if products else (cad_files[0] if cad_files else None)
        extracted_files = [str(p.relative_to(session_dir)) for p in cad_files]
    else:
        primary_document = target

    if primary_document is None:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail="ZIP中没有找到CATPart、CATProduct、STEP 或 STL 文件。")

    UPLOADS[file_id] = {
        "file_id": file_id,
        "filename": filename,
        "path": str(primary_document),
        "original_path": str(target),
        "extension": primary_document.suffix.lower(),
        "size": size,
        "extracted_files": extracted_files,
    }

    ws_store.save_upload(UPLOADS[file_id])

    return {
        "file_id": file_id,
        "filename": filename,
        "size": size,
        "model_type": primary_document.suffix.lower().lstrip(".").upper(),
        "primary_document": primary_document.name,
        "extracted_cad_files": extracted_files,
        "message": "文件已接收；CATPart/CATProduct由本机CATIA解析，STEP由本地OCP直接解析。"
    }


def _brief_inspection(inspection: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not inspection:
        return None
    geo = inspection.get("geometry") or {}
    keys = ("status", "solid_count", "face_count", "edge_count", "hole_candidate_count",
            "catia_body_count", "error", "face_type_counts", "cylindrical_face_counts", "extraction", "local_rules")
    summary = {k: geo[k] for k in keys if k in geo} if geo else None
    if summary is not None:
        graph = geo.get('feature_graph') or {}
        summary['structure_feature_count'] = graph.get('feature_count', 0)
        summary['structure_relation_count'] = graph.get('relation_count', 0)
        summary['auto_view_available'] = (geo.get('preview') or {}).get('status') == 'ok'
    return {
        "status": inspection.get("status"),
        "error": inspection.get("error"),
        "document_type": inspection.get("document_type"),
        "geometry": summary,
    }


def _ensure_model_inspection(upload: Dict[str, Any]) -> Dict[str, Any]:
    """Run expensive local CAD inspection once; never call an external model API."""
    from agent.review_work import file_hash
    source_hash=file_hash(upload.get("path"))
    from cad.format_router import measurement_path
    cad_path=Path(upload["path"])
    spatial_path=measurement_path(cad_path)
    spatial_hash=file_hash(spatial_path)
    identity=(source_hash,spatial_hash)
    if "inspection" in upload and upload.get("_inspection_identity")!=identity:
        upload.pop("inspection",None)
    if 'inspection' not in upload:
        cached = ws_store.load_cached_inspection(upload)
        if cached is not None and (cached.get("geometry") or {}).get("measurement_source_sha256")!=spatial_hash:
            cached=None
        if cached is not None and not spatial_hash:
            cached=None
        if cached is not None:
            upload['inspection'] = cached
        else:
            upload['inspection'] = inspect_model(upload['path'])
            spatial_hash=file_hash(spatial_path)
            (upload['inspection'].get("geometry") or {})["measurement_source_sha256"]=spatial_hash
        upload["_inspection_identity"]=(source_hash,spatial_hash)
        if cached is None:
            try:
                upload['evidence_path'] = str(save_inspection_evidence(
                    upload['file_id'], upload['path'], upload['inspection']))
            except (OSError, ValueError) as exc:
                upload['evidence_save_error'] = str(exc)[:250]
    inspection = upload['inspection']
    geometry = (inspection or {}).get('geometry') or {}
    preview = geometry.get('preview') or {}
    if preview.get('status') == 'ok':
        path = Path(preview.get('preview_path') or '')
        local_home = Path(upload['path']).resolve().parent
        if path.is_file() and path.resolve().parent == local_home:
            upload['auto_view_path'] = str(path)
        else:
            local_view = local_home / (Path(upload['path']).stem + '_four_views.jpg')
            if local_view.is_file():
                upload['auto_view_path'] = str(local_view)
    return inspection


@app.get('/api/models/{file_id}/summary')
def get_model_local_summary(file_id: str):
    """Free local preview: no API key, no network and zero Token charges."""
    upload = _get_upload(file_id)
    if not upload:
        raise HTTPException(status_code=404, detail='模型文件不存在')
    inspection = _ensure_model_inspection(upload)
    return {'file_id': file_id, 'inspection': _brief_inspection(inspection),
            'preview_url': ('/api/models/{}/preview'.format(file_id)
                            if upload.get('auto_view_path') else None),
            'note': '仅本地CATIA/OCP解析与结构关系分组，不调用收费API。'}


@app.post("/api/runs/{trace_id}/stop")
def stop_review(trace_id: str):
    if not live_progress.valid_id(trace_id) or not live_progress.request_stop(trace_id):
        raise HTTPException(status_code=409, detail="当前评测已结束或未找到")
    return {"accepted": True, "note": "停止本地运行；已发出请求仍可能由服务商计费"}


@app.get("/api/runs/{trace_id}/stage")
def download_stage(trace_id: str):
    from agent.review_work import STAGE_DIR
    if not live_progress.valid_id(trace_id):
        raise HTTPException(status_code=404, detail="无效运行ID")
    path=STAGE_DIR/(trace_id+".md")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="尚无实际阶段输出")
    return FileResponse(path, media_type="text/markdown; charset=utf-8", filename="CAVAI_stage_"+trace_id+".md")


@app.get("/api/runs/{trace_id}/result")
def get_run_result(trace_id: str):
    result=live_progress.result(trace_id)
    if result is None:raise HTTPException(status_code=404,detail="本轮终态结果尚未发布")
    return result


@app.get("/api/runs/{trace_id}/events")
def read_run_events(trace_id: str):
    """Local read-only execution trace, never a provider API request."""
    snapshot = live_progress.snapshot(trace_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="找不到本次分析记录")
    return snapshot


@app.post("/api/chat")
def chat(request: ChatRequest):
    """Per-model review workspace; continuation and history are local-first."""
    if len(request.message)>24000:
        raise HTTPException(status_code=400,detail='需求超过24000字符，请分次补充；不会静默截断。')
    if request.mode not in {'review', 'intent', 'continue'}:
        raise HTTPException(status_code=400, detail='仅支持识别用途、首次评测、继续评测')
    trace_id = request.trace_id or uuid.uuid4().hex
    if not live_progress.valid_id(trace_id):
        raise HTTPException(status_code=400, detail='无效本地追踪ID')
    if request.session_id and not ws_store.valid_id(request.session_id):
        raise HTTPException(status_code=400, detail='无效会话ID')

    session = ws_store.get_workspace(request.session_id) if request.session_id else None
    if request.session_id and not session:
        raise HTTPException(status_code=404, detail='历史会话不存在，请从评测历史重新选择')
    file_id = request.file_id or (session.get('file_id') if session else None)
    if session and request.file_id and request.file_id != session.get('file_id'):
        raise HTTPException(status_code=409, detail='当前会话绑定的是另一份模型，请新建评测后上传')
    upload = _get_upload(file_id) if file_id else None
    if not upload:
        if request.file_id or session:
            raise HTTPException(status_code=404, detail='模型文件不存在。请上传模型，或从评测历史恢复包含模型的会话')
        # Preserve the 0.1.13 zero-fee local block for a missing model.
        result = run_review(message=request.message, history=[], upload=None, inspection=None,
                            trace_id=trace_id)
        return {'session_id': None, 'trace_id': trace_id, 'reply': result['reply'],
                'inspection': None, 'report': None, 'report_id': None,
                'report_download_url': None, 'tool_trace': [], 'loaded_skills': [],
                'provider': result.get('provider'), 'usage': result.get('usage')}

    if session is None:
        if request.mode == 'continue':
            raise HTTPException(status_code=409, detail='首次评测尚未完成，不能续评')
        session = ws_store.create_workspace(file_id, upload.get('filename', 'CAD模型'))
    session_id = session['session_id']
    if request.mode == 'continue' and not session.get('reports'):
        raise HTTPException(status_code=409, detail='尚无上一版报告，请先完成首次评测')
    if not ws_store.begin_session_run(session_id):
        raise HTTPException(status_code=409, detail='此会话正在评测中，已阻止重复付费请求')

    trace_open=False
    try:
        if not ws_store.claim_trace(trace_id,session_id):
            raise HTTPException(status_code=409,detail='该评测请求已提交，已阻止重复调用API。')
        trace_open=timeline.begin(trace_id,get_llm_settings().get("api_key",""))
        if not trace_open:
            raise HTTPException(409,detail="追踪 ID 已使用")
        timeline.mark(trace_id,"start","读取评审任务",dict(file_id=file_id,mode=request.mode,message=request.message),dict(session_id=session_id),note=upload.get("filename",""))
        live_progress.begin(trace_id, '已收到本次识别/续评任务' if request.mode == 'continue' else '已收到本次识别/评测任务')
        if 'inspection' not in upload:
            live_progress.event(trace_id, 'cad', '检查本机模型几何缓存', '优先使用既有B-Rep证据，避免重复解析或重新上传')
        span=timeline.start(trace_id,"cad","获取 CAD 几何",dict(file_id=file_id,cached="inspection" in upload))
        inspection = _ensure_model_inspection(upload)
        timeline.end(trace_id,span,_brief_inspection(inspection),"ok" if (inspection.get("geometry") or {}).get("status")=="ok" else "error",inspection.get("error") or "")
        geometry = (inspection or {}).get('geometry') or {}
        if inspection.get('status') == 'ok' and geometry.get('status') == 'ok':
            live_progress.event(trace_id, 'cad', '本地几何解析完成 · 已就绪',
                                'Solid {} · Face {} · Edge {} · 孔候选 {}'.format(
                                    geometry.get('solid_count', '?'), geometry.get('face_count', '?'),
                                    geometry.get('edge_count', '?'), geometry.get('hole_candidate_count', '?')))
        else:
            live_progress.event(trace_id, 'error', 'CAD几何尚未成功解析', '评测将阻止收费请求')

        history = [{'role': m.get('role'), 'content': m.get('content', '')}
                   for m in (session.get('messages') or [])[-16:]
                   if m.get('role') in {'user', 'assistant'}]
        continuation = ws_store.concise_report_context(session) if request.mode == 'continue' else None
        if request.mode == 'continue' and not continuation:
            raise HTTPException(status_code=409, detail='上一版报告丢失或损坏；不能盲目续评')
        version = len(session.get('reports') or []) + 1
        parent = session.get('current_report_id') if request.mode == 'continue' else None
        prior_state=session.get('engineering_state') or {}
        if continuation is not None:
            continuation['workspace_id']=session_id
        if request.mode == 'intent':
            result = run_intent(request.message, upload, inspection, trace_id=trace_id)
        elif request.mode == 'continue':
            result = run_review(message=request.message, history=history,
                                upload=upload, inspection=inspection, trace_id=trace_id,
                                report_context=continuation)
        else:
            result = run_review(message=request.message, history=history, upload=upload,
                                inspection=inspection, trace_id=trace_id,
                                report_context={'engineering_state':prior_state,'workspace_id':session_id})

        history_error = None
        if result.get('report_id') and ws_store.valid_id(result['report_id']):
            # A generated Agent report must remain deliverable even if writing
            # history metadata fails. It can be imported into history later.
            try:
                ws_store.annotate_report(result['report_id'], session_id, version, parent,
                                         request.message, request.mode)
                result['report'] = ws_store.load_report(result['report_id'])
            except FileNotFoundError:
                # Compatibility with purely synthetic unit-test responses.
                pass
            except (OSError, ValueError) as exc:
                history_error = '报告版本元数据保存失败：' + str(exc)[:150]
        try:
            new_session = ws_store.save_turn(session_id, request.mode, request.message,
                                             result, version, parent)
        except (OSError, ValueError) as exc:
            # Never hide a paid Agent report behind a local history write error.
            history_error = '本地评测历史保存失败：' + str(exc)[:150]
            new_session = session
        try:
            if upload.get('vision_observations'):
                ws_store.save_upload(upload)
        except (OSError, ValueError) as exc:
            history_error = (history_error or '模型图片观察缓存保存失败：' + str(exc)[:150])
        response_payload = {
            'session_id': session_id, 'trace_id': trace_id,
            'reply': result.get('reply'), 'inspection': _brief_inspection(inspection),
            'provider': result.get('provider', 'local_cad_review'),
            'tool_trace': result.get('tool_trace', []),
            'task_state': result.get('task_state'),
            'review_result':result.get('review_result'),
            'loaded_skills': result.get('loaded_skills', []),
            'evidence_saved_locally': bool(upload.get('evidence_path')),
            'evidence_save_error': upload.get('evidence_save_error'),
            'vision_capability': detect_model_capabilities(get_llm_settings()['base_url'], get_llm_settings()['model'],get_llm_settings().get('vision_mode','auto')),
            'report': result.get('report'),
            'report_id': result.get('report_id'),
            'report_version': version if result.get('report_id') else None,
            'report_download_url': result.get('report_download_url'),
            'report_versions': new_session.get('reports', []),
            'history_save_error': history_error,
            'resume_goal': ((new_session.get('engineering_state') or {}).get('review_goal','')
                            if (new_session.get('engineering_state') or {}).get('stop_reason') else ''),
            'mode': request.mode, 'turn_id': result.get('turn_id'), 'usage': result.get('usage'),
        }
        final_status=(result.get('usage') or {}).get('status')
        stopped=live_progress.stop_requested(trace_id) and final_status!="completed"
        timeline.mark(trace_id,"finish","已停止评审" if stopped else {"completed":"本轮评审完成","partial":"部分完成","incomplete":"本轮未完成"}.get(final_status,"评审中止"),
            output=dict(usage=result.get("usage"),report_id=result.get("report_id")),
            status="stopped" if stopped else "ok" if final_status=="completed" else "warning" if final_status in ("partial","incomplete") else "error",
            note=(result.get('usage') or {}).get('stop_reason') or str(result.get('reply') or '')[:220])
        trace_open=False
        if not timeline.close(trace_id):
            response_payload["trace_error"]="未能保存执行记录，请检查磁盘及目录权限"
        live_progress.set_result(trace_id,response_payload)
        if final_status=='completed':
            live_progress.finish(trace_id,'completed','评测运行结束，结果已保存')
        elif final_status=='partial':
            live_progress.finish(trace_id,'partial','本轮已结束；报告标明未验证范围')
        elif final_status=='incomplete':
            live_progress.finish(trace_id,'incomplete','运行已结束；实际阶段成果已保存')
        else:
            live_progress.finish(trace_id,'failed',(result.get('usage') or {}).get('stop_reason') or str(result.get('reply') or '本轮未完成')[:180])
        return response_payload
    except HTTPException:
        live_progress.finish(trace_id, 'failed', '续评准备失败，没有发送请求')
        raise
    except Exception as exc:
        reason = scrub(type(exc).__name__+': '+str(exc),get_llm_settings().get('api_key',''))[:200]
        usage_ledger.record({'event':'local_review_blocked','turn_id':trace_id,'reason':reason})
        live_progress.finish(trace_id, 'failed', reason)
        raise HTTPException(status_code=500, detail='本地会话处理失败：'+reason)
    finally:
        if trace_open:timeline.close(trace_id,"评审意外中断")
        ws_store.end_session_run(session_id)


@app.get('/api/models/{file_id}/preview')
def get_model_preview(file_id: str):
    """Local-only four-view image generated from the uploaded CAD geometry."""
    upload = _get_upload(file_id)
    if upload is None:
        raise HTTPException(status_code=404, detail='找不到上传模型')
    preview = Path(upload.get('auto_view_path') or '')
    if not preview.is_file() or preview.resolve().parent != Path(upload['path']).resolve().parent:
        raise HTTPException(status_code=404, detail='尚未成功生成模型四视图')
    return FileResponse(preview, media_type='image/jpeg', filename='CAVAI_CAD_Four_Views.jpg')


@app.get("/api/models/{file_id}/mesh")
def get_model_mesh(file_id: str):
    from agent.review_work import file_hash
    from cad.format_router import measurement_path
    from cad.model_views import face_mesh
    upload=_get_upload(file_id)
    if not upload:
        raise HTTPException(404,"模型文件不存在")
    inspection=_ensure_model_inspection(upload)
    geometry=inspection.get("geometry") or {}
    if geometry.get("status")!="ok":
        raise HTTPException(422,geometry.get("error") or "模型几何未解析")
    path=measurement_path(upload["path"])
    sha=file_hash(path)
    if not sha or sha!=geometry.get("measurement_source_sha256"):
        raise HTTPException(409,"几何源已改变，请重新打开模型")
    try:
        payload=face_mesh(path)
    except (OSError,ValueError,RuntimeError) as exc:
        raise HTTPException(422,str(exc)[:220]) from exc
    if file_hash(path)!=sha:
        raise HTTPException(409,"生成视图时几何源发生变化")
    return {**payload,"sha":sha,"preview_available":bool(upload.get("auto_view_path"))}


@app.get("/api/models/{file_id}/geometry")
def get_model_geometry(file_id: str, summary: bool = False):
    upload = _get_upload(file_id)
    if not upload:
        raise HTTPException(status_code=404, detail="找不到上传模型，请重新上传。")
    inspection = _ensure_model_inspection(upload)
    geometry = inspection.get("geometry") if inspection else None
    if not geometry:
        raise HTTPException(status_code=404, detail="当前模型没有几何解析结果。")
    if geometry.get("status") != "ok":
        raise HTTPException(status_code=409, detail=geometry.get("error", "B-Rep解析未完成。"))
    if summary:
        keys=("solid_count","face_count","edge_count","hole_candidate_count","bounding_box_mm",
              "face_type_counts","extraction","local_rules")
        result={k:geometry[k] for k in keys if k in geometry}
        graph=geometry.get("feature_graph") or {}
        result["feature_graph"]={k:graph[k] for k in ("feature_count","relation_count") if k in graph}
        return result
    return geometry


@app.get("/api/models/{file_id}/geometry/fidelity")
@app.get("/api/models/{file_id}/geometry/download")
def get_model_fidelity_json(file_id: str):
    """Download the same structured data used by the SDK; old URL is an alias."""
    upload = _get_upload(file_id)
    if not upload:
        raise HTTPException(status_code=404, detail="找不到上传模型，请重新上传。")
    inspection = _ensure_model_inspection(upload)
    if (inspection.get("geometry") or {}).get("status") != "ok":
        raise HTTPException(status_code=409, detail="CAD几何尚未解析")
    from cad.structured_geometry import packet, encode
    return Response(content=encode(packet(inspection)),media_type="application/json",
                    headers={"Content-Disposition":'attachment; filename="CAVAI_geometry.json"'})


@app.get("/api/reports/{report_id}")
def get_report(report_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}", report_id):
        raise HTTPException(status_code=400,detail="无效报告ID")
    path = REPORT_DIR / f"{report_id}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="报告不存在。")
    return json.loads(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=False)
