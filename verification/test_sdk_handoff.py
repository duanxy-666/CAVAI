"""SDK boundary regressions, including transformed/copied stop values.
No network, real Agents SDK or paid model is required for these tests.
"""
import asyncio
import sys
import types
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch
from agent import sdk_agent
from agent.output_contract import HANDOFF_MARKER, model_text
from agent.request_monitor import HarnessStop


class HandoffTests(unittest.TestCase):
    def run_fixture(self, actions):
        seen=[]; events=[]; archived=[]
        meter=types.SimpleNamespace(task_mode=True,cutoff=False,lifecycle='investigation')
        def begin(*args,**kwargs):meter.lifecycle='consolidation'
        def finished():meter.lifecycle='finalization'
        meter.begin_consolidation=begin;meter.tool_round_finished=finished
        work=types.SimpleNamespace(run_id='fixture',current_unit='REVIEW',findings={},
                                   archive_interactions=archived.extend)
        agents=types.ModuleType('agents')
        for n in ('Agent','RunConfig','ModelSettings','ToolsToFinalOutputResult'):
            setattr(agents,n,types.SimpleNamespace)
        agents.function_tool=lambda f:f
        agents.set_tracing_disabled=lambda flag:None
        class Runner:
            @staticmethod
            async def run(agent,*,input,max_turns,run_config):
                seen.append((agent.name,input,max_turns,agent.tools))
                action=actions.pop(0)
                if action=='HANDOFF':
                    stop=agent.tool_use_behavior(None,[])
                    self.assertTrue(stop.is_final_output)
                    self.assertEqual(stop.final_output,HANDOFF_MARKER)
                    # Model the SDK replacing/copying the stop output; the
                    # callback state, not output identity, must drive handoff.
                    return types.SimpleNamespace(final_output=object(),to_input_list=lambda:[])
                return types.SimpleNamespace(final_output=action)
        agents.Runner=Runner
        rc=types.ModuleType('agents.run_config');rc.ModelInputData=object
        @asynccontextmanager
        async def model(*args,**kwargs):yield object()
        async def investigate(work,meter,invoke,image,history,intent):
            return await invoke('initial',None),True
        tools=types.SimpleNamespace(build=lambda decorator:['registered'])
        with patch.dict(sys.modules,{'agents':agents,'agents.run_config':rc}), \
             patch.object(sdk_agent,'open_model',model), \
             patch.object(sdk_agent,'model_options',return_value={}), \
             patch.object(sdk_agent,'review_output_limit',return_value=4096), \
             patch.object(sdk_agent,'investigate_task',investigate), \
             patch.object(sdk_agent,'handoff_prompt',side_effect=lambda w,m,final=False,previous_text='':'final evidence' if final else 'registration: '+previous_text), \
             patch.object(sdk_agent,'record',side_effect=events.append):
            result=asyncio.run(sdk_agent.execute_sdk(work,meter,tools,{}, {},[],{},False))
        self.assertFalse(actions)
        return result,seen,events

    def test_handoff_with_replaced_output_runs_final_model(self):
        result,seen,events=self.run_fixture(['HANDOFF','实际正文'])
        self.assertEqual(result,('实际正文',True))
        self.assertEqual(seen[-1],('CAVAI Final Report','final evidence',1,[]))
        self.assertEqual(events[0]['event'],'sdk_finalization_handoff')

    def test_recovery_can_handoff(self):
        result,seen,_=self.run_fixture(['未登记的真实正文','HANDOFF','最终真实正文'])
        self.assertEqual(result,('最终真实正文',True))
        self.assertEqual(seen[1][1],'registration: 未登记的真实正文')
        self.assertEqual(seen[-1][0],'CAVAI Final Report')

    def test_reject_nontext_and_legacy_marker(self):
        for value in (object(),None,HANDOFF_MARKER,'<object object at 0x000001C94CAE8540>',''):
            with self.subTest(value=type(value).__name__):
                self.assertEqual(model_text(value),'')
                with self.assertRaises(HarnessStop):self.run_fixture([value])
                with self.assertRaises(HarnessStop):self.run_fixture(['HANDOFF',value])
        self.assertEqual(model_text('实际测量为 7 条独立通道。'),'实际测量为 7 条独立通道。')

if __name__=='__main__':unittest.main()
