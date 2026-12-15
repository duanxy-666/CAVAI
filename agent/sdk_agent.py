# 组装工程 Harness 并通过 OpenAI Agents SDK 执行用途识别、评测和 API 诊断。
"""Production entry point for the engineering Harness.

_run builds CADDocument, ReviewWork, Meter and ToolBox, then execute_sdk
uses the official Agent and Runner. review_engine schedules source windows;
context_engine filters model input; review_work retains evidence and findings.
The model client owns connection/protocol settings. Request observation is in
request_monitor/usage_ledger. Final output is saved by reports.agent_report.
diagnose_sdk uses the same client and SDK for a bounded short tool test.
"""
import asyncio
import sys
import uuid
from cad.structured_geometry import packet
from cad.review_document import CADDocument
from agent.record_store import Store
from agent.review_work import ReviewWork
from agent.request_monitor import Meter,HarnessStop
from agent.output_contract import HANDOFF_MARKER,model_text
from agent.model_client import open_model,model_options,visual_input
from agent.tools import ToolBox
from agent.review_engine import INSTRUCTIONS,investigate_task,handoff_prompt
from agent.usage_ledger import record,scrub
from agent import live_progress,timeline
from settings_store import get_llm_settings
from reports.agent_report import save_agent_markdown
from reports.output_engineering import engineering_verdict,exact_groups

async def execute_sdk(work,meter,tools,settings,upload,history,prior,intent,transport=None):
    # This is the only production model/tool execution implementation.
    # No fallback hand-written SDK, private patch or guessed responses.
    from agents import Agent,Runner,RunConfig,ModelSettings,ToolsToFinalOutputResult,function_tool,set_tracing_disabled
    from agents.run_config import ModelInputData
    from agent.context_engine import TaskContext
    set_tracing_disabled(True)
    # The callback sets local control state before the SDK returns. Never
    # depend on identity of an arbitrary object across SDK result copying.
    # The string is only an SDK-compatible stop value, not model output.
    handoff_requested=False
    def after_tools(ctx,results):
        nonlocal handoff_requested
        meter.tool_round_finished()
        if meter.lifecycle=="finalization":
            handoff_requested=True
            return ToolsToFinalOutputResult(is_final_output=True,final_output=HANDOFF_MARKER)
        return ToolsToFinalOutputResult(is_final_output=False)
    async with open_model(settings,meter,transport=transport) as model:
        options=model_options(settings,intent,out_limit=review_output_limit(settings))
        agent=Agent(name="CAVAI Engineering Review",instructions=INSTRUCTIONS,
            model=model,tools=tools.build(function_tool),tool_use_behavior=after_tools,
            model_settings=ModelSettings(**options))
        async def run(active,inp,turns):
            return await Runner.run(active,input=inp,
                                  max_turns=sys.maxsize if turns is None else turns,
                                  run_config=RunConfig(tracing_disabled=True,
                                      call_model_input_filter=TaskContext(work,meter,ModelInputData)))
        def archive_last(result):
            # The final tool batch normally gets archived by TaskContext on
            # the next model request. A controlled handoff has no such request.
            from agent.context_engine import plain,pairs
            from cad.geometry_transport import digest
            rows=pairs([plain(x) for x in result.to_input_list()])
            for row in rows:
                row["id"]="I-"+digest([work.run_id,work.current_unit,row])[:24]
                row["unit_id"]=work.current_unit;row["run_id"]=work.run_id
            work.archive_interactions(rows)
        async def run_tools(inp,turns):
            nonlocal handoff_requested
            handoff_requested=False
            result=await run(agent,inp,turns)
            return result,handoff_requested

        def actual_text(result):
            text=model_text(result.final_output)
            if not text:
                raise HarnessStop("SDK未返回有效模型正文；内部控制值不作为评测结论，已保留实际证据")
            return text

        async def invoke(inp,turns):
            result,handoff=await run_tools(inp,turns)
            text="" if handoff else actual_text(result)
            # One bounded recovery for a natural answer that omitted the
            # structured findings needed by the existing report renderer.
            if (not handoff and getattr(meter,"task_mode",False) and not intent
                    and not meter.cutoff and not work.findings
                    and meter.lifecycle=="investigation"):
                meter.begin_consolidation("模型已返回正文但未登记判断，整理现有证据",limited=False)
                result,handoff=await run_tools(handoff_prompt(work,meter,previous_text=text),None)
                text="" if handoff else actual_text(result)
            if handoff:
                archive_last(result)
                record({"event":"sdk_finalization_handoff","turn_id":work.run_id,
                        "stage":work.current_unit,"review_phase":"finalization"})
                final=Agent(name="CAVAI Final Report",model=model,tools=[],
                    instructions="你是CAD工程评测工程师。直接根据输入中已保存的真实证据和判断生成中文报告。不得调用工具、猜测遗漏数据、宣称未经验证的整体合格。结论先行，明确限制及待验证事项。",
                    model_settings=ModelSettings(**{**options,"tool_choice":"none"}))
                result=await run(final,handoff_prompt(work,meter,final=True),1)
                text=actual_text(result)
            return text
        def image(text):
            try:return visual_input(text,upload,settings)
            except (OSError,ValueError) as exc:
                live_progress.event(work.run_id,"vision","本地视图读取失败，继续几何评测",type(exc).__name__)
                return text
        return await investigate_task(work,meter,invoke,image,history,intent)


