"""Codex preflight with a local dispatch index. Host capability and consent observations come from the caller."""
import json
import os
from pathlib import Path
import re
import runpy
import sys
from uuid import UUID

HANDOFF = runpy.run_path(str(Path(__file__).with_name("handoff.py")))
ACCESS = HANDOFF["ACCESS"]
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
    for field in ("projectId", "taskId", "mainTurn", "goal", "evidence", "scope"):
        if not isinstance(data[field], str) or not data[field].strip():
            raise ValueError("missing " + field)
    if not valid_id(data["mainTurn"]) or not re.fullmatch(r"[\w.-]+", data["taskId"]):
        raise ValueError("invalid turn or task")
    if data.get("dispatchAllowed") is not True or data.get("revoked") is not False:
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
               and valid_id(data.get("userMessageId")) and data.get("explicitPermission") is True
               and data.get("noNotify") is False and data.get("otherChannel") is False)
    with HANDOFF["ledger"](project) as db:
        previous = HANDOFF["prior_efforts"](db, data["taskId"])
    options = list(POLICY["candidates"](data["taskProfile"], previous))
    if not options:
        return dict(ready=False, reason=POLICY["UNAVAILABLE"])
    spec = ACCESS["requirements"](data)
    browser = ACCESS["local_reference"](data, spec, main, HANDOFF["host_events"])
    if browser:
        spec["browserSource"] = browser
    choices, excluded = [], []
    # A migrated directory can still have valid threads even if its old project
    # identifier is absent on this host. A catalog can veto creation only.
    new = data.get("create") or {}
    catalog = new.get("localProjectIds")
    if "localProjectIds" in new and (not isinstance(catalog, list) or any(
            not isinstance(v, str) or not v.strip() for v in catalog)):
        raise ValueError("本地项目列表格式错误")
    project_missing = catalog is not None and pid not in catalog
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
        observed = ACCESS["observe"](HANDOFF["session_file"], tid)
        status = line.get("status") or {}
        flags = status.get("activeFlags") or []
        approval = "waitingOnApproval" in flags
        if line.get("activeTaskId") == data["taskId"] and (
                status.get("type") == "active" or approval):
            current = unavailable(line, observed, "waiting_approval" if approval else "in_use",
                                  "原单等待宿主审批" if approval else "原单执行中")
            return dict(ready=False, reason="原单仍在执行或等待审批，禁止重复派发",
                        recovery=recovery([current], project_missing=project_missing, active=True),
                        activeThread=tid, status=line["status"], observed=observed)
        if line.get("denied") is True:
            excluded.append(unavailable(line, observed, "denied", "明确拒绝，不可重试"))
            continue
        if status.get("type") != "idle" or flags:
            if approval:
                code, why = "waiting_approval", "等待宿主审批，保留原任务"
            elif flags or status.get("type") == "active":
                code, why = "in_use", "会话正在使用，不打断"
            elif status.get("type") == "notLoaded":
                code, why = "not_loaded", "会话尚未加载，不代表缺少模型或用户授权"
            else:
                code, why = "unknown_status", "缺少可信的空闲状态"
            excluded.append(unavailable(line, observed, code, why))
            continue
        if line.get("canExecute") is not True:
            excluded.append(unavailable(line, observed, "execution_unverified", "执行能力未核实"))
            continue
        reason = ACCESS["checkout"](spec, line, observed)
        if reason:
            missing = any(line.get("tools", {}).get(k) != "allowed" for k in spec["requiredTools"])
            excluded.append(unavailable(line, observed, "tool_unavailable" if missing else "write_unverified", reason))
            continue
        writable = ACCESS["receipt_access"](observed, line)
        mode = channel(line, allowed and writable, standing)
        if spec["requireReturn"] and mode == "record":
            excluded.append(unavailable(line, observed, "return_unverified", "不能核实回传所需权限或记账能力"))
            continue
        plan = POLICY["choose"](options, line)
        if plan:
            choices.append((mode, tid, plan, observed, line))
        else:
            excluded.append(unavailable(line, observed, "model_unavailable", POLICY["UNAVAILABLE"]))
    if not choices:
        plan = POLICY["choose"](options, new)
        if (not project_missing and plan and new.get("creationConditionsMet") is True and new.get("hostAllowed") is True
                and new.get("createAllowed") is True and valid_id(mid)
                and grant["permitted"](pid, "create", mid, standing)):
            args = dict(target=dict(type="project", projectId=pid, environment=dict(type="local")),
                        model=plan["model"], thinking=plan["thinking"], prompt=POLICY["create_prompt"](data))
            call = dict(tool="create_thread", arguments=args)
            check_parameters(data, call)
            HANDOFF["remember_plan"](project, data, call)
            return dict(ready=False, initializationOnly=True, selection=plan,
                        call=call)
        advice = recovery(excluded, project_missing=project_missing)
        advice["uncheckedCount"] = len(set(project["threads"]) - seen - {main})
        reasons = {"check_existing_session": "候选会话均未加载",
                   "check_registered_candidates": "未提供可核验的本项目持久专线",
                   "check_model_selection": POLICY["UNAVAILABLE"],
                   "preserve_active_work": "候选会话都在执行或待审批"}
        why = reasons.get(advice["action"], "无可用的已核权专线")
        if project_missing:
            why += "。本地项目列表未匹配原编号，已停止按此编号新建"
        return dict(ready=False, reason=why, recovery=advice, excluded=excluded,
                    notice="当前项未派发。保留原任务，继续其余已获准且无依赖的工作。"
                           "沿用本单用户明确指定的执行方式，不重复索权，不因内部选线暂停整批。")
    mode, source, plan, observed, selected = max(choices, key=lambda c: CHANNELS.index(c[0]))
    notify = mode != "record"
    route = dict(projectId=data["projectId"], taskId=data["taskId"], main=main,
                 mainTurn=data["mainTurn"], source=source,
                 model=plan["model"], thinking=plan["thinking"],
                 userMessageId=mid if notify else "", channel=mode)
    route["access"] = dict(spec, ledgerVerified=selected.get("canWriteReceipts") is True)
    route["requestId"] = HANDOFF["request_id"](route)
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
    if standing:
        route["authorizationKind"] = "standing"
    body = "\n".join(label + data[k] for k, label in
                     (("goal", "目标 "), ("scope", "范围 "), ("evidence", "验收 ")))
    if "大衍路由" in body or (notify and CONFLICT.search(body)):
        return dict(ready=False, reason="通道指令冲突，核对用户原文，禁止覆盖禁发")
    body += ("\n权限 已委托范围内的常规操作自主完成，静默核本轮实际读写与工具许可，不重复请示。优先已获权的只读 API、搜索或 CLI。"
             "不调用非必需的受限工具，不为签收或回执提权。受阻时报告具体缺口，禁止绕过审批。")
    route["handoff"] = HANDOFF["sha"](HANDOFF["canonical"]([route, body]))
    instruction = HANDOFF["instruction"](route)
    browser_rule = ("按 browserSource 核本人原话及当前限制，仅限本单明确许可的必要操作。"
                    "使用 AI 专窗、独立标签、后台免抢焦点。禁令或撤销优先。"
                    if browser else "本单不使用本机浏览器。沿用已授权的其他合规路径，不重复请示。")
    prompt = "\n".join(("大衍路由 "+json.dumps(route, ensure_ascii=False, sort_keys=True),
                        body, browser_rule, instruction))
    args = dict(threadId=source, prompt=prompt, model=plan["model"], thinking=plan["thinking"])
    call = dict(tool="send_message_to_thread", arguments=args)
    check_parameters(data, call)
    HANDOFF["remember_plan"](project, data, call, route)
    notice = {"explicit": "", "conditional": "反向能力待本线实核，确认许可后才可回传。", "record": NOTICE}
    return dict(ready=True, route=route, prompt=prompt, notice=notice[mode],
                observed=observed, excluded=excluded, selection=plan, call=call)


