"""XPM (Cross-AI Project Memory) command line."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from .core import Memory
from .governor import ingest_usage, request_output, usage_report
from .hooks import EVENTS, config_identity, protected
from .install import configure_hooks, initialize, link, locate
from .migrate import migrate_v1_to_v2
from .native import hook_listing
from .registry import (check_dependencies, check_referenced_sources, link_source_memory, list_sources,
                       registry_stats, scan_doc_sources)
from .storage import Error, git, git_value, json_text, now, reject_sensitive, safe_text, transaction, uid
from .verify import (approve_policy, claim_fingerprint, compute_policy_hash, get_evidence, is_evidence_current,
                     list_evidence, load_verification_policy, record_user_confirmation, run_verification)
from .operator import enroll_operator, prompt_passphrase


def make_parser():
    parser = argparse.ArgumentParser(description="XPM: Cross-AI Project Memory & Context Governor")
    parser.add_argument("--memory", type=Path, help="指定共享工作区")
    parser.add_argument("--project", type=Path, help="指定项目目录")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    parser.add_argument("--quiet", action="store_true", help="成功时保持安静")
    parser.add_argument("--debug", action="store_true", help="显示调试跟踪")
    commands = parser.add_subparsers(dest="action", required=True)

    init = commands.add_parser("init", help="初始化或复用专用记忆工作区")
    init.add_argument("worktree", type=Path)
    init.add_argument("--source-repo", type=Path)
    init.add_argument("--runtime", type=Path)
    init.add_argument("--link-project", type=Path)
    init.add_argument("--name", help="项目名称（默认 XPM Project）")
    init.add_argument("--profile", default="software", help="内置分类模板：software / gamedev")
    init.add_argument("--categories-file", type=Path, help="自定义分类 JSON 文件路径（优先级高于 --profile）")
    associate = commands.add_parser("link", help="显式关联项目")
    associate.add_argument("path", type=Path)
    associate.add_argument("--shared-git-config", action="store_true")
    associate.add_argument("--without-agents", action="store_true")
    commands.add_parser("doctor", help="检查项目、Git 和 SQLite")
    commands.add_parser("status", help="显示运行状态")
    rebuild = commands.add_parser("rebuild", help="重建可丢弃的索引")
    rebuild.add_argument("--damaged", action="store_true")
    commands.add_parser("validate", help="验证 Markdown 与索引")
    commands.add_parser("stats", help="统计记忆与索引能力")
    commands.add_parser("compact", help="建议合并相近的正式知识")

    for name in ("search", "failures", "context"):
        sub = commands.add_parser(name, help="检索本地记忆")
        sub.add_argument("query", nargs="?")
        sub.add_argument("--category")
        sub.add_argument("--scope", default=None)
        sub.add_argument("--provenance", default=None)
        sub.add_argument("--task")
        sub.add_argument("--limit", type=int, default=8)
        sub.add_argument("--candidates", type=int, default=20)
        sub.add_argument("--history", action="store_true")
        if name == "context":
            sub.add_argument("--budget", type=int, default=800)
    rules = commands.add_parser("rules", help="读取强制规则")
    rules.add_argument("--category")
    for name in ("read", "related", "history", "archive"):
        sub = commands.add_parser(name, help="按 ID 操作记忆")
        if name == "read":
            sub.add_argument("id", nargs="+", help="记忆 ID 或 6 位以上唯一前缀（建议 8 位），可传多个")
            sub.add_argument("--task")
            sub.add_argument("--repeat", action="store_true")
        else:
            sub.add_argument("id")
        if name == "archive":
            sub.add_argument("--revision", type=int, required=True)

    begin = commands.add_parser("begin", help="登记任务并执行第一次检索")
    begin.add_argument("goal")
    for flag in ("agent", "session", "turn", "instance", "parent", "category"):
        begin.add_argument("--" + flag)
    begin.add_argument("--scope", help="保存任务默认检索范围，关联的新轮次默认继承")
    begin.add_argument("--budget", type=int, default=800)
    begin.add_argument("--pid", type=int)
    begin.add_argument("--request-file", type=Path, help="完整用户原话，使用 UTF-8 文件")
    requests = commands.add_parser("request", help="读取原始要求或追加修订")
    request_actions = requests.add_subparsers(dest="request_action", required=True)
    show = request_actions.add_parser("show")
    show.add_argument("task")
    show.add_argument("--effective", action="store_true", help="同时读取相关轮次保留的要求")
    show.add_argument("--revision", type=int)
    show.add_argument("--part", type=int, help="读取清单指定的一段完整原文")
    revise = request_actions.add_parser("revise")
    revise.add_argument("task")
    revise.add_argument("--file", type=Path, required=True)
    revise.add_argument("--replaces", action="store_true", help="明确以新要求替代整份旧要求")
    for name in ("checkpoint", "finish", "handoff", "pause", "resume", "heartbeat", "takeover", "claim", "release", "run"):
        help_text = "归档任务，示例：finish <task> --status completed --summary \"工作摘要\" --tags 标签1,标签2" if name == "finish" else "操作任务及资源"
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("task")
        if name in {"checkpoint", "finish", "handoff"}:
            doc_args(sub)
        if name == "finish":
            sub.add_argument("--status", help="任务状态，如 completed / failed / interrupted / paused")
            sub.add_argument("--title", help="归档标题（省略时自动取摘要前 120 字符）")
            sub.add_argument("--summary", help="实际工作摘要（至少 6 个字符）")
            sub.add_argument("--tags", help="逗号分隔标签，如 architecture,api")
            sub.add_argument("--tests", help="验证结果说明")
            sub.add_argument("--failures", help="实际错误（逗号分隔；无错误时传空字符串）")
            sub.add_argument("--next-step", help="下一步建议")
            sub.add_argument("--remaining", help="未完成事项（逗号分隔）")
            sub.add_argument("--affected-files", help="受影响文件（逗号分隔）")
            sub.add_argument("--executed", help="实际执行内容（省略时同 summary）")
            sub.add_argument("--evidence-ids", help="验证证据 ID（逗号分隔）")
        if name == "checkpoint":
            sub.add_argument("--remaining", help="未完成事项（逗号分隔）")
            sub.add_argument("--next-step", help="下一步建议")
            sub.add_argument("--completed", help="已完成事项（逗号分隔）")
        if name == "handoff":
            sub.add_argument("--inspect", action="store_true")
        if name == "pause":
            sub.add_argument("--status", default="paused", choices=["paused", "blocked", "awaiting_user", "interrupted"])
        if name == "resume":
            sub.add_argument("--inspect", action="store_true")
        if name == "takeover":
            sub.add_argument("--agent", required=True)
            sub.add_argument("--session", required=True)
            sub.add_argument("--reason", required=True)
            sub.add_argument("--confirm-stopped", action="store_true")
        if name in {"claim", "release"}:
            sub.add_argument("paths", nargs="+" if name == "claim" else "*")
            sub.add_argument("--kind", default="file", choices=("file", "directory", "blender", "blender-object",
                    "unity-scene", "unity-prefab", "unity-script", "unity-material", "subsystem", "knowledge"))
            if name == "claim":
                sub.add_argument("--mode", choices=("read", "write"), default="write")
                sub.add_argument("--directory", action="store_true")
        if name == "run":
            sub.add_argument("--resource", action="append", required=True)
            sub.add_argument("--directory", action="store_true")
    commands.add_parser("active", help="列出活动任务")
    locks = commands.add_parser("locks", help="列出资源占用")
    locks.add_argument("--task")
    for name in ("add", "update", "dedup"):
        sub = commands.add_parser(name, help="维护正式知识")
        doc_args(sub)
        if name == "update":
            sub.add_argument("id")
            sub.add_argument("--revision", type=int, required=True)
    commands.add_parser("conflicts", help="列出知识冲突")
    recover = commands.add_parser("recover", help="恢复记忆事务或列出任务")
    recover.add_argument("--task")
    recover.add_argument("--confirm-stopped", action="store_true")
    sources = commands.add_parser("sources", help="轻量原始资料指纹核对与增量登记")
    source_actions = sources.add_subparsers(dest="sources_action", required=True)
    src_check = source_actions.add_parser("check")
    src_check.add_argument("target", nargs="?")
    src_check.add_argument("--apply", action="store_true")
    src_check.add_argument("--verify-binary", action="store_true")
    src_scan = source_actions.add_parser("scan")
    src_scan.add_argument("root", type=Path)
    src_scan.add_argument("--apply", action="store_true")
    src_list = source_actions.add_parser("list")
    src_list.add_argument("--scope")
    src_list.add_argument("--status")
    src_list.add_argument("--limit", type=int, default=200)
    src_link = source_actions.add_parser("link")
    src_link.add_argument("target")
    src_link.add_argument("memory_id")
    src_link.add_argument("--status", default="imported")
    source_actions.add_parser("stats")
    src_deps = source_actions.add_parser("deps")
    src_deps.add_argument("target", nargs="?")
    src_deps.add_argument("--apply", action="store_true")
    src_deps.add_argument("--verify-binary", action="store_true")

    verify_cmd = commands.add_parser("verify", help="确定性技术验收与证据账本")
    verify_actions = verify_cmd.add_subparsers(dest="verify_action", required=True)
    v_approve = verify_actions.add_parser("approve", help="Human operator approves exact policy contents")
    v_approve.add_argument("policy_id")
    v_claim = verify_actions.add_parser("claim-hash", help="Print exact claim fingerprint for operator review")
    v_claim.add_argument("id")
    v_run = verify_actions.add_parser("run")
    v_run.add_argument("policy_id")
    v_run.add_argument("--task", default="")
    v_list = verify_actions.add_parser("list")
    v_list.add_argument("--task")
    v_check = verify_actions.add_parser("check")
    v_check.add_argument("evidence_id")

    promote_cmd = commands.add_parser("promote", help="基于验证证据晋升正式知识")
    promote_cmd.add_argument("id")
    promote_cmd.add_argument("--revision", type=int, required=True)
    promote_cmd.add_argument("--evidence", required=True, help="逗号分隔的验证证据 ID")

    confirm_cmd = commands.add_parser("confirm", help="记录可信用户或视觉验收确认")
    confirm_cmd.add_argument("target_type", choices=("task_visual", "task_user", "memory_user"))
    confirm_cmd.add_argument("target_id")
    confirm_cmd.add_argument("--kind", required=True, choices=("visual_accepted", "user_approved"))
    confirm_cmd.add_argument("--hash", default="")
    confirm_cmd.add_argument("--by", default="operator")
    confirm_cmd.add_argument("--path", action="append", default=[], help="Artifact path to bind confirmation; repeat as needed")
    operator_cmd = commands.add_parser("operator", help="Human-controlled local approval authority")
    operator_cmd.add_subparsers(dest="operator_action", required=True).add_parser("init")

    migrate_cmd = commands.add_parser("migrate", help="将 v1 记忆库安全迁移至 v2")
    migrate_cmd.add_argument("--project-root", type=Path, help="关联项目目录（用于建立依赖快照）")
    codex = commands.add_parser("codex", help="管理 Codex 项目 Hooks")
    nested = codex.add_subparsers(dest="codex_action", required=True)
    for name in ("install", "uninstall", "doctor", "status", "audit", "test", "repair", "receipts", "recover", "maintenance", "usage"):
        sub = nested.add_parser(name)
        if name in {"audit", "maintenance"}:
            sub.add_argument("--session")
        if name == "audit":
            sub.add_argument("--task")
        if name == "usage":
            sub.add_argument("--task")
            sub.add_argument("--events", type=Path, help="导入属于该任务的 Codex exec --json 事件")
        if name in {"receipts", "recover"}:
            sub.add_argument("--task")
        if name == "recover":
            sub.add_argument("--confirm-stopped", action="store_true")
        if name == "maintenance":
            sub.add_argument("operation", choices=("enter", "exit", "status"))
            sub.add_argument("--reason")
            sub.add_argument("--minutes", type=int, default=15)
    return parser


def doc_args(parser):
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--file", type=Path, help="UTF-8 JSON 文件")
    source.add_argument("--data", help="JSON 对象")
    source.add_argument("--stdin", action="store_true", help="从标准输入读取 JSON")


def payload(args):
    if args.file:
        text = args.file.read_text(encoding="utf-8-sig")
    elif args.stdin:
        text = sys.stdin.read(1_000_001)
    elif args.data is not None:
        text = args.data
    else:
        data = {}
        for field in ("status", "title", "summary", "tests", "executed"):
            val = getattr(args, field, None)
            if val is not None:
                data[field] = val
        if getattr(args, "next_step", None) is not None:
            data["next_step"] = args.next_step
        for csv_field in ("tags", "remaining", "affected_files", "completed", "evidence_ids", "failures"):
            val = getattr(args, csv_field, None)
            if val is not None:
                data[csv_field] = [item.strip() for item in val.split(",") if item.strip()]
        return data
    if len(text) > 1_000_000:
        raise Error("JSON 输入超过大小限制")
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise Error(f"JSON 解析失败（PowerShell 中建议使用 --file 或 --status/--summary/--tags 参数）: {exc}") from None
    if not isinstance(value, dict):
        raise Error("输入必须是 JSON 对象")
    return value


def doctor(memory, project):
    return memory.stats() | {"project": str(project) if project else None, "git_worktrees": git_value(memory.root, "worktree", "list", "--porcelain"),
            "branch": git_value(memory.root, "branch", "--show-current"), "git_head": git_value(memory.root, "rev-parse", "HEAD"),
            "project_git": (git_value(project, "rev-parse", "--show-toplevel") or None) if project else None,
            "project_common_dir": (git_value(project, "rev-parse", "--path-format=absolute", "--git-common-dir") or None) if project else None,
            "sqlite": sqlite3.sqlite_version, "python": sys.version.split()[0], "pending": memory.pending.exists()}


def codex_status(memory, project):
    if project is None:
        state = "RECOVERY" if memory.pending.exists() or memory.index is None else "DEGRADED"
        return {"state": state, "project": None,
                "native": {"hooks": [], "errors": [], "warnings": ["Project root is unconfirmed; specify --project"]},
                "observed_native": [], "observed_stop_block": False, "observed_stop_archive": False,
                "configured_events": [], "model_usage_source": "codex exec --json import"}
    try:
        native = hook_listing(project)
    except (Error, OSError, subprocess.SubprocessError) as exc:
        native = {"hooks": [], "errors": [safe_text(str(exc))], "warnings": []}
    observed = {row[0] for row in memory.state.execute("""SELECT DISTINCT event FROM events
                WHERE simulated=0 AND outcome<>'error' AND project=? AND definition=?""",
                (str(project), config_identity(project)))}
    required = {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}
    authorized = {hook["eventName"].casefold() for hook in native["hooks"] if hook["enabled"] and
                  hook["trustStatus"] in {"trusted", "managed"}}
    stop_blocked = memory.state.execute("""SELECT 1 FROM events WHERE simulated=0 AND outcome='blocked'
        AND event='Stop' AND project=? AND definition=? LIMIT 1""", (str(project), config_identity(project))).fetchone()
    archived = memory.state.execute("""SELECT e.session,e.turn FROM events e JOIN tasks t
        ON t.session=e.session AND t.turn=e.turn JOIN receipts r ON r.task=t.id WHERE e.simulated=0
        AND e.event='Stop' AND e.outcome='ok' AND e.project=? AND e.definition=? LIMIT 1""",
        (str(project), config_identity(project))).fetchone()
    ready = (all(event.casefold() in authorized for event in EVENTS) and required <= observed and (stop_blocked or archived)
             and not native["errors"] and (project / ".codex/hooks/xpm_hook.py").is_file())
    state = "RECOVERY" if memory.pending.exists() or memory.index is None else "ENFORCED" if ready else "DEGRADED"
    return {"state": state, "config": str(project / ".codex/hooks.json"), "native": native,
            "observed_native": sorted(observed), "observed_stop_block": bool(stop_blocked),
            "observed_stop_archive": bool(archived), "configured_events": list(EVENTS),
            "model_usage_source": "codex exec --json import"}


def restore(memory, args):
    result = memory.recover()
    if args.task:
        task = memory.task(args.task)
        if args.confirm_stopped:
            if task["status"] == "running":
                memory.transition(args.task, "interrupted")
            elif task["status"] in {"completed", "failed", "cancelled"}:
                raise Error("任务已经结束")
            memory.state.execute("UPDATE evidence SET status='unknown' WHERE task=? AND status='running'", (args.task,))
            memory.checkpoint(args.task, {"trigger": "operator-confirmed-stop", "needs_review": True})
        result["handoff"] = memory.handoff(args.task, {}, publish=False)
    return result


def codex(memory, project, args):
    action = args.codex_action
    if action == "install":
        return configure_hooks(project, EVENTS) | codex_status(memory, project)
    if action == "uninstall":
        return configure_hooks(project, EVENTS, remove=True)
    if action in {"doctor", "status"}:
        report = codex_status(memory, project)
        if action == "doctor":
            report["environment"] = doctor(memory, project)
        return report
    if action == "usage":
        if not args.events:
            return usage_report(memory, args.task)
        if not args.task:
            raise Error("导入 Codex 使用量需要 --task")
        with args.events.open(encoding="utf-8-sig") as stream:
            return ingest_usage(memory, args.task, (json.loads(line) for line in stream if line.strip()))
    if action == "audit":
        if args.task:
            task = memory.task(args.task)
            rows = memory.state.execute("SELECT * FROM events WHERE session=? AND turn=? ORDER BY id DESC LIMIT 100",
                                        (task["session"], task["turn"]))
            return {"events": [dict(row) for row in rows], "evidence": memory.evidence(args.task),
                    "checkpoint": memory.last_checkpoint(args.task)}
        rows = memory.state.execute("SELECT * FROM events WHERE session=? ORDER BY id DESC LIMIT 100", (args.session,)) if args.session else (
            memory.state.execute("SELECT * FROM events ORDER BY id DESC LIMIT 100"))
        return [dict(row) for row in rows]
    if action == "receipts":
        tasks = [args.task] if args.task else [row[0] for row in memory.state.execute(
            "SELECT task FROM receipts ORDER BY rowid DESC LIMIT 30")]
        return [{"receipt": memory.receipt(task), "verified": memory.verify_receipt(task)} for task in tasks]
    if action == "repair":
        configure_hooks(project, EVENTS)
        return memory.recover() | codex_status(memory, project)
    if action == "recover":
        return restore(memory, args)
    if action == "test":
        from .selftest import run_selftest
        return run_selftest(stream=sys.stderr)
    if action == "maintenance":
        if not args.session:
            raise Error("维护模式需要 --session")
        if args.operation == "enter":
            if not args.reason or not 1 <= args.minutes <= 60:
                raise Error("进入维护模式需要原因，限时 1 到 60 分钟")
            reject_sensitive(args.reason)
            memory.state.execute("INSERT OR REPLACE INTO maintenance VALUES(?,?,?)",
                                 (args.session, args.reason, time.time() + args.minutes * 60))
        elif args.operation == "exit":
            memory.state.execute("DELETE FROM maintenance WHERE session=?", (args.session,))
        row = memory.state.execute("SELECT * FROM maintenance WHERE session=? AND until_epoch>?",
                                   (args.session, time.time())).fetchone()
        return {"maintenance": dict(row) if row else None}
    raise Error("未知 Codex 管理命令")


def run_claimed(memory, project, args, command):
    task = memory.task(args.task)
    if not command or task["status"] != "running" or not task["retrieval"]:
        raise Error("工具运行需要已检索的活动任务和具体程序")
    paths = [str(Path(task["cwd"]) / path) for path in args.resource]
    if any(protected(memory, project, path) for path in paths):
        raise Error("申报路径包含受保护的 XPM 资源")
    call = uid()
    memory.begin_tool(args.task, call, safe_text(Path(command[0]).name), paths, {}, directory=args.directory)
    memory.checkpoint(args.task, {"trigger": "declared-command-start", "needs_review": True})
    try:
        result = subprocess.run(command, cwd=task["cwd"], shell=False)
    except OSError:
        memory.state.execute("UPDATE evidence SET status='failed',time=? WHERE task=? AND call=?",
                             (now(), args.task, call))
        raise
    with transaction(memory.state):
        memory.state.execute("UPDATE evidence SET status=?,time=?,detail=? WHERE task=? AND call=?",
            ("succeeded" if result.returncode == 0 else "failed", now(), json_text({"exit_code": result.returncode}), args.task, call))
    memory.checkpoint(args.task, {"trigger": "declared-command-returned", "needs_review": True})
    if result.returncode:
        raise Error(f"程序退出码 {result.returncode}")
    return {"exit_code": result.returncode, "locks": memory.locks(args.task)}


def execute(memory, project, args, command):
    name = args.action
    project = memory._resolve_project_root(project)
    needs_project = (name in {"begin", "run", "promote"}
                     or name == "sources" and args.sources_action in {"check", "deps", "scan"}
                     or name == "verify" and args.verify_action in {"run", "check"}
                     or name == "migrate" and not args.project_root
                     or name == "codex" and args.codex_action in {"install", "uninstall", "repair"})
    if project is None and needs_project:
        raise Error("无法确认项目目录。请从关联项目运行，或显式提供 --project <项目目录>")
    if name == "link":
        return link(args.path, memory.root, agents=not args.without_agents, shared=args.shared_git_config)
    if name == "doctor":
        return doctor(memory, project)
    if name == "status":
        return doctor(memory, project) | {"tasks": memory.active(), "locks": memory.locks()}
    if name == "rebuild":
        return {"records": memory.rebuild_damaged_index() if args.damaged else memory.rebuild()}
    if name in {"stats", "validate", "active", "conflicts"}:
        return {"stats": memory.stats, "validate": memory.validate, "active": memory.active,
                "conflicts": lambda: memory.records("conflict")}[name]()
    if name == "compact":
        grouped = defaultdict(list)
        for record in memory.records():
            if record["type"] in {"chapter", "failure", "decision"}:
                grouped[(record["category"], record["type"], record["scope"])].append(record)
        pairs = []
        for records in grouped.values():
            if len(records) < 2:
                continue
            for record in records:
                for item in memory.index.duplicates(record):
                    if record["id"] < item["id"]:
                        pairs.append({"base": record["id"], "candidate": item})
        return {"suggestions": pairs}
    if name in {"search", "failures", "context"}:
        options = {"category": args.category, "limit": args.limit, "history": args.history,
                   "scope": args.scope, "provenance": args.provenance, "candidates": args.candidates}
        task = args.task
        state = None
        has_filter = bool((args.scope and args.scope not in {"all", "project"}) or args.category or args.provenance)
        if args.query is not None:
            query = args.query
        elif has_filter and name != "context":
            query = ""
        elif task:
            state = memory.task(task)
            query = state["goal"]
        else:
            query = ""
        if not query and (name == "context" or not has_filter):
            raise Error("请输入检索关键词、任务 ID，或指定 --category/--provenance 过滤条件")
        if name == "context":
            return memory.context(query, task=task, budget=args.budget, project_root=project, **options)
        if task and options["scope"] is None:
            if state is None:
                state = memory.task(task)
            options["scope"] = state.get("context_scope")
        hits = memory.search(query, failures=name == "failures", project_root=project, **options)
        if not args.history:
            memory.note_exposures(task, hits)
        return hits
    if name == "rules":
        return memory.rules(args.category)
    if name == "read":
        items = [memory.read(item_id, args.task, args.repeat, project_root=project) for item_id in args.id]
        return items[0] if len(items) == 1 else items
    if name == "related":
        record = memory.read(args.id, project_root=project)
        hits = memory.search(" ".join([record["title"], *record["tags"], *record["aliases"]]), scope=record["scope"], project_root=project)
        direct = [memory.read(item, project_root=project) for item in record["related_ids"]]
        return {"direct": [{k: v for k, v in item.items() if k != "body"} for item in direct],
                "search": [hit for hit in hits if hit["id"] != args.id]}
    if name == "history":
        path = memory.read(args.id)["path"]
        return git(memory.root, "log", "--format=%h %aI %s", "--", path).stdout
    if name == "archive":
        return memory.update(args.id, args.revision, {"status": "deprecated"})
    if name == "begin":
        return memory.begin(args.goal, agent=args.agent or "manual", session=args.session, turn=args.turn, cwd=project,
                            instance=args.instance, parent=args.parent, pid=args.pid, budget=args.budget, category=args.category,
                            scope=args.scope, original=args.request_file.read_text(encoding="utf-8-sig") if args.request_file else None,
                            request_source="cli_user_file" if args.request_file else None)
    if name == "request":
        if args.request_action == "revise":
            return memory.revise_request(args.task, args.file.read_text(encoding="utf-8-sig"), replaces=args.replaces)
        rows = memory.effective_requests(args.task) if args.effective else [memory.request(args.task, args.revision)]
        return request_output(memory, args.task, rows, args.part)
    if name in {"checkpoint", "finish", "handoff"}:
        if name == "handoff" and args.inspect and (args.file is not None or args.data is not None or args.stdin):
            raise Error("handoff --inspect 只读检查不能同时提供 --file、--data 或 --stdin")
        data = payload(args)
        if name == "handoff":
            return memory.handoff(args.task, data, publish=not args.inspect)
        return getattr(memory, name)(args.task, data)
    if name == "pause":
        return memory.transition(args.task, args.status)
    if name == "resume":
        report = memory.handoff(args.task, {}, publish=False)
        if not args.inspect:
            if memory.receipt(args.task):
                raise Error("本轮有已保存回执，请开启新轮次")
            report["task"] = memory.transition(args.task, "running")
        return report
    if name == "heartbeat":
        return memory.heartbeat(args.task)
    if name == "takeover":
        if memory.receipt(args.task):
            prior = memory.handoff(args.task, {}, publish=False)
            if not args.confirm_stopped or not args.reason or memory.locks(args.task) or any(
                    row["status"] == "running" for row in memory.evidence(args.task, 500)):
                raise Error("已有回执的任务须先处理资源与运行中进程，再确认接管为新轮次")
            continued = memory.begin(prior["task"]["goal"], agent=args.agent, session=args.session,
                                     cwd=prior["task"]["cwd"], parent=args.task)
            memory.checkpoint(continued["id"], {"trigger": "takeover", "reason": args.reason,
                                                "prior_task": args.task,
                                                "prior_checkpoint": (prior["last_checkpoint"] or {}).get("id")})
            return {"task": continued, "prior": prior}
        return memory.takeover(args.task, args.agent, args.session, args.reason, args.confirm_stopped)
    if name == "claim":
        return memory.claim(args.task, args.paths, mode=args.mode, category=args.kind,
                            directory=args.directory or args.kind == "directory")
    if name == "release":
        return memory.release(args.task, args.paths, category=args.kind)
    if name == "locks":
        return memory.locks(args.task)
    if name == "run":
        return run_claimed(memory, project, args, command)
    if name in {"add", "update", "dedup"}:
        data = payload(args)
        return memory.update(args.id, args.revision, data, project_root=project) if name == "update" else (
            memory.add(data, project_root=project) if name == "add" else memory.duplicates(data))
    if name == "promote":
        ev_ids = [item.strip() for item in args.evidence.split(",") if item.strip()]
        return memory.promote(args.id, args.revision, ev_ids, project_root=project)
    if name == "operator":
        return enroll_operator(memory, prompt_passphrase(enrollment=True))
    if name == "confirm":
        return record_user_confirmation(
            memory, args.target_type, args.target_id,
            kind=args.kind, target_hash=args.hash, confirmed_by=args.by, source="operator_cli",
            operator_passphrase=prompt_passphrase(), watched_paths=args.path,
        )
    if name == "migrate":
        return migrate_v1_to_v2(memory, project_root=args.project_root or project)
    if name == "verify":
        action = args.verify_action
        if action == "approve":
            policy = load_verification_policy(memory, args.policy_id)
            digest = compute_policy_hash(policy)
            print("Review this exact policy before approval:\n" + json.dumps(policy, ensure_ascii=False, indent=2), file=sys.stderr)
            return approve_policy(memory, args.policy_id, operator_passphrase=prompt_passphrase(), expected_hash=digest)
        if action == "claim-hash":
            return {"id": args.id, "claim_hash": claim_fingerprint(memory.index.get(args.id)[1])}
        if action == "run":
            return run_verification(memory, project, args.policy_id, task_id=args.task)
        if action == "list":
            return list_evidence(memory, task_id=args.task)
        if action == "check":
            ev = get_evidence(memory, args.evidence_id)
            if not ev:
                raise Error(f"找不到验证证据: {args.evidence_id}")
            return {"evidence_id": ev["evidence_id"], "current": is_evidence_current(memory, project, ev), "evidence": ev}
    if name == "recover":
        return restore(memory, args)
    if name == "sources":
        action = args.sources_action
        if action == "check":
            return check_referenced_sources(memory, project, apply=args.apply,
                                            target=args.target, verify_binary=args.verify_binary)
        if action == "deps":
            return check_dependencies(memory, project, apply=args.apply,
                                      target=args.target, verify_binary=args.verify_binary)
        if action == "scan":
            return scan_doc_sources(memory, args.root, apply=args.apply, project_root=project)
        if action == "list":
            return list_sources(memory, scope=args.scope, status=args.status, limit=args.limit)
        if action == "link":
            return link_source_memory(memory, args.target, args.memory_id, status=args.status)
        if action == "stats":
            return registry_stats(memory)
    if name == "codex":
        return codex(memory, project, args)
    raise Error("未知命令")


def human(value):
    if isinstance(value, str):
        return value.rstrip()
    if isinstance(value, list):
        if not value:
            return "无结果"
        if all(isinstance(row, dict) and "title" in row and "body" not in row and "already_loaded" not in row for row in value):
            return "\n".join(f"{item['title']}  [{item.get('id', '')}]  "
                             f"({('verified' if item.get('verified') else 'user-confirmed' if item.get('user_confirmed') else 'unverified/history')}) "
                             f"{item.get('summary', '')}" for item in value)
    if isinstance(value, dict) and "text" in value:
        return value["text"]
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = []
    if "--" in argv:
        separator = argv.index("--")
        argv, command = argv[:separator], argv[separator + 1:]
    parser = make_parser()
    args = parser.parse_args(argv)
    if command and args.action != "run":
        parser.error("只有 run 支持 -- 后跟外部程序")
    try:
        if args.action == "init":
            custom_cats = (
                json.loads(args.categories_file.read_text(encoding="utf-8-sig"))
                if args.categories_file else None
            )
            root = initialize(
                args.worktree,
                args.source_repo,
                args.runtime,
                project_name=args.name,
                profile=args.profile,
                categories=custom_cats,
            )
            result = link(args.link_project, root, agents=True) if args.link_project else {"memory": str(root)}
        else:
            selected = (args.project or Path.cwd()).resolve()
            if args.memory:
                root, project = args.memory.resolve(), args.project.resolve() if args.project else None
                if project is None:
                    try:
                        linked_root, linked_project = locate(selected)
                    except (Error, OSError, ValueError, KeyError):
                        pass
                    else:
                        if linked_root.resolve() == root and linked_project.resolve() != root:
                            project = linked_project
            else:
                root, project = locate(selected)
                if project.resolve() == root.resolve():
                    project = None
            damaged = args.action == "rebuild" and args.damaged
            diagnose = args.action in {"doctor", "status"} or (
                args.action == "codex" and args.codex_action in {"doctor", "status"})
            if diagnose:
                with Memory(root, needs_index=False) as memory:
                    try:
                        memory.open_index()
                    except (sqlite3.Error, OSError, Error) as exc:
                        if memory.index:
                            memory.index.db.close()
                            memory.index = None
                        result = {"state": "RECOVERY", "error": safe_text(str(exc)),
                                  "next": "rebuild --damaged", "runtime": str(memory.runtime)}
                        if args.action == "codex":
                            result |= codex_status(memory, project)
                    else:
                        result = execute(memory, project, args, command)
            else:
                with Memory(root, needs_index=not damaged) as memory:
                    result = execute(memory, project, args, command)
        if not args.quiet:
            print(json_text(result) if args.json else human(result))
        return 0
    except (OSError, Error, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError) as exc:
        if args.debug:
            raise
        error = safe_text(str(exc))
        print(json_text({"error": error}) if args.json else f"XPM 错误：{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
