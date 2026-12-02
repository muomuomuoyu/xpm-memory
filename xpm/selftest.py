"""Small installed-package diagnostics; the complete regression suite remains in tests/."""
from pathlib import Path
import sys
import tempfile
import unittest

from .core import Memory
from .install import initialize, link
from .storage import Error


class InstallationChecks(unittest.TestCase):
    """All writes belong to a disposable, isolated fixture, never the selected user store."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="xpm_selftest_")
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.project = base / "project"
        self.project.mkdir()
        self.root = initialize(base / "memory", runtime=base / "runtime")
        link(self.project, self.root, agents=False)
        self.memory = Memory(self.root)
        self.addCleanup(self.memory.close)

    def test_record_search_and_rebuild(self):
        record = self.memory.add({"title": "节拍器 Metronome", "summary": "Preserve the seven-beat grouping",
                                  "body": "这是安装自检的虚构记录。"})
        self.assertEqual(record["id"], self.memory.search("metronome")[0]["id"])
        self.memory.rebuild()
        self.assertEqual("这是安装自检的虚构记录。", self.memory.read(record["id"])["body"])
        self.assertEqual(1, self.memory.validate()["records"])

    def test_task_receipt_round_trip(self):
        task = self.memory.begin("Check fictional arrangement", cwd=self.project, original="保留七拍分组。")
        self.memory.finish(task["id"], {"status": "completed", "summary": "Completed the isolated installation check",
                                        "tags": ["selftest"], "tests": "isolated fixture"})
        self.assertTrue(self.memory.verify_receipt(task["id"]))
        with self.assertRaises(Error):
            self.memory.checkpoint(task["id"], {"remaining": ["cannot append to a finished turn"]})

    def test_source_invalidation(self):
        source = self.project / "fixture.md"
        source.write_text("Original source", encoding="utf-8")
        record = self.memory.add({"title": "Source dependency", "summary": "Tracks the fixture",
                                  "body": "A disposable source-backed record", "source_refs": ["fixture.md"]},
                                 project_root=self.project)
        source.unlink()
        view = self.memory.read(record["id"], project_root=self.project)
        self.assertEqual("source_missing", view["validity"])
        self.assertTrue(view["stale"])

    def test_fallback_write_remains_searchable(self):
        with Memory(self.root, fallback=True) as fallback:
            record = fallback.add({"title": "Playback control", "summary": "quasipercussion fixture",
                                   "body": "An isolated alternate-query-mode record"})
        self.assertEqual(record["id"], self.memory.search("quasipercussion")[0]["id"])


def run_selftest(*, stream=None):
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(InstallationChecks)
    result = unittest.TextTestRunner(stream=stream or sys.stderr, verbosity=1).run(suite)
    if result.testsRun == 0 or not result.wasSuccessful() or result.skipped:
        raise Error("XPM 安装自检未全部通过；请查看以上错误")
    return {"tests": result.testsRun, "scope": "installed-package smoke tests", "isolated": True,
            "native_client_acceptance": False}


if __name__ == "__main__":
    run_selftest()
