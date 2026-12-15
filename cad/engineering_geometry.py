# 基于真实 B-Rep 执行实体关系、截面、壁厚、自由空间、方向角和指定刚体路径测量。
"""Material-independent geometric evidence, using the existing OCP dependency.

Source methods: OCCT modeling algorithms and extrema/GProp APIs; FreeCAD
Measurement.cpp and pythonocc-utils Common.py for closest points and line
intersections; CadQuery shape properties for geometric inertia. Motion
checking uses the distance/motion-bound principle of FCL, adapted to B-Rep
poses rather than importing FCL's mesh solver. See ENGINEERING_SOURCES.md.
All operations are read-only and scoped to supplied geometry/parameters.
"""
import math
from itertools import product
from cad.spatial_evidence import _coords, _solids, classify_point
from cad.brep_topology import shape_map, node_id, kind, bbox, location_matrix, direct_children

from OCP.gp import gp_Pnt, gp_Dir, gp_Ax1, gp_Ax3, gp_Pln, gp_Lin, gp_Trsf, gp_Vec, gp_Pnt2d
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_Transform
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRep import BRep_Tool
from OCP.TopAbs import TopAbs_SOLID, TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX, TopAbs_IN, TopAbs_ON, TopAbs_REVERSED
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepLProp import BRepLProp_SLProps
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepTools import BRepTools

# Numerical working tolerance, not a product's manufacturing tolerance.
TOL = 1e-6


def _number(x, lo, hi):
    x=float(x)
    if not math.isfinite(x) or not lo <= x <= hi:
        raise ValueError("数值超出有效几何计算范围")
    return x


def _unit(v):
    v=_coords(v); n=math.sqrt(sum(x*x for x in v))
    if n <= 1e-12: raise ValueError("方向不能为零")
    return [x/n for x in v]


def _xyz(v):
    return [float(v.X()), float(v.Y()), float(v.Z())]


def _dot(a,b):
    return sum(x*y for x,y in zip(a,b))


def _sub(a,b):
    return [x-y for x,y in zip(a,b)]


def _corners(bounds):
    if bounds is None or len(bounds)!=6 or not all(math.isfinite(x) for x in bounds):
        raise ValueError("无法取得有限几何范围")
    return list(product(*[(bounds[i],bounds[i+3]) for i in range(3)]))


def _valid(shape):
    if shape.IsNull() or not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError("几何内核返回无效形状；没有形成有效测量")
    return shape


def _boolean(operation,a,b):
    op=operation(a,b)
    if not op.IsDone():
        raise ValueError("OCCT 布尔运算未完成")
    return _valid(op.Shape())


def _properties(shape,area=False):
    g=GProp_GProps()
    if area: BRepGProp.SurfaceProperties_s(shape,g)
    else: BRepGProp.VolumeProperties_s(shape,g,True,False,False)
    value=float(g.Mass())
    if not math.isfinite(value) or value < -1e-9:
        raise ValueError("几何积分返回异常数值")
    return max(0.0,value),g


def _shape_tolerance(shape):
    value=max(float(BRep_Tool.MaxTolerance_s(shape,t)) for t in (TopAbs_FACE,TopAbs_EDGE,TopAbs_VERTEX))
    if not math.isfinite(value) or value<0:raise ValueError("几何容差无效")
    return max(TOL,value)


def _distance(a,b):
    op=BRepExtrema_DistShapeShape(a,b)
    if not op.IsDone() or op.NbSolution()<1:
        raise ValueError("OCCT 最短距离计算未完成")
    d=float(op.Value())
    if not math.isfinite(d) or d<0: raise ValueError("距离结果异常")
    # A containment result can have distance zero; never use it alone to
    # distinguish touching from positive-volume penetration.
    return {"minimum_distance_mm":d,"closest_point_a_mm":_xyz(op.PointOnShape1(1)),
            "closest_point_b_mm":_xyz(op.PointOnShape2(1)),
            "inner_solution":bool(op.InnerSolution())}


