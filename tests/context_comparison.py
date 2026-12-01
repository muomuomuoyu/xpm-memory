"""Deterministic three-group A/B/C comparison without a live model API.

Groups:
  A: No persistent memory (zero-memory baseline)
  B: Traditional full-memory loading (loads all full-body records each prompt turn, no dedup)
  C: XPM concise retrieval + Context Governor + Context Ledger
"""
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xpm.core import Memory
from xpm.hooks import dispatch
from xpm.install import initialize, link
from xpm.search import weight

PROMPTS = (
    "Refine API Gateway rate limiter design: keep existing burst limit, adjust queue only on threshold conflict, min throughput 2250 rps.",
    "Continue refining API Gateway rate limiter",
    "Check status",
)
CONSTRAINTS = ("keep existing burst limit", "adjust queue only", "2250 rps")

CORPUS = [
    {
        "title": "API Gateway Rate Limiter Spec",
        "summary": "Verify burst limit (500) and queue capacity from benchmarks.",
        "body": "Detailed specification: keep existing burst limit at 500 requests, token refill 250 rps, queue depth 64. " * 4,
        "category": "01_architecture",
        "tags": ["gateway", "ratelimit"],
    },
    {
        "title": "Gateway Token Bucket Refill Algorithm",
        "summary": "Monotonic clock refill with lock-free atomic counters.",
        "body": "Implementation notes for token bucket refill and burst handling in edge proxy workers. " * 4,
        "category": "02_implementation",
        "tags": ["gateway", "ratelimit"],
    },
    {
        "title": "Rate Limiter Queue Overflow Incident",
        "summary": "Unbounded retry queue caused tail latency spike above 2250 rps.",
        "body": "Postmortem: always bound queue depth and reject excess bursts with HTTP 429. " * 4,
        "category": "06_failures",
        "tags": ["gateway", "ratelimit", "incident"],
    },
    {
        "title": "OAuth2 PKCE Login Flow",
        "summary": "Verify code_verifier and state entropy in auth service.",
        "body": "Authentication service enforces S256 PKCE challenges and short-lived authorization codes. " * 3,
        "category": "02_implementation",
        "tags": ["auth", "oauth2"],
    },
    {
        "title": "Webhook Exponential Backoff Policy",
        "summary": "Jittered retry schedule for outbound customer webhooks.",
        "body": "Outbound webhook dispatcher caps retries at 8 attempts with jittered exponential backoff. " * 3,
        "category": "05_operations",
        "tags": ["webhook", "retry"],
    },
    {
        "title": "TLS Certificate Auto-Rotation",
        "summary": "Reload ingress certificates 14 days before expiry.",
        "body": "Ingress controller watches rotated TLS secrets and performs zero-downtime reload. " * 3,
        "category": "05_operations",
        "tags": ["tls", "security"],
    },
    {
        "title": "Immutable Audit Log Archival",
        "summary": "Compress and ship daily audit logs to cold object storage.",
        "body": "Compliance pipeline writes SHA-256 manifests alongside compressed daily audit archives. " * 3,
        "category": "04_testing",
        "tags": ["audit", "compliance"],
    },
    {
        "title": "gRPC Readiness Probe Spec",
        "summary": "Expose standard grpc.health.v1 Check endpoint.",
        "body": "Kubernetes readiness probes query grpc.health.v1 every 5 seconds before routing traffic. " * 3,
        "category": "01_architecture",
        "tags": ["grpc", "healthcheck"],
    },
]


def _seed_corpus(memory: Memory):
    relevant_ids = []
    for idx, item in enumerate(CORPUS):
        rec = memory.add(item)
        if idx < 3:
            relevant_ids.append(rec["id"])
    return relevant_ids


def run_group_a() -> dict:
    """Group A: No persistent memory."""
    t0 = time.perf_counter()
    # Without persistent memory, no records are retrieved and post-compact recovery loses prior constraints.
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "label": "no_memory",
        "context_injections": 0,
        "estimated_context_tokens": 0,
        "duplicate_injection_rate": 0.0,
        "constraint_retention_rate": 0.0,
        "retrieval_recall": 0.0,
        "stop_continuation_requested": False,
        "local_execution_ms": elapsed_ms,
    }


