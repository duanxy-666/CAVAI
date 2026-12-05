# 验证按分词预算组织几何、动态合并窗口、精确记忆和请求用量记录。
import asyncio
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
import httpx
from agent.token_budget import TokenCounter
from cad.review_document import CADDocument,restore
from cad.geometry_transport import encode
from agent.review_work import ReviewWork
from agent.record_store import Store
from agent.review_engine import make_prompt,investigate,INSTRUCTIONS
from agent.request_monitor import Meter
from agent.tools import ToolBox
from agent import live_progress,usage_ledger

CFG={"base_url":"https://fixture.invalid/v1","api_key":"fixture","model":"fixture",
     "context_window_tokens":24000,"max_output_tokens":4000,"vision_mode":"text"}
def counter():
    return TokenCounter(CFG,count=lambda s:len(s.encode("utf8")),source="proxy_tokenizer:fixture")
def geometry():
    # Exact, intentionally long structured fields, including unicode and
    # escaped characters. No engineering conclusions are inferred from them.
    return {"schema":"fixture","geometry":{"coordinate_unit":"mm","solid_count":0,
        "face_count":0,"edge_count":0,"faces":[],"edges":[],"solids":[],
        "structured_topology":{"nodes":[],"legacy_to_node":{},"edge_to_faces":{}},
        "large_field":[{"id":i,"data":("坐标\\\""+str(i))*160} for i in range(30)],
        "long_leaf":"abc\\\"中文"*5000},"source_limitations":[]}

class TokenBudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"fixture.step";self.path.write_bytes(b"source fixture")
        self.store=Store(self.root/"work.sqlite3")
        p=patch.object(usage_ledger,"LEDGER_PATH",self.root/"events.jsonl")
        p.start();self.addCleanup(p.stop)
    def work(self,doc):
        rid=uuid.uuid4().hex;live_progress.begin(rid,"fixture")
        return ReviewWork(self.store,doc,{"path":str(self.path),"file_id":"fixture","filename":"fixture.step"},
            CFG,"fixture goal","fixture workspace",rid,stage_dir=self.root/"stages")

    def test_exact_json_ownership_and_actual_fit(self):
        doc=CADDocument(geometry(),CFG,counter())
        self.assertGreater(len(doc.units),1)
        self.assertEqual(doc.reconstruct(),geometry())
        for u in doc.units:self.assertTrue(doc.fits(u))
        records=[r for u in doc.units for r in u["owned"]]
        self.assertEqual(restore(records),geometry())

    def test_calibration_and_dynamic_merge(self):
        c=counter();doc=CADDocument(geometry(),CFG,c)
        initial=len(doc.units)
        self.assertGreater(initial,1)
        c.observe(10000,1000)
        self.assertEqual(c.scale,.1)
        self.assertEqual(c.samples,1)
        merged=doc.combine(doc.units)
        self.assertTrue(doc.fits(merged))
        self.assertEqual(restore(merged["owned"]),geometry())
        w=self.work(doc);m=Meter(CFG,w);box=ToolBox(w,m)
        calls=[]
        async def invoke(inp,turns):
            calls.append(inp)
            m.phase_successes+=1
            w.received(w.current_unit,"fixture-response","fixture analysis","stop")
            return "fixture analysis"
        result,complete=asyncio.run(investigate(w,m,box,invoke,lambda x:x))
        self.assertTrue(complete)
        self.assertEqual(result,"fixture analysis")
        self.assertEqual(len(calls),1)
        self.assertEqual(w.coverage()["read"],initial)
        self.assertEqual(w.coverage()["received"],initial)
        self.assertEqual(len(w.batches),1)
        self.assertTrue(all(w.done(u["id"]) for u in doc.units))
        # Exact source ownership is retained across a paused-process restart.
        batch_id=next(iter(w.batches))
        w.finish("paused","fixture")
        reopened=self.work(CADDocument(geometry(),CFG,counter()))
        self.assertTrue(reopened.resumed)
        self.assertEqual(reopened.coverage()["read"],initial)
        self.assertEqual(restore(reopened.list_records("source_windows")[batch_id]["owned"]),geometry())

    def test_memory_deduplicates_and_excludes_live_result(self):
        doc=CADDocument({"schema":"fixture","geometry":{"faces":[],"edges":[],"solids":[]}},CFG,counter())
        w=self.work(doc)
        unit=doc.units[0]
        w.start_unit(unit["id"])
        e=w.observe("classify_model_point",{"point_mm":[1,2,3]},
                    {"measurement":"point_classification","classification":"inside"})
        eid=e["id"]
        w.register({"title":"fixture","condition":"fixture condition","basis":"user_requirement",
            "status":"contradicted","location":"fixture","reasoning":"controlled fixture",
            "consequence":"fixture failure","recommendation":"fixture revision","evidence_ids":[eid],
            "dimension":"function","finding_kind":"necessary_condition"})
        result=w.memory(10000,unit["id"],recent=[{"arguments":{"point_mm":[1,2,3]}}])
        rows=result["survey_index"]+result["evidence"]
        self.assertEqual(sum(r.get("id")==eid for r in rows),1)
        result=w.memory(10000,unit["id"],recent=[{"arguments":{"point_mm":[1,2,3]}}],exclude_evidence=[eid])
        rows=result["survey_index"]+result["evidence"]
        self.assertFalse(any(r.get("id")==eid for r in rows))

    def test_wire_replay_metrics(self):
        doc=CADDocument({"schema":"fixture","geometry":{"faces":[],"edges":[],"solids":[]}},CFG,counter())
        w=self.work(doc);u=doc.units[0];w.start_unit(u["id"])
        meter=Meter(CFG,w)
        body={"messages":[{"role":"user","content":make_prompt(w,u)}],"max_tokens":4000}
        first=meter.replay_metrics(body);second=meter.replay_metrics(body)
        self.assertGreater(first["new_geometry_tokens_est"],0)
        self.assertEqual(first["replayed_geometry_tokens_est"],0)
        self.assertEqual(second["new_geometry_tokens_est"],0)
        self.assertEqual(second["replayed_geometry_tokens_est"],first["new_geometry_tokens_est"])
        self.assertIn("你是一名经验丰富、专业的、严厉的CAD模型评测工程师。",INSTRUCTIONS)

    def test_request_counter_calibration_is_usage_based(self):
        c=counter()
        body={"messages":[{"role":"user","content":'{"v":"中文"}'}],
              "max_tokens":4000}
        raw=c.request(body)["raw"]
        self.assertGreater(raw,0)
        c.observe(raw,raw*2)
        self.assertEqual(c.request(body)["estimate"],raw*2)
        c.observe(raw,raw,images=True)
        self.assertEqual(c.samples,1)
        self.assertEqual(c.request(body)["estimate"],raw*2)

if __name__=="__main__":unittest.main()
