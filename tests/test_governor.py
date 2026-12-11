import json
import unittest

import test_xpm
from xpm.hooks import dispatch
from xpm.governor import reserve, usage_report, ingest_usage, request_output


class GovernorTests(unittest.TestCase):
    setUp = test_xpm.MemoryTests.setUp

    def hook(self, event, turn="one", **fields):
        return dispatch(self.memory, {"hook_event_name": event, "session_id": "governor",
                                     "turn_id": turn, "cwd": str(self.project), **fields}, simulated=True)

    def test_zero_payload_persists_full_safe_request_and_retrieval(self):
        prompt = "检查目录。" + "甲" * 7000 + "\n禁止覆盖台阶，例外部位必须满足 1.75 m。\npassword=example-secret"
        issued = self.hook("UserPromptSubmit", prompt=prompt)
        task = self.memory.find_turn("governor", "one")
        request = self.memory.request(task["id"])
        self.assertIn("甲" * 7000, request["original_request"])
        self.assertIn("1.75 m", request["original_request"])
        self.assertNotIn("example-secret", str(request))
        self.assertNotIn("1.75 m", str(issued))
        self.assertTrue(task["retrieval"])
        self.assertEqual({}, self.hook("UserPromptSubmit", turn="two", prompt="查一下状态"))

    def test_budget_rollback_and_cross_hook_dedup(self):
        item = ("note", 1, "短摘要", False)
        first = reserve(self.memory, "s", "t", "g", "", "UserPromptSubmit", 50, [item], simulated=True)
        self.assertEqual("短摘要", first["text"])
        self.assertFalse(reserve(self.memory, "s", "t", "g", "", "SessionStart", 100, [item], simulated=True)["text"])
        first["finalize"](False)
        second = reserve(self.memory, "s", "t", "g", "", "SessionStart", 100, [item], simulated=True)
        self.assertTrue(second["text"])
        second["finalize"](True)
        self.assertFalse(reserve(self.memory, "s", "u", "g", "", "UserPromptSubmit", 50, [item], simulated=True)["text"])
        self.assertTrue(reserve(self.memory, "s", "u", "new", "", "SessionStart", 50, [item], simulated=True)["text"])
        report = usage_report(self.memory, simulated=True)
        self.assertIsNone(report["model_tokens"]["input"])
        self.assertGreaterEqual(report["duplicate_fragments"], 2)
        self.assertIsNone(report["confirmed_delivery_tokens"])

    def test_scope_and_revision_delta(self):
        data = {"title": "Gateway Rate Limit Spec", "summary": "Verify burst limit and queue capacity.",
                "body": "Confirmed by architecture review.", "category": "01_architecture",
                "tags": ["gateway", "ratelimit"]}
        row = self.memory.add(data)
        self.memory.add({**data, "title": "Gateway Branch Experiment", "body": "Read-only branch experiment.",
                         "summary": "Branch experiment only", "git_branch": "incompatible-test"})
        result = self.hook("UserPromptSubmit", prompt="Continue refining Gateway Rate Limit")
        self.assertIn(row["id"], str(result))
        self.assertNotIn("Branch Experiment", str(result))
        again = self.hook("UserPromptSubmit", turn="two", prompt="Continue refining Gateway Rate Limit")
        self.assertNotIn(row["id"], str(again))
        self.memory.update(row["id"], 1, {"summary": "Revised ceiling using live benchmark."})
        result = self.hook("UserPromptSubmit", turn="three", prompt="Continue refining Gateway Rate Limit")
        self.assertIn("Revised ceiling", str(result))

    def test_compact_recovers_original_only_once_and_preserves_long_constraints(self):
        prompt = "Only update gateway config, never change existing burst limit; if queue conflicts, adjust layout only with min throughput 2250 rps."
        self.hook("UserPromptSubmit", prompt=prompt)
        self.hook("PreCompact", event_id="compact-1")
        self.hook("PreCompact", event_id="compact-1")
        self.assertEqual({}, self.hook("PostCompact", event_id="compact-1"))
        result = self.hook("SessionStart", source="compact", turn="")
        self.assertIn(prompt, str(result))
        self.assertEqual({}, self.hook("SessionStart", source="compact", turn=""))

    def test_stop_saves_facts_without_extra_request_or_quality_claims(self):
        self.hook("UserPromptSubmit", prompt="检查台阶资产")
        result = self.hook("Stop", last_assistant_message="已比对台阶的原始文件，当前模型还需要现场视觉验收。")
        self.assertEqual({}, result)
        task = self.memory.find_turn("governor", "one")
        self.assertTrue(self.memory.verify_receipt(task["id"]))
        self.assertEqual("completed", task["turn_status"])
        self.assertNotEqual("completed", task["status"])
        self.assertEqual("not_tested", task["verification_status"])
        self.assertEqual(0, task["stop_count"])

    def test_import_real_usage_does_not_invent_metrics(self):
        task = self.memory.begin("缩减上下文用量")
        event = {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 80,
                                                      "output_tokens": 20}}
        ingest_usage(self.memory, task["id"], [event])
        ingest_usage(self.memory, task["id"], [event])
        report = usage_report(self.memory, task["id"])
        self.assertEqual({"input": 100, "cached_input": 80, "output": 20}, report["model_tokens"])
        self.assertIsNone(report["extra_model_requests"])

    def test_long_recovery_requires_every_original_part_for_writes(self):
        prompt = "禁止改动原台阶。允许在原轴线增加踏步，门槛例外为 2.25 m。\n" + "约束原文" * 850
        self.hook("UserPromptSubmit", prompt=prompt)
        task = self.memory.find_turn("governor", "one")
        self.hook("PreCompact", event_id="long")
        recovered = self.hook("SessionStart", source="compact", turn="")
        self.assertIn("--effective", str(recovered))
        self.assertNotIn(prompt, str(recovered))
        rows = self.memory.effective_requests(task["id"])
        manifest = request_output(self.memory, task["id"], rows)
        patch = {"tool_name": "apply_patch", "tool_use_id": "asset",
                 "tool_input": {"command": "*** Update File: hall.blend"}}
        self.assertEqual("deny", self.hook("PreToolUse", **patch)["hookSpecificOutput"]["permissionDecision"])
        segments = [request_output(self.memory, task["id"], rows, i)["original_request_part"]
                    for i in range(1, 1 + manifest["parts"])]
        self.assertEqual(prompt, "".join(segments))
        self.assertEqual({}, self.hook("PreToolUse", **patch))

    def test_corrections_keep_provenance_and_can_explicitly_replace(self):
        self.hook("UserPromptSubmit", prompt="放大主殿，禁止调整现有台阶。")
        self.hook("UserPromptSubmit", turn="two", prompt="纠正：门槛与台阶冲突时只调整布局。")
        task = self.memory.find_turn("governor", "two")
        self.assertEqual(2, len(self.memory.effective_requests(task["id"])))
        latest = self.memory.revise_request(task["id"], "必须沿用主殿柱网，但可重新做台阶。", replaces=True)
        self.assertEqual(2, latest["revision"])
        self.assertEqual(1, len(self.memory.effective_requests(task["id"])))
        self.assertIn("只调整布局", self.memory.request(task["id"], 1)["original_request"])
        self.hook("UserPromptSubmit", turn="two", prompt="纠正：验收净空为 2.40 m。")
        self.hook("UserPromptSubmit", turn="two", prompt="纠正：门槛与台阶冲突时只调整布局。")
        self.assertEqual(3, self.memory.request(task["id"])["revision"])
        self.assertIn("2.40 m", self.memory.request(task["id"])["original_request"])

    def test_policy_is_shared_across_handlers_and_required_text_is_atomic(self):
        first = reserve(self.memory, "s", "t", "g", "", "UserPromptSubmit", 20, [
            ("one", 1, "甲" * 8, False)])
        first["finalize"](True)
        second = reserve(self.memory, "s", "t", "g", "", "SessionStart", 100, [
            ("two", 1, "乙" * 8, False)])
        self.assertFalse(second["text"])
        hard = "禁止缩短门槛，除非净空超过 2.25 m。"
        issued = reserve(self.memory, "s", "t", "g", "", "SessionStart", 0, [("rule", 1, hard, True)])
        self.assertEqual(hard, issued["text"])

    def test_task_scope_survives_compaction_recovery(self):
        def add_scope(title, body, scope):
            return self.memory.add({"title": title, "summary": body, "body": body,
                                    "category": "01_architecture", "scope": scope})
        selected = add_scope("Gateway retry for outbound edge", "Gateway retry uses a capped jitter window.", "edge")
        excluded = add_scope("Gateway retry for queued data", "Gateway retry drains rejected updates overnight.", "queue")
        prompt = "Refine the Gateway retry policy while preserving idempotency"
        self.memory.begin(prompt, agent="codex", session="governor", turn="one",
                          cwd=self.project, scope="edge", execute_search=False)
        start = self.hook("UserPromptSubmit", prompt=prompt)
        self.assertIn(selected["id"], str(start))
        self.assertNotIn(excluded["id"], str(start))

        self.hook("PreCompact", event_id="scoped-compact")
        recovered = self.hook("SessionStart", source="compact", event_id="scoped-compact")
        self.assertIn(selected["id"], str(recovered))
        self.assertNotIn(excluded["id"], str(recovered))
