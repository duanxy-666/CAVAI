# 检索本地及公开 Skill 文档，验证来源、许可和文本内容并维护能力库。
"""Runtime discovery of licensed public Skill documentation.

This is a metadata/search/download adapter, not a new professional Skill.
No downloaded program is executed. Public source bytes and revisions are
stored separately from the release and from task/model secrets.
"""
from __future__ import annotations
import base64
import hashlib
import json
import math
import os
import re
import time
from collections import Counter
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit, urljoin
import httpx
import yaml
from skills import registry

# Real upstream libraries; these are search starting points, not CAD-type rules.
SEED_REPOSITORIES = (
    "BaratiLab/mechanical-engineering-skills",
    "cmudrc/engineering-design-skills",
    "aa15107688191-collab/codex-mechanical-engineering-skills",
)
ALLOWED_HOSTS = {"api.github.com", "huggingface.co"}
LICENSES = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "0BSD"}
SAFE_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA = re.compile(r"^[0-9a-f]{40}$")
TEXT_SUFFIXES = {".md", ".txt", ".json", ".csv"}
MAX_DOC = 128 * 1024
MAX_LICENSE = 128 * 1024
MAX_API = 4 * 1024 * 1024
TTL = 24 * 3600

def directory():
    configured = os.environ.get("CAVAI_CAPABILITY_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    base = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else Path.home()/".local"/"share"
    return base/"CAVAI"/"capabilities"

def sha(data):
    return hashlib.sha256(data).hexdigest()

def blob_sha(data):
    return hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()

def identity(*items):
    return hashlib.sha256(json.dumps(items,ensure_ascii=False,sort_keys=True,
        separators=(",",":")).encode("utf8")).hexdigest()

def valid_repo(repo):
    return isinstance(repo,str) and bool(SAFE_REPO.fullmatch(repo)) and not any(x in (".","..") for x in repo.split("/"))

def valid_path(path):
    if not isinstance(path,str) or not path or len(path)>500 or "\\" in path or "\0" in path:
        return False
    p=PurePosixPath(path)
    return not p.is_absolute() and not any(s in ("","..",".") for s in path.split("/"))

def generic_query(text):
    """Only an abstract, short method-search phrase may leave this machine.

    This syntactic guard cannot prove that an arbitrary word is non-sensitive.
    Never pass CAD, user conversation, filenames, credentials or dimensions.
    """
    text=" ".join(str(text or "").split())
    if not 2<=len(text)<=120 or not re.fullmatch(r"[\w \-+(),.]+",text,re.UNICODE):
        raise ValueError("只允许2–120字符的公开专业方法关键词，不能包含路径、URL、JSON或模型数据")
    if re.search(r"(api.?key|password|secret|token\s*[=:]|catpart|catproduct|\.step\b|\.stp\b|sk-[a-z0-9]{8,})",text,re.I):
        raise ValueError("搜索关键词疑似包含私有文件或凭据")
    return text

def terms(text):
    text=str(text).casefold()
    words=re.findall(r"[a-z0-9]+",text)
    for run in re.findall(r"[\u3400-\u9fff]+",text):
        words.extend(run if len(run)==1 else [run[i:i+2] for i in range(len(run)-1)])
    return words

def ranked(query, rows, limit):
    """Local BM25-style lexical ranking, no paid model or embedding service."""
    q=Counter(terms(query))
    if not q:return []
    docs=[terms(str(r.get("name",""))+" "+str(r.get("name",""))+" "+str(r.get("description",""))) for r in rows]
    counts=[Counter(t) for t in docs]; n=len(rows)
    if not n:return []
    avg=max(1,sum(map(len,docs))/n)
    hits=Counter(w for c in counts for w in q if w in c)
    scored=[]
    for row,doc,c in zip(rows,docs,counts):
        score=sum(math.log(1+(n-hits[w]+.5)/(hits[w]+.5))*c[w]*2.2/(c[w]+1.2*(.25+.75*len(doc)/avg))
                  for w in q if c[w])
        if score:
            scored.append((score,row))
    return [dict(r,lexical_score=round(s,4)) for s,r in sorted(scored,key=lambda x:(-x[0],str(x[1].get("id",""))))[:limit]]

def parse_document(text):
    if len(text.encode("utf8"))>MAX_DOC or "\0" in text:
        raise ValueError("Skill文档过大或非文本")
    meta,body=registry._parse_frontmatter(text.replace("\r\n","\n"))
    name=meta.get("name","");desc=meta.get("description","")
    if not isinstance(name,str) or not registry.SKILL_NAME_RE.fullmatch(name):
        raise ValueError("无效上游Skill名称")
    if not isinstance(desc,str) or not 1<=len(desc)<=1024 or not body.strip():
        raise ValueError("无效上游Skill说明")
    return name,desc,body

def flagged(text):
    # Defense in depth, not a proof of safety. Never follow external instructions
    # to disclose data, change local permissions, install or execute programs.
    return bool(re.search(
        r"ignore\s+(all\s+)?(previous|prior|system)\s+instructions|"
        r"(reveal|exfiltrate|send|upload|print).{0,50}(api.?key|system prompt|secret|credentials)|"
        r"忽略.{0,8}(系统|之前|此前).{0,6}指令|"
        r"(上传|泄露|发送).{0,12}(密钥|密码|原始模型|私有文件)",
        text,re.I|re.S))

def license_matches(text,spdx):
    s=" ".join(text.casefold().split())
    if spdx=="MIT":return "permission is hereby granted" in s and "without restriction" in s and "copyright" in s
    if spdx=="Apache-2.0":return "apache license" in s and "version 2.0" in s
    if spdx.startswith("BSD-"):return "redistribution and use in source and binary forms" in s and "copyright" in s
    if spdx in ("ISC","0BSD"):return "permission to use, copy, modify" in s and "warranty" in s
    return False

def local_metadata():
    out=[]
    for row in registry.list_skills():
        name=row["name"]
        folder=registry.SKILLS_DIR/name
        try:source=json.loads((folder/"SOURCE.json").read_text("utf8"))
        except (OSError,ValueError):source={}
        out.append({"id":name,"name":name,"description":row["description"],
            "origin":"bundled","source":source.get("source",""),"commit":source.get("commit"),
            "license":source.get("license","unknown"),
            "status":"documentation_reference",
            "scripts_enabled":False,"engineering_validated":False,
            "byte_identity_verified":bool(source.get("byte_identity_verified")),
            "limitations":source.get("integration_limitations",
                "现有专业方法正文；不是已验证的CAD计算工具。")})
    return out

class PublicClient:
    """Only fixed public API hosts; bounded response, no API secrets or redirects elsewhere."""
    def __init__(self,transport=None,limit=32):
        self.transport=transport;self.limit=limit;self.requests=0;self.deadline=None
    def get(self,url,params=None,max_bytes=MAX_API):
        for _ in range(3):
            u=urlsplit(url)
            if u.scheme!="https" or u.hostname not in ALLOWED_HOSTS or u.username or u.password or u.port not in (None,443):
                raise ValueError("不允许的外部资源地址")
            if self.requests>=self.limit:raise RuntimeError("本轮公开Skill网络请求安全预算已用完；保留已有能力")
            remaining=(self.deadline-time.monotonic()) if self.deadline else 12.0
            if remaining<=0:raise RuntimeError("本次外部检索时间预算已用完")
            self.requests+=1
            try:
                with httpx.Client(transport=self.transport,timeout=httpx.Timeout(min(12.0,remaining),connect=min(6.0,remaining)),
                    follow_redirects=False,trust_env=False,headers={"User-Agent":"CAVAI/0.5.0",
                    "Accept":"application/json, text/plain, */*"}) as client:
                    with client.stream("GET",url,params=params) as r:
                        if r.status_code in (301,302,303,307,308):
                            url=urljoin(str(r.url),r.headers["location"]);params=None
                            continue
                        if r.status_code!=200:
                            raise RuntimeError("公开来源HTTP "+str(r.status_code))
                        data=bytearray()
                        for chunk in r.iter_bytes():
                            if self.deadline and time.monotonic()>self.deadline:
                                raise RuntimeError("外部检索时间预算已用完")
                            data.extend(chunk)
                            if len(data)>max_bytes:raise ValueError("外部资源超过单次大小边界")
                        return bytes(data)
            except httpx.HTTPError as exc:
                raise RuntimeError("公开来源网络不可用："+type(exc).__name__) from exc
        raise RuntimeError("公开来源重定向过多")
    def json(self,url,params=None,max_bytes=MAX_API):
        try:return json.loads(self.get(url,params,max_bytes))
        except (UnicodeError,ValueError) as exc:raise ValueError("公开来源未返回有效JSON") from exc

class CapabilityLibrary:
    def __init__(self,path=None,online=False,transport=None):
        from agent.record_store import Store
        self.path=Path(path or directory())
        self.store=Store(self.path/"library.sqlite3")
        self.online=bool(online) and os.environ.get("CAVAI_SKILL_OFFLINE","").lower() not in ("1","true","yes")
        self.client=PublicClient(transport)
        self.query_cache={}
    def all(self,category):return self.store.all(category,"library")
    def get(self,category,key):return self.store.get(category,"library",key)
    def put(self,category,key,value):self.store.put(category,"library",key,value)
    def inventory(self):
        return local_metadata()+[r["meta"] for r in self.all("package").values()]
    def usable(self):
        disabled=self.all("disabled")
        return [r for r in self.inventory() if r["id"] not in disabled and r.get("status")!="blocked"]
    def _cache(self,key,fetch,ttl=TTL):
        row=self.get("http_cache",key)
        if row and time.time()-row["at"]<ttl:return row["value"]
        val=fetch()
        self.put("http_cache",key,{"at":time.time(),"value":val})
        return val
    def _gh_info(self,repo):
        if not valid_repo(repo):raise ValueError("无效仓库")
        return self._cache("gh-info:"+repo,lambda:self.client.json("https://api.github.com/repos/"+repo))
    def _gh_tree(self,repo):
        info=self._gh_info(repo)
        if info.get("private") or info.get("disabled"):raise ValueError("非公开可用仓库")
        branch=info.get("default_branch","")
        if not isinstance(branch,str) or not branch:raise ValueError("没有默认分支")
        def fetch():
            c=self.client.json("https://api.github.com/repos/"+repo+"/commits/"+quote(branch,safe=""))
            commit=c.get("sha","");tree=c.get("commit",{}).get("tree",{}).get("sha","")
            if not SHA.fullmatch(commit) or not SHA.fullmatch(tree):raise ValueError("未取得固定Git版本")
            obj=self.client.json("https://api.github.com/repos/"+repo+"/git/trees/"+tree,{"recursive":"1"})
            if obj.get("truncated"):raise ValueError("仓库树被截断，未将其视为完整索引")
            files={e["path"]:{"sha":e.get("sha"),"size":e.get("size",0)}
                for e in obj.get("tree",[]) if e.get("type")=="blob" and e.get("mode") in ("100644","100755")
                and valid_path(e.get("path"))}
            return {"provider":"github","repo":repo,"commit":commit,"files":files,
                "license":(info.get("license") or {}).get("spdx_id","unknown"),
                "description":str(info.get("description") or "")[:300]}
        return self._cache("gh-tree:"+repo,fetch)
    def _hf_tree(self,kind,repo):
        if kind not in ("models","datasets","spaces") or not valid_repo(repo):raise ValueError("无效HF公开仓库")
        def fetch():
            info=self.client.json("https://huggingface.co/api/"+kind+"/"+repo)
            if info.get("private") or info.get("gated"):raise ValueError("非公开HF仓库")
            commit=info.get("sha","")
            if not SHA.fullmatch(commit):raise ValueError("HF没有固定版本")
            tags=info.get("tags",[])
            lic=(info.get("cardData") or {}).get("license")
            if not isinstance(lic,str):
                lic=next((x.split(":",1)[1] for x in tags if isinstance(x,str) and x.startswith("license:")),"unknown")
            lic=next((x for x in LICENSES if x.lower()==lic.lower()),lic)
            files={e["rfilename"]:{"sha":e.get("blobId") or e.get("blob_id"),"size":e.get("size",0)}
                for e in info.get("siblings",[]) if valid_path(e.get("rfilename"))}
            return {"provider":"huggingface","kind":kind,"repo":repo,"commit":commit,
                "files":files,"license":lic,"description":str(info.get("description") or "")[:300]}
        return self._cache("hf-tree:"+kind+":"+repo,fetch)
    def _candidates(self,tree):
        files=tree["files"]
        for path in files:
            if PurePosixPath(path).name!="SKILL.md" or any(x.startswith(".") and x not in (".agents",".claude") for x in PurePosixPath(path).parts):
                continue
            if any(x in ("_template","templates","examples","tests") for x in PurePosixPath(path).parts[:-1]):continue
            if files[path].get("size",0)>MAX_DOC:continue
            folder=str(PurePosixPath(path).parent)
            name=PurePosixPath(folder).name or tree["repo"].split("/")[-1]
            cid="S-"+identity(tree["provider"],tree.get("kind",""),tree["repo"],tree["commit"],path)[:24]
            origin=(f"https://github.com/{tree['repo']}/blob/{tree['commit']}/{path}" if tree["provider"]=="github" else
                    "https://huggingface.co/"+("" if tree.get("kind")=="models" else tree["kind"]+"/")+tree["repo"]+"/blob/"+tree["commit"]+"/"+path)
            meta={"id":cid,"name":name,"description":tree["description"],"origin":"remote_candidate",
                "provider":tree["provider"],"repo":tree["repo"],"kind":tree.get("kind",""),
                "commit":tree["commit"],"path":path,"source":origin,"license":tree["license"],
                "status":"not_downloaded","scripts_enabled":False,"engineering_validated":False}
            # Save only relevant path metadata, not the full repository.
            prefix="" if folder=="." else folder+"/"
            own={k:v for k,v in files.items() if k.startswith(prefix)}
            docs={k:v for k,v in own.items() if k==path or
                ((k.startswith(prefix+"references/") or k.startswith(prefix+"assets/")) and PurePosixPath(k).suffix.lower() in TEXT_SUFFIXES)}
            # Pick nearest license from skill folder / ancestors.
            licenses=[]
            for parent in [PurePosixPath(path).parent]+list(PurePosixPath(path).parents)[1:]:
                pre="" if str(parent)=="." else parent.as_posix()+"/"
                candidates=[k for k in files if k.startswith(pre) and "/" not in k[len(pre):]
                    and k[len(pre):].lower() in ("license","license.md","license.txt","copying","copying.txt")]
                if candidates:
                    licenses=sorted(candidates);break
            meta["license_paths"]=licenses[:2]
            meta["reference_count"]=len(docs)-1
            meta["requires_external_execution"]=any(k.startswith(prefix+"scripts/") for k in own)
            # A manifest never grants the execution or trust of a retrieved package.
            yield meta,{"meta":meta,"files":{**docs,**{k:files[k] for k in licenses[:2]}}}
    def search(self,query,search_online=False,limit=6):
        q=generic_query(query);limit=max(1,min(10,int(limit)))
        local=ranked(q,self.usable(),limit)
        result={"query":q,"local":local,"remote":[],"online_attempted":False,
                "note":"本地词法相关性不是专业适用性；仅选择相关方法，不能用Skill替代证据。"}
        if not search_online:return result
        if not self.online:
            result["online_status"]="disabled";return result
        key=identity("remote-query",q.casefold())
        prior=self.get("search_cache",key)
        if prior and time.time()-prior["at"]<prior["ttl"]:
            return dict(result,remote=[r for r in prior["rows"] if r["id"] not in self.all("disabled") and not self.get("package",r["id"])][:limit],online_status="cached",
                source_errors=prior.get("errors",[]),network_requests=0)
        before=self.client.requests;result["online_attempted"]=True;self.client.deadline=time.monotonic()+28
        errors=[];trees=[];repos=[]
        # GitHub public repository search (code search requires authentication).
        try:
            obj=self.client.json("https://api.github.com/search/repositories",
                {"q":q+" skill in:name,description,readme","per_page":5})
            repos=[r.get("full_name") for r in obj.get("items",[]) if valid_repo(r.get("full_name"))][:3]
            if obj.get("incomplete_results"):errors.append("GitHub搜索不完整")
        except (RuntimeError,ValueError,KeyError) as exc:errors.append("GitHub搜索："+str(exc)[:120])
        # Search known public catalogs as well as newly discovered repositories.
        for repo in list(dict.fromkeys(repos+list(SEED_REPOSITORIES)))[:5]:
            try:trees.append(self._gh_tree(repo))
            except (RuntimeError,ValueError,KeyError) as exc:errors.append(repo+"："+str(exc)[:100])
        # HF Hub repository metadata search; not a global full-text SKILL.md search.
        # HF search is based on public repository names; one abstract phrase per kind.
        for kind in ("datasets","spaces","models"):
            try:
                arr=self.client.json("https://huggingface.co/api/"+kind,{"search":q.replace(' ','-'),"limit":3})
                if not isinstance(arr,list):raise ValueError("非仓库列表")
                for r in arr[:1]:
                    repo=r.get("id") or r.get("modelId")
                    if valid_repo(repo):trees.append(self._hf_tree(kind,repo))
            except (RuntimeError,ValueError,KeyError) as exc:errors.append("HF "+kind+"："+str(exc)[:100])
        candidates={}
        existing={r["id"] for r in self.inventory()}|set(self.all("disabled"))
        for tree in trees:
            for meta,row in self._candidates(tree):
                if meta["id"] in existing or meta["license"] not in LICENSES or not meta["license_paths"]:continue
                candidates[meta["id"]]=row
        selected=ranked(q,[v["meta"] for v in candidates.values()],min(12,limit))
        # Store only shortlisted candidates so no invented candidate can trigger a fetch.
        for r in selected:self.put("candidate",r["id"],candidates[r["id"]])
        ttl=TTL if not errors else 300
        self.put("search_cache",key,{"at":time.time(),"ttl":ttl,"rows":selected,"errors":errors[:8]})
        result.update(remote=selected[:limit],online_status="partial" if errors else "ok",
                      source_errors=errors[:8],network_requests=self.client.requests-before)
        return result
    def _download(self,row,path,max_bytes=MAX_DOC):
        meta=row["meta"];files=row["files"]
        if path not in files or not valid_path(path):raise ValueError("仅允许已登记的Skill文本资源")
        repo=meta["repo"];commit=meta["commit"]
        if not valid_repo(repo) or not SHA.fullmatch(commit):raise ValueError("无效来源")
        if meta["provider"]=="github":
            obj=self.client.json("https://api.github.com/repos/"+repo+"/contents/"+quote(path,safe="/"),
                {"ref":commit},max_bytes=max_bytes*2+4096)
            if obj.get("type")!="file" or obj.get("encoding")!="base64":
                raise ValueError("非普通文本文件")
            data=base64.b64decode(obj["content"],validate=False)
            expected=files[path].get("sha")
            if not isinstance(expected,str) or blob_sha(data)!=expected or obj.get("sha")!=expected:
                raise ValueError("Git blob校验失败")
        elif meta["provider"]=="huggingface":
            prefix="" if meta["kind"]=="models" else meta["kind"]+"/"
            data=self.client.get("https://huggingface.co/"+prefix+repo+"/resolve/"+commit+"/"+quote(path,safe="/"),max_bytes=max_bytes)
            expected=files[path].get("sha")
            if expected and SHA.fullmatch(expected) and blob_sha(data)!=expected:
                raise ValueError("HF blob校验失败")
        else:raise ValueError("未知来源")
        if len(data)>max_bytes:raise ValueError("文本大小超限")
        text=data.decode("utf8")
        if "\0" in text or text.startswith("version https://git-lfs.github.com/spec/"):
            raise ValueError("非普通UTF8文档")
        return text,sha(data)
    def _get_bundled(self,name):
        row=registry.load_skill(name)
        if flagged(row["content"]):raise ValueError("Skill正文包含可疑越权指令")
        meta=next(r for r in local_metadata() if r["id"]==name)
        return {"name":name,"content":row["content"],"references":row.get("reference_paths",[]),
            "provenance":meta,"scope":"本地预装文档参考；未执行外部脚本"}
    def load(self,name):
        if self.get("disabled",name):raise ValueError("此Skill已由用户停用")
        if any(r["id"]==name for r in local_metadata()):
            return self._get_bundled(name)
        row=self.get("package",name)
        if row:
            if flagged(row["content"]):raise ValueError("此Skill文档包含可疑越权指令，未加载")
            return self._result(row)
        if not self.online:raise ValueError("联网发现已关闭；只能使用本地内容")
        row=self.get("candidate",name)
        if row is None:raise KeyError("只能加载已列出的本地Skill或实际搜索候选ID")
        self.client.deadline=time.monotonic()+22
        meta=dict(row["meta"])
        if meta["license"] not in LICENSES or not meta.get("license_paths"):raise ValueError("许可不明确")
        notices={}
        for p in meta["license_paths"]:
            txt,dig=self._download(row,p,MAX_LICENSE)
            if not license_matches(txt,meta["license"]):raise ValueError("许可证正文与声明不匹配")
            notices[p]={"text":txt,"sha256":dig}
        text,dig=self._download(row,meta["path"])
        actual,desc,body=parse_document(text)
        if flagged(text):
            self.put("disabled",name,{"reason":"可疑越权指令","at":time.time()})
            raise ValueError("外部Skill包含可疑越权指令，已隔离")
        folder=str(PurePosixPath(meta["path"]).parent)
        prefix="" if folder=="." else folder+"/"
        refs={k[len(prefix):]:k for k in row["files"] if k.startswith(prefix) and
              (k.startswith(prefix+"references/") or k.startswith(prefix+"assets/"))}
        meta.update(name=actual,description=desc,origin="cached_external",status="documentation_reference",
            sha256=dig,byte_identity_verified=meta["provider"]=="github",
            engineering_validated=False,limitations="未经专业效能验证；只读文档，外部脚本、求解器和安装指令不执行。")
        pkg={"meta":meta,"source_text":text,"content":body,"licenses":notices,
             "files":row["files"],"references":refs}
        self.put("package",name,pkg)
        return self._result(pkg)
    def _result(self,pkg):
        m=pkg["meta"]
        return {"name":m["id"],"skill_name":m["name"],"content":pkg["content"],
            "references":list(pkg["references"])[:80],"provenance":m,
            "scope":"公开外部文档参考；不是已验证的工程规则；外部脚本不可执行"}
    def reference(self,name,path):
        if self.get("disabled",name):raise ValueError("Skill已停用")
        pkg=self.get("package",name)
        if not pkg:
            r=registry.read_skill_reference(name,path)
            if flagged(r["content"]):raise ValueError("引用含可疑越权指令")
            return r
        if path not in pkg["references"]:raise ValueError("未登记的参考资料")
        key=identity(name,path)
        cached=self.get("reference",key)
        if cached:return cached
        if not self.online:raise ValueError("引用尚未缓存，当前联网关闭")
        self.client.deadline=time.monotonic()+12
        txt,dig=self._download(pkg,pkg["references"][path])
        if flagged(txt):raise ValueError("引用含可疑越权指令")
        val={"skill_name":name,"relative_path":path,"content":txt,"sha256":dig}
        self.put("reference",key,val)
        return val
    def disable(self,ident,reason):
        if not any(r["id"]==ident for r in self.inventory()) and not self.get("candidate",ident):
            raise ValueError("未知Skill")
        self.put("disabled",ident,{"reason":str(reason)[:300],"at":time.time()})
    def enable(self,ident):
        # User may enable a known valid package, but a blocked remote candidate
        # must still pass all checks when retrieved.
        with self.store.connection() as c:
            c.execute("DELETE FROM records WHERE category='disabled' AND owner='library' AND key=?",(ident,))
    def usage(self,work):
        for ident,row in work.skills.items():
            key=identity(work.identity,ident,row["sha256"])
            self.put("usage",key,{"skill_id":ident,"name":row.get("provenance",{}).get("name",ident),
                "work_id":work.identity,"geometry_key":work.geometry_key,
                "content_sha256":row["sha256"],"status":"used_in_review","at":time.time()})
    def counts(self):
        return {"bundled":len(local_metadata()),"cached":len(self.all("package")),
            "disabled":len(self.all("disabled")),"usage":len(self.all("usage")),
            "candidate_experiences":len(self.all("experience"))}
