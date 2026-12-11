"""Codex lifecycle adapter. Raw prompts and tool outputs are never journaled."""
import hashlib
import json
from pathlib import Path
import re
import shlex
import sqlite3
import sys
import time

from .core import Memory
from .governor import (BUDGETS, EXPLICIT, frame, prior_task, read_required, recovery_fragments,
                       reserve, save_frame, select_tier, simple_readonly, unread_requirements)
from .install import locate
from .persistence import suppressed
from .registry import check_dependencies
from .search import clip, weight
from .storage import Error, atomic, json_text, now, process_lock, safe_text, transaction, uid
from .tasks import TERMINAL

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PreCompact", "PostCompact",
          "Stop", "Interrupt", "SessionEnd", "SubagentStart", "SubagentStop")
LIGHT = {"PreToolUse", "PostToolUse", "Interrupt", "SessionEnd", "PreCompact", "PostCompact"}
PREFIX = "XPM 本轮补全 "
READ_CLI = {"doctor", "status", "stats", "active", "search", "rules", "read", "context", "related",
            "failures", "history", "dedup", "conflicts", "locks", "validate", "sources"}
TASK_CLI = {"finish", "checkpoint", "heartbeat", "claim", "release", "begin", "handoff", "resume", "pause",
            "takeover", "add", "update", "archive", "recover", "dedup", "compact"}
SAFE_TOOLS = {"update_plan", "view_image", "request_user_input", "request_user_input_async",
              "spawn_agent", "wait_agent", "list_agents", "send_message", "wait", "exec", "write_stdin"}
ASSET_SUFFIXES = {".blend", ".blend1", ".blend2", ".unity", ".prefab", ".meta", ".mat",
                  ".fbx", ".asset", ".anim", ".controller"}


def additional(event, text):
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def text_field(event, key):
    raw = event.get(key)
    return safe_text(raw)[:220] if isinstance(raw, str) else ""


def cli_line(project, action):
    path = (Path(project) / "tools" / "project_memory.py").as_posix()
    return f'python "{path}" {action}'


def _tool_input(event):
    value = event.get("tool_input", {})
    return value if isinstance(value, dict) else {}


def _shell_tokens(command):
    if any(char in command for char in (";", "\n", "\r", "|", ">", "<", "&", "$", chr(96), "%")):
        return []
    try:
        return [token[1:-1] if token[:1] in ("'", '"') and token[-1:] == token[:1] else token
                for token in shlex.split(command, posix=False)]
    except ValueError:
        return []


