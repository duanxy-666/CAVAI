# 读取已登记证据中的实际数值，按指定运算及限值执行确定性比较。
"""Compare exact scalar values in already acquired evidence.
No engineering threshold, tolerance, unit or conclusion is invented.
"""
import math
import operator
from cad.json_fields import _pointer
OPS={"lt":operator.lt,"le":operator.le,"eq":operator.eq,"ne":operator.ne,
     "ge":operator.ge,"gt":operator.gt}

def scalar(work,eid,pointer):
    if eid not in work.evidence:raise ValueError("证据不存在")
    val=_pointer(work.evidence[eid]["data"],pointer)
    if type(val) not in (int,float) or not math.isfinite(val):
        raise ValueError("必须是实际有限标量数值；不自动猜测单位或提取字符串")
    return val

def compare(work,left_evidence,left_pointer,operation,right_evidence,right_pointer,threshold,unit,threshold_basis):
    if operation not in OPS:raise ValueError("未知数值比较")
    if not unit.strip() or not threshold_basis.strip():raise ValueError("必须明确相同量纲与限值依据")
    left=scalar(work,left_evidence,left_pointer)
    if right_evidence:
        right=scalar(work,right_evidence,right_pointer)
    else:
        if type(threshold) not in (int,float) or not math.isfinite(threshold):raise ValueError("无效限值")
        right=threshold
    return {"left":left,"right":right,"operation":operation,"satisfied":bool(OPS[operation](left,right)),
            "unit_declared_by_model":unit,"threshold_basis_declared_by_model":threshold_basis,
            "left_source":{"evidence_id":left_evidence,"pointer":left_pointer},
            "right_source":{"evidence_id":right_evidence,"pointer":right_pointer} if right_evidence else {"threshold":right},
            "scope":"仅确定性数值比较，未独立验证量纲、限值适用性或工程语义"}