def _matrix(props):
    m=props.MatrixOfInertia()
    return [[float(m.Value(i,j)) for j in range(1,4)] for i in range(1,4)]


class LiveGeometry:
    """Resolve the actual saved STEP's indexed entities; refuse stale IDs."""
    def __init__(self,shape,document):
        self.shape=shape
        self.document=document
        self.mapping=shape_map(shape)
        self.checked={}
        if not document.by_id or self.mapping.Extent()!=len(document.by_id):
            raise ValueError("本地几何与已提取拓扑索引不一致；需重新导入")
        self.solid_ids=[r["solid_id"] for r in document.g.get("solids",[])]
        if len(self.solid_ids)!=len(_solids(shape)):
            raise ValueError("实体目录与当前 STEP 不一致")

    def entity(self,ident):
        nid=self.document.legacy.get(ident,ident)
        if nid in self.checked:return self.checked[nid]
        row=self.document.by_id.get(nid)
        if not row or not nid.startswith("N") or not nid[1:].isdigit():
            raise ValueError("需要当前文档的 F/E/S/N 实体编号")
        i=int(nid[1:])
        if not 1<=i<=self.mapping.Extent() or node_id(i)!=nid:
            raise ValueError("拓扑编号不匹配")
        shape=self.mapping.FindKey(i)
        children=[{"id":node_id(self.mapping.FindIndex(x)),
                   "orientation":kind(x.Orientation())} for x in direct_children(shape)]
        saved=row.get("properties",{}).get("bbox")
        actual=bbox(shape)
        if (row["type"]!=kind(shape.ShapeType()) or row["orientation"]!=kind(shape.Orientation())
                or children!=row.get("children") or location_matrix(shape)!=row.get("location_matrix_3x4")
                or saved is None or actual is None or len(saved)!=6
                or any(abs(a-b)>1e-5 for a,b in zip(saved,actual))):
            raise ValueError("实体索引与当前内核形状不一致；不使用猜测编号")
        self.checked[nid]=shape
        return shape

    def solid_group(self,ids):
        ids=list(ids) if ids else list(self.solid_ids)
        if not ids or len(ids)>128 or len(set(ids))!=len(ids) or any(i not in self.solid_ids for i in ids):
            raise ValueError("需要1至128个互异的当前 S 实体编号；空列表代表全部实体")
        parts=[_valid(self.entity(i)) for i in ids]
        if any(s.ShapeType()!=TopAbs_SOLID for s in parts):
            raise ValueError("需要 Solid 实体")
        merged=parts[0]
        for s in parts[1:]:merged=_boolean(BRepAlgoAPI_Fuse,merged,s)
        return merged,ids

    def pair(self,a_id,b_id):
        a,b=self.entity(a_id),self.entity(b_id)
        if a.IsSame(b): raise ValueError("请选择两个不同的几何实体")
        a,b=_valid(a),_valid(b)
        result={"measurement":"entity_pair","entity_a":a_id,"entity_b":b_id,**_distance(a,b)}
        if a.ShapeType()==TopAbs_SOLID and b.ShapeType()==TopAbs_SOLID:
            volume,_=_properties(_boolean(BRepAlgoAPI_Common,a,b))
            result["overlap_volume_mm3"]=volume
            result["relation"]=("positive_volume_overlap" if volume>0 else
                                "separated" if result["minimum_distance_mm"]>TOL else "contact_or_near")
        elif a.ShapeType()==TopAbs_FACE and b.ShapeType()==TopAbs_FACE:
            result["common_face_area_mm2"]=_properties(_boolean(BRepAlgoAPI_Common,a,b),area=True)[0]
        result["scope"]="实际当前位置的几何关系；接触不证明固定、焊接、传力或运动副成立"
        return result

    def alignment(self,a_id,b_id):
        a,b=self.entity(a_id),self.entity(b_id)
        if a.IsSame(b) or any(x.ShapeType()!=TopAbs_FACE for x in (a,b)):
            raise ValueError("需要两个不同的面")
        sa,sb=[BRepAdaptor_Surface(TopoDS.Face_s(x),True) for x in (a,b)]
        ta,tb=kind(sa.GetType()),kind(sb.GetType())
        def axis(s,t):
            if t=="plane":return s.Plane().Axis()
            if t=="cylinder":return s.Cylinder().Axis()
            if t=="cone":return s.Cone().Axis()
            raise ValueError("仅支持平面、圆柱面和圆锥面的解析轴系比较")
        aa,ab=axis(sa,ta),axis(sb,tb)
        pa,pb=_xyz(aa.Location()),_xyz(ab.Location())
        da,db=_xyz(aa.Direction()),_xyz(ab.Direction())
        dot=max(-1.,min(1.,_dot(da,db)))
        result={"measurement":"surface_alignment","entity_a":a_id,"entity_b":b_id,"surface_types":[ta,tb],
                "origin_a_mm":pa,"origin_b_mm":pb,"direction_a":da,"direction_b":db,
                "unsigned_axis_angle_deg":math.degrees(math.acos(abs(dot))),
                "support_axis_dot":dot,**_distance(a,b)}
        # Parallel-axis/plane offset is only defined here for parallel supports.
        if abs(abs(dot)-1)<1e-12:
            diff=_sub(pb,pa)
            if ta==tb=="plane":
                result["parallel_plane_offset_mm"]=abs(_dot(diff,da))
            elif ta in ("cylinder","cone") and tb in ("cylinder","cone"):
                result["parallel_axis_offset_mm"]=math.sqrt(sum(x*x for x in
                    [diff[i]-_dot(diff,da)*da[i] for i in range(3)]))
        if ta==tb=="cylinder":
            ra,rb=float(sa.Cylinder().Radius()),float(sb.Cylinder().Radius())
            result.update(radius_a_mm=ra,radius_b_mm=rb,diameter_a_mm=2*ra,diameter_b_mm=2*rb,
                          diameter_b_minus_a_mm=2*(rb-ra))
        result["scope"]="解析支撑面参数及修剪面距离；未自动认定内外配合、装配约束、制造公差或实际公差带"
        return result


