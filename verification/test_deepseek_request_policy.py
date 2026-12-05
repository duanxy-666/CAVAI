# 回归测试：DeepSeek非思考请求预算、工作集卸载及服务商超限诊断。
import asyncio
import json
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
import httpx
from agent.model_capabilities import planning
from agent.model_client import model_options
from agent.token_budget import TokenCounter
from agent.context_engine import WorkingContext
from agent.review_engine import make_prompt
from agent.request_monitor import Meter
from agent.review_work import ReviewWork
from agent.record_store import Store
from agent import live_progress, usage_ledger
from cad.review_document import CADDocument

PROFILE={"profile":"deepseek/deepseek-flash","id":"deepseek-flash",
         "host":"api.deepseek.com","context":1048576,"output":393216}
CFG={"model":"deepseek-B-v4.1-flash","model_profile":"deepseek/deepseek-flash",
     "_profile":PROFILE,"base_url":"https://relay.invalid/v1","api_key":"fixture",
     "vision_mode":"text","api_format":"chat"}
def document(cfg=CFG,data=None):
    counter=TokenCounter(cfg,count=lambda s:len(s.encode("utf8")),source="fixture")
    if data is None:
        data={"schema":"fixture","geometry":{"faces":[],"edges":[],"solids":[],
              "source_payload":"CAD source fixture\n"*500}}
    return CADDocument(data,cfg,counter)

