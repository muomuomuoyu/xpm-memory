"""Per-turn hook opt-out decisions, kept outside project memory and Git."""
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .storage import Error, atomic, process_lock


# Keep the operation and its object together: pausing updates of the handoff
# record, for example, is narrower than forbidding persistence of this turn.
OPT_OUT = re.compile(
    r"\bno memory persistence\b"
    r"|\b(?:do not|don['’]t|never)\s+(?:write|save|store|persist|record|add|update)\s+"
    r"(?:(?:any|a|the|project|persistent|long[- ]term)\s+)*(?:memor(?:y|ies)|xpm)\b"
    r"|\b(?:do not|don['’]t|never)\s+(?:write|save|store|persist|record|add)\s+"
    r"(?:(?:this|that|anything|it|the|my|our|any|conversation|request|chat|prompt|turn|message|data|part)\s+){0,6}"
    r"(?:in|into|to)\s+(?:(?:the|project|your|persistent|long[- ]term)\s+)*(?:memory|xpm)\b"
    r"|\b(?:do not|don['’]t|never)\s+remember\s+(?:this|that|our|my)\b"
    r"|(?:禁止|不要|别|勿|不得|不允许|跳过|关闭)(?:再|继续|自动|使用|任何|向)?"
    r"(?:把|将)?(?:这(?:一|段|条|个)?(?:轮|次|段)?(?:的)?(?:对话|内容|消息|请求|提示|交流)?|本轮(?:内容|对话)?)?"
    r"(?:写入|写进|写|保存|存入|记录|记入|持久化|更新|登记)(?:到|进|至)?"
    r"(?:任何)?(?:项目|长期|共享|本地|系统)?(?:记忆|XPM)"
    r"|(?:禁止|不要|别|勿|不得)(?:持久化|记住)(?:本轮|本次|这段|当前)(?:对话|内容|消息)",
    re.I,
)


def _digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=True).encode()).hexdigest()


def suppressed(root, adapter, session, turn, prompt=None):
    """Suppress this delivery, retaining only opaque session/turn decisions.

    Only a previously unseen allowed turn can resume a suppressed session.
    Turnless events and retries cannot show that the user started a new turn.
    """
    if not isinstance(session, str) or not session.strip():
        return bool(isinstance(prompt, str) and OPT_OUT.search(prompt))
    opted_out = isinstance(prompt, str) and OPT_OUT.search(prompt) is not None
    turn_key = _digest(turn) if isinstance(turn, str) and turn else ""
    try:
        identity = str(os.getuid()) if hasattr(os, "getuid") else getpass.getuser()
        private = Path(tempfile.gettempdir()) / ("xpm-hook-consent-" + _digest(identity)[:20])
        file = private / (_digest(str(Path(root).resolve()), adapter, session.strip()) + ".json")
        register_turn = bool(turn_key and isinstance(prompt, str) and prompt.strip())
        if not (opted_out or register_turn) and not private.is_symlink() and not private.exists():
            return False
        private.mkdir(mode=0o700, exist_ok=True)
        info = private.lstat()
        if not stat.S_ISDIR(info.st_mode) or (hasattr(os, "getuid") and
                (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077)):
            return True
        if not (opted_out or register_turn) and not file.exists() and not file.is_symlink():
            return False
        lock = file.with_suffix(".lock")
        if lock.is_symlink() or file.is_symlink():
            return True
        with process_lock(lock):
            data = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {"current": False, "denied": []}
            allowed = data.setdefault("allowed", [])
            if turn_key and turn_key in data["denied"]:
                return True
            if opted_out:
                if turn_key:
                    data["denied"].append(turn_key)
                data["current"] = True
                atomic(file, json.dumps(data))
                return True
            if register_turn and turn_key not in allowed:
                allowed.append(turn_key)
                data["current"] = False
                atomic(file, json.dumps(data))
                return False
            return bool(data["current"])
    except (Error, OSError, ValueError, KeyError, TypeError):
        # If the decision cannot be read safely, do not persist this event.
        return True
