"""Budget and account for local context without claiming host delivery."""
from contextlib import ExitStack
import json
import re
import time

from .search import clip, weight
from .storage import Error, file_hash, json_text, process_lock, safe_text, transaction, uid

BUDGETS = {"startup": 320, "simple": 180, "continuous": 260, "ordinary": 650,
           "complex": 1350, "handoff": 2200, "compact": 1700}
EXPLICIT = re.compile(r"(?:XPM\s+上下文|加载(?:更多|相关)记忆|request xpm context)", re.I)
CONTINUED = re.compile(r"^(?:继续|接着|接续|接手|恢复|补充|改为|更正|纠正|修正要求|另外|continue\b|resume\b|instead\b)", re.I)
READ_ONLY = re.compile(r"^(?:查一下(?:状态|版本|进度)|查看(?:状态|版本|目录|日志|当前配置)|"
                       r"检查目录|列出(?:文件|目录)|ping\b|status\b|version\b)", re.I)
TASK_ID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.I)
REQUIRED = re.compile(r"禁止|不得|不允许|不能|不可|必须|只允许|只能|保留|除非|例外|验收|"
                      r"must\b|never\b|do not\b|only\b|unless\b|acceptance\b", re.I)
# Only an affirmative command at the start of the prompt can discard inherited requirements.
REPLACE_ALL = re.compile(
    r"^\s*(?:(?:继续(?:编辑)?|纠正|更正|continue|instead)\s*[。.!！,:：，;；]\s*)?"
    r"(?:请\s*|please\s+)?(?:(?:全部|整份)替代此前要求|此前要求全部作废|以本条替代此前所有要求|"
    r"replace all previous requirements)\s*(?:$|[。.!！:：；;\n])", re.I)


