"""No network or SDK needed: exercise real guards and bounded state transitions."""
import asyncio
import inspect
import json
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
from agent.request_monitor import Meter, INVESTIGATION_ROUNDS, CONSOLIDATION_ROUNDS
from agent.tools import ToolBox
from agent.review_engine import handoff_prompt
from agent.token_budget import TokenCounter
from agent import usage_ledger

class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'ledger.jsonl'
        p=patch.object(usage_ledger,'LEDGER_PATH',self.path);p.start();self.addCleanup(p.stop)
        doc=SimpleNamespace(demand_driven=True,counter=TokenCounter({},count=len,source='test'),
            bounds=9000,g={},frame={'counts':{}},sha='fixture',raw_available=lambda:8000)
        self.work=SimpleNamespace(run_id='1'*32,revision=0,document=doc,current_unit='REVIEW',
            goal='count holes',requirements={'R001':{'id':'R001','text':'count holes'}},
            findings={},review_context={},evidence={'E-test':{'id':'E-test','tool':'measure_topological_tunnels',
                'source':'local_geometry','data':{'independent_tunnel_count':7}}},
            list_records=lambda category:{'E-test':{'id':'E-test','data':{'independent_tunnel_count':7}}})
        self.meter=Meter({},self.work)
        self.meter.publish=lambda:None
        self.meter.start_phase('REVIEW')
        self.box=ToolBox(self.work,self.meter)
        self.tools={f.__name__:f for f in self.box.build(lambda f:f)}

    def test_12_progressing_batches_and_bounded_consolidation(self):
        for _ in range(INVESTIGATION_ROUNDS):
            self.work.revision+=1;self.meter.tool_round_finished()
        self.assertEqual(self.meter.lifecycle,'consolidation')
        self.assertIn('12',self.meter.closing_reason)
        self.assertTrue(self.meter.tool_allowed('read_work_record'))
        for _ in range(CONSOLIDATION_ROUNDS):
            self.assertTrue(self.meter.tool_allowed('read_work_record'))
            self.meter.tool_round_finished()
        self.assertEqual(self.meter.lifecycle,'finalization')
        self.assertFalse(self.meter.tool_allowed('read_work_record'))
        self.meter.start_phase('NEW')
        self.assertEqual(self.meter.lifecycle,'investigation')
        self.assertEqual(self.meter.consolidation_rounds,0)

    def test_stall_keeps_read_and_record_tools_available(self):
        self.meter.tool_round_finished();self.meter.tool_round_finished()
        self.assertEqual(self.meter.lifecycle,'consolidation')
        self.assertIn('连续两轮',self.meter.closing_reason)
        self.assertTrue(self.meter.tool_allowed('record_finding'))
        out=json.loads(self.tools['read_work_record']('evidence','E-test'))
        self.assertEqual(out['value']['data']['independent_tunnel_count'],7)
        with patch.object(self.box,'live_geometry',side_effect=AssertionError('must not execute')):
            out=json.loads(self.tools['measure_section_openings']([0,0,0],[0,0,1],'S0001'))
        self.assertEqual(out['error'],'tool_phase_restricted')
        self.assertNotIn('evidence_id',out)
        self.assertEqual(len(self.work.evidence),1)
        self.assertTrue(inspect.iscoroutinefunction(self.tools['search_skills']))
        blocked=json.loads(asyncio.run(self.tools['search_skills']('holes',True)))
        self.assertEqual(blocked['error'],'tool_phase_restricted')
        self.assertTrue(self.box.trace[-1]['phase_blocked'])
        self.assertEqual(set(self.tools),{f.__name__ for f in self.box.build(lambda f:f)})
        events=[json.loads(x) for x in self.path.read_text().splitlines()]
        self.assertTrue(any(e['event']=='tool_phase_blocked' for e in events))
        self.assertTrue(any(e['event']=='review_phase_changed' for e in events))

    def test_handoff_contains_actual_unlinked_measurement_and_no_tool_requirement(self):
        self.meter.begin_consolidation('bounded investigation')
        for _ in range(CONSOLIDATION_ROUNDS):self.meter.tool_round_finished()
        text=handoff_prompt(self.work,self.meter,final=True)
        body=json.loads(text.split('\n',1)[1])
        self.assertEqual(body['review_phase']['name'],'finalization')
        self.assertEqual(body['evidence'][0]['data']['independent_tunnel_count'],7)
        self.assertEqual(body['omitted_evidence'],0)
        self.assertIn('不要调用工具',body['current_work'])

if __name__=='__main__':unittest.main()
