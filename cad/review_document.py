# 组织结构化 CAD 文档、源字段归属、拓扑依赖及关联几何窗口，并提供字段恢复。
"""One exact CAD document; spatially related, dependency-aware review windows.

Complete source fields have a unique owner. Dependency copies in a local
window are exact originals, never substituted by guessed geometry.
Local JSON is authoritative; compact global context is a projection,
explicitly not the full source. No reverse model generation.
"""
from functools import cached_property
from collections import defaultdict, deque
import json
import math
import os
from cad.geometry_transport import encode,size,digest,input_tokens
from agent.token_budget import TokenCounter

def largest_prefix(sequence,accept):
    """Grow, then bisect the largest fitting consecutive prefix."""
    if not sequence or not accept(sequence[:1]):return 0
    lo=1
    while lo<len(sequence):
        hi=min(len(sequence),2*lo)
        if accept(sequence[:hi]):lo=hi;continue
        while hi-lo>1:
            mid=(lo+hi)//2
            if accept(sequence[:mid]):lo=mid
            else:hi=mid
        break
    return lo

def rows(value,path,limit,cost=size):
    """Recursive JSON-path records; split oversized leaves without rounding."""
    item={"path":path,"value":value}
    if cost(item)<=limit:
        yield item
    elif isinstance(value,(dict,list)):
        yield {"path":path,"container":"object" if isinstance(value,dict) else "array","length":len(value)}
        for k,v in (value.items() if isinstance(value,dict) else enumerate(value)):
            yield from rows(v,path+[k],limit,cost)
    elif isinstance(value,str):
        yield {"path":path,"container":"string","length":len(value)}
        offset=0
        while offset<len(value):
            remain=value[offset:]
            n=largest_prefix(remain,lambda x:cost({"path":path,"offset":offset,"text":x})<=limit)
            if not n:raise ValueError("单个字符串字符无法装入当前几何窗口")
            yield {"path":path,"offset":offset,"text":remain[:n]}
            offset+=n
    else:
        raise ValueError("单个JSON标量超过可用输入空间")

def packs(records,limit,cost=size):
    """Greedy exact prefix packing, checked against the serialized block."""
    records=list(records)
    while records:
        n=largest_prefix(records,lambda part:cost(part)<=limit)
        if not n:raise ValueError("单条精确几何记录超出当前模型容量")
        yield records[:n]
        records=records[n:]

def restore(records):
    """Test/audit utility: compare JSON fields, not reconstructed CAD."""
    items={};containers={};strings=defaultdict(list)
    for r in records:
        path=tuple(r["path"])
        if "value" in r or "container" in r:
            if path in items or path in containers:raise ValueError("重复所有权")
            if "value" in r:items[path]=r["value"]
            else:containers[path]=(r["container"],r["length"])
        else:strings[path].append((r["offset"],r["text"]))
    child=defaultdict(list)
    for p in set(items)|set(containers):
        if p:child[p[:-1]].append(p[-1])
    def get(p):
        if p in items:return items[p]
        typ,count=containers[p]
        if typ=="string":
            end=0;parts=[]
            for offset,txt in sorted(strings[p]):
                if offset!=end:raise ValueError("字符串片段缺失")
                end+=len(txt);parts.append(txt)
            if end!=count:raise ValueError("字符串长度不符")
            return "".join(parts)
        ks=child[p]
        if len(ks)!=count:raise ValueError("源字段缺失")
        if typ=="array":return [get(p+(i,)) for i in range(count)]
        return {k:get(p+(k,)) for k in ks}
    return get(())

