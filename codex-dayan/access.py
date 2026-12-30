"""Project-scoped observations, not grants. Never start tools or write to a session."""
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
from uuid import UUID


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
    if spec and spec.get("requireReturn") and "unknown" in (scope, observed["approval"]):
        return False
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


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _owned(path):
    stat = path.stat()
    return (path.resolve() == path and path.is_file() and stat.st_uid == os.getuid()
            and stat.st_nlink == 1 and not stat.st_mode & 0o022)


# Only a direct whole request or a complete binding directive with a separately
# corroborated same-turn registration. Never strip quotes or pasted prefixes.
_PROJECT = r"(?:(?:本|该|这个)?项目的?)?"
_BIND = re.compile(rf"请?(?:你(?:是|来|来做|担任){_PROJECT}(?:大衍|主控|执行CEO全权负责)"
                   rf"|(?:[将把]?当前会话绑定为|绑定当前会话为){_PROJECT}主控)[。！!]?")
_ROLE_CHANGE = re.compile(r"解绑|撤销|收回|取消绑定|解除绑定|重新绑定|改绑|重绑|--unbind|不再由你"
                          r"|(?:换|转交|(?<!识)别|取消|停用|不再|不是|不当|解除|接任|担任|交给|绑定|改为|改成|代替).{0,48}(?:主控|大衍)"
                          r"|(?:主控|大衍).{0,48}(?:换|改由|交给|转移|移交|切到|取消|停用|解除|不再|改成|改为|撤掉)")


# Role ownership and task routing are different. Strip only the transfer
# verb of a task explicitly addressed to another named controller. Keep
# language about who owns the role, or revokes/replaces it, fail-closed.
_REVIEW_HANDOFF = re.compile(r"(?:请把|(?:本项目)?主控负责把)(?:比对|核对|核验|复核|验收)任务"
                             r"转交给(?:独立)?(?:核验|质量|复核|验收|测试|质检)主控(?:处理)?[。！!]?")
_TASK_TRANSFER = re.compile(r"((?:修复|工单|任务)(?:单独|单次)?|授权本次)转交给?"
                            r"(?=[\w-]{1,40}主控(?:[。？！、，：；”」』\"\s]|$))")
_DIRECT = re.compile(rf"请?你(?:是|担任){_PROJECT}主控，完成绑定并核验项目归属。"
                     r"(?:你的(?:唯一|主要|核心|首要|工作|当前|首个|第一个|最终)?目标是([^。！？；：\n]{1,180})。)?")


def _role_change(text):
    text = "".join(text.split())
    # Here 主控 may be the sender as well as the recipient. Require an
    # unambiguous task object and no extra clause before excluding the sentence.
    if _REVIEW_HANDOFF.fullmatch(text):
        return False
    if re.search(r"(?:主控|大衍)(?:权限|权|角色|职责|身份|绑定|归属)?[^。？！、，：；]{0,12}(?:转交|移交|让位)", text):
        return True
    if re.search(r"(?:修复|工单|任务)(?:单独|单次)?转交给", text):
        text = _TASK_TRANSFER.sub(r"\1", text)
    return bool(_ROLE_CHANGE.search(text))


def _registration(index, project, pid, turn, ordinal, item):
    """Corroboration only. A command or its rendered output cannot grant a role."""
    argv = item["command"]
    command = "python3 ~/.codex/skills/codex-dayan/role.py --bind"
    root = Path(project["root"]).resolve()
    _require(argv in (["/bin/zsh", "-lc", command], ["/bin/zsh", "-c", command])
             and item["status"] == "completed" and type(item["exit_code"]) is int and item["exit_code"] == 0
             and item["source"] == "unified_exec_startup"
             and item["cwd"] in (str(root), root.as_uri()), "绑定操作不属于本机项目或未成功")
    with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        rows = db.execute("""SELECT item_json FROM thread_items WHERE thread_id=? AND turn_id=?
                AND item_id=? AND rollout_ordinal=? AND item_type='commandExecution'""",
                (project["main"], turn, item["id"], ordinal)).fetchall()
    _require(len(rows) == 1, "缺少同轮唯一绑定操作投影")
    view = json.loads(rows[0][0])
    _require(view["id"] == item["id"] and view["type"] == "commandExecution"
             and shlex.split(view["command"]) == argv and view["cwd"] == str(root)
             and view["source"] == "unifiedExecStartup" and view["status"] == "completed"
             and type(view["exitCode"]) is int and view["exitCode"] == 0
             and view["aggregatedOutput"] == item["aggregated_output"],
             "绑定操作与本机历史投影不一致")
    result = json.loads(item["aggregated_output"])
    # A first --bind can precede native project enrollment. Require today's
    # registration to agree with the native project when the old ID was null.
    original_id = result["project_id"]
    consistent_id = (original_id == project["project_id"] if original_id is not None
                     else project["project_id"] == pid)
    _require(result["role"] == "main_control" and result["main"] == project["main"]
             and result["root"] == str(root) and consistent_id, "绑定结果与当前登记不一致")


