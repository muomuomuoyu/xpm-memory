"""Lightweight Antigravity lifecycle hook adapter (.agents/hooks.json contract)."""
import json
from pathlib import Path
import re
import sys

from .core import Memory
from .governor import frame, reserve
from .search import clip
from .storage import transaction

OPT_OUT = re.compile(
    r"(?:禁止|不要|不得|跳过|关闭).{0,8}(?:写入|保存|登记|持久化).{0,8}(?:记忆|XPM)"
    r"|do not write.{0,16}memory|no memory persistence",
    re.I,
)


def _extract_prompt(payload):
    raw = payload.get("lastUserInput") or ""
    match = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, re.S)
    return (match.group(1) if match else raw).strip()


def _latest_task(memory, conversation_id):
    row = memory.state.execute(
        """SELECT * FROM tasks WHERE agent='antigravity' AND session=?
           ORDER BY created DESC, rowid DESC LIMIT 1""",
        (conversation_id,),
    ).fetchone()
    return dict(row) if row else None


def handle_antigravity_hook(memory, payload):
    event = payload.get("hookEventName", "")
    session = str(payload.get("conversationId") or "").strip()
    if not session:
        return {}
    prompt = _extract_prompt(payload)
    if prompt and OPT_OUT.search(prompt):
        return {}
    cwd = payload.get("cwd") or str(Path.cwd())

    if event in {"SessionStart", "PreInvocation"}:
        existing = _latest_task(memory, session)
        if existing:
            memory.refresh_loaded(session, existing["cwd"])
            parts = memory.pending_invalidations(session)
            if not parts:
                return {}
            gen = frame(memory, session)["generation"]
            turn = str(payload.get("turnId") or existing["turn"])
            batch = reserve(memory, session, turn, gen, existing["id"], f"antigravity_{event.lower()}", 300, parts)
            if not batch["text"]:
                return {}
            batch["finalize"](True)
            return {"injectSteps": [{"systemMessage": {"systemMessage": batch["text"]}}]}
        if not prompt:
            return {}
        goal = clip(prompt.replace("\n", " "), 120)
        state = memory.begin(
            goal,
            agent="antigravity",
            session=session,
            turn="turn-1",
            cwd=cwd,
            budget=650,
            original=prompt,
            request_source=f"antigravity_{event.lower()}",
        )
        hits = state.get("context", {}).get("results", [])[:4]
        fragments = [(h["id"], h["revision"], f"{h['id'][:8]} {h['title']}" +
                      ("" if h.get("verified") else "(用户确认)" if h.get("user_confirmed") else "(未验证)"), False)
                     for h in hits]
        invalidations = memory.pending_invalidations(session)
        gen = frame(memory, session)["generation"]
        batch = reserve(memory, session, "turn-1", gen, state["id"], f"antigravity_{event.lower()}",
                        300, invalidations + fragments)
        if batch["text"]:
            batch["finalize"](True)
        refs = batch["text"] or "无直接命中，请按分类 search"
        inv_text = ""
        msg = (
            f"XPM 已自动登记任务 {state['id']}（检索命中：{refs}）。"
            "先 read <8位前缀> --task " + state["id"] + " 与 sources check；信息充足且来源未变时不重读原始报告。"
            "结束前运行 finish（只读分析写入独立记忆库，不改项目文件）。" + inv_text
        )
        return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}

    if event == "Stop":
        if payload.get("continuationActive") or payload.get("terminationReason") not in (None, "", "NO_TOOL_CALL"):
            return {}
        task = _latest_task(memory, session)
        if not task or task.get("memory_status") == "saved":
            return {}
        once_key = f"agy-stop-nudged:{session}:{task['id']}"
        if memory.state.execute("SELECT 1 FROM event_once WHERE key=?", (once_key,)).fetchone():
            return {}
        with transaction(memory.state):
            memory.state.execute("INSERT OR IGNORE INTO event_once VALUES(?, '1')", (once_key,))
        return {
            "decision": "continue",
            "reason": (
                f"XPM 任务 {task['id']} 尚未归档（只读分析仍需记录记忆，写入独立记忆库不改项目文件）。"
                f"请先运行 python tools/project_memory.py finish {task['id']} "
                '--status completed --summary "<工作摘要>" --tags <标签1,标签2> 后再结束。'
            ),
        }

    return {}


def main():
    raw = sys.stdin.read().strip()
    if not raw:
        print("{}")
        return 0
    try:
        payload = json.loads(raw)
        workspace = Path((payload.get("workspacePaths") or [payload.get("cwd") or "."])[0]).resolve()
        link = workspace / ".codex" / "xpm.json"
        if not link.is_file():
            print("{}")
            return 0
        mem_root = Path(json.loads(link.read_text(encoding="utf-8-sig"))["memory"]).resolve()
        with Memory(mem_root) as memory:
            result = handle_antigravity_hook(memory, payload)
        print(json.dumps(result, ensure_ascii=False))
    except Exception:
        print("{}")
    return 0


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
