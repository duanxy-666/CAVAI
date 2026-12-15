"""Count independent tunnels on the closed external shell of one solid."""
from collections import Counter, defaultdict

from OCP.BRep import BRep_Tool
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_VERTEX, TopAbs_WIRE
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS


def subshapes(shape, category):
    index=TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape,category,index)
    return index


def topological_tunnels(solid):
    shells=subshapes(solid,TopAbs_SHELL)
    if shells.Extent()!=1:
        raise ValueError("该实体含多个边界壳，当前工具只对单个闭合壳计算外部通道")
    shell=TopoDS.Shell_s(shells.FindKey(1))
    if not BRep_Tool.IsClosed_s(shell) or not BRepCheck_Analyzer(solid).IsValid():
        raise ValueError("通道计数需要有效的闭合实体壳")
    verts=subshapes(shell,TopAbs_VERTEX)
    edges=subshapes(shell,TopAbs_EDGE)
    faces=subshapes(shell,TopAbs_FACE)
    inner_loops=degenerate=0
    incidence=defaultdict(list)
    for i in range(1,faces.Extent()+1):
        face=faces.FindKey(i)
        loops=subshapes(face,TopAbs_WIRE).Extent()
        if not loops:
            raise ValueError("面缺少可计数的边界环")
        inner_loops+=loops-1
        it=TopExp_Explorer(face,TopAbs_EDGE)
        while it.More():
            edge=TopoDS.Edge_s(it.Current())
            incidence[edges.FindIndex(edge)].append((i,edge.Orientation()))
            it.Next()
    neighbors=defaultdict(set)
    for k in range(1,edges.Extent()+1):
        if BRep_Tool.Degenerated_s(TopoDS.Edge_s(edges.FindKey(k))):
            degenerate+=1
            continue
        uses=incidence[k]
        if Counter(o for _,o in uses)!=Counter({TopAbs_FORWARD:1,TopAbs_REVERSED:1}):
            raise ValueError("边界存在非流形或定向不一致的边")
        a,b=uses[0][0],uses[1][0]
        neighbors[a].add(b)
        neighbors[b].add(a)
    seen=set();pending=[1]
    while pending:
        key=pending.pop()
        if key not in seen:
            seen.add(key)
            pending.extend(neighbors[key]-seen)
    if len(seen)!=faces.Extent():
        raise ValueError("壳包含不连通的面区域")
    euler=verts.Extent()-(edges.Extent()-degenerate)+faces.Extent()-inner_loops
    if euler>2 or (2-euler)%2:
        raise ValueError("边界的欧拉特征与闭合可定向曲面不一致")
    return {"measurement":"topological_tunnels","independent_tunnel_count":(2-euler)//2,
            "euler_characteristic":euler,"vertex_count":verts.Extent(),"edge_count":edges.Extent(),
            "degenerate_edge_count":degenerate,"face_count":faces.Extent(),"inner_face_loop_count":inner_loops,
            "scope":"单闭合壳上的独立贯通通道数。盲孔、沉孔台阶、共用通路的加工孔需按工程口径另行识别。"}
