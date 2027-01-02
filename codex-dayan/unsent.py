"""A narrowly scoped repair for an unclaimed local initialization, never a retry queue.

The old call digest covers only an initialization prompt. It cannot authorize a
business prompt. Join it to the controller's original typed plan *and* request.
Store only references/digests. No transport, business state, or user prompts here.
"""
import json
from pathlib import Path
import re
import runpy
import shlex
import time

HERE = Path(__file__).resolve().parent
PREFIX = "python3 ~/.codex/skills/codex-dayan/"
FAILURE = dict(status="unverified", recovery="keep_owner", reason="本次创建计划已不属于当前主控轮")
WINDOW = 24 * 60 * 60  # Maximum evidence age, not a timer.
METADATA = {"list_threads", "read_thread", "list_projects", "set_thread_speed", "set_thread_title"}
STOP = "原单证据不足或状态已变，保留原单，不重发、不重建"
UNSAFE = re.compile(
    r"[?？“”‘’「」『』<>\"'｜|：:\x60]|示例|假如|假设|转述|转发|建议|话术|截图|草稿|据说|别人|"
    r"如果|能否|是否|可否|怎么|如何|不[要必准用许]|别再|不再|先别|撤销|取消|停[止用]|"
    r"授权|放行|代办|直办|亲自|代做|审批|改派|接手|本人验证|到期|截止|之前|仅限今天|定时|"
    r"清理|移除|删|清掉|抹掉|清空|覆盖|销毁|格式化|重置|付款|费用|交易|下单|购买|发布|发信|上传|"
    r"发送|发给|交给|外发|转给|分享|交付给|通知他人|转账|账号|密码|凭据|登录|浏览器|对外|跨项目|联网|执行命令|运行脚本|关闭|重启|"
    r"\b(?:delete|remove|reset|publish|pay|send|upload|overwrite|cancel|revoke|stop|sudo)\b", re.I)
RISK = re.compile(r"写入|修改|更改|新建|创建|修复|保存|更新|移动|复制|部署|安装|改动|替换|导出|重做|顺便|接着|然后|同时|并|再把")
READ = r"核对|核验|检查|查看|查一下|查查|看一下|看看|盘点|统计|计算|比对|对比|分析|整理|汇总|列出|列一下|找出|复核|审查|验证"
ASK = re.compile(r"^(?:麻烦|请|帮我|帮忙|你|把|将|先|只读|直接|给我|再)*(?:" + READ + r")\s*([^\n。；，]{2,})")
LOOKUP = re.compile(r"(?:[？?]+|好了告诉我[。！!]?)")


class Refusal(ValueError):
    """Only static, non-sensitive explanations may go back to the controller."""


def require(ok, reason=STOP):
    if not ok:
        raise Refusal(reason)


def seal(h, value):
    return h["sha"](h["canonical"](value))


def message(item, h):
    # In particular, neither a tool result nor a quoted message nor an attachment is consent.
    require(h["uuid"](item["id"]) and len(item["content"]) == 1, "缺少单一可核的本人原生文本")
    part, = item["content"]
    require(part["type"] == "text" and not part.get("text_elements"))
    text = part["text"].strip()
    require(text and "## My request:" not in text and not item.get("source"))
    return text


