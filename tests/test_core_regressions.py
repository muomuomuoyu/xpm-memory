"""Behavioral regressions reproduced during the v0.2.0a1 release audit."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import xpm
from xpm.core import Memory
from xpm.install import initialize, link
from xpm.operator import enroll_operator
from xpm.storage import atomic, git_value, json_text
from xpm.verify import approve_policy, claim_fingerprint, run_verification


class CoreAuditRegressions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="xpm_core_audit_")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.project = self.base / "真实项目"
        self.project.mkdir()
        self.root = initialize(self.base / "memory", runtime=self.base / "runtime")
        link(self.project, self.root)
        self.memory = Memory(self.root)
        self.addCleanup(self.memory.close)

    def source(self, name, text="original source"):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def add(self, title, refs=(), **extra):
        return self.memory.add({"title": title, "summary": title + " observed behavior",
                                "body": title + " supporting detail", "source_refs": list(refs),
                                **extra}, project_root=self.project)

    def verified_record(self):
        path = self.source("session.md", "Session sample rate is 48 kHz.")
        record = self.add("Session sample rate", ["session.md"])
        secret = "synthetic regression authorization"
        enroll_operator(self.memory, secret)
        atomic(self.root / ".memory/VERIFICATION.json", json_text({"policies": {"session": {
            "validator": "file_assertions", "watched_paths": ["session.md"],
            "assertions": [{"path": "session.md", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}],
            "claim_hashes": [claim_fingerprint(record)],
        }}}))
        approve_policy(self.memory, "session", operator_passphrase=secret)
        evidence = run_verification(self.memory, self.project, "session")
        self.assertEqual("passed", evidence["outcome"])
        return self.memory.promote(record["id"], record["revision"], [evidence["evidence_id"]], project_root=self.project)

    def cli(self, cwd, *args):
        return subprocess.run([sys.executable, "-m", "xpm.cli", "--memory", str(self.root), "--json", *args],
                              cwd=cwd, env={**os.environ, "PYTHONPATH": str(Path(xpm.__file__).resolve().parent.parent)},
                              capture_output=True, text=True, encoding="utf-8", timeout=30)

    def test_unlinked_cwd_cannot_persistently_invalidate_verified_record(self):
        record = self.verified_record()
        before = git_value(self.root, "rev-parse", "HEAD")
        detached = self.base / "operator-directory"
        detached.mkdir()
        result = self.cli(detached, "read", record["id"])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(before, git_value(self.root, "rev-parse", "HEAD"))
        current = self.memory.read(record["id"], project_root=self.project)
        self.assertEqual(record["revision"], current["revision"])
        self.assertTrue(current["verified"])

    def test_linked_subdirectory_resolves_to_linked_project_root(self):
        record = self.verified_record()
        subdir = self.project / "nested" / "working"
        subdir.mkdir(parents=True)
        before = git_value(self.root, "rev-parse", "HEAD")
        result = self.cli(subdir, "read", record["id"])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(json.loads(result.stdout)["verified"])
        self.assertEqual(before, git_value(self.root, "rev-parse", "HEAD"))

    def test_legacy_unlinked_cached_root_cannot_change_source_validity(self):
        record = self.verified_record()
        detached = self.base / "unproven-legacy-root"
        detached.mkdir()
        self.memory.state.execute("DELETE FROM event_once WHERE key='project_root_binding'")
        self.memory.state.execute("INSERT OR REPLACE INTO event_once VALUES('last_project_root',?)", (str(detached),))
        before = git_value(self.root, "rev-parse", "HEAD")
        view = self.memory.read(record["id"])
        self.assertEqual(before, git_value(self.root, "rev-parse", "HEAD"))
        self.assertEqual(record["revision"], view["revision"])
        self.assertEqual("verified", view["status"])
        self.assertFalse(view["verified"])

    def test_explicit_linked_subdirectory_is_canonical_for_source_commands(self):
        record = self.verified_record()
        nested = self.project / "nested"
        nested.mkdir()
        before = git_value(self.root, "rev-parse", "HEAD")
        result = self.cli(self.base, "--project", str(nested), "sources", "deps", "--apply")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], json.loads(result.stdout)["affected_memories"])
        self.assertEqual(before, git_value(self.root, "rev-parse", "HEAD"))
        self.assertEqual(record["revision"], self.memory.read(record["id"], project_root=self.project)["revision"])
        begun = self.cli(self.base, "--project", str(nested), "begin", "Inspect the linked project")
        self.assertEqual(0, begun.returncode, begun.stderr)
        self.assertEqual(str(self.project.resolve()), json.loads(begun.stdout)["cwd"])

    def test_cached_project_relinked_elsewhere_is_no_longer_authoritative(self):
        record = self.verified_record()
        before = git_value(self.root, "rev-parse", "HEAD")
        other = initialize(self.base / "other-memory", runtime=self.base / "other-runtime")
        locator = self.project / ".codex/xpm.json"
        data = json.loads(locator.read_text(encoding="utf-8"))
        atomic(locator, json_text({**data, "memory": str(other)}))
        (self.project / "session.md").write_text("Different project content", encoding="utf-8")
        result = self.cli(self.base, "read", record["id"])
        self.assertEqual(0, result.returncode, result.stderr)
        view = json.loads(result.stdout)
        self.assertFalse(view["verified"])
        self.assertEqual(record["revision"], view["revision"])
        self.assertEqual(before, git_value(self.root, "rev-parse", "HEAD"))

    def test_multiple_linked_roots_make_an_implicit_read_unconfirmed(self):
        record = self.verified_record()
        another = self.base / "second-workspace"
        another.mkdir()
        link(another, self.root)
        before = git_value(self.root, "rev-parse", "HEAD")
        self.assertEqual(0, self.cli(another, "stats").returncode)
        result = self.cli(self.base, "read", record["id"])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(json.loads(result.stdout)["verified"])
        self.assertEqual(record["revision"], json.loads(result.stdout)["revision"])
        self.assertEqual(before, git_value(self.root, "rev-parse", "HEAD"))
        explicit = self.cli(self.base, "--project", str(self.project), "read", record["id"])
        self.assertEqual(0, explicit.returncode, explicit.stderr)
        self.assertTrue(json.loads(explicit.stdout)["verified"])

    def test_unconfirmed_task_root_does_not_borrow_cached_project_trust(self):
        record = self.verified_record()
        another = self.base / "unlinked-execution-directory"
        another.mkdir()
        task = self.memory.begin("Session sample rate", cwd=another, execute_search=False)
        context = self.memory.context("Session sample rate", task=task["id"])
        self.assertNotIn(record["id"], [r["id"] for r in context["results"]])

    def test_open_writer_and_reader_follow_rebuilt_index(self):
        first = self.add("Initial rhythm")
        code = """from pathlib import Path
