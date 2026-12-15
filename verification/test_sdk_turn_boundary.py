# 回归测试：SDK运行边界接收整数，避免None导致首轮比较报错。
import asyncio
import sys
import types
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch
from agent import sdk_agent

class SDKTurnBoundaryTest(unittest.TestCase):
    def test_actual_execute_sdk_invokes_runner_with_integer_limits(self):
        seen=[]
        agents=types.ModuleType("agents")
        agents.Agent=lambda **kw:types.SimpleNamespace(**kw)
        agents.RunConfig=lambda **kw:types.SimpleNamespace(**kw)
        agents.ModelSettings=lambda **kw:types.SimpleNamespace(**kw)
        agents.function_tool=lambda f:f
        agents.ToolsToFinalOutputResult=types.SimpleNamespace
        agents.set_tracing_disabled=lambda flag:None
        class Runner:
            @staticmethod
            async def run(agent,*,input,max_turns,run_config):
                # Reproduce the upstream v0.8.4 unconditional comparison.
                current_turn=1
                if current_turn>max_turns:
                    raise RuntimeError("turn limit")
                self.assertIs(type(max_turns),int)
                seen.append(max_turns)
                return types.SimpleNamespace(final_output="controlled test")
        agents.Runner=Runner
        rc=types.ModuleType("agents.run_config")
        rc.ModelInputData=object
        @asynccontextmanager
        async def model(*args,**kwargs):
            yield object()
        async def investigation(work,meter,invoke,image,history,intent):
            for turns in (None,2):
                self.assertEqual(await invoke("test",turns),"controlled test")
            return "controlled test",True
        tools=types.SimpleNamespace(build=lambda decorator:[])
        with patch.dict(sys.modules,{"agents":agents,"agents.run_config":rc}), \
             patch.object(sdk_agent,"open_model",model), \
             patch.object(sdk_agent,"model_options",return_value={}), \
             patch.object(sdk_agent,"review_output_limit",return_value=4096), \
             patch.object(sdk_agent,"investigate_task",investigation):
            self.assertEqual(asyncio.run(sdk_agent.execute_sdk(
                object(),object(),tools,{}, {},[],{},False)),("controlled test",True))
        self.assertEqual(seen,[sys.maxsize,2])

if __name__=="__main__":unittest.main()