def check_request(text, plan):
    """Conservative legacy subset: direct, bounded non-destructive work.

    The human's text must determine the object. A plan-only paraphrase, a
    destructive request or an ambiguous permission never becomes executable.
    """
    goal, scope, evidence = (plan[k].strip() for k in ("goal","scope","evidence"))
    mode = plan["access"]["mode"]
    norm = lambda s: re.sub(r"[\s。！!，,、；;]+", "", s)
    body = "\n".join((text, goal, scope, evidence))
    require(len(body) <= 2000 and not UNSAFE.search(body) and not plan.get("timing") and "continueFrom" not in plan
            and not plan.get("browserSource") and "local_browser" not in plan["access"]["requiredTools"],
            "原委托含高风险、时效或不明确限制，不能从旧初始化计划推定授权")
    # When a technical constraint or report description is not
    # verbatim, allow only non-operative read/report constraints, never extra work.
    request = norm(text)
    require(norm(goal) and norm(goal) in request and len(norm(goal)) >= 4, "原生用户消息无法核定原目标和对象")
    require(request in {norm(goal), norm(goal+scope), norm(goal+evidence), norm(goal+scope+evidence)},
            "原始委托与计划目标、范围或约束不一致")
    require(norm(scope) and norm(evidence))
    require(norm(scope) in request or re.fullmatch(
        r"(?:仅|只|限|本|该|当前|项目|仓库|目录|内|只读|不写入|不改动|不修改|文件|代码|数据|范围)+", norm(scope)))
    require(norm(evidence) in request or re.fullmatch(
        r"(?:附上|附|给出|说明|返回|列出|提供|报告|核对|核验|检查|统计|汇总|可核|证明|结果|依据|明细|数据|证据|数量|路径|列表|清单|与|和|及)+",
        norm(evidence)))
    direct = re.sub(r"^(?:请|帮我|麻烦|你|直接|给我|先|只读)+", "", goal)
    if mode == "read":
        require(ASK.fullmatch(goal.rstrip("。！!")) and not RISK.search(re.sub(r"不(?:写入|改动|修改)", "", body))
                and not re.search(r"^(?:" + READ + r")(?:一下|这个|那个|这些|它|原单|原任务|之前的|它们|全部|所有)[。！!]?$", direct),
                "无法核定具体只读对象，保留原单")
    else:
        # Allow only explicitly commissioned new project-local written outputs.
        require(mode == "workspace" and re.fullmatch(r"(?:生成|新建|创建|撰写|编写)[\w .\-]{2,100}\.(?:md|txt|csv|json)[。！!]?",direct)
                and ".." not in direct and norm(scope) in request and "本项目" in scope
                and re.fullmatch(r"(?:仅限|限)?本项目(?:内)?(?:且|仅当|仅在)?(?:目标)?文件不存在时",norm(scope))
                and not RISK.search(scope+evidence),
                "旧单缺少明确的项目内非破坏性写入边界")


def linked(text, task, goal):
    # This is event correlation, not a new permission. Standalone status
    # questions and bare confirmations supply no object and never start work.
    if len(text) > 512:
        return False
    keys = (task, goal.strip().rstrip("。！!"))
    if any(len(k) >= 4 and re.fullmatch(r"(?:请|麻烦)?(?:继续|恢复|接着|接续)(?:处理|推进|派单|派发|执行)?"
              + re.escape(k) + r"[。！!]?",text.replace(" ","")) for k in keys):
        return True
    return any(len(k) >= 4 and re.fullmatch(
        r"(?:请问|请|麻烦|帮我|查一下|看下|看看|关于|跟进|接着|继续|恢复|接续|处理|推进)*"
        + re.escape(k) + r"(?:的|这单|进度|怎么样了|如何了|进展|到哪了|好了吗|完成了吗|做完了吗|继续|接着办|继续推进|继续处理|继续办|请继续|进展如何)+[。！？?!]?",
        text.replace(" ", "")) for k in keys)


def passive_title(project, title):
    # A passive title refresh is not business delivery and grants no authority.
    # Only the same registered controller and its current/earlier marker qualify.
    pattern = r"🧭 (.+)｜大衍([1-9]\d*)\.(0|[1-9]\d*)"
    current = re.fullmatch(pattern, project.get("main_title") or "")
    observed = re.fullmatch(pattern, title)
    require(current and observed and current[1] == observed[1] and title.isprintable()
            and project["threads"].get(project["main"]) == current[0]
            and (int(observed[2]),int(observed[3])) <= (int(current[2]),int(current[3])))