def setup(connection):
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS context_ledger (
            batch TEXT NOT NULL, session TEXT NOT NULL, turn TEXT NOT NULL, generation TEXT NOT NULL,
            task TEXT NOT NULL, source TEXT NOT NULL, item TEXT NOT NULL, revision INTEGER NOT NULL,
            digest TEXT NOT NULL, tokens INTEGER NOT NULL, state TEXT NOT NULL,
            simulated INTEGER NOT NULL, created REAL NOT NULL, delivery_state TEXT NOT NULL DEFAULT 'unknown',
            replay_key TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(batch,item,revision,digest)
        );
        CREATE INDEX IF NOT EXISTS context_frame ON context_ledger(session,generation,simulated,state,turn);
        CREATE TABLE IF NOT EXISTS model_usage (
            task TEXT NOT NULL, source TEXT NOT NULL, sample TEXT NOT NULL, input INTEGER,
            cached_input INTEGER, output INTEGER, requests INTEGER, extra INTEGER,
            PRIMARY KEY(task,source,sample)
        );
        CREATE TABLE IF NOT EXISTS user_requests (
            task TEXT NOT NULL, revision INTEGER NOT NULL, original_request TEXT NOT NULL,
            request_hash TEXT NOT NULL, source TEXT NOT NULL, complete INTEGER NOT NULL,
            previous_task TEXT, previous_revision INTEGER, replaces INTEGER NOT NULL DEFAULT 0,
            hard_constraints TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY(task,revision)
        );
    """)
    for column, default in (("delivery_state", "unknown"), ("replay_key", "")):
        if column not in {row[1] for row in connection.execute("PRAGMA table_info(context_ledger)")}:
            with transaction(connection):
                if column not in {row[1] for row in connection.execute("PRAGMA table_info(context_ledger)")}:
                    connection.execute(f"ALTER TABLE context_ledger ADD COLUMN {column} TEXT NOT NULL DEFAULT '{default}'")


def _lease_path(memory, batch):
    return memory.runtime / "context-reservations" / (file_hash(batch) + ".lock")


def _expire_abandoned(memory, session, generation, fixture, cutoff):
    db = memory.state
    batches = db.execute("""SELECT DISTINCT batch FROM context_ledger WHERE session=? AND generation=?
        AND simulated=? AND state='reserved' AND created<?""", (session, generation, fixture, cutoff)).fetchall()
    for (batch,) in batches:
        path = _lease_path(memory, batch)
        if path.exists():
            # The kernel releases this batch's lock when its process dies. A slow
            # output callback keeps it, without blocking unrelated SQLite writers.
            try:
                with process_lock(path, timeout=0):
                    pass
            except Error:
                continue
            path.unlink(missing_ok=True)
        db.execute("UPDATE context_ledger SET state='expired' WHERE batch=? AND state='reserved'", (batch,))


def _turn_cap(db, fixture, session, generation, turn, budget):
    key = "context-budget-v2:" + json_text([fixture, session, generation, turn])
    row = db.execute("SELECT data FROM event_once WHERE key=?", (key,)).fetchone()
    if row:
        return int(row[0])
    # Old keys joined unescaped components with colons. Reuse an old cap only
    # when this exact frame actually reserved (or suppressed) a batch.
    legacy = f"context-budget:{fixture}:{session}:{generation}:{turn}"
    row = db.execute("""SELECT data FROM event_once WHERE key=? AND EXISTS (
        SELECT 1 FROM context_ledger WHERE simulated=? AND session=? AND generation=? AND turn=?)""",
        (legacy, fixture, session, generation, turn)).fetchone()
    cap = int(row[0]) if row else budget
    db.execute("INSERT INTO event_once VALUES (?,?)", (key, str(cap)))
    return cap


def reserve(memory, session, turn, generation, task, source, budget, fragments, *, simulated=False,
            repeat=False, replay_key=None):
    """Reserve a whole batch atomically. Emission is local, delivery is unknown."""
    db = memory.state
    fixture = int(simulated)
    batch = uid()
    clock = time.time()
    chosen = []
    estimated = 0
    duplicates = 0
    insert = """INSERT OR IGNORE INTO context_ledger
        (batch,session,turn,generation,task,source,item,revision,digest,tokens,state,simulated,created,replay_key)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
    # An unkeyed explicit repeat starts a fresh batch but still deduplicates
    # duplicate fragments offered within that batch.
    replay = replay_key or (batch if repeat else "")
    with ExitStack() as leases:
        with transaction(db):
            _expire_abandoned(memory, session, generation, fixture, clock - 90)
            cap = _turn_cap(db, fixture, session, generation, turn, budget)
            used = db.execute("""SELECT COALESCE(SUM(tokens),0) FROM context_ledger
                WHERE session=? AND generation=? AND turn=? AND simulated=? AND state IN ('reserved','emitted')""",
                (session, generation, turn, fixture)).fetchone()[0]
            for item, revision, content, required in sorted(fragments, key=lambda value: not value[3]):
                if not content:
                    continue
                digest = file_hash(content)
                duplicate = db.execute("""SELECT 1 FROM context_ledger
                    WHERE session=? AND generation=? AND simulated=? AND state IN ('reserved','emitted')
                    AND (?=0 OR (turn=? AND replay_key=?))
                    AND ((item=? AND revision=?) OR (digest=? AND item NOT LIKE 'request:%'))
                    AND (item NOT LIKE 'request:%' OR item=?) LIMIT 1""",
                    (session, generation, fixture, int(repeat), turn, replay, item, revision, digest, item)).fetchone()
                if duplicate:
                    duplicates += 1
                    continue
                tokens = weight(content) + (1 if chosen else 0)
                if not required and used + estimated + tokens > cap:
                    continue
                chosen.append(content)
                estimated += tokens
                db.execute(insert, (batch, session, turn, generation, task, source, item, revision,
                                    digest, tokens, "reserved", fixture, clock, replay))
            if not chosen or duplicates:
                db.execute(insert, (batch, session, turn, generation, task, source, "diagnostic", 0,
                                    str(duplicates), 0, "suppressed" if not chosen else "deduplicated",
                                    fixture, clock, replay))
            if chosen:
                path = _lease_path(memory, batch)
                leases.callback(path.unlink, missing_ok=True)
                leases.enter_context(process_lock(path))
        held = leases.pop_all()

    def finalize(success):
        try:
            db.execute("UPDATE context_ledger SET state=? WHERE batch=? AND state='reserved'",
                       ("emitted" if success else "failed", batch))
        finally:
            held.close()

    return {"text": "\n".join(chosen), "estimated_tokens": estimated, "finalize": finalize}


def frame(memory, session):
    row = memory.state.execute("SELECT data FROM event_once WHERE key=?", ("context-frame:" + session,)).fetchone()
    return json.loads(row[0]) if row else {"generation": "initial"}


def save_frame(memory, session, value):
    memory.state.execute("INSERT OR REPLACE INTO event_once VALUES(?,?)", ("context-frame:" + session, json_text(value)))


def prior_task(memory, session, cwd, prompt):
    explicit = TASK_ID.search(prompt)
    if explicit:
        row = memory.state.execute("SELECT * FROM tasks WHERE id=? AND cwd=?", (explicit.group(), cwd)).fetchone()
        if row:
            return dict(row)
    if CONTINUED.search(prompt.strip()):
        row = memory.state.execute("""SELECT * FROM tasks WHERE session=? AND cwd=? AND status NOT IN ('cancelled','failed')
            ORDER BY created DESC, rowid DESC LIMIT 1""", (session, cwd)).fetchone()
        if row:
            return dict(row)
    return None


