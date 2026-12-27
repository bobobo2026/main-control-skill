"""Project-scoped observations, not grants. Never start tools or write to a session."""
import json


def observe(session_file, source, turn=None):
    """Read only turn metadata. Missing or inconsistent evidence never grants writes."""
    unknown = dict(approval="unknown", sandbox="unknown", turn=None)
    try:
        with session_file(source).open("rb") as stream:
            header = json.loads(stream.readline())
            if header.get("type") != "session_meta" or header["payload"]["id"] != source:
                return unknown
            last = unknown
            for line in stream:
                if b'turn_context' not in line and b'task_started' not in line:
                    continue
                row = json.loads(line)
                data = row["payload"]
                seen = data.get("turn_id")
                if not seen or (turn and seen != turn):
                    continue
                if row["type"] == "event_msg" and data.get("type") == "task_started":
                    last = unknown
                if row["type"] != "turn_context":
                    continue
                sandbox = (data.get("sandbox_policy") or {}).get("type")
                if (data.get("active_permission_profile") or {}).get("id") == ":read-only":
                    sandbox = "read-only"
                if sandbox not in ("read-only", "workspace-write", "danger-full-access"):
                    sandbox = "unknown"
                policy = data.get("approval_policy")
                if policy not in ("never", "on-request", "on-failure", "untrusted"):
                    policy = "unknown"
                last = dict(turn=seen, sandbox=sandbox, approval=policy)
            return last
    except (ValueError, TypeError, OSError, AttributeError, KeyError):
        return unknown


def requirements(data):
    spec = data["access"]
    mode, tools = spec["mode"], spec["requiredTools"]
    if (mode not in ("read", "workspace", "external") or not isinstance(tools, list)
            or not all(isinstance(t, str) and t.strip() for t in tools)
            or type(spec.get("requireReturn", False)) is not bool):
        raise ValueError("请核对读写范围、必需工具和回执要求")
    return dict(mode=mode, requiredTools=sorted(set(tools)), requireReturn=spec.get("requireReturn", False))


def checkout(spec, line, observed, *, cold_verified=False):
    """The caller must check live host state. A tool name or model is not permission."""
    status = line.get("status") or {}
    expected = "notLoaded" if cold_verified else "idle"
    if status.get("type") != expected or status.get("activeFlags"):
        return "线程未空闲或状态未核实"
    if line.get("denied") is True:
        return "明确拒绝，不可重试"
    for tool in spec["requiredTools"]:
        if line.get("tools", {}).get(tool) != "allowed":
            return "必需工具未获许可"
    scope = observed["sandbox"]
    if spec["mode"] != "read":
        if scope not in ("workspace-write", "danger-full-access") or line.get("writeVerified") is not True:
            return "未核实目标路径可写"
        if spec["mode"] == "external" and scope != "danger-full-access":
            return "沙箱外路径未核实"
    return None


def receipt_access(observed, line):
    # The project workspace and ~/.codex/dayan-handoffs are distinct write scopes.
    return (observed["sandbox"] != "read-only" and line.get("canWriteReceipts") is not False
            and (observed["sandbox"] == "danger-full-access" or line.get("canWriteReceipts") is True))


def fits_current_turn(route, observed):
    """Recheck a new assignment against the worker's real, possibly changed sandbox."""
    scope = observed["sandbox"]
    spec = route.get("access")
    if spec and spec["mode"] != "read":
        if scope not in ("workspace-write", "danger-full-access"):
            return False
        if spec["mode"] == "external" and scope != "danger-full-access":
            return False
    if route["channel"] != "record" and scope == "read-only":
        return False
    if spec and route["channel"] != "record" and scope != "danger-full-access":
        return spec.get("ledgerVerified") is True
    return True


def local_reference(data, spec, main, host_events):
    """Attach a reference, never a new grant. Current scope and host checks stay mandatory."""
    if "local_browser" not in spec["requiredTools"]:
        return None
    if data.get("browserDenied") is not False or data.get("browserScopeVerified") is not True:
        raise ValueError("未核实本单浏览器许可或本次禁用，请选无需本机浏览器的路径")
    prior = data.get("continueFrom") or {}
    ref = data.get("browserSource") or prior.get("access",{}).get("browserSource")
    if not ref:
        raise ValueError("缺少本单用户原始浏览器许可")
    if ref["turnId"] != data["mainTurn"] and ref != prior.get("access",{}).get("browserSource"):
        raise ValueError("不能从无关委托继承浏览器许可")
    if ref["threadId"] != main or not specific_consent(ref, host_events):
        raise ValueError("浏览器原始许可缺失、已撤销或无法核实")
    return {key:ref[key] for key in ("threadId","turnId","userMessageId")}


def specific_consent(ref, host_events):
    """Reject non-user sources, generic grants and explicit prohibitions. Not a semantic grant."""
    import re
    named = r"(?:本地|本机|我的)(?:已登录的?)?浏览器|Chrome|Safari|Edge"
    denied = r"(?:不得|别|禁|拒绝|不要|不可|不许|不能|不准|不允许|不同意|暂不|不再).{0,28}(?:"+named+r"|浏览器)"
    positive = r"(?:允许|同意|授权|可以|请|使用|打开).{0,24}(?:"+named+r")"
    found = False
    for ev in host_events(ref["threadId"], b'UserMessage'):
        item = ev.get("item",{})
        if (ev.get("type") != "item_completed" or ev.get("thread_id") != ref["threadId"]
                or item.get("type") != "UserMessage"):
            continue
        if not found and (ev.get("turn_id") != ref["turnId"] or item.get("id") != ref["userMessageId"]):
            continue
        text = "".join(c["text"] for c in item["content"] if c.get("type") == "text")
        text = text.split("## My request:")[-1].strip()
        if re.search(denied,text,re.I) or re.search("撤销|取消授权|收回授权",text):
            return False
        if not found:
            if not re.search(positive,text,re.I):
                return False
            found = True
    return found


def completed(session_file, project_root, project, tid, turn, *, answer=None, parent=None):
    """Corroborate a fresh host read with the last local lifecycle, never a title or preview."""
    from pathlib import Path
    try:
        with session_file(tid).open("rb") as stream:
            header = json.loads(stream.readline())
            root = Path(project["root"]).resolve()
            if (header["type"] != "session_meta" or header["payload"]["id"] != tid
                    or project_root(header["payload"]["cwd"]) != root):
                return False
            started = finished = False
            for line in stream:
                if not line.endswith(b"\n"):
                    return False
                if not any(tag in line for tag in (b'task_started', b'task_complete', b'turn_aborted', b'turn_context')):
                    continue
                row = json.loads(line)
                ev = row["payload"]
                if row["type"] == "turn_context":
                    if ev.get("turn_id") != turn or project_root(ev.get("cwd", root)) != root:
                        started = finished = False
                    continue
                if row["type"] != "event_msg":
                    continue
                if ev["type"] == "task_started":
                    started = ev.get("turn_id") == turn
                    if parent:
                        attr = ev.get("turn_attribution") or {}
                        started = (started and attr.get("turn_trigger") == "app_tool_send_message"
                                   and attr.get("turn_id") == turn and attr.get("parent_turn_id") == parent)
                    finished = False
                elif ev["type"] in ("task_complete", "turn_aborted"):
                    finished = (started and ev["type"] == "task_complete" and ev.get("turn_id") == turn
                                and (answer is None or ev.get("last_agent_message") == answer))
                    started = False
            return finished
    except (ValueError, TypeError, OSError, AttributeError, KeyError):
        return False
