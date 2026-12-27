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
            # A fallback condition cannot stand in for an unconditional one-off grant.
            if (not re.search(positive,text,re.I)
                    or (re.search("内置|iab", text, re.I) and re.search("不可用|失败|不支持|无法|不能用|缺失", text))):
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


def local_project(project, *, child=None, since_ms=None, empty_since=None, protocol=False):
    """Read only this controller's native membership. Never infer an id from a directory."""
    from contextlib import closing
    import os
    from pathlib import Path
    import sqlite3

    home = Path.home() / ".codex"
    if (Path(os.environ.get("CODEX_HOME", home)).resolve() != home.resolve()
            or Path(os.environ.get("CODEX_SQLITE_HOME", home)).resolve() != home.resolve()):
        raise ValueError("当前宿主状态目录与登记环境不一致")
    paths = [p for p in home.glob("state_*.sqlite") if p.stem[6:].isdigit()]
    if not paths:
        return None
    if len(paths) != 1:
        raise ValueError("本机项目索引版本不唯一")
    path = paths[0]
    if home.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_uid != os.getuid():
        raise ValueError("本机项目索引身份不可信")
    root = Path(project["root"]).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        member = """SELECT t.project_id,t.cwd,t.created_at_ms
                    FROM threads t JOIN projects p ON p.id=t.project_id
                    WHERE t.id=? AND t.archived=0
                      AND t.attached_thread_parent_id IS NULL"""
        row = db.execute(member+" AND t.thread_source='user'", (project["main"],)).fetchone()
        if not row or not row[0] or not Path(row[1]).is_absolute() or Path(row[1]).resolve() != root:
            raise ValueError("本机主控未关联有效原生项目或目录不一致")
        pid = row[0]
        roots = db.execute("SELECT path FROM project_roots WHERE project_id=?", (pid,)).fetchall()
        if len(roots) != 1 or not Path(roots[0][0]).is_absolute() or Path(roots[0][0]).resolve() != root:
            raise ValueError("本机项目根目录缺失、冲突或不唯一")
        if empty_since is not None and db.execute("""SELECT 1 FROM threads
                WHERE (project_id=? OR cwd=?) AND (created_at_ms IS NULL OR created_at_ms>=?)
                LIMIT 1""", (pid, str(root), empty_since)).fetchone():
            raise ValueError("原预检后已有可能关联的会话，保留原单")
        if child is not None:
            # threadSource is optional analytics metadata on the protocol. Only the
            # separately attested new standalone protocol session may omit it.
            source = (" AND (t.thread_source='user' OR (t.thread_source IS NULL AND "
                      "t.source IN ('appServer','app_server','vscode','cli')))" if protocol
                      else " AND t.thread_source='user'")
            target = db.execute(member + source + """ AND t.project_id=? AND t.created_at_ms>=?
                    AND EXISTS (SELECT 1 FROM threads m WHERE m.id=?
                      AND m.creator_user_id IS t.creator_user_id
                      AND m.creator_account_id IS t.creator_account_id)""",
                                (child, pid, since_ms, project["main"])).fetchone()
            if (child == project["main"] or not target or not Path(target[1]).is_absolute()
                    or Path(target[1]).resolve() != root):
                raise ValueError("新线不属于本次同项目创建")
        return dict(projectId=pid, hostId="local", source="threads/projects/project_roots")
