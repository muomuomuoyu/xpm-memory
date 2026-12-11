"""Public CLI behavior must also work from the installed wheel."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import xpm
from xpm.core import Memory
from xpm.install import initialize, link
from xpm.storage import git_value


class CliAuditRegressions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="xpm_cli_audit_")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.project = self.base / "project"
        self.project.mkdir()
        self.root = initialize(self.base / "memory", runtime=self.base / "runtime")
        link(self.project, self.root)
        self.memory = Memory(self.root)
        self.addCleanup(self.memory.close)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "xpm.cli", "--memory", str(self.root),
                               "--project", str(self.project), "--json", *args], cwd=self.project,
                              env={**os.environ, "PYTHONPATH": str(Path(xpm.__file__).resolve().parent.parent)},
                              capture_output=True, text=True, encoding="utf-8", timeout=40)

    def test_handoff_inspect_rejects_mutation_payload(self):
        task = self.memory.begin("Inspect an existing task", cwd=self.project)
        before = self.memory.last_checkpoint(task["id"])
        result = self.cli("handoff", task["id"], "--inspect", "--data", '{"remaining":["unexpected write"]}')
        self.assertEqual(2, result.returncode, result.stdout)
        self.assertEqual(before, self.memory.last_checkpoint(task["id"]))
        self.assertEqual(0, self.cli("handoff", task["id"], "--inspect").returncode)

    def test_codex_task_finish_accepts_complete_truthful_cli_flags(self):
        task = self.memory.begin("Inspect the arrangement without editing", agent="codex", cwd=self.project)
        result = self.cli("finish", task["id"], "--status", "completed", "--summary", "Completed isolated read-only inspection",
                          "--executed", "Inspected the supplied arrangement", "--affected-files", "",
                          "--tests", "not_tested", "--failures", "", "--remaining", "", "--tags", "inspection")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(self.memory.verify_receipt(task["id"]))

    def test_codex_test_uses_isolated_shipped_fixtures(self):
        before = git_value(self.root, "rev-parse", "HEAD")
        result = self.cli("codex", "test")
        self.assertEqual(0, result.returncode, result.stderr)
        report = json.loads(result.stdout)
        self.assertGreater(report["tests"], 0)
        self.assertEqual(before, git_value(self.root, "rev-parse", "HEAD"))
        self.assertEqual([], self.memory.active())
        self.assertFalse((self.root / "tests").exists())

    def test_codex_doctor_preserves_recovery_state_without_a_known_project(self):
        self.memory.close()
        (self.base / "runtime/index.sqlite3").write_bytes(b"not a SQLite database")
        result = subprocess.run([sys.executable, "-m", "xpm.cli", "--memory", str(self.root),
                                 "--json", "codex", "doctor"], cwd=self.base,
                                env={**os.environ, "PYTHONPATH": str(Path(xpm.__file__).resolve().parent.parent)},
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("RECOVERY", json.loads(result.stdout)["state"])


    def test_scoped_task_retrieval_survives_cli_takeover(self):
        records = {}
        for scope, title, body in (
            ("project", "Gateway retry overview", "Gateway retry policy uses a shared error budget."),
            ("edge", "Gateway retry at the edge", "Gateway retry uses jitter for outbound edge requests."),
            ("queue", "Gateway retry in the queue", "Gateway retry schedules deferred work for an unacknowledged message."),
        ):
            records[scope] = self.memory.add({"title": title, "summary": body, "body": body, "scope": scope,
                                              "category": "01_architecture"})["id"]

        def run(*args, expected=0):
            response = self.cli(*args)
            self.assertEqual(expected, response.returncode, response.stderr)
            return json.loads(response.stdout) if expected == 0 else None

        def ids(results):
            return {hit["id"] for hit in results}

        edge_results = {records["edge"], records["project"]}
        initial = run("begin", "Gateway retry", "--scope", "edge", "--session", "first", "--turn", "one")
        task = initial["id"]
        self.assertEqual("edge", initial["context_scope"])
        self.assertEqual(edge_results, ids(initial["context"]["results"]))
        replay = run("begin", "Gateway retry", "--session", "first", "--turn", "one")
        self.assertEqual(task, replay["id"])
        self.assertEqual("edge", run("handoff", task, "--inspect")["task"]["context_scope"])
        run("begin", "Gateway retry", "--scope", "queue", "--session", "first", "--turn", "one", expected=2)

        run("pause", task)
        successor = run("takeover", task, "--agent", "manual", "--session", "second", "--reason", "Continue",
                        "--confirm-stopped")
        self.assertEqual(task, successor["id"])
        self.assertEqual(edge_results, ids(run("search", "--task", task)))
        self.assertEqual({records["queue"], records["project"]}, ids(
            run("context", "--task", task, "--scope", "queue")["results"]))
        self.assertEqual(set(records.values()), ids(run("context", "--task", task, "--scope", "all")["results"]))
        self.assertEqual(edge_results, ids(run("context", "--task", task)["results"]))

        run("finish", task, "--status", "completed", "--summary", "Completed a fictional review", "--tags", "review")
        continued = run("takeover", task, "--agent", "manual", "--session", "third", "--reason", "Continue",
                        "--confirm-stopped")["task"]
        self.assertNotEqual(task, continued["id"])
        self.assertEqual("edge", continued["context_scope"])
        self.assertEqual(edge_results, ids(continued["context"]["results"]))

    def test_unscoped_task_keeps_project_lookup_and_response_shape(self):
        row = self.memory.add({"title": "Shared gateway retry", "summary": "Shared default for a fictional gateway",
                               "body": "The project has retry defaults.", "category": "01_architecture"})
        self.memory.add({"title": "Gateway retry edge module", "summary": "Independent edge socket details",
                         "body": "The edge module has different retry defaults.", "category": "01_architecture",
                         "scope": "edge"})
        result = self.cli("begin", "Gateway retry", "--session", "unscoped")
        self.assertEqual(0, result.returncode, result.stderr)
        task = json.loads(result.stdout)
        self.assertNotIn("context_scope", task)
        self.assertEqual([row["id"]], [hit["id"] for hit in task["context"]["results"]])

    def test_all_scope_task_can_search_history(self):
        records = set()
        for scope, status in (("project", "unverified"), ("edge", "deprecated")):
            title = f"Gateway retry policy {scope}"
            row = self.memory.add({"title": title, "summary": title, "body": title,
                                   "category": "01_architecture", "scope": scope, "status": status})
            records.add(row["id"])
        task = self.memory.begin("Gateway retry", cwd=self.project, scope="all")["id"]

        for command in ("search", "context"):
            with self.subTest(command=command):
                response = self.cli(command, "--task", task, "--history")
                self.assertEqual(0, response.returncode, response.stderr)
                result = json.loads(response.stdout)
                if command == "context":
                    result = result["results"]
                self.assertEqual(records, {hit["id"] for hit in result})

        with Memory(self.root, fallback=True) as fallback:
            results = fallback.context("Gateway retry", task=task, history=True)["results"]
            self.assertEqual(records, {hit["id"] for hit in results})

    def test_explicit_history_query_accepts_stale_task_hint(self):
        row = self.memory.add({"title": "Shared gateway retry", "summary": "Recorded retry policy",
                               "body": "The project has retry defaults.", "category": "01_architecture"})
        response = self.cli("search", "Gateway retry", "--scope", "project", "--history",
                            "--task", "00000000-0000-0000-0000-000000000001")
        self.assertEqual(0, response.returncode, response.stderr)
        self.assertEqual([row["id"]], [record["id"] for record in json.loads(response.stdout)])

if __name__ == "__main__":
    unittest.main()