def trace_material(shape,origin,direction,length):
    """Finite line/trimmed-face intersections and interior classification."""
    origin=_coords(origin);direction=_unit(direction);length=_number(length,1e-5,1e8)
    inter=IntCurvesFace_ShapeIntersector()
    inter.Load(_valid(shape),TOL)
    inter.Perform(gp_Lin(gp_Pnt(*origin),gp_Dir(*direction)),0.,length)
    if not inter.IsDone(): raise ValueError("射线与实际曲面求交未完成")
    if inter.NbPnt()>4096:raise ValueError("交点过多；请分段测量")
    hits=sorted(max(0.,min(length,float(inter.WParameter(i)))) for i in range(1,inter.NbPnt()+1))
    # Keep short distinct spans; they are unknown at this working tolerance.
    cuts=sorted(set([0.,length]+hits))
    def position(t):return [origin[i]+t*direction[i] for i in range(3)]
    intervals=[]
    for lo,hi in zip(cuts,cuts[1:]):
        states={classify_point(shape,position(lo+(hi-lo)*r),TOL)["classification"] for r in (.25,.5,.75)}
        state=states.pop() if len(states)==1 else "unknown"
        if state not in ("inside","outside") or hi-lo<=4*TOL:state="unknown"
        if intervals and intervals[-1]["classification"]==state:
            intervals[-1]["end_mm"]=hi
        else:intervals.append({"start_mm":lo,"end_mm":hi,"classification":state})
    for r in intervals:r["length_mm"]=r["end_mm"]-r["start_mm"]
    walls=[r["length_mm"] for i,r in enumerate(intervals)
           if r["classification"]=="inside" and 0<i<len(intervals)-1 and
           intervals[i-1]["classification"]==intervals[i+1]["classification"]=="outside"]
    totals={s:sum(r["length_mm"] for r in intervals if r["classification"]==s)
            for s in ("inside","outside","unknown")}
    return {"measurement":"material_line","origin_mm":origin,"direction":direction,"length_mm":length,
            "intersection_parameters_mm":hits,"intervals":intervals,
            "material_length_mm":totals["inside"],"free_length_mm":totals["outside"],
            "unknown_length_mm":totals["unknown"],"complete_wall_spans_mm":walls,
            "scope":"指定有限直线上的材料与空余段；不是整个零件的最小壁厚、全局可达性或流动证明"}


