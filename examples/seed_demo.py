"""Seed a completely fictional demo project ("Starlight Gateway") with XPM memories."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xpm.core import Memory
from xpm.install import initialize, link
from xpm.registry import check_referenced_sources


DEMO_RECORDS = [
    {
        "title": "Starlight Gateway Token Bucket Rate Limiter",
        "type": "decision",
        "category": "03_decisions",
        "summary": "Enforce token-bucket rate limiting at the edge proxy with 500 burst and 250 rps refill.",
        "body": (
            "Adopted token-bucket rate limiting in the edge gateway. "
            "Burst capacity is fixed at 500 requests with 250 rps steady refill. "
            "See docs/rate-limiter.md for details."
        ),
        "tags": ["gateway", "ratelimit", "token-bucket"],
        "aliases": ["edge limiter", "burst limit"],
        "source_refs": ["docs/rate-limiter.md"],
        "provenance": "user_confirmed",
        "status": "user_approved",
        "verification": {"technical": "passed", "user": "approved"},
    },
    {
        "title": "Singleflight Cache Coalescing Architecture",
        "type": "chapter",
        "category": "01_architecture",
        "summary": "Coalesce concurrent cache misses per key to prevent downstream stampedes.",
        "body": (
            "All cache lookups on hot keys use singleflight coalescing so only one upstream "
            "request executes per expired key."
        ),
        "tags": ["cache", "singleflight", "architecture"],
        "aliases": ["request coalescing"],
        "source_refs": ["README.md"],
        "provenance": "technical_verified",
        "status": "verified",
        "verification": {"technical": "passed"},
    },
    {
        "title": "Unbounded Cache Miss Fan-Out Incident",
        "type": "failure",
        "category": "06_failures",
        "summary": "Disabling singleflight during load test caused 12x upstream timeout spike.",
        "body": (
            "Root cause: cache stampede when singleflight flag was toggled off. "
            "Never deploy cache workers without singleflight enabled."
        ),
        "tags": ["cache", "stampede", "incident"],
        "source_refs": ["README.md"],
        "provenance": "historical_measurement",
        "status": "verified",
        "verification": {"technical": "passed"},
    },
]


def seed_demo(project_dir: Path, memory_dir: Path, runtime_dir: Path) -> dict:
    initialize(memory_dir, runtime=runtime_dir, project_name="Starlight Gateway", profile="software")
    link(project_dir, memory_dir, agents=True)
    (memory_dir / ".memory" / "ALIASES.json").write_text(
        json.dumps([["rate limiter", "token bucket", "限流器"], ["singleflight", "cache coalescing"]], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    created = []
    with Memory(memory_dir) as memory:
        for item in DEMO_RECORDS:
            created.append(memory.add(item)["id"])
        sources = check_referenced_sources(memory, project_dir, apply=True)
        hits = memory.search("rate limiter")
    return {"memory": str(memory_dir), "records": created, "sources": sources, "top_hit": hits[0]["title"] if hits else None}


def main():
    parser = argparse.ArgumentParser(description="Seed fictional Starlight Gateway XPM demo")
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parent / "demo-project")
    parser.add_argument("--memory", type=Path, required=True, help="Target memory worktree directory (outside repo)")
    parser.add_argument("--runtime", type=Path, required=True, help="Target runtime directory (outside worktree)")
    args = parser.parse_args()
    result = seed_demo(args.project.resolve(), args.memory.resolve(), args.runtime.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
