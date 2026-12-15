"""Represent a closed single-shell STL as a local solid with planar facets."""
from pathlib import Path
import os
import tempfile

from OCP.BRep import BRep_Tool
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepLib import BRepLib
from OCP.BRepTools import BRepTools
from OCP.StlAPI import StlAPI_Reader
from OCP.TopAbs import TopAbs_SHELL
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shape


def save_stl_solid(path: Path, destination: Path):
    # Bound pathological uploads before allocating OCCT faces.
    if path.stat().st_size > 16*1024*1024:
        raise ValueError("STL 超过 16 MiB 的分面实体转换上限")
    facets=TopoDS_Shape()
    if not StlAPI_Reader().Read(facets,str(path)) or facets.IsNull():
        raise ValueError("无法读取有效的 STL 三角网格")
    sewing=BRepBuilderAPI_Sewing(1e-6)
    sewing.Add(facets)
    sewing.Perform()
    if sewing.NbFreeEdges() or sewing.NbMultipleEdges():
        raise ValueError("STL 存在开放边或非流形边，无法进行实体工程测量")
    shells=TopExp_Explorer(sewing.SewedShape(),TopAbs_SHELL)
    if not shells.More():
        raise ValueError("STL 未形成闭合壳")
    shell=TopoDS.Shell_s(shells.Current())
    shells.Next()
    if shells.More() or not BRep_Tool.IsClosed_s(shell):
        raise ValueError("STL 工程测量目前要求一个闭合壳")
    solid=BRepBuilderAPI_MakeSolid(shell).Solid()
    if not BRepLib.OrientClosedSolid_s(solid) or not BRepCheck_Analyzer(solid).IsValid():
        raise ValueError("STL 未形成可定向的有效实体")
    with tempfile.NamedTemporaryFile(dir=destination.parent,suffix=".brep",delete=False) as f:
        tmp=Path(f.name)
    try:
        if not BRepTools.Write_s(solid,str(tmp)):
            raise OSError("本地分面 B-Rep 写入失败")
        os.replace(tmp,destination)
    finally:
        tmp.unlink(missing_ok=True)
