"""Local persistence, syntax validation and Git isolation."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import time
import unicodedata
import uuid


class Error(RuntimeError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def uid():
    return str(uuid.uuid4())


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".xpm-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data if isinstance(data, bytes) else data.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(10):
            try:
                os.replace(name, path)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(.02)
    finally:
        Path(name).unlink(missing_ok=True)


def git(root, *args, check=True, binary=False):
    env = {key: value for key, value in os.environ.items() if key.upper() not in {
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_NAMESPACE",
        "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_EXTERNAL_DIFF",
    }}
    command = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.quotePath=false",
               "-c", "commit.gpgSign=false", "-C", str(root), *args]
    encoding = {} if binary else {"encoding": "utf-8", "errors": "replace"}
    result = subprocess.run(command, capture_output=True, env=env, timeout=20, **encoding)
    if check and result.returncode:
        stderr = result.stderr.decode("utf-8", errors="replace") if binary else result.stderr
        raise Error(stderr.strip() or "Git 操作失败")
    return result


def git_value(root, *args):
    response = git(root, *args, check=False)
    return response.stdout.strip() if response.returncode == 0 else ""


@contextmanager
def process_lock(path, timeout=25):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if not stream.seek(0, os.SEEK_END):
            stream.write(b"x")
            stream.flush()
        stream.seek(0)
        if os.name == "nt":
            import msvcrt

            def acquire():
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)

            def release():
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release():
                fcntl.flock(stream, fcntl.LOCK_UN)

        expiry = time.monotonic() + timeout
        while True:
            try:
                acquire()
                break
            except OSError:
                if time.monotonic() >= expiry:
                    raise Error("共享记忆事务正在运行，请稍后重试") from None
                time.sleep(.025)
        try:
            yield
        finally:
            release()


def database(path):
    connection = sqlite3.connect(path, timeout=8, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 8000")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = FULL")
    return connection


@contextmanager
def transaction(connection):
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise


def norm(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def fold_accents(value):
    nfd = unicodedata.normalize("NFD", value)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return " ".join(unicodedata.normalize("NFKC", stripped).casefold().split())


def content_hash(body):
    return hashlib.sha256(norm(body).encode("utf-8")).hexdigest()


def file_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-(?:proj-)?[\w-]{12,}|gh[pousr]_[\w]{12,}|"
    r"github_pat_[\w]{12,}|AIza[\w-]{25,}|AKIA[A-Z0-9]{16}|xox[baprs]-[\w-]{10,}|eyJ[\w-]{12,}\.[\w-]{8,}\.[\w-]{8,})\b|"
    r"(?i:\bbearer\s+[\w.-]{12,}|(?:api[_ -]?key|access[_ -]?token|password|passwd|authorization|密码|密钥)"
    r"[\x22\x27]?\s*[:=]\s*[\x22\x27]?[^\s\x22\x27,;}]{4,}|https?://[^\s/:]+:[^\s@/]+@)"
)


def safe_text(text):
    return SECRET.sub("[敏感信息已遮蔽]", text)


def reject_sensitive(value):
    if SECRET.search(json_text(value) if not isinstance(value, str) else value):
        raise Error("检测到疑似凭证，请移除敏感字段后重试")


KINDS = dict(chapter="chapters", session="sessions", decision="decisions",
             failure="failures", checkpoint="checkpoints", handoff="handoffs", conflict="conflicts")
FORMAL = {"chapter", "decision", "failure"}
STATES = {"draft", "unverified", "verified", "user_approved", "review_required", "deprecated", "superseded", "conflicted"}
VALIDITY_STATES = {
    "valid",
    "unverified",
    "source_changed",
    "review_required",
    "conflicted",
    "superseded",
    "deprecated",
    "source_missing",
    "historical",
}
IDENTITY_STATES = {"", "identified", "pending_identification"}
KNOWLEDGE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*$")
TASK_STATES = {"pending", "running", "blocked", "paused", "interrupted", "awaiting_user", "completed", "failed", "cancelled"}
PROVENANCE_TYPES = {
    "permanent_spec",
    "user_confirmed",
    "historical_measurement",
    "sample_parameter",
    "technical_verified",
    "ai_inferred",
}
LISTS = ("tags", "aliases", "keywords", "entities", "source_refs", "related_ids", "supersedes",
         "superseded_by", "affected_files", "affected_assets", "applicable_to", "evidence_ids")
STRINGS = ("scope", "provenance", "author_agent", "session_id", "task_id", "turn_id",
           "git_branch", "git_base_commit", "knowledge_key", "identity_state", "validity")


def default_validity(record_type, status):
    if record_type in {"checkpoint", "handoff"}:
        return "historical"
    if record_type == "conflict" or status == "conflicted":
        return "conflicted"
    if status == "superseded":
        return "superseded"
    if status == "deprecated":
        return "deprecated"
    if status == "review_required":
        return "review_required"
    if status in {"verified", "user_approved"}:
        return "valid"
    return "unverified"


def normalize_knowledge_key(value):
    if not value:
        return ""
    if not isinstance(value, str):
        raise Error("knowledge_key 必须为字符串")
    cleaned = value.strip().casefold()
    if len(cleaned) > 128 or not KNOWLEDGE_KEY_RE.fullmatch(cleaned):
        raise Error(f"无效的 knowledge_key 格式: {value}（应为小写点分标识，如 combat.controller.architecture）")
    return cleaned


def identifier(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def new_record(data, *, memory_id=None, old=None):
    timepoint = now()
    body = data.get("body", "")
    if not isinstance(body, str):
        raise Error("正文必须为非空文本")
    verification = data.get("verification", {})
    if not isinstance(verification, dict):
        raise Error("verification 需要独立的技术、视觉及用户确认状态")
    record_type = data.get("type", "chapter")
    status = data.get("status", "unverified")
    knowledge_key = normalize_knowledge_key(data.get("knowledge_key", ""))
    identity_state = data.get("identity_state")
    if not identity_state:
        if knowledge_key:
            identity_state = "identified"
        elif record_type in FORMAL:
            identity_state = "pending_identification"
        else:
            identity_state = ""
    validity = data.get("validity") or default_validity(record_type, status)
    defaults = {
        "scope": "project",
        "provenance": "",
        "author_agent": "manual",
    }
    computed = {
        "knowledge_key": knowledge_key,
        "identity_state": identity_state,
        "validity": validity,
    }
    return {
        "schema_version": data.get("schema_version", 2 if not old else old.get("schema_version", 2)),
        "id": memory_id or uid(), "title": data.get("title", ""),
        "type": record_type, "category": data.get("category", "00_project"),
        "summary": data.get("summary", ""), "created_at": old["created_at"] if old else timepoint,
        "updated_at": timepoint, "revision": old["revision"] + 1 if old else 1,
        "status": status,
        "verification": {key: verification.get(key, "unchecked") for key in ("technical", "visual", "user")},
        "content_hash": content_hash(body), **{key: data.get(key, []) for key in LISTS},
        **{key: computed[key] if key in computed else data.get(key, defaults.get(key, "")) for key in STRINGS},
        "body": body.strip(),
    }


V1_PROVENANCE_ALIASES = {
    "teacher_explicit": "",
    "official_material": "",
    "unverified_guess": "ai_inferred",
    "ai_explanation": "ai_inferred",
}


def validate_record(record, categories, *, allow_v1_provenance=False):
    reject_sensitive(record)
    if record.get("schema_version") not in (1, 2) or not identifier(record.get("id")):
        raise Error("无效记忆 ID 或数据结构版本")
    if record.get("type") not in KINDS or record.get("category") not in categories or record.get("status") not in STATES:
        raise Error("记忆类型、分类或状态无效")
    optional_str = {"provenance", "knowledge_key", "identity_state", "validity"}
    if any(not isinstance(record.get(k, "" if k in optional_str else None), int if k == "revision" else str)
           for k in ("title", "summary", "body", "revision", *STRINGS)):
        raise Error("记忆元数据类型无效")
    provenance = record.get("provenance", "")
    legacy = allow_v1_provenance and record["schema_version"] == 1 and provenance in V1_PROVENANCE_ALIASES
    if provenance and provenance not in PROVENANCE_TYPES and not legacy:
        raise Error(f"无效的知识来源属性: {provenance}")
    knowledge_key = record.get("knowledge_key", "")
    if knowledge_key:
        normalize_knowledge_key(knowledge_key)
    identity_state = record.get("identity_state", "")
    if identity_state not in IDENTITY_STATES:
        raise Error(f"无效的知识身份状态: {identity_state}")
    validity = record.get("validity", "")
    if validity and validity not in VALIDITY_STATES:
        raise Error(f"无效的知识有效性状态: {validity}")
    if record["revision"] < 1 or not record["title"].strip() or not record["summary"].strip() or not record["body"].strip():
        raise Error("标题、摘要、正文及修订号必填")
    if norm(record["title"]) in {"修改记录", "最新优化", "今天的工作", "继续完善", "第五次修改"}:
        raise Error("标题须说明对象和具体结果")
    if len(record["title"]) > 160 or len(record["summary"]) > 1000 or len(record["body"]) > 500_000:
        raise Error("记忆内容超过大小限制")
    optional_lists = {"applicable_to", "evidence_ids"}
    for k in LISTS:
        val = record.get(k, [] if k in optional_lists else None)
        if not isinstance(val, list) or any(not isinstance(v, str) for v in val):
            raise Error("标签与引用字段必须为字符串列表")
    for field in ("related_ids", "supersedes", "superseded_by"):
        if any(not identifier(value) for value in record[field]):
            raise Error("记忆引用需要合法 ID")
    for key in ("created_at", "updated_at"):
        try:
            if datetime.fromisoformat(record[key]).utcoffset() is None:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise Error("记忆时间字段须含时区") from None
    verification = record.get("verification")
    if not isinstance(verification, dict) or set(verification) != {"technical", "visual", "user"} or any(
            val not in {"unchecked", "passed", "failed", "approved", "rejected", "partial"}
            for val in verification.values()):
        raise Error("记忆验证状态无效")
    if record["status"] == "verified" and (verification["technical"] != "passed" or not record["source_refs"]):
        raise Error("技术验证通过须包含验证证据")
    if record["status"] == "user_approved" and (verification["user"] != "approved" or not record["source_refs"]):
        raise Error("用户确认须包含确认来源")
    if record.get("content_hash") != content_hash(record["body"]):
        raise Error("记忆正文指纹不符")


def serialize(record):
    metadata = {key: val for key, val in record.items() if key != "body"}
    return "---\n" + json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n---\n\n" + record["body"] + "\n"


def deserialize(text):
    first, sep, rest = text.partition("---\n")
    head, sep2, body = rest.partition("\n---\n")
    if first or not sep or not sep2:
        raise Error("缺少标准 Markdown 文件头")
    try:
        record = json.loads(head)
        if not isinstance(record, dict):
            raise ValueError
    except ValueError:
        raise Error("文件头须使用 JSON 形式的 YAML 1.2 映射") from None
    return {**record, "body": body.strip()}


def is_case_insensitive(path):
    """Detect whether the host filesystem at `path` is case-insensitive."""
    probe = Path(path)
    while not probe.exists():
        if probe == probe.parent:
            return os.name == "nt"
        probe = probe.parent
    alt = Path(str(probe).swapcase())
    if alt == probe:
        return os.name == "nt"
    try:
        return os.path.samefile(probe, alt)
    except OSError:
        return os.name == "nt"


def resource_key(path, cwd, directory=False):
    target = Path(path)
    if not target.is_absolute():
        target = Path(cwd) / target
    resolved = target.resolve()
    if resolved.suffix.casefold() == ".meta":
        resolved = resolved.with_suffix("").resolve()
    if resolved.suffix.lower() in {".blend1", ".blend2"}:
        resolved = resolved.with_suffix(".blend")
    key = resolved.as_posix()
    return (key.casefold() if is_case_insensitive(resolved) else key).rstrip("/"), bool(directory or resolved.is_dir())
