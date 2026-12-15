# 对已登记工程成果做确定性分类、去重、证据展示及报告排版。
"""Deterministic report organization from actual registered work.

This module does not infer new engineering facts, change statuses, invent
locations, or turn missing evidence into a pass. Original model output is
archived separately. Report rendering consumes plain text and escapes HTML.
"""
from __future__ import annotations
from datetime import datetime, timezone, timedelta
import base64
import html
import json
from pathlib import Path
from agent.review_work import DIMENSIONS, FINDING_KINDS

STATUS={
    "contradicted":"必要条件不满足","supported":"条件有证据支持",
    "insufficient":"尚未验证","not_applicable":"不适用"}
BASIS={"user_requirement":"用户明确要求","function_hypothesis":"用途假设","unknown":"用途未确认"}
SEVERITY={
    "critical":("严重",0),"严重":("严重",0),"high":("较高",1),"major":("较高",1),
    "高":("较高",1),"medium":("中等",2),"中":("中等",2),
    "minor":("较低",3),"low":("较低",3),"低":("较低",3),
    "info":("提示",4),"suggestion":("建议",4),
}
ORDER={"contradicted":0,"risk":1,"insufficient":2,"supported":3,"optimization":4,"not_applicable":5,"observation":6}
ADVISORY={"risk":"工程风险","optimization":"优化建议","observation":"测量结论"}

def group_key(row):
    k=row.get("finding_kind","necessary_condition")
    return row["status"] if k=="necessary_condition" else k
LIMIT_NOTICE="结论以本次评测目标、识别用途及实际登记的证据和判断为范围；未核查项单独列出，不抵消已有反证。程序检查证据引用和部分数值关系，不独立复核全部工程推理。"

def beijing_now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")

def normalized(text):
    return " ".join(str(text or "").split())

def severity(row):
    return SEVERITY.get(str(row.get("severity","")).casefold(),("未评级",5))

def exact_groups(rows):
    """Merge only truly identical statements, not ambiguous semantic matches."""
    groups={}
    keys=("title","condition","basis","status","location","reasoning","consequence","recommendation","severity","dimension","finding_kind")
    for row in rows:
        row={"dimension":"function","finding_kind":"necessary_condition",**row}
        if row.get("status") not in STATUS or row["dimension"] not in DIMENSIONS or row["finding_kind"] not in FINDING_KINDS:
            raise ValueError("未知报告判断状态或分类")
        if row["finding_kind"]!="necessary_condition" and row["status"] not in ("supported","insufficient"):
            raise ValueError("风险或优化建议状态无效")
        if row["status"] in ("supported","contradicted") and not row.get("evidence_ids"):
            raise ValueError("明确判断缺少证据引用")
        k=tuple(normalized(row.get(a)) for a in keys)
        if k in groups:
            g=groups[k]
            g["evidence_ids"]=list(dict.fromkeys(g["evidence_ids"]+list(row.get("evidence_ids") or [])))
            g["source_finding_ids"].append(row["id"])
        else:
            g={a:row.get(a,"") for a in keys}
            g.update(id=row["id"],evidence_ids=list(row.get("evidence_ids") or []),source_finding_ids=[row["id"]])
            groups[k]=g
    return sorted(groups.values(),key=lambda r:(ORDER[group_key(r)],severity(r)[1],r["id"]))