def material_section(shape,origin,normal):
    origin=_coords(origin);normal=_unit(normal)
    extent=max(math.dist(p,origin) for p in _corners(bbox(shape)))+1.
    plane=gp_Pln(gp_Pnt(*origin),gp_Dir(*normal))
    face=BRepBuilderAPI_MakeFace(plane,-extent,extent,-extent,extent).Face()
    section=_boolean(BRepAlgoAPI_Common,_valid(shape),face)
    return section,plane,origin,normal


def section_properties(shape,origin,normal):
    section,plane,origin,normal=material_section(shape,origin,normal)
    area,g=_properties(section,area=True)
    result={"measurement":"section_properties","origin_mm":origin,"normal":normal,
            "area_mm2":area,"scope":"选定实体几何并集的指定截面；未假定不同实体已连接，未求解应力或变形"}
    if area==0:return result
    center=_xyz(g.CentreOfMass());matrix=_matrix(g)
    u,v=_xyz(plane.Position().XDirection()),_xyz(plane.Position().YDirection())
    def moment(d):return _dot(d,[_dot(row,d) for row in matrix])
    iu,iv=moment(u),moment(v)
    # Transform into centroidal section coordinates for extreme-fibre distances.
    tr=gp_Trsf();tr.SetTransformation(gp_Ax3(gp_Pnt(*center),gp_Dir(*normal),gp_Dir(*u)))
    local=_valid(BRepBuilderAPI_Transform(section,tr,True).Shape())
    bounds=bbox(local)
    if bounds is None:raise ValueError("截面极值范围无法取得")
    cu=max(abs(bounds[1]),abs(bounds[4]));cv=max(abs(bounds[0]),abs(bounds[3]))
    result.update(centroid_mm=center,inertia_centroid_global_mm4=matrix,
                  u_axis=u,v_axis=v,I_u_mm4=iu,I_v_mm4=iv,
                  W_u_mm3=iu/cu if cu>TOL else None,W_v_mm3=iv/cv if cv>TOL else None)
    return result


def void_connectivity(shape,lo,hi,start,end):
    lo,hi,start,end=map(_coords,(lo,hi,start,end))
    if any(b-a<=4*TOL for a,b in zip(lo,hi)):
        raise ValueError("自由空间验证需要正体积边界盒")
    if any(not lo[i]+TOL<p[i]<hi[i]-TOL for p in (start,end) for i in range(3)):
        raise ValueError("起终点必须位于所选有限区域严格内部")
    region=BRepPrimAPI_MakeBox(gp_Pnt(*lo),gp_Pnt(*hi)).Shape()
    free=_boolean(BRepAlgoAPI_Cut,region,_valid(shape))
    parts=[]
    it=TopExp_Explorer(free,TopAbs_SOLID)
    while it.More():
        parts.append(TopoDS.Solid_s(it.Current()));it.Next()
    if len(parts)>128:raise ValueError("自由空间分量过多；缩小实际调查范围")
    def memberships(p):
        material=classify_point(shape,p,TOL)["classification"]
        if material=="inside":return "not_free",[]
        if material!="outside":return "boundary_or_unknown",[]
        states=[classify_point(x,p,TOL)["classification"] for x in parts]
        inside=[i for i,s in enumerate(states) if s=="inside"]
        if "unknown" in states or "boundary" in states:return "boundary_or_unknown",inside
        return ("free",inside) if len(inside)==1 else ("unresolved_membership" if not inside else "ambiguous",inside)
    sa,ia=memberships(start);sb,ib=memberships(end)
    if "not_free" in (sa,sb):relation="endpoint_not_free"
    elif sa!="free" or sb!="free":relation="undetermined"
    elif ia==ib:relation="same_free_solid_component"
    else:
        # Different solids separated by a positive distance cannot be joined
        # through an open path in this finite cut. If component boundaries
        # touch, avoid claiming a topological separation without more evidence.
        visited={ia[0]};pending=[ia[0]]
        while pending:
            i=pending.pop()
            for j,p in enumerate(parts):
                if j not in visited and _distance(parts[i],p)["minimum_distance_mm"]<=_shape_tolerance(parts[i])+_shape_tolerance(p)+TOL:
                    visited.add(j);pending.append(j)
        relation="undetermined_component_contact" if ib[0] in visited else "different_separated_components"
    return {"measurement":"void_connectivity","min_mm":lo,"max_mm":hi,"start_mm":start,"end_mm":end,
            "free_component_count":len(parts),"free_volume_mm3":_properties(free)[0],
            "start_state":sa,"end_state":sb,"start_components":ia,"end_components":ib,"relation":relation,
            "scope":"所选有限盒体减去材料后的自由空间；同分量不证明指定工具能通过，异分量只否定区域内路径，不证明流体性能"}


