# -*- coding: utf-8 -*-
"""No-API, no-network geometry window and token-budget comparison for CAVAI.

Usage (Windows): python tools\\offline_token_audit.py
Usage (explicit): python tools/offline_token_audit.py --source data/evidence/ID.json
The script reads CAD source and a local usage ledger. It never calls an LLM.
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
# Enforce offline tokenizer resolution, even if a model's tokenizer is public.
os.environ["CAVAI_TOKENIZER_OFFLINE"]="1"

from agent.token_budget import TokenCounter
from agent.model_capabilities import planning
from cad.review_document import CADDocument
from cad.structured_geometry import packet
from cad.geometry_transport import encode, digest, size


def locate():
    for pattern in ("data/evidence/*.json","data/uploads/*/*_geometry.json"):
        found=sorted(ROOT.glob(pattern))
        if found:return found[-1]
    raise ValueError("没有找到本地几何数据，请使用 --source 指定 evidence JSON 或 *_geometry.json")


def inspect_source(path):
    value=json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value,dict) and "inspection" in value:
        return value["inspection"]
    if isinstance(value,dict) and value.get("geometry") is not None:
        return value
    if isinstance(value,dict) and "structured_topology" in value:
        return {"status":"ok","document_type":"part","geometry":value}
    raise ValueError("无法识别输入文件；需要 inspection 或包含 structured_topology 的几何 JSON")


def settings_from(path,model=None):
    try: value=json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError):value={}
    # Whitelist only model capability configuration. Never load or show API Key.
    allowed=("model","api_format","model_profile","context_window_tokens","max_output_tokens","base_url")
    settings={k:value[k] for k in allowed if k in value}
    settings["model"]=model or settings.get("model") or "deepseek-flash"
    return settings


def recorded_overhead(settings,ledger):
    try:
        with ledger.open(encoding="utf-8") as stream:
            matched=[]
            for line in stream:
                try:e=json.loads(line)
                except ValueError:continue
                if (e.get("event")=="turn_started" and
                        e.get("model")==settings.get("model") and
                        e.get("api_format")==settings.get("api_format","chat") and
                        type(e.get("static_overhead_tokens_est")) is int):
                    matched.append(e["static_overhead_tokens_est"])
        if matched:return matched[-1],"historical_sdk_tool_and_instruction_overhead"
    except OSError:pass
    return None,None


def usage_totals(settings,ledger):
    totals={"completed_requests":0,"actual_input_tokens":0,"actual_output_tokens":0,
            "provider_cached_input_tokens":0}
    try:
        with ledger.open(encoding="utf-8") as stream:
            for line in stream:
                try:e=json.loads(line)
                except ValueError:continue
                if (e.get("event")=="api_request_completed" and
                        e.get("model")==settings.get("model") and
                        e.get("api_format")==settings.get("api_format","chat")):
                    totals["completed_requests"]+=1
                    totals["actual_input_tokens"]+=e.get("prompt_tokens") or 0
                    totals["actual_output_tokens"]+=e.get("completion_tokens") or 0
                    totals["provider_cached_input_tokens"]+=e.get("cached_input_tokens") or 0
    except OSError:pass
    return totals


def plan(inspection,settings,overhead,precalibrate,fill,ledger):
    counter=TokenCounter(settings,fetch=False)
    calibration=counter.precalibrate(settings,ledger) if precalibrate else None
    old=os.environ.get("CAVAI_WINDOW_FILL_RATIO")
    os.environ["CAVAI_WINDOW_FILL_RATIO"]=str(fill)
    try:
        doc=CADDocument(packet(inspection),settings,counter,overhead)
    finally:
        if old is None:os.environ.pop("CAVAI_WINDOW_FILL_RATIO",None)
        else:os.environ["CAVAI_WINDOW_FILL_RATIO"]=old
    manifest=doc.manifest()
    windows=[]
    for unit in doc.units:
        raw=doc.text_cost(unit)+overhead
        windows.append({"id":unit["id"],"type":unit["kind"],
                        "source_records":len(unit.get("owned",[])),
                        "estimated_input_tokens":counter.adjust(raw),
                        "unit_json_bytes":size(unit),"face_count":len(unit.get("face_ids",[]))})
    return doc, {"window_count":len(windows),"fill_ratio":fill,
                 "counter_source":counter.source,"calibration_scale":round(counter.scale,6),
                 "historical_samples":counter.history_samples,
                 "historical_calibration":calibration,
                 "owned_records":sum(len(u.get("owned",[])) for u in doc.units),
                 "windows":windows}


def main(argv=None):
    parser=argparse.ArgumentParser(description="CAVAI 免费离线 Token 分窗审计；不发 API/不联网")
    parser.add_argument("--source",type=Path,help="已保存的 evidence JSON 或几何 JSON；默认自动找一份")
    parser.add_argument("--settings",type=Path,default=ROOT/"data"/"settings.json")
    parser.add_argument("--model",help="覆盖模型名，仅影响本地分词和容量")
    parser.add_argument("--ledger",type=Path,default=ROOT/"data"/"usage"/"events.jsonl")
    parser.add_argument("--overhead-raw",type=int,help="显式传入以本地计数单位衡量的 SDK 静态开销")
    parser.add_argument("--fill",type=float,default=0.90,help="新版目标输入占比，默认 0.90")
    parser.add_argument("--output",type=Path,help="可选：输出 JSON 统计报告，不包含几何原文")
    parser.add_argument("--skip-reconstruction",action="store_true",help="略过完整源字段还原检查")
    args=parser.parse_args(argv)
    source=args.source or locate()
    if not source.is_file():parser.error("几何源文件不存在："+str(source))
    try:
        insp=inspect_source(source)
        settings=settings_from(args.settings,args.model)
        context,output,available,origin=planning(settings)
        overhead,where=recorded_overhead(settings,args.ledger)
        if args.overhead_raw is not None:
            overhead,where=args.overhead_raw,"user_supplied_raw_overhead"
        if overhead is None:
            # Intentionally conservative, but cannot replace real SDK schemas.
            overhead,where=30000,"approximate_fallback_install_sdk_for_exact_overhead"
        if overhead<0:raise ValueError("--overhead-raw 不能为负数")
        old_doc,old=plan(insp,settings,overhead,False,1.0,args.ledger)
        new_doc,new=plan(insp,settings,overhead,True,args.fill,args.ledger)
        unchanged=None
        if not args.skip_reconstruction:
            original=packet(insp)
            unchanged=(old_doc.reconstruct()==original and new_doc.reconstruct()==original)
            if not unchanged:raise RuntimeError("几何源字段还原失败！")
        result={"offline":True,"paid_api_calls":0,"source_bytes":source.stat().st_size,
                "model":settings["model"],"context_window_tokens":context,
                "reserved_output_tokens":output,"nominal_input_tokens":available,
                "static_overhead_raw":overhead,"static_overhead_source":where,
                "baseline_v079":old,"optimized":new,"source_restoration_identical":unchanged,
                "history_usage":usage_totals(settings,args.ledger),
                "disclaimer":"离线 Token 规划估算，不是收费服务商的真实输入/输出/缓存费用；不会执行 CAD 工程推理。"
                "历史校准仅适用于相同模型名、协议、计数器和已知上下文规格，换上游应关闭历史校准。"}
    except (ValueError,RuntimeError) as exc:
        parser.error(str(exc))
    # Compact terminal summary; no API key, no geometry fields, no prompt text.
    print("[OFFLINE / 0 API REQUESTS] model={} source={}".format(settings["model"],new["counter_source"]))
    print("  Input capacity={}  output reserve={}  SDK overhead(raw)={} [{}]".format(
        available,output,overhead,where))
    print("  Historical text-only samples={}  calibrated scale={:.5f}".format(
        new["historical_samples"],new["calibration_scale"]))
    print("  Original windows={}  optimized windows={} (fill={:.0%})".format(
        old["window_count"],new["window_count"],new["fill_ratio"]))
    print("  Source unchanged={}".format(unchanged))
    print("  Previously recorded actual provider usage: {} requests, {} input, {} output (not new calls)".format(
        result["history_usage"]["completed_requests"],result["history_usage"]["actual_input_tokens"],
        result["history_usage"]["actual_output_tokens"]))
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
        print("  Summary saved: "+str(args.output))
    return result


if __name__=="__main__":main()