def command(item, project):
    """Parse only host-recorded, non-expanding single CLI invocations."""
    shell, option, code = item["command"]
    require(shell == "/bin/zsh" and option in ("-c","-lc") and code.startswith(PREFIX)
            and item["cwd"] == Path(project["root"]).as_uri() and item.get("source") == "unified_exec_startup"
            and item.get("status") == "completed" and item.get("exit_code") == 0 and item.get("id"))
    command = code[len(PREFIX):]
    if re.fullmatch(r"role\.py(?: --(?:list|native-project|pending|section (?:adapter|rules)|close [a-f0-9-]{36}))?", command):
        return None
    if command.startswith("role.py --confirm-title "):
        arg = command.removeprefix("role.py --confirm-title ")
        title, = shlex.split(arg)
        require(arg == shlex.quote(title))
        passive_title(project,title)
        return None
    head, body, end = command.split("\n")
    require(head.endswith(" <<'JSON'") and end == "JSON")
    name = head.removesuffix(" <<'JSON'")
    args = json.loads(body)
    if name in ("handoff.py","grant.py"):
        require(args["action"] in ("lookup","dispatch","create","return"))
        return None
    require(name in ("dispatch.py","dispatch.py --start-local","dispatch.py --verify"))
    return name, args, json.loads(item["aggregated_output"])


def check_plan(h, plan, call, row, project):
    task, parent, mid, failures, native, _, level, modes = row
    args = call["arguments"]
    require(call["tool"] == "app_server_start" and args["speed"] == "standard"
            and args["target"] == dict(type="project",projectId=native,environment=dict(type="local"))
            and args["prompt"] == h["POLICY"]["create_prompt"](plan)
            and h["POLICY"]["compliant"](args["model"], args["thinking"]) and args["thinking"] == level
            and plan["taskProfile"]["failures"] == failures
            and h["canonical"](plan["taskProfile"]["modalities"]) == modes)
    require((plan["projectId"],plan["taskId"],plan["mainTurn"],plan["userMessageId"]) ==
            (project["project_id"],task,parent,mid) and plan["authorizationKind"] == "standing"
            and all(plan.get(k) is True for k in ("canRecord","dispatchAllowed","dispatchHostAllowed","sourceVerified"))
            and all(plan.get(k) is False for k in ("revoked","noNotify","otherChannel"))
            and plan.get("explicitPermission",True) is True and not plan.get("denied")
            and plan["access"]["requireReturn"] is True)
    new = plan["create"]
    require(new["transport"] == "app-server" and not new.get("replaces")
            and all(new.get(k) is True for k in ("protocolAllowed","userRequestVerified","creationConditionsMet",
                                                "hostAllowed","createAllowed","supportsSpeed")))


def dependency(h, db, project, active, original, key, attribution, mid):
    """An independently signed technical readiness receipt, never an assistant claim."""
    rows = db.execute("""SELECT n.route,n.turn,n.receipt_key,n.request FROM notifications n
        JOIN assignments a ON a.route=n.route AND a.turn=n.turn AND a.recorded=1
        WHERE n.target_turn=? AND n.event='dependency' AND n.token=? AND n.state='submitted'
        AND n.request!=?""", (active,h["sha"]("unsent:"+key),original)).fetchall()
    (raw, turn, receipt, request), = rows
    route = json.loads(raw)
    expected = seal(h,[request,route["mainTurn"],route["source"],turn,"dependency","unsent:"+key])
    require(h["validate"](route) == project and attribution["parent_turn_id"] == turn
            and receipt == expected and h["request_id"](route) == request
            and route["authorizationKind"] == "standing" and route["channel"] == "explicit"
            and route["userMessageId"] == mid and route["access"]["mode"] == "read")
    matches = [e for e in h["return_evidence"](project,route,turn)
               if e["event"] == "dependency" and e["targetTurn"] == active and e["submitted"] and e["received"]]
    require(len(matches) == 1 and receipt and matches[0]["state"] == "submitted")
    return receipt


