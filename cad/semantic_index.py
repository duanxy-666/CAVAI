"""Rotational feature candidates for arbitrary solid orientations, based on topology."""

from collections import defaultdict
from math import pi, sqrt


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def sub(a, b):
    return [x - y for x, y in zip(a, b)]


def rotary_sections(g):
    """Connect full cylindrical faces through common annular planar shoulders only.

    Mere axis equality is insufficient. Disconnected nested parts and plates with
    opposing blind pockets stay separate. This is a candidate index, not a fit verdict.
    """
    edges = {e["edge_id"]: e for e in g["edges"]}
    owners = defaultdict(list)
    records = {}
    parent = {}
    for f in g["faces"]:
        if f.get("surface_type") != "cylinder" or len(f.get("solid_ids", [])) != 1:
            continue
        radius = f.get("radius", 0)
        if radius <= 0 or "axis_direction" not in f:
            continue
        rings = [
            edges[e]
            for e in f["edge_ids"]
            if edges[e]["curve_type"] == "circle"
            and abs(edges[e].get("length", 0) - 2 * pi * radius) < 1e-5
            and edges[e].get("center")
        ]
        if len(rings) != 2:
            continue
        axis = f["axis_direction"]
        ends = [e["center"] for e in rings]
        height = abs(dot(axis, sub(*ends)))
        if height < 1e-6 or abs(f["area"] - 2 * pi * radius * height) > max(1e-5, f["area"] * 1e-8):
            continue
        key = f["face_id"]
        records[key] = {
            "face": key,
            "solid": f["solid_ids"][0],
            "side": f.get("cylindrical_side"),
            "axis": axis,
            "diameter_mm": 2 * radius,
            "depth_mm": height,
            "ends": ends,
        }
        for e in rings:
            owners[e["edge_id"]].append(key)
        parent[key] = key

    def root(n):
        while n != parent[n]:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    shoulders = []
    for f in g["faces"]:
        if f.get("surface_type") != "plane" or len(f.get("edge_ids", [])) != 2:
            continue
        e1, e2 = f["edge_ids"]
        if len(owners[e1]) != 1 or len(owners[e2]) != 1:
            continue
        a, b = owners[e1][0], owners[e2][0]
        u, v = records[a], records[b]
        if u["solid"] != v["solid"] or u["side"] != v["side"] or not f.get("normal"):
            continue
        if min(abs(dot(u["axis"], w)) for w in [v["axis"], f["normal"]]) < 1 - 1e-10:
            continue
        delta = sub(edges[e1]["center"], edges[e2]["center"])
        if sqrt(dot(delta, delta)) > 1e-5:
            continue
        parent[root(b)] = root(a)
        shoulders.append((a, f["face_id"]))
    by_group = defaultdict(list)
    for key, r in records.items():
        by_group[root(key)].append(r)
    bundles = []
    for name, sections in by_group.items():
        axis = sections[0]["axis"]
        side = sections[0]["side"]
        sections.sort(key=lambda r: min(dot(p, axis) for p in r["ends"]))
        planes = [face for k, face in shoulders if root(k) == name]
        bundles.append(
            {
                "id": "AX-%04d" % (len(bundles) + 1),
                "solid": sections[0]["solid"],
                "side": side,
                "type": "stepped_candidate" if len(sections) > 1 else "single_cylinder",
                "axis": axis,
                "datum_point_mm": sections[0]["ends"][0],
                "segments": [{k: r[k] for k in ("face", "diameter_mm", "depth_mm")} for r in sections],
                "shoulder_faces": planes,
                "evidence_faces": [r["face"] for r in sections] + planes,
            }
        )
    return {
        "count": len(bundles),
        "groups": bundles,
        "scope": "完整圆柱面与相邻环形台肩的候选分组。缺失、拆分圆弧或非圆柱过渡须回读拓扑。未验证贯通或功能。",
    }
