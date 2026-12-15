# 验证材料无关的几何测量、证据记录及反证判定。
import math
import tempfile
import unittest
import json
import uuid
from pathlib import Path
from unittest.mock import patch
from OCP.gp import gp_Pnt, gp_Dir, gp_Ax2
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRep import BRep_Builder
from OCP.TopoDS import TopoDS_Compound
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
from cad import engineering_geometry as eg
from cad.brep_analyzer import analyze_step_brep
from cad.spatial_evidence import read_shape
from cad.structured_geometry import packet
from cad.review_document import CADDocument
from agent.record_store import Store
from agent.review_work import ReviewWork
from agent.request_monitor import Meter
from agent.tools import ToolBox
from agent import live_progress,usage_ledger
from reports.output_engineering import make_document, engineering_verdict, exact_groups

CFG={"base_url":"https://api.deepseek.com","model":"deepseek-flash","api_key":"offline-fixture",
     "vision_mode":"text","limits_enabled":False}

def box(x,y,z,dx,dy,dz):
    return BRepPrimAPI_MakeBox(gp_Pnt(x,y,z),dx,dy,dz).Shape()

def cylinder(r,h):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0,0,0),gp_Dir(0,0,1)),r,h).Shape()

def write_step(path,shapes):
    b=BRep_Builder(); c=TopoDS_Compound();b.MakeCompound(c)
    for s in shapes:b.Add(c,s)
    w=STEPControl_Writer()
    if "RetDone" not in str(w.Transfer(c,STEPControl_AsIs)):raise RuntimeError("STEP transfer failed")
    if "RetDone" not in str(w.Write(str(path))):raise RuntimeError("STEP write failed")

def document(path):
    return CADDocument(packet({"status":"ok","geometry":analyze_step_brep(str(path))}),CFG)

