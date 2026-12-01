import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from xpm.core import Memory, Error
from xpm.install import initialize, link
from xpm.hooks import dispatch
from xpm.storage import is_case_insensitive


def save_worker(location, number):
    with Memory(Path(location)) as memory:
        task = memory.begin("完成素材编号 " + str(number), agent="dsh", session=str(number))
        memory.finish(task["id"], {"title": "验证素材编号 " + str(number), "summary": "使用测试夹具核对素材", "status": "completed", "tags": ["素材"]})


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="XPM 测试 ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "游戏"
        self.project.mkdir()
        self.repo = self.root / "项目记忆"
        initialize(self.repo)
        link(self.project, self.repo)
        self.memory = Memory(self.repo)
        self.addCleanup(self.memory.close)

    def knowledge(self, title, body, **data):
        return self.memory.add(dict(title=title, body=body, summary=body,
            category="01_architecture", **data))

    def test_search_revision_conflict_and_rebuild(self):
        main = self.knowledge("API Gateway Rate Limiter", "Keep token bucket limits and burst ceiling", aliases=["gateway"], tags=["ratelimit"])
        self.knowledge("Storage Engine", "WAL checkpoint interval and compaction")
        self.assertEqual(main["id"], self.memory.search("API Gateway Rate Limiter")[0]["id"])
        self.assertEqual(main["id"], self.memory.search("gateway burst ceiling")[0]["id"])
        self.assertEqual(main["id"], self.knowledge("API Gateway Rate Limiter", "Keep token bucket limits and burst ceiling")["id"])
        self.assertEqual(2, self.memory.update(main["id"], 1, {"body": "Confirmed token bucket burst ceiling"})["revision"])
        with self.assertRaises(Error):
            self.memory.update(main["id"], 1, {"body": "Stale revision write"})
        self.assertTrue(self.memory.records(kind="conflict"))
        self.memory.rebuild()
        self.assertEqual(2, self.memory.read(main["id"])["revision"])

    def test_assets_handoff_and_git_receipt(self):
        a = self.memory.begin("Update API Gateway", agent="codex", session="a")
        b = self.memory.begin("Inspect config", agent="dsh", session="b")
        asset = str(self.project / "Gateway.yaml")
        case_variant = str(self.project / "gateway.yaml")
        self.memory.claim(a["id"], [asset])
        # Same exact path must always conflict on every OS
        with self.assertRaises(Error):
            self.memory.claim(b["id"], [asset])
        # Case-sensitivity matches host filesystem semantics
        if is_case_insensitive(self.project):
            with self.assertRaises(Error):
                self.memory.claim(b["id"], [case_variant])
        else:
            self.memory.claim(b["id"], [case_variant])
            self.memory.release(b["id"], [case_variant])
        self.memory.checkpoint(a["id"], {"remaining": ["Verify rate limiter"]})
        self.assertIn("Verify rate limiter", str(self.memory.handoff(a["id"], {})))
        self.memory.transition(a["id"], "interrupted")
        revived = self.memory.takeover(a["id"], "dsh", "b", "确认旧进程已经结束", True)
        self.assertEqual(revived["agent"], "dsh")
        result = {"title": "Handoff Gateway Verification", "summary": "Summarize milestone results", "status": "completed", "tags": ["gateway"]}
        receipt = self.memory.finish(a["id"], result)
        self.assertEqual(receipt, self.memory.finish(a["id"], result))
        self.assertTrue(self.memory.verify_receipt(a["id"]))
        self.assertTrue(self.memory.locks())

    def test_independent_processes(self):
        workers = [multiprocessing.Process(target=save_worker, args=(str(self.repo), i)) for i in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(30)
            self.assertEqual(0, worker.exitcode)
        self.assertEqual(4, len(self.memory.records(kind="session")))

    def test_hooks_retry_compaction_and_denial(self):
        def event(name, **extra):
            return dispatch(self.memory, {"hook_event_name": name, "session_id": "native-fixture",
                "turn_id": "turn-1", "cwd": str(self.project), **extra}, simulated=True)
        patch = {"tool_name": "apply_patch", "tool_use_id": "call1",
                 "tool_input": {"command": "*** Begin Patch\n*** Add File: 模型.py\n+x\n*** End Patch"}}
        self.assertEqual("deny", event("PreToolUse", **patch)["hookSpecificOutput"]["permissionDecision"])
        self.assertEqual({}, event("UserPromptSubmit", prompt="Revise API Gateway"))
        self.assertTrue(self.memory.find_turn("native-fixture", "turn-1")["retrieval"])
        self.assertNotIn("permissionDecision", event("PreToolUse", **patch).get("hookSpecificOutput", {}))
        event("PostToolUse", **patch, tool_response="ok")
        event("PreCompact", trigger="manual")
        self.assertEqual({}, event("PostCompact", trigger="manual"))
        self.assertIn("Revise API Gateway", str(event("SessionStart", source="compact")))
        self.assertEqual("block", event("Stop")["decision"])
        self.assertEqual("block", event("Stop", stop_hook_active=True)["decision"])
        self.assertIn("systemMessage", event("Stop", stop_hook_active=True))
