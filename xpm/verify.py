"""Deterministic verification gate, evidence ledger and extensible validator interface."""
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

from .registry import EXCLUDED_DIRS, _format_mtime, _is_lightweight_doc, file_sha256
from .storage import Error, atomic, git_value, json_text, now, safe_text, transaction, uid
from .operator import require_operator, setup_operator_table


def setup_verification(connection):
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS verification_evidence (
            evidence_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            validator_id TEXT NOT NULL,
            policy_id TEXT NOT NULL DEFAULT '',
            policy_version TEXT NOT NULL DEFAULT '1',
            verification_type TEXT NOT NULL,
            command TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            finished_at TEXT NOT NULL,
            exit_code INTEGER,
            outcome TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'project',
            git_branch TEXT NOT NULL DEFAULT '',
            git_commit TEXT NOT NULL DEFAULT '',
            dirty_fingerprint TEXT NOT NULL DEFAULT '',
            watched_files TEXT NOT NULL DEFAULT '[]',
            log_ref TEXT NOT NULL DEFAULT '',
            summary_hash TEXT NOT NULL DEFAULT '',
            simulated INTEGER NOT NULL DEFAULT 0,
            invalidated INTEGER NOT NULL DEFAULT 0,
            invalidation_reason TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_ver_ev_task ON verification_evidence(task_id, outcome, invalidated);
        CREATE INDEX IF NOT EXISTS idx_ver_ev_scope ON verification_evidence(scope, outcome, invalidated);
        CREATE TABLE IF NOT EXISTS memory_invalidations (
            id TEXT PRIMARY KEY,
            memory_id TEXT NOT NULL,
            old_revision INTEGER NOT NULL,
            knowledge_key TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL,
            replacement_id TEXT NOT NULL DEFAULT '',
            replacement_revision INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_inv_mem ON memory_invalidations(memory_id, old_revision);
        CREATE TABLE IF NOT EXISTS user_confirmations (
            confirmation_id TEXT PRIMARY KEY,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            target_hash TEXT NOT NULL DEFAULT '',
            confirmation_kind TEXT NOT NULL,
            confirmed_by TEXT NOT NULL DEFAULT 'operator',
            source TEXT NOT NULL DEFAULT 'operator_cli',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_user_conf_target ON user_confirmations(target_type, target_id, confirmation_kind);
        CREATE TABLE IF NOT EXISTS promotion_bindings (
            memory_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            content_hash TEXT NOT NULL,
            knowledge_key TEXT NOT NULL DEFAULT '',
            evidence_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(memory_id, revision, evidence_id)
        );
    """)
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS policy_approvals (
            policy_id TEXT PRIMARY KEY, policy_hash TEXT NOT NULL, approved_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_promotion_evidence ON promotion_bindings(evidence_id);
    """)
    setup_operator_table(connection)
    for table, columns in {
        "verification_evidence": {"policy_hash": "", "workspace_id": ""},
        "user_confirmations": {"target_paths": "[]", "authority": "legacy_untrusted"},
        "promotion_bindings": {"claim_hash": ""},
    }.items():
        known = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        if columns.keys() - known:
            with transaction(connection):
                known = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                for col in columns.keys() - known:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT NOT NULL DEFAULT '{columns[col]}'")


def compute_policy_hash(policy_cfg: dict) -> str:
    # Bind every policy field, including timeout, assertions and future extensions.
    return hashlib.sha256(json.dumps(policy_cfg, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def claim_fingerprint(record):
    """Hash the actual claim, not just its body. Exclude lifecycle and display-only metadata.

    Title/summary are included because they are injected into model context.
    """
    defaults = {"type": "chapter", "category": "00_project", "scope": "project",
                "title": "", "summary": "", "body": "", "knowledge_key": "", "provenance": "",
                "source_refs": [], "affected_files": [], "affected_assets": [],
                "applicable_to": [], "git_branch": "", "git_base_commit": ""}
    data = {k: record.get(k, v) for k, v in defaults.items()}
    data["body"] = data["body"].strip()
    return compute_policy_hash(data)


def workspace_identity(root):
    return hashlib.sha256(os.path.normcase(str(Path(root).resolve())).encode("utf-8")).hexdigest()


def approve_policy(memory, policy_id, *, operator_passphrase, expected_hash=None):
    require_operator(memory, operator_passphrase)
    policy = load_verification_policy(memory, policy_id)
    if policy.get("approved") is False:
        raise Error("Policy is explicitly disabled")
    digest = compute_policy_hash(policy)
    if expected_hash is not None and digest != expected_hash:
        raise Error("Policy changed after review; approval refused")
    with transaction(memory.state):
        memory.state.execute("INSERT OR REPLACE INTO policy_approvals VALUES(?,?,?)",
                             (policy_id, digest, now()))
    return {"policy_id": policy_id, "policy_hash": digest, "approved": True}


def policy_is_approved(memory, policy_id, policy):
    if not policy or policy.get("approved") is False:
        return False
    row = memory.state.execute("SELECT policy_hash FROM policy_approvals WHERE policy_id=?", (policy_id,)).fetchone()
    return bool(row and row[0] == compute_policy_hash(policy))


def normalize_input_path(root, raw):
    """Canonical project-relative path, rejecting escape and unresolvable paths."""
    root = Path(root).resolve()
    p = (root / str(raw)).resolve()
    if not p.is_relative_to(root) or p == root:
        raise Error(f"Invalid or out-of-project verification input: {raw}")
    return p.relative_to(root).as_posix()


def task_required_files(memory, task, declared=()):
    state = memory.task(task)
    root = Path(state["cwd"])
    if isinstance(declared, str) or not isinstance(declared, (list, tuple, set)):
        raise Error("affected_files must be a list of paths")
    paths = list(declared)
    # Include observed tool evidence and live write claims, not just the finish summary.
    for row in memory.state.execute("SELECT paths,detail FROM evidence WHERE task=?", (task,)):
        paths.extend(json.loads(row["paths"]))
        detail = json.loads(row["detail"])
        paths.extend(detail.get("changed") or [])
    for row in memory.locks(task):
        if row["mode"] == "write" and row["category"] not in {"knowledge", "subsystem"}:
            paths.append(row["path"].split("#", 1)[0])
    return sorted({normalize_input_path(root, p) for p in paths if p})


def task_confirmation_hash(memory, task, watched_paths):
    state = memory.task(task)
    root = Path(state["cwd"])
    branch, commit, fingerprint = compute_state_fingerprint(root, watched_paths)
    return compute_policy_hash({"task": task, "workspace": workspace_identity(root),
                                "request": [r["request_hash"] for r in memory.effective_requests(task)],
                                "paths": sorted(watched_paths), "branch": branch,
                                "commit": commit, "fingerprint": fingerprint})


def record_user_confirmation(memory, target_type: str, target_id: str, *, kind: str,
                             target_hash: str = "", confirmed_by: str = "operator",
                             source: str = "operator_cli", operator_passphrase=None,
                             watched_paths=()) -> dict:
    setup_verification(memory.state)
    require_operator(memory, operator_passphrase)
    expected_kind = {"memory_user": "user_approved", "task_user": "user_approved",
                     "task_visual": "visual_accepted"}.get(target_type)
    if kind != expected_kind or source != "operator_cli":
        raise Error("Invalid operator confirmation target or kind")
    if target_type == "memory_user":
        _, rec = memory.index.get(target_id)
        target_id = rec["id"]
        expected = claim_fingerprint(rec)
        paths = []
    else:
        root = Path(memory.task(target_id)["cwd"])
        paths = sorted({normalize_input_path(root, p) for p in watched_paths}
                       | set(task_required_files(memory, target_id)))
        if not paths or any(not (root / p).exists() for p in paths):
            raise Error("Operator confirmation requires explicit existing artifact paths")
        expected = task_confirmation_hash(memory, target_id, paths)
    if target_hash and target_hash != expected:
        raise Error("Confirmation target changed; review it again")
    conf_id = uid()
    stamp = now()
    with transaction(memory.state):
        memory.state.execute(
            """INSERT INTO user_confirmations
               (confirmation_id,target_type,target_id,target_hash,confirmation_kind,confirmed_by,source,created_at,target_paths,authority)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (conf_id, target_type, target_id, expected, kind, confirmed_by, source, stamp,
             json_text(paths), "operator_passphrase"),
        )
    return {"confirmation_id": conf_id, "target_type": target_type, "target_id": target_id,
            "target_hash": expected, "confirmation_kind": kind, "confirmed_by": confirmed_by,
            "source": source, "created_at": stamp, "target_paths": paths}


def has_user_confirmation(memory, target_type: str, target_id: str, *, kind: str,
                          target_hash: str = "", required_files=()) -> bool:
    rows = memory.state.execute(
        """SELECT target_hash,target_paths FROM user_confirmations
           WHERE target_type=? AND target_id=? AND confirmation_kind=?
           AND authority='operator_passphrase' AND target_hash<>''""",
        (target_type, target_id, kind),
    )
    for row in rows:
        if target_type == "memory_user":
            if target_hash and row["target_hash"] == target_hash:
                return True
        else:
            paths = json.loads(row["target_paths"])
            if (paths and all(_path_covered(p, paths) for p in required_files)
                    and row["target_hash"] == task_confirmation_hash(memory, target_id, paths)):
                return True
    return False


def load_verification_policy(memory, policy_id=None):
    policy_file = memory.root / ".memory" / "VERIFICATION.json"
    if not policy_file.is_file():
        raise Error("项目未配置可信验收策略 (.memory/VERIFICATION.json)")
    data = json.loads(policy_file.read_text(encoding="utf-8"))
    policies = data.get("policies", {})
    if not isinstance(policies, dict):
        raise Error("VERIFICATION.json 格式无效")
    if policy_id is None:
        return policies
    if policy_id not in policies:
        raise Error(f"找不到验收策略: {policy_id}")
    return policies[policy_id]


def _entry_fingerprint(project_root: Path, fp: Path):
    try:
        rel = fp.relative_to(project_root).as_posix()
    except ValueError:
        rel = fp.as_posix()
    if not fp.exists():
        return f"{rel}:missing"
    st = fp.stat()
    return f"{rel}:sha:{file_sha256(fp)}"


def compute_state_fingerprint(project_root: Path, watched_paths=()):
    """Compute incremental (git_branch, git_commit, dirty_fingerprint) without full-repo hashing."""
    project_root = Path(project_root).resolve()
    has_git = (project_root / ".git").exists()
    branch = git_value(project_root, "branch", "--show-current") if has_git else ""
    commit = git_value(project_root, "rev-parse", "HEAD") if has_git else ""
    entries = []
    if watched_paths:
        for raw in sorted(set(watched_paths)):
            rel = normalize_input_path(project_root, raw)
            target = project_root / rel
            if not target.exists():
                entries.append(f"{rel}:missing")
            elif target.is_file():
                entries.append(_entry_fingerprint(project_root, target))
            elif target.is_dir():
                for dirpath, dirnames, filenames in os.walk(target, topdown=True, followlinks=False):
                    # Explicitly watched directories are complete scopes; exclusions could
                    # otherwise make coverage checks claim files that were never fingerprinted.
                    if any((Path(dirpath) / d).is_symlink() for d in dirnames):
                        raise Error("Symlink directory in verification input")
                    dirnames[:] = sorted(dirnames)
                    for fn in sorted(filenames):
                        f = Path(dirpath) / fn
                        if f.is_symlink() or not f.resolve().is_relative_to(project_root):
                            raise Error(f"Symlink in verification input: {f}")
                        entries.append(_entry_fingerprint(project_root, f))
    elif has_git:
        porcelain = git_value(project_root, "status", "--porcelain")
        for line in porcelain.splitlines():
            if len(line) < 4:
                continue
            rel = line[3:].split(" -> ")[-1].strip().strip('"')
            entries.append(_entry_fingerprint(project_root, project_root / rel))
    digest = hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()
    return branch, commit, digest


class BaseValidator:
    validator_id = "base"
    verification_type = "command"
    simulated = False

    def run(self, project_root: Path, policy_cfg: dict) -> dict:
        raise NotImplementedError


class CommandValidator(BaseValidator):
    validator_id = "command"
    verification_type = "command"

    def run(self, project_root: Path, policy_cfg: dict) -> dict:
        cmd = policy_cfg.get("command")
        if not isinstance(cmd, list) or not cmd or any(not isinstance(arg, str) for arg in cmd):
            raise Error("验收策略缺少有效的 command 参数列表")
        timeout = int(policy_cfg.get("timeout", 120))
        proc = subprocess.run(
            cmd,
            cwd=str(project_root),
            shell=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        log_text = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        return {
            "command": " ".join(cmd),
            "exit_code": proc.returncode,
            "outcome": "passed" if proc.returncode == 0 else "failed",
            "log_text": safe_text(log_text),
        }


def _positive_unittest_result(counts):
    return (isinstance(counts, dict) and counts.get("successful_run") is True
            and type(counts.get("tests_run")) is int and type(counts.get("successes")) is int
            and 0 < counts["successes"] <= counts["tests_run"])


def _unittest_executed(log_text, command=()):
    # New evidence stores the runner's separate result and the captured test
    # output in a single hashed envelope. Test stdout is never a result field.
    try:
        log = json.loads(log_text)
    except ValueError:
        log = None
    if isinstance(log, dict):
        return log.get("format") == "xpm-unittest-1" and _positive_unittest_result(log.get("result"))

    # Historical text logs have no independent result channel. Require a real
    # final summary; do not infer successes by subtracting skipped subtests.
    footer = re.search(r"^-{10,}\nRan (\d+) tests? in [^\n]+\n\s*OK(?: \(([^\n)]*)\))?\s*\Z",
                       log_text, re.MULTILINE)
    if not footer or int(footer[1]) == 0:
        return False
    if not footer[2]:
        return True
    if any(arg == "--quiet" or re.fullmatch(r"-[a-zA-Z]*q[a-zA-Z]*", arg) for arg in command):
        return False
    details = log_text[:footer.start()].rstrip()
    # The standard progress display emits one dot per addSuccess callback.
    progress = re.search(r"^([.sx]+)$", details.split("\n")[-1])
    if progress:
        return "." in progress[1]
    verbose = any(arg == "--verbose" or re.fullmatch(r"-[a-zA-Z]*v[a-zA-Z]*", arg) for arg in command)
    return verbose and re.search(r"^.+ \.\.\. ok$", details, re.MULTILINE) is not None


class PythonUnittestValidator(CommandValidator):
    validator_id = "python_unittest"
    verification_type = "unit_test"

    def run(self, project_root: Path, policy_cfg: dict) -> dict:
        cmd = policy_cfg.get("command") or [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
        if (not isinstance(cmd, list) or not all(isinstance(arg, str) for arg in cmd)
                or cmd[1:3] != ["-m", "unittest"]
                or (cmd[0] != sys.executable and not re.fullmatch(
                    r"(?:python(?:[0-9]+(?:\.[0-9]+)*)?|py)(?:\.exe)?", Path(cmd[0]).name, re.IGNORECASE))):
            raise Error("python_unittest requires a real python -m unittest invocation")
        # Always run our interpreter and the packaged wrapper by absolute path.
        # Only the approved unittest arguments are forwarded.
        runner = Path(__file__).resolve().with_name("_unittest_runner.py")
        with tempfile.TemporaryDirectory(prefix="xpm-unittest-") as directory:
            report = Path(directory) / "result.json"
            wrapped = [sys.executable, str(runner), str(report), *cmd[3:]]
            result = super().run(project_root, {**policy_cfg, "command": wrapped})
            try:
                counts = json.loads(report.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                counts = None
        result["command"] = " ".join([sys.executable, *cmd[1:]])
        result["log_text"] = json_text({"format": "xpm-unittest-1", "result": counts, "output": result["log_text"]})
        if not _positive_unittest_result(counts):
            result["outcome"] = "failed"
        return result


class FileAssertionsValidator(BaseValidator):
    """Exact file-content assertions. Does not prove arbitrary program behavior."""
    validator_id = "file_assertions"
    verification_type = "file_assertions"

    def run(self, project_root, policy_cfg):
        assertions = policy_cfg.get("assertions")
        if not isinstance(assertions, list) or not assertions:
            raise Error("file_assertions requires at least one SHA-256 assertion")
        checks = []
        for assertion in assertions:
            if not isinstance(assertion, dict) or not re.fullmatch(r"[0-9a-f]{64}", assertion.get("sha256", "")):
                raise Error("Invalid file assertion; supply expected SHA-256")
            path = normalize_input_path(project_root, assertion.get("path", ""))
            if not _path_covered(path, policy_cfg.get("watched_paths", [])):
                raise Error("Assertion is outside the approved verification input scope")
            file = project_root / path
            ok = file.is_file() and file_sha256(file) == assertion["sha256"]
            checks.append((path, ok))
        passed = all(ok for _, ok in checks)
        return {"command": "file_assertions", "exit_code": 0 if passed else 1,
                "outcome": "passed" if passed else "failed", "log_text": json_text(checks)}


class SimulatedValidator(BaseValidator):
    simulated = True

    def __init__(self, validator_id, verification_type="simulated"):
        self.validator_id = validator_id
        self.verification_type = verification_type

    def run(self, project_root: Path, policy_cfg: dict) -> dict:
        return {
            "command": f"simulated:{self.validator_id}",
            "exit_code": 0,
            "outcome": "simulated",
            "log_text": f"Simulated adapter '{self.validator_id}' (no real client runtime; cannot promote knowledge).",
        }


VALIDATORS = {
    "command": CommandValidator(),
    "python_unittest": PythonUnittestValidator(),
    "file_assertions": FileAssertionsValidator(),
    "unity_simulated": SimulatedValidator("unity_simulated", "unity_editor"),
    "blender_simulated": SimulatedValidator("blender_simulated", "blender_check"),
    "java_maven_simulated": SimulatedValidator("java_maven_simulated", "maven_junit"),
    "js_ts_simulated": SimulatedValidator("js_ts_simulated", "js_test"),
}


def register_validator(name: str, validator: BaseValidator):
    VALIDATORS[name] = validator


def run_verification(memory, project_root: Path, policy_id: str, *, task_id: str = ""):
    setup_verification(memory.state)
    project_root = Path(project_root).resolve()
    policy = load_verification_policy(memory, policy_id)
    if not policy_is_approved(memory, policy_id, policy):
        raise Error(f"Policy {policy_id} has not been explicitly approved by the operator")
    p_hash = compute_policy_hash(policy)
    validator_name = policy.get("validator", "command")
    validator = VALIDATORS.get(validator_name)
    if validator is None:
        raise Error(f"未知验收器类型: {validator_name}")
    watched = sorted({normalize_input_path(project_root, p) for p in policy.get("watched_paths", [])})
    if not watched or any(not (project_root / p).exists() for p in watched):
        raise Error("Verification requires explicit existing watched inputs")
    if task_id:
        if Path(memory.task(task_id)["cwd"]).resolve() != project_root:
            raise Error("Task workspace does not match verification workspace")
        if any(not _path_covered(p, watched) for p in task_required_files(memory, task_id)):
            raise Error("Policy does not cover observed task files")
    scope = policy.get("scope", "project")
    policy_version = str(policy.get("version", "1"))

    before_branch, before_commit, before_fp = compute_state_fingerprint(project_root, watched)
    started_at = now()
    result = validator.run(project_root, policy)
    finished_at = now()
    after_branch, after_commit, after_fp = compute_state_fingerprint(project_root, watched)

    invalidated = 0
    invalidation_reason = ""
    outcome = result["outcome"]
    try:
        current_policy = load_verification_policy(memory, policy_id)
        unchanged_policy = compute_policy_hash(current_policy) == p_hash and policy_is_approved(memory, policy_id, current_policy)
    except (Error, OSError, ValueError):
        unchanged_policy = False
    if not unchanged_policy:
        invalidated, invalidation_reason, outcome = 1, "policy_changed_during_verification", "failed"
    if (before_branch, before_commit, before_fp) != (after_branch, after_commit, after_fp):
        invalidated = 1
        invalidation_reason = "watched_files_changed_during_verification"
        outcome = "failed"

    evidence_id = uid()
    log_path = memory.runtime / "verification_logs" / f"{evidence_id}.log"
    atomic(log_path, result.get("log_text", ""))
    summary_hash = hashlib.sha256(result.get("log_text", "").encode("utf-8")).hexdigest()

    row = {
        "evidence_id": evidence_id,
        "project_id": memory.config["project_id"],
        "task_id": task_id,
        "validator_id": validator.validator_id,
        "policy_id": policy_id,
        "policy_version": policy_version,
        "verification_type": validator.verification_type,
        "command": result.get("command", ""),
        "started_at": started_at,
        "finished_at": finished_at,
        "exit_code": result.get("exit_code"),
        "outcome": outcome,
        "scope": scope,
        "git_branch": after_branch,
        "git_commit": after_commit,
        "dirty_fingerprint": after_fp,
        "watched_files": watched,
        "log_ref": str(log_path),
        "summary_hash": summary_hash,
        "simulated": int(bool(validator.simulated)),
        "invalidated": invalidated,
        "invalidation_reason": invalidation_reason,
        "policy_hash": p_hash,
        "workspace_id": workspace_identity(project_root),
    }
    with transaction(memory.state):
        memory.state.execute(
            """INSERT INTO verification_evidence
               (evidence_id, project_id, task_id, validator_id, policy_id, policy_version,
                verification_type, command, started_at, finished_at, exit_code, outcome,
                scope, git_branch, git_commit, dirty_fingerprint, watched_files, log_ref,
                summary_hash, simulated, invalidated, invalidation_reason, policy_hash, workspace_id)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                row["evidence_id"], row["project_id"], row["task_id"], row["validator_id"],
                row["policy_id"], row["policy_version"], row["verification_type"], row["command"],
                row["started_at"], row["finished_at"], row["exit_code"], row["outcome"],
                row["scope"], row["git_branch"], row["git_commit"], row["dirty_fingerprint"],
                json_text(row["watched_files"]), row["log_ref"], row["summary_hash"],
                row["simulated"], row["invalidated"], row["invalidation_reason"], row["policy_hash"], row["workspace_id"],
            ),
        )
    return row


def get_evidence(memory, evidence_id):
    row = memory.state.execute("SELECT * FROM verification_evidence WHERE evidence_id=?", (evidence_id,)).fetchone()
    if not row:
        return None
    item = dict(row)
    item["watched_files"] = json.loads(item["watched_files"])
    return item


def list_evidence(memory, *, task_id=None, limit=50):
    if task_id:
        rows = memory.state.execute(
            "SELECT * FROM verification_evidence WHERE task_id=? ORDER BY finished_at DESC LIMIT ?",
            (task_id, limit),
        ).fetchall()
    else:
        rows = memory.state.execute(
            "SELECT * FROM verification_evidence ORDER BY finished_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["watched_files"] = json.loads(item["watched_files"])
        result.append(item)
    return result


def is_evidence_current(memory, project_root: Path, evidence_row: dict, *, mark_invalid=True) -> bool:
    if not evidence_row or evidence_row.get("simulated") or evidence_row.get("invalidated"):
        return False
    # Refresh the persisted evidence state; callers may have cached an older row.
    evidence_row = get_evidence(memory, evidence_row.get("evidence_id"))
    if (not evidence_row or evidence_row["invalidated"] or evidence_row["simulated"]
            or evidence_row["project_id"] != memory.config["project_id"]
            or not evidence_row.get("workspace_id")
            or evidence_row["workspace_id"] != workspace_identity(project_root)):
        return False
    if evidence_row.get("outcome") != "passed":
        return False
    # P0-02: Verify policy still exists, is approved, and policy_hash matches
    try:
        policy = load_verification_policy(memory, evidence_row.get("policy_id", ""))
    except (Error, OSError, ValueError):
        policy = None
    if (not policy_is_approved(memory, evidence_row.get("policy_id", ""), policy)
            or not evidence_row.get("policy_hash")
            or compute_policy_hash(policy) != evidence_row["policy_hash"]):
        if mark_invalid:
            with transaction(memory.state):
                memory.state.execute(
                    "UPDATE verification_evidence SET invalidated=1, invalidation_reason='policy_changed_or_missing' WHERE evidence_id=?",
                    (evidence_row["evidence_id"],),
                )
        return False
    try:
        branch, commit, fp = compute_state_fingerprint(project_root, evidence_row.get("watched_files") or ())
        log = Path(evidence_row["log_ref"])
        if not log.is_file():
            return False
        if evidence_row["validator_id"] == "python_unittest":
            # Old versions recorded successful all-skipped suites as passed.
            raw_log = log.read_bytes()
            if hashlib.sha256(raw_log).hexdigest() != evidence_row["summary_hash"]:
                return False
            if not _unittest_executed(raw_log.decode("utf-8"), policy.get("command") or ()):
                return False
        elif file_sha256(log) != evidence_row["summary_hash"]:
            return False
    except (Error, OSError, ValueError):
        return False
    if (branch, commit, fp) != (
        evidence_row.get("git_branch", ""),
        evidence_row.get("git_commit", ""),
        evidence_row.get("dirty_fingerprint", ""),
    ):
        if mark_invalid:
            with transaction(memory.state):
                memory.state.execute(
                    "UPDATE verification_evidence SET invalidated=1, invalidation_reason='project_state_changed' WHERE evidence_id=?",
                    (evidence_row["evidence_id"],),
                )
        return False
    return True


def _path_covered(req_path: str, watched_files: list[str]) -> bool:
    req = Path(req_path).as_posix()
    for w in watched_files:
        wn = Path(w).as_posix().rstrip("/")
        if not wn:
            continue
        if req == wn or req.startswith(wn + "/"):
            return True
    return False


def verify_evidence_ids(memory, project_root: Path, evidence_ids, *, scope="project", task_id=None,
                        required_files=None, knowledge_key="", category="",
                        memory_id="", revision=None, content_hash="", claim_hash="", full_task_acceptance=False):
    """Validate that all evidence IDs are real, current, non-simulated, passed, and bound to the claim."""
    if not isinstance(evidence_ids, list) or not evidence_ids:
        raise Error("缺少有效验证证据 ID")
    verified_rows = []
    for eid in evidence_ids:
        ev = get_evidence(memory, eid)
        if not ev:
            raise Error(f"找不到验证证据: {eid}")
        if ev["project_id"] != memory.config["project_id"]:
            raise Error(f"验证证据项目不匹配: {eid}")
        if task_id and ev["task_id"] != task_id:
            raise Error(f"验证证据属于其他任务: {eid}")
        if ev["simulated"]:
            raise Error(f"模拟验收证据不能用于正式技术通过或知识晋升: {eid}")
        if ev["outcome"] != "passed":
            raise Error(f"验证证据未通过 ({ev['outcome']}): {eid}")
        if ev["invalidated"]:
            raise Error(f"验证证据已失效 ({ev['invalidation_reason']}): {eid}")
        if scope and ev["scope"] not in {scope, "project"}:
            raise Error(f"验证证据作用域 ({ev['scope']}) 与目标 ({scope}) 不匹配: {eid}")
        if not is_evidence_current(memory, project_root, ev):
            raise Error(f"验证后项目状态或策略已发生变化，旧验证证据已失效: {eid}")

        # P0-01: Bind evidence coverage to knowledge claim & dependencies
        policy = load_verification_policy(memory, ev["policy_id"])
        if full_task_acceptance and ev["validator_id"] not in {"file_assertions", "python_unittest"}:
            raise Error("A generic command result only supports partial verification, not full task acceptance")
        if claim_hash:
            if ev["validator_id"] not in {"file_assertions", "python_unittest"}:
                raise Error("A generic successful command cannot verify a knowledge claim")
            if claim_hash not in (policy.get("claim_hashes") or []):
                raise Error("Approved verification policy does not bind this exact knowledge claim")
        p_keys = policy.get("knowledge_keys") or []
        p_cats = policy.get("categories") or []
        if claim_hash and p_keys and knowledge_key not in p_keys:
            raise Error(f"验证证据 {eid} 策略未授权知识主题 {knowledge_key or '<empty>'}")
        if claim_hash and p_cats and category and category not in p_cats:
            raise Error(f"验证证据 {eid} 策略未授权分类 {category}")
        if required_files is not None:
            watched = ev.get("watched_files") or []
            if required_files:
                missing_cov = [rf for rf in required_files if not _path_covered(rf, watched)]
                if ev["validator_id"] == "file_assertions" and (claim_hash or full_task_acceptance):
                    asserted = {normalize_input_path(project_root, a["path"]) for a in policy.get("assertions", [])}
                    missing_cov += [rf for rf in required_files if rf not in asserted]
                if missing_cov:
                    raise Error(f"验证证据 {eid} 未覆盖知识依赖文件: {', '.join(missing_cov)}")
            elif claim_hash:
                raise Error("Technical knowledge requires concrete local dependency files")
        verified_rows.append(ev)

    # Bindings are published by the recoverable memory transaction, not here.
    return verified_rows
