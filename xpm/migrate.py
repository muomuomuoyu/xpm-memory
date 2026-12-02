"""Recoverable v1 migration. Only planned files can be changed or rolled back."""
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

from .registry import sync_memory_dependencies
from .verify import claim_fingerprint
from .storage import (Error, FORMAL, V1_PROVENANCE_ALIASES, atomic, default_validity, deserialize, file_hash, git, git_value,
                      json_text, now, process_lock, serialize, uid, validate_record)

MESSAGE = "memory(migrate): Upgrade schema v1 to v2"


def _backup_sqlite(src_conn, dst_path):
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_conn = sqlite3.connect(dst_path)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()


def _backup(memory, backup_dir):
    backup_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(memory.root / ".memory", backup_dir / "memory", dirs_exist_ok=True)
    _backup_sqlite(memory.state, backup_dir / "state.sqlite3")
    return git_value(memory.root, "rev-parse", "HEAD")


def _make_plan(memory):
    changes = {}
    downgraded = {}
    for path in sorted(memory.index.paths()):
        original = path.read_text(encoding="utf-8")
        rec = deserialize(original)
        if rec.get("type") not in FORMAL:
            # Session receipts and historical checkpoint/handoff bytes are immutable.
            continue
        provenance = rec.get("provenance")
        if rec.get("schema_version") == 1 and isinstance(provenance, str) and provenance in V1_PROVENANCE_ALIASES:
            rec["provenance"] = V1_PROVENANCE_ALIASES[provenance]
        rec["schema_version"] = 2
        rec.setdefault("knowledge_key", "")
        rec.setdefault("identity_state", "identified" if rec["knowledge_key"] else "pending_identification")
        rec.setdefault("evidence_ids", [])
        rec.setdefault("applicable_to", [])
        if (rec["status"] == "verified" or (rec["status"] == "user_approved" and rec.get("provenance") != "permanent_spec")):
            # Old trust is not modern evidence. The original state remains in Git history.
            rec["status"] = rec["validity"] = "review_required"
            rec["verification"]["technical"] = "unchecked"
            downgraded.setdefault(rec["category"], []).append(rec)
        else:
            rec["validity"] = rec.get("validity") or default_validity(rec["type"], rec["status"])
        validate_record(rec, memory.categories)
        after = serialize(rec)
        if after != original:
            changes[path.relative_to(memory.root).as_posix()] = {"before": file_hash(original), "after": after}
    for category, records in downgraded.items():
        relative = f".memory/book/{category}.md"
        original = memory._managed(relative).read_text(encoding="utf-8")
        after = memory._page(category, records)
        if after != original:
            changes[relative] = {"before": file_hash(original), "after": after}
    cfg_path = memory.root / ".memory" / "CONFIG.json"
    original = cfg_path.read_text(encoding="utf-8")
    cfg = json.loads(original)
    cfg["schema_version"] = 2
    after = json_text(cfg) + "\n"
    if after != original:
        changes[".memory/CONFIG.json"] = {"before": file_hash(original), "after": after}
    return changes


def _legacy_book_repairs(memory):
    """Repair only a1-generated pages still identical to the original migration commit."""
    migration = git_value(memory.root, "log", "-1", "--format=%H", "--fixed-strings",
                          "--grep=" + MESSAGE, "--", ".memory/CONFIG.json")
    if not migration or git_value(memory.root, "log", "-1", "--format=%s", migration) != MESSAGE:
        return {}
    # Repaired/new migrations have no pages left with a legacy trust discrepancy.
    changes = {}
    for category in memory.categories:
        relative = f".memory/book/{category}.md"
        page = memory._managed(relative)
        if not page.is_file():
            continue
        original = page.read_text(encoding="utf-8")
        if " · verified · " not in original and " · user_approved · " not in original:
            continue
        expected = memory._page(category, [])
        if expected == original:
            continue
        baseline = git(memory.root, "show", f"{migration}:{relative}", check=False)
        if baseline.returncode or baseline.stdout != original:
            continue
        # A book can include user-maintained content. Only accept generated rows
        # whose lone discrepancy is the old trust label for the same record.
        before, after = original.splitlines(keepends=True), expected.splitlines(keepends=True)
        if len(before) != len(after):
            continue
        if all(a == b or (a.startswith("- [") and
                          any(a.replace(" · " + status + " · ", " · review_required · ", 1) == b
                              for status in ("verified", "user_approved"))) for a, b in zip(before, after)):
            changes[relative] = {"before": file_hash(original), "after": expected}
    return changes


