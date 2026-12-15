# 管理工程任务身份、证据、判断、精确测量缓存、状态持久化及阶段成果。
"""Persistent engineering task state and memory.

ReviewWork owns task identity, geometry/evidence identities, exact query cache,
registered findings, window outputs, revision history and stage delivery.
SQLite persistence lives in record_store; context_engine projects these records
into each model request. File/module names do not enter persistent task hashes.
"""
from pathlib import Path
from threading import RLock
import hashlib
import json
import os
from cad.geometry_transport import encode,digest
from settings_store import ROOT
from agent import live_progress
from agent.output_contract import model_text

STAGE_DIR=ROOT/"data"/"harness"/"stages"
REVISION="cavai-work-1.1.3"
GEOMETRY_CACHE_REVISION="cavai-work-0.7.4-mm"

# Report categories describe the actual findings, not mandatory review steps.
DIMENSIONS={'geometry_validity': '几何有效性', 'dimensions': '几何尺寸', 'spatial_structure': '空间结构', 'material_distribution': '材料空间分布', 'function': '功能正确性', 'assembly': '装配合理性', 'motion': '运动可行性', 'structure': '结构合理性', 'manufacturing': '可制造性', 'strength_stiffness': '强度与刚度的几何条件', 'maintenance': '维修与维护', 'safety': '安全性'}
FIELD_READS=("read_geometry","read_global_geometry","read_entity","search_geometry")


def read_key(tool,args,value):
    query={k:v for k,v in args.items() if k not in ("offset","limit","page_bytes")}
    if isinstance(value,dict) and value.get("next_offset") is None:
        if value.get("offset")==0 and value.get("kind")=="array" and all(
                isinstance(item,dict) and "value" in item for item in value.get("items",[])):
            value={"complete":True,"value":[item["value"] for item in value["items"]]}
        if value.get("offset")==0 and value.get("kind")=="object" and all(
                isinstance(item,dict) and "value" in item for item in value.get("items",[])):
            value={"complete":True,"value":{item["key"]:item["value"] for item in value["items"]}}
    return (tool,fingerprint(query),fingerprint(value))


FINDING_KINDS=("necessary_condition","risk","optimization","observation")

def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)

def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()

def query_key(name,args):
    def normalized(x):
        if type(x) is float and x.is_integer():
            return int(x)
        if isinstance(x,list):return [normalized(v) for v in x]
        if isinstance(x,dict):return {k:normalized(v) for k,v in x.items()}
        return x
    spatial={"classify_model_point","measure_box_occupancy","measure_cylinder_occupancy",
             "measure_entity_pair","measure_surface_alignment","trace_material_line","measure_section_properties",
             "check_void_connectivity","measure_face_direction","measure_face_thickness","check_rigid_motion"}
    return fingerprint([name,normalized(args) if name in spatial else args])

def file_hash(path):
    p=Path(path or "")
    if not p.is_file():return None
    h=hashlib.sha256()
    with p.open("rb") as stream:
        for b in iter(lambda:stream.read(1024*1024),b""):h.update(b)
    return h.hexdigest()

def geometry_key(document,upload):
    path=Path(str(upload.get("path") or ""))
    source=file_hash(path)
    from cad.format_router import measurement_path
    step=measurement_path(path)
    spatial=file_hash(step)
    # Do not reuse a geometry cache across an unidentified source.
    key=fingerprint([GEOMETRY_CACHE_REVISION,document.sha,source,spatial]) if source else None
    return key,str(step),spatial

