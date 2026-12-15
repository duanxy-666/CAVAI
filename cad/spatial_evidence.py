# 使用 OCCT 对本地 STEP 执行点分类、盒体和圆柱占据率测量。
"""Read-only OCCT spatial measurements on the current model's retained STEP."""
from __future__ import annotations
import math
from pathlib import Path

def _coords(value):
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise ValueError("需要三个毫米坐标")
    out = [float(x) for x in value]
    if not all(math.isfinite(x) and abs(x) <= 1e8 for x in out):
        raise ValueError("坐标不合法")
    return out

def read_shape(source_path):
    from OCP.STEPControl import STEPControl_Reader
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    path = Path(source_path or "")
    if not path.is_file():
        raise ValueError("没有可用的本地几何源，请重新导入模型")
    if path.suffix.lower()==".brep":
        from OCP.BRep import BRep_Builder
        from OCP.BRepTools import BRepTools
        from OCP.TopoDS import TopoDS_Shape
        shape=TopoDS_Shape()
        if not BRepTools.Read_s(shape,str(path),BRep_Builder()) or shape.IsNull():
            raise ValueError("无法读取当前本地 B-Rep 几何源")
        return shape
    try:
        Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
    except Exception:
        pass
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise ValueError("无法读取当前 STEP 几何源")
    if hasattr(reader,"SetSystemLengthUnit"):reader.SetSystemLengthUnit(1.0)
    if not reader.TransferRoots():
        raise ValueError("无法读取当前 STEP 几何源")
    shape = reader.OneShape()
    if shape.IsNull():
        raise ValueError("STEP 无有效几何")
    return shape

def _solids(shape):
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopoDS import TopoDS
    it = TopExp_Explorer(shape, TopAbs_SOLID)
    out = []
    while it.More():
        out.append(TopoDS.Solid_s(it.Current()))
        it.Next()
    if not out:
        raise ValueError("当前几何没有可分类的实体")
    return out

def classify_point(shape, coordinates, tolerance_mm=1e-5):
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON, TopAbs_OUT
    from OCP.gp import gp_Pnt
    xyz = _coords(coordinates)
    tol = float(tolerance_mm)
    if not math.isfinite(tol) or not 1e-7 <= tol <= 0.01:
        raise ValueError("容差需在 1e-7 到 0.01 mm 之间")
    states = []
    for solid in _solids(shape):
        state = BRepClass3d_SolidClassifier(solid, gp_Pnt(*xyz), tol).State()
        states.append("inside" if state == TopAbs_IN else "boundary" if state == TopAbs_ON else "outside" if state == TopAbs_OUT else "unknown")
    union = "inside" if "inside" in states else "unknown" if "unknown" in states else "boundary" if "boundary" in states else "outside"
    return {"measurement": "point_classification", "point_mm": xyz, "classification": union,
            "tolerance_mm": tol, "solid_count": len(states),
            "note": "仅证实该点相对当前实体集合的位置，不代表整个空间或通道。"}

def box_occupancy(shape, corner_min, corner_max):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Fuse
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.gp import gp_Pnt
    lo, hi = _coords(corner_min), _coords(corner_max)
    spans = [b-a for a,b in zip(lo,hi)]
    if any(x <= 1e-5 for x in spans):
        raise ValueError("区域必须是具有正体积的轴对齐长方体")
    volume = math.prod(spans)
    probe = BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()
    solids = _solids(shape)
    if len(solids)>128:
        raise ValueError("实体数量超过当前空间测量的计算范围")
    merged = solids[0]
    for solid in solids[1:]:
        op = BRepAlgoAPI_Fuse(merged, solid)
        if not op.IsDone():
            raise ValueError("实体合并失败，无法可靠测量占据体积")
        merged = op.Shape()
    common = BRepAlgoAPI_Common(merged, probe)
    if not common.IsDone():
        raise ValueError("OCCT 布尔交集计算失败")
    props = GProp_GProps()
    if not common.Shape().IsNull():
        BRepGProp.VolumeProperties_s(common.Shape(), props)
    occupied = float(props.Mass())
    if not math.isfinite(occupied) or occupied < -1e-6 or occupied > volume + max(1e-6, volume*1e-7):
        raise ValueError("交集体积结果异常")
    occupied = min(volume, max(0.0, occupied))
    return {"measurement": "box_occupancy", "min_mm": lo, "max_mm": hi,
            "region_volume_mm3": volume, "occupied_volume_mm3": occupied,
            "free_volume_mm3": volume-occupied, "occupied_fraction": occupied/volume,
            "note": "轴对齐区域的实体占据体积；空余体积不证明空间连通或运动可行。"}


def cylinder_occupancy(shape,origin,direction,radius,height):
    """Measured overlap with an arbitrary finite cylinder; not connectivity."""
    from OCP.gp import gp_Pnt,gp_Dir,gp_Ax2
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common,BRepAlgoAPI_Fuse
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    origin=_coords(origin);direction=_coords(direction)
    if math.sqrt(sum(x*x for x in direction))<=1e-12:
        raise ValueError("圆柱轴向不能为零")
    radius=float(radius);height=float(height)
    if not all(math.isfinite(x) and 1e-5<x<=1e8 for x in (radius,height)):
        raise ValueError("半径与长度必须为有限正数")
    probe=BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*origin),gp_Dir(*direction)),radius,height).Shape()
    solids=_solids(shape)
    if len(solids)>128:raise ValueError("当前空间布尔运算不支持超过128个实体的合并")
    merged=solids[0]
    for solid in solids[1:]:
        op=BRepAlgoAPI_Fuse(merged,solid)
        if not op.IsDone():raise ValueError("实体合并失败")
        merged=op.Shape()
    op=BRepAlgoAPI_Common(merged,probe)
    if not op.IsDone():raise ValueError("圆柱相交计算失败")
    prop=GProp_GProps()
    if not op.Shape().IsNull():BRepGProp.VolumeProperties_s(op.Shape(),prop)
    volume=math.pi*radius*radius*height;occupied=float(prop.Mass())
    if not math.isfinite(occupied) or occupied<-1e-6 or occupied>volume+max(1e-6,volume*1e-7):
        raise ValueError("交集体积数值异常")
    occupied=max(0,min(volume,occupied))
    return {"measurement":"cylinder_occupancy","origin_mm":origin,"direction":direction,
            "radius_mm":radius,"height_mm":height,"probe_volume_mm3":volume,
            "occupied_volume_mm3":occupied,"free_volume_mm3":volume-occupied,
            "occupied_fraction":occupied/volume,
            "scope":"此有限圆柱区域的几何占据；不直接证明装配运动或空余空间连通性"}