def _face_samples(shape,samples):
    if shape.ShapeType()!=TopAbs_FACE or type(samples) is not int or not 2<=samples<=16:
        raise ValueError("需要一个面和2至16的UV采样数")
    face=TopoDS.Face_s(_valid(shape));adaptor=BRepAdaptor_Surface(face,True)
    bounds=BRepTools.UVBounds_s(face)
    if not all(math.isfinite(x) and abs(x)<1e50 for x in bounds):
        raise ValueError("面参数范围不适合有限采样")
    u0,u1,v0,v1=bounds;points=[]
    for i,j in product(range(samples),repeat=2):
        u=u0+(i+.5)*(u1-u0)/samples;v=v0+(j+.5)*(v1-v0)/samples
        if BRepClass_FaceClassifier(face,gp_Pnt2d(u,v),TOL).State()!=TopAbs_IN:
            continue
        p=BRepLProp_SLProps(adaptor,u,v,1,TOL)
        if not p.IsNormalDefined():continue
        n=_xyz(p.Normal())
        if face.Orientation()==TopAbs_REVERSED:n=[-x for x in n]
        points.append({"point_mm":_xyz(adaptor.Value(u,v)),"normal":n})
    if not points:raise ValueError("修剪面未取得有效法向采样；调整采样或选择其他面")
    return points,kind(adaptor.GetType())


def face_direction(shape,direction,samples):
    direction=_unit(direction)
    points,stype=_face_samples(shape,samples)
    for p in points:
        p["signed_draft_deg"]=math.degrees(math.asin(max(-1.,min(1.,_dot(p["normal"],direction)))))
    return {"measurement":"face_direction","direction":direction,"uv_grid":samples,
            "valid_samples":len(points),"skipped_samples":samples*samples-len(points),"surface_type":stype,
            "min_sample":min(points,key=lambda r:r["signed_draft_deg"]),
            "max_sample":max(points,key=lambda r:r["signed_draft_deg"]),
            "scope":"实际修剪面内法向采样；本工具角度约定为 asin(有向面法向·方向)。不是全曲面极值、模具分型或完整脱模证明"}