class CADDocument:
    def __init__(self,data,settings,counter=None,overhead_tokens=0,prompt_cost=None,*,demand_driven=False):
        self.demand_driven=demand_driven
        self.data=data
        self.sha=digest(data)
        self.g=data.get("geometry") or {}
        self.t=self.g.get("structured_topology") or {}
        self.nodes=self.t.get("nodes") or []
        self.by_id={n["id"]:n for n in self.nodes}
        if len(self.by_id)!=len(self.nodes):raise ValueError("拓扑实体ID重复")
        self.index={n["id"]:i for i,n in enumerate(self.nodes)}
        self.legacy=self.t.get("legacy_to_node") or {}
        self.face_ids={self.legacy[f["face_id"]]:f for f in self.g.get("faces",[])
                       if f.get("face_id") in self.legacy}
        self.edge_ids={self.legacy[e["edge_id"]]:e for e in self.g.get("edges",[])
                       if e.get("edge_id") in self.legacy}
        self.counter=counter or TokenCounter(settings)
        self.capacity_tokens=input_tokens(settings)
        self.overhead_tokens=overhead_tokens
        self.prompt_cost=prompt_cost
        # Do not consume the full advertised input context on the first
        # request: retain space for subsequent tool results and work memory.
        # Source fidelity is unaffected; exact records remain locally owned.
        try:
            fill=float(os.environ.get("CAVAI_WINDOW_FILL_RATIO","0.90"))
        except ValueError:
            raise ValueError("CAVAI_WINDOW_FILL_RATIO 必须是 0.6 至 1.0 的小数")
        if not math.isfinite(fill) or not 0.6<=fill<=1.0:
            raise ValueError("CAVAI_WINDOW_FILL_RATIO 必须是 0.6 至 1.0 的小数")
        self.window_fill_ratio=fill
        # bounds denotes the effective locally planned request input budget.
        self.bounds=self.raw_available()
        if self.bounds<=0:raise ValueError("指令和工具定义已占满模型输入容量")
        if demand_driven:
            self.frame=self.task_overview()
            unit={"id":"REVIEW","kind":"task_review","source_sha256":self.sha,"face_ids":[],
                  "overview":self.frame}
            self.units=[unit]
            self.unit_map={"REVIEW":unit}
            return
        self.adjacency=defaultdict(set)
        for faces in (self.t.get("edge_to_faces") or {}).values():
            for f in faces:
                self.adjacency[f].update(x for x in faces if x!=f)
        self.overview_complete=False
        self.frame=self.coarse_geometry()
        self.groups=self.face_groups()
        self.group_by_face={f:g["id"] for g in self.groups for f in g["faces"]}
        self.group_map={g["id"]:g for g in self.groups}
        self.initial_overview=False
        if not self.fits(self.unit("U0001","region",[])):
            self.frame={k:self.overview[k] for k in ("scope","unit","bounds","counts")}
            self.frame["limitation"]="全局框架容量不足；完整目录可通过read_global_geometry回读。"
        self.units=self.build()
        self.unit_map={u["id"]:u for u in self.units}

    def text_cost(self,unit):
        if self.prompt_cost is not None:return self.prompt_cost(self,unit)
        return self.counter.json({"global_geometry":self.frame_for(unit),
                                  "current_exact_geometry":unit,"feature_groups":self.groups_for(unit)})

    def raw_available(self):
        planned=math.floor(self.capacity_tokens*self.window_fill_ratio)
        available=self.counter.raw_limit(planned)-self.overhead_tokens
        return min(available,self.counter.raw_limit(8500)) if self.demand_driven else available

    def fits(self,unit):
        return self.text_cost(unit)<=self.raw_available()

    def unit(self,ident,kind,records,faces=(),support=(),fragmented=False,frame_mode="normal"):
        return {"id":ident,"kind":kind,"source_sha256":self.sha,"owned":list(records),
                "face_ids":list(faces),"support":list(support),
                "fragmented_dependencies":fragmented,"frame_mode":frame_mode}

    def coarse_geometry(self):
        # Original features, relations and all other fields are assigned to
        # source windows. Keep only global locators on subsequent windows.
        return {"scope":"全局几何定位目录；详细字段见源窗口及read_global_geometry",
            "unit":self.overview["unit"],"bounds":self.overview["bounds"],"counts":self.overview["counts"],
            "solids":self.overview["solids"],
            "source_access":{"geometry":"read_geometry","directory":"read_global_geometry"}}

    def task_overview(self):
        geo=self.g
        def fields(row,keys):
            return {key:row[key] for key in keys if key in row}
        planar=sorted((f for f in geo.get("faces",[]) if f.get("surface_type")=="plane"),
                      key=lambda f:f.get("area") or 0,reverse=True)
        groups=(geo.get("rotary_sections") or {}).get("groups",[])
        return {
            "format":geo.get("source_format") or self.data.get("document_type"),
            "unit":geo.get("coordinate_unit","mm"),"bounds":geo.get("bounding_box_mm"),
            "counts":fields(geo,("solid_count","face_count","edge_count","face_type_counts","hole_candidate_count")),
            "solids":[fields(s,("solid_id","volume","bounding_box_mm")) for s in geo.get("solids",[])[:4]],
            "largest_planar_faces":[fields(f,("face_id","area","center_of_mass","normal")) for f in planar[:8]],
            "rotary_group_count":len(groups),
            "validity":geo.get("local_rules",[]),
            "limitations":self.data.get("source_limitations",[])[:4],
            "scope":"定位摘要。面和实体仅列样例；全部几何可本地查询。孔候选数量不能当作总孔数。"
        }

    @cached_property
    def overview(self):
        # Column tables are readable numeric CAD data. All original
        # non-projected values are in owned source records, not dropped.
        faces=[];edges=[];vertices=[]
        for n in self.nodes:
            p=n.get("properties") or {};nid=n["id"]
            if n["type"]=="face":
                f=self.face_ids.get(nid,{})
                surface=p.get("surface") or {}
                faces.append([nid,f.get("face_id"),f.get("solid_ids"),f.get("surface_type",surface.get("type")),
                    f.get("center_of_mass"),p.get("bbox"),f.get("area",p.get("area")),f.get("normal"),
                    f.get("axis_origin"),f.get("axis_direction"),f.get("radius"),n.get("orientation"),
                    [[l.get("wire_id"),l.get("role"),[[c.get("edge_id"),c.get("orientation")]
                     for c in l.get("coedges",[])] ] for l in p.get("loops",[])]])
            elif n["type"]=="edge":
                e=self.edge_ids.get(nid,{})
                edges.append([nid,e.get("edge_id"),e.get("curve_type"),e.get("length",p.get("length")),
                    [c.get("id") for c in n.get("children",[])],e.get("center_of_mass"),
                    (p.get("curve") or {}).get("end_points"),(self.t.get("edge_to_faces") or {}).get(nid,[])])
            elif n["type"]=="vertex":
                vertices.append([nid,p.get("point")])
        # Older/base-only extractions still supply actual legacy rows.
        graph=self.g.get("feature_graph") or {}
        return {"scope":"客观空间关系目录；类型/区域不等同于功能。完整精确字段见各窗口。",
            "unit":self.g.get("coordinate_unit","mm"),"bounds":self.g.get("bounding_box_mm"),
            "counts":{k:self.g.get(k) for k in ("solid_count","face_count","edge_count","face_type_counts","hole_candidate_count")},
            "solids":[{k:s.get(k) for k in ("solid_id","volume","bounding_box_mm","center_of_mass","face_count")} for s in self.g.get("solids",[])],
            "rotary_sections":self.g.get("rotary_sections",{}),"features":graph.get("features",[]),"relations":graph.get("relationships",[]),
            "faces":{"columns":["node","face","solids","surface","center","bbox","area","normal","axis_origin","axis_direction","radius","orientation","loops[wire,role,edges]"],
                     "rows":faces} if faces else self.g.get("faces",[]),
            "edges":{"columns":["node","edge","curve","length","vertices","center","endpoints","incident_faces"],"rows":edges} if edges else self.g.get("edges",[]),
            "vertices":{"columns":["node","point"],"rows":vertices},
            "extraction":self.g.get("extraction"),"source_limitations":self.data.get("source_limitations",[]),
            "rules":self.g.get("local_rules",[])}

    def descendants(self,nid):
        found=set();stack=[nid]
        while stack:
            x=stack.pop()
            if x in found or x not in self.by_id:continue
            found.add(x)
            n=self.by_id[x]
            stack.extend(c.get("id") for c in n.get("children",[]) if isinstance(c,dict))
            if n["type"]=="face":
                for loop in n.get("properties",{}).get("loops",[]):
                    stack.extend(c.get("edge_id") for c in loop.get("coedges",[]))
        return found

    def face_groups(self):
        """Disjoint scheduling groups from the existing observed geometric regions.
        Grouping does not certify physical equality, simplify or remove any face.
        Shared-boundary traversal is secondary to keeping a feature together.
        """
        faces={n["id"] for n in self.nodes if n["type"]=="face"}
        def key(n):
            f=self.face_ids.get(n,{})
            return (tuple(f.get("solid_ids") or []),tuple(f.get("center_of_mass") or [0,0,0]),n)
        parent={f:f for f in faces}
        def find(f):
            while parent[f]!=f:
                parent[f]=parent[parent[f]];f=parent[f]
            return f
        def union(a,b):
            x,y=find(a),find(b)
            if x!=y:parent[max(x,y)]=min(x,y)
        features=[]
        for group in (self.g.get("feature_graph") or {}).get("features",[]):
            # Hole candidates are interpretations, not a geometry grouping rule.
            if group.get("type") not in ("cylindrical_region","planar_region"):continue
            ids=sorted({self.legacy.get(f,f) for f in group.get("evidence_face_ids",[])}&faces)
            if ids:
                for f in ids[1:]:union(ids[0],f)
                features.append((group.get("feature_id"),ids))
        buckets=defaultdict(list)
        for f in sorted(faces,key=key):buckets[find(f)].append(f)
        labels=defaultdict(list)
        for fid,ids in features:
            if fid:labels[find(ids[0])].append(fid)
        groups=[{"id":"G-"+digest(sorted(fs))[:16],"faces":fs,
                 "feature_ids":sorted(set(labels[k]))}
                for k,fs in buckets.items()]
        # Adjacent groups travel together, but each complete group is kept contiguous.
        by_face={f:g["id"] for g in groups for f in g["faces"]}
        by_group={g["id"]:g for g in groups}
        adjacency=defaultdict(set)
        for f in faces:
            adjacency[by_face[f]].update(by_face[x] for x in self.adjacency[f]
                                        if x in by_face and by_face[x]!=by_face[f])
        order=lambda gid:key(by_group[gid]["faces"][0])
        todo=set(by_group);out=[]
        for seed in sorted(todo,key=order):
            if seed not in todo:continue
            todo.remove(seed);q=deque([seed])
            while q:
                gid=q.popleft();out.append(by_group[gid])
                for neighbor in sorted(adjacency[gid]&todo,key=order):
                    todo.remove(neighbor);q.append(neighbor)
        return out

    def face_order(self):
        return [f for g in self.groups for f in g["faces"]]

    def groups_for(self,unit):
        if not unit.get("face_ids"):return []
        ids=sorted({self.group_by_face[f] for f in unit.get("face_ids",[]) if f in self.group_by_face})
        selected=set(unit.get("face_ids",[]))
        return [{"id":gid,"feature_ids":self.group_map[gid]["feature_ids"],
                 "total_faces":len(self.group_map[gid]["faces"]),
                 "window_faces":sum(f in selected for f in self.group_map[gid]["faces"])}
                for gid in ids if len(self.group_map[gid]["faces"])>1]

    def build(self):
        full={"id":"FULL","kind":"full","source_sha256":self.sha,"data":self.data,
              "face_ids":list(self.face_ids),"owned":[],"support":[]}
        if self.fits(full):return [full]
        units=[];owned=set()
        def make(kind,records,faces=(),support=(),fragmented=False,frame_mode="normal"):
            return self.unit("U%04d"%(len(units)+1),kind,records,faces,support,fragmented,frame_mode)
        def add(unit):
            if not self.fits(unit):raise ValueError("当前窗口无法装入实际输入预算")
            units.append(unit)
        # Deduct the actual empty window, not a fraction of model capacity.
        blank=make("region_fragment",[],fragmented=True)
        record_limit=self.raw_available()-self.text_cost(blank)
        if record_limit<=0:raise ValueError("输入容量不足以容纳精确几何记录")
        count=self.counter.json

        def node_record(nid):
            return {"path":["geometry","structured_topology","nodes",self.index[nid]],"value":self.by_id[nid]}

        def split(record):
            if "text" in record:
                t=record["text"]
                if len(t)<=1:raise ValueError("单个字符串字符超过当前窗口容量")
                mid=len(t)//2
                return [{**record,"text":t[:mid]},
                        {**record,"offset":record["offset"]+mid,"text":t[mid:]}]
            if "value" not in record:
                raise ValueError("单条几何路径超过输入容量")
            # The entire record failed an actual request-template fit.
            # Split the value one structural step further.
            return list(rows(record["value"],record["path"],max(1,count(record)-1),count))

        def pack_records(kind,records,faces=(),fragmented=False):
            pending=list(records)
            while pending:
                n=largest_prefix(pending,lambda part:self.fits(make(kind,part,faces,fragmented=fragmented)))
                if n:
                    add(make(kind,pending[:n],faces,fragmented=fragmented));pending=pending[n:]
                else:
                    parts=split(pending[0])
                    if parts==[pending[0]]:raise ValueError("精确几何记录无法继续拆分")
                    pending=parts+pending[1:]

        # Preserve every non-node source field and its original path.
        metadata=[{"path":[],"container":"object","length":len(self.data)}]
        for k,v in self.data.items():
            if k!="geometry":
                metadata.extend(rows(v,[k],record_limit,count));continue
            metadata.append({"path":[k],"container":"object","length":len(v)})
            for gk,gv in v.items():
                if gk!="structured_topology" or not isinstance(gv,dict):
                    metadata.extend(rows(gv,[k,gk],record_limit,count));continue
                metadata.append({"path":[k,gk],"container":"object","length":len(gv)})
                for tk,tv in gv.items():
                    if tk=="nodes":metadata.append({"path":[k,gk,tk],"container":"array","length":len(tv)})
                    else:metadata.extend(rows(tv,[k,gk,tk],record_limit,count))
        for n in self.nodes:
            if n["type"] not in {"face","wire","edge","vertex"}:
                metadata.extend(rows(n,["geometry","structured_topology","nodes",self.index[n["id"]]],record_limit,count))
                owned.add(n["id"])
        # Only send the full numerical directory when actual source records
        # also fit. It is never a separate tool-free discovery request.
        n=largest_prefix(metadata,lambda part:self.fits(make("global",part,frame_mode="overview")))
        if n:
            self.initial_overview=True
            add(make("global",metadata[:n],frame_mode="overview"))
            metadata=metadata[n:]
        pack_records("global",metadata)

        # Connected feature groups are the packing units. Split a group only
        # when its entire dependency closure cannot fit the request template.
        dependencies={f:self.descendants(f) for f in self.face_order()}
        def region(faces):
            closure=set().union(*(dependencies[f] for f in faces))
            ordered=sorted(closure,key=self.index.get)
            unit=make("region",[node_record(n) for n in ordered if n not in owned],
                      faces,[self.by_id[n] for n in ordered if n in owned])
            return unit,closure

        pending=[list(g["faces"]) for g in self.groups]
        while pending:
            flatten=lambda gs:[f for group in gs for f in group]
            n=largest_prefix(pending,lambda gs:self.fits(region(flatten(gs))[0]))
            if n:
                unit,closure=region(flatten(pending[:n]))
                add(unit);owned.update(closure);pending=pending[n:];continue
            group=pending.pop(0)
            while group:
                k=largest_prefix(group,lambda fs:self.fits(region(fs)[0]))
                if k:
                    unit,closure=region(group[:k]);add(unit);owned.update(closure);group=group[k:]
                else:
                    f=group.pop(0);missing=sorted(dependencies[f]-owned,key=self.index.get)
                    fragment=[]
                    for nid in missing:
                        r=node_record(nid)
                        fragment.extend(rows(r["value"],r["path"],record_limit,count))
                    pack_records("region_fragment",fragment,[f],True)
                    owned.update(missing)
        remaining=[]
        for n in self.nodes:
            if n["id"] not in owned:
                remaining.extend(rows(n,["geometry","structured_topology","nodes",self.index[n["id"]]],record_limit,count))
        pack_records("remaining",remaining)
        return units

    def combine(self,units):
        """Repack consecutive unfinished source windows without new ownership."""
        if len(units)==1:return units[0]
        if not units or any(u["kind"]=="full" for u in units):
            raise ValueError("完整窗口不能与其他窗口合并")
        ids=[u["id"] for u in units]
        owned=[r for u in units for r in u["owned"]]
        complete_nodes={r["value"]["id"] for r in owned
            if len(r["path"])==4 and r["path"][:3]==["geometry","structured_topology","nodes"]
            and isinstance(r.get("value"),dict) and "id" in r["value"]}
        support={}
        for u in units:
            for n in u.get("support",[]):
                if n["id"] not in complete_nodes:support[n["id"]]=n
        faces=list(dict.fromkeys(f for u in units for f in u.get("face_ids",[])))
        batch=self.unit("B-"+digest(ids)[:20],units[0]["kind"],owned,faces,support.values(),
                        any(u.get("fragmented_dependencies") for u in units),units[0].get("frame_mode","normal"))
        batch["source_unit_ids"]=ids
        return batch

    def frame_for(self,unit):
        if unit["kind"]=="full":return {}
        return self.overview if unit.get("frame_mode")=="overview" else self.frame

    def manifest(self):
        return [{"id":u["id"],"kind":u["kind"],"sha256":digest(u),
            "face_count":len(u["face_ids"]),"bytes":size(u),"fragmented":u.get("fragmented_dependencies",False)}
            for u in self.units]

    def reconstruct(self):
        if self.demand_driven:return self.data
        if len(self.units)==1 and self.units[0]["kind"]=="full":return self.units[0]["data"]
        return restore(r for u in self.units for r in u["owned"])
