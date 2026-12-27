"""Local standing consent. Installation never creates or extends a grant."""
import fcntl
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from uuid import UUID

FILE = Path.home() / ".codex/dayan-grant.json"
OPS = {"create", "dispatch", "return"}


def load():
    if FILE.is_symlink():
        raise ValueError("unsafe grant")
    if not FILE.exists():
        return None
    st = FILE.stat()
    if not FILE.is_file() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("unsafe grant")
    g = json.loads(FILE.read_text())
    src = g["source"]
    if (g["version"] != 1 or g["uid"] != os.getuid() or g["scope"] != "registered-project-local"
            or src["type"] != "userMessage" or not src["text"].strip()
            or any(str(UUID(src[k])) != src[k] for k in ("threadId", "turnId", "userMessageId"))
            or not isinstance(g["revocations"], list) or not set(g["operations"]) <= OPS):
        raise ValueError("invalid grant")
    return g


def status(pid):
    g = load()
    if g is None or not pid:
        return dict(operations=[])
    ops = set(g["operations"])
    for r in g["revocations"]:
        if r["projectId"] in ("*", pid):
            ops.difference_update(r["operations"])
    return dict(operations=sorted(ops), source=g["source"])


def permitted(pid, op, mid, standing):
    info = status(pid)
    if not standing and mid != info.get("source", {}).get("userMessageId"):
        return True  # separate, directly verified one-off permission
    return op in info["operations"] and mid == info["source"]["userMessageId"]


def command(d):
    role = runpy.run_path(str(Path(__file__).with_name("role.py")))
    rows = json.loads(role["REGISTRY"].read_text())
    actor = os.environ["CODEX_THREAD_ID"]
    p, = [p for p in rows if actor == p["main"] or actor in p["threads"]]
    pid = p["project_id"]
    if (not pid or d["projectId"] != pid or not p["main"]
            or role["project_root"](Path.cwd()) != Path(p["root"]).resolve()):
        raise ValueError("project mismatch")
    if d["action"] == "revokeChrome":
        handoff = runpy.run_path(str(Path(__file__).with_name("handoff.py")))
        return handoff["BROWSER"]["revoke"](d, actor, pid, handoff["host_events"])
    if d["action"] == "revoke":
        if (d["kind"] != "userMessage" or d["verified"] is not True
                or d["scope"] not in ("project", "all") or not d["operations"]
                or not set(d["operations"]) <= OPS or not d["text"].strip()):
            raise ValueError("invalid revocation")
        with FILE.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            g = load()
            if not g:
                raise ValueError("no grant")
            record = dict(projectId=pid if d["scope"] == "project" else "*",
                          operations=d["operations"], threadId=actor, text=d["text"],
                          userMessageId=str(UUID(d["userMessageId"])), turnId=str(UUID(d["turnId"])))
            if record not in g["revocations"]:
                g["revocations"].append(record)
                with tempfile.NamedTemporaryFile("w", dir=FILE.parent, delete=False) as f:
                    json.dump(g, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(f.name, FILE)
            return dict(revoked=True, **status(pid))
    op = d["action"]
    target = d.get("target")
    if (op not in OPS or d["hostAllowed"] is not True or d["denied"] is not False
            or d["verified"] is not True or not permitted(pid, op, d["userMessageId"], True)):
        return dict(allowed=False)
    if op == "create":
        ok = actor == p["main"] and target is None and d.get("creationConditionsMet") is True
    else:
        ok = (target != actor and not any(target in q["threads"] or target == q["main"]
                                         for q in rows if q is not p) and
              ((op == "dispatch" and actor == p["main"] and target in p["threads"])
               or (op == "return" and target == p["main"] and actor in p["threads"])))
    return dict(allowed=ok)


if __name__ == "__main__":
    try:
        result = command(json.load(sys.stdin))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        result = dict(allowed=False, error=str(exc))
    print(json.dumps(result, ensure_ascii=False))
