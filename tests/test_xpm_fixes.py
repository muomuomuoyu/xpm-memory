from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest

from xpm.cli import main as cli_main
from xpm.core import Error, Memory
from xpm.install import initialize, link
from xpm.operator import enroll_operator
from xpm.verify import record_user_confirmation
from xpm.registry import (
    check_referenced_sources,
    link_source_memory,
    list_sources,
    registry_stats,
    scan_doc_sources,
)


class XpmFixesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="XPM_Fixes_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "GameProject"
        self.project.mkdir()
        self.repo = self.root / "XPM_Repo"
        self.runtime = self.root / "XPM_Runtime"
        initialize(self.repo, runtime=self.runtime)
        link(self.project, self.repo, agents=True)
        self.memory = Memory(self.repo)
        self.addCleanup(self.memory.close)

    def test_prefix_batch_read_category_filter_and_finish_flags(self):
        secret = "local test fixture authorization"
        enroll_operator(self.memory, secret)
        source = self.project / "StarlightApp" / "AGENTS.md"
        source.parent.mkdir()
        source.write_text("Preserve burst ceiling and refill rate.", encoding="utf-8")
        m1 = self.memory.add({
            "title": "Gateway Rate Limiter Master Spec",
            "summary": "Core API gateway token bucket specification",
            "body": "Body 1: Preserve burst ceiling and refill rate.",
            "category": "01_architecture",
            "provenance": "user_confirmed",
            "source_refs": ["StarlightApp/AGENTS.md"],
            "tags": ["gateway", "architecture"],
        }, project_root=self.project)
        record_user_confirmation(self.memory, "memory_user", m1["id"], kind="user_approved", operator_passphrase=secret)
        m1 = self.memory.update(m1["id"], m1["revision"], {"status": "user_approved", "verification": {"user": "approved"}}, project_root=self.project)
        m2 = self.memory.add({
            "title": "017 Cache Stampede Regression",
            "type": "failure",
            "summary": "Unbounded cache miss fan-out caused timeout",
            "body": "Body 2: Always use singleflight coalescing.",
            "category": "01_architecture",
            "provenance": "historical_measurement",
            "tags": ["017", "cache"],
        })

        # Empty query with --category and --task should list cleanly without unrecognized --task error
        task = self.memory.begin("Gateway architecture review", agent="antigravity", session="ag-fix-1", cwd=self.project)
        sbuf = io.StringIO()
        with redirect_stdout(sbuf):
            code = cli_main(["--memory", str(self.repo), "--project", str(self.project), "--json", "search", "--category", "01_architecture", "--task", task["id"]])
        self.assertEqual(0, code)
        self.assertIn("Gateway Rate Limiter Master Spec", sbuf.getvalue())

        fbuf = io.StringIO()
        with redirect_stdout(fbuf):
            code = cli_main(["--memory", str(self.repo), "--project", str(self.project), "--json", "failures", "--category", "01_architecture", "--task", task["id"]])
        self.assertEqual(0, code)
        self.assertIn("017 Cache Stampede Regression", fbuf.getvalue())

        # Prefix update should keep full UUID
        ubuf = io.StringIO()
        with redirect_stdout(ubuf):
            code = cli_main(["--memory", str(self.repo), "--project", str(self.project), "--json", "update", m1["id"][:8], "--revision", str(m1["revision"]), "--data", '{"summary": "Updated summary"}'])
        self.assertEqual(0, code)
        self.assertEqual(m1["revision"] + 1, self.memory.read(m1["id"])["revision"])
        self.assertFalse(self.memory.read(m1["id"])["user_confirmed"])

        # Batch prefix read (human mode must preserve body!)
        hbuf = io.StringIO()
        with redirect_stdout(hbuf):
            code = cli_main(["--memory", str(self.repo), "--project", str(self.project), "read", m1["id"][:8], m2["id"][:8], "--task", task["id"]])
        self.assertEqual(0, code)
        self.assertIn("Body 1:", hbuf.getvalue())
        self.assertIn("Body 2:", hbuf.getvalue())

        # Second read with full ID should recognize already_loaded from prefix read
        dup_read = self.memory.read(m1["id"], task=task["id"])
        self.assertTrue(dup_read.get("already_loaded"))

        # Direct flags on finish without JSON escaping or --title
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli_main([
                "--memory", str(self.repo), "--project", str(self.project), "--json", "finish", task["id"],
                "--status", "done", "--summary", "Completed gateway read-only review", "--tags", "gateway,review",
            ])
        self.assertEqual(0, code)
        self.assertTrue(self.memory.verify_receipt(task["id"]))
        receipt = self.memory.receipt(task["id"])
        self.assertEqual("completed", receipt["status"])

        # Invalid JSON gives PowerShell hint
        err = io.StringIO()
        with redirect_stderr(err):
            code = cli_main(["--memory", str(self.repo), "--project", str(self.project), "finish", task["id"], "--data", "{bad}"])
        self.assertEqual(2, code)
        self.assertIn("PowerShell", err.getvalue())

    def test_domain_isolation_and_provenance_validation(self):
        import json
        (self.repo / ".memory" / "PROFILES.json").write_text(json.dumps({
            "gateway": {
                "signals": ["gateway", "ratelimit", "proxy"],
                "preferred": {"01_architecture": 14},
                "excluded": ["05_operations"],
                "conditional_markers": [{
                    "category": "04_testing",
                    "markers": ["kubernetes", "helm"],
                    "allow_if_tokens": ["helm"],
                }],
            },
            "ops": {
                "signals": ["kubernetes", "helm", "deploy"],
                "preferred": {"05_operations": 14, "04_testing": 8},
                "excluded": ["01_architecture"],
            },
        }), encoding="utf-8")
        self.memory.close()
        self.memory = Memory(self.repo)
        self.addCleanup(self.memory.close)

        arch = self.memory.add({
            "title": "Gateway Rate Limit Policy",
            "summary": "Enforce token bucket limits at edge proxy",
            "body": "Verify latency and burst ceiling.",
            "category": "01_architecture",
            "provenance": "permanent_spec",
            "tags": ["gateway", "proxy"],
        })
        arch_fail = self.memory.add({
            "title": "Gateway Timeout Regression",
            "type": "failure",
            "summary": "Proxy timeout misconfiguration",
            "body": "Historical incident in gateway.",
            "category": "01_architecture",
            "provenance": "historical_measurement",
            "tags": ["gateway", "timeout"],
        })
        ops = self.memory.add({
            "title": "Kubernetes Rolling Deploy Failure",
            "type": "failure",
            "summary": "Helm chart readiness probe failed",
            "body": "Pod evicted before drain completed.",
            "category": "05_operations",
            "provenance": "technical_verified",
            "tags": ["kubernetes", "helm"],
        })
        ops_test = self.memory.add({
            "title": "Helm Staging Smoke Test",
            "summary": "Kubernetes helm smoke test verification",
            "body": "Helm chart deployment test.",
            "category": "04_testing",
            "tags": ["kubernetes", "helm"],
        })

        # Gateway queries must exclude 05_operations and helm-only 04_testing
        gw_hits = [h["id"] for h in self.memory.search("gateway proxy")]
        self.assertIn(arch["id"], gw_hits)
        self.assertNotIn(ops["id"], gw_hits)
        self.assertNotIn(ops_test["id"], gw_hits)

        gw_failures = [h["id"] for h in self.memory.search("gateway", failures=True)]
        self.assertEqual([arch_fail["id"]], gw_failures)

        # Ops queries must include ops + ops_test and exclude 01_architecture
        ops_hits = [h["id"] for h in self.memory.search("kubernetes helm")]
        self.assertIn(ops["id"], ops_hits)
        self.assertIn(ops_test["id"], ops_hits)
        self.assertNotIn(arch["id"], ops_hits)
        self.assertNotIn(arch_fail["id"], ops_hits)

        # Explicit cross-domain query allows both
        both_hits = [h["id"] for h in self.memory.search("gateway kubernetes")]
        self.assertIn(arch["id"], both_hits)
        self.assertIn(ops["id"], both_hits)

        # Invalid provenance rejected
        with self.assertRaises(Error):
            self.memory.add({
                "title": "Invalid Provenance Test",
                "summary": "Should be rejected",
                "body": "Test invalid provenance.",
                "category": "01_architecture",
                "provenance": "unknown_source_type",
            })

    def test_lightweight_source_registry_skips_binary_hashing(self):
        doc_dir = self.project / "StarlightApp" / "reviews"
        doc_dir.mkdir(parents=True)
        report = doc_dir / "review.md"
        report.write_text("# Review v1", encoding="utf-8")
        blend = self.project / "StarlightApp" / "reviews" / "big.blend"
        blend.write_bytes(b"BLENDER_BINARY_DATA")
        unity_lib = self.project / "UnityProj" / "Library"
        unity_lib.mkdir(parents=True)
        (unity_lib / "cache.md").write_text("ignored", encoding="utf-8")

        mem = self.memory.add({
            "title": "Starlight Review Record",
            "summary": "References markdown doc and large binary",
            "body": "Test lightweight source verification.",
            "category": "01_architecture",
            "source_refs": [
                "StarlightApp/reviews/review.md",
                "StarlightApp/reviews/big.blend",
            ],
        })

        chk1 = check_referenced_sources(self.memory, self.project, apply=True)
        self.assertEqual(2, chk1["new"])
        self.assertEqual(1, chk1["stat_only_binaries"])
        rows = {r["file_path"]: r for r in list_sources(self.memory)}
        self.assertEqual("", rows["StarlightApp/reviews/big.blend"]["sha256"])
        self.assertNotEqual("", rows["StarlightApp/reviews/review.md"]["sha256"])

        # Modify doc -> updated detected
        report.write_text("# Review v2", encoding="utf-8")
        chk2 = check_referenced_sources(self.memory, self.project, apply=True)
        self.assertEqual(1, chk2["updated"])
        self.assertEqual("pending_update", list_sources(self.memory, status="pending_update")[0]["status"])

        # scan_doc_sources ignores Library/ and skips binaries
        scan = scan_doc_sources(self.memory, self.project, apply=True, project_root=self.project)
        self.assertEqual(1, scan["skipped_binaries"])
        self.assertGreaterEqual(scan["excluded_dirs"], 1)
        linked = link_source_memory(self.memory, "StarlightApp/reviews/review.md", mem["id"])
        self.assertEqual("imported", linked["status"])
        self.assertGreaterEqual(registry_stats(self.memory)["total_sources"], 2)

    def test_antigravity_hook_adapter_and_opt_out(self):
        from xpm.agy_hook import handle_antigravity_hook

        self.memory.add({
            "title": "Starlight Worker Pipeline",
            "summary": "Five-stage async job pipeline",
            "body": "Use worker_runner.py by default.",
            "category": "02_implementation",
            "tags": ["Worker", "Pipeline"],
        })

        # Explicit opt-out must not write any task
        opt_out = handle_antigravity_hook(self.memory, {
            "hookEventName": "PreInvocation",
            "conversationId": "ag-optout",
            "lastUserInput": "Just list directory, do not write any memory",
            "cwd": str(self.project),
        })
        self.assertEqual({}, opt_out)
        self.assertEqual([], self.memory.active("ag-optout"))

        # PreInvocation auto-registers task and injects compact reminder
        pre = handle_antigravity_hook(self.memory, {
            "hookEventName": "PreInvocation",
            "conversationId": "ag-worker-1",
            "lastUserInput": "Explain Starlight Worker Pipeline without modifying any files",
            "cwd": str(self.project),
        })
        self.assertIn("injectSteps", pre)
        tasks = self.memory.active("ag-worker-1")
        self.assertEqual(1, len(tasks))
        tid = tasks[0]["id"]

        # Second PreInvocation in same session does not duplicate
        self.assertEqual({}, handle_antigravity_hook(self.memory, {
            "hookEventName": "PreInvocation",
            "conversationId": "ag-worker-1",
            "lastUserInput": "continue",
            "cwd": str(self.project),
        }))

        # Stop blocks once if unarchived, then respects continuationActive
        stop1 = handle_antigravity_hook(self.memory, {
            "hookEventName": "Stop",
            "conversationId": "ag-worker-1",
            "terminationReason": "NO_TOOL_CALL",
            "continuationActive": False,
        })
        self.assertEqual("continue", stop1.get("decision"))

        stop2 = handle_antigravity_hook(self.memory, {
            "hookEventName": "Stop",
            "conversationId": "ag-worker-1",
            "terminationReason": "NO_TOOL_CALL",
            "continuationActive": True,
        })
        self.assertEqual({}, stop2)

        # After finish, Stop allows exit
        self.memory.finish(tid, {"status": "completed", "summary": "Completed Worker Pipeline summary", "tags": ["Worker"]})
        self.assertEqual({}, handle_antigravity_hook(self.memory, {
            "hookEventName": "Stop",
            "conversationId": "ag-worker-1",
            "terminationReason": "NO_TOOL_CALL",
            "continuationActive": False,
        }))
