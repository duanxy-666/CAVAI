# 监控实际模型 HTTP 请求和响应，执行容量、用量、重复调用及停止保护。
"""Actual HTTP request observation, request budgets and cancellation.

Meter observes SDK wire requests and responses, protects against repeat calls,
records usage through usage_ledger and publishes local runtime progress.
No model client or alternative inference loop is implemented here.
"""
import asyncio
import hashlib
import json
import re
import time
import uuid
from urllib.parse import urlsplit
from cad.geometry_transport import output_capacity,digest
from agent.usage_ledger import record,scrub,money_estimate
from agent import live_progress,timeline

class HarnessStop(RuntimeError):
    pass

# Soft investigation limit and a separate, bounded consolidation allowance.
# User request/token budgets and cancellation are still hard limits.
INVESTIGATION_ROUNDS = 12
STALL_ROUNDS = 2
CONSOLIDATION_ROUNDS = 3
CONSOLIDATION_TOOLS = frozenset({
    "record_finding", "record_review_context", "read_work_record",
    "find_work_records", "list_work_records", "read_requirement_ledger",
    "compare_evidence_values",
})

class Meter:
    def __init__(self,settings,work,diagnostic=False):
        self.settings=settings;self.work=work;self.run_id=work.run_id;self.diagnostic=diagnostic
        self.spans={}
        self.requests={};self.pending={};self.seen=set();self.calls=0
        self.successes=0;self.failures=0;self.blocked=0;self.unknown=0
        self.prompt=0;self.completion=0;self.cached=0;self.uncached=0
        self.cache_known=0;self.cost=None;self.sent_bytes=0;self.estimated_reserved=0
        self.phase="";self.last_finish=None;self.cutoff=False
        self.local_stop="";self.batch=None;self.batch_revision=None;self.repeats=0
        self.phase_successes=0;self.phase_request_ids=[];self.context_metrics={};self.phase_prefix_cache_hit=None
        self.last_logical_input=b"";self.logical_bytes=0;self.prefix_replay_bytes=0
        self.diagnostic_max_calls=2;self.diagnostic_probe=None
        self.task_mode=bool(getattr(getattr(work,"document",None),"demand_driven",False))
        self.closing_reason=""
        self.stalled_rounds=0
        self.tool_rounds=0
        self.wrap_round=None
        self.lifecycle="investigation"
        self.consolidation_rounds=0
        self.progress_revision=getattr(work,"revision",0)
        from agent.token_budget import TokenCounter
        self.counter=getattr(getattr(work,"document",None),"counter",None) or TokenCounter(settings)
        self.geometry_seen=set()
        self.replay_totals={"new_geometry_tokens_est":0,"replayed_geometry_tokens_est":0,
                            "memory_tokens_est":0,"tool_result_tokens_est":0}

    def start_phase(self,phase):
        self.phase=phase;self.last_finish=None;self.cutoff=False
        self.batch=None;self.batch_revision=None;self.repeats=0
        self.phase_successes=0;self.phase_request_ids=[];self.seen_tool_calls=set();self.context_metrics={};self.phase_prefix_cache_hit=None
        self.closing_reason=""
        self.stalled_rounds=0
        self.tool_rounds=0
        self.wrap_round=None
        self.lifecycle="investigation"
        self.consolidation_rounds=0
        self.progress_revision=getattr(self.work,"revision",0)

    def transition(self,phase,reason):
        self.lifecycle=phase
        record({"event":"review_phase_changed","turn_id":self.run_id,
                "stage":self.phase,"review_phase":phase,"reason":reason,
                "tool_rounds":self.tool_rounds,"consolidation_rounds":self.consolidation_rounds})
        live_progress.event(self.run_id,"agent","评测阶段："+phase,reason)

    def begin_consolidation(self,reason,limited=True):
        if self.lifecycle!="investigation":return
        if limited:self.closing_reason=reason
        self.wrap_round=self.tool_rounds
        self.consolidation_rounds=0
        self.transition("consolidation",reason)

    def tool_round_finished(self):
        if not self.task_mode:return
        self.tool_rounds+=1
        if self.lifecycle=="consolidation":
            self.consolidation_rounds+=1
            if self.consolidation_rounds>=CONSOLIDATION_ROUNDS:
                self.transition("finalization","证据整理预算已用完；使用已保存记录生成正文")
            return
        if self.lifecycle!="investigation":return
        if self.work.revision==self.progress_revision:self.stalled_rounds+=1
        else:self.stalled_rounds=0
        self.progress_revision=self.work.revision
        if self.stalled_rounds>=STALL_ROUNDS:
            self.begin_consolidation("连续两轮工具调用未取得新证据或判断")
        elif self.tool_rounds>=INVESTIGATION_ROUNDS:
            self.begin_consolidation(f"本轮达到 {INVESTIGATION_ROUNDS} 轮调查工具调用")

    def tool_allowed(self,name):
        # Execution policy, NOT an SDK is_enabled callback. Tool names remain
        # available throughout the investigation/consolidation Runner.
        if self.lifecycle=="investigation":return True
        return self.lifecycle=="consolidation" and name in CONSOLIDATION_TOOLS

    def tool_denied(self,name):
        record({"event":"tool_phase_blocked","turn_id":self.run_id,"stage":self.phase,
                "review_phase":self.lifecycle,"tool":name})
        return {"error":"tool_phase_restricted","tool":name,"phase":self.lifecycle,
                "message":"调查已结束，未执行新增测量或其他调查操作，未产生新证据。",
                "allowed_tools":sorted(CONSOLIDATION_TOOLS) if self.lifecycle=="consolidation" else [],
                "next_step":"只回读已有证据、登记实际判断和未知条件，然后输出正文。"}

    def snapshot(self,status="running",reason=""):
        return {"turn_id":self.run_id,"status":status,"stop_reason":reason,
            "review_phase":self.lifecycle,"tool_rounds":self.tool_rounds,
            "consolidation_rounds":self.consolidation_rounds,"closing_reason":self.closing_reason,
            "calls":self.calls,"successful_requests":self.successes,"failed_requests":self.failures,
            "blocked_before_send":self.blocked,"pending_or_interrupted":len(self.pending),
            "prompt_tokens":self.prompt,"completion_tokens":self.completion,
            "cached_input_tokens":self.cached,"uncached_input_tokens":self.uncached,
            "cache_usage_known_requests":self.cache_known,
            "unknown_cost_requests":self.unknown+len(self.pending),
            "local_geometry_cache_hits":self.work.cache_hits,
            "logical_input_bytes":self.logical_bytes,
            "previous_input_prefix_bytes":self.prefix_replay_bytes,
            "estimated_cost_cny":self.cost,"request_bytes":self.sent_bytes,
            "token_counter":self.counter.source,"token_calibration_samples":self.counter.samples,
            "token_history_samples":self.counter.history_samples,
            "token_counter_scale":self.counter.scale,
            **self.replay_totals,
            "geometry_partition_total":len(self.work.plan),
            "geometry_partition_completed":self.work.coverage()["read"]}

    def publish(self):
        live_progress.usage(self.run_id,self.snapshot())

    def stop(self,reason,budget=False):
        self.local_stop=reason
        if budget:
            self.blocked+=1
            record({"event":"budget_blocked","turn_id":self.run_id,"stage":self.phase,"reason":reason})
            self.publish()
        raise HarnessStop(reason)

    def replay_metrics(self,body):
        """Count identifiable records, not provider cache hits or billing tokens."""
        from agent.context_engine import root_payload
        metrics={k:0 for k in self.replay_totals}
        count=self.counter.json
        doc=getattr(self.work,"document",None)
        def record_value(path,value):
            key=digest([path,value]);tokens=count(value)
            label="replayed_geometry_tokens_est" if key in self.geometry_seen else "new_geometry_tokens_est"
            metrics[label]+=tokens
            self.geometry_seen.add(key)
        messages=body.get("messages",body.get("input",[]))
        if isinstance(messages,str):messages=[{"role":"user","content":messages}]
        for m in messages if isinstance(messages,list) else []:
            if not isinstance(m,dict):continue
            if m.get("role")=="tool" or m.get("type")=="function_call_output":
                out=m.get("content",m.get("output"))
                metrics["tool_result_tokens_est"]+=self.counter.text(out) if isinstance(out,str) else count(out)
            try:base=root_payload(m)
            except (ValueError,TypeError):base=None
            if not base:continue
            sha=base.get("source_sha256","")
            frame=base.get("global_geometry")
            if frame:record_value([sha,"global_frame"],frame)
            unit=base.get("current_exact_geometry") or {}
            if "data" in unit:record_value([sha,"source_root"],unit["data"])
            for r in unit.get("owned",[]):
                path=[sha]+r.get("path",[])
                if "offset" in r:path=path+["offset",r["offset"]]
                record_value(path,r.get("value",r))
            for n in unit.get("support",[]):
                index=getattr(doc,"index",{}).get(n.get("id"))
                path=[sha,"geometry","structured_topology","nodes",index] if index is not None else [sha,"support",n.get("id")]
                record_value(path,n)
            active=base.get("active_geometry") or {}
            for name,table in active.get("tables",{}).items():
                for row in table.get("rows",[]):
                    ident=row[0] if isinstance(row,list) and row else digest(row)
                    record_value([sha,"projected",name,ident],row)
            if "work_memory" in base:metrics["memory_tokens_est"]+=count(base["work_memory"])
        for k,v in metrics.items():self.replay_totals[k]+=v
        return metrics

    async def on_request(self,request):
        path=request.url.path.rstrip("/")
        if request.method!="POST" or not path.endswith(("/chat/completions","/responses")):
            return
        protocol="responses" if path.endswith("/responses") else "chat"
        if live_progress.stop_requested(self.run_id):self.stop("用户停止了本轮评测")
        if not self.task_mode and self.repeats>=3:self.stop("连续重复工具调用未获得新证据或判断，已停止无进展循环",True)
        raw=await request.aread()
        body=json.loads(raw)
        key=hashlib.sha256(raw).hexdigest()
        if key in self.seen:self.stop("检测到完全相同的重复模型请求，未再次发送",True)
        out=int(body.get("max_tokens") or body.get("max_completion_tokens")
                or body.get("max_output_tokens") or (512 if self.diagnostic else output_capacity(self.settings)))
        estimate_info=self.counter.request(body)
        estimate=estimate_info["estimate"]
        if self.diagnostic:
            window=None;origin="diagnostic_no_capacity_claim"
            if self.calls>=self.diagnostic_max_calls:self.stop("已达到API诊断请求上限",True)
            if self.calls==1 and self.diagnostic_probe is not None:
                code=self.diagnostic_probe()
                rows=body.get("messages",body.get("input",[]))
                returned=bool(code and isinstance(rows,list) and any(
                    isinstance(row,dict) and
                    ((row.get("role")=="tool" and code in json.dumps(row.get("content"),ensure_ascii=False)) or
                     (row.get("type")=="function_call_output" and code in json.dumps(row.get("output"),ensure_ascii=False)))
                    for row in rows))
                if self.successes!=1 or self.cutoff or not returned:
                    self.stop("首轮未形成有效工具结果，未发送第二次付费请求",True)
        else:
            from agent.model_capabilities import planning
            window,_,available,origin=planning(self.settings)
            if estimate>available or estimate+out>window:
                self.stop("实际请求本地计数估算超过模型输入容量；已保留现有工程成果",True)
        if not self.diagnostic and self.settings.get("limits_enabled"):
            if self.calls>=int(self.settings.get("max_requests",8)):
                self.stop("已达到用户设置的总请求数预算",True)
            if self.estimated_reserved+estimate+out>int(self.settings.get("max_turn_est_tokens",90000)):
                self.stop("已达到用户设置的总Token预算（含本次输出预留）",True)
        # Logical input prefix comparison; exact bytes, NOT tokenizer counts,
        # and not a claim that an upstream cache actually hit.
        logical=json.dumps([body.get("instructions"),body.get("tools"),
            body.get("messages",body.get("input"))],ensure_ascii=False,
            separators=(",",":"),sort_keys=True).encode("utf-8")
        previous=self.last_logical_input
        common=0
        for a,b in zip(previous,logical):
            if a!=b:break
            common+=1
        self.last_logical_input=logical;self.logical_bytes+=len(logical)
        self.prefix_replay_bytes+=common
        self.seen.add(key);self.calls+=1;self.sent_bytes+=len(raw)
        self.estimated_reserved+=estimate+out
        rid=uuid.uuid4().hex[:16]
        item={"turn_id":self.run_id,"request_id":rid,"round":self.calls,"stage":self.phase,
              "geometry_partition":self.phase,"review_phase":self.lifecycle,
              "tool_rounds":self.tool_rounds,"consolidation_rounds":self.consolidation_rounds,
              "advertised_tools":[t.get("function",t).get("name") for t in body.get("tools",[]) if isinstance(t,dict)],
              "api_format":protocol,"model":self.settings.get("model"),
              "response_mode":"sse" if body.get("stream") else "json",
              "planning_context_tokens":window,"capacity_source":origin,
              "endpoint_host":urlsplit(self.settings.get("base_url") or "").hostname or "",
              "estimated_input_tokens":estimate,
              "max_output_tokens":out,"request_bytes":len(raw),
              "logical_input_bytes":len(logical),"previous_input_prefix_bytes":common,
              "context_management":dict(self.context_metrics)}
        item["token_count_source"]=self.counter.source
        item["raw_local_input_tokens_est"]=estimate_info["raw"]
        item["image_count"]=estimate_info["images"]
        item["image_tokens_unknown"]=bool(estimate_info["images"])
        item["token_calibration_scale"]=estimate_info["scale"]
        item.update(self.replay_metrics(body))
        self.spans[rid]=timeline.start(self.run_id,"api","模型请求 · 第 {} 轮".format(self.calls),
            {k:item.get(k) for k in ("request_id","model","api_format","stage","estimated_input_tokens","max_output_tokens","image_count","request_bytes","planning_context_tokens")})
        self.pending[rid]=item;self.requests[rid]=item
        request.extensions["cavai_request_id"]=rid
        self.phase_request_ids.append(rid)
        record({"event":"api_request_started",**item})
        live_progress.pending(self.run_id,{"request_id":rid,"round":self.calls,
                              "unit_id":self.phase,"started_at":time.time()})
        live_progress.event(self.run_id,"api","向模型发送第{}次请求".format(self.calls),
                            "{} · {} KB；发送结构化几何与工程上下文".format(self.phase,round(len(raw)/1024,1)))
        self.publish()

    def failed(self,rid,reason,http_status=None):
        item=self.pending.pop(rid,None)
        if item is None:return
        timeline.end(self.run_id,self.spans.pop(rid,None),{"http_status":http_status,"error":reason,
            "limits":item.get("provider_context_rejection")},"stopped" if live_progress.stop_requested(self.run_id) else "error",reason)
        self.failures+=1;self.unknown+=1
        record({"event":"api_request_failed",**item,"error_type":"provider_or_transport",
                "error_kind":reason,"http_status":http_status,"billing_status":"unknown"})
        live_progress.pending(self.run_id,None)
        self.publish()

    async def on_response(self,response):
        rid=response.request.extensions.get("cavai_request_id")
        if rid not in self.pending:return
        # Headers arriving are not a completed response. Retain the
        # pending request until body read/JSON parse really succeeds.
        try:
            await response.aread()
        except BaseException as exc:
            self.failed(rid,"响应正文读取中断："+type(exc).__name__,response.status_code)
            raise
        if response.status_code>=400:
            if response.status_code==400:
                try:
                    err=response.json().get("error",{})
                    msg=err.get("message","") if isinstance(err,dict) else ""
                    match=re.search(r"maximum context length is ([\d,]+) tokens.*?"
                                    r"requested ([\d,]+) tokens\s*\(([\d,]+) in the messages,"
                                    r"\s*([\d,]+) in the completion\)",msg,re.I|re.S)
                    if match:
                        limit,total,inp,out=(int(x.replace(",","")) for x in match.groups())
                        if total==inp+out and total>limit:
                            self.pending[rid]["provider_context_rejection"]={
                                "context_limit":limit,"input_tokens":inp,
                                "requested_output_tokens":out,"requested_total_tokens":total}
                except (ValueError,TypeError,AttributeError):
                    pass
            self.failed(rid,"HTTP "+str(response.status_code),response.status_code)
            return
        try:data=response.json()
        except ValueError:
            self.failed(rid,"服务商响应不是有效JSON",response.status_code)
            self.stop("服务商返回非JSON响应，无法读取模型结果")
        protocol=self.pending[rid].get("api_format","chat")
        if protocol=="responses":
            if not isinstance(data,dict) or not isinstance(data.get("output"),list):
                self.failed(rid,"Responses未返回有效output",response.status_code)
                self.stop("API没有返回可读取的Responses输出")
            status=data.get("status")
            if status not in ("completed","incomplete"):
                self.failed(rid,"Responses状态："+str(status),response.status_code)
                self.stop("Responses没有自然结束；已保留之前的工程成果")
            outputs=data["output"]
            calls=[x for x in outputs if isinstance(x,dict) and x.get("type")=="function_call"]
            chunks=[c.get("text") for x in outputs if isinstance(x,dict) and x.get("type")=="message"
                    for c in (x.get("content") or []) if isinstance(c,dict) and c.get("type")=="output_text"]
            message={"content":"\n".join(x for x in chunks if isinstance(x,str)),"tool_calls":calls}
            finish="length" if status=="incomplete" else ("tool_calls" if calls else "stop")
        else:
            if not isinstance(data,dict) or not isinstance(data.get("choices"),list) or not data["choices"]:
                self.failed(rid,"服务商未返回有效模型消息",response.status_code)
                self.stop("API没有返回可读取的模型消息")
            choice=data["choices"][0]
            finish=choice.get("finish_reason");message=choice.get("message") or {}
        u=data.get("usage") or {}
        def count(x):
            return x if type(x) is int and x>=0 else None
        p=count(u.get("input_tokens") if protocol=="responses" else u.get("prompt_tokens"))
        c=count(u.get("output_tokens") if protocol=="responses" else u.get("completion_tokens"))
        reasoning_detail=u.get("output_tokens_details" if protocol=="responses" else "completion_tokens_details") or {}
        reasoning_tokens=count(reasoning_detail.get("reasoning_tokens"))
        detail=u.get("input_tokens_details" if protocol=="responses" else "prompt_tokens_details") or {}
        cache=count(detail.get("cached_tokens"))
        if cache is None:cache=count(u.get("prompt_cache_hit_tokens"))
        miss=count(u.get("prompt_cache_miss_tokens"))
        if miss is None and cache is not None and p is not None:miss=max(0,p-cache)
        self.prompt+=p or 0;self.completion+=c or 0;self.cached+=cache or 0;self.uncached+=miss or 0
        if cache is not None:self.cache_known+=1
        cost=money_estimate(self.settings,p,c,cache)
        if cost is None:self.unknown+=1
        else:self.cost=(self.cost or 0)+cost
        item=self.pending.pop(rid);self.successes+=1;self.phase_successes+=1
        if (item.get("context_management",{}).get("mode")=="cache_prefix_append"
                and cache is not None):
            self.phase_prefix_cache_hit=cache>0
        if not self.diagnostic:
            self.counter.observe(item.get("raw_local_input_tokens_est",0),p,bool(item.get("image_count")))
        text=message.get("content")
        if not isinstance(text,str):text=""
        names=[q.get("function",q).get("name") for q in message.get("tool_calls") or [] if isinstance(q,dict) and isinstance(q.get("function",q),dict)]
        timeline.end(self.run_id,self.spans.pop(rid,None),dict(http_status=response.status_code,
            prompt_tokens=p,completion_tokens=c,cached_input_tokens=cache,finish_reason=finish,tools=names),
            "warning" if finish=="length" else "ok",
            "输入 {} / 输出 {} Token · {}".format(p if p is not None else "未知",c if c is not None else "未知",", ".join(str(n) for n in names) or finish))
        # Public assistant text only. Do not store reasoning_content.
        record({"event":"api_request_completed",**item,"http_status":response.status_code,
            "prompt_tokens":p,"completion_tokens":c,"cached_input_tokens":cache,
            "reasoning_tokens":reasoning_tokens,
            "uncached_input_tokens":miss,"finish_reason":finish,"returned_tools":names,"estimated_cost_cny":cost})
        live_progress.pending(self.run_id,None)
        self.last_finish=finish
        try:self.work.received(self.phase,rid,text,finish)
        except Exception as exc:
            self.stop("模型已返回，但本地成果保存失败："+type(exc).__name__)
        live_progress.event(self.run_id,"api","模型请求已返回",
            "{} · 输入{} / 输出{} Token · {}".format(self.phase,p,c,finish))
        self.publish()
        tools=message.get("tool_calls") or ([] if not message.get("function_call") else [message["function_call"]])
        if tools and not self.task_mode:
            batch=[]
            for call in tools:
                fn=call.get("function",call)
                arguments=fn.get("arguments")
                try:arguments=json.loads(arguments) if isinstance(arguments,str) else arguments
                except ValueError:pass
                batch.append(json.dumps([fn.get("name"),arguments],sort_keys=True,ensure_ascii=False))
            batch=tuple(sorted(set(batch)))
            if set(batch)<=self.seen_tool_calls and self.work.revision==self.batch_revision:self.repeats+=1
            else:self.repeats=0
            self.seen_tool_calls.update(batch)
            self.batch=batch;self.batch_revision=self.work.revision
        else:self.batch=None;self.repeats=0
        if self.lifecycle=="finalization" and tools:
            self.stop("最终报告阶段收到未授权的工具调用；未执行该调用，已保存实际成果")
        if finish=="length":
            self.cutoff=True
            if tools:
                self.stop("模型输出截断，残缺工具参数未执行；此前实际正文与证据已保留")
        # A valid truncated text response is not an HTTP connection
        # failure. The review engine labels its window as partial.

    def reason(self,exc):
        if self.local_stop:return self.local_stop
        if "maxturns" in type(exc).__name__.lower():
            return "本窗口达到SDK安全轮次边界；已保存实际成果，可继续原工作"
        if isinstance(exc,HarnessStop):return str(exc)
        status=getattr(exc,"status_code",None)
        if status==401:return "API身份验证失败（401）"
        if status==402:return "API余额不足（402）；已完成请求仍可能计费"
        if status==524:return "上游网关等待模型响应超时（HTTP 524）；已保留实际成果，不自动重试"
        return scrub(type(exc).__name__+": "+str(exc),self.settings.get("api_key",""))[:350]

    def finish(self,status,reason=""):
        for rid in list(self.pending):
            self.failed(rid,reason or "运行结束但没有收到该请求的完整响应")
        snapshot=self.snapshot(status,reason)
        record({"event":"turn_finished",**snapshot})
        live_progress.pending(self.run_id,None)
        live_progress.usage(self.run_id,snapshot)
        return snapshot

async def cancellable(awaitable,run_id):
    task=asyncio.ensure_future(awaitable)
    try:
        while True:
            done,_=await asyncio.wait({task},timeout=.5)
            if task in done:return task.result()
            if live_progress.stop_requested(run_id):
                task.cancel()
                try:await task
                except asyncio.CancelledError:pass
                raise HarnessStop("用户停止了本轮评测；已发出的请求费用仍以服务商账单为准")
    finally:
        if not task.done():
            task.cancel()
            try:await task
            except asyncio.CancelledError:pass