class GeometryTests(unittest.TestCase):
    def test_section(self):
        r=eg.section_properties(box(0,0,0,10,20,30),[0,0,15],[0,0,1])
        self.assertAlmostEqual(r["area_mm2"],200,places=5)
        vals=sorted([r["I_u_mm4"],r["I_v_mm4"]])
        self.assertAlmostEqual(vals[0],200*10**2/12,places=4)
        self.assertAlmostEqual(vals[1],200*20**2/12,places=4)
        self.assertEqual(sorted(round(v,6) for v in r["centroid_mm"]),[5,10,15])

    def test_ring_and_wall(self):
        ring=BRepAlgoAPI_Cut(cylinder(5,10),cylinder(3,10)).Shape()
        r=eg.section_properties(ring,[0,0,5],[0,0,1])
        self.assertAlmostEqual(r["area_mm2"],16*math.pi,places=4)
        ray=eg.trace_material(ring,[-6,0,5],[1,0,0],12)
        self.assertEqual(len(ray["complete_wall_spans_mm"]),2)
        for v in ray["complete_wall_spans_mm"]:self.assertAlmostEqual(v,2,places=5)

    def test_void_components(self):
        barrier=box(4,-1,-1,2,12,12)
        r=eg.void_connectivity(barrier,[0,0,0],[10,10,10],[2,5,5],[8,5,5])
        self.assertEqual(r["relation"],"different_separated_components")
        self.assertEqual(r["free_component_count"],2)
        self.assertAlmostEqual(r["free_volume_mm3"],800,places=4)
        r=eg.void_connectivity(barrier,[0,-2,-2],[10,12,12],[2,5,5],[8,5,5])
        self.assertEqual(r["relation"],"same_free_solid_component")
        r=eg.void_connectivity(barrier,[0,0,0],[10,10,10],[5,5,5],[8,5,5])
        self.assertEqual(r["relation"],"endpoint_not_free")

    def test_motion_bound_and_collision(self):
        a=box(0,0,0,1,1,1); b=box(4.9,0,0,.2,1,1)
        # The obstacle is absent from both endpoint samples; no false pass.
        r=eg.rigid_path(a,b,[10,0,0],[0,0,0],[0,0,1],0,1,0)
        self.assertEqual(r["outcome"],"undetermined")
        r=eg.rigid_path(a,b,[10,0,0],[0,0,0],[0,0,1],0,10,0)
        self.assertEqual(r["outcome"],"overlap_witness")
        self.assertGreater(r["witness"]["overlap_volume_mm3"],0)
        r=eg.rigid_path(a,box(0,5,0,1,1,1),[10,0,0],[0,0,0],[0,0,1],0,16,0)
        self.assertEqual(r["outcome"],"positive_clearance_bound")
        self.assertGreater(r["clearance_lower_bound_mm"],0)

    def test_rotation(self):
        r=eg.rigid_path(box(4,0,0,1,1,1),box(-1,4,0,1,1,1),
            [0,0,0],[0,0,0],[0,0,1],90,16,0)
        self.assertEqual(r["outcome"],"overlap_witness")

    def test_actual_contact_faces(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"contact.step"
            write_step(path,[box(0,0,0,10,20,30),box(10,0,0,10,20,30)])
            doc=document(path);geo=eg.LiveGeometry(read_shape(path),doc)
            ids=[]
            for sid in geo.solid_ids:
                for f in doc.g["faces"]:
                    if sid not in f["solid_ids"]:continue
                    bb=eg.bbox(geo.entity(f["face_id"]))
                    if abs(bb[0]-10)<1e-5 and abs(bb[3]-10)<1e-5:
                        ids.append(f["face_id"]);break
            self.assertEqual(len(ids),2)
            r=geo.pair(*ids)
            self.assertAlmostEqual(r["common_face_area_mm2"],600,places=4)
            self.assertAlmostEqual(geo.pair(*geo.solid_ids)["overlap_volume_mm3"],0,places=5)

class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"three.step"
        write_step(self.path,[box(0,0,0,10,20,30),box(15,0,0,10,20,30),box(5,0,0,10,20,30)])
        self.doc=document(self.path)
        rid=uuid.uuid4().hex
        live_progress.begin(rid,"test")
        self.patch=patch.object(usage_ledger,"LEDGER_PATH",self.root/"events.jsonl")
        self.patch.start(); self.addCleanup(self.patch.stop)
        self.work=ReviewWork(Store(self.root/"memory.sqlite3"),self.doc,
            {"path":str(self.path),"filename":"three.step","file_id":"fixture"},CFG,"fixture","fixture",rid,
            stage_dir=self.root/"stages")
        self.work.start_unit(self.doc.units[0]["id"])
        self.tb=ToolBox(self.work,Meter(CFG,self.work))
        self.tools={f.__name__:f for f in self.tb.build(lambda f:f)}
        self.geo=self.tb.live_geometry()

    def call(self,name,*args,**kwargs):
        r=json.loads(self.tools[name](*args,**kwargs))
        self.assertIn("evidence_id",r,r)
        return r

    def test_live_identity_pair_cache_and_batch(self):
        self.assertEqual(len(self.tools),31)
        self.assertTrue({"read_requirement_ledger","measure_topological_tunnels","measure_section_openings"}<=set(self.tools))
        for ident in self.doc.by_id:self.geo.entity(ident)
        s1,s2,s3=self.geo.solid_ids
        r=self.call("measure_entity_pair",s1,s2)
        self.assertAlmostEqual(r["data"]["minimum_distance_mm"],5,places=5)
        self.assertAlmostEqual(self.call("measure_entity_pair",s1,s3)["data"]["overlap_volume_mm3"],3000,places=5)
        repeat=self.call("measure_entity_pair",s1,s2)
        self.assertEqual(repeat["evidence_id"],r["evidence_id"])
        self.assertTrue(repeat["reused_measurement"])
        before=len(self.work.evidence)
        failure=json.loads(self.tools["measure_entity_pair"](s1,"S999999"))
        self.assertIn("error",failure)
        self.assertEqual(len(self.work.evidence),before)
        batch=json.loads(self.tools["measure_geometry_batch"]([],[],[],entity_pairs=[[s1,s2]]))
        self.assertNotIn("error",batch)

    def test_all_new_geometry_tools(self):
        s1,s2,s3=self.geo.solid_ids
        sides={}
        for f in self.doc.g["faces"]:
            if s1 not in f["solid_ids"]:continue
            bb=eg.bbox(self.geo.entity(f["face_id"]))
            if abs(bb[0]-bb[3])<1e-5:sides[round(bb[0])]=f["face_id"]
        a,b=sides[0],sides[10]
        r=self.call("measure_surface_alignment",a,b)["data"]
        self.assertAlmostEqual(r["parallel_plane_offset_mm"],10,places=5)
        r=self.call("trace_material_line",[-5,5,5],[1,0,0],20,[s1])["data"]
        self.assertAlmostEqual(r["material_length_mm"],10,places=5)
        r=self.call("measure_section_properties",[0,0,15],[0,0,1],[s1])["data"]
        self.assertAlmostEqual(r["area_mm2"],200,places=5)
        r=self.call("check_void_connectivity",[-5,-5,-5],[30,25,35],[-2,5,5],[12,5,5],[s1])["data"]
        self.assertEqual(r["relation"],"same_free_solid_component")
        r=self.call("measure_face_direction",a,[1,0,0],3)["data"]
        self.assertAlmostEqual(abs(r["min_sample"]["signed_draft_deg"]),90,places=5)
        r=self.call("measure_face_thickness",s1,a,3)["data"]
        self.assertEqual(r["valid_samples"],9)
        self.assertAlmostEqual(r["min_sample"]["thickness_mm"],10,places=5)
        r=self.call("check_rigid_motion",[s1],[s2],[20,0,0],[0,0,0],[0,0,1],0,16,0)["data"]
        self.assertEqual(r["outcome"],"overlap_witness")

    def test_report_refutation_and_risk(self):
        s1,s2,s3=self.geo.solid_ids
        eid=self.call("measure_entity_pair",s1,s3)["evidence_id"]
        row={"title":"fixture","condition":"指定实体不得相交","basis":"user_requirement",
             "status":"contradicted","location":"指定实体","reasoning":"实际布尔相交体积大于零",
             "consequence":"违反该要求","recommendation":"调整位置","evidence_ids":[eid],
             "severity":"high","dimension":"assembly","finding_kind":"necessary_condition"}
        self.work.register(row)
        self.work.register({**row,"title":"risk","condition":"风险观察","status":"supported","finding_kind":"risk"})
        self.work.register({**row,"title":"optimization","condition":"改进观察","status":"supported","finding_kind":"optimization"})
        with self.assertRaises(ValueError):
            self.work.register({**row,"condition":"invalid risk","finding_kind":"risk"})
        with self.assertRaises(ValueError):
            self.work.register({**row,"condition":"missing evidence","evidence_ids":[]})
        issues=exact_groups(self.work.findings.values())
        verdict=engineering_verdict(issues)
        self.assertEqual(verdict["overall_status"],"fail")
        self.assertEqual(verdict["counts"]["contradicted"],1)
        self.assertEqual(verdict["advisory_counts"],{"risk":1,"optimization":1})
        self.assertEqual(engineering_verdict([i for i in issues if i["finding_kind"]!="necessary_condition"])["overall_status"],"inconclusive")
        doc=make_document(filename="three.step",model_id="fixture",goal="fixture",context={},
            rows=self.work.findings.values(),evidence=self.work.evidence,skills={},
            coverage=self.work.coverage(),status="partial")
        self.assertEqual(doc["overall_status"],"fail")
        self.assertTrue(all(i["dimension"]=="assembly" for i in doc["issues"]))
        self.assertEqual(engineering_verdict([issues[0]]+[dict(row,status="insufficient")]*99)["overall_status"],"fail")

if __name__=="__main__":unittest.main()
