"""Read-only discovery using the installed Codex app-server."""
import json
from pathlib import Path
import queue
import subprocess
import threading

from .storage import Error, safe_text
from .install import hook_definition


def hook_listing(project):
    process = subprocess.Popen(["codex", "app-server", "--listen", "stdio://"],
                               cwd=project, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    incoming = queue.Queue()
    def read_lines():
        for line in process.stdout:
            incoming.put(line)
        incoming.put(None)

    reader = threading.Thread(target=read_lines, daemon=True)
    reader.start()

    def send(message):
        process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        process.stdin.flush()

    def response(request):
        while True:
            line = incoming.get(timeout=12)
            if line is None:
                raise Error("本机 Codex app-server 在返回 Hooks 状态前退出")
            result = json.loads(line)
            if result.get("id") == request:
                if "error" in result:
                    raise Error(safe_text(str(result["error"])))
                return result["result"]

    try:
        send({"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "xpm_doctor", "version": "1.0.0"}, "capabilities": {"experimentalApi": True}}})
        response(1)
        send({"method": "initialized"})
        send({"id": 2, "method": "hooks/list", "params": {"cwds": [str(project)]}})
        listing = response(2)
        hooks = []
        errors = []
        warnings = []
        for item in listing.get("data", []):
            for hook in item.get("hooks", []):
                event = hook.get("eventName", "")
                event = event[:1].upper() + event[1:]
                definition = hook_definition(Path(project), event)
                if (hook.get("statusMessage") in (None, f"XPM {event}") and hook.get("command") == definition["command"]
                        and hook.get("source") == "project" and hook.get("sourcePath")
                        and Path(hook["sourcePath"]).resolve() == (Path(project) / ".codex/hooks.json").resolve()):
                    hooks.append({key: hook.get(key) for key in
                                  ("eventName", "sourcePath", "trustStatus", "enabled", "source", "currentHash", "key")})
            errors.extend(item.get("errors", []))
            warnings.extend(item.get("warnings", []))
        return {"hooks": hooks, "errors": errors, "warnings": warnings}
    except queue.Empty:
        raise Error("本机 Codex app-server 未在时限内返回 Hooks 状态") from None
    finally:
        process.terminate()
        process.wait(timeout=10)
        reader.join(timeout=1)
        process.stdin.close()
        process.stdout.close()