def evidence_summary(row):
    """Human-readable measurements from recorded values, never model inference."""
    data=row.get("data")
    if not isinstance(data,dict):return "原始记录见证据详情。"
    def scalar(value):
        return str(value) if isinstance(value,(int,float,str)) else ""
    def xyz(key):
        v=data.get(key)
        return "("+", ".join(map(str,v))+")" if isinstance(v,list) and len(v)==3 else ""
    m=data.get("measurement")
    if m=="point_classification":
        state={"inside":"实体内部","outside":"实体外部","boundary":"实体边界","unknown":"无法确定"}.get(data.get("classification"),"状态未记录")
        return "测点 "+xyz("point_mm")+" mm："+state+"。"
    if m in ("box_occupancy","cylinder_occupancy"):
        location=("盒体 "+xyz("min_mm")+" 至 "+xyz("max_mm")+" mm" if m=="box_occupancy" else
                  "圆柱起点 "+xyz("origin_mm")+" mm，轴向 "+xyz("direction")+"，半径 "+scalar(data.get("radius_mm"))+" mm，高度 "+scalar(data.get("height_mm"))+" mm")
        parts=[location]
        for key,label in (("occupied_volume_mm3","实体占据体积"),("free_volume_mm3","空余体积")):
            if isinstance(data.get(key),(int,float)):parts.append(label+" "+format(data[key],".6g")+" mm³")
        if isinstance(data.get("occupied_fraction"),(float,int)):
            parts.append("占据率 "+format(data["occupied_fraction"]*100,".4g")+"%")
        return "；".join(parts)+"。（显示值取有效数字，完整精度见证据 JSON。）"
    metrics={
        "entity_pair":(("minimum_distance_mm","最短距离","mm"),("overlap_volume_mm3","相交体积","mm³"),("common_face_area_mm2","共同面面积","mm²")),
        "surface_alignment":(("unsigned_axis_angle_deg","轴系夹角","°"),("parallel_axis_offset_mm","平行轴偏距","mm"),("parallel_plane_offset_mm","平面偏距","mm"),("diameter_b_minus_a_mm","B-A直径差","mm")),
        "material_line":(("material_length_mm","材料段总长","mm"),("free_length_mm","空余段总长","mm"),("unknown_length_mm","未确定段总长","mm")),
        "section_properties":(("area_mm2","截面积","mm²"),("I_u_mm4","截面惯性矩 Iu","mm⁴"),("I_v_mm4","截面惯性矩 Iv","mm⁴"),("W_u_mm3","截面模量 Wu","mm³"),("W_v_mm3","截面模量 Wv","mm³")),
        "void_connectivity":(("free_component_count","自由实体分量数",""),("free_volume_mm3","自由体积","mm³")),
        "rigid_path":(("min_sampled_distance_mm","采样最短距离","mm"),("clearance_lower_bound_mm","计算间隙下界","mm"),("poses_checked","实际计算姿态数","")),
    }
    if m=="topological_tunnels":
        return f"独立贯通通道 {data['independent_tunnel_count']} 个。欧拉特征 {data['euler_characteristic']}。"+data["scope"]
    if m=="section_openings":
        parts=[]
        for r in data.get("openings",[]):
            d=r.get("diameter_mm",r.get("fitted_diameter_mm"))
            if d is not None:
                parts.append(f"开口 {r['loop_index']} 直径 {d:.6g} mm")
        return "截面 "+xyz("origin_mm")+" mm，闭合开口 "+str(data["opening_count"])+" 个。"+"，".join(parts)
    if m in metrics:
        fields=[label+" "+format(data[key],".6g")+" "+unit for key,label,unit in metrics[m] if type(data.get(key)) in (int,float)]
        states={"same_free_solid_component":"起终点属于同一自由实体分量","different_separated_components":"起终点自由分量分离",
                "endpoint_not_free":"起点或终点不在自由空间","overlap_witness":"发现实际相交姿态",
                "clearance_violation_witness":"发现指定间隙不满足的姿态","positive_clearance_bound":"指定路径获得正间隙计算下界"}
        state=data.get("outcome") or data.get("relation")
        if state:fields.append(states.get(state,str(state)))
        return "；".join(fields)+"。"+str(data.get("scope",""))
    if m in ("face_direction","face_thickness"):
        key="signed_draft_deg" if m=="face_direction" else "thickness_mm"
        unit="°" if m=="face_direction" else "mm"
        lo,hi=data.get("min_sample"),data.get("max_sample")
        result=("采样范围 "+format(lo[key],".6g")+" 至 "+format(hi[key],".6g")+" "+unit+"；") if lo and hi else "无有效数值样本；"
        return result+"有效样本 "+str(data.get("valid_samples",0))+"。"+str(data.get("scope",""))
    if row.get("source")=="local_geometry":return "本地几何查询或计算记录；精确返回值见详情。"
    return "输入几何或工程记录；来源及原始字段见详情。"


def evidence_excerpt(row):
    data=row.get("data")
    s=json.dumps(data,ensure_ascii=False,sort_keys=True,indent=2)
    args=json.dumps(row.get("arguments") or {},ensure_ascii=False,sort_keys=True)
    return {"id":row["id"],"source":row.get("source",""),"tool":row.get("tool",""),
        "summary":evidence_summary(row),"arguments":args[:1600],"arguments_truncated":len(args)>1600,
        "preview":s[:2200],"truncated":len(s)>2200}

