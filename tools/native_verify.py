"""Run a synthetic, read-only prompt through the installed Codex CLI after trust."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from xpm.core import Memory
from xpm.governor import ingest_usage, usage_report
from xpm.install import locate
from xpm.native import hook_listing
from xpm.storage import Error, uid


def probe(project, memory_root, iterations, archive=False):
    with Memory(memory_root) as memory:
        before = memory.state.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0]
        runtime = memory.runtime
    tag = "XPM-NATIVE-" + uid()

    def run_one(number):
        command = ["codex", "exec", "--json", "--skip-git-repo-check", "-C", str(project)]
        if archive:
            command += ["--sandbox", "workspace-write", "--add-dir", str(memory_root), "--add-dir", str(runtime)]
        else:
            command += ["--sandbox", "read-only"]
        instructions = "只执行这次只读检查，不需要手动归档。"
        command.append(f"{tag}-{number}。XPM 真实生命周期验收。用一次终端 Get-Location 查看当前目录，"
                       f"然后用一句完整的话报告检查了什么及目录名。{instructions}")
        result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace", timeout=180)
        observed = []
        for line in result.stdout.splitlines():
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if payload.get("type") in {"thread.started", "turn.completed"}:
                observed.append(payload)
        return {"index": number, "exit_code": result.returncode}, observed

    with ThreadPoolExecutor(max_workers=iterations) as pool:
        runs = list(pool.map(run_one, range(iterations)))
    with Memory(memory_root) as memory:
        tasks = memory.state.execute("SELECT id,session,turn,retrieval,stop_count,memory_status FROM tasks WHERE goal LIKE ?",
                                     (tag + "%",)).fetchall()
        by_session = []
        for task in tasks:
            for _, rows in runs:
                if any(row.get("thread_id") == task["session"] for row in rows):
                    ingest_usage(memory, task["id"], rows)
            events = [dict(row) for row in memory.state.execute(
                "SELECT event,outcome,marker FROM events WHERE simulated=0 AND id>? AND session=? ORDER BY id",
                (before, task["session"]))]
            by_session.append({"task": dict(task), "events": events,
                "receipt_verified": memory.verify_receipt(task["id"]), "usage": usage_report(memory, task["id"])})
    return {"runs": [outcome for outcome, _ in runs], "sessions": by_session}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--sessions", type=int, choices=(1, 2), default=1)
    parser.add_argument("--archive", action="store_true", help="授权后同时验证成功归档")
    args = parser.parse_args()
    memory, project = locate(args.project)
    native = hook_listing(project)
    required = {"sessionStart", "userPromptSubmit", "preToolUse", "postToolUse", "stop"}
    trusted = {event["eventName"] for event in native["hooks"] if event["enabled"] and event["trustStatus"] in ("trusted", "managed")}
    if not required <= trusted:
        print(json.dumps({"state": "DEGRADED", "pending": sorted(required - trusted)}, ensure_ascii=False))
        return 2
    result = probe(project, memory, args.sessions, args.archive)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if len(result["sessions"]) != args.sessions or any(
            not required <= {row["event"][:1].lower() + row["event"][1:] for row in entry["events"]}
            or not any(row["event"] == "Stop" and row["outcome"] == "ok" for row in entry["events"])
            or args.archive and (not entry["receipt_verified"] or entry["task"]["stop_count"]) for entry in result["sessions"]) or any(
                run["exit_code"] for run in result["runs"]):
        return 3
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        raise SystemExit(main())
    except (Error, OSError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
