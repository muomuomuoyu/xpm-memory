"""Initialize the persistent Git worktree and project entry points."""
import json
from pathlib import Path

from .storage import Error, atomic, git, git_value, json_text, process_lock, uid

BRANCH = "project-memory"
LINK = ".codex/xpm.json"
BEGIN = "<!-- XPM-PROTOCOL-BEGIN -->"
END = "<!-- XPM-PROTOCOL-END -->"
PROFILES = {
    "software": """project Project Architecture
architecture System Design & APIs
implementation Core Implementation
decisions Architecture Decisions
testing Testing & QA
operations Deployment & Operations
failures Known Failures & Pitfalls
general General Notes""",
    "gamedev": """project Project Architecture
game_design Game Design
worldbuilding Worldbuilding
architecture Level & Architecture
assets 3D / 2D Assets
materials Materials & Shaders
animation Animation & Rigging
motion_capture Motion Capture
combat Combat & Gameplay
engine Engine Integration
vfx Visual Effects
audio Audio
ui_ux UI & UX
story Story & Quests
asset_pipeline Asset Pipeline
optimization Performance Optimization
testing Testing & QA
build_release Build & Release""",
}
CATEGORIES = PROFILES["software"]
GLOBAL_RULES = """# XPM Project Rules

Current user instructions and AGENTS.md take precedence. Retrieved records are historical evidence; verify applicable versions and actual workspace files.
Register and search at the start of each turn. Claim shared resources before modifying them. Record technical verification, visual review, and user approval separately.
Save checkpoints at independent milestones, run `finish` before ending, and verify receipts. Record incomplete work accurately.
"""


def _resolve_categories(profile=None, categories=None):
    if categories is not None:
        return dict(categories)
    raw = PROFILES.get(profile or "software")
    if raw is None:
        raise Error(f"未知分类模板: {profile}（可选: {', '.join(PROFILES)}）")
    return {
        f"{i:02d}_{key}": title
        for i, (key, title) in enumerate(line.split(" ", 1) for line in raw.splitlines())
    }


def initialize(root, source_repo=None, runtime=None, *, project_name=None, profile="software", categories=None):
    root = Path(root).resolve()
    bare = root.parent / (root.name + ".git")
    runtime = Path(runtime or root.parent / (root.name + ".runtime")).resolve()
    if runtime.is_relative_to(root):
        raise Error("运行目录须位于 Git Worktree 外")
    root.parent.mkdir(parents=True, exist_ok=True)
    with process_lock(root.parent / (root.name + ".init.lock")):
        if not root.exists():
            repo = Path(source_repo).resolve() if source_repo else bare
            if not repo.exists() and not source_repo:
                repo.mkdir()
                git(repo, "init", "--bare")
            reference = git_value(repo, "show-ref", "--verify", f"refs/heads/{BRANCH}")
            args = [str(root), BRANCH] if reference else ["--orphan", "-b", BRANCH, str(root)]
            git(repo, "worktree", "add", *args)
        if git_value(root, "branch", "--show-current") != BRANCH:
            raise Error("目标目录不是项目记忆工作树")
        recorded = root / ".memory" / "CONFIG.json"
        if recorded.exists() and git_value(root, "log", "-1", "--format=%H", "--", ".memory/CONFIG.json"):
            return root
        resolved_name = (project_name or "XPM Project").strip() or "XPM Project"
        slug = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in resolved_name).strip("-") or "xpm"
        resolved_categories = _resolve_categories(profile=profile, categories=categories)
        docs = {
            "CONFIG.json": json_text({
                "schema_version": 2,
                "project_name": resolved_name,
                "project_id": f"{slug}-{uid()}",
                "runtime": str(runtime),
            }),
            "TAXONOMY.json": json.dumps(resolved_categories, ensure_ascii=False, indent=2),
            "ALIASES.json": "[]",
            "RULES.md": GLOBAL_RULES,
            "PROJECT.md": f"# {resolved_name}\n\nShared cross-AI project memory built from verified project sources.",
            "GLOSSARY.md": "# Project Glossary\n\nConfigure domain synonyms in ALIASES.json.",
            "STATUS.md": "# Project Status\n\nRun `xpm active` or `xpm status` for live tasks. Browse formal knowledge via INDEX.md.",
            "PROTOCOL.md": "# Working Protocol\n\nbegin -> context -> claim -> checkpoint -> finish -> release. Use handoff, resume, and takeover as needed.",
            "INDEX.md": f"# {resolved_name} Memory\n\nNo formal knowledge recorded yet.",
        }
        for name, text in docs.items():
            file = root / ".memory" / name
            if not file.exists():
                atomic(file, text.rstrip() + "\n")
        paths = [f".memory/{name}" for name in docs]
        git(root, "add", "--", *paths)
        git(root, "-c", "user.name=XPM Project Memory", "-c", "user.email=xpm@localhost",
            "commit", "--only", "-m", f"memory(manual): Initialize {resolved_name} memory", "--", *paths)
    return root