def engineering_verdict(issues):
    """Aggregate registered judgments, independently of execution coverage."""
    counts={s:sum(group_key(r)==s for r in issues) for s in STATUS}
    advisories={s:sum(group_key(r)==s for r in issues) for s in ("risk","optimization")}
    observation_count=sum(group_key(r)=="observation" for r in issues)
    failures=[r for r in issues if group_key(r)=="contradicted"]
    explicit=any(r["basis"]=="user_requirement" for r in failures)
    inferred=any(r["basis"]=="function_hypothesis" for r in failures)
    observations=[r for r in issues if group_key(r)=="observation" and r["status"]=="supported"]
    if observations and all(group_key(r)=="observation" for r in issues):
        headline=observations[0]["title"].rstrip("。")
        summary="。".join(dict.fromkeys(r["title"].rstrip("。") for r in observations))+"。"
        if len(observations)!=len(issues):summary+="另有测量口径待核查。"
        return {"overall_status":"observed","headline":headline,"summary":summary,
                "counts":counts,"advisory_counts":advisories,"observation_count":observation_count}
    if explicit:
        headline="评测不通过：存在不满足的设计要求"
    elif failures:
        headline="按本次识别用途评测不通过：必要功能条件不成立"
    else:
        headline="尚无已登记的有效反证；整体功能尚未证实"
    summary=headline+"。"
    summary+="已登记 {} 项不满足条件、{} 项待验证、{} 项有证据支持。".format(
        counts["contradicted"],counts["insufficient"],counts["supported"])
    if advisories["risk"] or advisories["optimization"]:
        summary+="另有 {} 项工程风险、{} 项优化建议，不计入功能失败或已满足条件。".format(advisories["risk"],advisories["optimization"])
    if failures:
        summary+="关键失败："+"；".join(str(r["title"]) for r in failures[:3])+"。"
    if inferred:
        summary+="基于识别用途的失败结论限于对应功能前提，不代表其他用途均不可行。"
    return {"overall_status":"fail" if failures else "inconclusive",
            "headline":headline,"summary":summary,"counts":counts,"advisory_counts":advisories,"observation_count":observation_count}


def make_document(*,filename,model_id,goal,context,rows,evidence,skills,coverage,status,stop_reason=""):
    if status not in ("completed","partial"):
        raise ValueError("无效报告执行状态")
    if not rows:raise ValueError("没有已登记工程判断，不能生成正式工程报告")
    issues=exact_groups(rows)
    used={e for r in issues for e in r["evidence_ids"]}|set(context.get("evidence_ids",[]))
    missing=used-set(evidence)
    if missing:raise ValueError("报告引用了缺失证据")
    verdict=engineering_verdict(issues)
    groups={}
    for number,r in enumerate(issues,1):
        r["number"]=number
        key=(normalized(r["condition"]),normalized(r["location"]),r["basis"],r["dimension"])
        if r["finding_kind"]=="necessary_condition":groups.setdefault(key,set()).add(r["status"])
        r["group_key"]=group_key(r)
        r["dimension_label"]=DIMENSIONS[r["dimension"]]
        r["status_label"]=(STATUS[r["status"]] if r["finding_kind"]=="necessary_condition" else
            ADVISORY[r["finding_kind"]]+(" · 有证据支持" if r["status"]=="supported" else " · 待核查"))
        r["basis_label"]=BASIS.get(r["basis"],r["basis"])
        r["severity_label"]=severity(r)[0]
    conflicts_between_records=sum("contradicted" in states and "supported" in states for states in groups.values())
    warnings=[]
    contributors=coverage.get("contributing_models",[])
    if status=="partial":warnings.append("本次只交付已登记的结果。"+("结束原因："+stop_reason+"。" if stop_reason else "其余范围待核查。"))
    if not context and verdict["overall_status"]!="observed": warnings.append("本轮未登记结构化用途与工作原理；以下结论以各条判断的明确前提为准。")
    if conflicts_between_records:
        warnings.append(f"{conflicts_between_records} 组同条件、同位置判断同时存在支持与矛盾记录；未擅自合并或消除，需进一步复核。")
    actual_skills=[]
    for key,r in skills.items():
        prov=r.get("provenance") or {}
        actual_skills.append({"id":key,"name":prov.get("name",key),"source":prov.get("source",""),
            "commit":prov.get("commit"),"content_sha256":r.get("sha256"),"license":prov.get("license",""),
            "engineering_validated":False,"limitations":prov.get("limitations","仅实际使用的方法文档。")})
    return {"schema":"cavai-readable-report-1","title":"CAVAI 工程评测报告",
        "filename":filename,"model_id":model_id,"created_at_beijing":beijing_now(),"goal":goal,
        "report_status":status,**verdict,
        "purpose":context.get("purpose") or "未登记",
        "purpose_basis":BASIS.get(context.get("basis","unknown"),"用途未确认"),
        "principle":context.get("principle",""),"assumptions":context.get("assumptions",""),
        "limitations":context.get("limitations",""),"purpose_evidence_ids":context.get("evidence_ids",[]),
        "issues":issues,"coverage":coverage,"warnings":warnings,
        "dimension_counts":[{"dimension":d,"label":label,"registered":sum(r["dimension"]==d for r in issues)}
                            for d,label in DIMENSIONS.items() if any(r["dimension"]==d for r in issues)],
        "contributing_models":contributors,
        "skills":actual_skills,"evidence":[evidence_excerpt(evidence[k]) for k in sorted(used)],
        "notice":LIMIT_NOTICE}