def events(h, project, origin):
    """Use the host's segment cuts. Skip unrelated turns without decoding their payloads."""
    parts = h["session_parts"](project["main"])
    anchor = origin.encode()
    active = False
    expected = None
    for path, limit in parts:
        require(h["ACCESS"]["_owned"](path))
        with path.open("rb") as stream:
            raw = stream.readline()
            header = json.loads(raw)
            head = header["payload"]
            require(header["type"] == "session_meta" and head["id"] == project["main"]
                    and Path(head["cwd"]).resolve() == Path(project["root"]).resolve())
            if active and expected is not None:
                require(header["ordinal"] == expected)
                expected += 1
            remaining = (path.stat().st_size if limit is None else limit) - stream.tell()
            require(remaining >= 0)
            while remaining:
                raw = stream.readline(remaining)
                require(raw.endswith(b"\n"), "原生记录缺尾，保留原单")
                remaining -= len(raw)
                if not active and (anchor not in raw or b'task_started' not in raw):
                    continue
                record = json.loads(raw)
                event = record["payload"]
                if not active:
                    if (record["type"] != "event_msg" or event.get("type") != "task_started"
                            or event.get("turn_id") != origin):
                        continue
                    active = True
                    expected = record.get("ordinal")
                    require(expected is not None or head.get("history_mode") != "paginated")
                if expected is not None:
                    require(record.get("ordinal") == expected, "原生记录不连续，保留原单")
                    expected += 1
                if record["type"] == "event_msg":
                    yield event
    require(active, "未找到原主控轮的本机记录")


