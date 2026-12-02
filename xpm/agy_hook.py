"""Lightweight Antigravity lifecycle hook adapter (.agents/hooks.json contract)."""
import json
from pathlib import Path
import re
import sqlite3
import sys

from .core import Memory
from .governor import frame, reserve
from .install import locate
from .persistence import OPT_OUT, suppressed
from .search import clip
from .storage import Error, file_hash, process_lock, safe_text, transaction, uid

START = {"SessionStart", "PreInvocation"}
EVENTS = START | {"Stop"}


def _extract_prompt(payload):
    raw = payload.get("lastUserInput")
    if not isinstance(raw, str):
        return ""
    match = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, re.S)
    return (match.group(1) if match else raw).strip()


def _suppressed(root, payload):
    prompt = _extract_prompt(payload)
    if payload.get("hookEventName") not in START and not OPT_OUT.search(prompt):
        # A stale Stop payload must not opt a suppressed session back in.
        prompt = None
    return suppressed(root, "antigravity", payload.get("conversationId"), payload.get("turnId"), prompt)


def _workspace(payload, memory_root=None):
    """Match the client's workspace to a project link, never infer authority from an unrelated cwd."""
    cwd = payload.get("cwd")
    cwd = Path(cwd).resolve() if isinstance(cwd, str) and cwd else None
    paths = payload.get("workspacePaths")
    if not isinstance(paths, list) or not paths:
        paths = [cwd or Path.cwd()]
    matches = set()
    for path in paths:
        if not isinstance(path, (str, Path)) or not path:
            continue
        try:
            root, project = locate(path)
        except (Error, OSError, ValueError):
            continue
        if project != root and project.is_dir() and (memory_root is None or root == memory_root):
            matches.add((root, project))
    if len(matches) == 1:
        return matches.pop()
    if cwd:
        containing = [match for match in matches if cwd.is_relative_to(match[1])]
        if containing:
            return max(containing, key=lambda match: len(match[1].parts))
    return None


def _task(memory, session, turn=None):
    query = "SELECT * FROM tasks WHERE agent='antigravity' AND session=?"
    params = [session]
    if turn:
        query += " AND turn=?"
        params.append(turn)
    row = memory.state.execute(query + " ORDER BY created DESC,rowid DESC LIMIT 1", params).fetchone()
    return dict(row) if row else None


def _seen_prompt(memory, task, prompt):
    return memory.state.execute("SELECT 1 FROM user_requests WHERE task=? AND request_hash=?",
                                (task, file_hash(safe_text(prompt)))).fetchone() is not None


