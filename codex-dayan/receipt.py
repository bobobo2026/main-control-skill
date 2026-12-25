"""Reserve a local handoff slot. No transport or permission-granting capability."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
from uuid import UUID


def digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def reserve(data):
    # Host observations and user consent must be checked by the calling executor.
    if not isinstance(data, dict) or any(data.get(k) is not True for k in
            ("matched", "explicitPermission", "hostAllowed", "finalAnswer", "soleChannel")):
        return None
    if (data.get("revoked") is not False or data.get("sourceKind") != "dispatch"
            or data.get("authorizationKind") != "userMessage"
            or data.get("mainStatus") != "idle" or data.get("turnStatus") != "completed"
            or data.get("event") not in ("decision", "dependency", "blocker", "summary")
            or data["event"] != data.get("trigger")):
        return None
    for field in ("taskId", "projectId", "main", "mainTurn", "source", "sourceTurn", "userMessageId"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            return None
    source, target = data["source"], data["main"]
    if (source != os.environ.get("CODEX_THREAD_ID") or source == target
            or data["mainTurn"] != data.get("latestMainTurn")
            or data["sourceTurn"] != data.get("assignedTurn")
            or any(str(UUID(t)) != t for t in (source, target))):
        return None

    role = runpy.run_path(str(Path(__file__).with_name("role.py")))
    rows = json.loads(role["REGISTRY"].read_text())
    members = [p for p in rows if any(t == p["main"] or t in p["threads"] for t in (source, target))]
    if len(members) != 1:
        return None
    project = members[0]
    if (source not in project["threads"] or target != project["main"]
            or project["project_id"] != data["projectId"]
            or role["project_root"](Path.cwd()) != Path(project["root"]).resolve()):
        return None

    # One irrevocable slot per dispatch turn also excludes competing sibling lines.
    scope = [data["projectId"], target, data["mainTurn"]]
    key = digest(scope + [data["taskId"], source, data["sourceTurn"], data["event"]])
    base = Path.home() / ".codex" / "dayan-receipts"
    base.mkdir(mode=0o700, exist_ok=True)
    if base.is_symlink() or base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o077:
        return None
    with (base / digest(scope)).open("x") as marker:
        marker.write(key)
        marker.flush()
        os.fsync(marker.fileno())
    return dict(reserved=True, main=target, key=key)


if __name__ == "__main__":
    try:
        result = reserve(json.load(sys.stdin))
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        result = None
    print(json.dumps(result or dict(reserved=False)))
