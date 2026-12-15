"""Observable trace isolation, persistence, redaction and diagnostic status."""

import asyncio
import inspect
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from agent import timeline as tl


class TimelineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = patch.object(tl, "ROOT", Path(tmp.name))
        root.start()
        self.addCleanup(root.stop)
        self.uid = "b" * 32
        self.assertTrue(tl.begin(self.uid, "local_fixt_secret"))
        self.addCleanup(tl.close, self.uid)

    def test_incremental_and_restart(self):
        self.assertFalse(tl.begin(self.uid))
        self.assertFalse(tl.begin("../old"))
        self.assertIsNone(tl.snapshot("../old"))
        ticket = tl.start(
            self.uid, "api", "request", dict(api_key="blocked", authorization="blocked")
        )
        s = tl.snapshot(self.uid)
        self.assertEqual(s["rows"][0]["status"], "running")
        self.assertEqual(tl.snapshot(self.uid, s["rev"])["rows"], [])
        tl.end(
            self.uid,
            ticket,
            dict(reasoning_content="blocked", text="local_fixt_secret", status=401),
            "error",
            "Bearer blocked",
        )
        self.assertTrue(tl.close(self.uid))
        self.assertNotIn(self.uid, tl.ACTIVE)
        stored = tl.snapshot(self.uid, s["rev"])
        self.assertTrue(stored["done"])
        self.assertEqual(stored["rows"][0]["output"]["status"], 401)
        self.assertNotIn("blocked", json.dumps(stored))
        self.assertNotIn("local_fixt_secret", json.dumps(stored))
        self.assertFalse(tl.begin(self.uid))

    def test_async_and_sync_tool(self):
        box = SimpleNamespace(work=SimpleNamespace(run_id=self.uid))

        async def sample(size: int = 4):
            return json.dumps(dict(error="Missing", message="未找到"))

        def fail():
            raise RuntimeError("calculation failed")

        wrapped = tl.observe_tool(box, sample)
        self.assertEqual(inspect.signature(wrapped), inspect.signature(sample))
        asyncio.run(wrapped())
        with self.assertRaises(RuntimeError):
            tl.observe_tool(box, fail)()
        rows = tl.snapshot(self.uid)["rows"]
        self.assertEqual(rows[0]["input"], dict(size=4))
        self.assertEqual([r["status"] for r in rows], ["error", "error"])

    def test_incomplete_step(self):
        tl.start(self.uid, "measure", "test", {"raw": "x" * 21000})
        tl.close(self.uid, "读取失败")
        row = tl.snapshot(self.uid)["rows"][0]
        self.assertTrue(row["input"]["truncated"])
        self.assertEqual(row["status"], "error")
        self.assertEqual(row["note"], "读取失败")