def _handle(memory, project, payload, session, reservations):
    event = payload.get("hookEventName")
    turn = payload.get("turnId")
    turn = safe_text(turn) if isinstance(turn, str) and turn else None
    latest = _task(memory, session)
    task = _task(memory, session, turn) if turn else latest
    if event == "Stop":
        if (payload.get("continuationActive") or payload.get("terminationReason") not in (None, "", "NO_TOOL_CALL")
                or not task or task["memory_status"] == "saved"):
            return {}
        once_key = f"agy-stop-nudged:{session}:{task['id']}"
        if not memory.state.execute("INSERT OR IGNORE INTO event_once VALUES(?, '1')", (once_key,)).rowcount:
            return {}
        return {"decision": "continue", "reason":
                f"XPM 任务 {task['id']} 尚未归档。请先运行 python tools/project_memory.py finish {task['id']} "
                '--status completed --summary "<工作摘要>" --tags <标签1,标签2> 后再结束。'}

    prompt = _extract_prompt(payload)
    source = f"antigravity_{event.lower()}"
    if not task and turn and latest and prompt and latest["memory_status"] != "saved":
        # SessionStart may precede the first native turn ID. Join the matching
        # initial request without mutating any previously archived receipt.
        synthetic = latest["turn"].startswith("xpm-local-") or latest["turn"] == "turn-1"
        known_native = memory.state.execute("SELECT 1 FROM event_once WHERE key=?",
                                            ("agy-native:" + latest["id"],)).fetchone()
        if synthetic and not known_native and _seen_prompt(memory, latest["id"], prompt):
            with process_lock(memory.runtime / "lifecycle.lock"), transaction(memory.state):
                updated = memory.state.execute("""UPDATE tasks SET turn=? WHERE id=? AND memory_status!='saved'
                    AND NOT EXISTS (SELECT 1 FROM receipts WHERE task=tasks.id)""", (turn, latest["id"]))
                if updated.rowcount:
                    memory.state.execute("INSERT INTO event_once VALUES(?, '1')", ("agy-native:" + latest["id"],))
            task = _task(memory, session, turn)
    if not prompt and not task:
        task = latest
    if task and task["memory_status"] == "saved" and not turn and prompt and not _seen_prompt(memory, task["id"], prompt):
        task = None
    if task:
        if prompt and task["memory_status"] != "saved":
            memory.observe_prompt(task["id"], prompt, source=source)
        memory.refresh_loaded(session, project)
        parts = memory.pending_invalidations(session)
        if not parts:
            return {}
        batch = reserve(memory, session, turn or task["turn"], frame(memory, session)["generation"],
                        task["id"], source, 300, parts)
        if not batch["text"]:
            return {}
        reservations.append(batch["finalize"])
        return {"injectSteps": [{"systemMessage": {"systemMessage": batch["text"]}}]}
    if not prompt:
        return {}
    state = memory.begin(clip(prompt.replace("\n", " "), 120), agent="antigravity", session=session,
                         turn=turn or ("xpm-local-" + uid()), cwd=project,
                         budget=650, original=prompt, request_source=source)
    if turn and (turn.startswith("xpm-local-") or turn == "turn-1"):
        memory.state.execute("INSERT OR IGNORE INTO event_once VALUES(?, '1')", ("agy-native:" + state["id"],))
    hits = state.get("context", {}).get("results", [])[:4]
    fragments = [(h["id"], h["revision"], f"{h['id'][:8]} {h['title']}" +
                  ("" if h.get("verified") else "(用户确认)" if h.get("user_confirmed") else "(未验证)"), False)
                 for h in hits]
    batch = reserve(memory, session, state["turn"], frame(memory, session)["generation"],
                    state["id"], source, 300, memory.pending_invalidations(session) + fragments)
    if batch["text"]:
        reservations.append(batch["finalize"])
    refs = batch["text"] or "无直接命中，请按分类 search"
    msg = (f"XPM 已自动登记任务 {state['id']}（检索命中：{refs}）。"
           f"先 read <8位前缀> --task {state['id']} 与 sources check；信息充足且来源未变时不重读原始报告。"
           "结束前运行 finish（只读分析写入独立记忆库，不改项目文件）。")
    return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}


def handle_antigravity_hook(memory, payload, *, emit=None):
    if _suppressed(memory.root, payload):
        if emit:
            emit({})
        return {}
    match = _workspace(payload, memory.root)
    return _dispatch_allowed(memory, match[1] if match else None, payload, emit=emit)


def _dispatch_allowed(memory, project, payload, *, emit):
    session = payload.get("conversationId")
    reservations = []
    try:
        event = payload.get("hookEventName")
        if not isinstance(session, str) or not session.strip() or event not in EVENTS or (event in START and project is None):
            result = {}
        else:
            session = safe_text(session.strip())
            with process_lock(memory.runtime / ("agy-" + file_hash(session) + ".lock")):
                result = _handle(memory, project, payload, session, reservations)
        if emit:
            emit(result)
    except BaseException:
        for finalize in reservations:
            finalize(False)
        raise
    for finalize in reservations:
        finalize(True)
    return result


def main():
    def emit(result):
        print(json.dumps(result, ensure_ascii=False), flush=True)

    try:
        payload = json.loads(sys.stdin.read())
        match = _workspace(payload)
        if match:
            root, project = match
            if not _suppressed(root, payload):
                with Memory(root) as memory:
                    _dispatch_allowed(memory, project, payload, emit=emit)
                return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, sqlite3.Error) as exc:
        print("XPM Antigravity hook: " + safe_text(str(exc))[:180], file=sys.stderr)
    emit({})
    return 0


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
