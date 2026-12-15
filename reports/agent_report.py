# 保存已登记工程判断、证据及实际模型原文，生成 HTML、Markdown 和 JSON 报告文件。
"""Save the actual registered engineering work in a readable report.

The API-visible original is an audit artifact, never the default user report.
No second model call is used for typography, ordering or rendering.
"""
from __future__ import annotations
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict
from reports.store import REPORT_DIR
from reports.output_engineering import make_document,markdown as render_markdown,render_html

def save_agent_markdown(*, markdown: str, filename: str, file_id: str,
                        model_id: str, loaded_skills: list, tool_trace: list,
                        geometry_fact_ids: list, usage: dict, status: str = 'completed',
                        task_state: dict = None, geometry_partition_state: dict = None,
                        review_context: dict = None, evidence: dict = None,
                        skill_records: dict = None, goal: str="", preview_path=None,
                        requirement_ledger=None) -> Dict[str, Any]:
    original=(markdown or "").strip()
    if not original and status!="partial":raise ValueError("模型没有实际返回正文，不能生成完整报告")
    rows=(task_state or {}).get("findings") or []
    context=review_context or {}
    facts=evidence or {}
    doc=make_document(filename=filename,model_id=model_id,goal=goal,context=context,
        rows=rows,evidence=facts,skills=skill_records or {},coverage=geometry_partition_state or {},
        status=status,stop_reason=usage.get("stop_reason",""))
    ident=uuid.uuid4().hex
    content=render_markdown(doc)
    requirements=[{"requirement":f["condition"],"status":{"supported":"pass","contradicted":"fail",
        "insufficient":"not_checked","not_applicable":"not_applicable"}[f["status"]],
        "evidence":", ".join(f["evidence_ids"]),"reasoning":f["reasoning"],
        "source_requirement_ids":f.get("requirement_ids",[])}
        for f in rows if f["basis"]=="user_requirement" and f.get("finding_kind","necessary_condition")=="necessary_condition"]
    findings=[{"title":f["title"],"severity":f.get("severity","unspecified"),
        "detail":f["reasoning"]+"；"+f["consequence"],"status":f["status"],"basis":f["basis"],
        "evidence_ids":f["evidence_ids"],"dimension":f.get("dimension","function"),
        "finding_kind":f.get("finding_kind","necessary_condition")} for f in rows
        if f["status"] in ("contradicted","insufficient") or f.get("finding_kind","necessary_condition")!="necessary_condition"]
    ref_ids={e for f in doc["issues"] for e in f["evidence_ids"]}|set(context.get("evidence_ids",[]))
    payload={"requirement_ledger":requirement_ledger,"report_id":ident,"title":doc["title"],"created_at":datetime.now(timezone.utc).isoformat(),
        "created_at_beijing":doc["created_at_beijing"],"report_source":"harness_structured_output",
        "report_status":status,"overall_status":doc["overall_status"],"summary":doc["summary"],
        "markdown_report":content,"model_markdown_original":original,"report_document":doc,
        "requirements":requirements,"findings":findings,"engineering_findings":rows,
        "report_evidence":{k:facts[k] for k in sorted(ref_ids)},
        "model_filename":filename,"model_file_id":file_id,"model_id":model_id,
        "actual_skill_names":[s["name"] for s in doc["skills"]] or sorted(set(loaded_skills)),
        "actual_skill_records":doc["skills"],"actual_tool_trace":tool_trace,
        "queried_evidence_ids":sorted(set(geometry_fact_ids)),"usage":usage,
        "task_state":task_state or {},"geometry_partition_state":geometry_partition_state or {}}
    REPORT_DIR.mkdir(parents=True,exist_ok=True)
    rendered=render_html(doc,preview_path)
    artifacts={".md":content,".html":rendered,
        ".json":json.dumps(payload,ensure_ascii=False,indent=2)}
    if original:artifacts[".original.md"]=original+"\n"
    try:
        for ext,text in artifacts.items():
            (REPORT_DIR/(ident+ext+".tmp")).write_text(text,encoding="utf-8")
        for ext in artifacts:
            os.replace(REPORT_DIR/(ident+ext+".tmp"),REPORT_DIR/(ident+ext))
    finally:
        for ext in artifacts:(REPORT_DIR/(ident+ext+".tmp")).unlink(missing_ok=True)
    return {"report_id":ident,"report":payload,"download_url":f"/api/reports/{ident}/download/html",
        "report_status":status}
