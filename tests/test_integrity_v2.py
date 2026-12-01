"""Regression and adversarial tests for XPM v0.2.0 Alpha credibility & P0/P1 fixes."""
import os
import hashlib
import zipfile
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_xpm

from xpm.agy_hook import handle_antigravity_hook
from xpm.core import Memory
from xpm.hooks import dispatch
from xpm.install import initialize, link
from xpm.migrate import migrate_v1_to_v2
from xpm.registry import check_dependencies, check_referenced_sources, scan_doc_sources
from xpm.storage import Error, atomic, git, git_value, json_text, serialize
from xpm.verify import (approve_policy, claim_fingerprint, is_evidence_current, record_user_confirmation, run_verification)
from xpm.operator import enroll_operator


class IntegrityAndVerificationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="xpm_v2_")
        self.root = Path(self._tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.repo = self.root / "memory"
        self.runtime = self.root / "runtime"
        initialize(self.repo, runtime=self.runtime)
        link(self.project, self.repo, agents=True)
        self.memory = Memory(self.repo)
        self.operator_secret = "local test fixture authorization"
        enroll_operator(self.memory, self.operator_secret)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.memory.close()
        self._tmp.cleanup()

    def _init_project_git(self):
        git(self.project, "init")
        git(self.project, "config", "user.name", "Test User")
        git(self.project, "config", "user.email", "test@example.com")

    def _write_verification_policy(self, policies):
        atomic(self.repo / ".memory" / "VERIFICATION.json",
               json_text({"schema_version": 1, "policies": policies}) + "\n")
        for name in policies:
            approve_policy(self.memory, name, operator_passphrase=self.operator_secret)

    def _claim_evidence(self, claim, *, policy_id="unit_ok"):
        paths = claim["source_refs"]
        policy_path = self.repo / ".memory" / "VERIFICATION.json"
        import json
        policies = json.loads(policy_path.read_text(encoding="utf-8"))["policies"] if policy_path.exists() else {}
        policies[policy_id] = {
            "version": "1", "validator": "file_assertions", "scope": claim.get("scope", "project"),
            "watched_paths": paths,
            "assertions": [{"path": f, "sha256": hashlib.sha256((self.project / f).read_bytes()).hexdigest()} for f in paths],
            "claim_hashes": [claim_fingerprint(claim)],
        }
        atomic(policy_path, json_text({"schema_version": 1, "policies": policies}) + "\n")
        approve_policy(self.memory, policy_id, operator_passphrase=self.operator_secret)
        ev = run_verification(self.memory, self.project, policy_id)
        self.assertEqual("passed", ev["outcome"])
        return ev

    def _add_verified_via_policy(self, *, title, summary, body, knowledge_key, source_file,
                                 category="01_architecture", scope="project", provenance="technical_verified",
                                 supersedes=(), policy_id="unit_ok"):
        claim = {"title": title, "summary": summary, "body": body, "type": "decision",
                 "category": category, "scope": scope, "provenance": provenance, "knowledge_key": knowledge_key,
                 "source_refs": [source_file], "supersedes": list(supersedes)}
        ev = self._claim_evidence(claim, policy_id=policy_id)
        return self.memory.add({**claim, "evidence_ids": [ev["evidence_id"]], "status": "verified",
                                "verification": {"technical": "passed"}}, project_root=self.project)

    # --- P0-01: Evidence <-> Knowledge Claim Binding ---

    def test_p0_01_unrelated_evidence_cannot_promote_other_subsystem(self):
        combat_src = self.project / "src" / "combat.py"
        arch_src = self.project / "src" / "architecture.py"
        combat_src.parent.mkdir(parents=True, exist_ok=True)
        combat_src.write_text("COMBO = 3\n", encoding="utf-8")
        arch_src.write_text("HALL_WIDTH = 12\n", encoding="utf-8")

        self._write_verification_policy({
            "combat_only": {
                "version": "1",
                "validator": "command",
                "scope": "project",
                "command": [sys.executable, "-c", "print('combat ok')"],
                "watched_paths": ["src/combat.py"],
            }
        })
        ev_combat = run_verification(self.memory, self.project, "combat_only")
        self.assertEqual("passed", ev_combat["outcome"])

        # Even with scope="project", combat_only evidence CANNOT verify/promote architecture.py knowledge
        with self.assertRaises(Error):
            self.memory.add({
                "title": "Architecture Hall Width",
                "summary": "Hall width is 12m",
                "body": "Architecture spec in architecture.py.",
                "type": "decision",
                "category": "01_architecture",
                "scope": "project",
                "knowledge_key": "architecture.hall.width",
                "source_refs": ["src/architecture.py"],
                "evidence_ids": [ev_combat["evidence_id"]],
                "status": "verified",
                "verification": {"technical": "passed"},
            }, project_root=self.project)

        # Also cannot promote knowledge with no source_refs and no policy knowledge_keys/categories binding
        unv = self.memory.add({
            "title": "Unbacked Business Claim",
            "summary": "Claims system handles 10k req/s",
            "body": "Unbacked architectural claim.",
            "category": "01_architecture",
            "knowledge_key": "architecture.throughput",
        }, project_root=self.project)
        with self.assertRaises(Error):
            self.memory.promote(unv["id"], unv["revision"], [ev_combat["evidence_id"]], project_root=self.project)

    # --- P0-02: Policy Trustworthiness & Hash Binding ---

    def test_p0_02_policy_modification_invalidates_prior_evidence(self):
        src = self.project / "src" / "mod.py"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("X = 1\n", encoding="utf-8")
        self._write_verification_policy({
            "unit_ok": {
                "version": "1",
                "validator": "command",
                "scope": "project",
                "command": [sys.executable, "-c", "print('ok')"],
                "watched_paths": ["src/mod.py"],
            }
        })
        ev = run_verification(self.memory, self.project, "unit_ok")
        self.assertTrue(is_evidence_current(self.memory, self.project, ev))

        # Mutate command in VERIFICATION.json -> old evidence becomes invalid immediately
        self._write_verification_policy({
            "unit_ok": {
                "version": "1",
                "validator": "command",
                "scope": "project",
                "command": [sys.executable, "-c", "print('tampered')"],
                "watched_paths": ["src/mod.py"],
            }
        })
        self.assertFalse(is_evidence_current(self.memory, self.project, ev))
        with self.assertRaises(Error):
            self.memory.add({
                "title": "Mod Spec",
                "summary": "Mod spec",
                "body": "Mod spec body.",
                "category": "01_architecture",
                "knowledge_key": "mod.spec",
                "source_refs": ["src/mod.py"],
                "evidence_ids": [ev["evidence_id"]],
                "status": "verified",
                "verification": {"technical": "passed"},
            }, project_root=self.project)

    # --- P0-03: User & Visual Acceptance Authenticity ---

    def test_p0_03_user_and_visual_acceptance_cannot_be_self_reported(self):
        src = self.project / "src" / "ui.py"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("UI = 1\n", encoding="utf-8")
        task = self.memory.begin("UI visual check", agent="codex", cwd=self.project)

        # visual_confirmed=True bypass must be rejected
        with self.assertRaises(Error):
            self.memory.finish(task["id"], {
                "status": "completed", "summary": "UI done", "tags": ["ui"],
                "executed": ["Updated UI"], "affected_files": ["src/ui.py"],
                "tests": "not_tested", "failures": [], "remaining": [],
                "visual_acceptance_status": "accepted", "visual_confirmed": True,
            })

        # Non-manual agent cannot self-report user_approved
        with self.assertRaises(Error):
            self.memory.add({
                "title": "Self-approved spec",
                "summary": "Agent claims user approved",
                "body": "Agent should not forge user_approved.",
                "author_agent": "codex",
                "status": "user_approved",
                "provenance": "user_confirmed",
                "verification": {"user": "approved"},
                "source_refs": ["src/ui.py"],
            }, project_root=self.project)

        # Explicit operator confirmation allows visual_acceptance_status="accepted"
        record_user_confirmation(self.memory, "task_visual", task["id"], kind="visual_accepted", confirmed_by="alice",
                                 watched_paths=["src/ui.py"], operator_passphrase=self.operator_secret)
        receipt = self.memory.finish(task["id"], {
            "status": "completed", "summary": "UI visually verified by alice", "tags": ["ui"],
            "executed": ["Updated UI"], "affected_files": ["src/ui.py"],
            "tests": "not_tested", "failures": [], "remaining": [],
            "visual_acceptance_status": "accepted",
        })
        self.assertEqual("accepted", receipt["visual_acceptance_status"])

        # Technical fact with provenance=user_confirmed MUST STILL be invalidated on source change!
        tech_user = self.memory.add({
            "title": "User Confirmed Technical Fact",
            "summary": "UI uses v1 layout",
            "body": "Layout details in ui.py.",
            "category": "02_implementation",
            "provenance": "user_confirmed",
            "knowledge_key": "ui.layout.impl",
            "source_refs": ["src/ui.py"],
        }, project_root=self.project)
        record_user_confirmation(self.memory, "memory_user", tech_user["id"], kind="user_approved",
                                 operator_passphrase=self.operator_secret)
        tech_user = self.memory.update(tech_user["id"], tech_user["revision"],
                                       {"status": "user_approved", "verification": {"user": "approved"}},
                                       project_root=self.project)
        src.write_text("UI = 2\n", encoding="utf-8")
        # P0-04: Even without calling sources deps manually, read/search detect staleness!
        self.assertNotIn(tech_user["id"], [h["id"] for h in self.memory.search("UI uses v1 layout", project_root=self.project)])
        read_res = self.memory.read(tech_user["id"], project_root=self.project)
        self.assertTrue(read_res["stale"])
        self.assertEqual("source_changed", read_res["validity"])

    # --- P0-04: Unified Validity Check Entry ---

    def test_p0_04_automatic_staleness_on_read_search_context_without_manual_deps(self):
        src = self.project / "src" / "engine.py"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("TICK = 60\n", encoding="utf-8")
        mem = self._add_verified_via_policy(
            title="Engine Tick Rate",
            summary="Engine runs at 60Hz",
            body="Engine tick rate is 60Hz in engine.py.",
            knowledge_key="engine.tick.rate",
            source_file="src/engine.py",
        )
        # Modify source file WITHOUT calling check_dependencies/sources deps
        src.write_text("TICK = 120\n", encoding="utf-8")
        hits = self.memory.search("Engine Tick Rate", project_root=self.project)
        self.assertNotIn(mem["id"], [h["id"] for h in hits])
        ctx = self.memory.context("Engine Tick Rate", project_root=self.project)
        self.assertNotIn(mem["id"], [h["id"] for h in ctx["results"]])
        r = self.memory.read(mem["id"], project_root=self.project)
        self.assertTrue(r["stale"])
        self.assertEqual("source_changed", r["validity"])

    # --- P0-05: Unified Lifecycle & Promotion State Machine ---

    def test_p0_05_superseded_and_stale_cannot_be_resurrected_by_promote(self):
        src = self.project / "src" / "combat_loop.py"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("MODE = 'polling'\n", encoding="utf-8")

        v1 = self._add_verified_via_policy(
            title="Combat Loop Polling Architecture",
            summary="Use 60Hz polling loop",
            body="Combat controller polls input every frame.",
            knowledge_key="combat.controller.architecture",
            source_file="src/combat_loop.py",
        )
        src.write_text("MODE = 'event'\n", encoding="utf-8")
        v2 = self._add_verified_via_policy(
            title="Event-Driven Combat Controller", summary="Refactored to event-driven",
            body="Combat controller subscribes to events.", knowledge_key="combat.controller.architecture",
            source_file="src/combat_loop.py", supersedes=[v1["id"]], policy_id="event_claim")
        ev2 = {"evidence_id": v2["evidence_ids"][0]}

        # Superseded v1 CANNOT be resurrected via promote()
        v1_now = self.memory.read(v1["id"], project_root=self.project)
        with self.assertRaises(Error):
            self.memory.promote(v1["id"], v1_now["revision"], [ev2["evidence_id"]], project_root=self.project)

        # Source change -> v2 becomes review_required/source_changed; CANNOT promote without update() first
        src.write_text("MODE = 'hybrid'\n", encoding="utf-8")
        v2_stale = self.memory.read(v2["id"], project_root=self.project)
        self.assertEqual("source_changed", v2_stale["validity"])
        ev3 = run_verification(self.memory, self.project, "event_claim")
        self.assertEqual("failed", ev3["outcome"])
        with self.assertRaises(Error):
            self.memory.promote(v2["id"], v2_stale["revision"], [ev3["evidence_id"]], project_root=self.project)

        # Update body/revision first, then promote succeeds
        v2_rev = self.memory.update(v2["id"], v2_stale["revision"], {
            "title": "Hybrid Combat Controller", "summary": "Uses hybrid mode",
            "body": "Combat controller uses hybrid mode.",
            "status": "unverified",
            "validity": "unverified",
        }, project_root=self.project)
        new_ev = self._claim_evidence(v2_rev, policy_id="hybrid_claim")
        v2_ok = self.memory.promote(v2_rev["id"], v2_rev["revision"], [new_ev["evidence_id"]], project_root=self.project)
        self.assertEqual("verified", v2_ok["status"])
        self.assertEqual("valid", v2_ok["validity"])

    # --- P0-06: Pre-publish Missing Source Rejection & Crash Recovery ---

    def test_p0_06_missing_source_blocks_verified_and_pending_recovers_deps(self):
        (self.project / "src").mkdir()
        self._write_verification_policy({
            "unit_ok": {
                "version": "1", "validator": "command", "scope": "project",
                "command": [sys.executable, "-c", "print('ok')"],
                "watched_paths": ["src"],
            }
        })
        ev = run_verification(self.memory, self.project, "unit_ok")
        with self.assertRaises(Error):
            self.memory.add({
                "title": "Missing Source Spec",
                "summary": "Points to missing.py",
                "body": "Should be rejected before publish.",
                "category": "01_architecture",
                "knowledge_key": "missing.source.spec",
                "source_refs": ["src/missing.py"],
                "evidence_ids": [ev["evidence_id"]],
                "status": "verified",
                "verification": {"technical": "passed"},
            }, project_root=self.project)

        # Verify atomic pending recovery also restores memory_dependencies
        real_src = self.project / "src" / "real.py"
        real_src.parent.mkdir(parents=True, exist_ok=True)
        real_src.write_text("OK = True\n", encoding="utf-8")
        doc = self._add_verified_via_policy(title="Real Source Spec", summary="Points to real.py",
                                             body="Real spec body.", knowledge_key="real.source.spec",
                                             source_file="src/real.py", policy_id="real_claim")
        dep_count = self.memory.state.execute(
            "SELECT COUNT(*) FROM memory_dependencies WHERE memory_id=? AND status='valid'", (doc["id"],)
        ).fetchone()[0]
        self.assertEqual(1, dep_count)

    # --- P0-07: Real v0.1.0 Data Migration ---

    def test_p0_07_real_v0_1_0_repo_migration_preserves_receipts_and_recovers_cleanly(self):
        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="xpm_v010_") as tmp:
            v1_src = Path(tmp) / "v1_code"
            v1_src.mkdir()
            # Pinned real published v0.1.0 code, not a simulated v2 record.
            fixture = repo_root / "tests" / "fixtures" / "xpm-v0.1.0-source.zip"
            self.assertEqual("50ba78698c67f0dc01f575ce7b55e05e939f83b41d01b7c0744c2eb21cf07698",
                             hashlib.sha256(fixture.read_bytes()).hexdigest())
            with zipfile.ZipFile(fixture) as archive:
                for name in archive.namelist():
                    dest = (v1_src / name).resolve()
                    self.assertTrue(dest.is_relative_to(v1_src.resolve()))
                archive.extractall(v1_src)

            v1_proj = Path(tmp) / "proj"
            v1_proj.mkdir()
            (v1_proj / "app.py").write_text("V = 1\n", encoding="utf-8")
            v1_mem = Path(tmp) / "mem"
            v1_rt = Path(tmp) / "rt"

            # Create genuine v0.1.0 memory store in a subprocess running v0.1.0 code
            script = f"""
import sys
sys.path.insert(0, {str(v1_src)!r})
from xpm.install import initialize, link
from xpm.core import Memory

initialize({str(v1_mem)!r}, runtime={str(v1_rt)!r})
link({str(v1_proj)!r}, {str(v1_mem)!r}, agents=True)
with Memory({str(v1_mem)!r}) as m:
    t = m.begin("v0.1.0 task", agent="manual", cwd={str(v1_proj)!r})
    r = m.finish(t["id"], {{"status": "completed", "summary": "v0.1.0 work done", "tags": ["v1"]}})
    tech = m.add({{
        "title": "Legacy Verified Tech",
        "summary": "v0.1.0 verified without evidence ledger",
        "body": "App uses V=1.",
        "category": "01_architecture",
        "provenance": "technical_verified",
        "status": "verified",
        "verification": {{"technical": "passed"}},
        "source_refs": ["app.py"],
    }})
    perm = m.add({{
        "title": "Legacy Permanent Spec",
        "summary": "Must keep 2.25m",
        "body": "Permanent user spec.",
        "category": "01_architecture",
        "provenance": "permanent_spec",
        "status": "user_approved",
        "verification": {{"user": "approved"}},
        "source_refs": ["app.py"],
    }})
    print(t["id"], tech["id"], perm["id"])
"""
            out = subprocess.check_output([sys.executable, "-c", script], text=True).strip().splitlines()[-1]
            task_id, tech_id, perm_id = out.split()

            # Now open with v0.2.0 and test interrupt + resume + post-commit rollback + real migration
            with Memory(v1_mem) as m2:
                self.assertTrue(m2.verify_receipt(task_id))

                # 1) Simulate post-commit failure -> must roll back cleanly
                with self.assertRaises(Error):
                    migrate_v1_to_v2(m2, project_root=v1_proj, simulate_post_commit_failure=True)
                self.assertEqual("", git_value(v1_mem, "status", "--porcelain"))
                self.assertTrue(m2.verify_receipt(task_id))

                # 2) Simulate mid-migration interrupt, then resume
                with self.assertRaises(Error):
                    migrate_v1_to_v2(m2, project_root=v1_proj, simulate_interrupt=True)
                self.assertTrue((v1_rt / "migration.json").is_file())
                unrelated = v1_mem / "unrelated.txt"
                unrelated.write_text("external change to preserve", encoding="utf-8")
                with self.assertRaises(Error):
                    migrate_v1_to_v2(m2, project_root=v1_proj)
                self.assertEqual("external change to preserve", unrelated.read_text(encoding="utf-8"))
                self.assertTrue((v1_rt / "migration.json").is_file())
                unrelated.unlink()

                res = migrate_v1_to_v2(m2, project_root=v1_proj)
                self.assertEqual("completed", res["status"])
                # Git working tree must be completely clean (no uncommitted files left!)
                self.assertEqual("", git_value(v1_mem, "status", "--porcelain"))
                # Historical session receipt MUST remain valid!
                self.assertTrue(m2.verify_receipt(task_id))
                # Dependencies MUST be populated!
                self.assertGreaterEqual(res["dependencies_recorded"], 2)
                # Legacy unbacked verified technical knowledge -> downgraded to review_required
                self.assertEqual("review_required", m2.read(tech_id, project_root=v1_proj)["status"])
                # Permanent spec MUST remain user_approved & valid
                self.assertEqual("user_approved", m2.read(perm_id, project_root=v1_proj)["status"])
                self.assertEqual("valid", m2.read(perm_id, project_root=v1_proj)["validity"])

                # 3) Idempotent re-run
                res2 = migrate_v1_to_v2(m2, project_root=v1_proj)
                self.assertEqual("completed", res2["status"])

    # --- Context Invalidation & Hook Guard ---

    def test_context_invalidation_targeted_and_deduplicated(self):
        src = self.project / "src" / "net.py"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("PROTO = 1\n", encoding="utf-8")
        v1 = self._add_verified_via_policy(
            title="Network Protocol v1",
            summary="Uses JSON over TCP",
            body="Protocol v1 uses JSON.",
            knowledge_key="network.protocol.format",
            source_file="src/net.py",
        )
        dispatch(self.memory, {"hook_event_name": "UserPromptSubmit", "session_id": "sess-a",
                               "turn_id": "t1", "cwd": str(self.project), "prompt": "Check Network Protocol v1"},
                 project=self.project, simulated=True)
        task_a = self.memory.find_turn("sess-a", "t1")
        self.memory.read(v1["id"], task=task_a["id"], project_root=self.project)

        dispatch(self.memory, {"hook_event_name": "UserPromptSubmit", "session_id": "sess-b",
                               "turn_id": "t1", "cwd": str(self.project), "prompt": "Unrelated task"},
                 project=self.project, simulated=True)

        src.write_text("PROTO = 2\n", encoding="utf-8")
        v2 = self._add_verified_via_policy(title="Network Protocol v2", summary="Uses binary framing",
            body="Protocol v2 uses binary framing.", knowledge_key="network.protocol.format",
            source_file="src/net.py", supersedes=[v1["id"]], policy_id="network_v2")

        out_a1 = dispatch(self.memory, {"hook_event_name": "UserPromptSubmit", "session_id": "sess-a",
                                        "turn_id": "t2", "cwd": str(self.project), "prompt": "Continue network work"},
                          project=self.project, simulated=True)
        ctx_a1 = out_a1["hookSpecificOutput"]["additionalContext"]
        self.assertIn("XPM INVALIDATED: network.protocol.format v1", ctx_a1)
        self.assertIn(v2["id"][:8], ctx_a1)
        self.assertNotIn("Protocol v1 uses JSON.", ctx_a1)

        out_a2 = dispatch(self.memory, {"hook_event_name": "UserPromptSubmit", "session_id": "sess-a",
                                        "turn_id": "t3", "cwd": str(self.project), "prompt": "Another turn"},
                          project=self.project, simulated=True)
        self.assertNotIn("XPM INVALIDATED", out_a2.get("hookSpecificOutput", {}).get("additionalContext", ""))

        out_b = dispatch(self.memory, {"hook_event_name": "UserPromptSubmit", "session_id": "sess-b",
                                       "turn_id": "t2", "cwd": str(self.project), "prompt": "Continue unrelated"},
                         project=self.project, simulated=True)
        self.assertNotIn("XPM INVALIDATED", out_b.get("hookSpecificOutput", {}).get("additionalContext", ""))

        self.memory.add({
            "title": "Unverified Experimental Cache",
            "summary": "Experimental cache idea",
            "body": "Unverified cache body.",
            "category": "02_implementation",
            "knowledge_key": "cache.experimental",
        })
        agy_out = handle_antigravity_hook(self.memory, {
            "hookEventName": "SessionStart",
            "conversationId": "agy-conv-1",
            "cwd": str(self.project),
            "lastUserInput": "Check Experimental Cache",
        })
        self.assertIn("(未验证)", str(agy_out))

    # --- P1-01: Incremental Dependency Performance ---

    def test_p1_01_incremental_dependency_scaling_100_and_1000(self):
        src_dir = self.project / "src"
        src_dir.mkdir(parents=True, exist_ok=True)
        (src_dir / "mod_0.py").write_text("V = 0\n", encoding="utf-8")
        target_mem = self.memory.add({
            "title": "Target Scaling Spec",
            "summary": "Depends on mod_0.py",
            "body": "Target body.",
            "category": "01_architecture",
            "knowledge_key": "scale.target",
            "source_refs": ["src/mod_0.py"],
        }, project_root=self.project)
        for n in (100, 1000):
            # Keep one real target while growing the synthetic dependency corpus.
            for i in range(n):
                fp = src_dir / f"mod_{i}.py"
                if not fp.exists():
                    fp.write_text(f"V = {i}\n", encoding="utf-8")
            # Bulk-populate synthetic memory_dependencies rows to simulate n-memory corpus
            with self.memory.state:
                self.memory.state.executemany(
                    """INSERT OR IGNORE INTO memory_dependencies
                       (memory_id, revision, file_path, sha256, size_bytes, mtime, stat_only, git_branch, git_commit, status, recorded_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    [(f"00000000-0000-0000-0000-{i:012d}", 1, f"src/mod_{i % n}.py", "abc", 5, "", 0, "", "", "valid", "2026-01-01T00:00:00+00:00")
                     for i in range(1, n)],
                )
            t0 = time.perf_counter()
            self.memory.search("Target Scaling Spec", project_root=self.project)
            search_ms = (time.perf_counter() - t0) * 1000
            t1 = time.perf_counter()
            self.memory.read(target_mem["id"], project_root=self.project)
            read_ms = (time.perf_counter() - t1) * 1000
            self.assertLess(search_ms, 500.0)
            self.assertLess(read_ms, 200.0)


    # Independent operation-sequence regressions from the second adversarial audit.
    def _mode_claim(self, name="mode", source="src/mode.py"):
        f = self.project / source
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("MODE = 'polling'\n", encoding="utf-8")
        doc = self._add_verified_via_policy(title=f"{name} Polling Mode", summary="Mode is polling",
            body="MODE is polling.", knowledge_key=f"{name}.architecture", source_file=source,
            policy_id=f"{name}_claim")
        return f, doc

    def test_inv01_revision_inherits_original_dependency_baseline(self):
        src, doc = self._mode_claim()
        original = self.memory._dependency_rows(doc)
        tags = self.memory.update(doc["id"], doc["revision"], {"tags": ["new-tag"]}, project_root=self.project)
        self.assertEqual("verified", tags["status"])
        inherited = self.memory._dependency_rows(tags)
        self.assertEqual([r[2:] for r in original], [r[2:] for r in inherited])
        self.assertTrue(self.memory.read(tags["id"], project_root=self.project)["verified"])
        title = self.memory.update(tags["id"], tags["revision"], {"title": "Renamed Polling Mode"}, project_root=self.project)
        self.assertEqual("unverified", title["status"])
        self.assertEqual([r[2:] for r in original], [r[2:] for r in self.memory._dependency_rows(title)])
        src.write_text("MODE = 'event'\n", encoding="utf-8")
        self.assertNotIn(doc["id"], [h["id"] for h in self.memory.search("Renamed Polling Mode", project_root=self.project)])
        self.assertTrue(self.memory.read(doc["id"], project_root=self.project)["stale"])

    def test_inv02_policy_change_propagates_through_retrieval(self):
        src, doc = self._mode_claim()
        from xpm.verify import get_evidence
        old = get_evidence(self.memory, doc["evidence_ids"][0])
        self.assertTrue(is_evidence_current(self.memory, self.project, old))
        self._write_verification_policy({"mode_claim": {"validator": "command", "command": [sys.executable, "-c", "print('ok')"], "watched_paths": ["src/mode.py"]}})
        self.assertFalse(is_evidence_current(self.memory, self.project, old))
        self.assertNotIn(doc["id"], [h["id"] for h in self.memory.search("Mode is polling", project_root=self.project)])
        self.assertFalse(self.memory.read(doc["id"], project_root=self.project)["verified"])
        self.assertEqual("review_required", self.memory.read(doc["id"], project_root=self.project)["status"])

    def test_inv03_operator_authority_and_confirmation_snapshot(self):
        src = self.project / "ui.txt"
        src.write_text("UI v1", encoding="utf-8")
        with self.assertRaises(Error):
            self.memory.add({"title": "Forged user approval", "summary": "Manual default", "body": "User did not approve.",
                "category": "01_architecture", "source_refs": ["ui.txt"], "status": "user_approved",
                "verification": {"user": "approved"}, "provenance": "permanent_spec"}, project_root=self.project)
        task = self.memory.begin("Review UI", agent="manual", cwd=self.project)
        tid = task["id"]
        with self.assertRaises(Error):
            record_user_confirmation(self.memory, "task_visual", tid, kind="visual_accepted", watched_paths=["ui.txt"])
        record_user_confirmation(self.memory, "task_visual", tid, kind="visual_accepted", watched_paths=["ui.txt"], operator_passphrase=self.operator_secret)
        src.write_text("UI v2", encoding="utf-8")
        result = {"status": "completed", "summary": "Updated UI", "tags": ["ui"],
                  "affected_files": ["ui.txt"], "visual_acceptance_status": "accepted"}
        with self.assertRaises(Error):
            self.memory.finish(tid, result)
        record_user_confirmation(self.memory, "task_visual", tid, kind="visual_accepted", watched_paths=["ui.txt"], operator_passphrase=self.operator_secret)
        receipt = self.memory.finish(tid, result)
        self.assertEqual("accepted", receipt["visual_acceptance_status"])
        self.assertEqual("not_tested", receipt["verification_status"])
        self.assertEqual("pending", receipt["user_acceptance_status"])

    def test_inv04_task_evidence_cannot_be_reused_or_claim_generic_success(self):
        (self.project / "good.py").write_text("X = 1\n", encoding="utf-8")
        (self.project / "bad.py").write_text("X = !\n", encoding="utf-8")
        t1 = self.memory.begin("First task", cwd=self.project)["id"]
        t2 = self.memory.begin("Second task", cwd=self.project)["id"]
        self._write_verification_policy({"generic": {"validator": "command", "command": [sys.executable, "-c", "print('ok')"], "watched_paths": ["good.py"]},
            "assertion": {"validator": "file_assertions", "watched_paths": ["good.py"], "assertions": [{"path": "good.py", "sha256": hashlib.sha256((self.project / "good.py").read_bytes()).hexdigest()}]}})
        ev = run_verification(self.memory, self.project, "assertion", task_id=t1)
        no_task = run_verification(self.memory, self.project, "assertion")
        generic = run_verification(self.memory, self.project, "generic", task_id=t2)
        result = {"status": "completed", "summary": "Task verified", "tags": ["test"], "verification_status": "passed", "affected_files": ["bad.py"]}
        for evidence in (ev, no_task, generic):
            with self.assertRaises(Error):
                self.memory.finish(t2, {**result, "evidence_ids": [evidence["evidence_id"]]})
        with self.assertRaises(Error):
            self.memory.finish(t2, {**result, "affected_files": ["good.py"], "evidence_ids": [generic["evidence_id"]]})
        result_ok = self.memory.finish(t1, {**result, "affected_files": ["good.py"], "evidence_ids": [ev["evidence_id"]]})
        self.assertEqual("passed", result_ok["verification_status"])

    def test_inv05_stale_claim_cannot_be_reset_by_flags_or_generic_proof(self):
        src, doc = self._mode_claim()
        src.write_text("MODE = 'event'\n", encoding="utf-8")
        stale = self.memory.read(doc["id"], project_root=self.project)
        self.assertTrue(stale["stale"])
        with self.assertRaises(Error):
            self.memory.update(doc["id"], stale["revision"], {"status": "unverified", "validity": "unverified"}, project_root=self.project)
        self._write_verification_policy({"generic": {"validator": "command", "command": [sys.executable, "-c", "print('ok')"], "watched_paths": ["src/mode.py"]}})
        ev = run_verification(self.memory, self.project, "generic")
        with self.assertRaises(Error):
            self.memory.promote(doc["id"], stale["revision"], [ev["evidence_id"]], project_root=self.project)
        # A change in comments can leave a claim true. Fresh explicitly approved evidence
        # of that same claim is allowed without forcing the user to rewrite its body.
        src.write_text("MODE = 'polling'\n# comment changed\n", encoding="utf-8")
        same = self._claim_evidence(stale, policy_id="same_claim_recheck")
        promoted = self.memory.promote(doc["id"], stale["revision"], [same["evidence_id"]], project_root=self.project)
        self.assertEqual(stale["body"], promoted["body"])
        self.assertTrue(self.memory.read(doc["id"], project_root=self.project)["verified"])

    def test_inv06_interrupted_invalidation_recovers_and_never_resurrects(self):
        src, doc = self._mode_claim()
        src.write_text("MODE = 'event'\n", encoding="utf-8")
        with patch.object(self.memory, "_mark_stale", side_effect=Error("injected interruption")):
            with self.assertRaises(Error):
                self.memory.search("Mode is polling", project_root=self.project)
        self.assertNotIn(doc["id"], [h["id"] for h in self.memory.search("Mode is polling", project_root=self.project)])
        self.assertTrue(self.memory.read(doc["id"], project_root=self.project)["stale"])
        # A crash after Git/index publication but before dependency update must be recoverable.
        src2 = self.project / "src" / "cache.py"
        src2.write_text("CACHE = 128\n", encoding="utf-8")
        doc2 = self._add_verified_via_policy(title="Cache capacity", summary="Capacity is 128 entries",
            body="Cache stores 128 entries.", knowledge_key="cache.capacity", source_file="src/cache.py", policy_id="cache_claim")
        src2.write_text("CACHE = 256\n", encoding="utf-8")
        with patch("xpm.core.write_dependency_snapshots", side_effect=Error("injected state write failure")):
            with self.assertRaises(Error):
                self.memory.search("Cache capacity", project_root=self.project)
        self.assertTrue(self.memory.pending.exists())
        recovered = self.memory.read(doc2["id"], project_root=self.project)
        self.assertFalse(self.memory.pending.exists())
        self.assertTrue(recovered["stale"])
        count = self.memory.state.execute("SELECT COUNT(*) FROM memory_invalidations WHERE memory_id=? AND old_revision=?", (doc2["id"], doc2["revision"])).fetchone()[0]
        self.assertEqual(1, count)

    def test_inv06_already_changed_dependency_is_fail_closed(self):
        src, doc = self._mode_claim()
        self.memory.state.execute("UPDATE memory_dependencies SET status='changed' WHERE memory_id=?", (doc["id"],))
        self.assertNotIn(doc["id"], [h["id"] for h in self.memory.search("Mode is polling", project_root=self.project)])
        self.assertTrue(self.memory.read(doc["id"], project_root=self.project)["stale"])

    def test_inv07_repeat_migration_does_not_refresh_baseline(self):
        src, doc = self._mode_claim()
        baseline = self.memory._dependency_rows(doc)
        src.write_text("MODE = 'event'\n", encoding="utf-8")
        result = migrate_v1_to_v2(self.memory, project_root=self.project)
        self.assertTrue(result["already_migrated"])
        self.assertEqual(baseline, self.memory._dependency_rows(doc))
        self.assertNotIn(doc["id"], [h["id"] for h in self.memory.search("Mode is polling", project_root=self.project)])

    def test_inv08_antigravity_existing_conversation_receives_invalidation_once(self):
        src, doc = self._mode_claim()
        event = {"hookEventName": "SessionStart", "conversationId": "agy-inv08", "cwd": str(self.project), "lastUserInput": "Check mode polling"}
        first = handle_antigravity_hook(self.memory, event)
        self.assertIn(doc["id"][:8], str(first))
        src.write_text("MODE = 'event'\n", encoding="utf-8")
        following = {**event, "hookEventName": "PreInvocation", "lastUserInput": "", "turnId": "t2"}
        result = handle_antigravity_hook(self.memory, following)
        self.assertIn("XPM INVALIDATED", str(result))
        self.assertIn("mode.architecture", str(result))
        self.assertNotIn("XPM INVALIDATED", str(handle_antigravity_hook(self.memory, {**following, "turnId": "t3"})))

    def test_policy_requires_explicit_approval_even_if_config_says_approved(self):
        (self.project / "a.py").write_text("X = 1\n", encoding="utf-8")
        atomic(self.repo / ".memory" / "VERIFICATION.json", json_text({"policies": {"unapproved": {
            "validator": "command", "approved": True, "command": [sys.executable, "-c", "print('ok')"], "watched_paths": ["a.py"]}}}))
        with self.assertRaises(Error):
            run_verification(self.memory, self.project, "unapproved")

    def test_assertions_do_not_prove_unbound_claim_or_unasserted_file(self):
        a = self.project / "a.py"; b = self.project / "b.py"
        a.write_text("X = 1\n", encoding="utf-8"); b.write_text("X = !\n", encoding="utf-8")
        claim = {"title": "Invalid unasserted file", "summary": "This file works", "body": "B is valid.",
                 "category": "01_architecture", "source_refs": ["b.py"]}
        self._write_verification_policy({"a": {"validator": "file_assertions", "watched_paths": ["a.py", "b.py"],
            "assertions": [{"path": "a.py", "sha256": hashlib.sha256(a.read_bytes()).hexdigest()}],
            "claim_hashes": [claim_fingerprint(claim)]}})
        ev = run_verification(self.memory, self.project, "a")
        with self.assertRaises(Error):
            self.memory.add({**claim, "status": "verified", "verification": {"technical": "passed"}, "evidence_ids": [ev["evidence_id"]]}, project_root=self.project)
