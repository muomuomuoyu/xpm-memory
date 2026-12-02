"""Regression coverage for adapter-level privacy decisions and lifecycle handoffs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_xpm
from xpm.agy_hook import handle_antigravity_hook
from xpm.hooks import EVENTS, dispatch
from xpm.install import PROTOCOL, configure_hooks, initialize, link, locate
from xpm.native import hook_listing
from xpm.storage import Error


class AdapterRegressions(unittest.TestCase):
    setUp = test_xpm.MemoryTests.setUp

    def codex(self, event, turn="t1", **fields):
        return dispatch(self.memory, {"hook_event_name": event, "cwd": str(self.project),
                                      "session_id": "cx", "turn_id": turn, **fields}, simulated=True)

    def ag(self, event, turn=None, prompt="", **fields):
        payload = {"hookEventName": event, "conversationId": "ag", "cwd": str(self.project),
                   "lastUserInput": prompt, **fields}
        if turn:
            payload["turnId"] = turn
        return handle_antigravity_hook(self.memory, payload)

    def test_codex_suppression_survives_followup_and_late_turn(self):
        self.codex("UserPromptSubmit", prompt="禁止写入记忆。PRIVATE_FIXTURE")
        for event in ("SessionStart", "PreToolUse", "PostToolUse", "PreCompact", "PostCompact",
                      "SubagentStart", "SubagentStop", "Stop", "Interrupt", "SessionEnd"):
            self.assertEqual({}, self.codex(event, turn="", last_assistant_message="Private fictional answer"))
        self.assertEqual([], self.memory.active("cx"))
        self.assertEqual(0, self.memory.state.execute("SELECT COUNT(*) FROM events").fetchone()[0])
        self.codex("UserPromptSubmit", turn="t2", prompt="暂时不要更新交接记忆，检查目录。")
        self.assertIsNotNone(self.memory.find_turn("cx", "t2"))
        self.assertEqual({}, self.codex("Stop", turn="t1", last_assistant_message="Private fictional answer"))
        self.assertEqual(0, self.memory.state.execute("SELECT COUNT(*) FROM receipts").fetchone()[0])

    def test_cold_hooks_in_separate_processes_do_not_create_memory_runtime(self):
        for adapter in ("codex", "antigravity"):
            with self.subTest(adapter=adapter):
                repo = initialize(self.root / (adapter + "-memory"))
                project = self.root / adapter
                project.mkdir()
                link(project, repo)
                runtime = self.root / (adapter + "-memory.runtime")
                if adapter == "codex":
                    configure_hooks(project, EVENTS)
                    program = [sys.executable, str(project / ".codex/hooks/xpm_hook.py")]
                    events = [{"hook_event_name": "UserPromptSubmit", "session_id": "one",
                               "turn_id": "one", "prompt": "Please don't write this to memory."},
                              {"hook_event_name": "Stop", "session_id": "one"}]
                else:
                    program = [sys.executable, "-m", "xpm.agy_hook"]
                    events = [{"hookEventName": "PreInvocation", "conversationId": "one",
                               "lastUserInput": "不要把这段对话写进记忆。"},
                              {"hookEventName": "Stop", "conversationId": "one"}]
                env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
                       "TMPDIR": str(self.root), "TMP": str(self.root), "TEMP": str(self.root)}
                for ev in events:
                    ev["cwd"] = str(project)
                    result = subprocess.run(program, input=json.dumps(ev), cwd=project, env=env,
                                            capture_output=True, encoding="utf-8", check=True)
                    self.assertEqual({}, json.loads(result.stdout))
                    self.assertFalse(runtime.exists())

    def test_ag_suppression_does_not_nudge_previous_task(self):
        self.ag("PreInvocation", "one", "Count fixture files")
        self.ag("PreInvocation", "private", "No memory persistence. Private fixture.")
        self.assertEqual({}, self.ag("Stop"))
        self.assertEqual({}, self.ag("Stop", "private"))
        self.assertFalse(self.memory.state.execute("SELECT 1 FROM event_once WHERE key LIKE 'agy-stop-nudged:%'").fetchone())
        self.assertTrue(self.ag("PreInvocation", "three", "New fixture task.").get("injectSteps"))
        self.assertEqual({}, self.ag("Stop", "private"))

    def test_ag_explicit_turn_replay_new_turn_and_revision(self):
        first = self.ag("PreInvocation", "host-one", "Count the measures.")
        self.assertIn("injectSteps", first)
        self.assertEqual({}, self.ag("PreInvocation", "host-one", "Count the measures."))
        self.ag("PreInvocation", "host-one", "Correction: use five beats.")
        self.ag("PreInvocation", "host-one", "Count the measures.")
        state = self.memory.active("ag")[0]
        self.assertEqual("host-one", state["turn"])
        request = self.memory.request(state["id"])
        self.assertEqual((2, "Correction: use five beats.", "antigravity_preinvocation"),
                         (request["revision"], request["original_request"], request["source"]))
        self.memory.finish(state["id"], {"summary": "First fixture completed.", "status": "completed", "tags": ["test"]})
        self.assertEqual({}, self.ag("PreInvocation", "host-one", "Count the measures."))
        self.assertIn("injectSteps", self.ag("PreInvocation", "host-two", "Next fixture task."))
        self.assertEqual("host-two", self.memory.active("ag")[0]["turn"])

    def test_ag_legacy_conversation_and_startup_adopts_host_turn(self):
        self.ag("SessionStart", prompt="Check fixture files.")
        self.ag("PreInvocation", "host-id", "Check fixture files.")
        tasks = self.memory.active("ag")
        self.assertEqual(1, len(tasks))
        self.assertEqual("host-id", tasks[0]["turn"])
        self.memory.finish(tasks[0]["id"], {"summary": "Checked fixture files.", "status": "completed", "tags": ["test"]})
        self.assertEqual({}, self.ag("PreInvocation", prompt="Check fixture files."))
        self.assertIn("injectSteps", self.ag("PreInvocation", prompt="A different fixture task."))

    def test_ag_distinct_explicit_ids_can_repeat_the_same_words(self):
        self.ag("PreInvocation", "turn-1", "Run fixture diagnostics.")
        self.ag("PreInvocation", "host-two", "Run fixture diagnostics.")
        self.assertEqual({"turn-1", "host-two"}, {t["turn"] for t in self.memory.active("ag")})

    def test_startup_turn_binding_cannot_invalidate_a_concurrent_receipt(self):
        from xpm import agy_hook
        self.ag("SessionStart", prompt="Check fixture files.")
        task = self.memory.active("ag")[0]["id"]
        original_seen = agy_hook._seen_prompt
        def finish_between_lookup_and_binding(memory, task_id, prompt):
            observed = original_seen(memory, task_id, prompt)
            memory.finish(task_id, {"status": "completed", "summary": "Finished concurrent fixture.",
                                    "tags": ["test"]})
            return observed
        with patch.object(agy_hook, "_seen_prompt", side_effect=finish_between_lookup_and_binding):
            self.ag("PreInvocation", "native-id", "Check fixture files.")
        self.assertTrue(self.memory.verify_receipt(task))

    def test_explicit_and_scoped_consent_phrases(self):
        from xpm.persistence import OPT_OUT
        for prompt in ("请勿写入任何项目记忆", "请别记住本次对话", "Don't remember this conversation.",
                       "不要把这段对话写进记忆", "Do not write any memory."):
            with self.subTest(prompt=prompt):
                self.assertRegex(prompt, OPT_OUT)
        for prompt in ("暂时不要更新交接记忆", "不要写入 README 文件", "Don't write to the project file.",
                       "Save memory usage statistics", "请保留记忆"):
            with self.subTest(prompt=prompt):
                self.assertNotRegex(prompt, OPT_OUT)

    def test_codex_explicit_replay_restores_only_once(self):
        item = self.memory.add({"title": "Argo fixture", "summary": "Test Argo working fixture.",
                                "category": "01_architecture", "body": "Reference for the fixture."})
        fields = {"prompt": "request xpm context Argo fixture", "event_id": "same-event"}
        self.assertIn(item["id"], str(self.codex("UserPromptSubmit", **fields)))
        self.assertEqual({}, self.codex("UserPromptSubmit", **fields))
        self.assertIn(item["id"], str(self.codex("UserPromptSubmit", turn="t2", **fields)))

    def test_compact_missing_pre_recovers_latest_task(self):
        self.codex("UserPromptSubmit", prompt="First fixture constraint.")
        self.codex("PreCompact", event_id="a")
        self.codex("PostCompact", event_id="a")
        self.codex("SessionStart", turn="", source="compact", event_id="a")
        self.codex("UserPromptSubmit", turn="t2", prompt="New fixture constraint identifier.")
        result = self.codex("SessionStart", turn="t2", source="compact", event_id="b")
        self.assertIn("New fixture constraint identifier.", str(result))
        self.assertEqual({}, self.codex("SessionStart", turn="t2", source="compact", event_id="b"))

    def test_manual_compaction_reuses_archived_turn_without_adding_checkpoint(self):
        from xpm.governor import frame

        self.codex("UserPromptSubmit", prompt="Keep the fixture constraint ORBITAL-47.")
        task = self.memory.active("cx")[0]["id"]
        self.memory.finish(task, {"status": "awaiting_user", "summary": "The fixture is waiting for review.",
                                  "tags": ["fixture"], "executed": [], "affected_files": [], "tests": [],
                                  "failures": [], "remaining": ["Review the fixture."]}, automatic=True)
        checkpoint = self.memory.last_checkpoint(task)
        self.assertEqual({}, self.codex("PreCompact", turn="manual", event_id="compact-1"))
        self.codex("PostCompact", turn="manual", event_id="compact-1")
        self.assertEqual("post", frame(self.memory, "cx")["phase"])
        self.assertEqual(checkpoint, self.memory.last_checkpoint(task))
        self.assertTrue(self.memory.verify_receipt(task))
        recovery = self.codex("SessionStart", turn="", source="compact", event_id="compact-1")
        self.assertIn("ORBITAL-47", str(recovery))

    def test_user_config_wrong_shape_preserved(self):
        file = self.project / ".codex/hooks.json"
        file.write_text("[]", encoding="utf-8")
        with self.assertRaises(Error):
            configure_hooks(self.project, EVENTS)
        self.assertEqual("[]", file.read_text(encoding="utf-8"))
        self.assertFalse((self.project / ".codex/hooks/xpm_hook.py").exists())

    def test_generated_codex_finish_instruction_declares_failures(self):
        self.assertTrue("failures" in PROTOCOL and "affected" in PROTOCOL)

    def test_invalid_project_locator_reports_input_error(self):
        file = self.project / ".codex/xpm.json"
        for invalid in ("[]", '{"memory":null}', '{"memory":""}', "{truncated"):
            with self.subTest(invalid=invalid):
                file.write_text(invalid, encoding="utf-8")
                with self.assertRaises(Error):
                    locate(self.project)

    def test_native_protocol_warning_is_preserved_and_sanitized(self):
        program = ("import json,sys\n"
                   "for line in sys.stdin:\n"
                   " d=json.loads(line)\n"
                   " if d.get('id')==1: print(json.dumps({'id':1,'result':{}}),flush=True)\n"
                   " if d.get('id')==2:\n"
                   "  print(json.dumps({'method':'configWarning','params':{'summary':'Fixture config warning',"
                   "'details':'password=fictitious_password_99'}}),flush=True)\n"
                   "  print(json.dumps({'id':2,'result':{'data':[{'hooks':[]}]}}),flush=True)\n")
        real_popen = subprocess.Popen
        with patch("xpm.native.subprocess.Popen", side_effect=lambda args, **kw: real_popen([sys.executable,"-c",program], **kw)):
            warnings = hook_listing(self.project)["warnings"]
        self.assertIn("Fixture config warning", str(warnings))
        self.assertNotIn("fictitious_password_99", str(warnings))

    def test_old_allowed_prompt_cannot_resume_a_private_session(self):
        for agent in ("codex", "antigravity"):
            def send(turn, prompt):
                if agent == "codex":
                    return self.codex("UserPromptSubmit", turn=turn, prompt=prompt)
                return self.ag("PreInvocation", turn, prompt)
            def stop():
                if agent == "codex":
                    return self.codex("Stop", turn="", last_assistant_message="Private fixture answer.")
                return self.ag("Stop")
            with self.subTest(agent=agent):
                send("first", "Count fixture files.")
                send("private", "Do not write any memory.")
                send("first", "Count fixture files.")
                self.assertEqual({}, stop())
                send(None, "Possibly a replay without a turn identifier.")
                self.assertEqual({}, stop())
                send("next", "A new allowed fixture.")
                session = "cx" if agent == "codex" else "ag"
                self.assertEqual({"first", "next"}, {t["turn"] for t in self.memory.active(session)})

    def test_old_compaction_events_cannot_reopen_budget_or_restore_old_frame(self):
        from xpm.governor import frame
        self.codex("UserPromptSubmit", prompt="Preserve the active fixture constraint.")
        for event_id in ("a", "b"):
            self.codex("PreCompact", event_id=event_id)
            self.codex("PostCompact", event_id=event_id)
            self.assertIn("fixture", str(self.codex("SessionStart", source="compact", event_id=event_id)))
        latest = frame(self.memory, "cx")
        for event in ("SessionStart", "PreCompact", "PostCompact"):
            self.assertEqual({}, self.codex(event, source="compact", event_id="a"))
            self.assertEqual(latest, frame(self.memory, "cx"))
        self.assertEqual({}, self.codex("SessionStart", source="compact", event_id="b"))

    def test_ag_uses_confirmed_workspace_for_new_and_existing_tasks(self):
        unrelated = self.root / "unlinked"
        unrelated.mkdir()
        (self.project / "beam.txt").write_text("beam", encoding="utf-8")
        item = self.memory.add({"title": "Beam calibration", "summary": "Beam fixture settings",
                                "body": "Inspect the beam settings", "source_refs": ["beam.txt"]},
                               project_root=self.project)
        fields = {"workspacePaths": [str(self.project)], "cwd": str(unrelated)}
        canonical_project = self.project.resolve()
        self.ag("PreInvocation", "native", "Beam calibration", **fields)
        state = self.memory.active("ag")[0]
        self.assertEqual(str(canonical_project), state["cwd"])
        self.memory.state.execute("UPDATE tasks SET cwd=? WHERE id=?", (str(unrelated), state["id"]))
        with patch.object(self.memory, "refresh_loaded", wraps=self.memory.refresh_loaded) as refresh:
            self.ag("PreInvocation", "native", "Beam calibration", **fields)
            self.assertEqual(canonical_project, Path(refresh.call_args.args[1]))
        self.assertEqual(item["revision"], self.memory.index.get(item["id"])[1]["revision"])

    def test_native_discovery_preserves_untrusted_project_warning(self):
        program = ("import json,sys\n"
                   "for line in sys.stdin:\n"
                   " d=json.loads(line)\n"
                   " if d.get('id')==1: print(json.dumps({'id':1,'result':{}}),flush=True)\n"
                   " if d.get('id')==2:\n"
                   "  print('Project-local config, hooks, and exec policies are disabled until the project is trusted',file=sys.stderr,flush=True)\n"
                   "  print(json.dumps({'id':2,'result':{'data':[{'hooks':[]}]}}),flush=True)\n")
        real_popen = subprocess.Popen
        with patch("xpm.native.subprocess.Popen", side_effect=lambda args, **kw: real_popen([sys.executable,"-c",program], **kw)):
            self.assertTrue(hook_listing(self.project)["warnings"])