def timeline(h, project, key, row, replacement):
    """Read only the validated session chain. Fail closed on gaps and other effects."""
    main = project["main"]
    task, parent, _, _, _, since, _, _ = row
    active = plan = rejection = request = original = delegation = None
    started = set()
    issued = False
    open_items = set()
    followup = None
    seen = set()
    for ev in events(h,project,parent):
        kind, turn = ev["type"], ev.get("turn_id")
        if kind == "task_started":
            attr = ev["turn_attribution"]
            require(not active and h["uuid"](turn) and turn not in started and turn == attr["turn_id"]
                    and not attr.get("initiating_agent_path"))
            require(attr["turn_trigger"] in ("composer","app_tool_send_message"))
            if attr["turn_trigger"] == "composer":
                require(not attr.get("parent_turn_id") and attr["root_turn_id"] == turn)
            if turn == parent:
                require(attr["turn_trigger"] == "composer" and 0 <= since/1000 - ev["started_at"] <= WINDOW)
            started.add(turn)
            active, followup, delegation = turn, None, None
        elif kind == "task_complete":
            require(not open_items and active == turn and rejection and ev.get("last_agent_message"))
            require(not re.search(r"(?:已经|已)(?:清理|发出|执行|改派|交付|提交|取消|撤销|结案|完成了?任务)",ev["last_agent_message"]),
                    "出现实际操作或结案的矛盾线索，先核结果")
            if turn != parent:
                require(followup and (LOOKUP.fullmatch(followup[1]) or linked(followup[1],task,plan["goal"])))
            active = None
        elif kind in ("token_count","thread_settings_applied"):
            continue
        elif kind in ("item_started","item_completed"):
            require(active and turn == active and ev["thread_id"] == main)
            item = ev["item"]
            typ = item["type"]
            if typ in ("AgentMessage","Reasoning","Plan"):
                continue
            if kind == "item_started":
                require(item.get("id") and item["id"] not in open_items)
                open_items.add(item["id"])
                require(typ in ("CommandExecution","UserMessage","McpToolCall")
                        and (typ != "McpToolCall" or item.get("tool") in METADATA))
                continue
            require(item.get("id") and item["id"] not in seen)
            seen.add(item["id"])
            open_items.discard(item["id"])
            if typ == "UserMessage":
                require(attr["turn_trigger"] == "composer" and not followup)
                followup = item["id"], message(item,h)
                if turn == parent:
                    require(not request and not plan)
                    original, request = followup
            elif typ == "FunctionCallOutput":
                require(turn != parent and not delegation and attr["turn_trigger"] == "app_tool_send_message"
                        and (item.get("kind"),item.get("namespace"),item.get("name")) ==
                        ("delegation","codex_app","send_message_to_thread"))
                delegation = item["output"]
            elif typ == "McpToolCall":
                require(item.get("server") == "codex_app" and item.get("environmentId") == "local"
                        and item["tool"] in METADATA and item["status"] == "completed"
                        and item["result"].get("isError") is False)
                if item["tool"] == "set_thread_title":
                    args = item["arguments"]
                    require(set(args) <= {"source","threadId","title"} and args["threadId"] == main
                            and args.get("source","codex") == "codex")
                    passive_title(project,args["title"])
                if item["tool"] == "set_thread_speed":
                    args = item["arguments"]
                    require(args["threadId"] in project["threads"] and args["threadId"] != main
                            and args == h["SPEED"]["setter"](args["threadId"])["arguments"])
            elif typ == "CommandExecution":
                entry = command(item,project)
                if not entry:
                    continue
                name, data, result = entry
                if name == "dispatch.py --verify":
                    require(data.get("checkFailure") is True and data["projectId"] == project["project_id"]
                            and (seal(h,data.get("call")) == key or
                                 (not data.get("call") and data.get("taskId") == task
                                  and data.get("originalMainTurn") == parent)))
                elif name == "dispatch.py --start-local":
                    expected = dict(call=data["call"],projectId=project["project_id"],hostAllowed=True,
                                    sourceVerified=True,creationConditionsMet=True)
                    require(turn == parent and plan and not rejection and seal(h,data["call"]) == key
                            and h["canonical"](data) == h["canonical"](expected) and result == FAILURE,
                            "未找到唯一的认领前错轮拒绝，保留原单")
                    rejection = item["id"]
                elif "call" in result:
                    call = result["call"]
                    if replacement and seal(h,call) == replacement:
                        require(rejection and not issued and result.get("ready") is True
                                and turn == data["mainTurn"] and data["taskId"] == task)
                        issued = True
                        continue
                    require(request and not plan and not rejection and turn == parent
                            and result.get("initializationOnly") is True and result.get("ready") is False
                            and seal(h,call) == key)
                    check_plan(h,data,call,row,project)
                    plan, plan_id = data, item["id"]
                else:
                    require(data["taskId"] == task and not result.get("ready") and not result.get("route")
                            and not result.get("receipt") and not result.get("activeThread")
                            and not any(r.get("code") in ("denied","in_use","waiting_approval")
                                        for r in result.get("excluded",[])))
            else:
                raise Refusal("存在其他操作或未明路径，保留原单")
        else:
            raise Refusal("历史不完整或存在未明事件，保留原单")
    require(not open_items and request and plan and rejection, "缺本人原文、原预检或认领前拒绝，保留原单")
    ref = dict(callHash=key,taskId=task,mainTurn=parent,requestMessageId=original,
               planId=plan_id,rejectionId=rejection,scopeHash=seal(h,[request,plan]))
    return ref,plan,active,followup,delegation,attr,request


