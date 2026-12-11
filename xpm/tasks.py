"""Durable task, evidence, receipt and resource state."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

from .governor import REPLACE_ALL, REQUIRED, setup
from .registry import setup_registry
from .search import INDEX_VERSION, clip
from .storage import (Error, TASK_STATES, file_hash, git, git_value, identifier, json_text,
                      new_record, now, process_lock, reject_sensitive, resource_key, safe_text,
                      serialize, transaction, uid)
from .verify import has_user_confirmation, list_evidence, setup_verification, task_required_files, verify_evidence_ids

TERMINAL = {"completed", "failed", "cancelled"}
RECOVERABLE = {"blocked", "paused", "interrupted", "awaiting_user"}


def _task_result(row):
    state = dict(row)
    if not state["context_scope"]:
        del state["context_scope"]
    return state


class Tasks:
    def setup_tasks(self):
        version = self.state.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2, 3):
            raise Error("运行状态数据库版本需要迁移")
        self.state.executescript("""
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, agent TEXT, session TEXT, turn TEXT, goal TEXT, cwd TEXT, branch TEXT,
                base_commit TEXT, instance TEXT, pid INTEGER, parent TEXT, status TEXT, created TEXT, updated TEXT,
                retrieval TEXT, memory_status TEXT, stop_count INTEGER DEFAULT 0,
                UNIQUE(agent,session,turn)
            );
            CREATE TABLE IF NOT EXISTS checkpoints (id TEXT PRIMARY KEY, task TEXT, time TEXT, data TEXT);
            CREATE INDEX IF NOT EXISTS checkpoint_task ON checkpoints(task, time DESC);
            CREATE TABLE IF NOT EXISTS receipts (task TEXT PRIMARY KEY, data TEXT);
            CREATE TABLE IF NOT EXISTS resources (
                path TEXT, task TEXT, directory INTEGER, mode TEXT, category TEXT, time TEXT,
                PRIMARY KEY(path,task)
            );
            CREATE TABLE IF NOT EXISTS loaded (task TEXT, memory TEXT, revision INTEGER, PRIMARY KEY(task,memory));
            CREATE TABLE IF NOT EXISTS retrievals (id TEXT PRIMARY KEY, task TEXT, time TEXT, version INTEGER, matches TEXT);
            CREATE TABLE IF NOT EXISTS evidence (
                task TEXT, call TEXT, tool TEXT, time TEXT, status TEXT, paths TEXT, detail TEXT,
                PRIMARY KEY(task,call)
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, session TEXT, turn TEXT, event TEXT, simulated INTEGER,
                time TEXT, outcome TEXT, ms REAL, marker TEXT
            );
            CREATE TABLE IF NOT EXISTS turn_alias (
                session TEXT, turn TEXT, task TEXT, PRIMARY KEY(session,turn)
            );
            CREATE TABLE IF NOT EXISTS event_once (
                key TEXT PRIMARY KEY, data TEXT
            );
            CREATE TABLE IF NOT EXISTS subagents (
                id TEXT PRIMARY KEY, parent TEXT, session TEXT, turn TEXT, type TEXT, status TEXT, time TEXT
            );
            CREATE TABLE IF NOT EXISTS maintenance (
                session TEXT PRIMARY KEY, reason TEXT, until_epoch REAL
            );
        """)
        event_columns = {row[1] for row in self.state.execute("PRAGMA table_info(events)")}
        if "project" not in event_columns or "definition" not in event_columns:
            with transaction(self.state):
                event_columns = {row[1] for row in self.state.execute("PRAGMA table_info(events)")}
                for field in {"project", "definition"} - event_columns:
                    self.state.execute(f"ALTER TABLE events ADD COLUMN {field} TEXT NOT NULL DEFAULT ''")
        setup(self.state)
        setup_registry(self.state)
        setup_verification(self.state)
        columns = {"turn_status": "registered", "verification_status": "not_tested",
                   "visual_acceptance_status": "not_reviewed", "user_acceptance_status": "pending",
                   "artifact_status": "unknown", "context_scope": ""}
        known = {row[1] for row in self.state.execute("PRAGMA table_info(tasks)")}
        if columns.keys() - known:
            with transaction(self.state):
                known = {row[1] for row in self.state.execute("PRAGMA table_info(tasks)")}
                for field in columns.keys() - known:
                    self.state.execute(f"ALTER TABLE tasks ADD COLUMN {field} TEXT NOT NULL DEFAULT '{columns[field]}'")
                    if field == "turn_status":
                        self.state.execute("""UPDATE tasks SET turn_status=CASE
                            WHEN memory_status='saved' THEN 'completed'
                            WHEN status IN ('interrupted','cancelled','failed') THEN status
                            WHEN retrieval IS NOT NULL THEN 'retrieved' ELSE 'registered' END""")
        if version < 3:
            self.state.execute("PRAGMA user_version = 3")

    def task(self, task):
        row = self.state.execute("SELECT * FROM tasks WHERE id=?", (task,)).fetchone()
        if row is None:
            raise Error(f"找不到任务 {task}")
        return _task_result(row)

    def find_turn(self, session, turn):
        if not session or not turn:
            return None
        row = self.state.execute("SELECT * FROM tasks WHERE agent='codex' AND session=? AND turn=?",
                                 (session, turn)).fetchone()
        if row is None:
            alias = self.state.execute("SELECT task FROM turn_alias WHERE session=? AND turn=?", (session, turn)).fetchone()
            return self.task(alias[0]) if alias else None
        return _task_result(row)

    def begin(self, goal, *, agent="manual", session=None, turn=None, cwd=None, instance=None, pid=None,
              parent=None, category=None, scope=None, budget=800, execute_search=True,
              original=None, request_source=None):
        self._ensure_readable()
        if not isinstance(goal, str) or not goal.strip():
            raise Error("任务目标不能为空")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", agent):
            raise Error("无效的 Agent ID")
        if scope is not None:
            if not isinstance(scope, str) or not scope.strip():
                raise Error("任务检索范围须为非空字符串")
            reject_sensitive(scope)
        task_id = uid()
        session, turn = safe_text(session or uid()), safe_text(turn or uid())
        original_text = original if original is not None else goal
        goal = clip(safe_text(goal.strip()), 650)
        cwd = str(Path(cwd or Path.cwd()).resolve())
        reject_sensitive(cwd)
        parent_state = self.task(parent) if parent else {}
        context_scope = scope if scope is not None else parent_state.get("context_scope", "")
        existing = self.state.execute("SELECT * FROM tasks WHERE agent=? AND session=? AND turn=?", (agent, session, turn)).fetchone()
        if existing is None:
            branch = git_value(cwd, "branch", "--show-current")
            base = git_value(cwd, "rev-parse", "HEAD")
            started = now()
            with transaction(self.state):
                self.state.execute("""INSERT OR IGNORE INTO tasks
                    (id,agent,session,turn,goal,cwd,branch,base_commit,instance,pid,parent,status,created,updated,
                     retrieval,memory_status,context_scope)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (task_id, agent, session, turn, goal, cwd, branch, base, instance or session,
                     pid, parent, "running", started, started, None, "pending", context_scope))
                existing = self.state.execute("SELECT * FROM tasks WHERE agent=? AND session=? AND turn=?",
                                              (agent, session, turn)).fetchone()
                if existing["id"] == task_id:
                    self._insert_request(task_id, original_text, request_source or "cli_summary",
                                         original is not None, parent=parent,
                                         replaces=bool(parent and original and REPLACE_ALL.match(original)))
        if scope is not None and existing["context_scope"] != scope:
            raise Error("已登记轮次的任务检索范围不能更改")
        state = _task_result(existing)
        if execute_search:
            state["context"] = self.context(state["goal"], task=state["id"], category=category, budget=budget)
            state["retrieval"] = state["context"]["retrieval_id"]
        return state

    def request(self, task, revision=None):
        state = self.task(task)
        row = self.state.execute("""SELECT * FROM user_requests WHERE task=? AND (? IS NULL OR revision=?)
            ORDER BY revision DESC LIMIT 1""", (task, revision, revision)).fetchone()
        if row is None:
            if revision not in (None, 0):
                raise Error("找不到该版用户要求")
            original = state["goal"]
            return {"task": task, "revision": 0, "original_request": original, "request_hash": file_hash(original),
                    "source": "legacy_summary", "complete": False, "hard_constraints": [],
                    "previous_task": state["parent"], "previous_revision": None, "replaces": False}
        result = dict(row)
        if file_hash(result["original_request"]) != result["request_hash"]:
            raise Error("用户原始要求校验失败")
        result["hard_constraints"] = json.loads(result["hard_constraints"])
        result["complete"] = bool(result["complete"])
        result["replaces"] = bool(result["replaces"])
        return result

    def _insert_request(self, task, original, source, complete, *, parent=None, previous=None, replaces=False):
        if not isinstance(original, str) or not original.strip():
            raise Error("用户原始要求不能为空")
        cleaned = safe_text(original)
        predecessor = previous or (self.request(parent) if parent else None)
        revision = previous["revision"] + 1 if previous else 1
        self.state.execute("INSERT INTO user_requests VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           (task, revision, cleaned, file_hash(cleaned), source, int(complete),
                            predecessor["task"] if predecessor else None,
                            predecessor["revision"] if predecessor else None, int(replaces),
                            json_text([line for line in cleaned.splitlines() if REQUIRED.search(line)]), now()))
        return self.request(task, revision)

    def revise_request(self, task, original, *, replaces=False, source="cli_operator_revision"):
        with process_lock(self.runtime / "lifecycle.lock"), transaction(self.state):
            previous = self.request(task)
            if self.receipt(task):
                raise Error("请把已归档任务的纠正记入后续轮次")
            return self._insert_request(task, original, source, True, previous=previous, replaces=replaces)

    def observe_prompt(self, task, original, *, source="codex_user_prompt_submit"):
        fingerprint = file_hash(safe_text(original))
        if self.request(task)["request_hash"] == fingerprint:
            return
        with process_lock(self.runtime / "lifecycle.lock"), transaction(self.state):
            previous = self.request(task)
            if self.receipt(task) or previous["request_hash"] == fingerprint:
                return
            if self.state.execute("SELECT 1 FROM user_requests WHERE task=? AND request_hash=?",
                                  (task, fingerprint)).fetchone():
                return
            self._insert_request(task, original, source, True, previous=previous,
                                 replaces=bool(REPLACE_ALL.match(original)))

    def effective_requests(self, task):
        rows = []
        row = self.request(task)
        seen = set()
        while (row["task"], row["revision"]) not in seen:
            rows.append(row)
            seen.add((row["task"], row["revision"]))
            if row["replaces"] or not row["previous_task"]:
                break
            row = self.request(row["previous_task"], row["previous_revision"])
        return rows

    def active(self, session=None, include_terminal=False):
        filters, values = [], []
        if session:
            filters.append("session=?")
            values.append(session)
        if not include_terminal:
            filters.append("status NOT IN ('completed','failed','cancelled')")
        where = (" WHERE " + " AND ".join(filters)) if filters else ""
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=30)
        return [_task_result(row) | {"possibly_interrupted": row["status"] == "running" and
                             datetime.fromisoformat(row["updated"]) < cutoff}
                for row in self.state.execute(f"SELECT * FROM tasks{where} ORDER BY updated DESC LIMIT 200", values)]

    def evidence(self, task, limit=30):
        rows = self.state.execute("SELECT * FROM evidence WHERE task=? ORDER BY time DESC LIMIT ?", (task, limit))
        return [{**dict(row), "paths": json.loads(row["paths"]), "detail": json.loads(row["detail"])} for row in rows]

    def last_checkpoint(self, task):
        row = self.state.execute("SELECT * FROM checkpoints WHERE task=? ORDER BY rowid DESC LIMIT 1", (task,)).fetchone()
        return {**dict(row), **json.loads(row["data"])} if row else None

    def checkpoint(self, task, payload):
        reject_sensitive(payload)
        if not isinstance(payload, dict):
            raise Error("检查点须为 JSON 对象")
        for item in ("completed", "remaining", "failed", "verification", "affected_files", "constraints"):
            if item in payload and not isinstance(payload[item], (str, list, dict)):
                raise Error(f"检查点字段无效 {item}")
        key = uid()
        with transaction(self.state):
            state = self.task(task)
            self._check_open_round(state)
            previous = self.last_checkpoint(task)
            carry = json.loads(previous["data"]) if previous else {}
            fields = {key: carry[key] for key in ("completed", "remaining", "failed", "verification",
                      "affected_files", "constraints", "next_step") if key in carry}
            report = {**fields, **payload, "goal": state["goal"], "base_commit": state["base_commit"],
                      "branch": state["branch"], "locks": self.locks(task), "evidence": self.evidence(task, 15),
                      "retrieval": state["retrieval"],
                      "loaded": dict(self.state.execute("SELECT memory,revision FROM loaded WHERE task=?", (task,)))}
            stamp = now()
            self.state.execute("INSERT INTO checkpoints VALUES(?,?,?,?)", (key, task, stamp, json_text(report)))
            self.state.execute("UPDATE tasks SET updated=? WHERE id=?", (stamp, task))
        return {"id": key, "time": stamp, **report}

    def transition(self, task, state):
        if state not in TASK_STATES:
            raise Error("未知任务状态")
        with process_lock(self.runtime / "lifecycle.lock"), transaction(self.state):
            row = self.task(task)
            if row["status"] == state:
                return row
            self._check_open_round(row)
            self.state.execute("""UPDATE tasks SET status=?,updated=?,turn_status=CASE
                WHEN ? IN ('interrupted','cancelled','failed') THEN ? ELSE turn_status END WHERE id=?""",
                               (state, now(), state, state, task))
            return self.task(task)

    def _check_open_round(self, state):
        if state["status"] in TERMINAL or state["memory_status"] == "saved" or self.receipt(state["id"]):
            raise Error("该轮次已经结束或归档，请开启新轮次")
        if self.pending.exists():
            try:
                pending = json.loads(self.pending.read_text(encoding="utf-8")).get("receipt")
            except FileNotFoundError:
                pending = None
            if pending and pending.get("task_id") == state["id"]:
                raise Error("本轮有待恢复的记忆事务")

    def handoff(self, task, payload, *, publish=True):
        state = self.task(task)
        if payload:
            self.checkpoint(task, payload)
        checkpoint = self.last_checkpoint(task)
        report = {"task": state, "last_checkpoint": checkpoint, "locks": self.locks(task),
                  "current_branch": git_value(state["cwd"], "branch", "--show-current") if Path(state["cwd"]).is_dir() else None,
                  "current_base": git_value(state["cwd"], "rev-parse", "HEAD") if Path(state["cwd"]).is_dir() else None}
        report["base_matches"] = (bool(state["base_commit"]) and
            (report["current_branch"], report["current_base"]) == (state["branch"], state["base_commit"]))
        if publish:
            record = self.add({"title": f"任务交接 {state['goal'][:90]}", "type": "handoff",
                "summary": f"保留任务 {task} 的检查点、占用及 Git 基准。",
                "author_agent": state["agent"], "task_id": task, "session_id": state["session"], "turn_id": state["turn"],
                "body": json_text(report)})
            report["memory_id"] = record["id"]
        return report

    def takeover(self, task, agent, session, reason, confirmed=False):
        if not confirmed or not reason.strip():
            raise Error("接管须确认旧操作者已停止并说明原因")
        reject_sensitive(reason)
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", agent) or not session:
            raise Error("无效的接管 Agent 或会话")
        reject_sensitive(session)
        with process_lock(self.runtime / "lifecycle.lock"), transaction(self.state):
            state = self.task(task)
            self._check_open_round(state)
            if state["status"] not in RECOVERABLE:
                raise Error("请先标记真实的暂停或中断状态")
            if self.state.execute("SELECT 1 FROM evidence WHERE task=? AND status='running'", (task,)).fetchone():
                raise Error("仍有运行中工具。核对其进程后先执行任务恢复")
            audit = {"reason": reason, "from": {k: state[k] for k in ("agent", "session", "turn")},
                     "to": {"agent": agent, "session": session}}
            self.state.execute("UPDATE tasks SET agent=?,session=?,turn=?,instance=?,pid=NULL,status='running',updated=? WHERE id=?",
                               (agent, session, uid(), session, now(), task))
            self.state.execute("DELETE FROM turn_alias WHERE task=?", (task,))
            self.state.execute("INSERT INTO event_once VALUES(?,?)", ("takeover:" + uid(), json_text(audit)))
        return self.task(task)

    def locks(self, task=None):
        if task:
            return [dict(row) for row in self.state.execute("SELECT * FROM resources WHERE task=? ORDER BY path", (task,))]
        return [dict(row) for row in self.state.execute("SELECT * FROM resources ORDER BY path")]

    def _asset_keys(self, state, paths, category, directory):
        result = {}
        for path in paths:
            if category in {"subsystem", "knowledge"}:
                key, is_directory = f"{category}:{path.casefold().strip()}", False
            else:
                key, is_directory = resource_key(path.split("#", 1)[0] if category == "blender-object" else path,
                                                 state["cwd"], directory)
            if not key:
                raise Error("资源路径为空")
            reject_sensitive(key)
            result[key] = is_directory
        return result

    def claim(self, task, paths, *, mode="write", category="file", directory=False):
        if mode not in {"read", "write"}:
            raise Error("占用模式需要 read 或 write")
        state = self.task(task)
        if not paths or state["status"] != "running":
            raise Error("只有运行中的任务可以申请资源")
        keys = self._asset_keys(state, paths, category, directory)
        with transaction(self.state):
            self._claim_paths(task, keys, mode, category)
        return self.locks(task)

    def _claim_paths(self, task, keys, mode, category):
        if self.task(task)["status"] != "running":
            raise Error("任务状态已经变化")
        existing = self.locks()
        for key, is_dir in keys.items():
            for lock in existing:
                if lock["task"] == task or lock["mode"] == mode == "read":
                    continue
                held = lock["path"]
                if key == held or lock["directory"] and key.startswith(held + "/") or is_dir and held.startswith(key + "/"):
                    owner = self.task(lock["task"])
                    raise Error(f"资源占用冲突 {held}，持有者 {owner['agent']} / {owner['id']}")
            self.state.execute("""INSERT INTO resources VALUES(?,?,?,?,?,?) ON CONFLICT(path,task)
                DO UPDATE SET directory=max(directory,excluded.directory),
                mode=CASE WHEN resources.mode='write' THEN 'write' ELSE excluded.mode END,
                time=excluded.time""", (key, task, int(is_dir), mode, category, now()))
        self.state.execute("UPDATE tasks SET updated=? WHERE id=?", (now(), task))

    def begin_tool(self, task, call, tool, paths, detail, *, directory=False):
        keys = self._asset_keys(self.task(task), paths, "file", directory)
        if not keys or not call:
            raise Error("写入工具需要路径与调用 ID")
        with transaction(self.state):
            existing = self.state.execute("SELECT status,paths FROM evidence WHERE task=? AND call=?", (task, call)).fetchone()
            if existing:
                if existing["status"] != "running" or json.loads(existing["paths"]) != paths:
                    raise Error("写入工具调用 ID 已使用")
                return False
            self._claim_paths(task, keys, "write", "file")
            self.state.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?,?)",
                               (task, call, tool, now(), "running", json_text(paths), json_text(detail)))
            self.state.execute("UPDATE tasks SET turn_status='running' WHERE id=? AND turn_status IN ('registered','retrieved')", (task,))
            return True

    def release(self, task, paths=None, *, category="file", allow_running=False):
        state = self.task(task)
        with transaction(self.state):
            if not allow_running and self.state.execute(
                "SELECT 1 FROM evidence WHERE task=? AND status='running'", (task,)).fetchone():
                raise Error("工具仍在运行，资源未释放")
            if paths:
                keys = self._asset_keys(state, paths, category, False)
                self.state.executemany("DELETE FROM resources WHERE task=? AND path=?", ((task, key) for key in keys))
            else:
                self.state.execute("DELETE FROM resources WHERE task=?", (task,))
        return self.locks(task)

    def heartbeat(self, task):
        self.task(task)
        self.state.execute("UPDATE tasks SET updated=? WHERE id=?", (now(), task))
        return self.task(task)

    def receipt(self, task):
        row = self.state.execute("SELECT data FROM receipts WHERE task=?", (task,)).fetchone()
        return json.loads(row[0]) if row else None

    def verify_receipt(self, task):
        receipt = self.receipt(task)
        if not receipt or self.pending.exists():
            return False
        try:
            state = self.task(task)
            path, record = self.index.get(receipt["memory_id"])
            found = self.state.execute("SELECT 1 FROM retrievals WHERE id=? AND task=? AND version=?",
                                       (receipt["retrieval_id"], task, receipt["index_version"])).fetchone()
            indexed = self.index.db.execute("SELECT hash FROM docs WHERE id=?", (record["id"],)).fetchone()
            if not found or not indexed or indexed[0] != record["content_hash"]:
                return False
            if (receipt["project_id"], receipt["task_id"], receipt["agent"], receipt["session"], receipt["turn"],
                receipt["status"], receipt["memory_status"]) != (
                    self.config["project_id"], task, state["agent"], state["session"], state["turn"], state["status"], "saved"):
                return False
            if (record["task_id"], record["session_id"], record["turn_id"], record["author_agent"],
                record["content_hash"], path, record["type"]) != (
                    task, state["session"], state["turn"], state["agent"], receipt["content_hash"],
                    receipt["path"], "session"):
                return False
            if not re.fullmatch(r"[0-9a-f]{40,64}", receipt["commit"]):
                return False
            commit = git(self.root, "show", f"{receipt['commit']}:{receipt['path']}", check=False, binary=True)
            ancestor = git(self.root, "merge-base", "--is-ancestor", receipt["commit"], "HEAD", check=False)
            return not commit.returncode and not ancestor.returncode and commit.stdout == serialize(record).encode("utf-8")
        except (KeyError, ValueError, Error, OSError):
            return False

    def complete_receipt(self, receipt, commit):
        receipt = {**receipt, "commit": commit, "checked_at": now(), "memory_status": "saved"}
        with transaction(self.state):
            self.state.execute("INSERT OR REPLACE INTO receipts VALUES(?,?)", (receipt["task_id"], json_text(receipt)))
            self.state.execute("""UPDATE tasks SET status=?,memory_status='saved',updated=?,turn_status=?,
                verification_status=?,visual_acceptance_status=?,user_acceptance_status=?,artifact_status=? WHERE id=?""",
                (receipt["status"], now(), receipt.get("turn_status", "completed"),
                 receipt.get("verification_status", "not_tested"), receipt.get("visual_acceptance_status", "not_reviewed"),
                 receipt.get("user_acceptance_status", "pending"), receipt.get("artifact_status", "unknown"), receipt["task_id"]))

    def finish(self, task, data, *, automatic=False):
        if not isinstance(data, dict):
            raise Error("任务结果须为 JSON 对象")
        reject_sensitive(data)
        with process_lock(self.runtime / "lifecycle.lock"), self.writer():
            state = self.task(task)
            if self.verify_receipt(task):
                return self.receipt(task)
            if self.receipt(task):
                raise Error("现存回执未通过验证，请恢复事务或检查 Git")
            if not state["retrieval"] or not self.state.execute("SELECT 1 FROM retrievals WHERE id=? AND task=?",
                                                               (state["retrieval"], task)).fetchone():
                raise Error("当前轮次缺少实际检索，请先执行 context --task")
            status = data.get("status")
            if status == "done":
                status = "completed"
            allowed = (TASK_STATES | {"awaiting_review"}) - ({"pending"} if automatic else {"pending", "running"})
            if status not in allowed:
                raise Error("请在任务结果中提供有效 status（如 completed、failed、cancelled、interrupted、paused），示例：finish <task> --status completed --summary \"...\" --tags 标签1,标签2")
            summary = data.get("summary", "")
            if not isinstance(summary, str) or len(summary.strip()) < 6:
                raise Error("请提供至少 6 个字符的实际工作摘要（--summary \"...\"）")
            tags_val = data.get("tags")
            if isinstance(tags_val, str):
                tags_val = [part.strip() for part in tags_val.split(",") if part.strip()]
            if not isinstance(tags_val, list) or not tags_val or any(not str(tag).strip() for tag in tags_val):
                raise Error("任务记录至少需要一个有效标签（--tags 标签1,标签2）")
            title = data.get("title")
            if not isinstance(title, str) or not title.strip():
                title = clip(summary.strip(), 120)
            data = {**data, "status": status, "tags": [str(tag).strip() for tag in tags_val], "title": title}
            if state["agent"] == "codex" and any(key not in data for key in
                     ("executed", "affected_files", "tests", "failures", "remaining")):
                raise Error("Codex 任务结果缺少 executed、affected_files、tests、failures 或 remaining")
            memory_id = uid()
            requests = self.effective_requests(task)
            states = {"turn_status": status if status in {"interrupted", "cancelled", "failed"} else "completed",
                      **{key: data.get(key, state[key]) for key in (
                          "verification_status", "visual_acceptance_status", "user_acceptance_status", "artifact_status")}}
            choices = {"verification_status": {"not_tested","partially_verified","passed","failed","review_required"},
                       "visual_acceptance_status": {"not_applicable","not_reviewed","review_required","accepted","rejected"},
                       "user_acceptance_status": {"not_required","pending","approved","rejected","revision_requested"},
                       "artifact_status": {"unchanged","modified","unsaved","saved","checkpointed","missing","conflicted","unknown"}}
            if any(states[key] not in values for key, values in choices.items()):
                raise Error("验收或资产状态不在定义范围内")
            required_files = []
            if (states["visual_acceptance_status"] == "accepted" or states["user_acceptance_status"] == "approved"
                    or states["verification_status"] in {"passed", "partially_verified"}):
                required_files = task_required_files(self, task, data.get("affected_files", []))
            if states["visual_acceptance_status"] == "accepted" and not has_user_confirmation(
                self, "task_visual", task, kind="visual_accepted", required_files=required_files
            ):
                raise Error("视觉验收通过须由可信用户确认记录背书，禁止 Agent 自报通过")
            if states["user_acceptance_status"] == "approved" and not has_user_confirmation(
                self, "task_user", task, kind="user_approved", required_files=required_files
            ):
                raise Error("用户验收通过须由可信用户确认记录背书，禁止 Agent 自报通过")
            verified_ev_ids = []
            if states["verification_status"] in {"passed", "partially_verified"}:
                candidate_ids = data.get("evidence_ids")
                if candidate_ids is None:
                    task_evs = [ev["evidence_id"] for ev in list_evidence(self, task_id=task)
                                if ev["outcome"] == "passed" and not ev["simulated"] and not ev["invalidated"]]
                    candidate_ids = task_evs[:1]
                verified_rows = verify_evidence_ids(self, Path(state["cwd"]), candidate_ids, task_id=task,
                                                    required_files=required_files,
                                                    full_task_acceptance=states["verification_status"] == "passed")
                verified_ev_ids = [ev["evidence_id"] for ev in verified_rows]
            facts = {
                "任务摘要": state["goal"], "实际工作": data.get("executed", summary),
                "原始要求索引": [{key: row[key] for key in ("task", "revision", "request_hash", "source", "complete")}
                              for row in requests],
                "受影响文件": data.get("affected_files", []),
                "验证结果": data.get("tests", "未验证"), "错误": data.get("failures", []),
                "未完成": data.get("remaining", []), "继续位置": data.get("next_step", ""),
                "最后检查点": (self.last_checkpoint(task) or {}).get("id", ""),
                "资源占用": self.locks(task), "检索": state["retrieval"],
                "任务及验收状态": {"task_status": status, **states, "evidence_ids": verified_ev_ids},
            }
            if data.get("body"):
                facts["补充说明"] = data["body"]
            evidence = self.evidence(task, 50)
            facts["工具证据"] = [{"tool": row["tool"], "status": row["status"], "paths": row["paths"],
                                    "date": row["time"]} for row in evidence if row["paths"] or row["status"] == "failed"]
            default_cat = next(iter(self.categories))
            record = new_record({
                "category": data.get("category") or default_cat,
                **data, "type": "session", "status": "unverified", "validity": "unverified",
                "evidence_ids": verified_ev_ids,
                "body": "\n\n".join(
                    f"## {key}\n\n{value if isinstance(value, str) else json_text(value)}" for key, value in facts.items()),
                "task_id": task, "author_agent": state["agent"], "git_branch": state["branch"],
                "git_base_commit": state["base_commit"], "session_id": state["session"], "turn_id": state["turn"],
            }, memory_id=memory_id)
            path = f".memory/sessions/{memory_id}.md"
            receipt = {"project_id": self.config["project_id"], "task_id": task, "agent": state["agent"],
                "agent_id": state["instance"], "session": state["session"], "turn": state["turn"],
                "memory_id": memory_id, "content_hash": record["content_hash"], "path": path,
                "retrieval_id": state["retrieval"], "index_version": INDEX_VERSION, "status": status, **states}
            self._publish([record], state["agent"], receipt)
            if not self.verify_receipt(task):
                raise Error("记忆提交后复核未通过")
            return self.receipt(task)
