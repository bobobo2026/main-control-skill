"""Local Chrome fallback policy. Pure routing checks, no browser or network calls."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import tempfile
from uuid import UUID

HOME = Path.home() / ".codex"
FILE = HOME / "dayan-browser.json"
HEADER = "## 浏览器操作偏好（所有会话）"
UNAVAILABLE = {"missing", "connection_failed", "page_unavailable", "login_unavailable", "feature_unavailable"}
ERRORS = (ValueError, KeyError, OSError, TypeError, AttributeError, IndexError)
DENY = re.compile(
    r"(?:禁止|拒绝|不许|不准|不要|别|不得|不允许|不同意|不能(?!用时)|不用(?!问|再问)|不使用|不操作|无须使用|无需使用|不可(?:以)?使用|严禁|撤销|收回|停用|取消)"
    r"[^。！？\n]{0,32}(?:chrome|浏览器)|(?:chrome|浏览器).{0,12}(?:禁用|禁止|授权已撤销|不准用|不允许|别用|不要用)"
    r"|(?:仅限|只用|只能用|只能使用|仅使用|仅用|仅)(?:内置|iab)|禁用.{0,8}(?:chrome|浏览器)"
    r"|\b(?:do not|don't|never|no)\s+(?:use\s+|open\s+)?(?:local\s+)?(?:chrome|browser)\b", re.I)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def personal_section(text):
    if text.count(HEADER) != 1:
        raise ValueError("ambiguous preference")
    return re.split(r"(?m)^## ", text.split(HEADER)[1], maxsplit=1)[0].strip()


def request(ev, tid):
    item = ev.get("item", {})
    if (ev.get("type") == "item_completed" and ev.get("thread_id") == tid
            and item.get("type") == "UserMessage"):
        text = "".join(p["text"] for p in item["content"] if p.get("type") == "text")
        return text.partition("## My request:")[2].strip() if "## My request:" in text else text.strip()
    return None


def original(source, host_events):
    tid, turn, mid = (str(UUID(source[k])) for k in ("threadId", "turnId", "userMessageId"))
    matches = [request(e, tid) for e in host_events(tid, mid.encode())
               if e.get("turn_id") == turn and e.get("item", {}).get("id") == mid]
    text, = matches
    if not text:
        raise ValueError("missing user source")
    return text


def owned(path):
    st = path.stat()
    return (path.is_file() and not path.is_symlink() and st.st_nlink == 1
            and st.st_uid == os.getuid() and not st.st_mode & 0o022)


def load():
    if (HOME.is_symlink() or Path(os.environ.get("CODEX_HOME", HOME)).resolve() != HOME.resolve()
            or not owned(FILE) or FILE.stat().st_mode & 0o077):
        raise ValueError("unsafe browser policy")
    doc = json.loads(FILE.read_text())
    if (doc["version"] != 1 or doc["uid"] != os.getuid() or doc["host"] != platform.node()
            or doc["home"] != str(HOME) or doc["scope"] != "delegated-chrome-fallback"
            or doc["source"]["type"] != "userMessage" or not isinstance(doc["revoked"], list)):
        raise ValueError("invalid browser policy")
    return doc


def reference(pid, host_events):
    """Only an opaque binding travels in a dispatch. Check the original typed event locally."""
    try:
        doc = load()
        prefs = HOME / "AGENTS.md"
        if (not pid or doc["enabled"] is not True or "*" in doc["revoked"] or pid in doc["revoked"]
                or not owned(prefs) or digest(personal_section(prefs.read_text())) != doc["sectionHash"]):
            return None
        src = doc["source"]
        text = original(src, host_events)
        if (digest(text) != src["requestHash"] or DENY.search(text)
                or not re.search("内置|iab", text, re.I) or not re.search("chrome", text, re.I)
                or not re.search("不可用|无法|不支持|失败|不能用", text)
                or not re.search("直接(?:使用|用|切换)|自动(?:使用|切换)|允许", text)):
            return None
        return digest(json.dumps([src, doc["sectionHash"]], sort_keys=True))
    except ERRORS:
        return None


def revoke(data, actor, pid, host_events):
    if (data.get("verified") is not True or data.get("kind") != "userMessage"
            or data.get("scope") not in ("project", "all")):
        raise ValueError("invalid browser revocation")
    text = original(dict(data, threadId=actor), host_events)
    if (not re.search("Chrome|浏览器", text, re.I) or not re.search("撤销|取消|停用|不再|收回|禁止|关闭", text)):
        raise ValueError("unconfirmed browser revocation")
    target = "*" if data["scope"] == "all" else pid
    with FILE.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        doc = load()
        if target not in doc["revoked"]:
            doc["revoked"].append(target)
            with tempfile.NamedTemporaryFile("w", dir=HOME, delete=False) as f:
                json.dump(doc, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(f.name, FILE)
    return dict(revoked=True, scope=data["scope"])


def clear_since(tid, since, host_events):
    # Check only task-lifetime user restrictions, never tool output or forwarded prose.
    started = False
    for ev in host_events(tid, (b"UserMessage", b"task_started")):
        if ev.get("turn_id") == since:
            started = True
        if started and DENY.search(request(ev, tid) or ""):
            return False
    return started


def restricted(line):
    tools = line.get("tools", {})
    return (tools.get("iab", "unknown") not in UNAVAILABLE | {"allowed", "unknown", "unavailable"}
            or any(tools.get(k, "unknown") not in ("allowed", "unknown") for k in ("local_browser", "chrome")))


def current(route, host_events):
    access = route["access"]
    ref = access.get("chromeFallback")
    return bool(ref and not access.get("browserProhibited") and ref == reference(route["projectId"], host_events)
                and clear_since(route["main"], access.get("browserStart", route["mainTurn"]), host_events))


def plan(data, spec, main, host_events):
    prior = data.get("continueFrom") or {}
    previous = prior.get("access", {})
    since = previous.get("browserStart", prior.get("mainTurn", data["mainTurn"]))
    if (data.get("browserDenied", False) is not False or data.get("browserScopeVerified", True) is not True
            or previous.get("browserProhibited") or DENY.search("\n".join(data[k] for k in ("scope", "goal", "evidence")))):
        spec["browserProhibited"] = True
    elif not (data.get("browserSource") or previous.get("browserSource")):
        ref = reference(data["projectId"], host_events)
        if ref and clear_since(main, since, host_events):
            spec.update(chromeFallback=ref, browserStart=since)
    if spec.get("browserProhibited") and "local_browser" in spec["requiredTools"]:
        raise ValueError("本单限制优先，不可使用本机浏览器")


def decide(data, active):
    """Observed conditions are supplied by the worker at the point of use."""
    def stop(reason):
        return dict(allowed=False, next=reason)

    if (data.get("browserDenied") is not False or data.get("browserScopeVerified") is not True
            or data.get("hostGate") != "clear" or data.get("revoked") is not False):
        return stop("restricted")
    if data.get("previousSubmission") == "submitted":
        return stop("already_submitted")
    if data.get("previousSubmission") not in ("none", "verified_absent"):
        return stop("verify_result")
    if data.get("browserNeeded") is not True:
        return stop("prefer_api")
    state = data.get("iabState")
    if state == "usable":
        return stop("use_iab")
    if (state not in UNAVAILABLE or not active or data.get("browser") != "chrome"
            or data.get("hostAllowed") is not True):
        return stop("no_chrome_permission")
    return dict(allowed=True, next="chrome", window="Codex AI", isolatedTab=True, background=True)