def inspect(h, db, project, key, *, parent=None, replacement=None):
    """Proof of a refusal is not permission. Re-evaluate the event on every use."""
    require(db and project == h["project_for"](project["project_id"]))
    roots = json.loads(h["ROLE"]["REGISTRY"].read_text())
    require([p for p in roots if p["project_id"] == project["project_id"]
             or Path(p["root"]).resolve() == Path(project["root"]).resolve()] == [project])
    row = db.execute("""SELECT a.task,a.parent,a.mid,m.failures,c.native_id,c.planned_ms,m.thinking,m.modes
        FROM attempts a JOIN app_starts s USING(call_hash,task)
        JOIN creations c USING(call_hash,task) JOIN model_plans m USING(call_hash,task,parent)
        WHERE a.call_hash=? AND a.kind='create' AND a.state=? AND a.standing=1
        AND a.target IS NULL AND a.worker IS NULL AND a.prior IS NULL AND s.replaces IS NULL
        AND s.completed=0 AND s.thread_id IS NULL AND s.turn_id IS NULL AND c.origin='app-server'
        AND c.target IS NULL AND c.first_turn IS NULL AND s.original_ms=c.planned_ms""",
        (key,"retired" if replacement else "planned")).fetchone()
    require(row, "非唯一未认领本机创建，保留原单")
    task, origin, mid, _, native, since, _, _ = row
    require(type(since) is int and 0 <= time.time()-since/1000 <= WINDOW, "原单时效不足，保留原单")
    require(native and h["ACCESS"]["local_project"](project,empty_since=since)["projectId"] == native)
    original = h["request_id"](dict(projectId=project["project_id"],main=project["main"],mainTurn=origin,taskId=task))
    require(not db.execute("""SELECT 1 FROM attempts WHERE call_hash NOT IN (?,?) AND
            (task=? OR parent=? OR rowid>(SELECT rowid FROM attempts WHERE call_hash=?))""",
            (key,replacement or "",task,origin,key)).fetchone(), "已有其他路径或替代计划，保留原单")
    require(not db.execute("SELECT 1 FROM reports WHERE task IN (?,?)",(task,original)).fetchone()
            and not db.execute("SELECT 1 FROM notifications WHERE request=?",(original,)).fetchone())
    assignments = db.execute("SELECT parent,route,turn,recorded FROM assignments WHERE task=? OR parent=?",
                             (task,origin)).fetchall()
    if replacement:
        require(len(assignments) == 1 and assignments[0][0] == parent and not assignments[0][2]
                and not assignments[0][3] and json.loads(assignments[0][1])["requestId"] == original)
    else:
        require(not assignments)
    ref, plan, current, followup, delegation, attr, request = timeline(h,project,key,row,replacement)
    ref["requestId"] = original
    if not parent:
        return ref,plan
    check_request(request,plan)
    require(current == parent and h["uuid"](parent), "当前主控轮不匹配，保留原单")
    if delegation:
        ref["eventId"] = dependency(h,db,project,parent,original,key,attr,mid)
        require("[大衍回执 " + ref["eventId"] + "]" in delegation)
    elif parent == origin:
        ref["eventId"] = ref["rejectionId"]
    else:
        require(followup and linked(followup[1],task,plan["goal"]), "当前事件不属于原委托，仅查状态")
        ref["eventId"] = followup[0]
    ref["eventTurn"] = current
    grant = runpy.run_path(str(HERE/"grant.py"))["status"](project["project_id"])
    src = grant.get("source") or {}
    require({"create","return","dispatch"} <= set(grant["operations"])
            and src["userMessageId"] == mid and mid != ref["requestMessageId"]
            and h["BROWSER"]["original"](src,h["host_events"]) == src["text"].strip()
            and h["SPEED"]["preference"](h) == "standard", "原始调度许可或速度凭据不再有效")
    ref["grantHash"] = seal(h,src)
    return ref,plan