SECTIONS=(("contradicted","已判定不满足的必要条件"),("risk","工程风险"),
          ("insufficient","待验证条件"),("supported","已有证据支持的条件"),
          ("optimization","优化建议"),("not_applicable","不适用条件"),("observation","测量结论"))

def coverage_text(coverage):
    if coverage.get("mode")=="on_demand":
        return "按用户目标调用本地几何工具，实际核查范围见各项证据。"
    return "几何窗口有响应 {}/{}，自然完成 {}/{}。".format(
        coverage.get("received",0),coverage.get("total",0),coverage.get("read",0),coverage.get("total",0))


def markdown(doc):
    lines=["# CAVAI 工程评测报告",f"模型：{doc['filename']} · {doc['created_at_beijing']}",
           "评测目标："+doc["goal"],"## 1. 核心结论",doc["summary"],*doc["warnings"],
           "## 2. 结构用途与工作原理",doc["purpose"]+"（"+doc["purpose_basis"]+"）"]
    for k,label in (("principle","工作原理"),("assumptions","适用假设"),("limitations","未验证范围")):
        if doc.get(k):lines.append("**"+label+"：** "+doc[k])
    if doc.get("dimension_counts"):
        lines.append("已登记判断涉及："+"；".join(d["label"]+" "+str(d["registered"])+" 项" for d in doc["dimension_counts"])+"。未列维度不表示已通过。")
    evidence={r["id"]:r for r in doc["evidence"]}
    for idx,(status,title) in enumerate(SECTIONS,3):
        rows=[r for r in doc["issues"] if group_key(r)==status]
        if not rows:continue
        lines.append("## "+str(idx)+". "+title+"（"+str(len(rows))+" 项）")
        for r in rows:
            lines.extend([f"### {r['number']:02d}  {r['title']}",r.get("dimension_label","")+" · "+r["status_label"]+" · "+r["basis_label"]+" · "+r["severity_label"],
                "**位置：** "+(r["location"] or "未定位"),("**必要条件：** " if r.get("finding_kind","necessary_condition")=="necessary_condition" else "**评测事项：** ")+r["condition"],
                "**判断依据：** "+r["reasoning"]])
            if r["consequence"]:lines.append("**功能后果：** "+r["consequence"])
            if r["recommendation"]:lines.append("**修改或复核建议：** "+r["recommendation"])
            for ident in r["evidence_ids"]:
                lines.append("- "+ident+"："+evidence[ident].get("summary","详见证据 JSON。"))
    lines+=["## 验证边界",doc["notice"],
        coverage_text(doc["coverage"]),
        "## 附录 · 来源与复核","模型："+doc["model_id"],
        "完整原始测量值、Skill 来源、模型原始正文及历史修订另行保存。"]
    if doc.get("contributing_models"):lines.append("阶段成果来源："+"、".join(doc["contributing_models"]))
    return "\n\n".join(lines).strip()+"\n"

def preview_image(path):
    if not path:return ""
    p=Path(path)
    try:
        if not p.is_file() or p.stat().st_size>8*1024*1024:return ""
        b=p.read_bytes()
    except OSError:return ""
    mime="image/png" if b.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg" if b.startswith(b"\xff\xd8") else ""
    if not mime:return ""
    return f'<figure class="preview"><img alt="实际CAD原始预览" src="data:{mime};base64,{base64.b64encode(b).decode()}"><figcaption>实际本地模型预览；本图没有自动推断或虚构的问题标注。</figcaption></figure>'

