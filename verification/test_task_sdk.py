"""Run the official SDK against scripted transport with real geometry and SQLite."""
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx

from agent import sdk_agent, timeline
from agent.record_store import Store
from cad.brep_analyzer import analyze_step_brep

PLATE=Path(__file__).resolve().parents[1]/"examples"/"Plate9"/"models"/"P04.step"
CFG={"api_format":"chat","base_url":"https://fixture.invalid/v1","model":"fixture",
     "vision_mode":"text","api_key":"test-only","limits_enabled":False,
     "context_window_tokens":1050000,"max_output_tokens":128000}
GOAL="核查模型有多少个独立贯通孔。\n示例配合件内径 8 mm、外径 22 mm、宽度 7 mm。"


def tool_output(body):
    if "messages" in body:
        return [json.loads(row["content"]) for row in body["messages"] if row.get("role")=="tool"]
    return [json.loads(row["output"]) for row in body["input"] if row.get("type")=="function_call_output"]


def tools_in(body):
    return {t.get("function",t)["name"] for t in body.get("tools",[])}


def finding(eid):
    return dict(title="有 5 条独立贯通通道",condition="独立贯通通道计数",
                basis="user_requirement",status="supported",dimension="spatial_structure",
                reasoning="闭合壳欧拉特征为 -8，计算得到 5 条独立通道。",
                evidence_ids=[eid],requirement_ids=["R001"],finding_kind="observation")


def wire(model, protocol, i, action):
    if isinstance(action,int):
        return httpx.Response(action,json={"error":{"message":"offline test response"}})
    if protocol=="chat":
        message={"role":"assistant","content":action if isinstance(action,str) else None}
        if isinstance(action,tuple):
            name,params=action
            message["tool_calls"]=[{"id":f"call{i}","type":"function","function":
                {"name":name,"arguments":json.dumps(params,ensure_ascii=False)}}]
        return httpx.Response(200,json={"id":f"chat-{i}","created":1740000000,"object":"chat.completion",
            "model":model,"choices":[{"index":0,"message":message,
            "finish_reason":"stop" if isinstance(action,str) else "tool_calls"}],
            "usage":{"prompt_tokens":6000,"completion_tokens":100,"total_tokens":6100}})
    if isinstance(action,tuple):
        name,params=action
        output=[{"id":f"fc_{i}","call_id":f"call{i}","type":"function_call","name":name,
                 "arguments":json.dumps(params,ensure_ascii=False),"status":"completed"}]
    else:
        output=[{"id":f"msg_{i}","role":"assistant","type":"message","status":"completed",
                 "content":[{"type":"output_text","text":action,"annotations":[]}]}]
    return httpx.Response(200,json={"id":f"resp_{i}","created_at":1740000000,"status":"completed",
        "object":"response","model":model,"output":output,"parallel_tool_calls":False,
        "tool_choice":"auto","tools":[],"usage":{"input_tokens":6000,"output_tokens":100,"total_tokens":6100}})


