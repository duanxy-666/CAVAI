# 管理有证据的工程方法候选、跨几何案例、人工审核与经验召回。
"""Cross-model experience proposals; advisory learning, never self-written rules.

The model may propose a reusable method supported by existing judgments.
Only the local human review endpoint can approve/reject it. Exact text
deduplication is not semantic equivalence. Geometry identities distinguish cases.
"""
import time
from skills.library import identity,ranked

def clean(value,label,max_chars):
    if not isinstance(value,str) or not value.strip() or len(value)>max_chars:
        raise ValueError(label+"不能为空或超长")
    return value.strip()

def propose(library,work,title,method,applicability,counterexamples,finding_ids):
    title=clean(title,"经验标题",140);method=clean(method,"复用方法",2400)
    applicability=clean(applicability,"适用前提",1000)
    counterexamples=clean(counterexamples,"失效条件/反例",1000)
    if not work.geometry_key:raise ValueError("模型源身份不完整，不能积累跨模型经验")
    if not finding_ids or len(finding_ids)>12:raise ValueError("请引用1–12项真实工程判断")
    findings=[]
    for key in dict.fromkeys(finding_ids):
        row=work.findings.get(key)
        if not row or row.get("finding_kind","necessary_condition")!="necessary_condition" or row["status"] not in ("supported","contradicted") or not row.get("evidence_ids"):
            raise ValueError("候选经验必须关联实际已登记、有证据的条件判断")
        if any(e not in work.evidence for e in row["evidence_ids"]):
            raise ValueError("引用证据不存在")
        # Preserve the actual record and exact evidence fingerprints, not
        # all private CAD or an untraceable model assertion.
        findings.append({"finding":row,"evidence":[
            {"id":e,"source":work.evidence[e]["source"],"tool":work.evidence[e]["tool"],
             "arguments":work.evidence[e]["arguments"],
             "data_sha256":identity(work.evidence[e]["data"])}
            for e in row["evidence_ids"]]})
    ident="X-"+identity(" ".join(method.casefold().split()),
        " ".join(applicability.casefold().split())," ".join(counterexamples.casefold().split()))[:24]
    old=library.get("experience",ident)
    case={"geometry_key":work.geometry_key,"source_sha256":work.document.sha,"work_id":work.identity,
          "findings":findings,"at":time.time()}
    record=old or {"id":ident,"name":title,"title":title,"description":method+" "+applicability,
                   "method":method,"applicability":applicability,"counterexamples":counterexamples,
                   "status":"candidate","cases":{},"created_at":time.time(),
                   "rule_enabled":False}
    # A repeated evaluation of the same geometry is not independent evidence.
    record["cases"][work.geometry_key]=case
    record["case_count"]=len(record["cases"])
    record["updated_at"]=time.time()
    library.put("experience",ident,record)
    return {"id":ident,"status":record["status"],"distinct_geometry_cases":record["case_count"],
            "rule_enabled":False,"note":"候选方法不是工程真值，需人工复核；不会自动生成或执行Rule。"}

def search(library,query,limit=6,include_candidates=False):
    rows=[]
    for row in library.all("experience").values():
        if row["status"]!="reviewed_advisory" and not (include_candidates and row["status"]=="candidate"):
            continue
        rows.append({k:row[k] for k in ("id","name","description","method","applicability",
             "counterexamples","status","case_count","rule_enabled")})
    return {"matches":ranked(query,rows,max(1,min(10,int(limit)))),
            "note":"经验是方法参考，不是当前模型证据；重新验证其前提。候选未审核，不作为确定性Rule。"}

def review(library,ident,decision,reason):
    row=library.get("experience",ident)
    if not row:raise KeyError("未知经验")
    reason=clean(reason,"审核理由",2000)
    if decision=="approve":
        if len(row["cases"])<2:
            raise ValueError("至少需要两个不同几何来源的记录，才允许审核为跨模型经验；这仍不是普适性证明")
        row["status"]="reviewed_advisory"
    elif decision=="reject":row["status"]="rejected"
    elif decision=="reset":row["status"]="candidate"
    else:raise ValueError("未知审核操作")
    row["review"]={"decision":decision,"reason":reason,"at":time.time()}
    row["rule_enabled"]=False
    library.put("experience",ident,row)
    return row