def verify(data):
    call = data["call"]
    if call["tool"] == "send_message_to_thread":
        route = HANDOFF["parse_prompt"](call["arguments"]["prompt"])
        if "model" not in route and "thinking" not in route:
            return HANDOFF["verify_legacy"](route, data)
    result = POLICY["verify"](data)
    if result["status"] == "matched":
        project = HANDOFF["project_for"](data["observation"]["projectId"])
        if not HANDOFF["matches_plan"](project, data["call"]):
            return dict(status="mismatch", reason="未命中原始派前参数")
        receipt = data["receipt"]
        if data["call"]["tool"] == "send_message_to_thread" and receipt["threadId"] not in project["threads"]:
            return dict(status="unverified")
        return HANDOFF["local_observation"](project, receipt["threadId"], receipt["turnId"],
                                            data["call"]["arguments"])
    return result


if __name__ == "__main__":
    verifying = sys.argv[1:] == ["--verify"]
    try:
        result = (verify if verifying else preflight)(json.load(sys.stdin))
    except HANDOFF["ERRORS"] as exc:
        result = dict(ready=False, reason="预检失败，已停止派单：" + str(exc), notice=NOTICE)
        if verifying:
            result = dict(status="unverified", reason=str(exc))
    print(json.dumps(result, ensure_ascii=False))