class ReviewWork:
    def __init__(self,store,document,upload,settings,goal,scope,run_id,mode="review",prior=None,stage_dir=None):
        self.store=store;self.document=document;self.upload=upload;self.goal=goal;self.run_id=run_id
        self.mode=mode;self.lock=RLock();self.stage_dir=Path(stage_dir or STAGE_DIR)
        self.skill_online=bool(settings.get("skill_online",False))
        from agent.model_capabilities import deepseek_profile
        self.compact_geometry_memory=getattr(document,"demand_driven",False) or deepseek_profile(settings)
        self.geometry_key,self.spatial_path,self.spatial_sha=geometry_key(document,upload)
        # Task identity and execution client are separate. Only identical source,
        # objective, plan and Skill corpus can share a paused engineering job.
        from skills.registry import list_skills,load_skill
        corpus=[(s["name"],fingerprint(load_skill(s["name"])["content"])) for s in list_skills()]
        self.plan=document.manifest()
        view=upload.get("view_path") or upload.get("auto_view_path")
        self.scope_key=fingerprint([REVISION,scope,self.geometry_key or run_id,mode,goal,
            settings.get("vision_mode"),file_hash(view),corpus,self.plan])
        active=store.get("active",self.scope_key,"job") or {}
        self.identity=active.get("identity") or fingerprint([self.scope_key,run_id])
        old=store.get("job",self.identity,"meta")
        if old and old.get("execution")=="completed":
            self.identity=fingerprint([self.scope_key,run_id]);old=None
        store.put("active",self.scope_key,"job",{"identity":self.identity})
        self.evidence=store.all("evidence",self.identity)
        self.findings=store.all("finding",self.identity)
        from agent.requirements_source import source_requirements
        self.requirements = source_requirements(goal) if mode == "review" else {}
        self.outputs=store.all("output",self.identity)
        # Keep the original DB and old stage files intact. Leaked V1.1.7
        # control values are not usable prior model conclusions on resume.
        self.units={k:v for k,v in store.all("unit",self.identity).items()
                    if model_text(v.get("text"))}
        self.batches=store.all("batch",self.identity)
        for key,row in self.batches.items():
            unit=document.combine([document.unit_map[x] for x in row["source_unit_ids"]])
            if unit["id"]!=key:raise ValueError("历史合并窗口身份不匹配")
            document.unit_map[key]=unit
        self.skills=store.all("skill",self.identity)
        self.interactions=store.all("interaction",self.identity)
        self.review_context=store.get("review_context",self.identity,"current") or {}
        self.delivery_pending=bool((old or {}).get("delivery_pending",False))
        self.observation_index={query_key(v["tool"],v["arguments"]):v
            for v in self.evidence.values() if v.get("source")=="local_geometry"}
        self.read_evidence={}
        for row in self.evidence.values():
            if row["tool"] in FIELD_READS:
                self.read_evidence[read_key(row["tool"],row["arguments"],row["data"])]=row
        self.revision=int((old or {}).get("revision",0))
        self.resumed=bool(old)
        from urllib.parse import urlsplit
        self.model_origin={"model":settings.get("model"),"protocol":settings.get("api_format","chat"),
                           "host":urlsplit(settings.get("base_url") or "").hostname}
        self.run_models=dict((old or {}).get("run_models") or {})
        self.run_models[run_id]=self.model_origin
        self.cache_hits=0
        self.current_unit=""
        self.phase="preparing";self.execution="running";self.reason=""
        self.final_text=""
        self.stage_error=""
        self.prior=prior or {}
        self.persist_meta()
        self.publish()
        if self.outputs or self.findings:self.write_stage()

    def persist_meta(self):
        self.store.put_many([
            ("job",self.identity,"meta",{"schema":REVISION,"run_id":self.run_id,"goal":self.goal,
                "geometry_key":self.geometry_key,"source_sha256":self.document.sha,"plan":self.plan,
                "phase":self.phase,"execution":self.execution,"stop_reason":self.reason,
                "revision":self.revision,"filename":self.upload.get("filename",""),
                "mode":self.mode,"final_text":self.final_text,"delivery_pending":self.delivery_pending,
                "run_models":self.run_models}),
            ("run",self.run_id,"job",{"identity":self.identity,"model_origin":self.model_origin})
        ])
    def changed(self):
        self.revision+=1
        self.persist_meta()
        self.publish()

    def observe(self,kind,args,value,source="local_geometry",cache=False):
        # Evidence identity includes actual values, not merely arguments.
        # Different measured results can never overwrite an older fact.
        if kind in FIELD_READS:
            signature=read_key(kind,args,value)
            existing=self.read_evidence.get(signature)
            if existing:
                self.observation_index[query_key(kind,args)]=existing
                self.cache_hits+=1
                return existing
        key="E-"+fingerprint([self.document.sha,kind,args,value])[:20]
        if key not in self.evidence:
            row={"id":key,"source":source,"tool":kind,"arguments":args,"data":value}
            self.store.put("evidence",self.identity,key,row)
            self.evidence[key]=row
            if kind in FIELD_READS:self.read_evidence[signature]=row
            self.changed()
        if source=="local_geometry":
            self.observation_index[query_key(kind,args)]=self.evidence[key]
        if cache:self.cache_hits+=1
        return self.evidence[key]

    def input_record(self,unit):
        if unit["kind"]=="task_review":
            return self.observe("CAD定位摘要",{"unit_id":unit["id"]},
                {"source_sha256":self.document.sha,
                 "source_record_accessor":{"category":"source_windows","record_id":unit["id"],"pointer":"/overview"},
                 "scope":"定位摘要已随任务提供，精确字段可通过本地工具读取"},
                 source="cad_input_record")
        return self.observe("CAD输入窗口",{"unit_id":unit["id"]},
            {"source_sha256":self.document.sha,"window_sha256":digest(unit),
             "kind":unit["kind"],"frame_sha256":digest(self.document.frame_for(unit)),
             "face_ids":unit.get("face_ids",[]),
             "source_path_count":1 if unit["kind"]=="full" else len(unit.get("owned",[])),
             "source_record_accessor":{"category":"source_windows","record_id":unit["id"],
                                       "pointer":"/data" if unit["kind"]=="full" else "/owned"},
             "global_frame":"完整原始JSON" if unit["kind"]=="full" else unit.get("frame_mode","normal")},
             source="cad_input_record")

    def query(self,name,args,calculate):
        with self.lock:
            key=query_key(name,args)
            existing=self.observation_index.get(key)
            if existing is not None:
                self.cache_hits+=1
                return existing,True
            row=self.store.get("cache",self.geometry_key,key) if self.geometry_key else None
            legacy_key=fingerprint([name,args])
            if row is None and self.geometry_key and legacy_key!=key:
                row=self.store.get("cache",self.geometry_key,legacy_key)
            hit=row is not None
            if hit:value=row["data"]
            else:
                value=calculate()
                # Failed queries are not cached as geometry facts.
                if self.geometry_key:self.store.put("cache",self.geometry_key,key,{"data":value})
            before=self.revision
            evidence=self.observe(name,args,value,cache=hit)
            return evidence,hit or self.revision==before

    def note_skill(self,name,content,provenance=None,references=None):
        row={"name":name,"sha256":fingerprint(content),"content":content,
             "provenance":provenance or {},"references":references or []}
        if self.skills.get(name)!=row:
            self.skills[name]=row
            self.store.put("skill",self.identity,name,row)
            self.changed()

    def record_context(self,purpose,basis,principle,assumptions,limitations,evidence_ids):
        with self.lock:
            fields={"purpose":purpose,"basis":basis,"principle":principle,
                    "assumptions":assumptions,"limitations":limitations,
                    "evidence_ids":list(dict.fromkeys(evidence_ids))}
            if basis not in ("user_requirement","function_hypothesis","unknown"):
                raise ValueError("无效用途来源")
            if any(not isinstance(fields[k],str) or len(fields[k])>4000 for k in
                   ("purpose","principle","assumptions","limitations")) or not purpose.strip():
                raise ValueError("用途/工作原理记录不能为空或超长")
            if any(e not in self.evidence for e in fields["evidence_ids"]):
                raise ValueError("用途引用了不存在的证据")
            if basis=="function_hypothesis" and not fields["evidence_ids"]:
                raise ValueError("用途假设须引用真实输入或测量证据")
            if self.review_context!=fields:
                self.store.put("review_context",self.identity,"current",fields)
                self.review_context=fields;self.changed();self.write_stage()
            return {"saved":True,"basis":basis}

    def register(self,row):
        with self.lock:
            required=("title","condition","reasoning")
            if any(not isinstance(row.get(k),str) or not row[k].strip() for k in required):
                raise ValueError("判断必须有标题、核查事项和依据")
            if row.get("basis") not in ("user_requirement","function_hypothesis"):
                raise ValueError("区分明确要求与推测用途")
            if row.get("status") not in ("supported","contradicted","insufficient","not_applicable"):
                raise ValueError("未知判断状态")
            dimension=row.get("dimension","function")
            finding_kind=row.get("finding_kind","necessary_condition")
            if dimension not in DIMENSIONS or finding_kind not in FINDING_KINDS:
                raise ValueError("未知工程维度或判断性质")
            if row["status"]=="contradicted" and not str(row.get("consequence") or "").strip():
                raise ValueError("判定违反必要条件时须说明具体功能后果")
            if finding_kind!="necessary_condition" and row["status"] not in ("supported","insufficient"):
                raise ValueError("风险或优化建议仅登记有证据支持的观察或待验证风险；违反必要条件应单独登记")
            ids=list(dict.fromkeys(row.get("evidence_ids") or []))
            if any(x not in self.evidence for x in ids):raise ValueError("引用了尚未取得的证据")
            if row["status"] in ("supported","contradicted") and not ids:
                raise ValueError("明确条件判断需要实际几何证据或输入窗口引用")
            ident=str(row.get("id") or "F-"+fingerprint([row["condition"],row.get("location",""),row["basis"],dimension,finding_kind])[:12])
            if not ident or len(ident)>80:raise ValueError("无效判断编号")
            clean={k:row[k].strip() for k in required}
            clean.update({k:str(row.get(k) or "").strip() for k in ("recommendation","consequence")})
            clean.update(id=ident,basis=row["basis"],status=row["status"],evidence_ids=ids,
                         dimension=dimension,finding_kind=finding_kind,
                         location=str(row.get("location") or ""),severity=str(row.get("severity") or "unspecified"),
                         unit_id=self.current_unit)
            links=list(dict.fromkeys(row.get("requirement_ids") or []))
            if links and (row["basis"]!="user_requirement" or any(i not in self.requirements for i in links)):
                raise ValueError("判断只能关联本轮真实用户原文编号")
            if links:clean["requirement_ids"]=links
            old=self.findings.get(ident)
            if old and {k:v for k,v in old.items() if k not in {"unit_id","model_origin"}}=={k:v for k,v in clean.items() if k!="unit_id"}:
                return {"id":ident,"saved":True,"changed":False}
            if old and (old["status"]!=clean["status"] or old.get("finding_kind","necessary_condition")!=finding_kind):
                correction=str(row.get("correction_reason") or "").strip()
                if not correction:raise ValueError("改变既有判断状态时说明新增证据或修正原因")
                clean["correction_reason"]=correction
                self.store.put("revision",self.identity,ident+":"+str(self.revision),old)
            clean["model_origin"]=self.model_origin
            self.store.put("finding",self.identity,ident,clean)
            self.findings[ident]=clean;self.changed();self.write_stage()
            return {"id":ident,"saved":True,"changed":True}

    def register_batch(self,unit):
        key=unit["id"]
        row={"source_unit_ids":list(unit["source_unit_ids"])}
        if key not in self.batches:
            self.store.put("batch",self.identity,key,row);self.batches[key]=row
        self.document.unit_map[key]=unit

    def source_ids(self,unit_id):
        return self.batches.get(unit_id,{}).get("source_unit_ids",[unit_id])

    def start_unit(self,unit_id):
        self.current_unit=unit_id
        self.phase="engineering_review" if unit_id!="SYNTHESIS" else "synthesis"
        self.persist_meta();self.publish()

    def received(self,unit_id,request_id,text,finish_reason):
        # Actual visible assistant message only; no hidden reasoning.
        with self.lock:
            row={"unit_id":unit_id,"request_id":request_id,"text":text or "",
                 "finish_reason":finish_reason,"run_id":self.run_id,"model_origin":self.model_origin}
            self.outputs[request_id]=row
            try:
                self.store.put("output",self.identity,request_id,row)
            finally:
                if text:self.write_stage()
                self.publish()

    def finish_unit(self,unit_id,text,complete):
        text=model_text(text)
        if not text:raise ValueError("拒绝保存非模型正文的窗口结果")
        with self.lock:
            row={"id":unit_id,"text":text,"status":"completed" if complete else "partial",
                 "model_origin":self.model_origin}
            self.store.put("unit",self.identity,unit_id,row)
            self.units[unit_id]=row
            self.changed();self.write_stage()

    def done(self,unit_id):
        if self.units.get(unit_id,{}).get("status")=="completed":return True
        return any(unit_id in self.source_ids(k) for k,v in self.units.items() if v.get("status")=="completed")

    def coverage(self):
        from agent.requirements_source import coverage
        ids={x["id"] for x in self.plan}
        received={uid for x in self.outputs.values() for uid in self.source_ids(x["unit_id"])}
        reviewed={x for x in ids if self.done(x)}
        demand=getattr(self.document,"demand_driven",False)
        return {"mode":"on_demand" if demand else "source_windows",
                "total":len(ids),"read":len(reviewed),"received":len(ids&received),
                "complete_units":sorted(reviewed),"pending_units":sorted(ids-reviewed),
                "partial_units":sorted({x for k,v in self.units.items() if v.get("status")=="partial" for x in self.source_ids(k)}&ids-reviewed),
                "source_data_complete":not demand and ids<=received,"semantic_coverage_verified":False,"requirement_coverage":coverage(self),
                 "global_directory_first_window":bool(self.document.units[0]["kind"]=="full" or getattr(self.document,"initial_overview",False) or getattr(self.document,"overview_complete",False)),
                "review_status":"completed" if self.execution=="completed" else "partial",
                "resumed":self.resumed,
                "contributing_models":sorted({r["model_origin"]["model"] for r in list(self.units.values())+list(self.findings.values())
                                              if r.get("model_origin",{}).get("model")})}

    def has_output(self):
        return bool(self.findings or self.review_context or
                    any(r.get("source")=="local_geometry" for r in self.evidence.values()) or
                    any(x.get("text") for x in self.outputs.values()) or any(x.get("text") for x in self.units.values()))

    def snapshot(self):
        # Only small public previews are polled. Complete outputs remain
        # on disk and are available through the stage download endpoint.
        previews=[]
        for row in self.outputs.values():
            if row.get("text"):
                previews.append({"unit_id":row["unit_id"],"request_id":row["request_id"],
                                 "text":row["text"][:1200],"truncated":len(row["text"])>1200})
        return {"schema":"cavai-harness-work-2","identity":self.identity,"execution":self.execution,
            "phase":self.phase,"stop_reason":self.reason,"findings":list(self.findings.values()),
            "evidence_count":len(self.evidence),"nodes":[],"coverage":self.coverage(),
            "current_unit":self.current_unit,"output_count":len(previews),
            "review_context":self.review_context,"delivery_pending":self.delivery_pending,
            "recent_outputs":previews[-3:],"revision":self.revision,
            "stage_download_url":"/api/runs/"+self.run_id+"/stage" if (self.stage_dir/(self.run_id+".md")).is_file() else None,
            "stage_save_error":self.stage_error,
            "audit":{"complete":self.execution=="completed","issues":[]}}

    def publish(self):
        live_progress.tasks(self.run_id,self.snapshot())

    def archive_interactions(self,rows):
        with self.lock:
            new=[]
            for row in rows:
                ident=row["id"]
                if ident not in self.interactions:
                    new.append(("interaction",self.identity,ident,row))
            if new:
                self.store.put_many(new)
                for _,_,ident,row in new:self.interactions[ident]=row

    def memory(self,budget,unit_id,recent=None,exclude_evidence=(),exclude_skills=(),unit=None):
        from agent.context_engine import build_memory
        return build_memory(self,budget,unit_id,recent,exclude_evidence,exclude_skills,unit,
                            compact=self.compact_geometry_memory)

    def list_records(self,category):
        table={"findings":self.findings,"unit_results":self.units,"evidence":self.evidence,
               "skills":self.skills,"outputs":self.outputs,"plan":{v["id"]:v for v in self.plan},
               "interactions":self.interactions,"source_windows":self.document.unit_map,
               "requirements":self.requirements,
               "review_context":{"current":self.review_context},"prior_context":{"current":self.prior}}
        if category not in table:raise ValueError("未知工作记录类别")
        return table[category]

    def stage_markdown(self):
        cov=self.coverage()
        lines=["# CAVAI 工程工作成果（实际记录）","",
            "模型："+str(self.upload.get("filename") or ""),"",
            "目标："+self.goal,"",
            "工作状态："+self.execution,"",
            "本档案保留本次实际取得的模型输出、工程判断和几何证据。",""]
        if cov["mode"]!="on_demand":
            lines.append("输入响应 {}/{}，窗口自然结束 {}/{}。".format(
                cov["received"],cov["total"],cov["read"],cov["total"]))
        if self.reason:lines.extend(["停止原因："+self.reason,""])
        if self.review_context:
            lines+=["## 已登记的用途与边界","",encode(self.review_context),""]
        if self.findings:
            from reports.output_engineering import engineering_verdict,exact_groups
            lines+=["## 当前工程判定","",engineering_verdict(exact_groups(self.findings.values()))["summary"],"",                    "## 已登记的工程判断",""]
            for f in sorted(self.findings.values(),key=lambda x:(x["status"]!="contradicted",x["id"])):
                lines += ["### "+f["title"],"",f"维度：{DIMENSIONS.get(f.get('dimension','function'),'功能正确性')}；性质：{f.get('finding_kind','necessary_condition')}；状态：{f['status']}；依据：{f['basis']}；位置：{f['location']}",
                          f"条件：{f['condition']}",f"判断：{f['reasoning']}",
                          f"后果：{f['consequence']}",f"建议：{f['recommendation']}",
                          "证据："+", ".join(f["evidence_ids"]),""]

        measurements=[row for row in self.evidence.values()
                      if row["source"]=="local_geometry" and row["tool"] not in FIELD_READS]
        if measurements:
            from reports.output_engineering import evidence_summary
            lines+=["## 实际测量",""]
            for row in measurements:
                lines.append("- "+row["id"]+" · "+row["tool"]+" · "+evidence_summary(row))
            lines.append("")

        lines+=["## 已返回的模型结论",""]
        for u in self.units.values():
            lines.extend(["### "+u["id"]+" · "+u["status"],"",u["text"],""])
        lines+=["## API 实际可见输出原文",""]
        for r in self.outputs.values():
            if r["text"]:lines.extend(["### "+r["unit_id"]+" · "+r["request_id"]+" · "+str(r["finish_reason"]),"",r["text"],""])
        if self.final_text:lines+=["## 最终模型正文","",self.final_text,""]
        return "\n".join(lines)+"\n"

    def write_stage(self):
        if not self.has_output():return
        try:
            self.stage_dir.mkdir(parents=True,exist_ok=True)
            path=self.stage_dir/(self.run_id+".md")
            temp=path.with_suffix(".md.tmp")
            temp.write_text(self.stage_markdown(),encoding="utf-8")
            os.replace(temp,path)
            self.stage_error=""
        except OSError as exc:
            self.stage_error="阶段文件写入失败："+type(exc).__name__+"；保留SQLite及内存中的实际输出。"
        self.publish()

    def finish(self,status,reason="",final_text=""):
        self.execution=status;self.reason=reason;self.final_text=model_text(final_text)
        self.phase="finished";self.persist_meta();self.publish();self.write_stage()

    def export(self):
        return {"schema":REVISION,"geometry_key":self.geometry_key,"harness_work_id":self.identity,
            "model_fingerprint":self.document.sha,"review_goal":self.goal,"stop_reason":self.reason,
            "task_state":self.snapshot(),"stage_download_url":self.snapshot()["stage_download_url"]}
