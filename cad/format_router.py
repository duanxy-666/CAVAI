# 按 CAD 文件格式选择 CATIA 自动化读取或 STEP 几何分析路径。
"""Local CAD format adapter: STEP and closed STL use OCP; CATIA V5 uses COM then OCP.

This module never sends CAD file bytes to an external API.
"""
from __future__ import annotations
from pathlib import Path
from typing import Dict, Any

from cad.brep_analyzer import analyze_step_brep
from cad.catia_reader import inspect_catia_document


def measurement_path(path):
    path=Path(path)
    if path.suffix.lower() in (".step",".stp"):
        return path
    suffix=".brep" if path.suffix.lower()==".stl" else ".step"
    return path.with_name(path.stem+"_review_source"+suffix)


def inspect_model(path: str) -> Dict[str, Any]:
    source=Path(path)
    suffix=source.suffix.lower()
    if suffix in ('.stp', '.step', '.stl'):
        stl=suffix==".stl"
        kind="STL" if stl else "STEP"
        try:
            measure=measurement_path(source)
            if stl:
                from cad.stl_source import save_stl_solid
                save_stl_solid(source,measure)
            geometry=analyze_step_brep(str(measure),
                view_output_path=str(source.with_name(source.stem+"_four_views.jpg")))
            geometry["source_format"]="STL faceted solid" if stl else "STEP"
        except Exception as exc:
            message=kind+"/OCP解析失败："+str(exc)[:220]
            return {"status":"error","document_type":kind,"error":message,
                    "geometry":{"status":"error","error":message}}
        limitations=(["STL 坐标按毫米解释，需按原始模型单位确认。",
                      "STL 仅有三角面，截面尺寸受网格精度限制，无原始圆柱面、设计公差或建模历史。"] if stl else
                     ["STEP只包含导出后的几何，不提供可靠的CATIA原始建模历史。"])
        return {
            "status":"ok" if geometry.get("status")=="ok" else "error",
            "document_type":kind,"part":{"body_count":None,"bodies":[]},
            "geometry":geometry,"error":geometry.get("error"),
            "limitations":limitations,
        }
    if suffix in ('.catpart', '.catproduct'):
        return inspect_catia_document(str(source))
    return {"status":"error","error":"不支持的模型格式："+suffix}