def worker_ready(h, db, project, worker, replacement=None):
    require(worker != project["main"] and worker in project["threads"])
    require(not db.execute("""SELECT 1 FROM attempts WHERE worker=? AND call_hash!=?
                             AND state IN ('planned','sending')""",(worker,replacement or "")).fetchone())
    try:
        member = h["ACCESS"]["local_project"](project,child=worker,since_ms=0)
    except ValueError:
        # NULL is eligible only for a separately proven protocol initialization.
        require(h["created_here"](project,worker))
        member = h["ACCESS"]["local_project"](project,child=worker,since_ms=0,protocol=True)
    require(member)
    entries = json.loads(h["ROLE"]["REGISTRY"].read_text())
    require(sum(worker in p["threads"] or worker == p["main"] for p in entries) == 1)
    observed = h["ACCESS"]["observe"](h["session_file"],worker)
    require(observed["turn"] and observed["sandbox"] != "unknown" and observed["approval"] != "unknown"
            and h["completed"](project,worker,observed["turn"]), "专线未空闲、审批或权限记录未核实")
    return observed


def preflight(h, db, project, data):
    proof = data["resumeUnsent"]
    require(isinstance(proof,dict) and data["lines"] and not data.get("create")
            and not any(k in data for k in ("continueFrom","prompt","call")))
    ref, plan = inspect(h,db,project,proof["callHash"],parent=data["mainTurn"])
    require(ref == proof)
    # Only the active turn, current lines, speed ticket and one escalation
    # change. Compare the entire rest, including unknown future restrictions.
    expected = {k:v for k,v in plan.items() if k not in ("lines","create")}
    expected["mainTurn"] = ref["eventTurn"]
    expected["taskProfile"] = dict(plan["taskProfile"],failures=plan["taskProfile"]["failures"]+1)
    actual = {k:v for k,v in data.items() if k not in ("lines","create","resumeUnsent","speedTicket")}
    require(h["canonical"](actual) == h["canonical"](expected), "目标、约束、授权或升档参数与原单不一致")
    for line in data["lines"]:
        require(not line.get("probeAllowed") and line.get("activeTaskId") != data["taskId"]
                and "waitingOnApproval" not in ((line.get("status") or {}).get("activeFlags") or ())
                and "waitingOnApproval" not in ((line.get("lastTurn") or {}).get("activeFlags") or ()))
    return ref


def candidate(h, db, project, data, worker):
    """Do not relax any observation for the selected line; other inactive lines can be excluded."""
    line, = [line for line in data["lines"] if line["threadId"] == worker]
    last = line["lastTurn"]
    require(not any(line.get(k) for k in ("probeAllowed","returnDenied","denied","activeTaskId","archived"))
            and line.get("hostId") == "local" and line.get("kind") == "persistent"
            and Path(line["cwd"]).resolve() == Path(project["root"]).resolve()
            and line["status"]["type"] in ("idle","notLoaded") and not line["status"].get("activeFlags")
            and last["status"] == "completed" and not last.get("error") and not last.get("activeFlags")
            and line["canSend"] is True and line["hostAllowed"] is True and line["canExecute"] is True
            and line["supportsSpeed"] is True and line["supportsSelection"] is True,
            "专线未核实、在途或有拒绝，不能转派")
    require(last["id"] == worker_ready(h,db,project,worker)["turn"])


def reserve_speed(h, db, project, data, worker, ticket):
    """Under the speed transaction: do not let two planners displace a live ticket."""
    prior = db.execute("""SELECT u.task,s.issued FROM unsent_resumes u JOIN speed_checks s USING(ticket)
                           WHERE (u.task=? OR s.worker=?) AND u.replacement IS NULL""",
                       (data["taskId"],worker)).fetchall()
    require(all(not h["SPEED"]["fresh"]((issued,)) for _,issued in prior), "接续已在核速，不重复认领")
    if "resumeUnsent" in data:
        ref = preflight(h,db,project,data)
        candidate(h,db,project,data,worker)
        db.execute("DELETE FROM unsent_resumes WHERE task=? AND replacement IS NULL",(ref["taskId"],))
        db.execute("INSERT INTO unsent_resumes VALUES(?,?,?,?,?,NULL)",
                   (ref["taskId"],ref["callHash"],ref["eventTurn"],seal(h,ref),ticket))


