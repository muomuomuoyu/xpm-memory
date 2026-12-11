"""Shared project memory and recoverable Git publication."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from .registry import (build_dependency_snapshots, check_dependencies, sync_memory_dependencies,
                       write_dependency_snapshots)
from .search import Index, INDEX_VERSION, clip, weight
from .storage import (Error, FORMAL, KINDS, atomic, database, default_validity, file_hash, git, git_value,
                      json_text, new_record, norm, now, process_lock, serialize, transaction, uid,
                      validate_record)
from .tasks import Tasks
from .verify import claim_fingerprint, get_evidence, has_user_confirmation, is_evidence_current, verify_evidence_ids

_UNCONFIRMED_PROJECT = object()


class Memory(Tasks):
    def __init__(self, root, *, fallback=False, needs_index=True):
        self.root = Path(root).resolve()
        self.config = json.loads((self.root / ".memory" / "CONFIG.json").read_text(encoding="utf-8"))
        self.categories = json.loads((self.root / ".memory" / "TAXONOMY.json").read_text(encoding="utf-8"))
        self.runtime = Path(self.config["runtime"])
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.pending = self.runtime / "pending.json"
        self.protection = self.runtime / "writer.lock"
        self.index_path = self.runtime / "index.sqlite3"
        self.state = database(self.runtime / "state.sqlite3")
        self.index = None
        self._index_identity = None
        self._index_fallback = fallback
        self._writer_depth = 0
        try:
            self.setup_tasks()
            self.state.execute("""CREATE TABLE IF NOT EXISTS memory_exposures (
                session TEXT NOT NULL, task TEXT NOT NULL, memory_id TEXT NOT NULL,
                revision INTEGER NOT NULL, PRIMARY KEY(session,task,memory_id,revision))""")
            if needs_index:
                self.open_index(fallback)
        except BaseException:
            self.close()
            raise

    def _index_file_identity(self):
        try:
            stat = self.index_path.stat()
            return stat.st_dev, stat.st_ino
        except FileNotFoundError:
            return None

    def _open_index_locked(self, fallback=None):
        """The writer lock must cover both the file identity check and opening SQLite."""
        changed_mode = fallback is not None and fallback != self._index_fallback
        if fallback is not None:
            self._index_fallback = fallback
        if self.index is not None and (changed_mode or self._index_identity != self._index_file_identity()):
            self.index.db.close()
            self.index = None
        if self.index is None:
            self.index = Index(self.root, self.index_path, self.categories, fallback=self._index_fallback)
            self._index_identity = self._index_file_identity()
        if not self.index.ready():
            self.index.rebuild()

    def open_index(self, fallback=None):
        if self._writer_depth:
            self._open_index_locked(fallback)
        else:
            with process_lock(self.protection):
                self._open_index_locked(fallback)

    def close(self):
        if self.index is not None:
            self.index.db.close()
        self.state.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @contextmanager
    def writer(self):
        """Reentrant for nested internal calls on this connection; other processes still serialize."""
        if self._writer_depth:
            self._writer_depth += 1
            try:
                yield
            finally:
                self._writer_depth -= 1
            return
        with process_lock(self.protection):
            self._writer_depth = 1
            try:
                # Another process may have replaced the index since this connection opened.
                self._open_index_locked()
                self._recover()
                if (self.runtime / "migration.json").exists():
                    raise Error("Memory migration is unfinished; resume migration before normal writes")
                yield
            finally:
                self._writer_depth = 0

    def _ensure_readable(self):
        self.open_index()
        if (self.runtime / "migration.json").exists():
            raise Error("Memory migration is unfinished; resume migration before normal reads")
        if self.pending.exists() and not self._writer_depth:
            with self.writer():
                pass

    def rules(self, category=None):
        rules = (self.root / ".memory" / "RULES.md").read_text(encoding="utf-8")
        if category:
            if category not in self.categories:
                raise Error("未知分类")
            file = self.root / ".memory" / "rules" / f"{category}.md"
            if file.is_file():
                rules += "\n" + file.read_text(encoding="utf-8")
        return rules.strip()

    def records(self, kind=None):
        self.open_index()
        return self.index.list(kind)

    def _resolve_project_root(self, project_root=None, task=None):
        from .install import locate

        if project_root is _UNCONFIRMED_PROJECT:
            return None

        def location(candidate):
            try:
                root, project = locate(candidate)
                return root.resolve(), project.resolve()
            except (Error, OSError, ValueError, KeyError):
                return None

        def linked(candidate):
            found = location(candidate)
            if found and found[0] == self.root and found[1] != self.root and found[1].is_dir():
                return found[1]
            return None

        def locator_exists(candidate):
            return any((p / ".codex/xpm.json").exists() or (p / ".codex/xpm.json").is_symlink()
                       for p in (candidate, *candidate.parents))

        if project_root is not None:
            p = Path(project_root).resolve()
            if not p.is_dir():
                raise Error("项目目录不存在，请指定有效的 --project")
            found = location(p)
            if found and (found[0] != self.root or found[1] == self.root):
                raise Error("所选目录关联了其他记忆库或属于记忆库本身，请核对 --memory 与 --project")
            if not found and locator_exists(p):
                raise Error("项目关联文件无效，不能确认来源核验目录")
            # Explicit selection also supports unlinked projects. Remember its
            # provenance so deletion/replacement of a formerly valid link cannot
            # silently turn that linked project into an unlinked trusted one.
            p = found[1] if found else p
            stat = p.stat()
            binding = json_text({"path": str(p), "memory": str(self.root),
                                 "project_id": self.config.get("project_id"), "linked": bool(found),
                                 "identity": [stat.st_dev, stat.st_ino]})
            # A shared memory store can serve multiple worktrees. Once more than
            # one root has been explicitly observed, the last access alone cannot
            # choose a source workspace for an otherwise context-free read.
            self.state.execute("INSERT OR IGNORE INTO event_once VALUES(?, ?)",
                               ("project-root-seen:" + file_hash(str(p)), str(p)))
            self.state.execute("INSERT OR REPLACE INTO event_once VALUES('project_root_binding', ?)", (binding,))
            return p
        row = self.state.execute("SELECT data FROM event_once WHERE key='project_root_binding'").fetchone()
        bound = None
        if row:
            try:
                binding = json.loads(row[0])
                candidate = Path(binding["path"]).resolve()
                if (binding.get("memory") == str(self.root)
                        and binding.get("project_id") == self.config.get("project_id") and candidate.is_dir()):
                    current_link = location(candidate)
                    stat = candidate.stat()
                    same_directory = binding.get("identity") == [stat.st_dev, stat.st_ino]
                    if linked(candidate) == candidate and (same_directory or "identity" not in binding):
                        bound = candidate
                    elif (binding.get("linked") is False and same_directory and not current_link
                          and not locator_exists(candidate)):
                        bound = candidate
            except (ValueError, KeyError, TypeError, OSError):
                pass
        if task:
            cwd = self.task(task).get("cwd")
            if cwd:
                project = linked(cwd)
                if project:
                    return project
                if bound and not location(cwd) and not locator_exists(Path(cwd).resolve()) and Path(cwd).resolve().is_relative_to(bound):
                    return bound
                # A task in another workspace must not inherit the last workspace's binding.
                return None
        ambiguous = self.state.execute(
            "SELECT COUNT(*) FROM event_once WHERE key LIKE 'project-root-seen:%'").fetchone()[0] > 1
        if bound and not ambiguous:
            return bound
        row = self.state.execute("SELECT data FROM event_once WHERE key='last_project_root'").fetchone()
        if row and not ambiguous:
            # v0.2.0a1 cached arbitrary CWDs. Only a matching link can validate this legacy hint.
            return linked(row[0])
        return None

    def _legacy_permanent_spec(self, record):
        # Only the migration path may grandfather a historical user-approved permanent rule.
        if record.get("provenance") != "permanent_spec" or record.get("status") != "user_approved":
            return False
        key = "legacy-permanent:" + record["id"]
        row = self.state.execute("SELECT data FROM event_once WHERE key=?", (key,)).fetchone()
        return bool(row and row[0] == claim_fingerprint(record))

    def _approved_rule(self, record):
        return (record.get("provenance") == "permanent_spec" and record.get("status") == "user_approved"
                and (self._legacy_permanent_spec(record) or has_user_confirmation(
                    self, "memory_user", record["id"], kind="user_approved",
                    target_hash=claim_fingerprint(record))))

    def _dependency_rows(self, record):
        return [tuple(row) for row in self.state.execute(
            """SELECT memory_id,revision,file_path,sha256,size_bytes,mtime,stat_only,
                      git_branch,git_commit,status,recorded_at FROM memory_dependencies
               WHERE memory_id=? AND revision=?""", (record["id"], record["revision"]))]

    def check_candidates_validity(self, candidate_ids, *, project_root=None, task=None):
        """Single trust gate for candidate records, including failed/interrupted invalidations."""
        self._ensure_readable()
        mids = list(dict.fromkeys(mid for mid in candidate_ids if mid))
        result = {"checked": 0, "invalidated": set(), "unconfirmed_root": set()}
        if not mids:
            return result
        root = self._resolve_project_root(project_root, task=task)
        with self.writer():
            # Missing/changed rows are included. An interrupted prior invalidation can never
            # be hidden merely by moving its dependency out of the 'valid' query.
            if root:
                res = check_dependencies(self, root, apply=True, memory_ids=mids)
                result["checked"] = res["checked_dependencies"]
                result["invalidated"].update(m["memory_id"] for m in res["affected_memories"])
            affected = {}
            for mid in mids:
                _, rec = self.index.get(mid)
                if rec["type"] not in FORMAL or rec["status"] in {"superseded", "deprecated", "conflicted", "review_required"}:
                    continue
                if rec.get("status") not in {"verified", "user_approved"}:
                    continue
                if self._approved_rule(rec):
                    continue
                # User approval is a separate assertion, never technical proof.
                if rec["status"] == "user_approved" and not has_user_confirmation(
                    self, "memory_user", mid, kind="user_approved", target_hash=claim_fingerprint(rec)
                ):
                    affected[mid] = {"memory": rec, "validity": "review_required", "files": []}
                    continue
                if not root:
                    result["unconfirmed_root"].add(mid)
                    continue
                deps = self._dependency_rows(rec)
                if not deps or any(row[9] != "valid" for row in deps):
                    affected[mid] = {"memory": rec, "validity": "review_required", "files": []}
                    continue
                if rec["status"] == "verified":
                    ids = rec.get("evidence_ids") or []
                    bindings = self.state.execute(
                        "SELECT evidence_id,content_hash,claim_hash FROM promotion_bindings WHERE memory_id=? AND revision=?",
                        (mid, rec["revision"])).fetchall()
                    if (not ids or {r[0] for r in bindings if r[1] == rec["content_hash"] and r[2] == claim_fingerprint(rec)} != set(ids)):
                        affected[mid] = {"memory": rec, "validity": "review_required", "files": []}
                        continue
                    try:
                        verify_evidence_ids(self, root, ids, scope=rec["scope"],
                                            required_files=[r[2] for r in deps],
                                            knowledge_key=rec.get("knowledge_key", ""),
                                            category=rec["category"], claim_hash=claim_fingerprint(rec))
                    except (Error, OSError, ValueError):
                        affected[mid] = {"memory": rec, "validity": "review_required", "files": []}
            if affected:
                self._mark_stale(affected)
                result["invalidated"].update(affected)
        return result

    def note_exposures(self, task, hits):
        if task and hits:
            session = self.task(task)["session"]
            self.state.executemany("INSERT OR IGNORE INTO memory_exposures VALUES(?,?,?,?)",
                                   [(session, task, h["id"], h["revision"]) for h in hits])

    def refresh_loaded(self, session, project_root):
        """Check only memories actually read or emitted to this session."""
        ids = [row[0] for row in self.state.execute("""
            SELECT l.memory FROM loaded l JOIN tasks t ON t.id=l.task WHERE t.session=?
            UNION SELECT item FROM context_ledger WHERE session=? AND state IN ('emitted','reserved')
            AND length(item)=36
            UNION SELECT memory_id FROM memory_exposures WHERE session=?
        """, (session, session, session))]
        # Only actual memory IDs (the ledger also contains rules and pointers).
        ids = [mid for mid in ids if self.index.db.execute("SELECT 1 FROM docs WHERE id=?", (mid,)).fetchone()]
        return self.check_candidates_validity(ids, project_root=project_root)

    def read(self, memory_id, task=None, repeat=False, *, project_root=None):
        self._ensure_readable()
        path, record = self.index.get(memory_id)
        resolved_id = record["id"]
        unconfirmed = False
        if record["type"] in FORMAL and record["status"] not in {"superseded", "deprecated", "conflicted"}:
            chk = self.check_candidates_validity([resolved_id], project_root=project_root, task=task)
            path, record = self.index.get(resolved_id)
            unconfirmed = resolved_id in chk["unconfirmed_root"]
        validity = record.get("validity") or default_validity(record["type"], record["status"])
        if unconfirmed:
            validity = "review_required"
        stale = (record["status"] in {"superseded", "deprecated", "conflicted", "review_required"}
                 or validity in {"superseded", "deprecated", "conflicted", "source_changed", "source_missing", "review_required", "historical"})
        view = {"path": path, "validity": validity, "stale": stale,
                "verified": record["status"] == "verified" and validity == "valid",
                "user_confirmed": record["status"] == "user_approved" and validity == "valid" and not self._legacy_permanent_spec(record),
                "legacy_user_assertion": self._legacy_permanent_spec(record)}
        if task:
            self.task(task)
            old = self.state.execute("SELECT revision FROM loaded WHERE task=? AND memory=?", (task, resolved_id)).fetchone()
            if old and old[0] == record["revision"] and not repeat:
                return {key: value for key, value in record.items() if key != "body"} | view | {"already_loaded": True}
            self.state.execute("INSERT OR REPLACE INTO loaded VALUES(?,?,?)", (task, resolved_id, record["revision"]))
            self.note_exposures(task, [record])
        return record | view

    def search(self, query, *, project_root=None, **options):
        self._ensure_readable()
        with self.writer():
            return self._search_current(query, project_root=project_root, **options)

    def _search_current(self, query, *, project_root=None, **options):
        if options.get("history"):
            hits = self.index.search(query, **options)
            for hit in hits:
                hit["verified"] = False
                hit["user_confirmed"] = False
            return hits
        limit = max(1, min(int(options.get("limit", 8)), 200))
        cap = max(limit, min(int(options.get("candidates", 20)), 500))
        skip = dict(options.get("skip") or {})
        selected, hashes = [], set()
        inspected = 0
        while inspected < cap and len(selected) < limit:
            hits = self.index.search(query, **{**options, "limit": min(limit - len(selected), cap - inspected),
                                               "candidates": cap, "skip": skip})
            if not hits:
                break
            inspected += len(hits)
            skip.update((h["id"], h["revision"]) for h in hits)
            chk = self.check_candidates_validity([h["id"] for h in hits], project_root=project_root)
            excluded = chk["invalidated"] | chk["unconfirmed_root"]
            hits = [h for h in hits if h["id"] not in excluded]
            for hit in hits:
                # A user-confirmed requirement is not technical verification.
                if hit["status"] == "user_approved":
                    _, record = self.index.get(hit["id"])
                    hit["verified"] = False
                    hit["legacy_user_assertion"] = self._legacy_permanent_spec(record)
                    hit["user_confirmed"] = not hit["legacy_user_assertion"]
            if options.get("include_unverified") is False:
                hits = [h for h in hits if h.get("verified") or h.get("user_confirmed")]
            for hit in hits:
                digest = self.index.db.execute("SELECT hash FROM docs WHERE id=?", (hit["id"],)).fetchone()[0]
                if digest not in hashes:
                    hashes.add(digest)
                    selected.append(hit)
                    if len(selected) == limit:
                        break
        return selected

    def retrieve(self, query, *, task=None, category=None, rehydrate=False, strict=False,
                 branch_override="", base_override="", project_root=None, **options):
        loaded = {}
        state = self.task(task) if task else {}
        if task and not rehydrate:
            loaded = dict(self.state.execute("SELECT memory,revision FROM loaded WHERE task=?", (task,)))
        if options.get("scope") is None and state.get("context_scope"):
            options["scope"] = state["context_scope"]
        root = self._resolve_project_root(project_root, task=task)
        hits = self.search(query, category=category, skip=loaded, branch=state.get("branch", branch_override),
                           base=state.get("base_commit", base_override), strict=strict,
                           project_root=root if root is not None else _UNCONFIRMED_PROJECT, **options)
        retrieval = None
        if task:
            retrieval = uid()
            self.state.execute("INSERT INTO retrievals VALUES(?,?,?,?,?)",
                               (retrieval, task, now(), INDEX_VERSION,
                                json_text([{k: hit[k] for k in ("id", "revision")} for hit in hits])))
            self.state.execute("""UPDATE tasks SET retrieval=?,turn_status=CASE WHEN turn_status='registered'
                THEN 'retrieved' ELSE turn_status END WHERE id=?""", (retrieval, task))
        return hits, retrieval

    def context(self, query, *, task=None, budget=800, category=None, rehydrate=False, **options):
        if not 0 <= budget <= 50_000:
            raise Error("上下文预算应介于 0 和 50000")
        hits, retrieval = self.retrieve(query, task=task, category=category, rehydrate=rehydrate, **options)
        forced = self.rules(category)
        if not category:
            for item in dict.fromkeys(hit["category"] for hit in hits[:3]):
                module_file = self.root / ".memory" / "rules" / f"{item}.md"
                if module_file.is_file():
                    forced += "\n\n" + module_file.read_text(encoding="utf-8").strip()
        text = forced
        chosen = []
        for hit in hits:
            badge = (hit["status"] if hit.get("verified") else "用户确认（非技术验收）" if hit.get("user_confirmed")
                     else "旧版用户陈述" if hit.get("legacy_user_assertion") else f"未验证:{hit['status']}")
            line = f"\n- {hit['title']} [{hit['id']} v{hit['revision']}, {badge}/{hit.get('validity', hit['status'])}] {clip(hit['summary'], 220)}"
            if weight(text + line) <= budget:
                text += line
                chosen.append({**hit, "summary": clip(hit["summary"], 220)})
        self.note_exposures(task, chosen)
        return {"text": text, "rules": forced, "results": chosen, "retrieval_id": retrieval,
                "estimated_tokens": weight(text), "budget": budget,
                "mandatory_rules_over_budget": weight(forced) > budget, "index_version": INDEX_VERSION}

    def duplicates(self, data):
        record = new_record(data)
        validate_record(record, self.categories)
        return self.index.duplicates(record)

    def _check_user_approval_gate(self, record):
        if record["status"] == "user_approved" or record["verification"].get("user") == "approved":
            if not (self._legacy_permanent_spec(record) or has_user_confirmation(
                self, "memory_user", record["id"], kind="user_approved", target_hash=claim_fingerprint(record)
            )):
                raise Error("User approval requires an independent operator confirmation of this claim")

    def _check_promotion_gate(self, record, project_root=None, *, snapshots=None, missing_files=None):
        if not record.get("scope"):
            raise Error("晋升正式知识须明确适用范围 (scope)")
        if not record.get("evidence_ids"):
            raise Error("晋升为已验证知识须提供真实验证证据 ID (evidence_ids)")
        root = self._resolve_project_root(project_root)
        if not root:
            raise Error("晋升正式知识需要可验证的项目工作区路径 (project_root)")
        if snapshots is None or missing_files is None:
            snapshots, missing_files = build_dependency_snapshots(self, record, root)
        if missing_files:
            raise Error(f"依赖的本地源文件不存在，禁止晋升为已验证知识: {', '.join(missing_files)}")
        required_files = [row[2] for row in snapshots]
        verify_evidence_ids(
            self, root, record["evidence_ids"],
            scope=record["scope"],
            required_files=required_files,
            knowledge_key=record.get("knowledge_key", ""),
            category=record.get("category", ""),
            memory_id=record["id"],
            revision=record["revision"],
            content_hash=record["content_hash"], claim_hash=claim_fingerprint(record),
        )
        # Check blocking conflicts
        for conflict in self.records("conflict"):
            if conflict["status"] == "conflicted" and (
                record["id"] in conflict.get("related_ids", [])
                or (record.get("knowledge_key") and conflict.get("knowledge_key") == record["knowledge_key"])
            ):
                raise Error(f"存在未解决的阻断性冲突 {conflict['id']}，禁止晋升")
        # Check dependencies are not stale
        stale_dep = self.state.execute(
            "SELECT file_path, status FROM memory_dependencies WHERE memory_id=? AND revision=? AND status IN ('changed','missing') LIMIT 1",
            (record["id"], record["revision"]),
        ).fetchone()
        if stale_dep:
            raise Error(f"关联源文件 {stale_dep['file_path']} 状态为 {stale_dep['status']}，禁止晋升")

    def _prepare_supersedes(self, record, batch):
        superseded_pairs = []
        for predecessor in record["supersedes"]:
            if predecessor == record["id"]:
                raise Error("记忆不能替代自身")
            _, previous = self.index.get(predecessor)
            if previous["type"] not in FORMAL:
                raise Error("只有正式知识可被标为已替代")
            superseded_by = list(dict.fromkeys([*previous["superseded_by"], record["id"]]))
            if previous["status"] != "superseded" or previous.get("validity") != "superseded" or superseded_by != previous["superseded_by"]:
                updated_prev = new_record(
                    {**previous, "status": "superseded", "validity": "superseded", "superseded_by": superseded_by},
                    memory_id=predecessor, old=previous,
                )
                batch.append(updated_prev)
                superseded_pairs.append((previous, record))
        return superseded_pairs

    def _record_invalidation(self, memory_id, old_revision, knowledge_key, reason, *, replacement_id="", replacement_revision=0):
        with transaction(self.state):
            if self.state.execute("""SELECT 1 FROM memory_invalidations WHERE memory_id=? AND old_revision=?
                AND reason=? AND replacement_id=? AND replacement_revision=?""",
                (memory_id, old_revision, reason, replacement_id, replacement_revision)).fetchone():
                return
            self.state.execute(
                """INSERT INTO memory_invalidations
                   (id, memory_id, old_revision, knowledge_key, reason, replacement_id, replacement_revision, created)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (uid(), memory_id, old_revision, knowledge_key or "", reason, replacement_id, replacement_revision, now()),
            )

    def _check_topic_conflict(self, record, *, allow_similarity=True, allow_duplicate=False):
        if record["type"] not in FORMAL or record["status"] in {"superseded", "deprecated", "conflicted"}:
            return
        for match in self.index.duplicates(record):
            previous = self.index.get(match["id"])[1]
            same_claim = claim_fingerprint(previous) == claim_fingerprint(record)
            if match["exact"] and same_claim and allow_duplicate:
                return match
            if same_claim or match["key_match"] or (allow_similarity and (match["topic"] or match["similarity"] >= .70)):
                conflict = self._conflict(
                    self.index.get(match["id"])[1], record["body"], record["revision"],
                    "同主题或高相似候选，请用当前修订号提交合并后的正文或使用 supersedes 替代。",
                    knowledge_key=record.get("knowledge_key", ""))
                raise Error(f"发现合并候选 {match['id']}，待解决记录 {conflict['id']}")
        return None

    def add(self, data, *, project_root=None):
        record = new_record(data)
        validate_record(record, self.categories)
        with self.writer():
            self._check_user_approval_gate(record)
            snapshots = []
            if record["type"] in FORMAL:
                root = self._resolve_project_root(project_root)
                missing_files = []
                if root:
                    snapshots, missing_files = build_dependency_snapshots(self, record, root)
                if record["status"] == "verified":
                    self._check_promotion_gate(record, root, snapshots=snapshots, missing_files=missing_files)
                exact_match = self._check_topic_conflict(record, allow_similarity=True, allow_duplicate=True)
                if exact_match:
                    return self.read(exact_match["id"]) | {"duplicate": True}
            batch = [record]
            superseded_pairs = self._prepare_supersedes(record, batch) if record["type"] in FORMAL else []
            inv_list = [
                (old_prev["id"], old_prev["revision"], old_prev.get("knowledge_key", ""),
                 "superseded", new_rec["id"], new_rec["revision"])
                for old_prev, new_rec in superseded_pairs
            ]
            return self._publish(batch, record["author_agent"], dependencies=snapshots, invalidations=inv_list)[0]

    def update(self, memory_id, revision, data, *, project_root=None):
        with self.writer():
            self.read(memory_id, project_root=project_root)
            _, old = self.index.get(memory_id)
            memory_id = old["id"]
            if old["type"] == "session":
                raise Error("任务归档固定在回执对应的版本。请用新轮次补充。")
            if old["revision"] != revision:
                conflict = self._conflict(old, data.get("body", old["body"]), revision, "提交者读取的版本已经变化。",
                                          knowledge_key=old.get("knowledge_key", ""))
                raise Error(f"当前为修订 {old['revision']}，已保存冲突 {conflict['id']}")
            if set(data) & {"id", "type", "schema_version", "revision", "content_hash", "created_at", "updated_at"}:
                raise Error("更新不能修改记忆身份和派生字段")
            terminal = {"superseded", "deprecated", "conflicted"}
            stale_states = {"review_required", "source_changed", "source_missing"}
            if old["status"] in terminal and (data.get("status", old["status"]) != old["status"]
                    or data.get("validity", old.get("validity")) != old.get("validity")):
                raise Error("Archived or conflicting knowledge cannot be reactivated by update")
            provisional = new_record({**old, **data}, memory_id=memory_id, old=old)
            claim_changed = claim_fingerprint(old) != claim_fingerprint(provisional)
            was_stale = old["status"] == "review_required" or old.get("validity") in stale_states
            if was_stale and not claim_changed and (
                data.get("status", old["status"]) in {"unverified", "draft", "verified", "user_approved"}
                or data.get("validity", old.get("validity")) in {"valid", "unverified"}
            ):
                raise Error("Changing lifecycle flags cannot clear a stale claim; provide claim-bound revalidation")
            if data.get("status") == "verified" and old["status"] != "verified":
                raise Error("Use promote with current claim-bound evidence")
            if claim_changed and old["status"] not in terminal:
                if data.get("status") not in terminal:
                    # Changed title/summary/body may change the claim injected into model context.
                    # Require new evidence rather than inheriting technical or user trust.
                    data = {**data, "status": "unverified", "validity": "unverified",
                            "verification": {}, "evidence_ids": []}
            elif "status" in data and "validity" not in data:
                data = {**data, "validity": default_validity(old["type"], data["status"])}
            record = new_record({**old, **data}, memory_id=memory_id, old=old)
            validate_record(record, self.categories)
            self._check_user_approval_gate(record)
            snapshots = []
            references_edited = bool(set(data) & {"source_refs", "affected_files", "affected_assets"})
            if record["type"] in FORMAL:
                root = self._resolve_project_root(project_root)
                # Fresh dependency baselines are only for new references in an unverified draft.
                if references_edited and root:
                    snapshots, _ = build_dependency_snapshots(self, record, root)
                    retained = {row[2]: row for row in self._dependency_rows(old)}
                    snapshots = [(row[0], record["revision"], *retained[row[2]][2:])
                                 if row[2] in retained else row for row in snapshots]
                elif references_edited and any(record.get(field) for field in
                                                ("source_refs", "affected_files", "affected_assets")):
                    raise Error("修改来源引用需要明确的项目目录，请指定 --project")
                if record["status"] == "verified":
                    if not root:
                        raise Error("Verified revision requires the current project workspace")
                    previous_snapshots = self._dependency_rows(old)
                    if not previous_snapshots or any(r[9] != "valid" for r in previous_snapshots):
                        raise Error("Verified revision has missing or stale dependencies")
                    self._check_promotion_gate(record, root, snapshots=previous_snapshots, missing_files=[])
                if record.get("knowledge_key"):
                    self._check_topic_conflict(record, allow_similarity=False)
            batch = [record]
            superseded_pairs = self._prepare_supersedes(record, batch)
            inv_list = [
                (old_prev["id"], old_prev["revision"], old_prev.get("knowledge_key", ""),
                 "superseded", new_rec["id"], new_rec["revision"])
                for old_prev, new_rec in superseded_pairs
            ]
            if record["status"] in {"deprecated", "superseded", "conflicted", "review_required"} or (
                record["revision"] > old["revision"] and record["type"] in FORMAL
            ):
                reason = record.get("validity") if record["status"] in {"deprecated", "superseded", "conflicted", "review_required"} else "revised"
                inv_list.append((
                    old["id"], old["revision"], old.get("knowledge_key", ""), reason,
                    record["id"] if reason == "revised" else "",
                    record["revision"] if reason == "revised" else 0,
                ))
            return self._publish(
                batch, data.get("author_agent", old["author_agent"]),
                dependencies=snapshots,
                invalidations=inv_list,
                replace_dependencies={memory_id} if references_edited else (),
            )[0]

    def promote(self, memory_id, revision, evidence_ids, *, project_root, author_agent=None):
        """Promote an unverified/draft formal memory to verified/valid after deterministic checks pass."""
        with self.writer():
            _, old = self.index.get(memory_id)
            if old["type"] not in FORMAL:
                raise Error("只有正式知识可晋升为已验证状态")
            if old["revision"] != revision:
                raise Error(f"当前版本为 {old['revision']}，请基于最新版本晋升")
            if old["status"] in {"superseded", "deprecated", "conflicted"} or old.get("validity") in {
                "superseded", "deprecated", "conflicted", "historical"
            }:
                raise Error("Archived or conflicting knowledge cannot be promoted")
            fresh_ev = list(dict.fromkeys(evidence_ids))
            verification = {**old["verification"], "technical": "passed"}
            provenance = old.get("provenance", "")
            candidate = new_record({
                **old,
                "status": "verified",
                "validity": "valid",
                "verification": verification,
                "evidence_ids": fresh_ev,
                "provenance": provenance,
                "author_agent": author_agent or old["author_agent"],
            }, memory_id=old["id"], old=old)
            validate_record(candidate, self.categories)
            if candidate.get("knowledge_key"):
                self._check_topic_conflict(candidate, allow_similarity=False)
            root = self._resolve_project_root(project_root)
            snapshots, missing_files = build_dependency_snapshots(self, candidate, root)
            self._check_promotion_gate(candidate, root, snapshots=snapshots, missing_files=missing_files)
            return self._publish([candidate], candidate["author_agent"], dependencies=snapshots,
                                 invalidations=[(old["id"], old["revision"], old.get("knowledge_key", ""),
                                                 "revalidated", candidate["id"], candidate["revision"])])[0]

    def _mark_stale(self, affected_memories, *, dependency_updates=()):
        """Publish the invalidation and its dependency state as one recoverable operation."""
        if not affected_memories:
            return []
        with self.writer():
            batch, inv_entries = [], []
            for mid, info in affected_memories.items():
                _, old = self.index.get(mid)
                # Never apply a stale check result to a concurrently superseding revision.
                if old["revision"] != info["memory"]["revision"]:
                    continue
                if old["status"] in {"superseded", "deprecated", "conflicted"} or self._approved_rule(old):
                    continue
                validity = info["validity"]
                if old["status"] == "review_required" and old.get("validity") == validity:
                    continue
                verification = dict(old["verification"])
                if verification.get("technical") == "passed":
                    verification["technical"] = "unchecked"
                updated = new_record({**old, "status": "review_required", "validity": validity,
                                      "verification": verification}, memory_id=old["id"], old=old)
                batch.append(updated)
                inv_entries.append((old["id"], old["revision"], old.get("knowledge_key", ""), validity))
            updates = list(dependency_updates)
            if not batch:
                if updates:
                    write_dependency_snapshots(self, updates)
                return []
            return self._publish(batch, "system", dependencies=updates, invalidations=inv_entries)

    def pending_invalidations(self, session):
        """Return compact invalidation fragments ONLY for memories actually loaded by this session."""
        rows = self.state.execute(
            """SELECT DISTINCT i.memory_id, i.old_revision, i.knowledge_key, i.reason,
                      i.replacement_id, i.replacement_revision
               FROM memory_invalidations i
               WHERE EXISTS (
                   SELECT 1 FROM loaded l JOIN tasks t ON t.id = l.task
                   WHERE t.session = ? AND l.memory = i.memory_id AND l.revision = i.old_revision
               ) OR EXISTS (
                   SELECT 1 FROM context_ledger c
                   WHERE c.session = ? AND c.item = i.memory_id AND c.revision = i.old_revision
                     AND c.state IN ('reserved', 'emitted')
               )
               OR EXISTS (SELECT 1 FROM memory_exposures e WHERE e.session=? AND e.memory_id=i.memory_id
                           AND e.revision=i.old_revision)
               ORDER BY i.created ASC""",
            (session, session, session),
        ).fetchall()
        fragments = []
        for row in rows:
            label = row["knowledge_key"] or row["memory_id"][:8]
            rev = row["replacement_revision"] or row["old_revision"]
            item_key = f"invalidation:{row['memory_id']}:{row['old_revision']}"
            if row["replacement_id"]:
                msg = (f"XPM INVALIDATED: {label} v{row['old_revision']} ({row['reason']}). "
                       f"Use {row['replacement_id'][:8]} v{row['replacement_revision']} instead.")
            else:
                msg = f"XPM INVALIDATED: {label} v{row['old_revision']} ({row['reason']}). Re-verify before use."
            fragments.append((item_key, rev, msg, True))
        return fragments

    def _conflict(self, old, proposed, revision, explanation, *, knowledge_key=""):
        conflict = new_record({"title": f"{old['title'][:120]}知识修订冲突", "summary": explanation,
            "type": "conflict", "category": old["category"], "status": "conflicted", "validity": "conflicted",
            "knowledge_key": knowledge_key or old.get("knowledge_key", ""),
            "related_ids": [old["id"]],
            "body": f"当前版本 {old['revision']}，拟更新的基准版本 {revision}。\n\n{proposed}"})
        return self._publish([conflict], "manual")[0]

    def rebuild(self):
        with self.writer():
            return self.index.rebuild()

    def validate(self):
        with self.writer():
            return self._validate_current()

    def _validate_current(self):
        found = {}
        metadata = {}
        for path in self.index.paths():
            key = path.relative_to(self.root).as_posix()
            record = self.index.load_path(key)
            if record["id"] in found:
                raise Error(f"重复的记忆 ID {record['id']}")
            found[record["id"]] = (key, record["content_hash"], record["revision"])
            record.pop("body")
            metadata[record["id"]] = record | {"path": key}
        indexed_rows = self.records()
        indexed = {row["id"]: (row["path"], row["content_hash"], row["revision"]) for row in indexed_rows}
        if found != indexed:
            raise Error("索引与 Markdown 不一致，请运行 rebuild")
        for row in indexed_rows:
            if metadata[row["id"]] != row:
                raise Error("记忆元数据与索引不一致，请运行 rebuild")
        return {"records": len(found), "pending": self.pending.exists(),
                "git_conflicts": bool(git_value(self.root, "ls-files", "-u"))}

    def _page(self, category, changes):
        # Called under the publication/migration writer lock. Migration intentionally
        # bypasses writer() while its recovery journal is present.
        rows = {row["id"]: row for row in self.index.list()
                if row["category"] == category and row["type"] in FORMAL}
        for record in changes:
            rows.pop(record["id"], None)
            if record["category"] == category and record["type"] in FORMAL:
                rows[record["id"]] = record
        lines = [f"# {self.categories[category]}\n"]
        for row in sorted(rows.values(), key=lambda item: (norm(item["title"]), item["id"])):
            target = f"../{KINDS[row['type']]}/{row['id']}.md"
            refs = "、".join(row["related_ids"]) or "—"
            title = row['title'].replace("[", "［").replace("]", "］").replace("\n", " ")
            lines.append(f"- [{title}]({target}) · v{row['revision']} · {row['status']} · {row['updated_at']}")
            lines.append(f"  {row['summary'].replace(chr(10), ' ')}。关联 {refs}。历史入口 history {row['id']}")
        return "\n".join(lines) + "\n"

    def _publish(self, records, agent, receipt=None, *, dependencies=None, invalidations=None,
                 replace_dependencies=()):
        dependency_map = {(r[0], r[1], r[2]): tuple(r) for r in (dependencies or ())}
        bindings = []
        for record in records:
            if record["type"] not in FORMAL:
                continue
            existing = self.index.db.execute("SELECT data FROM docs WHERE id=?", (record["id"],)).fetchone()
            if (existing and record["id"] not in replace_dependencies
                    and not any(k[:2] == (record["id"], record["revision"]) for k in dependency_map)):
                old = json.loads(existing[0])
                for row in self._dependency_rows(old):
                    original = dependency_map.get((row[0], row[1], row[2]), row)
                    copied = (original[0], record["revision"], *original[2:])
                    dependency_map[(copied[0], copied[1], copied[2])] = copied
            if record["status"] == "verified":
                for evidence_id in record.get("evidence_ids", []):
                    bindings.append((record["id"], record["revision"], record["content_hash"],
                                     record.get("knowledge_key", ""), evidence_id, now(), claim_fingerprint(record)))
        dependencies = list(dependency_map.values())
        changes = {}
        categories = set()
        for record in records:
            validate_record(record, self.categories)
            relative = f".memory/{KINDS[record['type']]}/{record['id']}.md"
            changes[relative] = serialize(record)
            if record["type"] in FORMAL:
                categories.add(record["category"])
                previous = self.index.db.execute("SELECT category FROM docs WHERE id=?", (record["id"],)).fetchone()
                if previous:
                    categories.add(previous[0])
        for category in categories:
            changes[f".memory/book/{category}.md"] = self._page(category, records)
        if categories:
            present = {row["category"] for row in self.records() if row["type"] in FORMAL} | categories
            lines = [f"# {self.config.get('project_name', 'XPM Project Memory')}\n", "按实际收录的正式知识浏览。\n"]
            lines.extend(f"- [{self.categories[category]}](book/{category}.md)" for category in sorted(present))
            changes[".memory/INDEX.md"] = "\n".join(lines) + "\n"
        current = self._git_guard()
        previous = {}
        for path in changes:
            file = self._managed(path)
            text = file.read_text(encoding="utf-8") if file.exists() else None
            committed = git(self.root, "show", f"{current}:{path}", check=False, binary=True) if current else None
            actual = text.encode("utf-8") if text is not None else None
            if actual != (committed.stdout if committed and not committed.returncode else None):
                raise Error(f"记忆文件有未提交的外部修改 {path}")
            previous[path] = file_hash(text) if text is not None else None
        staged = set(git_value(self.root, "diff", "--cached", "--name-only").splitlines())
        if staged & changes.keys():
            raise Error("待写入的记忆路径有既存暂存修改")
        title = " ".join(records[0]["title"].split())
        message = f"memory({agent}): {records[0]['id']} {title}"
        atomic(self.pending, json_text({
            "schema": 1, "base": current, "before": previous, "changes": changes,
            "records": records, "message": message, "receipt": receipt,
            "dependencies": [list(d) for d in (dependencies or ())],
            "invalidations": [list(i) for i in (invalidations or ())],
            "promotion_bindings": bindings,
        }))
        self._recover()
        return [{**record, "path": f".memory/{KINDS[record['type']]}/{record['id']}.md"} for record in records]

    def _managed(self, relative):
        obj = self.root / relative
        if not obj.resolve().is_relative_to(self.root) or obj.is_symlink():
            raise Error("记忆写入路径越界")
        parts = Path(relative).parts
        if not (relative == ".memory/INDEX.md" or len(parts) == 3 and parts[0] == ".memory" and
                (parts[1] in KINDS.values() or parts[1] == "book") and parts[2].endswith(".md")):
            raise Error("事务包含非记忆路径")
        return obj

    def _git_guard(self):
        if git_value(self.root, "branch", "--show-current") != "project-memory":
            raise Error("Git 工作区必须处于 project-memory 分支")
        if git_value(self.root, "ls-files", "-u"):
            raise Error("记忆工作区存在尚未解决的 Git 冲突")
        for ref in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"):
            path = git_value(self.root, "rev-parse", "--path-format=absolute", "--git-path", ref)
            if path and Path(path).exists():
                raise Error("记忆工作区正在执行其他 Git 操作")
        return git_value(self.root, "rev-parse", "HEAD")

    def recover(self):
        with self.writer():
            return {"pending": False, "active": self.active()}

    def _recover(self):
        if not self.pending.is_file():
            return
        journal = json.loads(self.pending.read_text(encoding="utf-8"))
        if journal.get("schema") != 1:
            raise Error("未知的事务恢复版本")
        changes = journal["changes"]
        for record in journal["records"]:
            validate_record(record, self.categories)
            path = f".memory/{KINDS[record['type']]}/{record['id']}.md"
            if changes.get(path) != serialize(record):
                raise Error("事务记录与 Markdown 不一致")
        head = self._git_guard()
        existing_commit = head != journal["base"]
        if existing_commit:
            if not head or not all(git(self.root, "show", f"{head}:{path}", check=False, binary=True).stdout ==
                                   content.encode("utf-8") for path, content in changes.items()):
                raise Error("Git 基准已变化，事务保留等待人工检查")
            # A sorted journal may start with an unchanged index page.
            # The transaction commit is HEAD with the journal base as its parent,
            # not the last commit that touched an arbitrary journal path.
            parents = git_value(self.root, "log", "-1", "--format=%P", head).split()
            if parents != ([journal["base"]] if journal["base"] else []) or git_value(self.root, "log", "-1", "--format=%s", head) != " ".join(journal["message"].splitlines()):
                raise Error("记忆提交身份无法确认")
        for relative, content in changes.items():
            path = self._managed(relative)
            current = path.read_text(encoding="utf-8") if path.exists() else None
            if not existing_commit:
                stage = git(self.root, "show", f":{relative}", check=False, binary=True)
                stage_hash = None if stage.returncode else file_hash(stage.stdout.decode("utf-8"))
                if stage_hash not in (journal["before"][relative], file_hash(content)):
                    raise Error(f"事务恢复期间发现外部暂存编辑 {relative}")
            if current == content:
                continue
            if (file_hash(current) if current is not None else None) != journal["before"][relative]:
                raise Error(f"事务恢复期间发现外部编辑 {relative}")
            atomic(path, content)
        if not existing_commit:
            git(self.root, "add", "--", *changes)
            git(self.root, "-c", "user.name=XPM Project Memory", "-c", "user.email=xpm@localhost",
                "commit", "--only", "-m", journal["message"], "--", *changes)
            head = git_value(self.root, "rev-parse", "HEAD")
        with transaction(self.index.db):
            for record in journal["records"]:
                path = f".memory/{KINDS[record['type']]}/{record['id']}.md"
                self.index.upsert(path, record)
        if journal.get("dependencies"):
            write_dependency_snapshots(self, [tuple(d) for d in journal["dependencies"]])
        if journal.get("promotion_bindings"):
            with transaction(self.state):
                self.state.executemany("""INSERT OR REPLACE INTO promotion_bindings
                    (memory_id,revision,content_hash,knowledge_key,evidence_id,created_at,claim_hash)
                    VALUES(?,?,?,?,?,?,?)""", journal["promotion_bindings"])
        for inv in journal.get("invalidations", []):
            self._record_invalidation(
                inv[0], inv[1], inv[2], inv[3],
                replacement_id=inv[4] if len(inv) > 4 else "",
                replacement_revision=inv[5] if len(inv) > 5 else 0,
            )
        if journal["receipt"]:
            self.complete_receipt(journal["receipt"], head)
        self.pending.unlink()

    def stats(self):
        self.open_index()
        rows = self.index.db.execute("SELECT type,COUNT(*) AS n FROM docs GROUP BY type").fetchall()
        counts = {row["type"]: row["n"] for row in rows}
        return {"counts": counts, "total": sum(counts.values()), "fts5": self.index.fts,
                "index_version": INDEX_VERSION, "root": str(self.root), "runtime": str(self.runtime)}

    def rebuild_damaged_index(self):
        with process_lock(self.protection):
            if self.index is not None:
                self.index.db.close()
                self.index = None
            backup = ".backup-" + uid()
            moved = []
            try:
                for name in ("index.sqlite3", "index.sqlite3-wal", "index.sqlite3-shm"):
                    path = self.runtime / name
                    if path.exists():
                        target = path.with_name(path.name + backup)
                        try:
                            path.replace(target)
                        except FileNotFoundError:
                            if name == "index.sqlite3":
                                raise
                            # The last external SQLite reader may have removed a sidecar.
                            continue
                        moved.append((path, target))
            except OSError as rotation_error:
                # Windows can deny renaming a file held by another SQLite
                # connection. Undo a partial rotation before trying an in-place
                # transactional rebuild of a still-readable database.
                try:
                    for path, target in reversed(moved):
                        target.replace(path)
                except OSError as rollback_error:
                    raise Error("索引轮换未完成；请保留 index.sqlite3.backup-*，关闭其他 XPM 进程后恢复") from rollback_error
                try:
                    self.index = Index(self.root, self.index_path, self.categories, fallback=self._index_fallback)
                    self._index_identity = self._index_file_identity()
                    count = self.index.rebuild()
                    self._recover()
                    return count
                except (sqlite3.Error, OSError):
                    if self.index is not None:
                        self.index.db.close()
                        self.index = None
                    raise Error("索引文件被占用且无法原位重建。关闭其他 XPM 进程后重试 rebuild --damaged") from rotation_error
            self.index = Index(self.root, self.index_path, self.categories, fallback=self._index_fallback)
            self._index_identity = self._index_file_identity()
            count = self.index.rebuild()
            self._recover()
        return count