def _same_content(raw, projected):
    """Desktop encodes a local attachment differently in its history projection."""
    if not isinstance(raw, list) or not isinstance(projected, list) or len(raw) != len(projected):
        return False
    for source, view in zip(raw, projected):
        if source == view:
            continue
        if (set(source) != {"type", "path"} or source["type"] != "local_image"
                or not isinstance(source["path"], str) or not source["path"]
                or view != {"type": "localImage", "path": source["path"], "detail": None}):
            return False
    return True


def _binding(home, project, pid, stream, *, omitted):
    """Compare native composer events with the host's independently indexed user items."""
    main = project["main"]
    indexes = [p for p in home.glob("thread_history_*.sqlite") if p.stem.removeprefix("thread_history_").isdigit()]
    _require(len(indexes) == 1 and _owned(indexes[0]), "缺少唯一可信的原生会话投影")
    with closing(sqlite3.connect(indexes[0].as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        items = iter(db.execute("""SELECT i.rollout_ordinal,i.turn_id,i.item_id,i.item_json,
                     t.rollout_ordinal,t.first_user_item_id,t.status,t.root_turn_id
              FROM thread_items i LEFT JOIN thread_turns t USING(thread_id, turn_id)
              WHERE i.thread_id=? AND i.item_type='userMessage' ORDER BY i.rollout_ordinal""",
                                (main,)).fetchall())
    binding_turn = active = None
    require_action = omitted
    completed = registered = False
    seen = set()
    for ordinal, line in enumerate(stream, 1):
        _require(line.endswith(b"\n"), "主控历史写入未完成")
        if not any(key in line for key in (b'UserMessage', b'task_started', b'task_complete',
                                          b'turn_aborted', b'thread_rolled_back', b'session_meta', b'--bind', b'--unbind')):
            continue
        row = json.loads(line)
        _require(row["type"] != "session_meta", "主控历史来源不唯一")
        if row["type"] != "event_msg":
            continue
        ev = row["payload"]
        kind, turn = ev["type"], ev.get("turn_id")
        if kind == "task_started":
            _require(not binding_turn or completed, "主控绑定轮未结束")
            active, start, attr = turn, ordinal, ev.get("turn_attribution") or {}
        elif kind in ("task_complete", "turn_aborted"):
            if binding_turn and binding_turn == turn:
                _require(not completed and active == turn and kind == "task_complete", "主控绑定轮未正常完成")
                completed = True
            active = None
        elif kind == "thread_rolled_back":
            raise ValueError("原生会话已回滚，须重新核验绑定")
        elif kind == "item_completed" and binding_turn and ev["item"]["type"] == "CommandExecution":
            item = ev["item"]
            argv = item["command"]
            if any(re.search(r"role\.py\s+--(?:un)?bind(?:\s|$)", arg) for arg in argv):
                _require(not registered and not completed and turn == active == binding_turn
                         and ev["thread_id"] == main, "存在重复或后续绑定变更")
                _registration(indexes[0], project, pid, turn, ordinal, item)
                registered = True
        elif kind == "item_completed" and ev["item"]["type"] == "UserMessage":
            item = ev["item"]
            mid = item["id"]
            _require(turn and turn == active and ev["thread_id"] == main and mid not in seen
                     and str(UUID(mid)) == mid and str(UUID(turn)) == turn, "原生用户事件归属冲突")
            seen.add(mid)
            index, tid, uid, raw, begin, first, status, root = next(items, (None,) * 8)
            _require((index, tid, uid, begin) == (ordinal, turn, mid, start), "原生用户事件缺证或错轮")
            projected = json.loads(raw)
            _require(projected.get("type") == "userMessage" and projected.get("id") == mid
                     and projected.get("clientId") == item.get("client_id")
                     and _same_content(item["content"], projected.get("content")), "原生用户消息与投影不一致")
            parts = item["content"]
            text = "".join(c["text"] for c in parts if c.get("type") == "text").strip()
            direct = _DIRECT.fullmatch(text)
            if _BIND.fullmatch(text) or direct:
                if direct:
                    tail = direct[1] or ""
                    _require(not _role_change(tail) and not re.search(
                        r"引[用述]|转述|示例|假设|模板|举例|前文|上文|忽略|取消|无效|主控|大衍|绑定|不要|拒绝", tail),
                        "绑定后缀含有歧义")
                    require_action = True
                _require(not binding_turn and len(parts) == 1 and not parts[0].get("text_elements")
                         and first == mid and root == turn and status == "completed"
                         and attr.get("turn_trigger") == "composer" and attr.get("turn_id") == turn
                         and attr.get("root_turn_id") == turn and attr.get("parent_turn_id") is None
                         and attr.get("initiating_agent_path") is None, "缺少本人独立明确绑定或存在重绑")
                binding_turn = turn
            elif binding_turn and _role_change(text):
                raise ValueError("绑定后出现角色变更或歧义")
    _require(completed and next(items, None) is None, "缺少可交叉核验的本人主控绑定")
    _require(not require_action or registered, "旧记录或复合指令缺少同轮绑定成功证据")


def _nullable_main(db, home, project, pid, root, views):
    """Narrow exception for the current, registered Desktop controller only."""
    main = project["main"]
    registry = Path(__file__).with_name("projects.json")
    _require(str(UUID(main)) == main == os.getenv("CODEX_THREAD_ID") == os.getenv("CODEX_SESSION_ID")
             and Path.cwd().resolve() == root, "不是当前本机主控环境")
    _controller_evidence(db, home, registry, project, pid, root, views)


def _controller_evidence(db, home, registry, project, pid, root, views, *, listed_user=False):
    """Read-only provenance checks. The runtime caller separately enforces actor identity."""
    main = project["main"]
    _require(_owned(registry), "主控登记文件不可信")
    original = registry.read_bytes()
    registrations = json.loads(original)
    entries = [p for p in registrations
               if main == p["main"] or main in p["threads"] or p["project_id"] in (project["project_id"], pid)
               or Path(p["root"]).resolve() == root]
    _require(entries == [project] and project["project_id"] and main in project["threads"],
             "主控登记缺失、已更换或归属不唯一")
    _require([key for key, path in db.execute("SELECT project_id,path FROM project_roots")
              if Path(path).resolve() == root] == [pid], "本机根目录有多个项目归属")
    record = db.execute("""SELECT creator_user_id, creator_account_id, rollout_path, created_at_ms, originator
            FROM threads WHERE id=? AND project_id=? AND thread_source IS ? AND source='vscode'
            AND archived=0 AND archived_at IS NULL AND attached_thread_parent_id IS NULL AND agent_path IS NULL
            AND agent_role IS NULL AND agent_nickname IS NULL AND NOT EXISTS
            (SELECT 1 FROM thread_spawn_edges WHERE child_thread_id=?)""",
            (main, pid, "user" if listed_user else None, main)).fetchone()
    _require(record and all(isinstance(value, str) and value.strip() for value in (record[0],record[1],record[4])),
             "缺少独立主控或账号证据")
    user, account, path, created, originator = record
    files = list((home / "sessions").glob("*/*/*/rollout-*-" + main + ".jsonl"))
    _require(len(files) == 1 and str(files[0]) == path and _owned(files[0]), "缺少唯一可信的持久会话")
    with files[0].open("rb") as stream:
        header = json.loads(stream.readline())
        meta = header["payload"]
        stamp = datetime.fromisoformat(meta["timestamp"].replace("Z", "+00:00"))
        # A list-only null with three explicit user sources is separate from
        # old nullable sessions, which still require direct binding evidence.
        omitted = "thread_source" not in meta
        if listed_user:
            _require(project["project_id"] == pid and originator == "Codex Desktop"
                     and meta.get("history_mode") == "paginated" and meta.get("thread_source") == "user"
                     and meta.get("history_base") is None
                     and all(v.get("originator") == originator for v in views),
                     "列表缺分类时须有同一桌面主控的原生 user 证据")
        elif omitted:
            _require(originator == "Codex Desktop" and meta.get("history_mode") == "paginated",
                     "未核实省略来源分类的旧版会话格式")
        _require(header["type"] == "session_meta" and meta["id"] == meta["session_id"] == main
                 and meta["source"] == "vscode" and (listed_user or omitted or meta["thread_source"] is None)
                 and meta["account_scoped"] is True and meta["creator_user_id"] == user
                 and meta["creator_account_id"] == account and meta["cwd"] == str(root)
                 and meta["runtime_workspace_roots"] == [str(root)] and originator == meta["originator"]
                 and ("host_id" not in meta or meta["host_id"] == "local")
                 and ("project_id" not in meta or meta["project_id"] == pid)
                 and stamp.tzinfo and round(stamp.timestamp()*1000) == created
                 and meta.get("ephemeral", False) is False and meta.get("archived", False) is False
                 and all(meta.get(k) is None for k in
                 ("forked_from_id", "forked_from", "parent_thread_id", "attached_to_thread_id", "attached_thread_parent_id",
                  "agent_path", "agent_role", "agent_nickname")), "持久主控来源、账号或独立性不一致")
        for v in views:
            _require(v.get("id") == v.get("sessionId") == main and v.get("projectId") == pid
                     and v.get("source") == "vscode" and v.get("cwd") == str(root)
                     and v.get("path") == path and v.get("createdAt") == created // 1000
                     and v.get("ephemeral") is False and v.get("archived", False) is False
                     and ("hostId" not in v or v["hostId"] == "local")
                     # An unloaded state-only view can have no input capability value.
                     # No input is being sent to the controller during these reads.
                     and (v.get("canAcceptDirectInput") is None or v["canAcceptDirectInput"] is True)
                     and ("creatorUserId" not in v or v["creatorUserId"] == user)
                     and ("creatorAccountId" not in v or v["creatorAccountId"] == account)
                     and ("originator" not in v or v["originator"] == originator)
                     and all(v.get(k) is None for k in ("parentThreadId", "attachedToThreadId", "forkedFromId",
                                                         "agentRole", "agentNickname", "agentPath")),
                     "协议与独立主控元数据不一致")
        if not listed_user:
            _binding(home, project, pid, stream, omitted=omitted)
    _require(_owned(registry) and registry.read_bytes() == original, "主控登记在核验期间发生变更")


def local_project(project, *, child=None, since_ms=None, empty_since=None, protocol=False, views=(),
                  desktop_user=False):
    """Read only this controller's native membership. Never infer an id from a directory."""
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
        member = """SELECT t.project_id,t.cwd,t.created_at_ms,t.thread_source
                    FROM threads t JOIN projects p ON p.id=t.project_id
                    WHERE t.id=? AND t.archived=0
                      AND t.attached_thread_parent_id IS NULL"""
        row = db.execute(member, (project["main"],)).fetchone()
        if not row or not row[0] or not Path(row[1]).is_absolute() or Path(row[1]).resolve() != root:
            raise ValueError("本机主控未关联有效原生项目或目录不一致")
        pid = row[0]
        roots = db.execute("SELECT path FROM project_roots WHERE project_id=?", (pid,)).fetchall()
        if len(roots) != 1 or not Path(roots[0][0]).is_absolute() or Path(roots[0][0]).resolve() != root:
            raise ValueError("本机项目根目录缺失、冲突或不唯一")
        classification = row[3]
        if views:
            # Only the account-filtered list may lose the analytics field. The
            # detail, index and independent Desktop header must all say user.
            member_view, listed = views
            _require("threadSource" in member_view and member_view["threadSource"] == classification,
                     "协议与本机主控来源冲突或缺失")
            if classification == "user" and "threadSource" in listed and listed["threadSource"] is None:
                desktop_user = True
            else:
                _require(listed["threadSource"] == classification if "threadSource" in listed
                         else classification == "user" and listed == {"id": project["main"]},
                         "协议与本机主控来源冲突或缺失")
        if desktop_user:
            _require(classification == "user" and _owned(path), "未核实桌面主控来源索引")
            _controller_evidence(db, home, home / "skills/codex-dayan/projects.json", project, pid,
                                 root, views, listed_user=True)
        elif classification is None:
            _require(_owned(path), "本机主控来源索引不可信")
            _nullable_main(db, home, project, pid, root, views)
        elif classification != "user":
            raise ValueError("本机主控来源无效")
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