def recheck(h, db, project, ticket, parent, worker, replacement=None):
    row = db.execute("SELECT original,parent,seal,replacement FROM unsent_resumes WHERE ticket=?", (ticket,)).fetchone()
    if not row:
        return replacement is None
    if row[1] != parent or row[3] != replacement:
        return False
    try:
        ref, _ = inspect(h,db,project,row[0],parent=parent,replacement=replacement)
        worker_ready(h,db,project,worker,replacement)
        return seal(h,ref) == row[2]
    except h["ERRORS"]:
        return False


def transfer(h, db, project, data, route, key, worker):
    ref = preflight(h,db,project,data)
    candidate(h,db,project,data,worker)
    require(route and route["channel"] == "explicit" and route.get("speed") == "standard"
            and route["requestId"] == ref["requestId"] and data.get("speedTicket"))
    require(db.execute("""UPDATE unsent_resumes SET replacement=? WHERE task=? AND original=?
                         AND parent=? AND seal=? AND ticket=? AND replacement IS NULL""",
                       (key,ref["taskId"],ref["callHash"],ref["eventTurn"],seal(h,ref),data["speedTicket"])).rowcount == 1)
    require(db.execute("UPDATE attempts SET state='retired' WHERE call_hash=? AND state='planned'",
                       (ref["callHash"],)).rowcount == 1)


def old_key(h, db, data):
    """The caller may not have the full tool preview. Never accept a naked task number."""
    keys = set(data) - {"mainTurn","projectId","checkFailure"}
    if keys == {"call"}:
        return seal(h,data["call"])
    require(keys == {"taskId","originalMainTurn"} and h["uuid"](data["originalMainTurn"]) and db)
    (key,), = db.execute("""SELECT a.call_hash FROM attempts a JOIN app_starts s USING(call_hash,task)
        WHERE a.task=? AND a.parent=? AND a.kind='create' AND a.state='planned'""",
        (data["taskId"],data["originalMainTurn"])).fetchall()
    return key


def review(h, project, data):
    # The first result concerns transport only. Never mint permission with a lookup.
    try:
        with h["read_ledger"](project) as db:
            key = old_key(h,db,data)
            if "call" in data and (not db or not db.execute(
                    "SELECT 1 FROM attempts WHERE call_hash=? AND kind='create' AND state='planned'",(key,)).fetchone()):
                return None  # Other claim states belong to the normal transport verifier.
            ref,_ = inspect(h,db,project,key)
            result = dict(status="not_delivered",recovery="review_original",original=ref,
                          notice="原创建在认领前被拒，未启动。当前事件、授权和范围仍须核实。")
            if data.get("mainTurn"):
                try:
                    result["resumeUnsent"],_ = inspect(h,db,project,key,parent=data["mainTurn"])
                except Refusal as exc:
                    result["notice"] = str(exc)
                except h["ERRORS"]:
                    result["notice"] = "当前事件、原始授权或任务边界未核清，仅查状态，保留原计划。"
            return result
    except Refusal as exc:
        return dict(status="unverified",recovery="keep_owner",notice=str(exc))
    except h["ERRORS"]:
        return dict(status="unverified",recovery="keep_owner",
                    notice="缺少唯一未认领计划、完整原委托或原生拒绝证据，或存在其他路径。未核实前不重建。")


def restore(h, project, data):
    """Hydrate old business fields only. Live tool access and consent must be checked afresh."""
    proof = data["resumeUnsent"]
    require(isinstance(proof,dict))
    with h["read_ledger"](project) as db:
        ref,plan = inspect(h,db,project,proof["callHash"],parent=data["mainTurn"])
    require(ref == proof)
    original = {k:plan[k] for k in ("goal","scope","evidence","access","browserDenied","browserScopeVerified","work") if k in plan}
    original["taskProfile"] = dict(plan["taskProfile"],failures=plan["taskProfile"]["failures"]+1)
    return dict(original,**data)