def tool_intent(event, project):
    tool = event.get("tool_name", "")
    data = _tool_input(event)
    command = data.get("command")
    cwd = Path(data.get("workdir") or event["cwd"])
    if tool == "apply_patch" and isinstance(command, str):
        paths = re.findall(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\r?$", command, re.M)
        return "write", [str(cwd / path) for path in paths]
    if tool == "Bash" and isinstance(command, str):
        tokens = _shell_tokens(command)
        if not tokens:
            return "unknown", []
        name = Path(tokens[0]).name.casefold()
        args = tokens[1:]
        if name in {"python", "python.exe", "python3", "py"} and len(args) >= 2:
            candidate = (cwd / args[0]).resolve()
            launcher = (project / "tools" / "project_memory.py").resolve()
            if candidate == launcher:
                if args[1] == "codex":
                    return ("xpm" if args[2:3] in [["status"], ["doctor"], ["audit"], ["test"], ["receipts"],
                                                    ["recover"], ["repair"], ["maintenance"], ["usage"]] else "unknown"), []
                if args[1] in READ_CLI | TASK_CLI | {"run"} or args[1:3] == ["request", "show"]:
                    return "xpm", []
        read_shell = {"rg", "rg.exe", "ls", "pwd", "get-location", "get-content", "get-childitem",
                      "get-item", "test-path", "where.exe", "get-command", "get-filehash", "cat", "dir", "echo",
                      "write-output", "select-string", "type"}
        if name in read_shell and not any(token in {"--pre", "--pre-glob", "--no-config", "-FilterScript"}
                                          or token.startswith(("--pre=", "--hostname-bin=")) for token in args):
            return "read", []
        if name in {"git", "git.exe"} and args and args[0] in {
            "status", "log", "show", "diff", "rev-parse", "ls-files", "ls-tree", "describe",
        } and not any(token in {"--ext-diff", "--output", "--textconv", "--exec"} or
                      token.startswith("--output=") for token in args):
            return "read", []
        return "unknown", []
    if tool in SAFE_TOOLS or re.search(r"(?:^|__)(?:get|read|list|search|find|inspect)(?:_|$)", tool):
        return "read", []
    paths = [value for key, value in data.items() if key in {"path", "file", "file_path", "destination", "source"}
             and isinstance(value, str)]
    return ("write" if paths else "unknown"), [str(cwd / path) for path in paths]


def protected(memory, project, path):
    target = Path(path).resolve()
    return (target.is_relative_to(memory.root) or target.is_relative_to(memory.runtime) or
            target == (project / "tools/project_memory.py").resolve() or
            target == (project / "AGENTS.md").resolve() or
            target.is_relative_to((project / ".codex").resolve()))


def maintenance_path(memory, project, path):
    target = Path(path).resolve()
    return target in {(project / "AGENTS.md").resolve(),
                      (project / ".codex/hooks.json").resolve(),
                      (project / ".codex/hooks/xpm_hook.py").resolve(),
                      (project / "tools/project_memory.py").resolve()} or (
        target.is_relative_to(memory.root / "xpm") and target.suffix == ".py")


def _knowledge(memory, hits, limit=4):
    parts = []
    for category in dict.fromkeys(hit["category"] for hit in hits[:2] if hit["score"] >= 12):
        source = memory.root / ".memory" / "rules" / f"{category}.md"
        if source.is_file():
            rule = source.read_text(encoding="utf-8").strip()
            digest = hashlib.sha256(rule.encode()).hexdigest()
            if weight(rule) > 440:
                rule = f"继续修改前读取完整模块规则：python tools/project_memory.py rules --category {category}"
            parts.append((f"rule:{category}:{digest}", 0, rule, True))
    for hit in hits[:limit]:
        if hit.get("validity") in {"superseded", "deprecated", "conflicted", "source_changed", "source_missing", "review_required", "historical"}:
            continue
        label = ("参考" if hit.get("verified") else "参考(用户确认)" if hit.get("user_confirmed")
                 else "参考(旧版用户陈述)" if hit.get("legacy_user_assertion") else "参考(未验证)")
        line = f"{label} {hit['title']} · {clip(hit['summary'], 115)} · XPM read {hit['id']}"
        parts.append((hit["id"], hit["revision"], line, False))
    return parts


def _issue(memory, session, turn, name, task, budget, parts, simulated, reservations, *,
           repeat=False, replay_key=None, generation=None):
    generation = generation or frame(memory, session)["generation"]
    # Use the generation that supplied the recovery fragments.
    batch = reserve(memory, session, turn, generation, task, name, budget, parts, simulated=simulated,
                    repeat=repeat, replay_key=replay_key)
    if batch["text"]:
        reservations.append(batch["finalize"])
        return additional(name, batch["text"])
    return {}


def _prompt_context(memory, state, request, event_id, simulated, reservations):
    prompt = request["original_request"]
    parent = memory.task(state["parent"]) if state["parent"] else None
    tier = select_tier(prompt, parent, state["session"])
    budget = BUDGETS[tier]
    memory.refresh_loaded(state["session"], state["cwd"])
    hits, _ = memory.retrieve(prompt, task=state["id"], strict=True, project_root=state["cwd"])
    invalidations = memory.pending_invalidations(state["session"])
    parts = invalidations + ([] if simple_readonly(prompt) else _knowledge(memory, hits))
    if tier == "handoff":
        inherited = recovery_fragments(memory, parent, budget - 400, reader_task=state["id"])
        parts = inherited + parts
        requests = memory.effective_requests(parent["id"])
        if sum(weight(row["original_request"]) + 24 for row in requests) > budget - 400:
            generation = frame(memory, state["session"])["generation"]
            read_required(memory, state["session"], generation, requests)
    return _issue(memory, state["session"], state["turn"], "UserPromptSubmit", state["id"], budget, parts,
                  simulated, reservations, repeat=bool(EXPLICIT.search(prompt)),
                  replay_key=event_id or request["request_hash"])


def _compact_key(session, event_id):
    return "compact-event:" + json_text([session, event_id]) if event_id else None


def _save_compaction(memory, session, change, key):
    with transaction(memory.state):
        save_frame(memory, session, change)
        if key:
            memory.state.execute("INSERT OR IGNORE INTO event_once VALUES(?,?)", (key, change["generation"]))


def _handle(memory, event, project, name, session, turn, simulated, reservations):
    state = memory.find_turn(session, turn)
    if name == "UserPromptSubmit":
        prompt = event.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or not turn:
            raise Error("Codex 未提供有效用户任务或轮次 ID")
        continued = re.match(r"^" + PREFIX + r"([a-f0-9-]{36}) ([a-f0-9-]{36})\b", prompt)
        if continued:
            task_id, nonce = continued.groups()
            item = memory.state.execute("SELECT data FROM event_once WHERE key=?", ("stop:" + nonce,)).fetchone()
            if item and item[0] == json_text([session, task_id]):
                original = memory.task(task_id)
                if original["session"] == session:
                    memory.state.execute("INSERT OR IGNORE INTO turn_alias VALUES(?,?,?)", (session, turn, task_id))
                    return {}
        if not state:
            cwd = str(Path(event["cwd"]).resolve())
            parent = prior_task(memory, session, cwd, prompt)
            state = memory.begin(prompt, agent="codex", session=session, turn=turn, cwd=event["cwd"],
                                 parent=parent["id"] if parent else None, original=prompt,
                                 request_source="codex_user_prompt_submit", execute_search=False)
        elif state["memory_status"] != "saved":
            memory.observe_prompt(state["id"], prompt)
        if state["memory_status"] == "saved":
            return {}
        return _prompt_context(memory, state, memory.request(state["id"]),
                               text_field(event, "event_id"), simulated, reservations)
    if name == "SessionStart":
        if memory.pending.exists():
            memory.recover()
        current = [row for row in memory.active(session) if row["agent"] == "codex"]
        if event.get("source") == "compact":
            with process_lock(memory.runtime / "compact.lock"):
                change = frame(memory, session)
                event_id = text_field(event, "event_id")
                key = _compact_key(session, event_id)
                seen = memory.state.execute("SELECT data FROM event_once WHERE key=?", (key,)).fetchone() if key else None
                if seen and seen[0] != change["generation"]:
                    return {}
                latest = state or (current[0] if current else None)
                different_event = bool(event_id and change.get("event_id") and change["event_id"] != event_id)
                different_turn = bool(latest and change.get("task") != latest["id"])
                if not seen and (not change.get("task") or different_event or different_turn):
                    if not latest:
                        return {}
                    change = {"generation": uid(), "task": latest["id"], "turn": latest["turn"],
                              "event_id": event_id, "at": time.time(), "phase": "post"}
                    _save_compaction(memory, session, change, key)
                elif key and not seen:
                    change["event_id"] = event_id
                    _save_compaction(memory, session, change, key)
            task = memory.task(change["task"])
            memory.refresh_loaded(session, task["cwd"])
            budget = BUDGETS["compact"]
            requirements = memory.effective_requests(task["id"])
            parts = recovery_fragments(memory, task, budget - 350)
            if sum(weight(row["original_request"]) + 24 for row in requirements) > budget - 350:
                read_required(memory, session, change["generation"], requirements)
            query = task["goal"]
            hits, _ = memory.retrieve(query, category=None, strict=True, task=None,
                                      branch_override=task["branch"], base_override=task["base_commit"],
                                      project_root=task["cwd"], scope=task.get("context_scope"))
            invalidations = memory.pending_invalidations(session)
            return _issue(memory, session, task["turn"], name, task["id"], budget,
                          invalidations + parts + _knowledge(memory, hits), simulated, reservations,
                          generation=change["generation"])
        if event.get("source") == "resume" and current and current[0]["status"] in {"interrupted", "paused", "blocked"}:
            task = current[0]
            memory.refresh_loaded(session, task["cwd"])
            parts = memory.pending_invalidations(session) + recovery_fragments(memory, task, BUDGETS["startup"], full=False)
            return _issue(memory, session, task["turn"], name, task["id"], BUDGETS["startup"], parts,
                          simulated, reservations)
        return {}
    if name == "PreToolUse":
        intent, paths = tool_intent(event, project)
        if intent in {"read", "xpm"}:
            return {}
        if not state or not state["retrieval"] or state["status"] != "running":
            return deny("XPM 缺少当前轮次的有效检索。运行 status，恢复任务并执行 context 后再写入。")
        if not memory.state.execute("SELECT 1 FROM retrievals WHERE id=? AND task=?",
                                    (state["retrieval"], state["id"])).fetchone():
            return deny("XPM 未找到与当前任务匹配的检索证据。")
        if memory.pending.exists():
            return deny("XPM 尚有记忆事务待恢复，请先运行 recover。")
        pending = unread_requirements(memory, state)
        if pending:
            return deny("继续写入前请读取要求原文。运行 " + cli_line(project, f"request show {state['id']} --effective"))
        if intent == "unknown" or not paths:
            return deny(f"XPM 无法确定工具会改哪些文件。使用 {cli_line(project, 'run ' + state['id'] + ' --resource <路径> -- <程序> <参数>')}，或使用可解析的 apply_patch。")
        reserved = [path for path in paths if protected(memory, project, path)]
        if reserved:
            maintenance = memory.state.execute("SELECT 1 FROM maintenance WHERE session=? AND until_epoch>?",
                                               (session, time.time())).fetchone()
            if not maintenance or any(not maintenance_path(memory, project, path) for path in reserved):
                return deny("该路径由 XPM 维护模式管理。")
        call = text_field(event, "tool_use_id")
        before = _stats(paths)
        try:
            changed = memory.begin_tool(state["id"], call, text_field(event, "tool_name"), paths, {"before": before})
        except Error as exc:
            return deny(str(exc))
        if changed and any(Path(path).suffix.lower() in ASSET_SUFFIXES for path in paths):
            memory.checkpoint(state["id"], {"trigger": "before-asset-write", "needs_review": True})
        return {}
    if name == "PostToolUse" and state:
        call = text_field(event, "tool_use_id")
        if not call:
            return {}
        prior = memory.state.execute("SELECT * FROM evidence WHERE task=? AND call=?", (state["id"], call)).fetchone()
        if prior and prior["status"] != "running":
            return {}
        if prior:
            paths = json.loads(prior["paths"])
        else:
            intent, declared = tool_intent(event, project)
            paths = declared if intent == "write" else []
        detail = json.loads(prior["detail"]) if prior else {}
        detail["after"] = _stats(paths)
        detail["changed"] = [path for path in paths if detail.get("before", {}).get(path) != detail["after"].get(path)]
        response = event.get("tool_response")
        reported = re.search(r"(?im)^(?:Process exited with code|Exit code:)\s*(-?\d+)\s*$", response[:1500]) if isinstance(response, str) else None
        response = response if isinstance(response, dict) else {}
        exit_code = response.get("exit_code", response.get("exitCode"))
        if exit_code is None and reported:
            exit_code = int(reported.group(1))
        detail["exit_code"] = exit_code if isinstance(exit_code, int) else None
        error = response.get("is_error", response.get("isError"))
        status = ("failed" if error is True or isinstance(exit_code, int) and exit_code != 0 else
                  "succeeded" if exit_code == 0 or error is False else "returned")
        memory.state.execute("""INSERT INTO evidence VALUES(?,?,?,?,?,?,?) ON CONFLICT(task,call) DO UPDATE SET
            time=excluded.time,status=excluded.status,detail=excluded.detail WHERE evidence.status='running'""",
            (state["id"], call, text_field(event, "tool_name"), now(), status, json_text(paths), json_text(detail)))
        count = memory.state.execute("SELECT COUNT(*) FROM evidence WHERE task=?", (state["id"],)).fetchone()[0]
        if paths or status == "failed" or prior and count % 12 == 0:
            memory.checkpoint(state["id"], {"trigger": "tool-evidence", "needs_review": True})
        return {}
    if name in {"PreCompact", "PostCompact"} and not state:
        active = [item for item in memory.active(session) if item["agent"] == "codex"]
        state = active[0] if active else None
    if name == "PreCompact" and state:
        event_id = text_field(event, "event_id")
        with process_lock(memory.runtime / "compact.lock"):
            last = frame(memory, session)
            key = _compact_key(session, event_id)
            if key and memory.state.execute("SELECT 1 FROM event_once WHERE key=?", (key,)).fetchone():
                return {}
            if last.get("task") == state["id"] and (
                    (bool(event_id) and last.get("event_id") == event_id) or
                    (not event_id and last.get("phase") == "pre" and time.time() - last["at"] < 90)):
                return {}
            with process_lock(memory.runtime / "lifecycle.lock"):
                current = memory.task(state["id"])
                if current["status"] not in TERMINAL and current["memory_status"] != "saved" and not memory.receipt(current["id"]):
                    memory.checkpoint(current["id"], {"trigger": "pre-compact", "needs_review": True})
            _save_compaction(memory, session, {"generation": uid(), "task": state["id"], "turn": turn,
                                               "event_id": event_id, "phase": "pre", "at": time.time()}, key)
        return {}
    if name == "PostCompact" and state:
        with process_lock(memory.runtime / "compact.lock"):
            last = frame(memory, session)
            if last.get("task") == state["id"] and last.get("phase") == "pre":
                event_id = text_field(event, "event_id")
                if not event_id or not last.get("event_id") or last["event_id"] == event_id:
                    key = _compact_key(session, event_id)
                    seen = memory.state.execute("SELECT data FROM event_once WHERE key=?", (key,)).fetchone() if key else None
                    if not seen or seen[0] == last["generation"]:
                        _save_compaction(memory, session, {**last, "phase": "post",
                                          "event_id": event_id or last.get("event_id")}, key)
        return {}
    if name == "Stop":
        if not state:
            return {"systemMessage": "XPM 当前轮次没有登记，请检查 Hook 授权与执行记录。"}
        return _stop(memory, state, event, project)
    if name == "Interrupt" and state and state["status"] == "running":
        memory.checkpoint(state["id"], {"trigger": "interrupt", "needs_review": True})
        memory.transition(state["id"], "interrupted")
        return {}
    if name == "SessionEnd":
        for task in memory.active(session):
            if task["status"] == "running" and task["agent"] == "codex" and task["memory_status"] != "saved":
                memory.checkpoint(task["id"], {"trigger": "session-end", "needs_review": True})
                memory.transition(task["id"], "interrupted")
        return {}
    if name in {"SubagentStart", "SubagentStop"} and state:
        agent = text_field(event, "agent_id")
        if not agent:
            return {}
        status = "running" if name == "SubagentStart" else "reported"
        row = memory.state.execute("SELECT status FROM subagents WHERE id=? AND parent=?", (agent, state["id"])).fetchone()
        memory.state.execute("""INSERT INTO subagents VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE
            SET status=excluded.status,time=excluded.time WHERE subagents.parent=excluded.parent AND
            (subagents.status='running' OR excluded.status='reported')""",
            (agent, state["id"], session, turn, text_field(event, "agent_type"), status, now()))
        if name == "SubagentStart":
            return {}
        if not row or row[0] != "reported":
            message = event.get("last_assistant_message")
            report = clip(safe_text(message), 750) if isinstance(message, str) else ""
            memory.checkpoint(state["id"], {"trigger": "subagent-stop", "subagent": agent,
                                            "reported_summary": report, "needs_review": True})
    return {}


def _stats(paths):
    stats = {}
    for path in paths:
        try:
            stat = Path(path).stat()
            stats[path] = [stat.st_size, stat.st_mtime_ns]
        except OSError:
            stats[path] = None
    return stats


def _stop(memory, state, event, project):
    task = state["id"]
    if memory.pending.exists():
        memory.recover()
    if memory.verify_receipt(task):
        return {}
    checkpoint = memory.last_checkpoint(task) or {}
    message = event.get("last_assistant_message")
    summary = safe_text(message).strip() if isinstance(message, str) else ""
    evidence = memory.evidence(task, 100)
    if (state["status"] not in {"interrupted", "cancelled"} and state["retrieval"] and
            (len(summary) >= 12 or checkpoint.get("completed")) and
            not memory.state.execute("SELECT 1 FROM evidence WHERE task=? AND status='running' LIMIT 1", (task,)).fetchone()):
        changes = sorted({path for row in evidence for path in row["detail"].get("changed", [])})
        if not summary:
            summary = "按已保存的检查点归档本轮工作。"
        title = " ".join(state["goal"].split())
        memory.finish(task, {
            "title": "归档 " + title[:95], "summary": clip(summary, 360),
            "status": "awaiting_review" if changes and state["status"] == "running" else state["status"],
            "tags": ["Codex", "任务记录"],
            "executed": checkpoint.get("completed") or ["归档已有回复和工具证据"],
            "affected_files": changes,
            "tests": checkpoint.get("verification", "无独立技术验证记录"),
            "failures": [{"tool": row["tool"], "exit_code": row["detail"].get("exit_code")} for row in evidence
                         if row["status"] == "failed"],
            "remaining": checkpoint.get("remaining", []), "next_step": checkpoint.get("next_step", ""),
            "body": "助手已生成的结果摘要（工作陈述）\n" + clip(summary, 1200),
            "artifact_status": "modified" if changes else state["artifact_status"],
        }, automatic=True)
        return {}
    event_id = text_field(event, "event_id")
    event_key = f"stop-event:{state['session']}:{task}:{event_id}" if event_id else None
    active = event.get("stop_hook_active") is True
    fingerprint = hashlib.sha256(message.encode("utf-8")).hexdigest() if isinstance(message, str) else None
    replay_key = f"stop-replay:{state['session']}:{task}:{active}:{fingerprint}" if fingerprint else None
    fallback = False
    with transaction(memory.state):
        if event_key:
            seen = memory.state.execute("SELECT data FROM event_once WHERE key=?", (event_key,)).fetchone()
            if seen:
                return json.loads(seen[0])
        if replay_key:
            seen = memory.state.execute("SELECT data FROM event_once WHERE key=?", (replay_key,)).fetchone()
            if seen:
                recorded = json.loads(seen[0])
                if time.time() - recorded["at"] <= 1:
                    return recorded["result"]
        current = memory.task(task)
        if current["status"] in {"interrupted", "cancelled"} or current["stop_count"] >= 2:
            fallback = current["memory_status"] != "recovery"
            memory.state.execute("UPDATE tasks SET memory_status='recovery' WHERE id=?", (task,))
            result = {"systemMessage": f"XPM 未保存正式记忆。请恢复任务 {task}，它保留了最后一次有效检查点。"}
        else:
            nonce = uid()
            memory.state.execute("INSERT INTO event_once VALUES(?,?)", ("stop:" + nonce, json_text([state["session"], task])))
            memory.state.execute("UPDATE tasks SET stop_count=stop_count+1 WHERE id=?", (task,))
            command = cli_line(project, f"finish {task} --file <JSON>")
            retry = current["stop_count"] + 1
            if active and current["stop_count"] == 0:
                retry = 2
                memory.state.execute("UPDATE tasks SET stop_count=2 WHERE id=?", (task,))
            result = {"decision": "block", "reason": f"{PREFIX}{task} {nonce}\n"
                f"缺少可信本轮结果。第 {retry}/2 次补全：{command}（字段说明见 finish --help）。"}
        if event_key:
            memory.state.execute("INSERT INTO event_once VALUES(?,?)", (event_key, json_text(result)))
        if replay_key:
            memory.state.execute("INSERT OR REPLACE INTO event_once VALUES(?,?)",
                                 (replay_key, json_text({"at": time.time(), "result": result})))
    if fallback:
        memory.checkpoint(task, {"trigger": "stop-retries-exhausted", "needs_review": True,
                                 "stop_hook_active": event.get("stop_hook_active") is True})
    return result


def config_identity(project):
    try:
        return hashlib.sha256((Path(project) / ".codex/hooks.json").read_bytes()).hexdigest()
    except OSError:
        return ""


def _suppressed(root, event):
    prompt = event.get("prompt") if event.get("hook_event_name") == "UserPromptSubmit" else None
    return suppressed(root, "codex", event.get("session_id"), event.get("turn_id"), prompt)


def dispatch(memory, event, project=None, simulated=False, emit=None):
    if _suppressed(memory.root, event):
        if emit:
            emit({})
        return {}
    return _dispatch_allowed(memory, event, project, simulated=simulated, emit=emit)


def _dispatch_allowed(memory, event, project, *, simulated, emit):
    started = time.perf_counter()
    name = event.get("hook_event_name")
    if name not in EVENTS:
        raise Error("未知 Codex Hook 事件")
    session, turn = text_field(event, "session_id"), text_field(event, "turn_id")
    if not session:
        raise Error("Codex Hook 缺少会话 ID")
    project = Path(project or event["cwd"]).resolve()
    outcome = "ok"
    reservations = []
    try:
        result = _handle(memory, event, project, name, session, turn, simulated, reservations)
        if result.get("decision") == "block":
            outcome = "blocked"
        elif result.get("hookSpecificOutput", {}).get("permissionDecision") == "deny":
            outcome = "denied"
        elif "systemMessage" in result:
            outcome = "notice"
    except (Error, OSError, sqlite3.Error, ValueError, KeyError) as exc:
        outcome = "error"
        reason = "XPM 进入恢复状态。请运行 codex doctor 或 recover。 " + safe_text(str(exc))[:220]
        if name == "PreToolUse":
            result = deny(reason)
        elif name == "UserPromptSubmit":
            result = {"decision": "block", "reason": reason}
        else:
            result = {"systemMessage": reason}
    try:
        marker = text_field(event, "source") or text_field(event, "trigger")
        memory.state.execute("""INSERT INTO events(session,turn,event,simulated,time,outcome,ms,marker,project,definition)
            VALUES(?,?,?,?,?,?,?,?,?,?)""", (session, turn, name, int(simulated), now(), outcome,
                                         (time.perf_counter() - started) * 1000, marker,
                                         str(project), config_identity(project)))
        if emit:
            emit(result)
    except BaseException:
        for finalize in reservations:
            finalize(False)
        raise
    else:
        for finalize in reservations:
            finalize(outcome == "ok" and (simulated or emit is not None))
    return result


def entry(root, project, simulated=False):
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    event = {}
    try:
        event = json.loads(sys.stdin.read())
        if not isinstance(event, dict):
            raise Error("Hook JSON 必须为对象")
        cwd = Path(event["cwd"]).resolve()
        try:
            associated, detected_project = locate(cwd)
        except Error:
            if not simulated or not cwd.is_relative_to(project):
                print("{}")
                return
        else:
            if associated != root.resolve():
                print("{}")
                return
            project = detected_project
        name = event.get("hook_event_name")
        if _suppressed(root, event):
            print("{}")
            return
        with Memory(root, needs_index=name not in LIGHT) as memory:
            _dispatch_allowed(memory, event, project, simulated=simulated,
                              emit=lambda result: print(json_text(result), flush=True))
        return
    except (Error, OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        warning = "XPM Hook 无法完成。请运行 codex doctor。 " + safe_text(str(exc))[:180]
        try:
            config = json.loads((root / ".memory/CONFIG.json").read_text(encoding="utf-8"))
            path = Path(config["runtime"]) / "emergency" / (uid() + ".json")
            keys = ("hook_event_name", "session_id", "turn_id")
            atomic(path, json_text({"time": now(), "event": {key: text_field(event, key) for key in keys}
                                   if isinstance(event, dict) else {}, "warning": warning}))
        except Exception:
            pass
        name = event.get("hook_event_name") if isinstance(event, dict) else None
        if name == "PreToolUse":
            result = deny(warning)
        elif name == "UserPromptSubmit":
            result = {"decision": "block", "reason": warning}
        else:
            result = {"systemMessage": warning}
    print(json_text(result))