class TaskSDKTest(unittest.TestCase):
    def run_task(self,script,protocol="chat"):
        cfg={**CFG,"api_format":protocol}
        requests=[]
        async def respond(req):
            body=json.loads(req.content)
            requests.append(body)
            i=len(requests)
            return wire(cfg["model"],protocol,i,script(i,body))
        orig=sdk_agent.open_model
        def client(settings,meter,transport=None):
            return orig(settings,meter,transport=httpx.MockTransport(respond))
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder)
            rid=uuid.uuid4().hex
            timeline.begin(rid)
            self.addCleanup(timeline.close,rid)
            with (patch.object(sdk_agent,"get_llm_settings",return_value=cfg),
                  patch.object(sdk_agent,"open_model",client),
                  patch("agent.usage_ledger.LEDGER_PATH",base/"ledger.jsonl"),
                  patch("agent.review_work.STAGE_DIR",base/"stage"),
                  patch("reports.agent_report.REPORT_DIR",base/"report"),
                  patch.object(sdk_agent,"Store",return_value=Store(base/"db.sqlite"))):
                result=sdk_agent.run_review(GOAL,upload={"file_id":uuid.uuid4().hex,"filename":PLATE.name,"path":str(PLATE)},
                    inspection={"status":"ok","document_type":"STEP","geometry":analyze_step_brep(str(PLATE))},trace_id=rid)
                if result.get("report_id"):
                    self.assertTrue((base/"report"/(result["report_id"]+".html")).is_file())
            trace=timeline.snapshot(rid)
            timeline.close(rid)
        return result,requests,trace

    def test_observation_completes_in_both_protocols(self):
        for protocol in ("chat","responses"):
            with self.subTest(protocol=protocol):
                def script(i,body):
                    if i==1:return "measure_topological_tunnels",{"solid_id":"S0001"}
                    if i==2:
                        row=tool_output(body)[0]
                        self.assertEqual(row["data"]["independent_tunnel_count"],5)
                        return "record_finding",finding(row["evidence_id"])
                    return "此模型共有 5 条独立贯通通道。"
                result,requests,trace=self.run_task(script,protocol)
                self.assertEqual(result["usage"]["status"],"completed",result["reply"])
                self.assertEqual(result["report"]["overall_status"],"observed")
                self.assertEqual(len(requests),3)
                self.assertEqual(result["report"]["requirement_ledger"]["entries"],[{"id":"R001","text":GOAL}])
                self.assertNotIn("measure_plate_openings",tools_in(requests[0]))
                self.assertNotIn("structured_topology",str(requests[0]["messages" if protocol=="chat" else "input"]))
                self.assertLess(len(json.dumps(requests[0],ensure_ascii=False).encode()),50000)
                self.assertEqual(len([r for r in trace["rows"] if r["kind"]=="tool"]),2)

    def test_equivalent_pages_trigger_safe_consolidation_and_finalization(self):
        for protocol in ("chat","responses"):
            with self.subTest(protocol=protocol):
                evidence=set();inventory=set()
                def script(i,body):
                    if i==1:
                        inventory.update(tools_in(body))
                        return "measure_topological_tunnels",{"solid_id":"S0001"}
                    if i==2:evidence.add(tool_output(body)[0]["evidence_id"])
                    if i in (2,3,4):
                        return "read_global_geometry",{"pointer":"/bounds","limit":i*10}
                    if i==5:
                        self.assertEqual(tools_in(body),inventory)
                        return "read_work_record",{"category":"evidence","record_id":next(iter(evidence))}
                    if i==6:
                        self.assertIn("value",tool_output(body)[0])
                        self.assertEqual(tools_in(body),inventory)
                        return "measure_section_openings",{"origin_mm":[0,0,0],"normal":[0,0,1],"solid_id":"S0001"}
                    if i==7:
                        self.assertEqual(tool_output(body)[0]["error"],"tool_phase_restricted")
                        return "record_finding",finding(next(iter(evidence)))
                    self.assertEqual(i,8)
                    self.assertFalse(tools_in(body))
                    self.assertIn(next(iter(evidence)),json.dumps(body,ensure_ascii=False))
                    return "已测得 5 条独立贯通通道。"
                result,requests,trace=self.run_task(script,protocol)
                self.assertEqual(result["usage"]["status"],"partial",result["reply"])
                self.assertEqual(len(requests),8)
                self.assertEqual(result["usage"]["review_phase"],"finalization")
                reads=[r for r in result["tool_trace"] if r["tool"]=="read_global_geometry"]
                self.assertEqual(len({r["evidence_id"] for r in reads}),1)
                self.assertIn("连续两轮",result["report"]["usage"]["stop_reason"])

    def test_natural_text_without_finding_gets_one_registration_opportunity(self):
        seen={}
        def script(i,body):
            if i==1:return "measure_topological_tunnels",{"solid_id":"S0001"}
            if i==2:
                seen["id"]=tool_output(body)[0]["evidence_id"]
                return "有 5 条独立贯通通道。"
            if i==3:
                self.assertIn(seen["id"],json.dumps(body,ensure_ascii=False))
                return "record_finding",finding(seen["id"])
            self.assertEqual(i,4)
            return "有 5 条独立贯通通道。"
        result,requests,_=self.run_task(script)
        self.assertEqual(result["usage"]["status"],"completed",result["reply"])
        self.assertEqual(len(requests),4)

    def test_handoff_without_findings_returns_real_partial_text(self):
        for protocol in ("chat","responses"):
            with self.subTest(protocol=protocol):
                evidence=set()
                def script(i,body):
                    if i==1:return "measure_topological_tunnels",{"solid_id":"S0001"}
                    if i==2:evidence.add(tool_output(body)[0]["evidence_id"])
                    if i in (2,3,4):
                        return "read_global_geometry",{"pointer":"/bounds","limit":i*10}
                    if i in (5,6,7):
                        # Exhaust consolidation without registering a finding.
                        return "read_work_record",{"category":"evidence","record_id":next(iter(evidence)),"limit":i*10}
                    self.assertEqual(i,8)
                    self.assertFalse(tools_in(body))
                    return "实际测得 5 条独立贯通通道，工程孔总数尚未确认。"
                result,requests,_=self.run_task(script,protocol)
                self.assertEqual(len(requests),8)
                self.assertEqual(result["usage"]["status"],"incomplete")
                self.assertIsNone(result["report"])
                self.assertIn("实际测得 5 条独立贯通通道",result["reply"])
                self.assertNotIn("<object object at",result["reply"])
                self.assertTrue(result["task_state"]["delivery_pending"])

    def test_http_failure_after_finding_keeps_partial_report(self):
        def script(i,body):
            if i==1:return "measure_topological_tunnels",{"solid_id":"S0001"}
            if i==2:return "record_finding",finding(tool_output(body)[0]["evidence_id"])
            return 429
        result,requests,trace=self.run_task(script)
        self.assertEqual(result["usage"]["status"],"partial",result["reply"])
        self.assertEqual(result["report"]["report_status"],"partial")
        self.assertEqual(result["report"]["model_markdown_original"],"")
        self.assertEqual(result["report"]["overall_status"],"observed")
        self.assertEqual(len(requests),3)
