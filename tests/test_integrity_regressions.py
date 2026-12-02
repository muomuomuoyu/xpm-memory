"""Regression cases for audited migration, source bookkeeping, and verifier outcomes."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from xpm.core import Memory
from xpm.install import initialize, link
from xpm.migrate import migrate_v1_to_v2
from xpm.operator import enroll_operator, prompt_passphrase, require_operator
from xpm.registry import (check_dependencies, check_referenced_sources, link_source_memory,
                          list_sources, scan_doc_sources)
from xpm.storage import Error, atomic, deserialize, git, git_value, json_text, serialize, validate_record
from xpm.verify import (PythonUnittestValidator, _unittest_executed, approve_policy,
                        is_evidence_current, run_verification)


class IntegrityRegressions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.project, self.repo = base / "project", base / "memory"
        self.project.mkdir()
        initialize(self.repo, runtime=base / "runtime")
        link(self.project, self.repo)
        self.memory = Memory(self.repo)
        self.addCleanup(self.memory.close)

    def add_source(self, path):
        return self.memory.add({"title": "Audio configuration", "summary": "Local audio settings",
                                "body": "The project uses the reviewed settings.", "source_refs": [path]},
                               project_root=self.project)

    def test_legacy_course_registry_preserves_sources_and_accepts_new_entries(self):
        (self.project / "new.md").write_text("Fixture notes", encoding="utf-8")
        self.add_source("new.md")
        self.memory.state.executescript("""
            DROP INDEX idx_xpm_source_status;
            ALTER TABLE source_registry RENAME COLUMN scope TO course_scope;
            ALTER TABLE source_registry ADD COLUMN project_ref TEXT NOT NULL DEFAULT '';
            INSERT INTO source_registry
                (source_id, course_scope, project_ref, file_path, status, last_processed)
            VALUES ('legacy-source', 'reference', 'fixture-01', 'archived.md', 'historical_only', '2026-01-01');
        """)
        with Memory(self.repo) as upgraded:
            self.assertEqual(1, check_referenced_sources(upgraded, self.project, apply=True)["new"])
        with Memory(self.repo) as reopened:
            sources = {row["file_path"]: row for row in list_sources(reopened)}
            historical = sources["archived.md"]
            self.assertEqual(("legacy-source", "reference", "fixture-01", "historical_only"),
                             (historical["source_id"], historical["scope"], historical["project_ref"], historical["status"]))
            self.assertEqual("project", sources["new.md"]["scope"])

    def test_legacy_provenance_aliases_only_apply_to_version_one_records(self):
        record = self.add_source("fixture.md")
        for alias in ("teacher_explicit", "official_material", "unverified_guess", "ai_explanation"):
            with self.subTest(alias=alias):
                original = serialize(dict(record, schema_version=1, provenance=alias))
                legacy = deserialize(original)
                validate_record(legacy, self.memory.categories, allow_v1_provenance=True)
                self.assertEqual(original, serialize(legacy))
                with self.assertRaises(Error):
                    validate_record(legacy, self.memory.categories)
                modern = deserialize(serialize(dict(record, schema_version=2, provenance=alias)))
                with self.assertRaises(Error):
                    validate_record(modern, self.memory.categories, allow_v1_provenance=True)
        legacy = deserialize(serialize(dict(record, schema_version=1, provenance="unknown_origin")))
        with self.assertRaises(Error):
            validate_record(legacy, self.memory.categories, allow_v1_provenance=True)

    def test_exact_hidden_filename_for_check_link_and_dependencies(self):
        hidden = self.project / ".editorconfig"
        hidden.write_text("root = true", encoding="utf-8")
        (self.project / "editorconfig").write_text("different file", encoding="utf-8")
        record = self.add_source("./.editorconfig")
        check_referenced_sources(self.memory, self.project, apply=True)
        self.assertEqual([".editorconfig"], [r["file_path"] for r in list_sources(self.memory)])
        self.assertEqual(".editorconfig", link_source_memory(self.memory, "./.editorconfig", record["id"])["file_path"])
        hidden.unlink()
        self.assertEqual([".editorconfig"], check_referenced_sources(
            self.memory, self.project, target="./.editorconfig")["missing_items"])
        deps = check_dependencies(self.memory, self.project, target="./.editorconfig")
        self.assertEqual(1, deps["checked_dependencies"])
        self.assertEqual("source_missing", deps["affected_memories"][0]["validity"])

    def test_reappearing_source_leaves_missing_registry_state(self):
        source = self.project / "notes.md"
        source.write_text("version one", encoding="utf-8")
        self.add_source(source.name)
        for discover in ("check", "scan"):
            with self.subTest(discover=discover):
                check_referenced_sources(self.memory, self.project, apply=True)
                source.unlink()
                check_referenced_sources(self.memory, self.project, apply=True)
                self.assertEqual("missing", list_sources(self.memory)[0]["status"])
                source.write_text("version one", encoding="utf-8")
                if discover == "scan":
                    scan_doc_sources(self.memory, self.project, apply=True)
                else:
                    check_referenced_sources(self.memory, self.project, apply=True)
                row = list_sources(self.memory)[0]
                self.assertNotEqual("missing", row["status"])
                self.assertEqual(1, row["file_version"])

    def test_targeted_hash_keeps_stat_only_changes_visible(self):
        path = self.project / "sample.wav"
        path.write_bytes(b"first export")
        self.add_source(path.name)
        check_referenced_sources(self.memory, self.project, apply=True)
        path.write_bytes(b"longer second export")
        result = check_dependencies(self.memory, self.project, target=path.name, verify_binary=True)
        self.assertEqual("source_changed", result["affected_memories"][0]["validity"])
        result = check_referenced_sources(self.memory, self.project, target=path.name, verify_binary=True)
        self.assertEqual(1, result["updated"])

    def test_unittest_counts_executed_tests(self):
        tests_dir = self.project / "tests"
        tests_dir.mkdir()
        suite = tests_dir / "test_backend.py"
        skipped = ("import unittest\nclass Backend(unittest.TestCase):\n"
                   "    @unittest.skip('backend unavailable')\n    def test_optional(self): pass\n")
        suite.write_text(skipped, encoding="utf-8")
        validator = PythonUnittestValidator()
        self.assertEqual("failed", validator.run(self.project, {})["outcome"])
        suite.write_text(skipped + "    def test_available(self): self.assertEqual(3, 1 + 2)\n",
                         encoding="utf-8")
        self.assertEqual("passed", validator.run(self.project, {})["outcome"])

    def test_unittest_expected_failure_is_not_positive_evidence(self):
        suite = self.project / "test_outcome.py"
        suite.write_text("import unittest\nclass Run(unittest.TestCase):\n"
                         "    @unittest.expectedFailure\n"
                         "    def test_known_gap(self): self.fail('expected gap')\n", encoding="utf-8")
        config = {"command": [sys.executable, "-m", "unittest", "-q", "test_outcome"]}
        result = PythonUnittestValidator().run(self.project, config)
        self.assertEqual("failed", result["outcome"])
        summary = json.loads(result["log_text"])["result"]
        self.assertEqual((1, 0, 1), (summary["tests_run"], summary["successes"], summary["expected_failures"]))
        with self.assertRaisesRegex(Error, "python -m unittest"):
            PythonUnittestValidator().run(self.project, {"command": ["archiver", "-m", "unittest", "test_outcome"]})

    def test_unittest_counts_passing_methods_independently_of_skipped_subtests(self):
        suite = self.project / "test_outcome.py"
        suite.write_text("import unittest\nclass Run(unittest.TestCase):\n"
                         "    def test_working(self): self.assertEqual(4, 2+2)\n"
                         "    def test_backends(self):\n"
                         "        for name in ['a', 'b']:\n"
                         "            with self.subTest(name=name): self.skipTest('not installed')\n",
                         encoding="utf-8")
        config = {"command": [sys.executable, "-m", "unittest", "-q", "test_outcome"]}
        secret = "local synthetic approval"
        enroll_operator(self.memory, secret)
        policy = {"validator": "python_unittest", "watched_paths": [suite.name], **config}
        atomic(self.repo / ".memory" / "VERIFICATION.json", json_text({"policies": {"audio": policy}}))
        approve_policy(self.memory, "audio", operator_passphrase=secret)
        evidence = run_verification(self.memory, self.project, "audio")
        self.assertEqual("passed", evidence["outcome"])
        self.assertTrue(is_evidence_current(self.memory, self.project, evidence))
        self.assertEqual(" ".join(config["command"]), evidence["command"])
        summary = json.loads(Path(evidence["log_ref"]).read_text(encoding="utf-8"))["result"]
        self.assertEqual((2, 1, 2), (summary["tests_run"], summary["successes"], summary["skipped"]))

    def test_legacy_all_skipped_receipt_is_not_current(self):
        tests_dir = self.project / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_device.py").write_text(
            "import unittest\n@unittest.skip('device unavailable')\n"
            "class Audio(unittest.TestCase):\n    def test_device(self): pass\n", encoding="utf-8")
        secret = "local synthetic approval"
        enroll_operator(self.memory, secret)
        policy = {"validator": "python_unittest", "watched_paths": ["tests"]}
        atomic(self.repo / ".memory" / "VERIFICATION.json", json_text({"policies": {"audio": policy}}))
        approve_policy(self.memory, "audio", operator_passphrase=secret)
        evidence = run_verification(self.memory, self.project, "audio")
        # Reconstruct the unstructured log and outcome the published a1 stored.
        log = Path(evidence["log_ref"])
        output = json.loads(log.read_text(encoding="utf-8"))["output"]
        atomic(log, output)
        digest = hashlib.sha256(output.encode("utf-8")).hexdigest()
        self.memory.state.execute("UPDATE verification_evidence SET outcome='passed', summary_hash=? WHERE evidence_id=?",
                                  (digest, evidence["evidence_id"]))
        self.assertFalse(is_evidence_current(self.memory, self.project, evidence))

    def test_historical_unit_test_summaries_do_not_guess_subtest_success(self):
        separator = "-" * 70
        for progress, summary, flags, expected in [
            ("x", "Ran 1 test in 0.001s\n\nOK (expected failures=1)", [], False),
            (".ss", "Ran 2 tests in 0.001s\n\nOK (skipped=2)", [], True),
            ("test_a (Example) ... ok\ntest_b (Example) ... skipped 'offline'",
             "Ran 2 tests in 0.001s\n\nOK (skipped=1)", ["-v"], True),
            ("", "Ran 2 tests in 0.001s\n\nOK (skipped=2)", ["-q"], False),
            ("", "Ran 2 tests in 0.001s\n\nOK", ["-q"], True),
        ]:
            with self.subTest(progress=progress, flags=flags):
                self.assertEqual(expected, _unittest_executed(
                    f"{progress}\n{separator}\n{summary}\n", flags))

    def test_utf8_passphrase_confirmation_and_mismatch(self):
        phrase = "ensayo musical con canción"
        with (patch.object(sys.stdin, "isatty", return_value=True),
              patch.object(sys.stderr, "isatty", return_value=True),
              patch("getpass.getpass", side_effect=[phrase, phrase, phrase, phrase + "二"])):
            self.assertEqual(phrase, prompt_passphrase(enrollment=True))
            enroll_operator(self.memory, phrase)
            require_operator(self.memory, phrase)
            with self.assertRaisesRegex(Error, "do not match"):
                prompt_passphrase(enrollment=True)

    def legacy_record(self):
        path = self.project / "notes.md"
        path.write_text("legacy fact", encoding="utf-8")
        record = self.add_source(path.name)
        record["schema_version"] = 1
        record["status"] = "verified"
        record["verification"]["technical"] = "passed"
        record.pop("validity")
        record_path = self.repo / record.pop("path")
        atomic(record_path, serialize(record))
        page = self.repo / ".memory" / "book" / "00_project.md"
        atomic(page, self.memory._page("00_project", [record]))
        cfg = self.repo / ".memory" / "CONFIG.json"
        atomic(cfg, json_text({**self.memory.config, "schema_version": 1}) + "\n")
        git(self.repo, "add", "--", ".memory")
        git(self.repo, "-c", "user.name=Tests", "-c", "user.email=tests@localhost",
            "commit", "-m", "Legacy test state")
        self.memory.index.rebuild()
        return page, record_path

    def test_migration_journals_category_page_together_with_record(self):
        page, _ = self.legacy_record()
        original = page.read_bytes()
        with self.assertRaises(Error):
            migrate_v1_to_v2(self.memory, project_root=self.project, simulate_post_commit_failure=True)
        self.assertEqual(original, page.read_bytes())
        with self.assertRaises(Error):
            migrate_v1_to_v2(self.memory, project_root=self.project, simulate_interrupt=True)
        journal = json.loads((self.memory.runtime / "migration.json").read_text(encoding="utf-8"))
        self.assertIn(".memory/book/00_project.md", journal["plan"])
        migrate_v1_to_v2(self.memory, project_root=self.project)
        self.assertIn(" · review_required · ", page.read_text(encoding="utf-8"))
        self.assertEqual("", git_value(self.repo, "status", "--porcelain"))

    def test_migration_rollback_preserves_worktree_bytes_with_autocrlf(self):
        # Reproduce Git for Windows' checkout conversion on every CI platform.
        # Only the disposable memory repository's local config is changed.
        git(self.repo, "config", "--local", "core.autocrlf", "true")
        page, _ = self.legacy_record()
        original_lf = page.read_bytes()
        head = git_value(self.repo, "rev-parse", "HEAD")
        for original in (original_lf, original_lf.replace(b"\n", b"\r\n")):
            with self.subTest(line_ending="CRLF" if b"\r\n" in original else "LF"):
                page.write_bytes(original)
                git(self.repo, "add", "--", page.relative_to(self.repo).as_posix())
                self.assertEqual("", git_value(self.repo, "status", "--porcelain"))
                before = {p.relative_to(self.repo): p.read_bytes()
                          for p in (self.repo / ".memory").rglob("*") if p.is_file()}
                with self.assertRaisesRegex(Error, "模拟提交后失败"):
                    migrate_v1_to_v2(self.memory, project_root=self.project,
                                     simulate_post_commit_failure=True)
                self.assertEqual(head, git_value(self.repo, "rev-parse", "HEAD"))
                self.assertEqual("", git_value(self.repo, "status", "--porcelain"))
                self.assertEqual(before, {p.relative_to(self.repo): p.read_bytes()
                                          for p in (self.repo / ".memory").rglob("*") if p.is_file()})
                self.assertFalse((self.memory.runtime / "migration.json").exists())

    def test_repeat_migrate_repairs_only_legacy_generated_page(self):
        from xpm import migrate
        page, record_path = self.legacy_record()
        original_plan = migrate._make_plan

        def previous_release_plan(memory):
            return {k: v for k, v in original_plan(memory).items() if not k.startswith(".memory/book/")}

        with patch.object(migrate, "_make_plan", previous_release_plan):
            migrate_v1_to_v2(self.memory, project_root=self.project)
        self.assertIn(" · verified · ", page.read_text(encoding="utf-8"))
        record_bytes = record_path.read_bytes()
        dependency_rows = list(map(tuple, self.memory.state.execute("SELECT * FROM memory_dependencies")))
        (self.project / "notes.md").write_text("new bytes after the migration", encoding="utf-8")
        migrate_v1_to_v2(self.memory, project_root=self.project)
        self.assertIn(" · review_required · ", page.read_text(encoding="utf-8"))
        self.assertEqual(record_bytes, record_path.read_bytes())
        self.assertEqual(dependency_rows, list(map(tuple, self.memory.state.execute("SELECT * FROM memory_dependencies"))))
        self.assertEqual(page.relative_to(self.repo).as_posix(), git_value(
            self.repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"))
        head = git_value(self.repo, "rev-parse", "HEAD")
        self.assertTrue(migrate_v1_to_v2(self.memory, project_root=self.project)["already_migrated"])
        self.assertEqual(head, git_value(self.repo, "rev-parse", "HEAD"))

    def test_resume_legacy_migration_repairs_books_before_reporting_completion(self):
        from xpm import migrate
        page, _ = self.legacy_record()
        original_plan = migrate._make_plan

        def previous_release_plan(memory):
            return {k: v for k, v in original_plan(memory).items() if not k.startswith(".memory/book/")}

        with patch.object(migrate, "_make_plan", previous_release_plan), self.assertRaises(Error):
            migrate_v1_to_v2(self.memory, project_root=self.project, simulate_interrupt=True)
        result = migrate_v1_to_v2(self.memory, project_root=self.project)
        self.assertEqual("completed", result["status"])
        self.assertIn(" · review_required · ", page.read_text(encoding="utf-8"))