class DeepSeekRequestPolicyTests(unittest.TestCase):
    def test_model_limit_and_request_cap_are_separate(self):
        self.assertEqual(planning(CFG)[:3],(1048576,8192,1040384))
        self.assertEqual(PROFILE["output"],393216)
        self.assertEqual(model_options(CFG)["extra_body"],{"thinking":{"type":"disabled"}})
        self.assertEqual(model_options(CFG)["max_tokens"],8192)
        self.assertEqual(model_options({**CFG,"api_format":"responses"}),
                         {"max_tokens":8192,"store":False,"reasoning":{"effort":"none"}})
        self.assertEqual(planning({**CFG,"max_output_tokens":12345})[1],12345)
        self.assertEqual(planning({**CFG,"_profile":{**PROFILE,"output":4096}})[1],4096)
        self.assertEqual(planning({"model":"other","_profile":{
            "profile":"other/test","id":"test","context":1048576,"output":100000}})[1],100000)
        self.assertLessEqual(687968+model_options(CFG)["max_tokens"],1048576)

    def test_same_source_under_new_and_old_budget(self):
        data={"schema":"fixture","geometry":{"faces":[],"edges":[],"solids":[],
              "records":[{"id":i,"values":"0123456789abcdef"*2048} for i in range(96)]}}
        old=document({**CFG,"max_output_tokens":393216},data)
        new=document(CFG,data)
        self.assertEqual(old.reconstruct(),data)
        self.assertEqual(new.reconstruct(),data)
        self.assertLessEqual(len(new.units),len(old.units))
        self.assertTrue(all(new.fits(u) for u in new.units))
        print("Controlled source window counts: old reservation=%d, new reservation=%d"%
              (len(old.units),len(new.units)))

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.source=self.root/"fixture.step"
        self.source.write_bytes(b"controlled source fixture")
        p=patch.object(usage_ledger,"LEDGER_PATH",self.root/"events.jsonl")
        p.start();self.addCleanup(p.stop)

    def work(self,doc):
        rid=uuid.uuid4().hex;live_progress.begin(rid,"test")
        return ReviewWork(Store(self.root/"records.sqlite3"),doc,
            {"path":str(self.source),"filename":"fixture.step","file_id":"fixture"},
            CFG,"test review","test workspace",rid,stage_dir=self.root/"stages")

    def test_grounded_step_offloads_source_and_preserves_latest_pair(self):
        from agent.context_engine import root_payload
        doc=document();work=self.work(doc)
        unit=doc.units[0];work.start_unit(unit["id"])
        meter=Meter(CFG,work);meter.start_phase(unit["id"])
        context=WorkingContext(work,meter,lambda **kw:types.SimpleNamespace(**kw))
        initial={"role":"user","content":make_prompt(work,unit)}
        def apply(rows):
            return context(types.SimpleNamespace(model_data=types.SimpleNamespace(
                input=rows,instructions="test"))).input
        call={"type":"function_call","call_id":"call_1","name":"classify_model_point",
              "arguments":'{"point_mm":[0,0,0]}'}
        out={"type":"function_call_output","call_id":"call_1","output":'{"fixture":"outside"}'}
        self.assertEqual(apply([initial]),[initial])
        original=[initial,call,out]
        result=apply(original)
        self.assertEqual(meter.context_metrics["mode"],"focused_source_offload")
        self.assertEqual(result[-2:],[call,out])
        self.assertNotIn("current_exact_geometry",root_payload(result[0]))
        self.assertNotIn("CAD source fixture",result[0]["content"])
        self.assertLess(doc.counter.sdk_items(result),doc.counter.sdk_items(original))
        second={"type":"function_call","call_id":"call_2","name":"classify_model_point",
                "arguments":'{"point_mm":[1,0,0]}'}
        out2={"type":"function_call_output","call_id":"call_2","output":'{"fixture":"inside"}'}
        meter.phase_prefix_cache_hit=True
        result=apply(original+[second,out2])
        self.assertEqual(meter.context_metrics["mode"],"focused_source_offload")
        self.assertEqual(result[-2:],[second,out2])
        self.assertNotIn("current_exact_geometry",root_payload(result[0]))
        self.assertEqual(len(work.interactions),2)
        archived=[r["output"] for r in work.interactions.values()]
        self.assertIn(out["output"],archived)
        self.assertIn(out2["output"],archived)
        self.assertEqual(doc.reconstruct(),doc.data)
        print("Controlled input sizes (byte-count fixture):",
              doc.counter.sdk_items(original),doc.counter.sdk_items(result))

    def test_history_reference_does_not_inline_full_geometry_read(self):
        doc=document();work=self.work(doc)
        unit=doc.units[0];work.start_unit(unit["id"])
        value={"value":"full old geometry page"*300}
        evidence=work.observe("read_geometry",{"pointer":"/geometry/source_payload"},value)
        work.register({"title":"fixture","condition":"fixture","basis":"user_requirement",
            "status":"supported","location":"fixture","reasoning":"fixture",
            "consequence":"fixture","recommendation":"fixture",
            "evidence_ids":[evidence["id"]],"dimension":"function"})
        mem=work.memory(doc.raw_available(),unit["id"],unit=unit)
        rows=mem["evidence"]+mem["survey_index"]
        row=next(r for r in rows if r["id"]==evidence["id"])
        self.assertNotIn("data",row)
        self.assertEqual(row["full_record"]["record_id"],evidence["id"])
        self.assertEqual(work.list_records("evidence")[evidence["id"]]["data"],value)

    def test_confirmed_400_counts_logged_without_retry(self):
        doc=document();w=self.work(doc);m=Meter(CFG,w);u=doc.units[0]
        w.start_unit(u["id"]);m.start_phase(u["id"])
        seen=[]
        def handler(request):
            seen.append(request)
            return httpx.Response(400,json={"error":{"message":
                "This model's maximum context length is 1048576 tokens. However, "
                "you requested 1081184 tokens (687968 in the messages, "
                "393216 in the completion). Please reduce the length of the messages or completion."}})
        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                     event_hooks={"request":[m.on_request],"response":[m.on_response]}) as client:
                r=await client.post(CFG["base_url"]+"/chat/completions",
                    json={"messages":[{"role":"user","content":make_prompt(w,u)}],
                          "max_tokens":393216})
                self.assertEqual(r.status_code,400)
        asyncio.run(run())
        self.assertEqual(len(seen),1)
        self.assertEqual(m.successes,0)
        self.assertEqual(m.prompt,0)
        events=[json.loads(s) for s in (self.root/"events.jsonl").read_text(encoding="utf8").splitlines()]
        err=[e for e in events if e.get("event")=="api_request_failed"][-1]
        self.assertEqual(err["provider_context_rejection"]["input_tokens"],687968)
        self.assertEqual(err["provider_context_rejection"]["requested_total_tokens"],1081184)

if __name__=="__main__":unittest.main()
