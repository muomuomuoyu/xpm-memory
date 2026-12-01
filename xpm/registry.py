"""Lightweight incremental source verification & registry for XPM (avoids full binary library hashing)."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re

from .storage import Error, FORMAL, json_text, now, transaction, uid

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


def extract_referenced_sources(memory):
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
            rel_posix = Path(rel).as_posix().lstrip("./")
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
    refs = extract_referenced_sources(memory)
    if target:
        norm_target = Path(target).as_posix().lstrip("./")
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
            if do_hash and prev["sha256"] and prev["sha256"] != sha:
                changed = True
            elif not do_hash and (prev["size_bytes"] != st.st_size or prev["mtime"] != mtime):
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
            if apply and prev and (merged_ids != json.loads(prev["memory_ids"]) or (do_hash and not prev["sha256"])):
                ops.append((
                    "UPDATE source_registry SET sha256=?, memory_ids=?, last_processed=?, notes=? WHERE file_path=?",
                    (sha, json_text(merged_ids), timestamp, mode_note, rel_posix),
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
    norm_path = Path(path_or_id).as_posix().lstrip("./")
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
    return {"total_sources": total, "unique_sha256": unique_sha, "by_status": by_status}