def _dirty_paths(memory):
    # NUL-delimited names avoid quoting/whitespace ambiguity. Treat renames as delete+add.
    raw = git(memory.root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames").stdout
    return {entry[3:] for entry in raw.split("\0") if entry}


def _validate_resume(memory, journal):
    """Reject foreign edits rather than staging/cleaning them on resume or rollback."""
    head = memory._git_guard()
    plan = journal["plan"]
    foreign = _dirty_paths(memory) - set(plan)
    if foreign:
        raise Error("Migration paused: unrelated worktree changes: " + ", ".join(sorted(foreign)))
    for path, spec in plan.items():
        target = memory.root / path
        if not target.is_file() or target.is_symlink():
            raise Error("Migration paused: planned file missing or replaced: " + path)
        actual = file_hash(target.read_text(encoding="utf-8"))
        if actual not in {spec["before"], file_hash(spec["after"])}:
            raise Error("Migration paused: external edit to planned file: " + path)
        staged = git(memory.root, "show", f":{path}", check=False, binary=True)
        if staged.returncode or file_hash(staged.stdout.decode("utf-8")) not in {spec["before"], file_hash(spec["after"])}:
            raise Error("Migration paused: unexpected staged change: " + path)
    if head == journal["backup_head"]:
        return False
    # A crash can happen after the Git commit but before the journal update.
    if (git_value(memory.root, "rev-parse", "HEAD^") != journal["backup_head"]
            or git_value(memory.root, "log", "-1", "--format=%s") != MESSAGE
            or set(git_value(memory.root, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()) != set(plan)):
        raise Error("Migration paused: Git HEAD changed outside the migration")
    for path, spec in plan.items():
        committed = git(memory.root, "show", f"{head}:{path}", check=False, binary=True)
        if committed.returncode or committed.stdout != spec["after"].encode("utf-8"):
            raise Error("Migration commit does not match the durable plan")
    if _dirty_paths(memory):
        raise Error("Migration paused: edits after the migration commit")
    return True


def _backup_bytes(backup, relative, spec):
    """Verify the original worktree snapshot, not Git's checkout representation."""
    path = backup / "memory" / Path(relative).relative_to(".memory")
    if not path.is_file() or path.is_symlink():
        raise Error("Migration backup file missing or replaced: " + relative)
    data = path.read_bytes()
    # Format-2 journals written before this fix have only the normalized text hash.
    text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    if file_hash(text) != spec["before"]:
        raise Error("Migration backup does not match the durable plan: " + relative)
    digest = hashlib.sha256(data).hexdigest()
    if "before_bytes" in spec and digest != spec["before_bytes"]:
        raise Error("Migration backup bytes do not match the durable plan: " + relative)
    return data


def _rollback(memory, journal):
    # Validate immediately before reset. Never run git clean or reset an unrelated HEAD.
    _validate_resume(memory, journal)
    backup = Path(journal["backup_dir"])
    if not (backup / "state.sqlite3").is_file():
        raise Error("Migration backup missing; manual recovery required")
    originals = {path: _backup_bytes(backup, path, spec)
                 for path, spec in journal["plan"].items()}
    # A hard reset can rewrite LF as CRLF on Windows (core.autocrlf=true),
    # even when the worktree originally contained LF. Reset the index and HEAD
    # without checking out files, then atomically restore only planned bytes.
    git(memory.root, "reset", "--mixed", journal["backup_head"])
    for path, data in originals.items():
        atomic(memory.root / path, data)
    if _dirty_paths(memory):
        raise Error("Migration rollback did not restore a clean memory worktree")
    src = sqlite3.connect(backup / "state.sqlite3")
    try:
        src.backup(memory.state)
    finally:
        src.close()
    memory.config = json.loads((memory.root / ".memory" / "CONFIG.json").read_text(encoding="utf-8"))
    memory.index.rebuild()


def migrate_v1_to_v2(memory, *, project_root=None, simulate_interrupt=False, simulate_post_commit_failure=False):
    result = _migrate_once(memory, project_root=project_root, simulate_interrupt=simulate_interrupt,
                           simulate_post_commit_failure=simulate_post_commit_failure)
    if result.pop("resumed_legacy_plan", False):
        # Finish the old immutable journal first. A separate recoverable commit
        # can then correct the pages omitted by the old writer.
        repaired = _migrate_once(memory, project_root=project_root)
        result["migrated_files"] += repaired["migrated_files"]
    return result


def _migrate_once(memory, *, project_root=None, simulate_interrupt=False, simulate_post_commit_failure=False):
    journal_path = memory.runtime / "migration.json"
    with process_lock(memory.protection):
        memory._open_index_locked()
        if memory.pending.exists():
            memory._recover()
        cfg = json.loads((memory.root / ".memory" / "CONFIG.json").read_text(encoding="utf-8"))
        page_repairs = None
        if not journal_path.is_file() and cfg.get("schema_version", 1) >= 2:
            memory.config = cfg
            page_repairs = _legacy_book_repairs(memory) if cfg["schema_version"] == 2 else {}
            if not page_repairs:
                return {"status": "completed", "already_migrated": True, "migrated_files": 0,
                        "dependencies_recorded": memory.state.execute("SELECT COUNT(*) FROM memory_dependencies").fetchone()[0]}
        resuming = journal_path.is_file()
        if resuming:
            journal = json.loads(journal_path.read_text(encoding="utf-8"))
            if journal.get("format") != 2 or not isinstance(journal.get("plan"), dict):
                raise Error("Unsupported interrupted migration journal; preserve the backup and recover with the original version")
        else:
            if _dirty_paths(memory):
                raise Error("Migration requires a clean memory worktree; preserve and resolve external changes first")
            if any(row["memory_status"] != "saved" for row in memory.active()):
                raise Error("Pause/archive all active tasks before migration")
            plan = page_repairs if page_repairs is not None else _make_plan(memory)
            backup = memory.runtime / "backups" / ("v1-" + uid())
            head = _backup(memory, backup)
            for path, spec in plan.items():
                spec["before_bytes"] = hashlib.sha256(_backup_bytes(backup, path, spec)).hexdigest()
            journal = {"format": 2, "from_version": cfg.get("schema_version", 1), "to_version": 2,
                       "backup_dir": str(backup), "backup_head": head, "plan": plan,
                       "started_at": now(), "status": "in_progress"}
            atomic(journal_path, json_text(journal))
        # Foreign edits on resume are never automatically rolled back.
        committed = _validate_resume(memory, journal)
        try:
            if not committed:
                for path, spec in journal["plan"].items():
                    atomic(memory.root / path, spec["after"])
                    if simulate_interrupt:
                        raise Error("模拟迁移中断")
                paths = list(journal["plan"])
                if paths:
                    git(memory.root, "add", "--", *paths)
                    if git_value(memory.root, "diff", "--cached", "--name-only"):
                        git(memory.root, "-c", "user.name=XPM Project Memory", "-c", "user.email=xpm@localhost",
                            "commit", "--only", "-m", MESSAGE, "--", *paths)
            if simulate_post_commit_failure:
                raise Error("模拟提交后失败")
            memory.config = json.loads((memory.root / ".memory" / "CONFIG.json").read_text(encoding="utf-8"))
            # A follow-up repair on an already-v2 workspace touches only generated
            # pages; never initialize or refresh a knowledge dependency baseline.
            if journal["from_version"] >= 2:
                journal_path.unlink()
                return {"status": "completed", "already_migrated": True, "migrated_files": len(journal["plan"]),
                        "dependencies_recorded": memory.state.execute("SELECT COUNT(*) FROM memory_dependencies").fetchone()[0],
                        "backup_dir": journal["backup_dir"]}
            root = memory._resolve_project_root(project_root)
            for path in memory.index.paths():
                rec = deserialize(path.read_text(encoding="utf-8"))
                if rec["type"] not in FORMAL:
                    continue
                if root and not memory._dependency_rows(rec):
                    sync_memory_dependencies(memory, rec, root)
                if rec["status"] == "user_approved" and rec.get("provenance") == "permanent_spec":
                    memory.state.execute("INSERT OR IGNORE INTO event_once VALUES(?,?)",
                                         ("legacy-permanent:" + rec["id"], claim_fingerprint(rec)))
            rebuilt = memory.index.rebuild()
            journal_path.unlink()
            return {"status": "completed", "migrated_files": len(journal["plan"]), "rebuilt_index": rebuilt,
                    "resumed_legacy_plan": resuming and not any(p.startswith(".memory/book/") for p in journal["plan"]),
                    "dependencies_recorded": memory.state.execute("SELECT COUNT(*) FROM memory_dependencies").fetchone()[0],
                    "backup_dir": journal["backup_dir"]}
        except BaseException as exc:
            if not simulate_interrupt:
                try:
                    _rollback(memory, journal)
                except BaseException as rollback_error:
                    raise Error(f"Migration and rollback paused; journal retained: {rollback_error}") from exc
                journal_path.unlink(missing_ok=True)
            raise Error(f"Migration failed: {exc}") from exc