def select_tier(prompt, parent, session):
    if EXPLICIT.search(prompt):
        return "complex"
    if simple_readonly(prompt):
        return "simple"
    if parent and parent["session"] != session:
        return "handoff"
    if parent:
        return "continuous"
    if len(prompt) >= 350 or prompt.count("\n") >= 5:
        return "complex"
    return "ordinary" if len(prompt) >= 24 else "simple"


def simple_readonly(prompt):
    return (len(prompt) < 90 and READ_ONLY.search(prompt.strip()) is not None
            and not REQUIRED.search(prompt) and not re.search(r"修改|删除|添加|保存|移动|替换|重做|写入|部署|修复", prompt))


def recovery_fragments(memory, task, cap, *, full=True, reader_task=None):
    request_rows = memory.effective_requests(task["id"])
    total = sum(weight(row["original_request"]) + 24 for row in request_rows)
    inline = full and total <= cap
    pieces = []
    for index, row in enumerate(request_rows if inline else ()):
        key = f"request:{row['task']}"
        text = row["original_request"]
        if inline and not row["complete"]:
            text = "记录中的任务摘要（原始来源不完整）：\n" + text
        elif inline:
            text = ("当前用户要求：\n" if index == 0 else "仍需核对的此前要求（当前纠正优先）：\n") + text
        pieces.append((key, row["revision"], text, full))
    if not inline:
        revisions = ",".join(f"{row['task']}:{row['revision']}" for row in request_rows)
        prefix = "继续修改前" if full else "如需复核"
        pieces.append(("request-pointer:" + file_hash(revisions), 0,
                       f"{prefix}读取完整原始要求：python tools/project_memory.py request show {reader_task or task['id']} --effective", full))
    checkpoint = memory.last_checkpoint(task["id"]) or {}
    if checkpoint.get("remaining") or checkpoint.get("next_step"):
        facts = {key: checkpoint[key] for key in ("remaining", "next_step") if checkpoint.get(key)}
        pieces.append(("checkpoint:" + checkpoint["id"], 0, "待办 " + clip(json_text(facts), 210), False))
    return pieces


def read_required(memory, session, generation, requirements):
    pending = [f"{row['task']}:{row['revision']}" for row in requirements]
    key = f"context-read:{session}:{generation}"
    with transaction(memory.state):
        row = memory.state.execute("SELECT data FROM event_once WHERE key=?", (key,)).fetchone()
        if row:
            pending = list(dict.fromkeys([*json.loads(row[0]), *pending]))
        memory.state.execute("INSERT OR REPLACE INTO event_once VALUES(?,?)", (key, json_text(pending)))


def unread_requirements(memory, task):
    generation = frame(memory, task["session"])["generation"]
    row = memory.state.execute("SELECT data FROM event_once WHERE key=?",
                               (f"context-read:{task['session']}:{generation}",)).fetchone()
    if not row:
        return []
    effective = {f"{item['task']}:{item['revision']}" for item in memory.effective_requests(task["id"])}
    result = []
    for token in json.loads(row[0]):
        if token in effective and not memory.state.execute("SELECT 1 FROM event_once WHERE key=?",
            (f"request-read:{task['session']}:{generation}:{token}",)).fetchone():
            result.append(token)
    return result


def note_request_reads(memory, task, rows):
    state = memory.task(task)
    generation = frame(memory, state["session"])["generation"]
    memory.state.executemany("INSERT OR IGNORE INTO event_once VALUES(?, 'issued')",
        ((f"request-read:{state['session']}:{generation}:{row['task']}:{row['revision']}",) for row in rows))


def request_output(memory, task, rows, part=None):
    if part is None and sum(weight(row["original_request"]) for row in rows) <= 2400:
        note_request_reads(memory, task, rows)
        return {"requirements": rows}
    chunks = []
    for row in rows:
        original = row["original_request"]
        pieces = [original[start:start + 1000] for start in range(0, len(original), 1000)]
        chunks.extend((row, index + 1, len(pieces), text) for index, text in enumerate(pieces))
    if part is None:
        return {"parts": len(chunks), "action": "逐段以 --part 1 至末段读取完整要求",
                "requirements": [{key: row[key] for key in ("task", "revision", "request_hash", "complete")} for row in rows]}
    if not 1 <= part <= len(chunks):
        raise Error(f"原始要求分段范围为 1 到 {len(chunks)}")
    row, number, parts, text = chunks[part - 1]
    state = memory.task(task)
    generation = frame(memory, state["session"])["generation"]
    prefix = f"request-part:{state['session']}:{generation}:{row['task']}:{row['revision']}:"
    with transaction(memory.state):
        memory.state.execute("INSERT OR IGNORE INTO event_once VALUES(?, 'issued')", (prefix + str(number),))
        seen = memory.state.execute("SELECT COUNT(*) FROM event_once WHERE substr(key,1,?)=?",
                                    (len(prefix), prefix)).fetchone()[0]
        if seen == parts:
            note_request_reads(memory, task, [row])
    return {"part": part, "parts": len(chunks), "request_task": row["task"], "revision": row["revision"],
            "request_hash": row["request_hash"], "source_complete": row["complete"], "original_request_part": text}


