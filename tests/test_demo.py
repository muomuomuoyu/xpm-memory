"""The fictional quickstart must work without bypassing the verification gate."""
import shutil
import tempfile
import unittest
from pathlib import Path

from examples.seed_demo import seed_demo
from xpm.core import Memory


class DemoTests(unittest.TestCase):
    def test_seed_demo_without_self_approval(self):
        with tempfile.TemporaryDirectory(prefix="xpm_demo_") as tmp:
            root = Path(tmp)
            project = root / "project"
            shutil.copytree(Path(__file__).resolve().parents[1] / "examples" / "demo-project", project)
            mem = root / "memory"
            result = seed_demo(project, mem, root / "runtime")
            self.assertEqual(3, len(result["records"]))
            self.assertIn("Rate Limiter", result["top_hit"])
            with Memory(mem) as memory:
                for mid in result["records"]:
                    record = memory.read(mid, project_root=project)
                    self.assertEqual("unverified", record["status"])
                    self.assertFalse(record["verified"])
                    self.assertFalse(record["user_confirmed"])
                    self.assertEqual("unchecked", record["verification"]["technical"])
                self.assertEqual(0, memory.state.execute("SELECT COUNT(*) FROM operator_authority").fetchone()[0])
                self.assertEqual(0, memory.state.execute("SELECT COUNT(*) FROM user_confirmations").fetchone()[0])
                self.assertEqual(0, memory.state.execute("SELECT COUNT(*) FROM verification_evidence").fetchone()[0])