def face_thickness(solid,face,samples):
    """Sample inward normal rays; retain an actual material exit witness."""
    if solid.ShapeType()!=TopAbs_SOLID or type(samples) is not int or not 2<=samples<=8:
        raise ValueError("需要一个Solid和2至8的UV采样数")
    # Use the face orientation in the selected solid, not a possibly shared
    # face's orientation in the root map.
    it=TopExp_Explorer(_valid(solid),TopAbs_FACE);owned=None
    while it.More():
        candidate=TopoDS.Face_s(it.Current())
        if candidate.IsSame(face):owned=candidate;break
        it.Next()
    if owned is None:raise ValueError("指定面不属于该实体")
    points,stype=_face_samples(owned,samples)
    bounds=bbox(solid)
    _corners(bounds)
    extent=math.dist(bounds[:3],bounds[3:])+1.
    measured=[]
    for point in points:
        inward=[-x for x in point["normal"]]
        ray=trace_material(solid,point["point_mm"],inward,extent)
        spans=ray["intervals"]
        # A tiny seam/near-boundary interval is not silently discarded.
        if len(spans)<2 or spans[0]["classification"]!="inside" or spans[1]["classification"]!="outside":
            continue
        t=spans[0]["length_mm"]
        measured.append({"point_mm":point["point_mm"],"direction":inward,"thickness_mm":t,
                         "exit_point_mm":[x+t*y for x,y in zip(point["point_mm"],inward)]})
    return {"measurement":"face_thickness","uv_grid":samples,"surface_type":stype,
            "valid_samples":len(measured),"unknown_samples":samples*samples-len(measured),
            "min_sample":min(measured,key=lambda r:r["thickness_mm"]) if measured else None,
            "max_sample":max(measured,key=lambda r:r["thickness_mm"]) if measured else None,
            "samples":measured,
            "scope":"指定实体的指定面上，向内法向射线连续材料段的实际采样厚度；不是数学全局最小壁厚或制造合格判据"}


def rigid_path(moving,fixed,translation,axis_origin,axis_direction,angle_deg,steps,clearance):
    """Specified rigid path: sampled B-Rep poses plus displacement bound."""
    moving,fixed=_valid(moving),_valid(fixed)
    translation,axis_origin=_coords(translation),_coords(axis_origin)
    axis_direction=_unit(axis_direction)
    angle_deg=_number(angle_deg,-3600.,3600.)
    clearance=_number(clearance,0.,1e8)
    if type(steps) is not int or not 1<=steps<=64:raise ValueError("路径区间数须为1至64")
    radians=math.radians(angle_deg)
    moving_tol=_shape_tolerance(moving);margin=moving_tol+_shape_tolerance(fixed)+TOL
    radius=max(math.dist(p,axis_origin) for p in _corners(bbox(moving)))+math.sqrt(3)*moving_tol
    speed=math.sqrt(_dot(translation,translation))+abs(radians)*radius
    minimum=None;witness=None;outcome="undetermined"
    for i in range(steps+1):
        t=i/steps
        rot=gp_Trsf();rot.SetRotation(gp_Ax1(gp_Pnt(*axis_origin),gp_Dir(*axis_direction)),radians*t)
        trans=gp_Trsf();trans.SetTranslation(gp_Vec(*[x*t for x in translation]))
        pose=_valid(BRepBuilderAPI_Transform(moving,trans.Multiplied(rot),True).Shape())
        row={"path_fraction":t,**_distance(pose,fixed)}
        d=row["minimum_distance_mm"]
        if minimum is None or d<minimum:minimum=d;witness=row
        if d<=margin:
            overlap,_=_properties(_boolean(BRepAlgoAPI_Common,pose,fixed))
            row["overlap_volume_mm3"]=overlap
            if overlap>0:
                outcome="overlap_witness";witness=row;break
        if d+margin<clearance:
            outcome="clearance_violation_witness";witness=row;break
    complete=i==steps
    # Every time on the specified path is within half a sampling interval
    # of a sampled pose. Rigid point displacement <= speed*delta_t.
    lower=minimum-speed/(2*steps)-margin if complete else None
    if outcome=="undetermined" and complete and lower>clearance:
        outcome="positive_clearance_bound"
    return {"measurement":"rigid_path","translation_mm":translation,"axis_origin_mm":axis_origin,
            "axis_direction":axis_direction,"angle_deg":angle_deg,"requested_clearance_mm":clearance,
            "interval_count":steps,"poses_checked":i+1,"all_poses_checked":complete,
            "working_tolerance_mm":TOL,"numerical_margin_mm":margin,"motion_displacement_bound_mm":speed,
            "min_sampled_distance_mm":minimum,"clearance_lower_bound_mm":lower,
            "outcome":outcome,"witness":witness,
            "scope":"仅指定刚体路径和固定障碍；正下界基于内核距离与位移上界，不是完整机构约束求解；采样无干涉但无正下界时不得判通行"}
