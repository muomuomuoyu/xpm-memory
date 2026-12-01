"""Shared project memory and recoverable Git publication."""
from contextlib import contextmanager
import json
from pathlib import Path

from .search import Index, INDEX_VERSION, clip, weight
from .storage import (Error, FORMAL, KINDS, atomic, database, file_hash, git, git_value,
                      json_text, new_record, norm, now, process_lock, serialize, transaction, uid,
                      validate_record)
from .tasks import Tasks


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
        try:
            self.setup_tasks()
            if needs_index:
                self.open_index(fallback)
        except BaseException:
            self.close()
            raise

    def open_index(self, fallback=False):
        if self.index is not None:
            return
        self.index = Index(self.root, self.index_path, self.categories, fallback=fallback)
        if not self.index.ready():
            with process_lock(self.protection):
                if not self.index.ready():
                    self.index.rebuild()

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
        self.open_index()
        with process_lock(self.protection):
            self._recover()
            yield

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
        return self.index.list(kind)

    def read(self, memory_id, task=None, repeat=False):
        path, record = self.index.get(memory_id)
        resolved_id = record["id"]
        if task:
            self.task(task)
            old = self.state.execute("SELECT revision FROM loaded WHERE task=? AND memory=?",
                                     (task, resolved_id)).fetchone()
            if old and old[0] == record["revision"] and not repeat:
                return {key: value for key, value in record.items() if key != "body"} | {"already_loaded": True, "path": path}
            self.state.execute("INSERT OR REPLACE INTO loaded VALUES(?,?,?)", (task, resolved_id, record["revision"]))
        return record | {"path": path}

    def search(self, query, **options):
        return self.index.search(query, **options)

    def retrieve(self, query, *, task=None, category=None, rehydrate=False, strict=False,
                 branch_override="", base_override="", **options):
        loaded = {}
        state = self.task(task) if task else {}
        if task and not rehydrate:
            loaded = dict(self.state.execute("SELECT memory,revision FROM loaded WHERE task=?", (task,)))
        hits = self.search(query, category=category, skip=loaded, branch=state.get("branch", branch_override),
                           base=state.get("base_commit", base_override), strict=strict, **options)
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
            line = f"\n- {hit['title']} [{hit['id']} v{hit['revision']}, {hit['status']}] {clip(hit['summary'], 220)}"
            if weight(text + line) <= budget:
                text += line
                chosen.append({**hit, "summary": clip(hit["summary"], 220)})
        return {"text": text, "rules": forced, "results": chosen, "retrieval_id": retrieval,
                "estimated_tokens": weight(text), "budget": budget,
                "mandatory_rules_over_budget": weight(forced) > budget, "index_version": INDEX_VERSION}

    def duplicates(self, data):
        record = new_record(data)
        validate_record(record, self.categories)
        return self.index.duplicates(record)

    def add(self, data):
        record = new_record(data)
        validate_record(record, self.categories)
        with self.writer():
            if record["type"] in FORMAL:
                for match in self.index.duplicates(record):
                    if match["exact"]:
                        return self.read(match["id"]) | {"duplicate": True}
                    if match["topic"] or match["similarity"] >= .70:
                        conflict = self._conflict(
                            self.read(match["id"]), record["body"], record["revision"],
                            "同主题或高相似候选，请用当前修订号提交合并后的正文。")
                        raise Error(f"发现合并候选 {match['id']}，待解决记录 {conflict['id']}")
            return self._publish([record], record["author_agent"])[0]

    def update(self, memory_id, revision, data):
        with self.writer():
            old = self.read(memory_id)
            memory_id = old["id"]
            if old["type"] == "session":
                raise Error("任务归档固定在回执对应的版本。请用新轮次补充。")
            if old["revision"] != revision:
                conflict = self._conflict(old, data.get("body", old["body"]), revision, "提交者读取的版本已经变化。")
                raise Error(f"当前为修订 {old['revision']}，已保存冲突 {conflict['id']}")
            if set(data) & {"id", "type", "schema_version", "revision", "content_hash", "created_at", "updated_at"}:
                raise Error("更新不能修改记忆身份和派生字段")
            if "body" in data and data["body"] != old["body"] and "verification" not in data:
                data = {**data, "status": data.get("status", "review_required"), "verification": {}}
            record = new_record({**old, **data}, memory_id=memory_id, old=old)
            validate_record(record, self.categories)
            batch = [record]
            for predecessor in record["supersedes"]:
                if predecessor == record["id"]:
                    raise Error("记忆不能替代自身")
                previous = self.read(predecessor)
                if previous["type"] not in FORMAL:
                    raise Error("只有正式知识可被标为已替代")
                superseded_by = list(dict.fromkeys([*previous["superseded_by"], memory_id]))
                if previous["status"] != "superseded" or superseded_by != previous["superseded_by"]:
                    batch.append(new_record({**previous, "status": "superseded", "superseded_by": superseded_by},
                                            memory_id=predecessor, old=previous))
            return self._publish(batch, data.get("author_agent", old["author_agent"]))[0]

    def _conflict(self, old, proposed, revision, explanation):
        conflict = new_record({"title": f"{old['title'][:120]}知识修订冲突", "summary": explanation,
            "type": "conflict", "category": old["category"], "status": "conflicted", "related_ids": [old["id"]],
            "body": f"当前版本 {old['revision']}，拟更新的基准版本 {revision}。\n\n{proposed}"})
        return self._publish([conflict], "manual")[0]

    def rebuild(self):
        with self.writer():
            return self.index.rebuild()

    def validate(self):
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
        rows = {row["id"]: row for row in self.records()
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

    def _publish(self, records, agent, receipt=None):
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
        atomic(self.pending, json_text({"schema": 1, "base": current, "before": previous,
               "changes": changes, "records": records, "message": message, "receipt": receipt}))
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
            head = git_value(self.root, "log", "-1", "--format=%H", "--", next(iter(changes)))
            if git_value(self.root, "log", "-1", "--format=%s", head) != " ".join(journal["message"].splitlines()):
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
        if journal["receipt"]:
            self.complete_receipt(journal["receipt"], head)
        self.pending.unlink()

    def stats(self):
        rows = self.index.db.execute("SELECT type,COUNT(*) AS n FROM docs GROUP BY type").fetchall()
        counts = {row["type"]: row["n"] for row in rows}
        return {"counts": counts, "total": sum(counts.values()), "fts5": self.index.fts,
                "index_version": INDEX_VERSION, "root": str(self.root), "runtime": str(self.runtime)}

    def rebuild_damaged_index(self):
        if self.index is not None:
            self.index.db.close()
            self.index = None
        with process_lock(self.protection):
            for path in self.runtime.glob("index.sqlite3*"):
                if path.name in {"index.sqlite3", "index.sqlite3-wal", "index.sqlite3-shm"}:
                    path.replace(path.with_name(path.name + ".backup-" + uid()))
            self.index = Index(self.root, self.index_path, self.categories)
            count = self.index.rebuild()
            self._recover()
        return count