async def diagnose_sdk(settings,meter,test_mode,transport=None):
    """Minimal paid check using the same official SDK and provider as reviews.

    The challenge is generated locally, so a guessed or memorized reply
    cannot be mistaken for successful tool-result delivery.
    """
    import httpx
    import secrets
    import re
    from agent.model_capabilities import lookup
    from agents import Agent,Runner,RunConfig,ModelSettings,function_tool,set_tracing_disabled
    set_tracing_disabled(True)
    tool_test=test_mode=="tools"
    challenge="cv-"+secrets.token_hex(4)
    called=[]

    @function_tool
    def cavai_probe(value:int)->str:
        """Read a local diagnostic code using value 1."""
        called.append(value)
        return challenge if called==[1] else "INVALID_PROBE"

    # A second paid request is justified only after a real local tool call,
    # with its actual result present in the outgoing SDK continuation.
    meter.diagnostic_probe=(lambda: challenge if called==[1] else None) if tool_test else None
    meter.diagnostic_max_calls=2 if tool_test else 1
    profile=lookup(settings) or {}
    out_limit=min(512,int(settings.get("max_output_tokens") or profile.get("output") or 512))
    async with open_model(settings,meter,transport=transport,timeout=httpx.Timeout(90.0,connect=20.0)) as model:
        agent=Agent(name="CAVAI API diagnostic",instructions="Follow the diagnostic request exactly.",
            model=model,tools=[cavai_probe] if tool_test else [],
            model_settings=ModelSettings(**model_options(settings,out_limit=out_limit)))
        prompt="Call cavai_probe(1). Return its code." if tool_test else "Reply only OK."
        result=await Runner.run(agent,input=prompt,max_turns=meter.diagnostic_max_calls,
                                run_config=RunConfig(tracing_disabled=True))
        text=str(result.final_output or "").strip()
        echoed=bool(re.search(r"(?<![A-Za-z0-9])"+re.escape(challenge)+r"(?![A-Za-z0-9])",text,re.I))
        ok=(called==[1] and echoed and meter.successes==2 and not meter.cutoff) if tool_test else (text.strip(" .!`").upper()=="OK" and meter.successes==1 and not meter.cutoff)
        return ok,text


def local_block(run_id,reason):
    record({"event":"local_review_blocked","turn_id":run_id,"reason":reason})
    usage={"turn_id":run_id,"status":"failed","stop_reason":reason,"calls":0,
           "prompt_tokens":0,"completion_tokens":0,"successful_requests":0}
    live_progress.usage(run_id,usage)
    return {"reply":reason,"provider":"local_geometry_block","tool_trace":[],"loaded_skills":[],
            "report":None,"report_id":None,"report_download_url":None,
            "turn_id":run_id,"usage":usage}

def review_output_limit(settings):
    from cad.geometry_transport import output_capacity
    return min(8192,output_capacity(settings))


