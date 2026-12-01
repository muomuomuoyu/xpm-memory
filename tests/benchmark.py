"""Reproducible Windows benchmark with synthetic records and a real Git write."""
import argparse
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc

from xpm.core import Memory
from xpm.install import initialize, link
from xpm.storage import new_record, serialize


def clock_samples(operation, iterations):
    samples = []
    for _ in range(iterations):
        start = time.perf_counter()
        operation()
        samples.append((time.perf_counter() - start) * 1000)
    return {"median_ms": round(statistics.median(samples), 2),
            "p95_ms": round(sorted(samples)[int(.95 * (len(samples) - 1))], 2)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", type=int, default=10000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="XPM 性能 ") as folder:
        root = Path(folder)
        memory_root = initialize(root / "memory")
        project = root / "游戏"
        project.mkdir()
        link(project, memory_root)
        with Memory(memory_root) as memory:
            chapters = memory_root / ".memory" / "chapters"
            chapters.mkdir()
            expected = ""
            for number in range(args.size):
                title = f"Synthetic Module {number:05} Route Verification"
                if number == args.size // 2:
                    title = "API Gateway Rate Limiter Verification"
                row = new_record({"title": title, "summary": f"Test module {number:05} route and capacity",
                                  "body": f"Module {number:05}, surface check and candidate review.",
                                  "tags": ["Gateway", "Regression"], "category": "01_architecture"})
                if number == args.size // 2:
                    expected = row["id"]
                (chapters / (row["id"] + ".md")).write_text(serialize(row), encoding="utf-8")
            started = time.perf_counter()
            count = memory.rebuild()
            assert count == args.size
            assert memory.search("API Gateway Rate Limiter")[0]["id"] == expected
            index_build = time.perf_counter() - started
            query = lambda: memory.search("API Gateway Rate Limiter Regression")
            chunk = memory.context("API Gateway Rate Limiter", budget=1500)
            assert chunk["estimated_tokens"] <= 1500
            search = clock_samples(query, 35)
            context = clock_samples(lambda: memory.context("API Gateway Rate Limiter Regression", budget=1500), 35)
            tracemalloc.start()
            query()
            _, query_memory = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            case = {"title": "API Gateway Rate Limiter Verification", "summary": "Candidate comparison",
                    "body": "New clue check", "category": "01_architecture"}
            dedup = clock_samples(lambda: memory.duplicates(case), 12)
            unique = {"title": "Pipeline Output Sampling & Cache Policy", "summary": "Re-check cache sampling and eviction",
                      "body": "Sampling ten isolated cache records.", "category": "04_testing"}
            started = time.perf_counter()
            memory.add(unique)
            write_ms = (time.perf_counter() - started) * 1000
            task = memory.begin("校验阶段证据", agent="dsh", cwd=project)
            checkpoint = clock_samples(lambda: memory.checkpoint(task["id"], {"remaining": ["重新审查"]}), 20)
            command = [sys.executable, "-c",
                       "import subprocess,sys,json; from pathlib import Path; from xpm.hooks import entry; "
                       "entry(Path(sys.argv[1]),Path(sys.argv[2]),simulated=True)", str(memory_root), str(project)]
            def hook(name):
                event = json.dumps({"hook_event_name": name, "session_id": "benchmark", "turn_id": "bench",
                    "cwd": str(project), "tool_name": "Bash", "tool_input": {"command": "Get-Location"}})
                result = subprocess.run(command, input=event, capture_output=True, encoding="utf-8", check=True)
                json.loads(result.stdout)
            pre = clock_samples(lambda: hook("PreToolUse"), 15)
            session = clock_samples(lambda: hook("SessionStart"), 12)
            print(json.dumps({"records": count, "index_build_seconds": round(index_build, 2),
                "search": search, "context": context, "dedup": dedup,
                "incremental_add_with_git_ms": round(write_ms, 2),
                "checkpoint": checkpoint, "pre_tool_with_python_startup": pre, "session_with_python_startup": session,
                "estimated_context_tokens": chunk["estimated_tokens"], "first_result_matches": True,
                "search_peak_python_kib": round(query_memory / 1024, 1)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
