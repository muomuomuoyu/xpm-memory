"""Lightweight incremental source verification & registry for XPM (avoids full binary library hashing)."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re

from .storage import Error, FORMAL, git_value, json_text, now, transaction, uid

TEXT_DOC_EXTS = {
    ".md", ".txt", ".json", ".py", ".ps1", ".cmd", ".bat", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".csv", ".html", ".htm", ".xml", ".shader", ".hlsl", ".cs",
}
LARGE_BINARY_EXTS = {
    ".blend", ".blend1", ".blend2", ".fbx", ".obj", ".dae", ".glb", ".gltf",
    ".png", ".jpg", ".jpeg", ".tga", ".exr", ".hdr", ".psd", ".tif", ".tiff", ".dds",
    ".mp4", ".mov", ".avi", ".mkv", ".wav", ".mp3", ".ogg",
    ".7z", ".zip", ".rar", ".tar", ".gz", ".unitypackage",
    ".unity", ".prefab", ".asset", ".mat", ".anim", ".controller",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".pdb",
}
EXCLUDED_DIRS = {
    ".git", ".codex", ".venv", "venv", "__pycache__", "node_modules",
    "library", "temp", "obj", "build", "builds", "logs", "usersettings",
    "jobs", "renders", "exports", "backups", "archive", "archives",
    "upstream", "tools",
}
MAX_AUTO_HASH_BYTES = 2 * 1024 * 1024  # 2 MiB limit for automatic SHA-256 hashing
SHA_REF_RE = re.compile(r"^(.*?)\s*·\s*SHA256\s+([0-9a-fA-F]{64})\s*$")


def setup_registry(connection):
    legacy_scope = """
        SELECT 1 FROM pragma_table_info('source_registry') WHERE name = 'course_scope'
        AND NOT EXISTS (SELECT 1 FROM pragma_table_info('source_registry') WHERE name = 'scope')
    """
    if connection.execute(legacy_scope).fetchone():
        with transaction(connection):
            if connection.execute(legacy_scope).fetchone():
                connection.execute("ALTER TABLE source_registry RENAME COLUMN course_scope TO scope")

    connection.executescript("""
        CREATE TABLE IF NOT EXISTS source_registry (
            source_id TEXT PRIMARY KEY,
            scope TEXT NOT NULL DEFAULT 'project',
            file_path TEXT NOT NULL UNIQUE,
            sha256 TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            mtime TEXT NOT NULL DEFAULT '',
            file_version INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL,
            memory_ids TEXT NOT NULL DEFAULT '[]',
            last_processed TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_xpm_source_sha ON source_registry(sha256);
        CREATE INDEX IF NOT EXISTS idx_xpm_source_status ON source_registry(scope, status);
        CREATE TABLE IF NOT EXISTS memory_dependencies (
            memory_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            file_path TEXT NOT NULL,
            sha256 TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            mtime TEXT NOT NULL DEFAULT '',
            stat_only INTEGER NOT NULL DEFAULT 0,
            git_branch TEXT NOT NULL DEFAULT '',
            git_commit TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'valid',
            recorded_at TEXT NOT NULL,
            PRIMARY KEY(memory_id, revision, file_path)
        );
        CREATE INDEX IF NOT EXISTS idx_mem_dep_file ON memory_dependencies(file_path, status);
        CREATE INDEX IF NOT EXISTS idx_mem_dep_mem ON memory_dependencies(memory_id, revision);
    """)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _is_lightweight_doc(path: Path, size_bytes: int) -> bool:
    ext = path.suffix.casefold()
    return ext in TEXT_DOC_EXTS and ext not in LARGE_BINARY_EXTS and size_bytes <= MAX_AUTO_HASH_BYTES


def _format_mtime(st) -> str:
    return datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds")


def extract_referenced_sources(memory, project_root=None):
    """Collect workspace file references and any embedded SHA-256 from formal memories."""
    refs = {}
    for rec in memory.records():
        if rec["type"] not in FORMAL or rec["status"] in {"superseded", "deprecated", "conflicted"}:
            continue
        for raw in rec.get("source_refs", []):
            match = SHA_REF_RE.match(raw.strip())
            rel = (match.group(1) if match else raw).strip()
            sha = match.group(2).casefold() if match else ""
            if not rel or "://" in rel or re.match(r"^[A-Za-z]:[/\\]", rel):
                continue
            if project_root is not None:
                rel_posix, _ = _normalize_workspace_ref(rel, project_root)
                if rel_posix is None:
                    continue
            else:
                path = Path(rel)
                if path.is_absolute() or ".." in path.parts:
                    continue
                rel_posix = path.as_posix()
            entry = refs.setdefault(rel_posix, {"memory_ids": [], "recorded_sha256": "", "categories": set()})
            if rec["id"] not in entry["memory_ids"]:
                entry["memory_ids"].append(rec["id"])
            if sha and not entry["recorded_sha256"]:
                entry["recorded_sha256"] = sha
            entry["categories"].add(rec["category"])
    return refs


def check_referenced_sources(memory, project_root: Path, *, apply=False, target=None, verify_binary=False):
    """Incrementally verify source_refs of formal memories without scanning/hashing large asset trees."""
    project_root = Path(project_root).resolve()
    setup_registry(memory.state)
    refs = extract_referenced_sources(memory, project_root)
    if target:
        norm_target, _ = _normalize_workspace_ref(str(target), project_root)
        if not norm_target:
            raise Error(f"无效的项目源文件: {target}")
        refs = {k: v for k, v in refs.items() if k == norm_target or k.endswith("/" + norm_target)}
        if not refs:
            fp = (project_root / norm_target)
            if not fp.exists():
                raise Error(f"找不到目标源文件: {target}")
            refs = {norm_target: {"memory_ids": [], "recorded_sha256": "", "categories": set()}}

    existing = {
        row["file_path"]: dict(row)
        for row in memory.state.execute("SELECT * FROM source_registry")
    }
    timestamp = now()
    summary = {
        "checked": len(refs),
        "unchanged": 0,
        "updated": 0,
        "new": 0,
        "missing": 0,
        "stat_only_binaries": 0,
        "applied": bool(apply),
        "changed_items": [],
        "missing_items": [],
    }
    ops = []

    for rel_posix in sorted(refs):
        info = refs[rel_posix]
        fp = (project_root / rel_posix)
        prev = existing.get(rel_posix)
        if not fp.exists():
            summary["missing"] += 1
            summary["missing_items"].append(rel_posix)
            if apply:
                if prev:
                    ops.append(("UPDATE source_registry SET status='missing', last_processed=? WHERE file_path=?",
                                (timestamp, rel_posix)))
                else:
                    ops.append((
                        """INSERT INTO source_registry
                           (source_id, scope, file_path, sha256, size_bytes, mtime, file_version, status, memory_ids, last_processed, notes)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                        (uid(), "project", rel_posix, info["recorded_sha256"], 0, "", 1, "missing",
                         json_text(info["memory_ids"]), timestamp, "source_ref_missing"),
                    ))
            continue

        if fp.is_dir():
            summary["unchanged"] += 1
            continue

        st = fp.stat()
        mtime = _format_mtime(st)
        lightweight = _is_lightweight_doc(fp, st.st_size)
        do_hash = lightweight or (verify_binary and bool(target))
        if do_hash:
            sha = file_sha256(fp)
            mode_note = "sha256_verified"
        else:
            summary["stat_only_binaries"] += 1
            sha = prev["sha256"] if prev and prev["sha256"] else info["recorded_sha256"]
            mode_note = "stat_only_large_asset"

        expected_sha = (prev["sha256"] if prev else "") or info["recorded_sha256"]
        changed = False
        if prev:
            if do_hash and expected_sha and expected_sha != sha:
                changed = True
            elif (not do_hash or not expected_sha) and (prev["size_bytes"] != st.st_size or prev["mtime"] != mtime):
                changed = True
        elif do_hash and info["recorded_sha256"] and info["recorded_sha256"] != sha:
            changed = True

        merged_ids = sorted(set((json.loads(prev["memory_ids"]) if prev else []) + info["memory_ids"]))
        if prev is None and not changed:
            summary["new"] += 1
            status = "imported" if merged_ids else "pending"
            if apply:
                ops.append((
                    """INSERT INTO source_registry
                       (source_id, scope, file_path, sha256, size_bytes, mtime, file_version, status, memory_ids, last_processed, notes)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (uid(), "project", rel_posix, sha, st.st_size, mtime, 1, status,
                     json_text(merged_ids), timestamp, mode_note),
                ))
        elif changed:
            summary["updated"] += 1
            new_ver = (prev["file_version"] + 1) if prev else 2
            status = "pending_update" if merged_ids else "pending"
            summary["changed_items"].append({
                "file_path": rel_posix,
                "previous_sha256": expected_sha,
                "current_sha256": sha,
                "size_bytes": st.st_size,
                "mtime": mtime,
                "memory_ids": merged_ids,
            })
            if apply:
                if prev:
                    ops.append((
                        """UPDATE source_registry SET sha256=?, size_bytes=?, mtime=?, file_version=?,
                           status=?, memory_ids=?, last_processed=?, notes=? WHERE file_path=?""",
                        (sha, st.st_size, mtime, new_ver, status, json_text(merged_ids), timestamp, mode_note, rel_posix),
                    ))
                else:
                    ops.append((
                        """INSERT INTO source_registry
                           (source_id, scope, file_path, sha256, size_bytes, mtime, file_version, status, memory_ids, last_processed, notes)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                        (uid(), "project", rel_posix, sha, st.st_size, mtime, new_ver, status,
                         json_text(merged_ids), timestamp, mode_note),
                    ))
        else:
            summary["unchanged"] += 1
            if apply and prev and (prev["status"] == "missing" or
                                   merged_ids != json.loads(prev["memory_ids"]) or (do_hash and not prev["sha256"])):
                status = prev["status"]
                if status == "missing":
                    status = "pending_update" if merged_ids else "pending"
                ops.append((
                    """UPDATE source_registry SET sha256=?, memory_ids=?, last_processed=?, notes=?, status=?,
                       size_bytes=?, mtime=? WHERE file_path=?""",
                    (sha, json_text(merged_ids), timestamp, mode_note, status, st.st_size, mtime, rel_posix),
                ))

    if apply and ops:
        with transaction(memory.state):
            for sql, params in ops:
                memory.state.execute(sql, params)
    return summary