import sys
from xpm.core import Memory
with Memory(Path(sys.argv[1])) as memory:
    memory.rebuild_damaged_index()
    memory.add({'title':'Second marker','summary':'New independently indexed data','body':'second unique detail'})
"""
        child = subprocess.run([sys.executable, "-c", code, str(self.root)],
                               env={**os.environ, "PYTHONPATH": str(Path(xpm.__file__).resolve().parent.parent)},
                               capture_output=True, text=True, timeout=30)
        self.assertEqual(0, child.returncode, child.stderr)
        self.assertEqual(2, self.memory.stats()["total"])
        third = self.add("Third marker")
        with Memory(self.root) as reopened:
            self.assertEqual(3, reopened.validate()["records"])
            self.assertEqual({first["id"], third["id"]},
                             {r["id"] for r in reopened.records() if r["title"] != "Second marker"})
            self.assertEqual(3, self.memory.validate()["records"])
            self.assertFalse(reopened.pending.exists())

    def test_denied_index_rotation_rebuilds_readable_database_in_place(self):
        record = self.add("Preserve data when rename is denied")
        real_replace = Path.replace
        def deny_open_database(path, target):
            if path == self.memory.index_path:
                raise PermissionError("An open connection prevents file replacement")
            return real_replace(path, target)
        with Memory(self.root) as rebuilder:
            with patch.object(Path, "replace", deny_open_database):
                self.assertEqual(1, rebuilder.rebuild_damaged_index())
            added = self.add("Writer remains usable after in-place rebuild")
            self.assertEqual(2, rebuilder.validate()["records"])
            self.assertEqual({record["id"], added["id"]}, {r["id"] for r in rebuilder.records()})

    def test_partial_index_rotation_is_rolled_back_before_fallback(self):
        self.add("Preserve both database and journal")
        real_replace = Path.replace
        def deny_sidecar(path, target):
            if path.name == "index.sqlite3-wal":
                raise PermissionError("Journal file is in use")
            return real_replace(path, target)
        with Memory(self.root) as rebuilder:
            self.assertTrue((rebuilder.runtime / "index.sqlite3-wal").exists())
            with patch.object(Path, "replace", deny_sidecar):
                self.assertEqual(1, rebuilder.rebuild_damaged_index())
            self.assertEqual(1, self.memory.validate()["records"])
            self.assertFalse(list(rebuilder.runtime.glob("index.sqlite3.backup-*")))

    def test_cleared_references_do_not_inherit_removed_dependencies(self):
        old_source = self.source("old.md")
        record = self.add("Revised design notes", ["old.md"])
        edited = self.memory.update(record["id"], record["revision"], {"source_refs": []}, project_root=self.project)
        old_source.unlink()
        view = self.memory.read(record["id"], project_root=self.project)
        self.assertEqual(edited["revision"], view["revision"])
        self.assertFalse(view["stale"])
        self.assertEqual(0, self.memory.state.execute(
            "SELECT COUNT(*) FROM memory_dependencies WHERE memory_id=? AND revision=?",
            (record["id"], edited["revision"])).fetchone()[0])

    def test_editing_references_preserves_retained_source_baselines(self):
        path = self.source("retained.md")
        self.source("removed.md", "remove this dependency")
        self.source("new.md", "new source")
        record = self.add("Reference maintenance", ["retained.md", "removed.md"])
        original = self.memory.state.execute(
            "SELECT sha256,size_bytes,mtime,recorded_at FROM memory_dependencies WHERE memory_id=? AND file_path='retained.md'",
            (record["id"],)).fetchone()
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
        edited = self.memory.update(record["id"], record["revision"],
                                    {"source_refs": ["retained.md", "new.md"]}, project_root=self.project)
        rows = self.memory.state.execute(
            "SELECT file_path,sha256,size_bytes,mtime,recorded_at FROM memory_dependencies WHERE memory_id=? AND revision=?",
            (record["id"], edited["revision"])).fetchall()
        self.assertEqual({"retained.md", "new.md"}, {r[0] for r in rows})
        self.assertEqual(tuple(original), next(tuple(r)[1:] for r in rows if r[0] == "retained.md"))

    def test_search_refills_after_invalidating_the_top_candidate(self):
        obsolete = self.source("gain.md")
        self.source("toolbar.md", "toolbar source")
        first = self.add("Metronome", ["gain.md"])
        second = self.add("Transport toolbar", ["toolbar.md"], tags=["metronome"])
        self.assertEqual([first["id"], second["id"]],
                         [r["id"] for r in self.memory.search("metronome", project_root=self.project, limit=2)])
        obsolete.unlink()
        self.assertEqual([second["id"]],
                         [r["id"] for r in self.memory.search("metronome", project_root=self.project, limit=1)])

    def test_satisfied_search_does_not_invalidate_unreturned_candidates(self):
        self.source("gain.md")
        obsolete = self.source("toolbar.md", "toolbar source")
        first = self.add("Metronome", ["gain.md"])
        second = self.add("Transport toolbar", ["toolbar.md"], tags=["metronome"])
        obsolete.unlink()
        before = git_value(self.root, "rev-parse", "HEAD")
        self.assertEqual([first["id"]],
                         [r["id"] for r in self.memory.search("metronome", project_root=self.project, limit=1)])
        self.assertEqual(before, git_value(self.root, "rev-parse", "HEAD"))
        self.assertEqual(second["revision"], self.memory.index.get(second["id"])[1]["revision"])


if __name__ == "__main__":
    unittest.main()