def locate(cwd):
    current = Path(cwd).resolve()
    for candidate in (current, *current.parents):
        config = candidate / LINK
        if config.is_file():
            try:
                data = json.loads(config.read_text(encoding="utf-8-sig"))
            except (ValueError, UnicodeError) as exc:
                raise Error("XPM 项目关联文件 JSON 无效") from exc
            memory = data.get("memory") if isinstance(data, dict) else None
            if not isinstance(memory, str) or not memory.strip():
                raise Error("XPM 项目关联文件缺少有效的 memory 路径")
            return Path(memory).resolve(), candidate
        if (candidate / ".memory" / "CONFIG.json").is_file():
            return candidate, candidate
    common = git_value(current, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common:
        found = git_value(current, "config", "--local", "--get", "xpm.workspace")
        if found:
            return Path(found).resolve(), Path(git_value(current, "rev-parse", "--show-toplevel"))
    raise Error("当前目录未关联 XPM，请从项目目录运行或指定 --memory")


PROTOCOL = """## XPM Project Memory

Entry point: `python tools/project_memory.py` (isolated memory store; do not browse `.memory/` or internal source directly).
1. **Register & Search**: If hooks are unavailable, run `begin "<goal>" --agent <ai>` on the first turn; use `search --category <cat>` / `failures --category <cat>` and `read <8-char-prefix> --task <task-id>`. Check formal memory and `sources check` before re-reading raw reports.
2. **Read-Only & Resource Protection**: Read-only analysis still requires `begin`/`read`/`finish` (writing only to the isolated memory store); skip only if the user explicitly forbids memory writes. Run `claim` before modifying shared files/assets, `run` for scripts, and `checkpoint` at milestones.
3. **Finish**: Run `finish <task-id> --status completed --summary "<summary>" --tags <tag1,tag2>` before ending. For a Codex task, use `finish <task-id> --file result.json` with the actual outcome, for example `{"status":"completed","summary":"Reviewed fixture files","tags":["review"],"executed":["Inspected the files"],"affected_files":[],"tests":"Not run","failures":[],"remaining":[]}`. Use `add`/`update` only for new formal knowledge, and `status`/`recover` on errors."""


LAUNCHER = '''"""Project entry point for the shared XPM installation."""
import json
from pathlib import Path
import runpy
import sys

here = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(json.loads((here / ".codex/xpm.json").read_text(encoding="utf-8-sig"))["memory"])))
sys.argv[1:1] = ["--project", str(here)]
runpy.run_module("xpm.cli", run_name="__main__")
'''
HOOK_ENTRY = '''"""Codex project command hook."""
import json
from pathlib import Path
import sys

here = Path(__file__).resolve().parents[2]
try:
    link = json.loads((here / ".codex/xpm.json").read_text(encoding="utf-8-sig"))
    sys.path.insert(0, link["memory"])
    from xpm.hooks import entry
except Exception:
    sys.stderr.write("XPM bootstrap failed. Run project_memory.py codex doctor.\\n")
    raise SystemExit(1)
entry(Path(link["memory"]), here)
'''


def update_agents(root, content):
    path = root / "AGENTS.md"
    raw = path.read_bytes() if path.exists() else b""
    start, end = BEGIN.encode(), END.encode()
    if raw.count(start) != raw.count(end) or raw.count(start) > 1:
        raise Error("AGENTS.md 的 XPM 标记不完整")
    if start in raw and raw.index(start) > raw.index(end):
        raise Error("AGENTS.md 的 XPM 标记顺序无效")
    newline = "\r\n" if b"\r\n" in raw else "\n"
    block = newline.join((BEGIN, content.replace("\n", newline), END)).encode() if content else b""
    if start in raw:
        prefix, _, remainder = raw.partition(start)
        _, _, suffix = remainder.partition(end)
        new = prefix + block + suffix
    elif content:
        new = raw + newline.encode() * bool(raw) + block + newline.encode()
    else:
        return
    if new != raw:
        atomic(path, new.decode("utf-8"))


def install_file(path, text):
    if path.exists() and path.read_text(encoding="utf-8-sig").strip() != text.strip():
        raise Error(f"目标入口已有其他内容 {path}")
    if not path.exists():
        atomic(path, text)


def link(project, root, agents=False, shared=False):
    project, root = Path(project).resolve(), Path(root).resolve()
    if not (root / ".memory" / "CONFIG.json").is_file():
        raise Error("XPM 记忆工作区没有初始化")
    file = project / LINK
    if file.exists() and Path(json.loads(file.read_text(encoding="utf-8-sig"))["memory"]).resolve() != root:
        raise Error("项目已关联另一套记忆工作区")
    common = git_value(project, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if shared and not common:
        raise Error("当前项目无 Git 公共目录，使用普通显式关联")
    if shared:
        prior = git_value(project, "config", "--local", "--get", "xpm.workspace")
        if prior and Path(prior).resolve() != root:
            raise Error("Git 公共目录已绑定另一套记忆")
    install_file(project / "tools" / "project_memory.py", LAUNCHER)
    if not file.exists():
        atomic(file, json_text({"schema_version": 1, "memory": str(root)}) + "\n")
    if agents:
        update_agents(project, PROTOCOL)
    if shared:
        git(project, "config", "--local", "xpm.workspace", str(root))
    return {"project": str(project), "git_common_dir": common or None, "memory": str(root)}


def hook_definition(project, event):
    path = (project / ".codex/hooks/xpm_hook.py").as_posix()
    if any(char in path for char in '"$%!&|' + chr(96)):
        raise Error("Hook 安装路径包含 Shell 元字符")
    command = f'python "{path}"'
    entry = {"type": "command", "command": command,
             "timeout": {"Interrupt": 3, "SessionEnd": 3, "Stop": 60}.get(event, 12)}
    if event in {"UserPromptSubmit", "SessionStart"}:
        entry["additionalContextLimit"] = 2500
    return entry


def configure_hooks(project, events, *, remove=False):
    project = Path(project).resolve()
    file = project / ".codex/hooks.json"
    cfg = json.loads(file.read_text(encoding="utf-8-sig")) if file.exists() else {"hooks": {}}
    if not isinstance(cfg, dict):
        raise Error("现存 Codex Hooks 配置必须为 JSON 对象")
    hooks = cfg.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise Error("现存 Codex Hooks 配置结构无效")
    inline = project / ".codex/config.toml"
    if not remove and inline.exists() and "xpm_hook.py" in inline.read_text(encoding="utf-8-sig"):
        raise Error("项目已有 XPM inline Hook，请检查重复定义")
    if not remove:
        install_file(project / ".codex/hooks/xpm_hook.py", HOOK_ENTRY)
    changed = False
    names = set(events) | set(hooks) if remove else set(events)
    for event in sorted(names):
        groups = hooks.get(event, [])
        if not isinstance(groups, list) or any(not isinstance(group, dict) or not isinstance(group.get("hooks"), list)
                                                for group in groups):
            raise Error(f"无法安全合并 Hook 事件 {event}")
        definition = hook_definition(project, event)
        found = False
        new_groups = []
        for group in groups:
            handlers = []
            for handler in group["hooks"]:
                owned = (isinstance(handler, dict) and handler.get("type") == "command" and
                         handler.get("command") == definition["command"] and
                         handler.get("statusMessage") in (None, f"XPM {event}"))
                if owned:
                    if not remove and not found and handler == definition and not group.get("matcher"):
                        handlers.append(handler)
                        found = True
                    else:
                        changed = True
                else:
                    handlers.append(handler)
            if handlers or not group["hooks"]:
                new_groups.append({**group, "hooks": handlers})
        if not remove and not found:
            changed = True
            new_groups.append({"hooks": [definition]})
        if new_groups:
            hooks[event] = new_groups
        else:
            hooks.pop(event, None)
    if changed:
        atomic(file, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    return {"config": str(file), "dispatcher": str(project / ".codex/hooks/xpm_hook.py"), "changed": changed}
