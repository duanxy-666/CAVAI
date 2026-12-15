# Regression tests: pure local byte/token planning and tool-page behavior.
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.token_budget import TokenCounter, historical_scale
from cad.review_document import CADDocument
from agent.tools import page

CFG={"model":"fixture-model","api_format":"chat", "context_window_tokens":24000,
     "max_output_tokens":4000}


def fake_counter():
    return TokenCounter(CFG,count=lambda s:len(s.encode("utf8")),source="utf8_byte_fallback")


class OfflineOptimizationTests(unittest.TestCase):
    def history(self,folder,model="fixture-model"):
        path=Path(folder)/"usage.jsonl"
        with path.open("w",encoding="utf8") as f:
            for i in range(6):
                row={"event":"api_request_completed","model":model,"api_format":"chat",
                     "token_count_source":"utf8_byte_fallback","planning_context_tokens":24000,
                     "image_count":0,"raw_local_input_tokens_est":100000,
                     "prompt_tokens":36000+i*1000}
                f.write(json.dumps(row)+"\n")
            # Image, small request, another model, another counter must not count.
            for extra in ({"image_count":1},{"raw_local_input_tokens_est":120},
                          {"model":"other"},{"token_count_source":"other"}):
                row={"event":"api_request_completed","model":model,"api_format":"chat",
                     "token_count_source":"utf8_byte_fallback","planning_context_tokens":24000,
                     "image_count":0,"raw_local_input_tokens_est":100000,"prompt_tokens":99000}
                row.update(extra);f.write(json.dumps(row)+"\n")
        return path

    def test_historical_preflight_is_local_and_stays_conservative(self):
        with tempfile.TemporaryDirectory() as folder:
            path=self.history(folder)
            c=fake_counter()
            result=c.precalibrate(CFG,path)
            self.assertEqual(result["samples"],6)
            self.assertAlmostEqual(c.scale,.41*1.08)
            self.assertEqual(c.history_samples,6)
            c.observe(10000,2000)
            self.assertAlmostEqual(c.scale,.41*1.08)
            c.observe(10000,6000)
            self.assertGreaterEqual(c.scale,.6*1.05)
            self.assertIsNone(historical_scale({**CFG,"model":"other"},c.source,path))
            with patch.dict(os.environ,{"CAVAI_DISABLE_HISTORY_CALIBRATION":"1"}):
                self.assertIsNone(historical_scale(CFG,c.source,path))

    def test_unseeded_calibration_retains_previous_behavior(self):
        c=fake_counter();c.observe(1000,100)
        self.assertEqual(c.scale,.1)
        c.observe(1000,400)
        self.assertEqual(c.scale,.4)

    def test_geometry_source_identical_and_fill_is_respected(self):
        geom={"schema":"fixture","geometry":{"faces":[],"edges":[],"solids":[],
            "structured_topology":{"nodes":[],"legacy_to_node":{},"edge_to_faces":{}},
            "large_text":"fixture-coordinate-array"*4200},"source_limitations":[]}
        with patch.dict(os.environ,{"CAVAI_WINDOW_FILL_RATIO":"0.8"}):
            doc=CADDocument(geom,CFG,fake_counter())
        self.assertEqual(doc.reconstruct(),geom)
        self.assertGreater(len(doc.units),1)
        for unit in doc.units:
            self.assertTrue(doc.fits(unit))
            self.assertLessEqual(doc.text_cost(unit),doc.raw_available())

    def test_page_honors_limit_and_returns_pointers_for_oversized(self):
        obj={str(i):{"a":i} for i in range(20)}
        result=page(obj,offset=0,limit=4,max_bytes=2048)
        self.assertEqual(len(result["items"]),4)
        self.assertEqual(result["next_offset"],4)
        big={"inner":{"body":"long"*4000},"scalar":2}
        result=page(big,offset=0,limit=10,max_bytes=2048)
        self.assertFalse(result["complete"])
        self.assertTrue(result["items"][0]["unexpanded"])
        # The exact source stays untouched; the caller can read /inner.
        self.assertEqual(len(big["inner"]["body"]),16000)


if __name__=="__main__":unittest.main()