def scan_doc_sources(memory, root: Path, *, apply=False, project_root: Path | None = None):
    """Incrementally scan a doc/config directory; never hashes large binary assets."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise Error(f"资料目录不存在: {root}")
    base = Path(project_root).resolve() if project_root else root
    setup_registry(memory.state)
    existing = {
        row["file_path"]: dict(row)
        for row in memory.state.execute("SELECT * FROM source_registry")
    }
    timestamp = now()
    summary = {
        "scan_root": str(root),
        "scanned_docs": 0,
        "skipped_binaries": 0,
        "excluded_dirs": 0,
        "new": 0,
        "updated": 0,
        "unchanged": 0,
        "applied": bool(apply),
    }
    ops = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        kept = []
        for d in sorted(dirnames):
            if d.casefold() in EXCLUDED_DIRS or d.startswith("."):
                summary["excluded_dirs"] += 1
            else:
                kept.append(d)
        dirnames[:] = kept
        dp = Path(dirpath)
        for fn in sorted(filenames):
            fp = dp / fn
            try:
                st = fp.stat()
            except OSError:
                continue
            if not _is_lightweight_doc(fp, st.st_size):
                summary["skipped_binaries"] += 1
                continue
            summary["scanned_docs"] += 1
            try:
                rel = fp.relative_to(base).as_posix()
            except ValueError:
                rel = fp.relative_to(root).as_posix()
            sha = file_sha256(fp)
            mtime = _format_mtime(st)
            prev = existing.get(rel)
            if prev is None:
                summary["new"] += 1
                if apply:
                    ops.append((
                        """INSERT INTO source_registry
                           (source_id, scope, file_path, sha256, size_bytes, mtime, file_version, status, memory_ids, last_processed, notes)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                        (uid(), "project", rel, sha, st.st_size, mtime, 1, "pending", "[]", timestamp, "doc_scan"),
                    ))
            elif prev["sha256"] != sha:
                summary["updated"] += 1
                if apply:
                    new_status = "pending_update" if json.loads(prev["memory_ids"]) else "pending"
                    ops.append((
                        """UPDATE source_registry SET sha256=?, size_bytes=?, mtime=?, file_version=?,
                           status=?, last_processed=?, notes=? WHERE file_path=?""",
                        (sha, st.st_size, mtime, prev["file_version"] + 1, new_status, timestamp, "doc_scan", rel),
                    ))
            else:
                summary["unchanged"] += 1
                if apply and prev["status"] == "missing":
                    status = "pending_update" if json.loads(prev["memory_ids"]) else "pending"
                    ops.append((
                        """UPDATE source_registry SET status=?, size_bytes=?, mtime=?, last_processed=?,
                           notes='doc_scan' WHERE file_path=?""",
                        (status, st.st_size, mtime, timestamp, rel),
                    ))

    if apply and ops:
        with transaction(memory.state):
            for sql, params in ops:
                memory.state.execute(sql, params)
    return summary


