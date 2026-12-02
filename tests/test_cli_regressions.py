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


if __name__ == "__main__":
    unittest.main()