def prepare_document(inspection,settings):
    """Keep full geometry local and budget the real SDK tool schemas."""
    from agents import function_tool
    from agent.token_budget import TokenCounter
    counter=TokenCounter(settings,fetch=True)
    counter.precalibrate(settings)
    schemas=ToolBox.build(None,function_tool)
    overhead=counter.sdk_overhead(settings,INSTRUCTIONS,schemas)
    return CADDocument(packet(inspection),settings,counter,overhead,demand_driven=True)


def deliver(work,meter,tools,upload,settings,status,reason,original):
    return save_agent_markdown(markdown=original,filename=upload.get("filename",""),
            file_id=upload.get("file_id",""),model_id=settings["model"],
            loaded_skills=list(work.skills),tool_trace=tools.trace,
            geometry_fact_ids=list(work.evidence),usage=meter.snapshot(status,reason),
            status=status,task_state=work.snapshot(),
            requirement_ledger={"source_sha256":work.spatial_sha,"entries":list(work.requirements.values())},
            geometry_partition_state=work.coverage(),review_context=work.review_context,
            evidence=work.evidence,skill_records=work.skills,goal=work.goal,
            preview_path=upload.get("auto_view_path") or upload.get("view_path"))

def _run(message,history,upload,inspection,trace_id,report_context,intent=False):
    run_id=trace_id if live_progress.valid_id(trace_id) else uuid.uuid4().hex
    if live_progress.snapshot(run_id) is None:live_progress.begin(run_id,"开始工程工作")
    if not upload or not inspection or inspection.get("status")!="ok" or (inspection.get("geometry") or {}).get("status")!="ok":
        return local_block(run_id,"本地真实CAD几何未成功读取，未调用付费API。")
    geo=inspection.get("geometry") or {}
    if not intent and geo.get("solid_count")==0:
        return local_block(run_id,"模型内没有实体。可查看几何预览或识别用途，实体测量需要封闭实体。")
    if not intent and any(r.get("rule_id")=="OCCT_BREP_VALIDITY" and r.get("status")=="fail" for r in geo.get("local_rules",[])):
        return local_block(run_id,"B-Rep 有效性不通过。请先核查原模型或重新导出。")
    settings=get_llm_settings()
    if not all(settings.get(k) for k in ("base_url","api_key","model")):
        return local_block(run_id,"请先填写模型API地址、Key和模型ID。")
    work=None;meter=None;tools=None;report=None
    try:
        from agent.model_capabilities import resolve_model_settings
        span=timeline.start(run_id,"agent","建立按需查询的几何目录",dict(model=settings.get("model"),api_format=settings.get("api_format"),mode="intent" if intent else "review"))
        try:
            settings=resolve_model_settings(settings,fetch=True)
            prior=report_context or {}
            doc=prepare_document(inspection,settings)
        except Exception as problem:
            timeline.end(run_id,span,None,"error",scrub(str(problem),settings.get("api_key","")))
            raise
        timeline.end(run_id,span,dict(windows=len(doc.units),source_sha256=geo.get("measurement_source_sha256")),note="完整几何保存在本地，模型按需取证")
        scope=prior.get("workspace_id") or upload.get("file_id") or run_id
        work=ReviewWork(Store(),doc,upload,settings,message,scope,run_id,
                        "intent" if intent else "review",prior)
        meter=Meter(settings,work);tools=ToolBox(work,meter)
        from agent.model_capabilities import planning
        from cad.geometry_transport import size
        context,_,available,capacity_source=planning(settings)
        record({"event":"turn_started","turn_id":run_id,"model":settings["model"],
                "stage":"intent" if intent else "review","geometry_windows":len(doc.units),
                "api_format":settings.get("api_format","chat"),
                "planning_context_tokens":context,"planning_output_tokens":review_output_limit(settings),
                "planning_input_tokens":available,"capacity_source":capacity_source,
                "token_count_source":doc.counter.source,
                "token_calibration_scale_preflight":doc.counter.scale,
                "token_history_samples":doc.counter.history_samples,
                "geometry_window_fill_ratio":doc.window_fill_ratio,
                "static_overhead_tokens_est":doc.overhead_tokens,
                "source_json_bytes":size(doc.data)})
        meter.publish()
        if work.requirements:
            live_progress.event(run_id,"agent","读取评审目标原文","保留 R001 原文，按目标选择几何证据")
        text,complete=asyncio.run(execute_sdk(work,meter,tools,settings,upload,history,prior,intent))
        if not text or (meter.successes<1 and not any(r.get("text") for r in work.outputs.values())):
            raise HarnessStop("没有实际模型返回，不生成报告")
        if not intent and not work.findings:
            work.delivery_pending=True
            work.finish("paused","模型已返回正文，但未登记可交付的工程判断",text)
            raise HarnessStop("模型已返回正文，但未登记可交付的工程判断；原始分析已保存，不能冒充正式评测。可主动继续登记现有成果。")
        work.delivery_pending=False
        status="completed" if complete else "partial"
        reason="" if complete else (meter.closing_reason or "最终响应达到输出上限，已保留验证结果")
        # Save actual result and final status before publishing terminal
        # UI. A local report-write failure is a recoverable stage outcome.
        work.finish("completed" if complete else "paused",reason,text)
        if not intent:
            report=deliver(work,meter,tools,upload,settings,status,reason,text)
        if report:
            reply=report["report"]["summary"]
        else:
            c=work.review_context
            reply=("用途："+c["purpose"]+"（"+c["basis"]+"）\n"+c.get("principle","")+"\n"+c.get("limitations","")) if c else "用途识别已返回实际分析，但未登记结构化用途。请查看原始阶段档案。"
        if tools and work.skills:
            try:tools.library().usage(work)
            except (OSError,ValueError,RuntimeError) as exc:
                live_progress.event(run_id,"warning","Skill使用记录保存异常",type(exc).__name__)
    except Exception as exc:
        reason=meter.reason(exc) if meter else scrub(type(exc).__name__+": "+str(exc),settings.get("api_key",""))[:350]
        if isinstance(exc,ImportError):reason="缺少官方SDK或其依赖："+scrub(str(exc),settings.get("api_key",""))[:180]
        status="incomplete" if work and work.has_output() else "failed"
        if work:
            try:work.finish("paused",reason,work.final_text)
            except Exception as saving:
                reason+="；本地状态保存异常："+type(saving).__name__
        reply="本轮运行已结束："+reason
        if work and work.has_output():
            reply+="\n已保存已取得的阶段成果，可查看证据与记录并继续原评测。"
            if not intent and not work.findings and work.delivery_pending and model_text(work.final_text):
                reply+="\n\n模型实际返回的阶段分析（尚未登记工程判断，不是正式评测结论）：\n"+model_text(work.final_text)
            # Only show explicitly labeled final prose when the registration
            # gate failed; otherwise retain the exact stage and findings.
            if work.findings and not intent:
                verdict=engineering_verdict(exact_groups(work.findings.values()))
                reply=verdict["summary"]+"\n"+reply
                if not report and meter:
                    try:
                        report=deliver(work,meter,tools,upload,settings,"partial",reason,work.final_text)
                        status="partial"
                    except (OSError,ValueError) as saving:
                        reply+="\n部分报告写入失败："+type(saving).__name__
    usage=meter.finish(status,reason) if meter else {"turn_id":run_id,"status":status,
        "stop_reason":reason,"calls":0,"prompt_tokens":0,"completion_tokens":0}
    state=work.snapshot() if work else None
    if work and work.has_output():work.write_stage()
    return {"reply":reply,"provider":"openai_agents_sdk" if meter else "local_geometry_block",
            "tool_trace":tools.trace if tools else [],"loaded_skills":list(work.skills) if work else [],
            "report":report["report"] if report else None,"report_id":report["report_id"] if report else None,
            "report_download_url":report["download_url"] if report else None,
            "turn_id":run_id,"usage":usage,"task_state":state,
            "review_result":None if intent else state,
            "engineering_state":work.export() if work and not intent else {}}

def run_review(message,history=None,upload=None,inspection=None,trace_id=None,report_context=None):
    return _run(message,history or [],upload,inspection,trace_id,report_context)

def run_intent(message,upload=None,inspection=None,trace_id=None):
    return _run(message,[],upload,inspection,trace_id,None,True)