def list_sources(memory, *, scope=None, status=None, limit=200):
    setup_registry(memory.state)
    clauses = ["1=1"]
    params = []
    if scope:
        clauses.append("scope=?")
        params.append(scope)
    if status:
        clauses.append("status=?")
        params.append(status)
    rows = memory.state.execute(
        f"SELECT * FROM source_registry WHERE {' AND '.join(clauses)} ORDER BY file_path LIMIT ?",
        (*params, max(1, min(int(limit), 2000))),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["memory_ids"] = json.loads(item["memory_ids"])
        result.append(item)
    return result


def link_source_memory(memory, path_or_id: str, memory_id: str, *, status="imported"):
    setup_registry(memory.state)
    norm_path = Path(path_or_id).as_posix()
    row = memory.state.execute(
        "SELECT * FROM source_registry WHERE source_id=? OR file_path=?",
        (path_or_id, norm_path),
    ).fetchone()
    if row is None:
        raise Error(f"找不到原始资料登记记录: {path_or_id}")
    linked = json.loads(row["memory_ids"])
    if memory_id not in linked:
        linked.append(memory_id)
    with transaction(memory.state):
        memory.state.execute(
            "UPDATE source_registry SET memory_ids=?, status=?, last_processed=? WHERE source_id=?",
            (json_text(linked), status, now(), row["source_id"]),
        )
    return {"source_id": row["source_id"], "file_path": row["file_path"], "memory_ids": linked, "status": status}


def registry_stats(memory):
    setup_registry(memory.state)
    by_status = {
        row["status"]: row["n"]
        for row in memory.state.execute("SELECT status, COUNT(*) AS n FROM source_registry GROUP BY status")
    }
    total = sum(by_status.values())
    unique_sha = memory.state.execute("SELECT COUNT(DISTINCT sha256) FROM source_registry WHERE sha256<>''").fetchone()[0]
    dep_total = memory.state.execute("SELECT COUNT(*) FROM memory_dependencies").fetchone()[0]
    return {"total_sources": total, "unique_sha256": unique_sha, "by_status": by_status, "memory_dependencies": dep_total}


def _normalize_workspace_ref(raw, project_root: Path):
    match = SHA_REF_RE.match(raw.strip())
    rel = (match.group(1) if match else raw).strip()
    sha = match.group(2).casefold() if match else ""
    if not rel or "://" in rel:
        return None, ""
    root = Path(project_root).resolve()
    try:
        if re.match(r"^[A-Za-z]:[/\\]", rel) and not Path(rel).is_absolute():
            return None, ""
        path = (root / rel).resolve()
        if not path.is_relative_to(root) or path == root:
            return None, ""
        return path.relative_to(root).as_posix(), sha
    except (OSError, ValueError):
        return None, ""


def build_dependency_snapshots(memory, record, project_root: Path):
    """Build candidate dependency snapshots before publishing; returns (snapshots, missing_files)."""
    if record.get("type") not in FORMAL:
        return [], []
    project_root = Path(project_root).resolve()
    has_git = (project_root / ".git").exists()
    branch = git_value(project_root, "branch", "--show-current") if has_git else ""
    commit = git_value(project_root, "rev-parse", "HEAD") if has_git else ""
    candidates = {}
    missing = []
    for raw in (*record.get("source_refs", []), *record.get("affected_files", []), *record.get("affected_assets", [])):
        rel_posix, embedded_sha = _normalize_workspace_ref(raw, project_root)
        if rel_posix and (rel_posix not in candidates or embedded_sha):
            candidates[rel_posix] = embedded_sha
        elif not rel_posix and "://" not in raw:
            missing.append(raw)
    snapshots = []
    stamp = now()
    for rel_posix, embedded_sha in sorted(candidates.items()):
        fp = project_root / rel_posix
        if not fp.exists():
            missing.append(rel_posix)
            snapshots.append((
                record["id"], record["revision"], rel_posix, embedded_sha, 0, "", 0,
                branch, commit, "missing", stamp,
            ))
        elif not fp.is_file():
            missing.append(rel_posix)
            continue
        else:
            st = fp.stat()
            size_bytes = st.st_size
            mtime = _format_mtime(st)
            lightweight = _is_lightweight_doc(fp, size_bytes)
            stat_only = 0 if lightweight else 1
            sha = file_sha256(fp) if lightweight else embedded_sha
            if embedded_sha and file_sha256(fp) != embedded_sha:
                missing.append(rel_posix + " (recorded SHA-256 mismatch)")
            snapshots.append((
                record["id"], record["revision"], rel_posix, sha, size_bytes, mtime, stat_only,
                branch, commit, "valid", stamp,
            ))
    return snapshots, missing


def write_dependency_snapshots(memory, snapshots):
    if not snapshots:
        return
    setup_registry(memory.state)
    with transaction(memory.state):
        for row in snapshots:
            memory.state.execute(
                """INSERT OR REPLACE INTO memory_dependencies
                   (memory_id, revision, file_path, sha256, size_bytes, mtime, stat_only,
                    git_branch, git_commit, status, recorded_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                row,
            )


def sync_memory_dependencies(memory, record, project_root: Path):
    """Record per-memory, per-revision source file fingerprints in memory_dependencies."""
    snapshots, _ = build_dependency_snapshots(memory, record, project_root)
    write_dependency_snapshots(memory, snapshots)
    return [row[2] for row in snapshots]


def _git_renames(project_root: Path):
    renames = {}
    if not (project_root / ".git").exists():
        return renames
    out = git_value(project_root, "status", "--porcelain")
    for line in out.splitlines():
        if len(line) > 4 and line[:2].strip().startswith("R") and " -> " in line[3:]:
            old_p, new_p = line[3:].split(" -> ", 1)
            renames[old_p.strip().strip('"')] = new_p.strip().strip('"')
    return renames


def check_dependencies(memory, project_root: Path, *, apply=False, target=None, changed_files=None,
                       memory_ids=None, verify_binary=False):
    """Incrementally check only indexed dependencies for candidate memories or changed files."""
    if apply and not memory._writer_depth:
        with memory.writer():
            return check_dependencies(memory, project_root, apply=apply, target=target,
                                      changed_files=changed_files, memory_ids=memory_ids, verify_binary=verify_binary)
    setup_registry(memory.state)
    project_root = Path(project_root).resolve()

    clauses = ["status IN ('valid','changed','missing')"]
    params = []
    if memory_ids is not None:
        mids = list(dict.fromkeys(memory_ids))
        if not mids:
            return {"checked_dependencies": 0, "affected_memories": [], "protected_permanent_specs": [], "applied": bool(apply)}
        clauses.append("memory_id IN (" + ",".join("?" for _ in mids) + ")")
        params.extend(mids)
    if target:
        norm_t, _ = _normalize_workspace_ref(str(target), project_root)
        if not norm_t:
            raise Error(f"无效的项目源文件: {target}")
        clauses.append("(file_path=? OR substr(file_path, -length(?))=?)")
        suffix = "/" + norm_t
        params.extend([norm_t, suffix, suffix])
    elif changed_files is not None:
        rels = []
        for p in changed_files:
            rel, _ = _normalize_workspace_ref(p, project_root)
            if rel:
                rels.append(rel)
        if not rels:
            return {"checked_dependencies": 0, "affected_memories": [], "protected_permanent_specs": [], "applied": bool(apply)}
        clauses.append("file_path IN (" + ",".join("?" for _ in rels) + ")")
        params.extend(rels)

    deps = [dict(row) for row in memory.state.execute(
        f"SELECT * FROM memory_dependencies WHERE {' AND '.join(clauses)}", params
    )]
    if not deps:
        return {"checked_dependencies": 0, "affected_memories": [], "protected_permanent_specs": [], "applied": bool(apply)}

    needed_ids = list({d["memory_id"] for d in deps})
    docs_by_id = {}
    for row in memory.index.db.execute(
        "SELECT data FROM docs WHERE id IN (" + ",".join("?" for _ in needed_ids) + ")", needed_ids
    ):
        item = json.loads(row["data"])
        if item["type"] in FORMAL:
            docs_by_id[item["id"]] = item

    branch = git_value(project_root, "branch", "--show-current") if (project_root / ".git").exists() else ""
    affected_memories = {}
    dep_updates = []
    checked = 0
    protected_skipped = []

    for dep in deps:
        mem = docs_by_id.get(dep["memory_id"])
        if not mem or mem["revision"] != dep["revision"]:
            continue
        if mem["status"] in {"superseded", "deprecated", "conflicted"}:
            continue
        checked += 1
        rel = dep["file_path"]
        fp = project_root / rel
        new_dep_status = dep["status"]
        reason = "source_missing" if new_dep_status == "missing" else "source_changed"
        if not fp.is_file() or not fp.resolve().is_relative_to(project_root):
            new_dep_status = "missing"
            reason = "source_missing"
        elif dep["git_branch"] != branch:
            new_dep_status = "changed"
            reason = "branch_changed"
        elif new_dep_status == "valid":
            st = fp.stat()
            mtime = _format_mtime(st)
            lightweight = _is_lightweight_doc(fp, st.st_size)
            if dep["sha256"] and (lightweight or (verify_binary and target)):
                changed = file_sha256(fp) != dep["sha256"]
            else:
                changed = dep["size_bytes"] != st.st_size or dep["mtime"] != mtime
            if changed:
                new_dep_status = "changed"
                reason = "source_changed"

        if new_dep_status != "valid":
            dep_updates.append((new_dep_status, dep["memory_id"], dep["revision"], rel))
            # P0-03: Only permanent_spec is protected from code-change invalidation;
            # technical facts (even if provenance=='user_confirmed') must still be re-verified!
            if memory._approved_rule(mem):
                protected_skipped.append({"memory_id": mem["id"], "file_path": rel, "reason": reason})
                continue
            target_validity = "source_missing" if new_dep_status == "missing" else "source_changed"
            entry = affected_memories.setdefault(mem["id"], {"memory": mem, "validity": target_validity, "files": []})
            entry["files"].append(rel)
            if target_validity == "source_missing":
                entry["validity"] = "source_missing"

    if apply and dep_updates:
        changed_by_key = {(mid, rev, path): status for status, mid, rev, path in dep_updates}
        updates = []
        for dep in deps:
            key = (dep["memory_id"], dep["revision"], dep["file_path"])
            if key not in changed_by_key:
                continue
            updates.append((*key, dep["sha256"], dep["size_bytes"], dep["mtime"], dep["stat_only"],
                            dep["git_branch"], dep["git_commit"], changed_by_key[key], dep["recorded_at"]))
        if affected_memories:
            memory._mark_stale(affected_memories, dependency_updates=updates)
        else:
            write_dependency_snapshots(memory, updates)

    return {
        "checked_dependencies": checked,
        "affected_memories": [
            {"memory_id": mid, "knowledge_key": info["memory"].get("knowledge_key", ""),
             "validity": info["validity"], "files": info["files"]}
            for mid, info in affected_memories.items()
        ],
        "protected_permanent_specs": protected_skipped,
        "applied": bool(apply),
    }
