"""Measure individual inner boundaries of an actual material section."""
import math

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
from OCP.TopAbs import TopAbs_FACE, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

from cad.engineering_geometry import TOL, _dot, _sub, _xyz, material_section


def inner_wires(shape):
    faces = TopExp_Explorer(shape, TopAbs_FACE)
    while faces.More():
        face = TopoDS.Face_s(faces.Current())
        outer = BRepTools.OuterWire_s(face)
        wires = TopExp_Explorer(face, TopAbs_WIRE)
        while wires.More():
            wire = TopoDS.Wire_s(wires.Current())
            if not outer.IsNull() and not wire.IsSame(outer):
                yield wire, face
            wires.Next()
        faces.Next()


def polygon_circle(points):
    # Fit in section coordinates after centering, avoiding large world offsets.
    # A faceted bore is often cut through two coplanar triangles per chord.
    # Intermediate triangulation points belong to the clearance calculation,
    # while actual corner vertices define the fitted circle.
    corners=[]
    for prev,mid,nxt in zip(points[-1:]+points[:-1],points,points[1:]+points[:1]):
        ax,ay=mid[0]-prev[0],mid[1]-prev[1]
        bx,by=nxt[0]-mid[0],nxt[1]-mid[1]
        if abs(ax*by-ay*bx)>1e-4*math.hypot(ax,ay)*math.hypot(bx,by):
            corners.append(mid)
    n=len(corners)
    if n < 8:
        return {}
    mx,my=(sum(p[i] for p in corners)/n for i in (0,1))
    xy=[(x-mx,y-my) for x,y in corners]
    xx = sum(x*x for x, _ in xy)
    yy = sum(y*y for _, y in xy)
    cross = sum(x*y for x, y in xy)
    det = xx*yy - cross*cross
    if det <= TOL**2 * (xx+yy):
        return {}
    xs = sum(x*(x*x+y*y)/2 for x, y in xy)
    ys = sum(y*(x*x+y*y)/2 for x, y in xy)
    cx = (xs*yy - ys*cross)/det
    cy = (ys*xx - xs*cross)/det
    rays = [(x-mx-cx, y-my-cy) for x,y in points]
    distances = [math.hypot(x-cx, y-cy) for x,y in xy]
    radius = sum(distances)/n
    if radius <= TOL:
        return {}

    # The minimum in a line segment may occur between its endpoints.
    minima = []
    crossings = 0
    for (x,y),(x2,y2) in zip(rays, rays[1:]+rays[:1]):
        dx,dy=x2-x,y2-y
        denom=dx*dx+dy*dy
        if denom <= TOL**2:
            return {}
        t=min(1.,max(0.,-(x*dx+y*dy)/denom))
        minima.append(math.hypot(x+t*dx,y+t*dy))
        if (y>0)!=(y2>0) and x-y*dx/dy>0:
            crossings+=1
    minimum=min(minima)
    if not crossings%2 or minimum <= TOL:
        return {}
    radial_error=max(radius-minimum,max(distances)-radius)
    return {"center_uv_mm":[mx+cx,my+cy],"fitted_diameter_mm":2*radius,
            "centered_clear_circle_diameter_mm":2*minimum,
            "max_radial_error_mm":radial_error,"rms_vertex_radial_error_mm":
                math.sqrt(sum((r-radius)**2 for r in distances)/n),
            "profile":"near_circular_polygon" if radial_error <= radius*.02 else "polygon",
            "vertex_count":n}


def measure_openings(shape, origin, normal):
    section,plane,origin,normal=material_section(shape,origin,normal)
    u,v=(_xyz(plane.Position().XDirection()),_xyz(plane.Position().YDirection()))
    loops=[]
    for wire,face in inner_wires(section):
        explorer=BRepTools_WireExplorer(wire,face)
        curves=[];points=[]
        while explorer.More():
            c=BRepAdaptor_Curve(explorer.Current())
            curves.append(c)
            xyz=_xyz(BRep_Tool.Pnt_s(explorer.CurrentVertex()))
            points.append(xyz)
            explorer.Next()
        if not curves:continue
        row={"loop_index":len(loops)+1,"edge_count":len(curves),"profile":"unclassified"}
        if all(c.GetType()==GeomAbs_Circle for c in curves):
            circles=[c.Circle() for c in curves]
            center=_xyz(circles[0].Location());r=circles[0].Radius()
            angle=sum(abs(c.LastParameter()-c.FirstParameter()) for c in curves)
            if abs(angle-math.tau)<1e-5 and all(math.dist(_xyz(c.Location()),center)<=TOL and
                          abs(c.Radius()-r)<=TOL for c in circles):
                row.update(profile="analytic_circle",center_mm=center,diameter_mm=2*r,
                           centered_clear_circle_diameter_mm=2*r)
        elif all(c.GetType()==GeomAbs_Line for c in curves):
            uv=[(_dot(_sub(p,origin),u),_dot(_sub(p,origin),v)) for p in points]
            fitted=polygon_circle(uv)
            if fitted:
                a,b=fitted.pop("center_uv_mm")
                row.update(fitted,center_mm=[x+a*du+b*dv for x,du,dv in zip(origin,u,v)])
            else:row["profile"]="polygon"
        loops.append(row)
    return {"measurement":"section_openings","origin_mm":origin,"normal":normal,
            "opening_count":len(loops),"openings":loops,
            "scope":"指定截面内闭合空区；拟合直径属于网格截面。内切尺寸仅适用于拟合中心所在的该平面，装配路径、配合公差和座深需另行测量。"}