def run_group_b(scratch: Path) -> dict:
    """Group B: Traditional full-memory loading (all full-body records injected per prompt, no dedup)."""
    project = scratch / "proj_b"
    project.mkdir()
    anchor = initialize(scratch / "mem_b", runtime=scratch / "rt_b")
    link(project, anchor)
    t0 = time.perf_counter()
    injections = []
    seen_records = set()
    duplicate_records = 0
    total_record_injections = 0

    with Memory(anchor) as memory:
        relevant_ids = set(_seed_corpus(memory))
        all_records = [memory.read(r["id"]) for r in memory.records()]
        full_dump = "\n\n".join(f"# {r['title']}\n{r['body']}" for r in all_records)

        # Turn 1, Compact, Turn 2, Turn 3 each naively inject the full memory dump
        for _turn_idx in range(3):
            injections.append(full_dump)
            for r in all_records:
                total_record_injections += 1
                if r["id"] in seen_records:
                    duplicate_records += 1
                seen_records.add(r["id"])

        # Compaction recovery in naive mode re-injects original prompt + full dump
        restored = PROMPTS[0] + "\n" + full_dump
        injections.append(restored)
        for r in all_records:
            total_record_injections += 1
            duplicate_records += 1

        retrieved_relevant = len(relevant_ids & seen_records) / max(1, len(relevant_ids))

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "label": "traditional_full_load",
        "context_injections": len(injections),
        "estimated_context_tokens": sum(weight(t) for t in injections),
        "duplicate_injection_rate": round(duplicate_records / max(1, total_record_injections), 3),
        "constraint_retention_rate": round(sum(c in restored for c in CONSTRAINTS) / len(CONSTRAINTS), 3),
        "retrieval_recall": round(retrieved_relevant, 3),
        "stop_continuation_requested": False,
        "local_execution_ms": elapsed_ms,
    }


def run_group_c(scratch: Path) -> dict:
    """Group C: XPM concise retrieval + Context Governor + Context Ledger."""
    project = scratch / "proj_c"
    project.mkdir()
    anchor = initialize(scratch / "mem_c", runtime=scratch / "rt_c")
    link(project, anchor)
    t0 = time.perf_counter()
    injections = []

    with Memory(anchor) as memory:
        relevant_ids = set(_seed_corpus(memory))

        def event(name, turn="", **fields):
            result = dispatch(
                memory,
                {"hook_event_name": name, "session_id": "compare", "turn_id": turn, "cwd": str(project), **fields},
                simulated=True,
            )
            ctx = result.get("hookSpecificOutput", {}).get("additionalContext", "")
            if ctx:
                injections.append(ctx)
            return ctx, result

        event("SessionStart", source="startup")
        event("UserPromptSubmit", "first", prompt=PROMPTS[0])
        event("PreCompact", "first", trigger="manual")
        event("PostCompact", "first", trigger="manual")
        restored, _ = event("SessionStart", source="compact")
        event("UserPromptSubmit", "second", prompt=PROMPTS[1])
        event("UserPromptSubmit", "third", prompt=PROMPTS[2])
        _, stop = event("Stop", "third", last_assistant_message="Verified gateway rate limiter state and benchmarks.")

        rows = memory.state.execute(
            "SELECT item, revision, digest, state FROM context_ledger WHERE session='compare' AND simulated=1 AND state='emitted'"
        ).fetchall()
        knowledge_rows = [r for r in rows if not r["item"].startswith("request:") and r["item"] != "diagnostic"]
        unique_keys = {(r["item"], r["revision"], r["digest"]) for r in knowledge_rows}
        dup_rate = (len(knowledge_rows) - len(unique_keys)) / max(1, len(knowledge_rows))
        emitted_ids = {r["item"] for r in knowledge_rows}
        recall = len(relevant_ids & emitted_ids) / max(1, len(relevant_ids))

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "label": "xpm_governed",
        "context_injections": len(injections),
        "estimated_context_tokens": sum(weight(t) for t in injections),
        "duplicate_injection_rate": round(dup_rate, 3),
        "constraint_retention_rate": round(sum(c in restored for c in CONSTRAINTS) / len(CONSTRAINTS), 3),
        "retrieval_recall": round(recall, 3),
        "stop_continuation_requested": stop.get("decision") == "block",
        "local_execution_ms": elapsed_ms,
    }


def run_comparison() -> dict:
    with tempfile.TemporaryDirectory(prefix="xpm_cmp_") as scratch:
        root = Path(scratch)
        a = run_group_a()
        b = run_group_b(root)
        c = run_group_c(root)
    b_tokens = max(1, b["estimated_context_tokens"])
    reduction_vs_b = round((1.0 - (c["estimated_context_tokens"] / b_tokens)) * 100.0, 2)
    return {
        "variants": {"A": a, "B": b, "C": c},
        "token_reduction_c_vs_b_pct": reduction_vs_b,
        "constraint_count": len(CONSTRAINTS),
        "corpus_size": len(CORPUS),
        "measurement_scope": "deterministic_local_payload_replay",
        "token_estimation_method": "xpm.search.weight_heuristic",
        "model_measurements": None,
    }


def main():
    print(json.dumps(run_comparison(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
