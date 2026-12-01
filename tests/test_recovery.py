import json
import multiprocessing
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_xpm
from xpm.core import Memory
from xpm.hooks import EVENTS, dispatch, entry
from xpm.install import configure_hooks, link, locate, update_agents
from xpm.storage import Error, git, git_value


def concurrent_edit(root, memory_id, body):
    with Memory(root) as memory:
        try:
            memory.update(memory_id, 1, {"body": body})
        except Error:
            if len(memory.records("conflict")) != 1:
                raise


class ReliabilityTests(unittest.TestCase):
    setUp = test_xpm.MemoryTests.setUp
    knowledge = test_xpm.MemoryTests.knowledge

    def fixture(self, name, turn="turn-j", session="session-j", **extra):
        return dispatch(self.memory, {"hook_event_name": name, "session_id": session,
            "turn_id": turn, "cwd": str(self.project), **extra}, simulated=True)

    def test_exact_fuzzy_mixed_and_context(self):
        (self.repo / ".memory" / "ALIASES.json").write_text(
            json.dumps([["rate limiter", "限流器", "token bucket"], ["gateway", "网关"]]),
            encoding="utf-8",
        )
        self.memory.close()
        self.memory = Memory(self.repo)
        self.addCleanup(self.memory.close)
        spec = self.memory.add({"title": "Token Bucket 限流器与 Gateway 路由",
            "summary": "Distributed rate limiter and gateway routing", "body": "Rate limiter flow, burst and refill.",
            "tags": ["RateLimiter", "Gateway"], "category": "02_implementation"})
        for query in ("限流器", "RateLimiter", "Token Bucket", "Gateway 路由", "rate limiter"):
            self.assertEqual(spec["id"], self.memory.search(query)[0]["id"], query)
        stale = self.memory.add({"title": "Legacy RateLimiter v1", "summary": "Archived v1",
            "status": "deprecated", "body": "Legacy experiment, reference only.", "category": "02_implementation"})
        self.assertNotIn(stale["id"], [hit["id"] for hit in self.memory.search("RateLimiter")])
        self.assertIn(stale["id"], [hit["id"] for hit in self.memory.search("RateLimiter", history=True)])
        task = self.memory.begin("RateLimiter Gateway", agent="antigravity")
        self.memory.read(spec["id"], task["id"])
        self.assertTrue(self.memory.read(spec["id"], task["id"])["already_loaded"])
        self.assertFalse(self.memory.context("RateLimiter", task=task["id"])["results"])
        context = self.memory.context("RateLimiter", task=task["id"], rehydrate=True, budget=600)
        self.assertTrue(context["results"])
        self.assertLessEqual(context["estimated_tokens"], 600)
        with Memory(self.repo, fallback=True) as fallback:
            self.assertFalse(fallback.index.fts)
            self.assertEqual(spec["id"], fallback.search("RateLimiter")[0]["id"])

    def test_similar_knowledge_and_concurrent_revision(self):
        old = self.knowledge("Gateway Rate Limiter Configuration", "Configure token bucket burst and refill rate")
        candidate = {"category": "01_architecture", "title": "Gateway Rate Limiter Configuration",
                     "summary": "Configure token bucket burst and refill rate", "body": "Add new benchmark evidence."}
        self.assertTrue(self.memory.duplicates(candidate)[0]["topic"])
        processes = [multiprocessing.Process(target=concurrent_edit, args=(self.repo, old["id"], text))
                     for text in ("Keep original burst limit, record metrics", "Add new benchmark evidence.")]
        for worker in processes:
            worker.start()
        for worker in processes:
            worker.join(30)
            self.assertEqual(worker.exitcode, 0)
        self.assertEqual(self.memory.read(old["id"])["revision"], 2)
        self.assertEqual(len(self.memory.records("conflict")), 1)

    def test_receipt_forgery_and_duplicate_stop_turn(self):
        self.fixture("UserPromptSubmit", prompt="真实目标核对")
        task = self.memory.find_turn("session-j", "turn-j")
        fake = self.repo / ".memory/sessions/fake.md"
        fake.parent.mkdir(parents=True, exist_ok=True)
        fake.write_text("", encoding="utf-8")
        forged = {"task_id": task["id"], "memory_id": "fake", "path": str(fake), "memory_status": "saved"}
        self.memory.state.execute("INSERT INTO receipts VALUES(?,?)", (task["id"], json.dumps(forged)))
        self.assertFalse(self.memory.verify_receipt(task["id"]))
        first = self.fixture("Stop", event_id="native-event-A")
        self.assertEqual(first, self.fixture("Stop", event_id="native-event-A"))
        self.fixture("UserPromptSubmit", turn="continuation", prompt=first["reason"])
        self.assertEqual(task["id"], self.memory.find_turn("session-j", "continuation")["id"])
        second = self.fixture("Stop", turn="continuation", event_id="native-event-B", stop_hook_active=True)
        self.assertEqual(second["decision"], "block")
        self.assertIn("systemMessage", self.fixture("Stop", turn="continuation", stop_hook_active=True))
        self.assertEqual(1, len(self.memory.active("session-j")))
        self.assertEqual("recovery", self.memory.task(task["id"])["memory_status"])

    def test_out_of_order_interrupt_cross_agent_conflict_and_compact(self):
        self.fixture("UserPromptSubmit", prompt="Maintain gateway and preserve burst limit")
        codex = self.memory.find_turn("session-j", "turn-j")
        dsh = self.memory.begin("修改模型", agent="dsh", cwd=self.project)
        patch_event = {"tool_name": "apply_patch", "tool_use_id": "call-asset",
                       "tool_input": {"command": "*** Update File: 共用.blend"}}
        self.memory.claim(dsh["id"], [str(self.project / "共用.blend")])
        result = self.fixture("PreToolUse", **patch_event)
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.fixture("PostToolUse", **patch_event, tool_response="Process exited with code 9")
        self.fixture("PostToolUse", **patch_event, tool_response="Process exited with code 0")
        self.assertEqual(self.memory.evidence(codex["id"])[0]["status"], "failed")
        self.memory.checkpoint(codex["id"], {"remaining": ["检查原台阶"]})
        self.fixture("PreCompact", trigger="manual")
        self.fixture("PostCompact", trigger="manual")
        result = self.fixture("SessionStart", source="compact", turn="")
        self.assertIn("检查原台阶", result["hookSpecificOutput"]["additionalContext"])
        self.fixture("Interrupt")
        self.fixture("SessionEnd", turn="")
        self.assertEqual(self.memory.task(codex["id"])["status"], "interrupted")
        self.assertTrue(self.memory.locks(dsh["id"]))

    def test_shutdown_and_index_rebuild_preserve_work(self):
        script = (
            "from pathlib import Path\nfrom xpm.core import Memory\n"
            "import sys,time\n"
            "with Memory(Path(sys.argv[1])) as m:\n"
            " t=m.begin('恢复异常退出',agent='codex',session='kill-fixture',cwd=sys.argv[2]); "
            "m.checkpoint(t['id'],{'remaining':['重新做实测']}); "
            "m.claim(t['id'],['test.blend']); print(t['id'],flush=True); time.sleep(30)\n")
        child = subprocess.Popen([sys.executable, "-c", script, str(self.repo), str(self.project)],
                                 stdout=subprocess.PIPE, text=True)
        try:
            task = child.stdout.readline().strip()
            self.assertTrue(task)
        finally:
            child.kill()
            child.wait(timeout=5)
            child.stdout.close()
        self.assertIn("重新做实测", self.memory.last_checkpoint(task)["remaining"])
        self.assertTrue(self.memory.locks(task))
        self.memory.rebuild_damaged_index()
        self.assertIn("重新做实测", self.memory.last_checkpoint(task)["remaining"])
        self.assertTrue(self.memory.locks(task))

    def test_incomplete_commit_recovers_and_preserves_staging(self):
        unrelated = self.repo / "unrelated.blend"
        unrelated.write_bytes(b"placeholder")
        git(self.repo, "add", "--", unrelated.name)
        staged = git_value(self.repo, "ls-files", "--stage", "--", unrelated.name)
        codex = self.memory.begin("归档阶段验证")
        report = {"title": "阶段验证任务恢复", "summary": "记录真实检查与待办", "status": "paused", "tags": ["验证"]}
        with patch.object(self.memory, "complete_receipt", side_effect=Error("模拟 Git 后进程故障")):
            with self.assertRaises(Error):
                self.memory.finish(codex["id"], report)
        self.assertTrue(self.memory.pending.exists())
        before = git_value(self.repo, "rev-parse", "HEAD")
        self.assertFalse(self.memory.verify_receipt(codex["id"]))
        self.memory.recover()
        self.assertEqual(before, git_value(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(staged, git_value(self.repo, "ls-files", "--stage", "--", unrelated.name))
        self.assertFalse(git_value(self.repo, "ls-tree", "HEAD", "--", unrelated.name))
        self.assertFalse(git_value(self.repo, "remote"))
        self.assertTrue(self.memory.verify_receipt(codex["id"]))

    def test_worktree_discovery_and_asset_protection(self):
        repo = self.root / "开发仓库"
        repo.mkdir()
        git(repo, "init")
        git(repo, "-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "--allow-empty", "-m", "test")
        base = git_value(repo, "rev-parse", "HEAD")
        link(repo, self.repo, shared=True)
        other = self.root / "链接工作树"
        git(repo, "worktree", "add", "-b", "other", str(other))
        self.assertEqual(locate(other)[0], self.repo.resolve())
        self.assertEqual(base, git_value(repo, "rev-parse", "HEAD"))
        self.assertEqual(base, git_value(other, "rev-parse", "HEAD"))
        self.assertFalse(git_value(repo, "ls-files", "--stage"))

    def test_shutdown_scope_and_sensitive_records(self):
        one = self.fixture("UserPromptSubmit", session="one", prompt="检查资产")
        self.fixture("UserPromptSubmit", session="two", prompt="检查装备")
        self.fixture("SessionEnd", session="one")
        self.assertEqual("running", self.memory.find_turn("two", "turn-j")["status"])
        with self.assertRaises(Error):
            self.knowledge("凭证样例", "password=" + "dummy_private_test")
        step = self.fixture("UserPromptSubmit", session="secret", prompt="测试 password=" + "dummy_private_test")
        self.assertNotIn("dummy_private_test", str(step))
        self.assertNotIn("dummy_private_test", self.memory.find_turn("secret", "turn-j")["goal"])

    def test_install_uninstall_and_malformed_config(self):
        hooks = self.project / ".codex/hooks.json"
        other = {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "fixture"}]}]}
        hooks.write_text(json.dumps({"hooks": other}), encoding="utf-8")
        self.assertTrue(configure_hooks(self.project, EVENTS)["changed"])
        self.assertFalse(configure_hooks(self.project, EVENTS)["changed"])
        self.assertTrue(configure_hooks(self.project, EVENTS, remove=True)["changed"])
        self.assertEqual(other, json.loads(hooks.read_text(encoding="utf-8"))["hooks"])
        hooks.write_text("{invalid", encoding="utf-8")
        with self.assertRaises(ValueError):
            configure_hooks(self.project, EVENTS)
        self.assertEqual("{invalid", hooks.read_text(encoding="utf-8"))
        agents = self.project / "AGENTS.md"
        original = "# Existing\r\nKeep existing text\r\n".encode()
        agents.write_bytes(original)
        update_agents(self.project, "协议")
        self.assertTrue(agents.read_bytes().startswith(original))
        update_agents(self.project, "新协议")
        self.assertTrue(agents.read_bytes().startswith(original))
        update_agents(self.project, "")
        self.assertNotIn(b"XPM", agents.read_bytes())

    def test_hook_transport_simulated_and_invalid_json(self):
        program = ("from pathlib import Path; import sys; from xpm.hooks import entry;"
                   "entry(Path(sys.argv[1]),Path(sys.argv[2]),simulated=True)")
        command = [sys.executable, "-c", program, str(self.repo), str(self.project)]
        data = {"hook_event_name": "SessionStart", "session_id": "encoding-test", "cwd": str(self.project)}
        response = subprocess.run(command, input=json.dumps(data, ensure_ascii=False), encoding="utf-8",
                                  capture_output=True, check=True)
        self.assertEqual({}, json.loads(response.stdout))
        self.assertIsNotNone(self.memory.state.execute(
            "SELECT 1 FROM events WHERE event='SessionStart' AND session='encoding-test'").fetchone())
        invalid = subprocess.run(command, input="{bad", encoding="utf-8", capture_output=True, check=True)
        self.assertIn("systemMessage", json.loads(invalid.stdout))
        self.assertTrue(list((self.memory.runtime / "emergency").glob("*.json")))

    def test_saved_round_and_blob_remain_immutable(self):
        task = self.memory.begin("归档已暂停任务")
        receipt = self.memory.finish(task["id"], {
            "title": "归档已暂停的制作任务", "summary": "保留实测数据及待办",
            "tags": ["检查"], "status": "paused"})
        with self.assertRaises(Error):
            self.memory.update(receipt["memory_id"], 1, {"status": "deprecated"})
        with self.assertRaises(Error):
            self.memory.transition(task["id"], "running")
        with self.assertRaises(Error):
            self.memory.takeover(task["id"], "dsh", "new-session", "已停止", True)
        self.assertTrue(self.memory.verify_receipt(task["id"]))

    def test_tool_claim_prevents_release_until_completion(self):
        first = self.memory.begin("验证资产占用事务", cwd=self.project)
        second = self.memory.begin("检查同一资产", cwd=self.project)
        paths = [str(self.project / "scope.blend")]
        self.assertTrue(self.memory.begin_tool(first["id"], "tool-a", "apply_patch", paths, {}))
        self.assertFalse(self.memory.begin_tool(first["id"], "tool-a", "apply_patch", paths, {}))
        with self.assertRaises(Error):
            self.memory.release(first["id"])
        with self.assertRaises(Error):
            self.memory.claim(second["id"], paths)

    def test_recovery_respects_staged_deletion(self):
        old = self.knowledge("有基线的建筑尺寸检查", "原始测量佐证")
        publish = self.memory._recover
        with patch.object(self.memory, "_recover", side_effect=[None, Error("模拟提交前崩溃")]):
            with self.assertRaises(Error):
                self.memory.update(old["id"], 1, {"body": "预备修订测量"})
        git(self.repo, "rm", "--cached", "--", old["path"])
        with self.assertRaisesRegex(Error, "暂存编辑"):
            publish()
        self.assertIn(old["path"], git_value(self.repo, "diff", "--cached", "--name-only"))
        self.assertTrue(self.memory.pending.exists())

    def test_hook_does_not_route_nested_workspace_to_parent(self):
        nested = self.project / "nested"
        nested.mkdir()
        other = test_xpm.initialize(self.root / "second-memory")
        link(nested, other)
        program = ("from pathlib import Path; import sys; from xpm.hooks import entry;"
                   "entry(Path(sys.argv[1]),Path(sys.argv[2]),simulated=True)")
        args = [sys.executable, "-c", program, str(self.repo), str(self.project)]
        event = {"hook_event_name": "UserPromptSubmit", "session_id": "nested", "turn_id": "one",
                 "cwd": str(nested), "prompt": "读取嵌套项目"}
        response = subprocess.run(args, input=json.dumps(event), encoding="utf-8", capture_output=True, check=True)
        self.assertEqual({}, json.loads(response.stdout))
        self.assertFalse(self.memory.active("nested"))