def ingest_usage(memory, task, rows, *, source="codex_exec_jsonl"):
    """Import measured counters only from structured Codex events for one turn."""
    state = memory.task(task)

    def number(value):
        return value if type(value) is int and value >= 0 else None

    accepted = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("type") == "thread.started" and state["agent"] == "codex" and row.get("thread_id") != state["session"]:
            raise Error("Codex 事件所属会话与 XPM 任务不匹配")
        if row.get("type") == "turn.completed":
            if source != "codex_exec_jsonl":
                continue
            data = row.get("usage")
            sample = "turn.completed"
        elif row.get("hook_event_name") == "PostModelRequest":
            if source != "post_model_request":
                continue
            data = row.get("token_usage")
            identity = row.get("request_id") or row.get("event_id")
            if not isinstance(identity, str) or not identity:
                continue
            sample = file_hash(identity)
        else:
            continue
        if not isinstance(data, dict):
            continue
        tokens = [number(data.get(key)) for key in ("input_tokens", "cached_input_tokens", "output_tokens")]
        accepted.append((task, source, sample, *tokens, 1 if source == "post_model_request" else None, None))
    if source == "codex_exec_jsonl" and len(set(accepted)) > 1:
        raise Error("请仅导入这一个轮次的 Codex 事件")
    with transaction(memory.state):
        memory.state.executemany("INSERT OR IGNORE INTO model_usage VALUES(?,?,?,?,?,?,?,?)", accepted)
    return usage_report(memory, task)


def usage_report(memory, task=None, simulated=False):
    state = memory.task(task) if task else {}
    condition = " AND task=?" if task else ""
    values = (int(simulated), task) if task else (int(simulated),)
    inject = memory.state.execute(f"""SELECT COALESCE(SUM(CASE WHEN state='emitted' THEN tokens ELSE 0 END),0),
        COALESCE(SUM(CASE WHEN state IN ('suppressed','deduplicated') THEN CAST(digest AS INTEGER) ELSE 0 END),0),
        COUNT(CASE WHEN state='emitted' THEN 1 END)
        FROM context_ledger WHERE simulated=?{condition}""", values).fetchone()
    tokens = memory.state.execute("""SELECT SUM(input),SUM(cached_input),SUM(output),SUM(requests),SUM(extra),
        COUNT(DISTINCT task),COUNT(DISTINCT CASE WHEN input IS NOT NULL THEN task END)
        FROM model_usage u WHERE (? IS NULL OR task=?) AND (source='codex_exec_jsonl'
        OR NOT EXISTS (SELECT 1 FROM model_usage preferred WHERE preferred.task=u.task AND preferred.source='codex_exec_jsonl'))""",
        (task, task)).fetchone()
    if task:
        timings = memory.state.execute("""SELECT COUNT(*),SUM(ms),AVG(ms) FROM events WHERE simulated=? AND session=?
            AND (turn=? OR turn IN (SELECT turn FROM turn_alias WHERE task=?))""",
            (int(simulated), state["session"], state["turn"], task)).fetchone()
    else:
        timings = memory.state.execute("SELECT COUNT(*),SUM(ms),AVG(ms) FROM events WHERE simulated=?",
                                       (int(simulated),)).fetchone()
    stops = state.get("stop_count") if task else memory.state.execute(
        "SELECT COALESCE(SUM(stop_count),0) FROM tasks").fetchone()[0]
    return {"estimated_emitted_memory_tokens": inject[0], "emitted_fragments": inject[2],
            "confirmed_delivery_tokens": None, "duplicate_fragments": inject[1],
            "model_tokens": dict(zip(("input", "cached_input", "output"), tokens[:3])),
            "measured_turns": tokens[5], "turns_with_input_measurement": tokens[6],
            "observed_model_requests": tokens[3], "extra_model_requests": tokens[4],
            "stop_retries": stops, "technical_verification": state.get("verification_status"),
            "hook_calls": timings[0], "hook_total_ms": timings[1], "hook_average_ms": timings[2],
            "fixture_events": simulated}