def render_html(doc,preview_path=None):
    e=lambda x:html.escape(str(x or ""),quote=True)
    field=lambda label,value:f'<div class="field"><dt>{e(label)}</dt><dd>{e(value)}</dd></div>' if value else ""
    evidence={v["id"]:v for v in doc["evidence"]}
    def evidence_panel(ids):
        blocks=[]
        for ident in ids:
            v=evidence[ident]
            blocks.append(f'<div class="evidence"><b>{e(ident)}</b><p>{e(v["tool"])} · {e(v["source"])}</p><pre>{e(v["arguments"])}</pre><pre>{e(v["preview"])}</pre>'+
                ('<small>显示节选；完整值见报告 JSON。</small>' if v["truncated"] or v["arguments_truncated"] else '')+'</div>')
        return "".join(blocks) or '<p class="muted">未形成实际证据。</p>'
    cards=[]
    for i,r in enumerate(doc["issues"],1):
        evidence_details=evidence_panel(r["evidence_ids"])
        cards.append(f'''<article class="issue {e(group_key(r))}"><div class="issue-top"><span class="issue-no">{i:02d}</span>
        <div><div class="tags">{e(r.get("dimension_label",""))} · {e(r["status_label"])} · {e(r["basis_label"])} · {e(r["severity_label"])}</div><h3>{e(r["title"])}</h3></div></div>
        <dl>{field("位置",r["location"] or "未定位")}{field("必要条件" if r.get("finding_kind","necessary_condition")=="necessary_condition" else "评测事项",r["condition"])}{field("判断依据",r["reasoning"])}{field("功能后果",r["consequence"])}{field("修改或复核建议",r["recommendation"])}</dl>
        {('<ul class="measurements">'+''.join('<li>'+e(evidence[ident].get("summary","详见证据"))+' <small>'+e(ident)+'</small></li>' for ident in r["evidence_ids"])+'</ul>') if r["evidence_ids"] else ''}
        <details><summary>查看原始证据与测量参数</summary>{evidence_details}</details></article>''')
    groups=[]
    for status,title in SECTIONS:
        items=[card for card,r in zip(cards,doc["issues"]) if group_key(r)==status]
        if items:groups.append('<section><h2>'+e(title)+' <small>('+str(len(items))+' 项)</small></h2>'+''.join(items)+'</section>')
    warnings="".join('<p class="warning">'+e(s)+'</p>' for s in doc["warnings"])
    skills="".join(f'<tr><td>{e(s["name"])}</td><td>{e(s["source"])}</td><td>{e(s["commit"] or "未锁定上游提交（预装快照）")}</td><td>{e(s["limitations"])}</td></tr>' for s in doc["skills"])
    counts=doc["counts"]
    css='''*{box-sizing:border-box}body{margin:0;background:#f3f6f8;color:#19374b;font:15px/1.75 "Microsoft YaHei","Noto Sans CJK SC",system-ui,sans-serif}main{max-width:1120px;margin:auto;padding:36px 28px 60px}header{border-bottom:1px solid #d6e0e8;padding-bottom:22px}h1{font-size:31px;margin:8px 0 10px;letter-spacing:-.02em}h2{font-size:20px;margin:30px 0 14px}h3{font-size:18px;margin:3px 0 0}.eyebrow{font-size:12px;font-weight:bold;letter-spacing:.13em;color:#557992}.muted,small,figcaption{color:#667e90;font-size:12px}.meta{color:#60778b;overflow-wrap:anywhere}.verdict{padding:22px 24px;background:#fff;border:1px solid #d9e3eb;border-radius:10px;margin:24px 0 14px}.verdict h2{margin:6px 0 8px;font-size:22px}.counts{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}.metric{background:#fff;border:1px solid #d9e3eb;padding:13px 15px;border-radius:8px}.metric b{display:block;font-size:24px;font-weight:740}.metric span{font-size:12px;color:#526c80}.issue{padding:20px;background:#fff;border:1px solid #d6e1e9;border-left:4px solid #86a6b4;border-radius:9px;margin-bottom:13px;break-inside:avoid}.issue.contradicted{border-left-color:#af6250}.issue.insufficient{border-left-color:#b99b66}.issue.supported{border-left-color:#579081}.issue-top{display:flex;align-items:flex-start;gap:14px}.issue-no{font-size:19px;color:#56798e;font-weight:bold}.tags{font-size:12px;color:#60778b}.field{display:grid;grid-template-columns:92px 1fr;gap:12px;padding:7px 0;white-space:pre-wrap;overflow-wrap:anywhere}.field dt{font-size:13px;font-weight:bold;color:#567184}.field dd{margin:0}dl{margin:13px 0 0}details{border-top:1px solid #e2e9ee;margin-top:14px;padding-top:11px}summary{cursor:pointer;font-weight:600;color:#366582;font-size:13px}.evidence{margin:12px 0;background:#f4f7fa;padding:12px;border-radius:6px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#e8eef3;padding:10px;border-radius:5px;font:12px/1.55 Consolas,monospace}table{border-collapse:collapse;width:100%;font-size:13px;background:white}td,th{padding:10px;border:1px solid #dce4eb;text-align:left;vertical-align:top;overflow-wrap:anywhere}th{background:#e9f0f5}.warning{border-left:3px solid #c29d60;background:#fffdf5;padding:10px 14px}.panel{background:#fff;padding:17px 20px;border:1px solid #d9e3eb;border-radius:9px}.preview{margin:16px 0 0}.preview img{display:block;width:100%;max-height:500px;object-fit:contain;background:white;border:1px solid #d6e0e7;border-radius:8px}.preview figcaption{margin-top:7px}@media(max-width:660px){main{padding:20px 14px}.counts{grid-template-columns:repeat(2,1fr)}.field{grid-template-columns:1fr;gap:0}.issue{padding:15px}}@media print{body{background:white}main{padding:0}details{break-inside:avoid}.issue{break-inside:avoid}}'''
    purpose_details=field("工作原理",doc["principle"])+field("适用假设",doc["assumptions"])+field("未验证范围",doc["limitations"])
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
    <title>{e(doc["title"])}</title><style>{css}.measurements{{padding:10px 12px 10px 30px;background:#f6f8fa;font-size:13px;overflow-wrap:anywhere}}.measurements li{{margin:4px 0}}.issue .field dd{{line-height:1.75}}@media print{{.issue{{break-inside:auto}}}}</style></head><body><main>
    <header><div class="eyebrow">CAVAI / ENGINEERING REVIEW</div><h1>{e(doc["title"])}</h1>
    <div class="meta">{e(doc["filename"])} · {e(doc["created_at_beijing"])}（北京时间）</div>
    <p>{e(doc["goal"])}</p></header>
    <section class="verdict"><div class="eyebrow">01 / 核心结论</div><h2>{e(doc["headline"])}</h2><p>{e(doc["summary"])}</p></section>
    <div class="counts">{''.join(f'<div class="metric"><span>{e(STATUS[k])}</span><b>{counts[k]}</b></div>' for k in ("contradicted","insufficient","supported","not_applicable"))}</div>
    {warnings}<h2>02 / 用途与工作原理</h2><section class="panel"><h3>{e(doc["purpose"])}</h3><p class="muted">{e(doc["purpose_basis"])}</p><dl>{purpose_details}</dl>
    {('<details><summary>用途依据</summary>'+evidence_panel(doc["purpose_evidence_ids"])+'</details>') if doc["purpose_evidence_ids"] else ''}</section>
    {preview_image(preview_path)}
    {('<p class="meta">已登记判断涉及：'+e("；".join(d["label"]+" "+str(d["registered"])+" 项" for d in doc.get("dimension_counts",[])))+'。未列维度不表示已通过。</p>') if doc.get("dimension_counts") else ''}
    {''.join(groups)}
    <h2>验证范围</h2><section class="panel"><p>{e(doc["notice"])}</p>
    <p class="muted">{html.escape(coverage_text(doc["coverage"]))}</p>
    <details><summary>附录：模型来源与专业方法</summary><p>阶段成果来源：{e('、'.join(doc.get("contributing_models") or [doc["model_id"]]))}。不代表独立交叉验证。</p>
    {('<table><thead><tr><th>实际 Skill</th><th>来源</th><th>版本</th><th>使用边界</th></tr></thead><tbody>'+skills+'</tbody></table>') if skills else '<p class="muted">本轮未加载专业 Skill。</p>'}</details>
    <p class="muted">原始模型输出与完整证据在本地报告 JSON 及原始分析档案中独立保存。</p></section>
    </main></body></html>'''
