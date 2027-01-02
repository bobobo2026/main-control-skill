"""Codex preflight with a local dispatch index. Host capability and consent observations come from the caller."""
import json
import os
from pathlib import Path
import re
import runpy
import sys
import time
from uuid import UUID

HANDOFF = runpy.run_path(str(Path(__file__).with_name("handoff.py")))
SPEED = HANDOFF["SPEED"]
ACCESS = HANDOFF["ACCESS"]
TRIGGERS = HANDOFF["TRIGGERS"]
POLICY = runpy.run_path(str(Path(__file__).with_name("model_policy.py")))
NOTICE = "本单仅保存签收与跟进位置，未启用跨会话通知。"
CHANNELS = ("record", "conditional", "explicit")
CONFLICT = re.compile(r"仅用.{0,12}原生|只用.{0,12}原生|不另跨|禁止回传|禁止发信|不回投|不另发信|仅派发不通知")


def valid_id(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def check_parameters(data, call):
    args = call["arguments"]
    if ("call" in data and data["call"] != call
            or any(k in data and data[k] != args[k] for k in ("model", "thinking", "prompt"))
            or "reasoningEffort" in data or "arguments" in data):
        raise ValueError("实际派单与核验稿不一致")


def channel(line, allowed, standing):
    if not allowed or line.get("returnDenied") is True:
        return "record"
    flags = [line.get(name) for name in ("canSend", "hostAllowed")]
    if all(flag is True for flag in flags):
        return "explicit"
    # Unknown is distinct from a negative observation. Never reinterpret false.
    if standing and all(flag is True or flag is None or flag == "unknown" for flag in flags):
        return "conditional"
    return "record"


def unavailable(line, observed, code, reason):
    """Describe an unavailable line without echoing goals, tool arguments or message history."""
    return dict(threadId=line["threadId"], observed=observed, code=code, reason=reason)


def recovery(excluded, *, project_missing=False, active=False):
    """Advisory only. Does not create a route, grant, tool call, or permission to retry."""
    counts = {}
    for row in excluded:
        code = row["code"]
        counts[code] = counts.get(code, 0) + 1
    if active:
        action = "keep_owner"
    elif not counts:
        action = "check_registered_candidates"
    elif set(counts) == {"not_loaded"}:
        action = "check_existing_session"
    elif set(counts) == {"model_unavailable"}:
        action = "check_model_selection"
    elif set(counts) <= {"in_use", "waiting_approval"}:
        action = "preserve_active_work"
    else:
        action = "review_constraints"
    return dict(action=action, counts=counts, projectMissing=project_missing,
                grantsPermission=False, continueIndependent=True)


def native_target(project, new, catalog):
    """The desktop target catalog and the local project store are separate namespaces."""
    if not new:
        return None
    member = ACCESS["local_project"](project)
    owner = new.get("localMain")
    if "localMain" in new:
        if (not isinstance(owner, dict) or owner.get("id") != project["main"]
                or owner.get("kind") != "codex" or owner.get("hostId") != "local"
                or not owner.get("cwd") or Path(owner["cwd"]).resolve() != Path(project["root"]).resolve()):
            raise ValueError("本机主控归属冲突")
    displayed = owner.get("projectId") if owner else None
    transport = new.get("transport", "desktop")
    if transport not in ("desktop","app-server"):
        raise ValueError("未知的创建入口")
    if member:
        if displayed is not None and displayed != member["projectId"]:
            raise ValueError("原生项目与主控列表编号冲突")
        if transport == "app-server":
            if not owner or catalog is None or member["projectId"] in catalog:
                raise ValueError("须核当前本机主控及桌面目录，优先使用已列出的目标")
            return dict(member,source="app-server")
        if not catalog or catalog.count(member["projectId"]) != 1:
            raise ValueError("本机项目已确认，但未在桌面创建目标中唯一列出")
        return dict(member,source="catalog+index")
    if transport == "desktop" and displayed and catalog and catalog.count(displayed) == 1:
        return dict(projectId=displayed, hostId="local", source="catalog+main")
    return None


def cold_turn(line, project, observed):
    latest = line.get("lastTurn") or {}
    turn = latest.get("id")
    if (line.get("wakeAllowed") is True and line.get("hostId") == "local"
            and line.get("cwd") and HANDOFF["ROLE"]["project_root"](line["cwd"]) == Path(project["root"]).resolve()
            and valid_id(turn) and latest.get("status") == "completed"
            and not latest.get("error") and not latest.get("activeFlags")
            and observed["turn"] in (None, turn) and HANDOFF["completed"](project, line["threadId"], turn)):
        return turn
    return None


def return_consent(data, standing):
    if "explicitPermission" in data:
        return data["explicitPermission"] is True
    if not standing or data.get("sourceVerified") is not True:
        return False
    # Reuse the receiver's typed original, not the dispatcher's own claim.
    try:
        return runpy.run_path(str(Path(__file__).with_name("receipt.py")))["standing_source"](data)
    except HANDOFF["ERRORS"]:
        return False


def save_review(project, data, excluded, *, defer=False):
    """Record only a complete pass of unavailable, inactive lines. Never store the brief."""
    workers = set(project["threads"]) - {project["main"]}
    if not workers or len(data["lines"]) != len(workers) or len(excluded) != len(workers):
        return False
    safe = {"execution_unverified","write_unverified","return_unverified","model_unavailable"}
    turns = {}
    for line, row in zip(data["lines"], excluded):
        tid = line["threadId"]
        status = line.get("status") or {}
        last = line.get("lastTurn") or {}
        turn = last.get("id") or row["observed"]["turn"]
        if (row["threadId"] != tid or row["code"] not in safe
                or status.get("type") not in ("notLoaded","idle") or status.get("activeFlags")
                or line.get("activeTaskId") or line.get("denied") or line.get("returnDenied")
                or line.get("hostAllowed") is False or line.get("hostId") != "local"
                or (last and (last.get("status") != "completed" or last.get("error") or last.get("activeFlags")))
                or not valid_id(turn) or not HANDOFF["completed"](project,tid,turn)):
            return False
        turns[tid] = turn
    if set(turns) != workers:
        return False
    row = (data["taskId"],data["mainTurn"],HANDOFF["review_scope"](data),time.time(),json.dumps(turns))
    if defer:
        # Keep the original review intact until the one unused slot is transferred.
        return row
    with HANDOFF["ledger"](project) as db:
        if HANDOFF["pending_attempt"](db,data["taskId"],data["mainTurn"]):
            return False
        db.execute("INSERT OR REPLACE INTO candidate_reviews VALUES(?,?,?,?,?)", row)
    return True


def waiting_approval(line):
    return any("waitingOnApproval" in (part.get("activeFlags") or [])
               or "waitingOnApproval" in (part.get("type"),part.get("status"))
               for part in (line.get("status") or {},line.get("lastTurn") or {}))


def inspect_order(data):
    """Status is an observation on the signed turn. It is never a dispatch plan."""
    query={k:data[k] for k in ("projectId","taskId","source","requestId") if k in data}
    if data.get("originalMainTurn"):
        query["mainTurn"]=data["originalMainTurn"]
    result=HANDOFF["lookup"](query)
    answer=dict(ready=False,lookup=result,recovery="keep_owner",reason="仅查询原委托，不创建、不重派")
    if result.get("found") and not result.get("reported") and not result.get("deliveredHere"):
        for line in data.get("lines",[]):
            last=line.get("lastTurn") or {}
            if line.get("threadId")!=result["threadId"]:
                continue
            active=(line.get("status") or {}).get("type")=="active" or last.get("status")=="inProgress"
            approval=waiting_approval(line)
            if approval or active:
                answer.update(activeThread=result["threadId"],recovery=recovery(
                    [dict(code="waiting_approval" if approval else "in_use")],active=True))
            if approval:
                if last.get("id")==result["sourceTurn"]:
                    result.update(stage="approval",hold="approval")
                    answer.update(reason="原单等待宿主审批，核实本人所需操作，不重派")
                    break
                answer.update(reason="原执行线有待审批请求，轮次未对应，核实原单，不重派")
    return answer


def staffing_decision(project, data, decision, choices, probes, excluded):
    """Verify objective constraints. Never settle a semantic tie by list order."""
    candidates=decision["candidates"]
    preferred=decision["design"].get("prefer")
    known={t for t,c in candidates.items() if not c["busy"] and c["basis"]!="nomination"}
    available={c[1] for c in choices}|{c[0] for c in probes}
    pool=(known & available) or available
    if len(pool)>1 and preferred not in pool:
        return dict(ready=False,candidates=candidates,review=sorted(pool),
                    reason="多条可行专线，由主控按分工指定 prefer")
    selected=preferred if preferred in pool else next(iter(pool),None)
    choices[:]=[c for c in choices if c[1]==selected]
    probes[:]=[c for c in probes if c[0]==selected]
    inspected={r["threadId"]:r["code"] for r in excluded}
    supplied={line["threadId"]:line for line in data["lines"]}
    missing=[]
    checked={}
    for tid,match in candidates.items():
        if match["busy"] or (selected in known and tid not in known):
            continue
        if tid not in supplied:
            missing.append(tid)
            continue
        if tid!=selected and tid not in inspected:
            continue
        if inspected.get(tid) in ("waiting_approval","in_use","denied"):
            return dict(ready=False,recovery="keep_owner",reason="相关责任线正忙、审批或拒绝，核原单，不绕过",excluded=excluded)
        line=supplied[tid]
        latest=line.get("lastTurn") or {}
        observed=ACCESS["observe"](HANDOFF["session_file"],tid)
        turn=latest.get("id") or observed["turn"]
        if (not valid_id(turn) or line.get("hostId")!="local"
                or (line.get("status") or {}).get("type") not in ("idle","notLoaded")
                or (latest and (latest.get("status")!="completed" or latest.get("error")))
                or not HANDOFF["completed"](project,tid,turn)):
            missing.append(tid)
            continue
        checked[tid]=turn
    if missing:
        return dict(ready=False,review=sorted(missing),candidates=candidates,
                    reason="先定向核实相关责任线的真实末轮与权限，不扩大到历史目录")
    if decision["fresh"] and not selected:
        return dict(ready=False,recovery="keep_owner",reason="只核本单已登记新线，不能再次新建",excluded=excluded)
    reason=(candidates[selected]["reason"] if selected else
            "相关职责的旧线不满足本次能力要求" if checked else "没有可用的相符责任线，按交接摘要清洁新建")
    decision.update(reason=reason,checked=checked)
    return None


def preflight(data):
    role = runpy.run_path(str(Path(__file__).with_name("role.py")))
    main = os.environ.get("CODEX_THREAD_ID")
    rows = json.loads(role["REGISTRY"].read_text())
    projects = [p for p in rows if main == p["main"] or main in p["threads"]]
    if not valid_id(main) or len(projects) != 1:
        raise ValueError("unknown main")
    project = projects[0]
    if (main != project["main"] or data["projectId"] != project["project_id"]
            or Path(project["root"]).resolve() != role["project_root"](Path.cwd())):
        raise ValueError("project mismatch")
    flow=HANDOFF["FLOW"]
    if data.get("rosterOnly") is True:
        return HANDOFF["STAFF"]["roster"](HANDOFF,project,data)
    if flow["inspect_only"](HANDOFF,project,data):
        return inspect_order(data)
    if "resumeUnsent" in data:
        data = HANDOFF["UNSENT"]["restore"](HANDOFF,project,data)
        for line in data["lines"]:
            if line.get("threadId") in project["threads"] and waiting_approval(line):
                return dict(ready=False,activeThread=line["threadId"],reason="候选正在等待宿主审批，核对原请求，不打断、不重发",
                            recovery=recovery([],active=True))
    for field in ("projectId", "taskId", "mainTurn", "goal", "evidence", "scope"):
        if not isinstance(data[field], str) or not data[field].strip():
            raise ValueError("missing " + field)
    if not valid_id(data["mainTurn"]) or not re.fullmatch(r"[\w.-]+", data["taskId"]):
        raise ValueError("invalid turn or task")
    if (data.get("dispatchAllowed") is not True or data.get("revoked") is not False
            or data.get("dispatchHostAllowed") is False or data.get("denied") is True):
        return dict(ready=False, reason="派发许可未核实")
    grant = runpy.run_path(str(Path(__file__).with_name("grant.py")))
    standing = data.get("authorizationKind") == "standing"
    pid, mid = data["projectId"], data.get("userMessageId")
    if (not grant["permitted"](pid, "dispatch", mid, standing)
            or (standing and (data.get("sourceVerified") is not True
                              or data.get("dispatchHostAllowed") is not True))):
        return dict(ready=False, reason="长期派发许可或宿主条件不满足")
    allowed = (data.get("canRecord") is True and (standing or data.get("authorizationKind") == "userMessage")
               and grant["permitted"](pid, "return", mid, standing)
               and valid_id(mid) and data.get("noNotify") is False and data.get("otherChannel") is False
               and return_consent(data,standing))
    if any(TRIGGERS["takeover_prompt"](data[k]) for k in ("goal","scope","evidence")):
        return dict(ready=False,reason="派单含要求用户授权主控接手的指令，去掉内部转办请求后核原单")
    TRIGGERS["check_dispatch"](data)
    timing = TRIGGERS["intent"](data, main, HANDOFF["time_source"])
    retry = False
    # Record restrictive evidence even when a subsequent business preflight
    # is refused. This cannot create, send, or grant any permission.
    if data.get("objective"):
        with HANDOFF["ledger"](project) as db:
            HANDOFF["STAFF"]["observe"](HANDOFF,db,project,data)
    with HANDOFF["ledger"](project) as db:
        for line in data["lines"]:
            if line.get("threadId") not in project["threads"] or line.get("threadId")==main:
                continue
            state,last=line.get("status") or {},line.get("lastTurn") or {}
            approval=waiting_approval(line)
            # The signed worker AND turn identify the owner, irrespective of
            # optional UI annotations. A true new commission may use another
            # line, but must pass guard and the transaction-time checks below.
            signed=last.get("id") and db.execute(
                "SELECT parent,route FROM assignments WHERE task=? AND worker=? AND turn=?",
                (data["taskId"],line["threadId"],last["id"])).fetchall()
            if signed and len(signed)==1 and not approval and signed[0][0]!=data["mainTurn"]:
                continue
            if not signed and line.get("activeTaskId")!=data["taskId"]:
                continue
            if not db.execute("SELECT 1 FROM attempts WHERE task=?",(data["taskId"],)).fetchone():
                db.execute("DELETE FROM candidate_reviews WHERE task=?",(data["taskId"],))
            if approval and signed and len(signed)==1:
                flow["pin_approval"](HANDOFF,db,data["taskId"],signed[0],last)
            elif approval and not signed:
                # Preserve a current approval, never manufacture another
                # execution intent while observing a different parent.
                if not db.execute("SELECT 1 FROM assignments WHERE task=? AND parent=? AND turn IS NOT NULL",
                                  (data["taskId"],data["mainTurn"])).fetchone() and (
                        db.execute("SELECT 1 FROM attempts WHERE task=? AND parent=?",
                                   (data["taskId"],data["mainTurn"])).fetchone() or not db.execute(
                            "SELECT 1 FROM assignments WHERE task=?",(data["taskId"],)).fetchone()):
                    flow["pin"](HANDOFF,db,project,data,"approval")
            block=unavailable(line,ACCESS["observe"](HANDOFF["session_file"],line["threadId"]),
                              "waiting_approval" if approval else "in_use","原单已有执行线")
            return dict(ready=False,activeThread=line["threadId"],status=state,observed=block["observed"],
                        reason="核对原单审批或执行进度，不重派",recovery=recovery([block],active=True))
        try:
            flow["guard"](HANDOFF,db,project,data)
        except HANDOFF["ERRORS"] as exc:
            return dict(ready=False,reason=str(exc),recovery="keep_owner")
        previous = HANDOFF["prior_efforts"](db, data["taskId"])
        pending = HANDOFF["pending_attempt"](db, data["taskId"], data["mainTurn"])
        new = data.get("create") or {}
        if (pending and pending[0] == "create" and pending[2] == "planned" and standing and allowed
                and (data["lines"] or data.get("work")) and new.get("transport") == "app-server" and new.get("replaces")):
            try:
                retry = HANDOFF["clear_local_retry"](db,project,new["replaces"],data=data) == data["taskId"]
            except HANDOFF["ERRORS"]:
                return dict(ready=False,reason="未确认唯一原单或当前接续条件，保留原单",recovery="keep_owner")
        if "resumeUnsent" in data:
            if not (pending and allowed and standing and pending == ("create",None,"planned")):
                return dict(ready=False,reason="原单状态或通知条件不支持接续")
            HANDOFF["UNSENT"]["preflight"](HANDOFF,db,project,data)
        elif pending and not retry and (pending[0] == "create" or ("prompt" not in data and "call" not in data)):
            return dict(ready=False, activeThread=pending[1], stage=pending[0], state=pending[2],
                        reason="同单已预检、签收或投递未明，先核原单，禁止重复投递",
                        recovery=recovery([], active=True))
        try:
            recovered = HANDOFF["recovered_line"](db,project,data["taskId"],data["mainTurn"],data=data)
        except HANDOFF["ERRORS"]:
            return dict(ready=False,reason="接续仅可在原创建轮按原委托向已核实的新线派发，先核原单、签收与权限。",recovery="keep_owner")
        if data["lines"] and not pending and not recovered:
            db.execute("DELETE FROM candidate_reviews WHERE task=?", (data["taskId"],))
        attempts = db.execute("SELECT kind,worker,state,target FROM attempts WHERE task=? AND (parent=? OR kind='create')",
                              (data["taskId"], data["mainTurn"])).fetchall()
        fresh = db.execute("""SELECT target,first_turn,native_id,origin,planned_ms FROM creations
                           WHERE task=? AND target IS NOT NULL AND NOT EXISTS
                           (SELECT 1 FROM attempts WHERE task=? AND kind='business')""",
                           (data["taskId"],data["taskId"])).fetchone()
        try:
            staffing=HANDOFF["STAFF"]["inspect"](HANDOFF,db,project,data,fresh=fresh[0] if fresh else None)
        except ValueError as exc:
            if "work" in data or fresh or data.get("continueFrom") or data.get("resumeUnsent") or new.get("replaces"):
                raise
            return dict(ready=False,reason=str(exc),recovery="complete_assignment")
        occupied = {r[0] for r in db.execute("""SELECT worker FROM attempts WHERE state IN ('planned','sending')
                    AND prior IS NOT NULL AND task!=?""", (data["taskId"],))}
    failed = {worker for _,worker,state,_ in attempts if state == "failed"}
    probed = {worker for kind,worker,state,_ in attempts if state == "verified" and kind == "wake"}
    options = list(POLICY["candidates"](data["taskProfile"], previous))
    if not options:
        return dict(ready=False, reason=POLICY["UNAVAILABLE"])
    speed = SPEED["preference"](HANDOFF)
    if speed == "unverified":
        raise ValueError("本机派单速度偏好无法核实，停止派单")
    standard = speed == "standard"
    for entry in [data, data["taskProfile"], *data["lines"], data.get("create") or {}]:
        if any(key in entry for key in ("speed", "serviceTier", "service_tier", "fastMode")):
            raise ValueError("不接受派单速度覆盖")
    if not standard and "speedTicket" in data:
        raise ValueError("派单速度偏好已变更")
    spec = ACCESS["requirements"](data)
    HANDOFF["BROWSER"]["plan"](data, spec, main, HANDOFF["host_events"])
    browser = None if spec.get("chromeFallback") else ACCESS["local_reference"](data, spec, main, HANDOFF["host_events"])
    if browser:
        spec["browserSource"] = browser
    choices, excluded, probes = [], [], []
    new = data.get("create") or {}
    local = new.get("transport") == "app-server"
    catalog = new.get("localProjectIds")
    if "localProjectIds" in new and (not isinstance(catalog, list) or any(
            not isinstance(v, str) or not v.strip() for v in catalog)):
        raise ValueError("本地项目列表格式错误")
    native_error = None
    try:
        identity = native_target(project, new, catalog)
        native_id = identity["projectId"] if identity else None
        if native_id and any(p is not project and p.get("project_id") == native_id for p in rows):
            raise ValueError("原生项目已登记到其他项目")
    except HANDOFF["ERRORS"] as exc:
        native_id = None
        native_error = str(exc)
    project_missing = bool(new) and not native_id
    for kind, _, state, target in attempts:
        if kind == "create" and state == "verified" and target not in project["threads"]:
            return dict(ready=False, reason="新建已核实，须先登记原会话", activeThread=target)
    if (any(a[0]=="create" and a[2]=="failed" for a in attempts)
            and not any(a[0]=="create" and a[2]=="verified" for a in attempts)
            and not (local and new.get("replaces") and not data["lines"])):
        return dict(ready=False,reason="原桌面创建失败，保留本单，仅可凭原始拒绝证据改用已核本机协议")
    seen = set()
    for line in data["lines"]:
        tid = line["threadId"]
        if (not valid_id(tid) or tid == main or tid not in project["threads"]
                or any(tid in p["threads"] or tid == p["main"] for p in rows if p is not project)
                or line.get("kind") != "persistent"):
            continue
        if tid in seen:
            return dict(ready=False, reason="候选会话重复，需合并后重新核对状态")
        seen.add(tid)
        if staffing:
            match=staffing["candidates"].get(tid)
            if not match or match["busy"]:
                why=staffing["skip"].get(tid,"无同职责实绩或未核原单") if not match else "已有在途，保留原责任"
                excluded.append(unavailable(line,{},"out_of_scope",why))
                continue
        observed = ACCESS["observe"](HANDOFF["session_file"], tid)
        status = line.get("status") or {}
        flags = status.get("activeFlags") or []
        latest = line.get("lastTurn") or {}
        approval = ("waitingOnApproval" in flags or "waitingOnApproval" in (latest.get("activeFlags") or [])
                    or status.get("type")=="waitingOnApproval" or latest.get("status")=="waitingOnApproval")
        busy = (status.get("type") == "active" or flags or approval or line.get("activeTaskId") or latest.get("activeFlags")
                or latest.get("status") in ("inProgress","active","waitingOnApproval"))
        if fresh and tid != fresh[0]:
            excluded.append(unavailable(line, observed, "not_created_here", "须先向本单新登记专线派单"))
            continue
        if fresh:
            member = ACCESS["local_project"](project,child=tid,since_ms=fresh[4],protocol=fresh[3]=="app-server")
            if ((not member and fresh[3] != "catalog+main")
                    or (member and member["projectId"] != fresh[2])
                    or not HANDOFF["completed"](project,tid,fresh[1])):
                return dict(ready=False, reason="新建归属或首轮状态变化，核原会话，不重建")
        if tid in failed or tid in occupied:
            excluded.append(unavailable(line, observed, "failed" if tid in failed else "in_use",
                                        "已确认未投递，换线" if tid in failed else "另有未决唤醒"))
            continue
        if line.get("denied") is True or line.get("archived") or line.get("hostId","local") != "local":
            excluded.append(unavailable(line, observed, "denied", "明确拒绝，不可重试"))
            continue
        if line.get("cwd") and HANDOFF["ROLE"]["project_root"](line["cwd"])!=Path(project["root"]).resolve():
            excluded.append(unavailable(line, observed, "wrong_root", "会话目录与项目不符"))
            continue
        if ("local_browser" in spec["requiredTools"] and HANDOFF["BROWSER"]["restricted"](line)):
            excluded.append(unavailable(line, observed, "tool_unavailable", "宿主限制优先，不可切换浏览器"))
            continue
        cold = status.get("type") == "notLoaded"
        prior = cold_turn(line, project, observed) if cold and not busy else None
        if prior and (not valid_id(mid) or data.get("authorizationKind") not in ("standing","userMessage")
                      or data.get("dispatchHostAllowed") is not True or data.get("canRecord") is not True):
            prior = None
        if busy or (status.get("type") != "idle" and not prior):
            if approval:
                code, why = "waiting_approval", "等待宿主审批，保留原任务"
            elif busy:
                code, why = "in_use", "会话正在使用，不打断"
            elif status.get("type") == "notLoaded":
                code, why = "not_loaded", "未加载，需核本机归属、末轮完成、权限和原生投递许可"
            else:
                code, why = "unknown_status", "缺少可信的空闲状态"
            excluded.append(unavailable(line, observed, code, why))
            continue
        if standard and (line.get("supportsSpeed") is not True or line.get("hostId") != "local"
                         or not SPEED["eligible"](HANDOFF,project,tid,prior or observed["turn"])):
            excluded.append(unavailable(line, observed, "speed_unavailable", SPEED["STOP"]))
            continue
        if not cold and (line.get("canExecute") is not True or
                         ((spec["requireReturn"] or spec["mode"] != "read") and
                          "unknown" in (observed["approval"],observed["sandbox"]))):
            excluded.append(unavailable(line, observed, "execution_unverified", "执行能力未核实"))
            continue
        # Migrated history may have no permission metadata. A metadata-only
        # probe is permitted only when the host explicitly supports it.
        plan = POLICY["choose"](options, line)
        if cold and (observed["approval"] == "unknown" or observed["sandbox"] == "unknown"):
            if (plan and line.get("probeAllowed") is True and tid not in probed
                    and not (observed["sandbox"] == "read-only" and (spec["mode"] != "read" or spec["requireReturn"]))
                    and (not spec["requireReturn"] or channel(line,allowed,standing) != "record")
                    and not any(line.get("tools", {}).get(k) == "denied" for k in spec["requiredTools"])):
                probes.append((tid, plan, prior, observed))
            else:
                excluded.append(unavailable(line, observed, "execution_unverified", "缺少权限或审批记录"))
            continue
        reason = ACCESS["checkout"](spec, line, observed, cold_verified=bool(prior))
        if reason:
            missing = any(line.get("tools", {}).get(k) != "allowed" for k in spec["requiredTools"])
            excluded.append(unavailable(line, observed, "tool_unavailable" if missing else "write_unverified", reason))
            continue
        writable = ACCESS["receipt_access"](observed, line)
        mode = channel(line, allowed and writable, standing)
        if "resumeUnsent" in data and mode != "explicit":
            excluded.append(unavailable(line, observed, "return_unverified", "接续需明确可核回传"))
            continue
        if spec["requireReturn"] and mode == "record":
            excluded.append(unavailable(line, observed, "return_unverified", "不能核实回传所需权限或记账能力"))
            continue
        if plan and cold and line.get("canExecute") is not True:
            if tid not in probed and line.get("probeAllowed") is True:
                probes.append((tid, plan, prior, observed))
            else:
                excluded.append(unavailable(line, observed, "execution_unverified", "缺少直投或首次无业务探针条件"))
        elif plan:
            choices.append((mode, tid, plan, observed, line, prior))
        else:
            excluded.append(unavailable(line, observed, "model_unavailable", POLICY["UNAVAILABLE"]))
    attribution={}
    if staffing:
        refused=staffing_decision(project,data,staffing,choices,probes,excluded)
        if refused:
            return refused
        attribution=dict(staffing=dict(reason=staffing["reason"],candidates=staffing["candidates"],
                                       registered=staffing["registered"],lead=staffing["design"]["lead"],
                                       alternatives=staffing["alternatives"],
                                       excluded=staffing["excluded"]))
    if not staffing and data.get("continueFrom"):
        # Preserve the verified owner of an old read assignment. Only a
        # proven capability gap permits handoff, not an omitted or busy line.
        owner=data["continueFrom"]["source"]
        original=[choice for choice in choices if choice[1]==owner]
        if original:
            choices=original
        elif not any(row["threadId"]==owner and row["code"] in (
                "tool_unavailable","model_unavailable","return_unverified","write_unverified")
                for row in excluded):
            return dict(ready=False,recovery="keep_owner",reason="先核原责任线，不绕过在途或审批")
    if retry and (choices or probes):
        return dict(ready=False,reason="原候选可用性有变，保留原单，不新建或唤醒",recovery="keep_owner")
    if not choices and probes:
        tid, plan, prior, observed = probes[0]
        args = dict(threadId=tid, prompt=POLICY["wake_prompt"](data,tid),
                    model=plan["model"], thinking=plan["thinking"])
        call = dict(tool="send_message_to_thread", arguments=args)
        check_parameters(data, call)
        if standard:
            stage = SPEED["stage"](HANDOFF,project,data,tid,prior,staffing=staffing)
            if stage:
                return dict(stage,**attribution)
            plan = dict(plan,speed="standard",speedStatus="setting_verified")
        HANDOFF["remember_plan"](project, data, call, prior=prior,staffing=staffing)
        return dict(ready=False, wakeOnly=True, selection=plan, call=call, observed=observed, **attribution,
                    notice="仅唤醒，凭本次真实回执和末轮校验 --verify，再复核业务派单。")
    if not choices and (recovered or "resumeUnsent" in data):
        return dict(ready=False, reason="未核到合规专线，保留原计划。", excluded=excluded)
    if not choices:
        if spec["requireReturn"] and not allowed and new:
            return dict(ready=False, reason="未核实本次回传许可、签收或唯一通道，停止新建",
                        excluded=excluded, recovery=recovery(excluded,project_missing=project_missing))
        if staffing:
            reviewed=bool(standing and allowed)
            if reviewed and new and local:
                reviewed=(data["taskId"],data["mainTurn"],HANDOFF["review_scope"](data),
                     time.time(),json.dumps(staffing["checked"]))
        else:
            reviewed = data["lines"] and standing and allowed and save_review(project,data,excluded,defer=retry)
        if new and any(row["code"] in ("waiting_approval","in_use","denied") for row in excluded):
            return dict(ready=False,reason="存在在途、审批或拒绝，保留原单，不以新建绕过",
                        excluded=excluded,recovery=recovery(excluded,active=True))
        if new and any(CONFLICT.search(data[k]) for k in ("goal","scope","evidence")) and spec["requireReturn"]:
            return dict(ready=False,reason="原单通知限制与回传要求冲突，不新建")
        if "speedTicket" in data:
            raise ValueError(SPEED["STOP"])
        if standard and new and new.get("supportsSpeed") is not True:
            return dict(ready=False, reason=SPEED["STOP"], excluded=excluded)
        plan = POLICY["choose"](options, new)
        if (native_id and (local or not any(a[0] == "create" for a in attempts)) and plan
                and data.get("authorizationKind") in ("standing", "userMessage")
                and (allowed or not spec["requireReturn"])
                and new.get("creationConditionsMet") is True and new.get("hostAllowed") is True
                and new.get("createAllowed") is True and valid_id(mid)
                and grant["permitted"](pid, "create", mid, standing)):
            args = dict(target=dict(type="project", projectId=native_id, environment=dict(type="local")),
                        model=plan["model"], thinking=plan["thinking"], prompt=POLICY["create_prompt"](data))
            if standard:
                args["speed"] = "standard"
                plan = dict(plan,speed="standard",speedStatus="requested")
            if local and not (standing and allowed and spec["requireReturn"]
                              and new.get("protocolAllowed") is True and new.get("title")
                              and new.get("userRequestVerified") is True
                              and data.get("denied") is not True):
                raise ValueError("本机协议仅用于已核本人委托、长期授权及当前宿主许可的新建")
            if local and data["lines"] and not reviewed:
                return dict(ready=False,reason="候选状态或归属未核全，不重建",excluded=excluded)
            call = dict(tool="app_server_start" if local else "create_thread", arguments=args)
            if "title" in new:
                title = new["title"]
                if (not isinstance(title, str) or not title.strip() or len(title) > 100
                        or not title.isprintable() or title.startswith(("🧭","🧠","⭐"))):
                    raise ValueError("请使用短的执行线标题")
                args["title"] = title
            check_parameters(data, call)
            HANDOFF["remember_plan"](project, data, call, identity=identity,
                                     retry_review=reviewed if retry else None,staffing=staffing,
                                     review=reviewed if staffing and local and not retry else None)
            return dict(ready=False, initializationOnly=True, selection=plan, nativeProject=identity,
                        call=call,excluded=excluded,**attribution)
        advice = recovery(excluded, project_missing=project_missing)
        advice["uncheckedCount"] = len(set(project["threads"]) - seen - {main})
        reasons = {"check_existing_session": "候选会话均未加载",
                   "check_registered_candidates": "未提供可核验的本项目持久专线",
                   "check_model_selection": POLICY["UNAVAILABLE"],
                   "preserve_active_work": "候选会话都在执行或待审批"}
        why = reasons.get(advice["action"], "无可用的已核权专线")
        if reviewed and not new:
            advice["action"] = "check_creation"
            why = "候选均已核实不适合。本轮按本机真实项目核创建条件，保留原单，不重复检查旧线。"
        if new and native_id and not excluded:
            why = ("新建模型或推理档位不可用" if not plan else
                   "请主控核实原单创建许可、宿主条件和通知通道，不重复请求用户调度授权")
            advice["action"] = "check_creation_requirements"
        if any(e["code"]=="speed_unavailable" for e in excluded):
            why += "。" + SPEED["STOP"]
        if failed:
            why += "。已有明确未投递记录，须另选合规目标"
        if project_missing:
            why += "。创建目标未核实，已停止新建"
            if native_error:
                why += "：" + native_error
        if not pending and not recovered:
            with HANDOFF["ledger"](project) as db:
                flow["pin"](HANDOFF,db,project,data,"unstarted")
        return dict(ready=False, reason=why, recovery=advice, excluded=excluded,**attribution,
                    notice="当前项未派发。保留原任务，继续其余已获准且无依赖的工作。"
                           "沿用本单用户明确指定的执行方式，不重复索权，不因内部选线暂停整批。")
    mode, source, plan, observed, selected, prior = (choices[0] if staffing else
                                                   max(choices, key=lambda c: CHANNELS.index(c[0])))
    notify = mode != "record"
    route = dict(projectId=data["projectId"], taskId=data["taskId"], main=main,
                 mainTurn=data["mainTurn"], source=source,
                 model=plan["model"], thinking=plan["thinking"],
                 userMessageId=mid if notify else "", channel=mode)
    if spec.get("chromeFallback") and HANDOFF["BROWSER"]["restricted"](selected):
        spec.pop("chromeFallback")
        spec.pop("browserStart")
    if standard:
        route["speed"] = "standard"
    route["access"] = dict(spec, ledgerVerified=selected.get("canWriteReceipts") is True)
    if selected.get("canWriteReceipts") is False:
        route["access"]["ledgerDenied"]=True
    route["requestId"] = HANDOFF["request_id"](route)
    with HANDOFF["read_ledger"](project) as db:
        prior_id=db.execute("SELECT request FROM intentions WHERE task=? AND parent=?",
                            (data["taskId"],data["mainTurn"])).fetchone()
    if prior_id:
        route["requestId"]=prior_id[0]
    if "resumeUnsent" in data:
        if mode != "explicit" or not standard:
            return dict(ready=False,reason="原单接续需原单签收、标准速度和可核回传")
        route["requestId"] = data["resumeUnsent"]["requestId"]
        route["access"]["browserProhibited"] = True
        for key in ("chromeFallback","browserStart"):
            spec.pop(key,None)
            route["access"].pop(key,None)
    if "continueFrom" in data:
        original = data["continueFrom"]
        if (original["taskId"] != route["taskId"] or HANDOFF["validate"](original) != project
                or original["channel"] == "record" and notify):
            raise ValueError("续派范围或通知限制冲突")
        with HANDOFF["ledger"](project) as db:
            if not db.execute("SELECT 1 FROM assignments WHERE route=? AND turn IS NOT NULL",
                              (HANDOFF["canonical"](original),)).fetchone():
                raise ValueError("原单缺签收凭据")
        route["requestId"] = HANDOFF["request_id"](original)
        if spec.get("chromeFallback") and not HANDOFF["browser_current"](project, route):
            if "local_browser" in spec["requiredTools"]:
                raise ValueError("续派无法核实原单浏览器许可或已有禁令")
            route["access"]["browserProhibited"] = True
            for key in ("chromeFallback", "browserStart"):
                spec.pop(key)
                route["access"].pop(key)
    if timing:
        route["timing"] = timing
    if standing:
        route["authorizationKind"] = "standing"
    body = "\n".join(label + data[k] for k, label in
                     (("goal", "目标 "), ("scope", "范围 "), ("evidence", "验收 ")))
    if staffing:
        body += HANDOFF["STAFF"]["instruction"](data)
        if TRIGGERS["takeover_prompt"](body):
            return dict(ready=False,reason="交接不得要求用户放行主控接手")
    if "大衍路由" in body or (notify and CONFLICT.search(body)):
        return dict(ready=False, reason="通道指令冲突，核对用户原文，禁止覆盖禁发")
    body += "\n核本轮权限，授权内自主执行，跳过非必需工具，不提权、不绕审批。"
    if data.get("objective"):
        route["objectiveId"]=flow["objective"](HANDOFF,project,data)[0]
        if staffing:
            route["resultMode"]=staffing["design"]["resultMode"]
        body += ("\n交付留本会话，用户在这里验收和跟进。完成用 finish，获权只报 status 与入口，依赖、故障和本人必办按约回传。"
                 if route.get("resultMode")=="session" else
                 "\n按原约定交付本分项，协调走 dependency，齐备后由主控汇报。")
    body += "\n无独立工作即结束，禁止休眠、轮询或代等。"
    if timing:
        body += " 仅按本人定时委托查重，按 execution_guide 核 scheduleCheck，未核实不承诺。"
    route["handoff"] = HANDOFF["sha"](HANDOFF["canonical"]([route, body]))
    instruction = HANDOFF["instruction"](route)
    browser_rule = ("按 browserSource 核本人原话及当前限制，仅限本单明确许可的必要操作。"
                    "使用 AI 专窗、独立标签、后台免抢焦点。禁令或撤销优先。"
                    if browser else "本单不使用本机浏览器。")
    if spec.get("chromeFallback"):
        browser_rule = ("优先 API、连接器或 CLI，必要时先内置。仅内置缺失、连接失败、所需页面、登录态或功能不可用时，"
                        "按 execution_guide 实时核 browserCheck，通过即用本机 Chrome，无需另问或等接管。"
                        "复用 Codex AI 专窗，分任务标签、后台免抢焦点。疑似已提交先查结果。禁令、撤销与宿主审批优先。")
    prompt = "\n".join(("大衍路由 "+json.dumps(route, ensure_ascii=False, sort_keys=True),
                        body, browser_rule, instruction))
    args = dict(threadId=source, prompt=prompt, model=plan["model"], thinking=plan["thinking"])
    call = dict(tool="send_message_to_thread", arguments=args)
    check_parameters(data, call)
    if standard:
        stage = SPEED["stage"](HANDOFF,project,data,source,prior or observed["turn"],staffing=staffing)
        if stage:
            return dict(stage,**attribution)
        plan = dict(plan,speed="standard",speedStatus="setting_verified")
    HANDOFF["remember_plan"](project, data, call, route, fresh[1] if fresh else prior,staffing=staffing)
    notice = {"explicit": "", "conditional": "已核长期许可，新专线须核本轮回传工具与权限。签收后再凭回执核对送达，无需重复授权。", "record": NOTICE}
    return dict(ready=True, afterReceipt="release", scheduleConfirmed=False, wakeAndDispatch=bool(prior), route=route, prompt=prompt, notice=notice[mode],
                observed=observed, excluded=excluded, selection=plan, call=call,**attribution)


def verify_local_failure(project, call):
    """Read-only proof. Only a fresh, same-task preflight can use the digest."""
    key = HANDOFF["sha"](HANDOFF["canonical"](call))
    try:
        with HANDOFF["read_ledger"](project) as db:
            db.execute("BEGIN")
            HANDOFF["clear_local_retry"](db,project,key)
    except HANDOFF["ERRORS"]:
        return dict(status="unverified",recovery="keep_owner")
    return dict(status="not_delivered",recovery="retry_local_preflight",replaces=key)


def verify(data):
    # The plain three-field check belongs to the transport verifier. Reviewing
    # a legacy wrong-turn refusal needs an independently checked active turn.
    if data.get("checkFailure") is True and ("call" not in data or (
            "mainTurn" in data and data["call"].get("tool") == "app_server_start")):
        project = HANDOFF["project_for"](data["projectId"])
        review = HANDOFF["UNSENT"]["review"](HANDOFF,project,data)
        if review is not None:
            return review
    call = data["call"]
    init = call["tool"] in ("create_thread", "app_server_start")
    probe = POLICY["is_probe"](call)
    if data.get("checkFailure") is True:
        project = HANDOFF["project_for"](data["projectId"])
        if call["tool"] == "app_server_start":
            if set(data) != {"projectId","call","checkFailure"}:
                return dict(status="unverified",recovery="keep_owner")
            return verify_local_failure(project,call)
        try:
            failed = HANDOFF["matches_plan"](project, call) and HANDOFF["settle"](project, call)
        except HANDOFF["ERRORS"]:
            failed = False
        if failed:
            if init:
                return dict(status="not_delivered",recovery="check_local_protocol",
                            replaces=HANDOFF["sha"](HANDOFF["canonical"](call)))
            return dict(status="not_delivered", recovery="replan_other_line")
        return dict(status="unverified", recovery="keep_owner")
    if call["tool"] == "send_message_to_thread" and not probe:
        route = HANDOFF["parse_prompt"](call["arguments"]["prompt"])
        if "model" not in route and "thinking" not in route:
            return HANDOFF["verify_legacy"](route, data)
    if init:
        project = HANDOFF["project_for"](data["projectId"])
        if not HANDOFF["matches_plan"](project, call):
            return dict(status="mismatch", reason="未命中本次创建预检")
        receipt, protocol_parent = HANDOFF["creation_turn"](project, call, data.get("receipt"))
        local = HANDOFF["local_observation"](project, receipt["threadId"], receipt["turnId"], call["arguments"],
                                             protocol_parent=protocol_parent)
        if local["status"] != "matched":
            return local
        actual = dict(receipt, source="turn", projectId=call["arguments"]["target"]["projectId"],
                      model=local["actualModel"], reasoningEffort=local["actualThinking"])
        data = dict(data,receipt=receipt,observation=data.get("observation", actual))
        result = POLICY["verify"](data)
        if result["status"] != "matched":
            return result
        if not HANDOFF["settle"](project, call, receipt):
            return dict(status="unverified", recovery="keep_owner", reason="初始化完成凭据尚未核实，不重复创建")
        return dict(local, initializationOnly=True,
                    permissions=ACCESS["observe"](HANDOFF["session_file"],receipt["threadId"],receipt["turnId"]),
                    initialization=dict(projectId=data["projectId"],call=call,receipt=receipt,observation=actual))
    result = POLICY["verify"](data)
    if result["status"] == "matched":
        project = HANDOFF["project_for"](data["observation"]["projectId"])
        if not HANDOFF["matches_plan"](project, data["call"]):
            return dict(status="mismatch", reason="未命中原始派前参数")
        receipt = data["receipt"]
        if data["call"]["tool"] == "send_message_to_thread" and receipt["threadId"] not in project["threads"]:
            return dict(status="unverified")
        request = dict(call["arguments"])
        with HANDOFF["read_ledger"](project) as db:
            if db.execute("SELECT 1 FROM speed_bindings WHERE call_hash=?",
                           (HANDOFF["sha"](HANDOFF["canonical"](call)),)).fetchone():
                request["speed"] = "standard"
        local = HANDOFF["local_observation"](project, receipt["threadId"], receipt["turnId"], request)
        if probe and local["status"] == "matched":
            if not HANDOFF["settle"](project, call, receipt):
                return dict(status="unverified", recovery="keep_owner")
            local.update(wakeOnly=probe, initializationOnly=init)
        return local
    return result


def start_local(data):
    path = Path(__file__).with_name("app_server.py")
    release = json.loads(path.with_name("release.json").read_text())
    if HANDOFF["sha"](path.read_text()) != release["app_server.py"]:
        raise ValueError("本机协议适配器版本不一致")
    receipt = runpy.run_path(str(path))["start"](HANDOFF,data)
    try:
        result = verify(dict(projectId=data["projectId"],call=data["call"],receipt=receipt))
    except HANDOFF["ERRORS"] as exc:
        result = dict(status="unverified", recovery="keep_owner",reason=str(exc))
    result.update(receipt=receipt,transport="app-server")
    return result


def explain_stop(result):
    """Describe only this attempt. Never grant a retry or a controller takeover."""
    if (result.get("rosterOnly") or result.get("review") or "call" in result or result.get("speedOnly") or result.get("ready")
            or result.get("status") == "matched"):
        return result
    if result.get("recovery")=="complete_assignment":
        step = "主控按原委托补全目标、责任、写域和禁扰名单，内部复核后再派。"
    elif result.get("resumeUnsent"):
        step = "按原委托同号接续，核已登记专线并重新验速，无需用户再发指令。"
    elif result.get("recovery") == "review_original":
        step = "仅证实原创建未发出，当前不可派。保留原单，不要求用户提供口令。"
    elif result.get("stage") == "create" and result.get("state") == "planned":
        step = "核原创建拒绝原因。仅旧错轮用 --verify 加 checkFailure=true、当前 mainTurn 和原创建 call，预览缺失传 taskId、originalMainTurn。未启动不能按零成果结案。未核实前不重发、不重建。"
    elif "activeThread" in result:
        step = "保留原单，核原会话。审批中的任务不打断、不重发。"
    elif result.get("status") in ("unverified", "mismatch") or result.get("recovery") == "keep_owner":
        step = "结果未核实，查原单和真实签收，不重发、不重建。"
    else:
        step = "先查原单和签收去重。明确未投递才在授权内自主恢复，无合规路径且确未启动时一次说明具体原因。"
    return dict(result, controllerGuidance=step +
                "内部故障不改变分工，不向用户索要主控直办许可或口令。只有确需本人处理的审批才报告具体请求和入口。")


if __name__ == "__main__":
    verifying = sys.argv[1:] == ["--verify"]
    try:
        entry = {():preflight, ("--verify",):verify, ("--start-local",):start_local}[tuple(sys.argv[1:])]
        result = entry(json.load(sys.stdin))
    except HANDOFF["ERRORS"] as exc:
        result = dict(ready=False, reason="预检失败，已停止派单：" + str(exc),
                      notice="本次预检未通过，未发出新调用。请主控核原单与签收。")
        if sys.argv[1:] == ["--start-local"]:
            result = dict(status="unverified", recovery="keep_owner",reason=str(exc))
        elif verifying:
            result = dict(status="unverified", reason=str(exc))
    print(json.dumps(explain_stop(result), ensure_ascii=False))
