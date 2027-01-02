"""Local dispatch evidence. No transport, business payloads, or grants."""
from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import html
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import sys
import time
from uuid import UUID

HOME = Path.home() / ".codex"
STAFF = runpy.run_path(str(Path(__file__).with_name("staffing.py")))
FLOW = runpy.run_path(str(Path(__file__).with_name("continuity.py")))
UNSENT = runpy.run_path(str(Path(__file__).with_name("unsent.py")))
SPEED = runpy.run_path(str(Path(__file__).with_name("speed.py")))
TRIGGERS = runpy.run_path(str(Path(__file__).with_name("triggers.py")))
BROWSER = runpy.run_path(str(Path(__file__).with_name("browser.py")))
ACCESS = runpy.run_path(str(Path(__file__).with_name("access.py")))
POLICY = runpy.run_path(str(Path(__file__).with_name("model_policy.py")))
ROLE = runpy.run_path(str(Path(__file__).with_name("role.py")))
NOTICE = "签收尚未核实，请按原单查证，勿重复投递。"
RECORD = "仅留可接续记录，不跨会话发信。"
CONDITIONAL = ("反向能力待执行端核实。仅本项目本轮原生派单、用户原始许可、当前授权及宿主工具均核实通过，"
               "才按 execution_guide 单次 send_message_to_thread 回原主控。否则不发。")
LEGACY_RETURN = ("依 execution_guide 核实许可并去重，整项验真 summary、需本人立即 blocker，"
          "仅用 send_message_to_thread 单次回原主控。")
RETURN = ("依 execution_guide 核实许可并去重，整项验真 summary，需本人介入、实质无法核实或须纠错立即 blocker，"
          "仅用 send_message_to_thread 单次回原主控。")


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def request_id(route):
    return route.get("requestId") or sha(canonical(
        [route[k] for k in ("projectId", "main", "mainTurn", "taskId")]))


def instruction(route):
    if route["channel"] == "record":
        return RECORD
    if route["channel"] == "conditional":
        return CONDITIONAL
    if route.get("resultMode")=="session":
        return "依 execution_guide 核权，日常只报 status 和入口。必要事件用 send_message_to_thread 单次回原主控。"
    return RETURN if "handoff" in route else LEGACY_RETURN


def parse_prompt(prompt):
    first = prompt.partition("\n")[0]
    if not first.startswith("大衍路由 ") or prompt.count("大衍路由 ") != 1:
        raise ValueError("invalid routing header")
    return json.loads(first.removeprefix("大衍路由 "))


def uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value


def project_for(pid, worker=False):
    actor = os.environ["CODEX_THREAD_ID"]
    rows = json.loads(ROLE["REGISTRY"].read_text())
    project, = [p for p in rows if p["main"] == actor or actor in p["threads"]]
    if (not uuid(actor) or (actor == project["main"]) == worker
            or pid != project["project_id"]
            or Path(project["root"]).resolve() != ROLE["project_root"](Path.cwd())):
        raise ValueError("role or project mismatch")
    return project


def validate(route, worker=False):
    project = project_for(route["projectId"], worker)
    main, source = route["main"], route["source"]
    rows = json.loads(ROLE["REGISTRY"].read_text())
    if (main != project["main"] or source == main or source not in project["threads"]
            or (worker and source != os.environ["CODEX_THREAD_ID"])
            or any(sum(t == p["main"] or t in p["threads"] for p in rows) != 1 for t in (main, source))
            or not all(uuid(route[k]) for k in ("main", "source", "mainTurn"))
            or not re.fullmatch(r"[\w.-]+", route["taskId"])
            or route["channel"] not in ("explicit", "conditional", "record")
            or not re.fullmatch("[a-f0-9]{64}", request_id(route))
            or (route["channel"] == "conditional" and (route.get("authorizationKind") != "standing"
                                                        or not route.get("handoff") or not route.get("requestId")))
            or not (route["channel"] == "record" and route["userMessageId"] == ""
                    or uuid(route["userMessageId"]))):
        raise ValueError("invalid assignment")
    return project


def ledger_path(project, create=False):
    base = HOME / "dayan-handoffs"
    if create:
        base.mkdir(mode=0o700, exist_ok=True)
    elif not base.exists():
        return None
    if base.is_symlink() or base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o077:
        raise ValueError("unsafe ledger directory")
    path = base / (sha(canonical([project["project_id"], project["main"]])) + ".sqlite")
    if create:
        os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
    elif not path.exists():
        return None
    st = path.stat()
    if path.is_symlink() or not path.is_file() or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_nlink != 1:
        raise ValueError("unsafe ledger")
    return path


@contextmanager
def read_ledger(project):
    """No creation, migration, write lock or journal side effects on the proof path."""
    path = ledger_path(project)
    if not path:
        yield None
        return
    db = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=0.5)
    try:
        db.execute("PRAGMA query_only=ON")
        yield db
    finally:
        db.close()


@contextmanager
def ledger(project):
    db = sqlite3.connect(ledger_path(project, create=True), timeout=0.5)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            SPEED["schema"](db)
            FLOW["schema"](db)
            STAFF["schema"](db)
            db.execute("""CREATE TABLE IF NOT EXISTS unsent_resumes(
                task TEXT PRIMARY KEY, original TEXT UNIQUE, parent TEXT, seal TEXT,
                ticket TEXT UNIQUE, replacement TEXT UNIQUE)""")
            db.execute("""CREATE TABLE IF NOT EXISTS assignments(
                task TEXT, parent TEXT, worker TEXT, route TEXT UNIQUE, prompt_hash TEXT,
                turn TEXT, recorded INTEGER DEFAULT 0, UNIQUE(task,parent,worker))""")
            db.execute("""CREATE TABLE IF NOT EXISTS reports(
                task TEXT, event TEXT, token TEXT, UNIQUE(task,event,token))""")
            db.execute("""CREATE TABLE IF NOT EXISTS model_plans(
                call_hash TEXT PRIMARY KEY, task TEXT, parent TEXT, thinking TEXT,
                failures INTEGER, modes TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS attempts(
                call_hash TEXT PRIMARY KEY, task TEXT, parent TEXT, worker TEXT,
                kind TEXT, prior TEXT, mid TEXT, standing INTEGER, state TEXT, target TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS creations(
                call_hash TEXT PRIMARY KEY, task TEXT UNIQUE, native_id TEXT, origin TEXT,
                planned_ms INTEGER, target TEXT UNIQUE, first_turn TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS app_starts(
                call_hash TEXT PRIMARY KEY, task TEXT UNIQUE, replaces TEXT, original_ms INTEGER,
                thread_id TEXT UNIQUE, turn_id TEXT UNIQUE, completed INTEGER DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS candidate_reviews(
                task TEXT PRIMARY KEY, parent TEXT, scope TEXT, issued REAL, completed_turns TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS attempt_task ON attempts(task,state)")
            db.execute("CREATE INDEX IF NOT EXISTS model_task ON model_plans(task)")
            db.execute("""CREATE TABLE IF NOT EXISTS notifications(
                request TEXT, event TEXT, token TEXT, route TEXT, turn TEXT,
                state TEXT, brief TEXT, receipt_key TEXT, target_turn TEXT, correction INTEGER,
                PRIMARY KEY(request,event,token))""")
            db.execute("CREATE INDEX IF NOT EXISTS return_line ON notifications(route,turn)")
            FLOW["track_changes"](db)
            yield db
    finally:
        db.close()


def prior_efforts(db, task):
    return db.execute("SELECT thinking, failures FROM model_plans WHERE task=?", (task,)).fetchall()


def completed(project, tid, turn, **checks):
    return ACCESS["completed"](session_file, ROLE["project_root"], project, tid, turn, **checks)


def pending_attempt(db, task, parent):
    return db.execute("""SELECT kind,worker,state FROM attempts WHERE task=? AND
        (state IN ('planned','sending') OR (parent=? AND state='received')) LIMIT 1""",
        (task, parent)).fetchone()


def review_scope(data):
    # The follow-up adds a create target, never another commission or grant.
    return sha(canonical({k:v for k,v in data.items() if k not in ("lines","create")}))


def check_review(db, project, task, parent, *, data=None, ticket=None):
    """Exclusions are not permissions. Recheck membership, lifecycle and outstanding work."""
    current = project_for(project["project_id"])
    workers = set(current["threads"]) - {current["main"]}
    if current != project:
        raise ValueError("登记已变更，重新核对原单")
    if not workers:
        return
    row = db.execute("""SELECT issued,scope,completed_turns FROM candidate_reviews
                        WHERE task=? AND parent=?""", (task,parent)).fetchone()
    if not SPEED["fresh"](row) or (data is not None and row[1] != review_scope(data)):
        raise ValueError("本轮缺少完整有效的候选核验，请主控将原候选和创建参数一起预检")
    turns = json.loads(row[2])
    registrations = json.loads(ROLE["REGISTRY"].read_text())
    record = db.execute("SELECT checked FROM work_checks WHERE ticket=? AND worker IS NULL",(ticket,)).fetchone()
    if record:
        checked, fresh = json.loads(record[0])
        if fresh or turns!=checked or not set(turns)<=workers or not STAFF["current"](globals(),db,project,ticket):
            raise ValueError("新建时职责、写域或候选有变")
    elif workers != set(turns):
        raise ValueError("本轮候选名单已变化")
    for tid, turn in turns.items():
        if (not uuid(tid) or not uuid(turn)
                or sum(tid in p["threads"] or tid == p["main"] for p in registrations) != 1
                or not completed(project, tid, turn)
                or db.execute("SELECT 1 FROM attempts WHERE worker=? AND state IN ('planned','sending')",
                              (tid,)).fetchone()):
            raise ValueError("候选归属、末轮或在途状态变化，保留原单")


def rejected_desktop(project, key, parent, native_id, since):
    """A typed routing rejection and no possible new local thread are both required."""
    if not since or not native_id:
        return False
    member = ACCESS["local_project"](project, empty_since=since)
    if not member or member["projectId"] != native_id:
        return False
    calls = []
    for ev in host_events(project["main"], b'McpToolCall'):
        item = ev.get("item") or {}
        if (ev.get("type") == "item_completed" and ev.get("turn_id") == parent
                and ev.get("thread_id") == project["main"] and item.get("server") == "codex_app"
                and item.get("type") == "McpToolCall" and item.get("tool") == "create_thread"):
            calls.append(item)
    if len(calls) != 1:
        return False
    item = calls[0]
    args = item["arguments"]
    result = item.get("result") or {}
    message = f"Unknown projectId: {native_id}. Call list_projects to find available projects."
    return (sha(canonical(dict(tool="create_thread",arguments=args))) == key
            and args["target"] == dict(type="project",projectId=native_id,environment=dict(type="local"))
            and item.get("environmentId") == "local" and item.get("status") == "failed"
            and item.get("pluginId") == "codex-app-tools@openai-bundled"
            and not item.get("error") and result.get("isError") is True
            and set(result) <= {"isError", "content", "_meta"}
            and result.get("content") == [dict(type="text",text=message)])


def _closed_origin(history, main, parent, attr, first, begin, end, found, key):
    """Stronger evidence for ignoring a *different* pending plan. No message text is saved."""
    turn, = history.execute("""SELECT root_turn_id,first_user_item_id,rollout_end_ordinal,status,error_json
        FROM thread_turns WHERE thread_id=? AND turn_id=?""", (main,parent))
    root, message, last, status, error = turn
    (pos, item), = first
    source = attr["turn_trigger"]
    if (status != "completed" or error is not None or not uuid(root)
            or attr["turn_id"] != parent or attr["root_turn_id"] != root
            or attr.get("initiating_agent_path") is not None or last != end or not begin < pos < found[False][0]
            or not message or message != item["id"]):
        raise ValueError("主控轮次、结束记录或独立来源不一致")
    view, = history.execute("""SELECT item_id,rollout_ordinal,item_type,json_extract(item_json,'$.id'),
          json_extract(item_json,'$.type'),json_extract(item_json,'$.clientId'),
          json_extract(item_json,'$.namespace'),json_extract(item_json,'$.name'),json_extract(item_json,'$.kind')
          FROM thread_items WHERE thread_id=? AND turn_id=? AND item_type IN ('userMessage','functionCallOutput')""",
                            (main,parent))
    if source == "composer":
        fields = ("userMessage",item.get("client_id"),None,None,None)
        if (root != parent or attr.get("parent_turn_id") is not None or item["type"] != "UserMessage"
                or not uuid(message) or not uuid(fields[1])):
            raise ValueError("缺少独立的本人输入记录")
    elif source == "app_tool_send_message":
        fields = ("functionCallOutput",None,"codex_app","send_message_to_thread","delegation")
        if (root == parent or attr.get("parent_turn_id") != root or item["type"] != "FunctionCallOutput"
                or (item["namespace"],item["name"],item["kind"]) != fields[2:]
                or not item["output"].startswith("<codex_delegation>")
                or not re.search(r"(?<![\w.-])"+re.escape(found[False][2]["taskId"])+r"(?![\w.-])",item["output"])):
            raise ValueError("缺少原生独立委托记录")
    else:
        raise ValueError("原始委托来源未核实")
    if tuple(view) != (message,pos,fields[0],message,*fields):
        raise ValueError("委托来源与投影不符")
    check, _, request, result = found["verify"]
    _, _, original, plan = found[False]
    commands = [found[k] for k in (False,True,"verify")]
    calls = [cmd[1] for cmd in commands]
    if (len(set(calls)) != 3 or not found[True][0] < check < end
            or request != dict(projectId=original["projectId"],call=plan["call"])
            or result != dict(status="unverified",reason="新建回执缺失、冲突或目标已登记",
                              controllerGuidance=found[True][3]["controllerGuidance"])
            or history.execute("""SELECT 1 FROM thread_items WHERE thread_id=? AND turn_id=? AND
               (json_extract(item_json,'$.tool')='create_thread' OR (item_type='commandExecution'
                AND (instr(json_extract(item_json,'$.command'),'--start-local')>0
                  OR instr(json_extract(item_json,'$.command'),'--verify')>0
                  OR instr(json_extract(item_json,'$.command'),'dispatch.py <<')>0)
                AND item_id NOT IN (?,?,?)))""", (main,parent,*calls)).fetchone()):
        raise ValueError("同轮创建、复核或回执记录存在冲突")
    # Compare fingerprints only. A different number alone cannot distinguish a replay.
    labels = [original[k] for k in ("goal","scope","evidence")] + [plan["call"]["arguments"]["title"]]
    args, selection = plan["call"]["arguments"], plan["selection"]
    if (not all(selection[k] == args[k] for k in ("model","thinking","speed"))
            or selection["speedStatus"] != "requested" or plan["nativeProject"]["projectId"] != original["projectId"]
            or original.get("continueFrom") or original.get("revoked") is not False
            or any(original.get(k) is not True for k in ("dispatchAllowed","dispatchHostAllowed","sourceVerified"))
            or any(original["create"].get(k) is not True for k in
                   ("createAllowed","creationConditionsMet","hostAllowed","protocolAllowed","userRequestVerified"))):
        raise ValueError("原计划选择、来源或授权证据不符")
    return dict(parent=parent,root=root,source=source,message=message,begin=begin,end=end,
                calls=calls,key=key,task=original["taskId"],proof=sha(canonical(commands)),
                labels=[sha("".join(s.split()).casefold()) for s in labels])


def _local_failure(project, parent, key, origins=None):
    """Only a native, indexed 4.23 preflight followed by its exact pre-claim failure.

    No caller-provided error text, command IDs or absence of a receipt are evidence.
    """
    main, root = project["main"], Path(project["root"]).resolve()
    index, = [p for p in HOME.glob("thread_history_*.sqlite") if p.stem[15:].isdigit()]
    if not ACCESS["_owned"](index):
        raise ValueError("缺少可信命令投影")
    prefix = "python3 ~/.codex/skills/codex-dayan/dispatch.py"
    starts, done, first = [], [], []
    found = {}
    with closing(sqlite3.connect(index.as_uri()+"?mode=ro",uri=True,timeout=0.5)) as history:
        history.execute("PRAGMA query_only=ON")
        history.execute("PRAGMA trusted_schema=OFF")
        history.execute("BEGIN")
        begin, = history.execute("""SELECT rollout_ordinal FROM thread_turns
                     WHERE thread_id=? AND turn_id=? AND status='completed'""", (main,parent))
        projected = history.execute("""SELECT rollout_ordinal,item_id FROM thread_items
             WHERE thread_id=? AND turn_id=? AND item_type='commandExecution'
             AND instr(item_json,'--start-local')>0 AND instr(json_extract(item_json,'$.command'),'--start-local')>0""",
                                    (main,parent)).fetchall()
        with session_file(main).open("rb") as stream:
            for raw in stream:
                if parent.encode() not in raw and key.encode() not in raw:
                    continue
                row = json.loads(raw)
                if row["type"] != "event_msg":
                    continue
                ev = row["payload"]
                kind = ev.get("type")
                ordinal = row["ordinal"]
                if ev.get("turn_id") != parent:
                    if kind == "item_completed" and "--start-local" in str(ev.get("item",{}).get("command","")):
                        raise ValueError("另有相关启动记录")
                    continue
                if kind == "task_started":
                    starts.append(ordinal)
                    attr = ev.get("turn_attribution") or {}
                if kind == "task_complete":
                    done.append(ordinal)
                if kind == "turn_aborted":
                    raise ValueError("原创建轮已中止")
                if kind != "item_completed":
                    continue
                item = ev["item"]
                if origins is not None and item["type"] in ("UserMessage","FunctionCallOutput"):
                    if ev.get("thread_id") != main:
                        raise ValueError("原始输入会话不符")
                    first.append((ordinal,item))
                if item["type"] == "McpToolCall" and item.get("tool") == "create_thread":
                    raise ValueError("同轮另有创建调用")
                if item["type"] != "CommandExecution":
                    continue
                argv = item["command"]
                cmd = argv[-1]
                verify = origins is not None and "--verify" in cmd
                if origins is not None and any(k in cmd for k in ("thread/start","turn/start","--enroll")):
                    raise ValueError("同轮另有创建或登记操作")
                if not verify and "--start-local" not in cmd and not cmd.startswith(prefix+" <<"):
                    continue
                lines = cmd.splitlines()
                if (len(lines) != 3 or lines[-1] != "JSON" or lines[0] not in
                        (prefix+" <<'JSON'", prefix+" --start-local <<'JSON'",prefix+" --verify <<'JSON'")):
                    raise ValueError("原命令格式不唯一")
                data = json.loads(lines[1])
                result = json.loads(item["aggregated_output"])
                flag = "verify" if lines[0] == prefix+" --verify <<'JSON'" else "--start-local" in lines[0]
                if not flag and sha(canonical(result.get("call"))) != key:
                    if origins is not None:
                        raise ValueError("同轮另有预检，不能排除冲突")
                    continue
                if (ev.get("thread_id") != main or argv[:-1] not in (["/bin/zsh","-lc"],["/bin/zsh","-c"])
                        or item["source"] != "unified_exec_startup" or item["status"] != "completed"
                        or type(item["exit_code"]) is not int or item["exit_code"] != 0
                        or item["cwd"] not in (str(root),root.as_uri()) or flag in found):
                    raise ValueError("创建调用来源、数量或状态不符")
                raw_view, = history.execute("""SELECT item_json FROM thread_items WHERE thread_id=?
                      AND turn_id=? AND item_id=? AND rollout_ordinal=? AND item_type='commandExecution'""",
                      (main,parent,item["id"],ordinal))
                view = json.loads(raw_view[0])
                if (view["id"] != item["id"] or view["type"] != "commandExecution"
                        or view["source"] != "unifiedExecStartup" or view["cwd"] != str(root)
                        or shlex.split(view["command"]) != argv or view["status"] != "completed"
                        or type(view["exitCode"]) is not int or view["exitCode"] != 0
                        or view["aggregatedOutput"] != item["aggregated_output"]):
                    raise ValueError("原生创建记录和命令投影不一致")
                found[flag] = (ordinal,item["id"],data,result)
        if origins is not None and len(starts) == len(done) == 1:
            origins.append(_closed_origin(history,main,parent,attr,first,starts[0],done[0],found,key))
    before, _, original, plan = found[False]
    at, start_id, launch, failure = found[True]
    call = plan["call"]
    if (starts != [begin[0]] or len(done) != 1 or not begin[0] < before < at < done[0]
            or projected != [(at,start_id)] or plan.get("initializationOnly") is not True
            or plan.get("ready") is not False or call["tool"] != "app_server_start"
            or canonical(launch) != canonical(dict(projectId=project["project_id"],call=call,sourceVerified=True,
                                                   hostAllowed=True,creationConditionsMet=True))
            or failure != dict(status="unverified",recovery="keep_owner",reason="协议与本机主控来源冲突或缺失",
                               controllerGuidance="结果未核实，查原单和真实签收，不重发、不重建。"
                               "内部故障不改变分工，不向用户索要主控直办许可或口令。只有确需本人处理的审批才报告具体请求和入口。")):
        raise ValueError("无法核实唯一的创建前来源拒绝")
    return original, call["arguments"]


def _retry_scope(data, origins):
    scope = review_scope(data)
    return scope + ":" + sha(canonical([scope,origins])) if origins else scope


def unsent_local(db, project, previous, *, replacement=None, origins=None):
    """Prove the prior failure independently of whether a new attempt is safe."""
    current = replacement or previous
    old, = db.execute("""SELECT a.task,a.parent,a.mid,m.thinking,m.failures,s.original_ms,c.planned_ms,m.modes
        FROM attempts a JOIN model_plans m USING(call_hash)
        JOIN app_starts s ON s.task=a.task JOIN creations c ON c.call_hash=s.call_hash
        WHERE a.call_hash=? AND a.kind='create' AND a.standing=1 AND a.state=? AND a.target IS NULL
        AND a.worker IS NULL AND a.prior IS NULL AND m.task=a.task AND m.parent=a.parent
        AND s.call_hash=? AND s.replaces IS ?
        AND c.task=a.task AND c.origin='app-server' AND c.native_id=? AND c.target IS NULL AND c.first_turn IS NULL
        AND s.thread_id IS NULL AND s.turn_id IS NULL AND s.completed=0""",
        (previous, "superseded" if replacement else "planned", current,
         previous if replacement else None, project["project_id"]))
    task, parent, mid, effort, failures, since, planned, modes = old
    if (not since or (not replacement and since != planned) or not uuid(parent) or not uuid(mid)
            or db.execute("SELECT 1 FROM assignments WHERE task=?", (task,)).fetchone()
            or db.execute("SELECT 1 FROM app_starts WHERE replaces=? AND call_hash!=?",
                          (previous,current)).fetchone()
            or db.execute("SELECT 1 FROM attempts WHERE call_hash NOT IN (?,?) AND task=?",
                          (current,previous,task)).fetchone()
            or db.execute("SELECT 1 FROM model_plans WHERE task=? AND call_hash NOT IN (?,?)",
                          (task, current,previous)).fetchone()):
        raise ValueError("存在其他计划、在途或签收，保留原单")
    member = ACCESS["local_project"](project,desktop_user=True)
    original, args = _local_failure(project, parent, previous, origins)
    if origins is not None:
        origins[-1]["original_ms"] = since
        if (modes != canonical(original["taskProfile"]["modalities"])
                or POLICY["EFFORT"].index(effort) < POLICY["minimum"](original["taskProfile"],[])):
            raise ValueError("原计划模型或推理档位不符")
    scoped = db.execute("SELECT checked FROM work_checks WHERE ticket=?",(previous,)).fetchone() if FLOW["has"](db,"work_checks") else None
    if scoped:
        checked, fresh = json.loads(scoped[0])
        if (not original.get("work") or fresh or not STAFF["current"](globals(),db,project,previous)
                or not set(checked)<={l["threadId"] for l in original["lines"]}):
            raise ValueError("原单分工或候选核验不一致")
    elif not original["lines"] or set(l["threadId"] for l in original["lines"]) != set(project["threads"])-{project["main"]}:
        raise ValueError("原始建线范围不一致")
    if (not member or member["projectId"] != project["project_id"] or original["projectId"] != member["projectId"]
            or original["taskId"] != task or original["mainTurn"] != parent or original["userMessageId"] != mid
            or original["authorizationKind"] != "standing" or original["taskProfile"]["failures"] != failures
            or original["create"]["transport"] != "app-server" or original["create"]["title"] != args["title"]
            or original["create"].get("replaces")
            or args["target"] != dict(type="project", projectId=member["projectId"],environment=dict(type="local"))
            or args["prompt"] != POLICY["create_prompt"](original) or args["thinking"] != effort
            or not POLICY["compliant"](args["model"],effort) or args.get("speed") != "standard"):
        raise ValueError("原始委托或建线范围不一致")
    if replacement:
        actual, = db.execute("""SELECT a.parent, r.scope FROM attempts a
            JOIN model_plans m USING(call_hash) JOIN candidate_reviews r ON r.task=a.task AND r.parent=a.parent
            WHERE a.task=? AND a.call_hash=? AND a.state='planned' AND a.kind='create'
            AND a.mid=? AND a.standing=1 AND a.target IS NULL AND a.parent!=? AND m.task=a.task
            AND m.parent=a.parent AND m.failures=?""", (task,replacement,mid,parent,failures+1))
        expected = dict(original, mainTurn=actual[0],taskProfile=dict(original["taskProfile"],failures=failures+1))
        if actual[1] != _retry_scope(expected,origins):
            raise ValueError("原定接续范围已变更")
    else:
        review = db.execute("SELECT issued,completed_turns FROM candidate_reviews WHERE task=? AND parent=? AND scope=?",
                            (task,parent,review_scope(original))).fetchone()
        if not review:
            raise ValueError("缺少原候选核验记录")
        if origins is not None:
            turns = json.loads(review[1])
            if (not 0 < review[0]*1000 < since+1
                    or (turns!=checked if scoped else set(turns)!=set(project["threads"])-{project["main"]})
                    or any(not uuid(turns[line["threadId"]]) or
                           (line.get("lastTurn") or {}).get("id",turns[line["threadId"]]) != turns[line["threadId"]]
                           for line in original["lines"] if line["threadId"] in turns)):
                raise ValueError("原候选核验时序或末轮冲突")
    return original, args, since


def _independent_origins(origins):
    """Closed, non-overlapping native commissions, never two names for one request."""
    for i, a in enumerate(origins):
        for b in origins[:i]:
            if (not (a["end"] < b["begin"] or b["end"] < a["begin"])
                    or {a["root"],a["parent"]} & {b["root"],b["parent"]}
                    or a["message"] == b["message"] or a["task"] == b["task"]
                    or set(a["calls"]) & set(b["calls"])
                    or any(x == y for x,y in zip(a["labels"],b["labels"]))):
                raise ValueError("原始请求、轮次或创建意图不独立")
    if origins and any(other["source"] == origins[-1]["source"] for other in origins[:-1]):
        raise ValueError("同类来源可能为原单续办，保留原单")


def _local_retry_proof(db, project, previous, *, replacement=None, data=None):
    current = replacement or previous
    # No global settlement. Rebuild the entire conflict set on each check under
    # the caller's snapshot (BEGIN IMMEDIATE when reserving or claiming).
    peers = db.execute("""SELECT a.call_hash,a.kind,a.state FROM attempts a
        LEFT JOIN app_starts s USING(call_hash) WHERE a.call_hash IS NULL OR (a.call_hash NOT IN (?,?)
        AND (a.state IN ('planned','sending') OR a.state IS NULL OR s.completed=0
             OR (a.kind='create' AND a.state NOT IN ('verified','superseded','failed'))))
        ORDER BY a.call_hash""",(current,previous)).fetchall()
    if db.execute("""SELECT 1 FROM app_starts s LEFT JOIN attempts a USING(call_hash)
                     WHERE s.completed=0 AND a.call_hash IS NULL""").fetchone():
        raise ValueError("存在未关联的本机创建记录")
    origins = [] if peers else None
    earliest = []
    for key,kind,state in peers:
        if kind != "create" or state != "planned":
            raise ValueError("另有并发或投递不明，保留原单")
        _, _, stamp = unsent_local(db,project,key,origins=origins)
        earliest.append(stamp)
    original, args, since = unsent_local(db,project,previous,replacement=replacement,origins=origins)
    if peers:
        _independent_origins(origins)
        since = min(since,*earliest)
    member = ACCESS["local_project"](project,empty_since=since)
    if (not member or member["projectId"] != project["project_id"]
            or SPEED["preference"](globals()) != "standard"):
        raise ValueError("另有未决计划或项目发生变化，保留原单")
    grant = runpy.run_path(str(Path(__file__).with_name("grant.py")))
    if any(not grant["permitted"](project["project_id"], op, original["userMessageId"], True)
           for op in ("dispatch","create","return")):
        raise ValueError("原授权已变化，保留原单")
    if data is not None:
        failures = original["taskProfile"]["failures"]
        expected = dict(original,mainTurn=data["mainTurn"],
                        taskProfile=dict(original["taskProfile"],failures=failures+1))
        if (original["mainTurn"] == data["mainTurn"] or review_scope(expected) != review_scope(data)
                or data["create"].get("title") != args["title"]):
            raise ValueError("须新轮同单同范围，重核全部候选并上调一档")
        current_parent = runpy.run_path(str(Path(__file__).with_name("app_server.py")))["active_parent"]
        current_parent(globals(),project,data["mainTurn"])
        access = ACCESS["observe"](session_file,project["main"],data["mainTurn"])
        if access["sandbox"] != "danger-full-access" or access["approval"] == "unknown":
            raise ValueError("缺少当前主控轮权限证据")
    return original["taskId"], origins


def clear_local_retry(db, project, previous, *, replacement=None, data=None):
    task, _ = _local_retry_proof(db,project,previous,replacement=replacement,data=data)
    return task


def recovered_line(db, project, task, parent, *, data=None, worker=None):
    """A recovered initialization is valid for just its verified commission and child."""
    if not db.execute("""SELECT 1 FROM attempts WHERE task=? AND kind='create'
                         AND state='superseded'""",(task,)).fetchone():
        return None
    # Bind the initial business dispatch before any speed request, again under
    # the planner lock, and finally at transport claim. No plaintext is stored.
    (target, first, since, native, scope, mid), = db.execute("""
        SELECT s.thread_id,s.turn_id,c.planned_ms,c.native_id,r.scope,a.mid
        FROM attempts a JOIN app_starts s USING(task,call_hash)
        JOIN attempts old ON old.task=a.task AND old.call_hash=s.replaces
        JOIN creations c ON c.call_hash=s.call_hash AND c.task=s.task
        JOIN candidate_reviews r ON r.task=a.task AND r.parent=a.parent
        WHERE a.task=? AND a.parent=? AND a.kind='create' AND a.state='verified'
          AND a.standing=1 AND old.state='superseded' AND old.kind='create'
          AND old.mid=a.mid AND c.origin='app-server' AND s.completed=1
          AND c.target=a.target AND s.thread_id=c.target AND s.turn_id=c.first_turn""",
        (task,parent)).fetchall()
    if (target not in project["threads"] or worker not in (None,target)
            or not completed(project,target,first,answer="READY")
            or not uuid(first) or not uuid(target)
            or ACCESS["local_project"](project,child=target,since_ms=since,protocol=True)["projectId"] != native
            or SPEED["preference"](globals()) != "standard"):
        raise ValueError("接续新线、初始化或速度证据已变，保留原单")
    if data is not None:
        request = {k:v for k,v in data.items() if k != "speedTicket"}
        if (data.get("create") or scope.partition(":")[0] != review_scope(request)
                or len(data["lines"]) != 1 or data["lines"][0]["threadId"] != target
                or data["lines"][0].get("probeAllowed")
                or (data["lines"][0].get("lastTurn") or {}).get("id",first) != first
                or db.execute("SELECT 1 FROM assignments WHERE task=?", (task,)).fetchone()
                or db.execute("SELECT 1 FROM attempts WHERE task=? AND kind!='create'", (task,)).fetchone()):
            raise ValueError("登记后仅限本轮按原委托向新线正式投递一次")
    grant = runpy.run_path(str(Path(__file__).with_name("grant.py")))
    if any(not grant["permitted"](project["project_id"], op, mid, True) for op in ("dispatch","return")):
        raise ValueError("原单授权已失效")
    server = runpy.run_path(str(Path(__file__).with_name("app_server.py")))
    server["active_parent"](globals(),project,parent)
    return target


def reserve_creation(db, project, data, call, identity, key, retry_review=None):
    task = data["taskId"]
    old = db.execute("""SELECT a.call_hash,a.parent,a.state,c.planned_ms,c.target,a.mid,a.standing,m.failures
        FROM attempts a LEFT JOIN creations c ON a.call_hash=c.call_hash
        LEFT JOIN model_plans m ON m.call_hash=a.call_hash WHERE a.task=? AND a.kind='create'""", (task,)).fetchall()
    local = call["tool"] == "app_server_start"
    replaces = data["create"].get("replaces")
    now = time.time_ns() // 1_000_000
    pid = identity["projectId"]
    if retry_review:
        checked, origins = _local_retry_proof(db,project,replaces,data=data)
        if not local or call["arguments"].get("speed") != "standard" or not replaces or checked != task:
            raise ValueError("缺少当前创建接续凭据")
        db.execute("INSERT OR REPLACE INTO candidate_reviews VALUES(?,?,?,?,?)", retry_review)
        check_review(db,project,task,data["mainTurn"],data=data,ticket=key)
        # Bind only this replacement to the exact set of closed evidence.
        if origins:
            db.execute("UPDATE candidate_reviews SET scope=? WHERE task=?", (_retry_scope(data,origins),task))
        # Transfer the one unused slot atomically. The old plan is never callable again.
        if not db.execute("""UPDATE attempts SET state='superseded'
                             WHERE call_hash=? AND task=? AND state='planned'""",(replaces,task)).rowcount:
            raise ValueError("原计划已使用")
        db.execute("UPDATE creations SET call_hash=?,planned_ms=? WHERE call_hash=?", (key,now,replaces))
        db.execute("UPDATE app_starts SET call_hash=?,replaces=? WHERE call_hash=?", (key,replaces,replaces))
        return
    if local:
        check_review(db,project,task,data["mainTurn"],data=data,ticket=key)
    if (db.execute("SELECT 1 FROM attempts WHERE task=? AND kind='business'",(task,)).fetchone()
            or db.execute("SELECT 1 FROM assignments WHERE task=? AND turn IS NOT NULL",(task,)).fetchone()):
        raise ValueError("原单已有派单记录，禁止重新建线")
    if old or replaces:
        if not (local and replaces and len(old) == 1):
            raise ValueError("该单已有创建记录，核原回执，不重复创建")
        previous, parent, state, since, target, mid, standing, failures = old[0]
        if (replaces != previous or state != "failed" or target or not standing
                or mid != data["userMessageId"] or data["taskProfile"]["failures"] <= failures
                or not rejected_desktop(project,previous,parent,pid,since)):
            raise ValueError("缺原单明确未创建证据、原授权或上调档位")
        # Transfer the one creation slot, retaining the original attempt and model history.
        if db.execute("UPDATE creations SET call_hash=?,origin=?,planned_ms=? WHERE call_hash=? AND task=?",
                      (key,identity["source"],now,previous,task)).rowcount != 1:
            raise ValueError("创建归属变化，停止接续")
    else:
        since = now
        db.execute("INSERT INTO creations VALUES(?,?,?,?,?,NULL,NULL)",
                   (key,task,pid,identity["source"],now))
    if local:
        db.execute("INSERT INTO app_starts(call_hash,task,replaces,original_ms) VALUES(?,?,?,?)",
                   (key,task,replaces,since))


def remember_plan(project, data, call, route=None, prior=None, identity=None, *, retry_review=None, staffing=None, review=None):
    """Commit the exact tool arguments as a digest, never the business prompt."""
    profile = data["taskProfile"]
    task = data["taskId"]
    thinking = call["arguments"]["thinking"]
    with ledger(project) as db:
        # Recheck under the writer lock in case another planner raised the floor.
        if POLICY["EFFORT"].index(thinking) < POLICY["minimum"](profile, prior_efforts(db, task)):
            raise ValueError("同单推理档位已上调，需重新核验")
        key = sha(canonical(call))
        parent = data["mainTurn"]
        resuming = "resumeUnsent" in data
        if resuming:
            UNSENT["transfer"](globals(),db,project,data,route,key,call["arguments"]["threadId"])
        worker = call["arguments"].get("threadId")
        kind = "business" if route else "wake" if worker else "create"
        if pending_attempt(db, task, parent) and not (kind == "create" and retry_review):
            if kind != "create" and (data.get("prompt") == call["arguments"]["prompt"] or data.get("call") == call) and db.execute(
                    "SELECT 1 FROM attempts WHERE call_hash=? AND state='planned'", (key,)).fetchone():
                if db.execute("SELECT 1 FROM unsent_resumes WHERE replacement=?", (key,)).fetchone():
                    raise ValueError("接续已有预检或在途调用，保留原单")
                return
            raise ValueError("同单已预检、签收或投递未明，先核原单，禁止重复投递")
        if db.execute("""SELECT 1 FROM assignments WHERE task=? AND parent=? AND turn IS NOT NULL""",
                      (task,parent)).fetchone():
            raise ValueError("原单已有签收，禁止换线重发")
        if kind in ("business","wake"):
            recovered_line(db,project,task,parent,data=data,worker=worker)
        if kind == "business" and not resuming and db.execute("SELECT 1 FROM app_starts WHERE task=?",(task,)).fetchone():
            bound = db.execute("SELECT target FROM creations WHERE task=?", (task,)).fetchone()
            if not bound or bound[0] != worker:
                raise ValueError("只可向本单已核实的新线派发")
            if not data.get("continueFrom") and db.execute(
                    "SELECT 1 FROM assignments WHERE task=? AND turn IS NOT NULL",(task,)).fetchone():
                raise ValueError("该线已有真实签收，禁止跨轮重新派发")
        if worker and db.execute("""SELECT 1 FROM attempts WHERE worker=? AND state IN ('planned','sending')
                AND (prior IS NOT NULL OR ? IS NOT NULL)""", (worker,prior)).fetchone():
            raise ValueError("该专线已有未决派单，先核原单")
        if prior and not completed(project,worker,prior):
            raise ValueError("最近执行轮已变化，重新核对")
        FLOW["guard"](globals(),db,project,data)
        FLOW["bind"](globals(),db,project,data,route=route)
        FLOW["seal"](globals(),db,project,data,key)
        STAFF["seal"](globals(),db,project,data,key,worker,staffing)
        SPEED["bind"](globals(),db,project,data,key,worker)
        if kind == "create":
            if review:
                db.execute("INSERT OR REPLACE INTO candidate_reviews VALUES(?,?,?,?,?)",review)
            reserve_creation(db,project,data,call,identity,key,retry_review)
        db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?,NULL)",
                   (key, task, parent, worker, kind, prior, data.get("userMessageId"),
                    data.get("authorizationKind") == "standing", "planned"))
        if route:
            save_assignment(db, route, call["arguments"]["prompt"])
        db.execute("INSERT OR IGNORE INTO model_plans VALUES(?,?,?,?,?,?)",
                   (sha(canonical(call)), task, data["mainTurn"], thinking,
                    profile["failures"], canonical(profile["modalities"])))


def matches_plan(project, call, parent=None, before_send=False):
    """Both tools and both return channels require a real preflight."""
    args = call["arguments"]
    if not POLICY["compliant"](args.get("model"), args.get("thinking")):
        return False
    with ledger(project) as db:
        row = db.execute("SELECT parent,modes,task FROM model_plans WHERE call_hash=?",
                         (sha(canonical(call)),)).fetchone()
        if not row or (parent and row[0] != parent):
            return False
        if before_send:
            if args["thinking"] not in POLICY["supported"](json.loads(row[1])):
                return False
            rank = POLICY["EFFORT"].index(args["thinking"])
            if any(POLICY["EFFORT"].index(level) > rank for level, _ in prior_efforts(db, row[2])):
                return False
    return True


def claim_call(project, call, parent):
    """Optional hook: recheck live consent and consume the exact plan once."""
    grant = runpy.run_path(str(Path(__file__).with_name("grant.py")))
    key = sha(canonical(call))
    with ledger(project) as db:
        row = db.execute("""SELECT kind,worker,prior,mid,standing,parent FROM attempts
                          WHERE call_hash=? AND state='planned'""", (key,)).fetchone()
        if not row or parent != row[5] or not FLOW["may_claim"](globals(),db,project,key,parent):
            return False
        if row[0] == "create" and db.execute("SELECT 1 FROM unsent_resumes WHERE original=?", (key,)).fetchone():
            return False
        if row[0] == "business" and TRIGGERS["takeover_prompt"](call["arguments"]["prompt"]):
            return False
        if not STAFF["current"](globals(),db,project,key):
            return False
        if not SPEED["before_send"](globals(),db,project,call,key,parent):
            return False
        kind, worker, prior, mid, standing, _ = row
        if kind == "business":
            task, = db.execute("SELECT task FROM attempts WHERE call_hash=?", (key,)).fetchone()
            FLOW["verify_refusal"](globals(),db,task,parent)
            recovered_line(db,project,task,parent,worker=worker)
        resume = db.execute("SELECT ticket FROM unsent_resumes WHERE replacement=?", (key,)).fetchone()
        if resume and not UNSENT["recheck"](globals(),db,project,resume[0],parent,worker,key):
            return False
        ops = ["dispatch"]
        if kind == "create":
            ops.append("create")
            if not creation_scope(db, project, call):
                return False
            if call["tool"] == "app_server_start":
                ops.append("return")
                task, = db.execute("SELECT task FROM attempts WHERE call_hash=?", (key,)).fetchone()
                check_review(db,project,task,parent,ticket=key)
                previous, since = db.execute("SELECT replaces,original_ms FROM app_starts WHERE call_hash=?",
                                              (key,)).fetchone()
                if previous:
                    first, state = db.execute("SELECT parent,state FROM attempts WHERE call_hash=? AND task=?",
                                              (previous,task)).fetchone()
                    if state == "superseded":
                        if clear_local_retry(db,project,previous,replacement=key) != task:
                            return False
                    elif state != "failed" or not rejected_desktop(
                            project, previous, first, call["arguments"]["target"]["projectId"], since):
                        return False
            elif not db.execute("""SELECT 1 FROM creations WHERE call_hash=?
                                     AND origin IN ('catalog+main','catalog+index')""", (key,)).fetchone():
                return False
        if kind == "business" and parse_prompt(call["arguments"]["prompt"])["channel"] != "record":
            ops.append("return")
        if any(not grant["permitted"](project["project_id"], op, mid, standing) for op in ops):
            return False
        if prior and not completed(project, worker, prior):
            return False
        if kind == "create" and call["tool"] == "app_server_start":
            # Recheck inside the writer transaction, even if a caller entered
            # check_host before its parent ended. No peer ticket is consumed.
            server = runpy.run_path(str(Path(__file__).with_name("app_server.py")))
            server["active_parent"](globals(),project,parent)
        if kind=="business":
            STAFF["claim_legacy_write"](globals(),db,project,key,call["arguments"]["prompt"])
        db.execute("UPDATE attempts SET state='sending' WHERE call_hash=?", (key,))
        return True


def creation_scope(db, project, call, child=None):
    row = db.execute("SELECT native_id,origin,planned_ms,target FROM creations WHERE call_hash=?",
                     (sha(canonical(call)),)).fetchone()
    if not row or row[0] != call["arguments"]["target"]["projectId"] or row[3] not in (None, child):
        return False
    member = ACCESS["local_project"](project, child=child, since_ms=row[2],protocol=row[1]=="app-server")
    if member is None:
        return row[1] == "catalog+main"
    return member["projectId"] == row[0]


def creation_turn(project, call, receipt):
    """Resolve the first native turn from a real creation receipt, never from the latest line."""
    key = sha(canonical(call))
    with ledger(project) as db:
        attempt = db.execute("""SELECT parent FROM attempts WHERE call_hash=? AND kind='create'
                                AND state IN ('planned','sending','verified')""", (key,)).fetchone()
        if not attempt:
            raise ValueError("缺创建预检")
    outcome, actual = transport_result(project, call, attempt[0])
    protocol = call["tool"] == "app_server_start"
    if protocol and receipt is None:
        receipt = actual or {}
    tid = receipt.get("threadId")
    if (outcome != "received" or not uuid(tid) or tid != actual.get("threadId") or receipt.get("error")
            or any(tid == p["main"] or tid in p["threads"] for p in json.loads(ROLE["REGISTRY"].read_text()))):
        raise ValueError("新建回执缺失、冲突或目标已登记")
    with ledger(project) as db:
        if not creation_scope(db, project, call, tid):
            raise ValueError("创建前后项目不一致")
    with session_file(tid).open("rb") as stream:
        header = json.loads(stream.readline())["payload"]
        if (header["id"] != tid or header.get("forked_from_id")
                or Path(header["cwd"]).resolve() != Path(project["root"]).resolve()):
            raise ValueError("创建目录不符或继承了历史")
    starts = [e for e in host_events(tid, b'task_started') if e.get("type") == "task_started"]
    if len(starts) != 1:
        raise ValueError("新建首轮尚未核实或已有多轮，保留原线")
    turn = starts[0]["turn_id"]
    attribution = starts[0].get("turn_attribution") or {}
    if (not uuid(turn) or actual.get("turnId") not in (None, turn)
            or receipt.get("turnId") not in (None, turn)
            or attribution.get("parent_turn_id") not in (None, attempt[0])):
        raise ValueError("创建首轮与回执不符")
    if protocol and (attribution.get("parent_turn_id") != attempt[0]
                     or not completed(project,tid,turn,answer="READY")):
        raise ValueError("本机协议首轮归属或完成结果未核实")
    # Direct protocol starts and thread-only desktop receipts need exact input evidence.
    if protocol or not actual.get("turnId"):
        prompt = call["arguments"]["prompt"]
        xml = ("<codex_delegation>\n  <source_thread_id>" + project["main"]
               + "</source_thread_id>\n  <input>" + prompt + "</input>\n</codex_delegation>")
        for ev in host_events(tid, b''):
            if ev.get("type") == "user_message" and ev.get("message") == prompt:
                break
            if (ev.get("type") != "item_completed" or ev.get("thread_id") != tid
                    or ev.get("turn_id") != turn):
                continue
            item = ev.get("item", {})
            if (not protocol and item.get("type") == "FunctionCallOutput" and item.get("kind") == "delegation"
                    and item.get("namespace") == "codex_app" and item.get("name") == "create_thread"
                    and item.get("output") == xml):
                break
            if item.get("type") == "UserMessage" and "".join(
                    part["text"] for part in item["content"] if part.get("type") == "text") == prompt:
                break
        else:
            raise ValueError("创建回执缺轮次及对应初始化证据")
    # This parent comes from the verified creation attempt, never a CLI override.
    return dict(threadId=tid,turnId=turn), attempt[0] if protocol else None


def created_here(project, tid):
    """Authorize metadata lookup for an unregistered initialization receipt only."""
    if not uuid(tid):
        return False
    with read_ledger(project) as db:
        if not db:
            return False
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_starts'").fetchone():
            entry = db.execute("""SELECT c.planned_ms,c.native_id FROM app_starts s
                  JOIN creations c USING(call_hash) JOIN attempts a USING(call_hash)
                  WHERE s.thread_id=? AND s.completed=1 AND s.turn_id=c.first_turn
                  AND c.target=? AND a.state='verified'""",(tid,tid)).fetchone()
            if entry:
                info = ACCESS["local_project"](project,child=tid,since_ms=entry[0],protocol=True)
                return bool(info and info["projectId"]==entry[1])
        pending = dict(db.execute("""SELECT call_hash,parent FROM attempts
                       WHERE kind='create' AND state IN ('planned','sending')"""))
    if not pending:
        return False
    for ev in host_events(project["main"], b'McpToolCall'):
        item = ev.get("item", {})
        if (ev.get("type") != "item_completed" or ev.get("thread_id") != project["main"]
                or item.get("type") != "McpToolCall" or item.get("server") != "codex_app"
                or item.get("tool") != "create_thread" or item.get("status") != "completed"):
            continue
        key = sha(canonical(dict(tool="create_thread",arguments=item["arguments"])))
        if key not in pending or pending[key] != ev.get("turn_id"):
            continue
        result = item.get("result") or {}
        if result.get("isError") is False:
            receipt = json.loads(result["content"][0]["text"])
            if receipt.get("threadId") == tid and not receipt.get("error"):
                with read_ledger(project) as db:
                    return creation_scope(db, project, dict(tool="create_thread",arguments=item["arguments"]),tid)
    return False


def transport_result(project, call, parent):
    """Exact, unique typed host result. An error, timeout or missing receipt alone proves nothing."""
    if call["tool"] == "app_server_start":
        with read_ledger(project) as db:
            row = db.execute("""SELECT s.thread_id,s.turn_id FROM app_starts s
                 JOIN attempts a USING(call_hash) WHERE a.call_hash=? AND a.parent=?
                 AND a.state IN ('sending','verified') AND s.completed=1""",
                 (sha(canonical(call)),parent)).fetchone()
        if row and all(uuid(i) for i in row):
            return "received",dict(threadId=row[0],turnId=row[1])
        return None,None
    matches = []
    main = project["main"]
    for ev in host_events(main, b'McpToolCall'):
        item = ev.get("item", {})
        if (ev.get("type") == "item_completed" and ev.get("thread_id") == main
                and ev.get("turn_id") == parent and item.get("type") == "McpToolCall"
                and item.get("server") == "codex_app" and item.get("tool") == call["tool"]
                and item.get("arguments") == call["arguments"]):
            matches.append(item)
    if len(matches) != 1:
        return None, None
    item = matches[0]
    result = item.get("result") or {}
    if call["tool"] == "create_thread" and item.get("status") == "failed":
        key = sha(canonical(call))
        with read_ledger(project) as db:
            row = db.execute("""SELECT native_id,planned_ms FROM creations WHERE call_hash=?
                              AND target IS NULL AND first_turn IS NULL""",(key,)).fetchone()
        if row and rejected_desktop(project,key,parent,*row):
            return "failed",dict(code="unknown_desktop_project",delivered=False)
        return None,None
    if len(result.get("content") or []) != 1:
        return None,None
    payload = json.loads(result["content"][0]["text"])
    if not isinstance(payload, dict):
        return None,None
    if item.get("status") == "completed" and result.get("isError") is False and not payload.get("error"):
        return "received", payload
    # Only explicit pre-delivery routing failures can release the owner.
    if (call["tool"] != "create_thread" and result.get("isError") is True and payload.get("delivered") is False
            and payload.get("code") in ("thread_not_found", "project_not_found", "thread_archived")
            and not payload.get("turnId")):
        return "failed", payload
    return None, None


def settle(project, call, receipt=None):
    """Resolve initialization or a provably undelivered call. Business receipts use record."""
    key = sha(canonical(call))
    with ledger(project) as db:
        kind, parent, worker, task = db.execute(
            "SELECT kind,parent,worker,task FROM attempts WHERE call_hash=?", (key,)).fetchone()
    outcome, value = transport_result(project, call, parent)
    if not outcome or (outcome == "failed") != (receipt is None):
        return False
    if receipt is not None:
        if kind == "create" and value.get("turnId") is None:
            # creation_turn already matched the native first turn and exact prompt.
            value = dict(value, turnId=receipt["turnId"])
        if (kind == "business" or any(receipt[k] != value[k] for k in ("threadId", "turnId"))
                or not uuid(receipt["threadId"]) or not uuid(receipt["turnId"])):
            return False
        if kind == "create" and not completed(project, receipt["threadId"], receipt["turnId"]):
            return False
        if kind == "wake" and (worker != receipt["threadId"] or not completed(
                project, worker, receipt["turnId"], parent=parent,
                answer=call["arguments"]["prompt"].removeprefix(POLICY["WAKE_PREFIX"]))):
            return False
        outcome = "verified"
    with ledger(project) as db:
        if outcome == "failed" and db.execute(
                "SELECT 1 FROM assignments WHERE task=? AND parent=? AND turn IS NOT NULL",
                (task,parent)).fetchone():
            return False
        if kind == "create" and outcome == "verified":
            if not db.execute("""UPDATE creations SET target=?,first_turn=? WHERE call_hash=?
                AND (target IS NULL OR (target=? AND first_turn=?))""",
                (value["threadId"],value["turnId"],key,value["threadId"],value["turnId"])).rowcount:
                return False
        return db.execute("""UPDATE attempts SET state=?,target=? WHERE call_hash=?
                   AND state IN ('planned','sending',?)""",
                   (outcome,value.get("threadId"),key,outcome)).rowcount == 1


def save_assignment(db, route, prompt):
    values = (route["taskId"], route["mainTurn"], route["source"])
    db.execute("INSERT OR IGNORE INTO assignments(task,parent,worker,route,prompt_hash) VALUES(?,?,?,?,?)",
               (*values, canonical(route), sha(prompt)))
    row = db.execute("SELECT route,prompt_hash,turn FROM assignments WHERE task=? AND parent=? AND worker=?",
                     values).fetchone()
    if row != (canonical(route), sha(prompt), None):
        raise ValueError("同单已签收或派单冲突，先核原单，禁止重复派发")


def prepare(route, prompt):
    with ledger(validate(route)) as db:
        save_assignment(db, route, prompt)
        return True


def prepared(project, route, prompt):
    try:
        with ledger(project) as db:
            return db.execute("SELECT prompt_hash,turn FROM assignments WHERE route=?",
                              (canonical(route),)).fetchone() == (sha(prompt), None)
    except ERRORS:
        return False


@contextmanager
def _history_index():
    index, = [p for p in HOME.glob("state_*.sqlite") if p.stem[6:].isdigit()]
    if (any(Path(os.getenv(k, HOME)).resolve() != HOME for k in ("CODEX_HOME", "CODEX_SQLITE_HOME"))
            or not ACCESS["_owned"](index)):
        raise ValueError("untrusted history index")
    with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        yield db


def _page_boundary(source, base, page):
    """Only a standalone, indexed Desktop controller may continue its own history."""
    registry = ROLE["REGISTRY"]
    if (not all(ACCESS["_owned"](p) for p in (registry, base, page))
            or not re.fullmatch(r"rollout-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-" + source + r"_[a-f0-9-]{36}", page.stem)
            or not uuid(page.stem.rsplit("_", 1)[1])):
        raise ValueError("untrusted controller history")
    projects = json.loads(registry.read_text())
    project, = [p for p in projects if source == p["main"] or source in p["threads"]]
    root, pid = str(Path(project["root"]).resolve()), project["project_id"]
    if (source != project["main"] or source not in project["threads"] or not pid
            or [p for p in projects if p["project_id"] == pid or str(Path(p["root"]).resolve()) == root] != [project]):
        raise ValueError("ambiguous controller registration")
    with _history_index() as db:
        record, = db.execute("""SELECT creator_user_id, creator_account_id, created_at_ms
            FROM threads WHERE id=? AND project_id=? AND cwd=? AND rollout_path=?
            AND source='vscode' AND originator='Codex Desktop' AND thread_source='user'
            AND archived=0 AND archived_at IS NULL AND attached_thread_parent_id IS NULL
            AND agent_path IS NULL AND agent_role IS NULL AND agent_nickname IS NULL
            AND EXISTS (SELECT 1 FROM projects WHERE id=?)
            AND NOT EXISTS (SELECT 1 FROM thread_spawn_edges WHERE child_thread_id=?)""",
            (source, pid, root, str(page), pid, source))
        roots = [(key, path) for key, path in db.execute("SELECT project_id,path FROM project_roots")
                 if key == pid or str(Path(path).resolve()) == root]
    user, account, created = record
    if roots != [(pid, root)] or not all(isinstance(x, str) and x.strip() for x in (user, account)):
        raise ValueError("missing project or account evidence")
    for path in (base, page):
        with path.open("rb") as stream:
            raw = stream.readline()
        head = json.loads(raw)
        meta = head["payload"]
        if not (raw.endswith(b"\n") and head["type"] == "session_meta"
                and meta["id"] == meta["session_id"] == source and meta.get("project_id", pid) == pid
                and meta["cwd"] == root and meta["runtime_workspace_roots"] == [root]
                and meta["creator_user_id"] == user and meta["creator_account_id"] == account
                and meta["account_scoped"] is True and meta["history_mode"] == "paginated"
                and meta["source"] == "vscode" and meta["originator"] == "Codex Desktop"
                and meta["thread_source"] == "user" and meta.get("host_id", "local") == "local"
                and meta.get("ephemeral", False) is False and meta.get("archived", False) is False
                and all(meta.get(k) is None for k in ("forked_from_id", "forked_from", "parent_thread_id",
                    "attached_to_thread_id", "attached_thread_parent_id", "agent_path", "agent_role", "agent_nickname"))):
            raise ValueError("controller page identity mismatch")
        if path == base and (head["ordinal"] != 0 or meta.get("history_base") is not None):
            raise ValueError("unsupported controller history chain")
    stamp = datetime.fromisoformat(meta["timestamp"].replace("Z", "+00:00"))
    link = meta["history_base"]
    end, ordinal = link["end_byte_offset"], link["end_ordinal_exclusive"]
    if not (stamp.tzinfo and round(stamp.timestamp()*1000) == created and link["thread_id"] == source
            and type(ordinal) is int and ordinal > 0 and head["ordinal"] == ordinal
            and type(end) is int and 0 < end <= base.stat().st_size):
        raise ValueError("invalid controller history boundary")
    # Check the last complete record without parsing the discarded tail or the whole file.
    with base.open("rb") as stream:
        start = max(0, end - 1024*1024)
        stream.seek(start)
        tail = stream.read(end - start)
    _, separator, last = tail[:-1].rpartition(b"\n")
    if (not tail.endswith(b"\n") or (start and not separator)
            or json.loads(last)["ordinal"] != ordinal - 1):
        raise ValueError("controller history cut is not a record boundary")
    return end


def session_parts(source):
    if not uuid(source):
        raise ValueError("invalid session id")
    sessions = HOME / "sessions"
    path, = sessions.glob("*/*/*/rollout-*-" + source + ".jsonl")
    if (sessions.is_symlink() or path.resolve() != sessions.resolve() / path.relative_to(sessions)
            or path.stat().st_uid != os.getuid() or not path.is_file()):
        raise ValueError("unsafe session file")
    pages = list(sessions.glob("*/*/*/rollout-*-" + source + "_*.jsonl"))
    try:
        if not pages:
            # A missing indexed page must not silently resurrect the superseded tail.
            with path.open("rb") as stream:
                meta = json.loads(stream.readline())["payload"]
            if meta.get("history_mode") == "paginated" and meta.get("thread_source") == "user":
                with _history_index() as db:
                    rows = db.execute("SELECT rollout_path FROM threads WHERE id=?", (source,)).fetchall()
                if rows != [(str(path),)] or meta.get("history_base") is not None:
                    raise ValueError("missing indexed controller history")
            return [(path, None)]
        page, = pages
        return [(path, _page_boundary(source, path, page)), (page, None)]
    except (sqlite3.Error, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError("invalid paginated controller evidence") from exc


def session_file(source):
    return session_parts(source)[-1][0]


def browser_current(project, route):
    """A restriction in an earlier signed worker turn survives a reassignment."""
    try:
        if not BROWSER["current"](route, host_events):
            return False
        with read_ledger(project) as db:
            if db:
                rows = db.execute("SELECT route,turn FROM assignments WHERE task=? AND turn IS NOT NULL",
                                  (route["taskId"],))
                for stored, turn in rows:
                    prior = json.loads(stored)
                    if request_id(prior) != request_id(route) or prior == route:
                        continue
                    if (prior["source"] not in project["threads"] or prior["main"] != project["main"]
                            or prior["projectId"] != project["project_id"]
                            or prior.get("access", {}).get("browserProhibited")
                            or not BROWSER["clear_since"](prior["source"], turn, host_events)):
                        return False
        return True
    except ERRORS:
        return False


def verify_turn(route, turn):
    """Check the local worker's actual turn, including changes after compaction."""
    project = project_for(route["projectId"], worker=True)
    if project["main"] != route["main"] or route["source"] != os.environ["CODEX_THREAD_ID"]:
        raise ValueError("invalid execution scope")
    result = local_observation(project, route["source"], turn, route)
    observed = ACCESS["observe"](session_file, route["source"], turn)
    ref = route.get("access",{}).get("browserSource")
    consent = not ref or (ref.get("threadId") == route["main"] and ACCESS["specific_consent"](ref, host_events))
    spec = route.get("access", {})
    if "chromeFallback" in spec:
        current = browser_current(project, route)
        result["chromeFallbackAvailable"] = current
        if "local_browser" in spec["requiredTools"]:
            consent = consent and current
    if "local_browser" in spec.get("requiredTools", []) and not (ref or spec.get("chromeFallback")):
        consent = False
    if route.get("authorizationKind") == "standing":
        grant = runpy.run_path(str(Path(__file__).with_name("grant.py")))
        info = grant["status"](project["project_id"])
        consent = (consent and "dispatch" in info["operations"] and
                   (route["channel"] == "record" or route["userMessageId"] == info["source"]["userMessageId"]))
    return dict(result, permissions=observed, accessMatched=consent and ACCESS["fits_current_turn"](route, observed))


def local_observation(project, source, turn, request, *, protocol_parent=None):
    """Read only the requested turn's model metadata from a project-local session."""
    if not uuid(turn) or source == project["main"]:
        raise ValueError("invalid execution turn")
    path = session_file(source)
    actual = set()
    with path.open("rb") as f:
        header = json.loads(f.readline())
        if header["type"] != "session_meta" or header["payload"]["id"] != source:
            raise ValueError("wrong thread")
        if source not in project["threads"]:
            # New threads have not been enrolled yet. Never inspect an unrelated session.
            if Path(header["payload"]["cwd"]).resolve() != Path(project["root"]).resolve():
                raise ValueError("wrong project")
        turn_bytes = turn.encode()
        for line in f:
            if b'turn_context' not in line or turn_bytes not in line:
                continue
            row = json.loads(line)
            payload = row["payload"]
            if row["type"] == "turn_context" and payload.get("turn_id") == turn:
                actual.add((payload.get("model"), payload.get("effort")))
    if len(actual) != 1:
        return dict(status="unverified")
    model, effort = actual.pop()
    match = POLICY["compare"](request, model, effort)
    return SPEED["check_result"](match,path,source,turn,request.get("speed") == "standard",
                                 protocol_parent=protocol_parent)


def native(route, turn, expected_hash, *, history=False, parent_verified=False):
    """Only the executor's current typed host events can bridge a missing sender receipt."""
    source = route["source"]
    if not history and source != os.environ["CODEX_THREAD_ID"]:
        return False
    path = session_file(source)
    prefix = ("<codex_delegation>\n  <source_thread_id>" + route["main"]
              + "</source_thread_id>\n  <input>")
    required = instruction(route)
    suffix = "</input>\n</codex_delegation>"
    active = found = False
    with path.open("rb") as f:
        header = json.loads(f.readline())
        if header["type"] != "session_meta" or header["payload"]["id"] != source:
            return False
        start = path.stat().st_size - 32 * 1024 * 1024
        if not history and start > f.tell():
            f.seek(start)
            f.readline()
        for line in f:
            if not line.endswith(b"\n"):
                return False
            if not any(tag in line for tag in (b'task_started', b'task_complete', b'turn_aborted',
                                               b'codex_delegation')):
                continue
            row = json.loads(line)
            if row["type"] != "event_msg":
                continue
            event = row["payload"]
            if event["type"] == "task_started":
                if history and found:
                    return True
                attr = event.get("turn_attribution") or {}
                active = (event["turn_id"] == turn == attr.get("turn_id")
                          and attr.get("turn_trigger") == "app_tool_send_message"
                          and (parent_verified or attr.get("parent_turn_id") == route["mainTurn"]))
                found = False
            elif event["type"] in ("task_complete", "turn_aborted") and event.get("turn_id") == turn:
                if history:
                    return found
                active = False
            elif (active and event["type"] == "item_completed" and event.get("turn_id") == turn
                  and event.get("thread_id") == source):
                item = event["item"]
                if (item.get("type"), item.get("kind"), item.get("namespace"), item.get("name")) != (
                        "FunctionCallOutput", "delegation", "codex_app", "send_message_to_thread"):
                    continue
                xml = item["output"]
                if not xml.startswith(prefix) or not xml.endswith(suffix):
                    continue
                prompt = xml[len(prefix):-len(suffix)]
                first = prompt.partition("\n")[0]
                if (first.startswith("大衍路由 ") and json.loads(first.removeprefix("大衍路由 ")) == route
                        and prompt.endswith("\n" + required) and prompt.count("大衍路由 ") == 1
                        and (not expected_hash or expected_hash == sha(prompt))):
                    found = True
    return active and found


def host_events(thread, tag):
    for path, limit in session_parts(thread):
        yield from _events(path, limit, thread, tag)


def _events(path, limit, thread, tag, *, stamped=False):
    with path.open("rb") as stream:
        header = json.loads(stream.readline())
        if header["type"] != "session_meta" or header["payload"]["id"] != thread:
            raise ValueError("wrong session")
        tags = tag if isinstance(tag, tuple) else (tag,)
        pos = stream.tell()
        while limit is None or pos < limit:
            line = stream.readline(-1 if limit is None else limit - pos)
            if not line:
                if limit is not None:
                    raise ValueError("truncated controller history")
                break
            pos += len(line)
            if not any(marker in line for marker in tags) or not line.endswith(b"\n"):
                continue
            row = json.loads(line)
            if row["type"] == "event_msg":
                yield (row.get("timestamp"),row["payload"]) if stamped else row["payload"]


def turn_progress(worker,turn):
    """On-demand signed turn only. A start is not proof of continued activity."""
    unknown=dict(state="unknown",at=None)
    try:
        states=[]
        for path,limit in session_parts(worker):
            for stamp,ev in _events(path,limit,worker,turn.encode(),stamped=True):
                if ev.get("turn_id")!=turn or ev.get("type") not in ("task_started","task_complete","turn_aborted"):
                    continue
                if ev.get("thread_id",worker)!=worker:
                    return unknown
                at=None
                if stamp:
                    parsed=datetime.fromisoformat(stamp.replace("Z","+00:00"))
                    if parsed.tzinfo:
                        at=parsed.isoformat()
                states.append((ev["type"],at))
        phases={("task_started",):"started",("task_started","task_complete"):"ended",
                ("task_started","turn_aborted"):"interrupted"}
        phase=phases.get(tuple(k for k,_ in states))
        return dict(state=phase,at=states[-1][1]) if phase else unknown
    except ERRORS:
        return unknown


def sender_records(project, task, parent=None, source=None):
    """Use only typed successful calls from the registered controller's own log."""
    main = project["main"]
    for event in host_events(main, b'McpToolCall'):
        if (event.get("type") != "item_completed" or event.get("thread_id") != main
                or (parent and event.get("turn_id") != parent)):
            continue
        item = event["item"]
        if (item.get("type"), item.get("server"), item.get("tool"), item.get("status")) != (
                "McpToolCall", "codex_app", "send_message_to_thread", "completed"):
            continue
        try:
            args, result = item["arguments"], item["result"]
            if args.get("hostId") or result.get("isError") is not False:
                continue
            prompt = args["prompt"]
            route = parse_prompt(prompt)
            if (route["taskId"] != task or route["projectId"] != project["project_id"]
                    or route["main"] != main or route["mainTurn"] != event["turn_id"]
                    or route["source"] != args["threadId"] or route["source"] not in project["threads"]
                    or route["source"] == main or (source and route["source"] != source)
                    or not prompt.endswith("\n" + instruction(route))):
                continue
            receipt = json.loads(result["content"][0]["text"])
            if (receipt.get("error") or receipt["threadId"] != route["source"]
                    or not uuid(receipt["turnId"])):
                continue
            yield route, receipt["turnId"], args
        except (KeyError, ValueError, TypeError, AttributeError, IndexError):
            continue


def recover(project, task, parent=None, source=None):
    if not task or not re.fullmatch(r"[\w.-]+", task):
        return None
    matches = {}
    for route, turn, args in sender_records(project, task, parent, source):
        if native(route, turn, sha(args["prompt"]), history=True, parent_verified=True):
            matches[(canonical(route), turn)] = (route, turn, args)
    if len(matches) > 1:
        raise ValueError("ambiguous assignment: specify mainTurn and source")
    return next(iter(matches.values()), None)


def verify_legacy(route, data):
    project = validate(route)
    original = recover(project, route["taskId"], route["mainTurn"], route["source"])
    if not original or original[0] != route or original[1] != data["receipt"]["turnId"]:
        return dict(status="unverified", reason="缺少原生派单与执行轮对应证据")
    args = original[2]
    if args != data["call"]["arguments"]:
        return dict(status="unverified", reason="与原始工具参数不符")
    receipt, seen = data["receipt"], data["observation"]
    if (seen.get("source") != "turn" or seen.get("projectId") != route["projectId"]
            or receipt.get("threadId") != route["source"] or receipt.get("error")
            or any(receipt.get(k) != seen.get(k) for k in ("threadId", "turnId"))
            or not args.get("model") or not args.get("thinking")):
        return dict(status="unverified", reason="缺少真实请求或同轮观测")
    check = POLICY["compare"](args, seen.get("model"), seen.get("reasoningEffort"))
    if check["status"] != "matched":
        return check
    actual = local_observation(project, route["source"], original[1], args)
    return dict(actual, evidence="legacy_native")


def reported(db, task, event, token, correction):
    if event!="blocker" and not correction and db.execute("SELECT 1 FROM reports WHERE task=? AND event='summary'", (task,)).fetchone():
        return True
    return bool(db.execute("SELECT 1 FROM reports WHERE task=? AND event=? AND token=?",
                           (task, event, sha(token))).fetchone())


def proof(route, turn, event=None, token=None, correction=False):
    """Read-only even when the native delegation beats the sender receipt."""
    project = validate(route, worker=True)
    if not uuid(turn):
        raise ValueError("invalid turn")
    with read_ledger(project) as db:
        row = db.execute("SELECT turn,prompt_hash,recorded FROM assignments WHERE route=?",
                         (canonical(route),)).fetchone() if db else None
        if db and event and reported(db, request_id(route), event, token, correction):
            raise ValueError("already reported")
    if row and row[0]:
        if row[0] != turn:
            raise ValueError("conflicting receipt")
        if route["channel"] == "conditional" and not native(route, turn, row[1]):
            sent = recover(project, route["taskId"], route["mainTurn"], route["source"])
            if (not sent or sent[:2] != (route, turn) or sha(sent[2]["prompt"]) != row[1]
                    or not native(route, turn, row[1], parent_verified=True)):
                raise ValueError("conditional route requires current native evidence")
        return "receipt" if row[2] else "native"
    if not row and (route.get("requestId") or route.get("handoff") or route["channel"] != "explicit"):
        raise ValueError("missing preflight")
    if not native(route, turn, row and row[1]):
        raise ValueError("missing dispatch evidence")
    return "native"


def bind_evidence(db, route, turn, evidence):
    """The first authorized write is reservation, under the same lock as deduplication."""
    key = canonical(route)
    row = db.execute("SELECT turn FROM assignments WHERE route=?", (key,)).fetchone()
    if row and row[0] == turn:
        return
    if evidence != "native" or (row and row[0]):
        raise ValueError("conflicting receipt")
    if row:
        db.execute("UPDATE assignments SET turn=? WHERE route=?", (turn, key))
    elif not route.get("handoff") and not route.get("requestId") and route["channel"] == "explicit":
        db.execute("INSERT INTO assignments(task,parent,worker,route,turn) VALUES(?,?,?,?,?)",
                   (route["taskId"], route["mainTurn"], route["source"], key, turn))
    else:
        raise ValueError("missing preflight")


def worker_turn(route, prompt_hash):
    """An exact typed native event can precede the controller's write."""
    if not prompt_hash or not route.get("handoff"):
        return None
    try:
        matches = set()
        for ev in host_events(route["source"], route["handoff"].encode()):
            if ev.get("type") != "item_completed" or ev.get("thread_id") != route["source"]:
                continue
            item = ev.get("item", {})
            if item.get("kind") == "delegation" and route["handoff"] in item.get("output", ""):
                turn = ev.get("turn_id")
                if uuid(turn) and native(route, turn, prompt_hash, history=True):
                    matches.add(turn)
    except (OSError, ValueError):
        return None
    if len(matches) > 1:
        raise ValueError("conflicting native turns")
    return next(iter(matches), None)


def final_excerpt(route, turn, *, require_heading=False):
    """Locate a terminal event by exact turn even after the worker has been reused."""
    for item in host_events(route["source"], b'task_complete'):
        if item.get("type") == "task_complete" and item.get("turn_id") == turn:
            message = item.get("last_agent_message")
            if isinstance(message, str) and message.strip():
                if require_heading and not re.match(re.escape(route["taskId"]) + r"(?![\w-])", message.strip()):
                    return None
                ids = set(re.findall(r"(?<![\w-])T-\d{6}-[\w-]+", message))
                if ids and ids != {route["taskId"]}:
                    # An explicit leading result heading can be separated from later references.
                    if not re.match(re.escape(route["taskId"]) + r"(?![\w-])", message.strip()):
                        return None
                    message = re.split(r"(?<![\w-])T-\d{6}-[\w-]+", message.strip()[len(route["taskId"]):], 1)[0]
                    message = route["taskId"] + message
                return message.strip()[:480]
    return None


def delegation_matches(output, source, prompt):
    """Match the entire typed envelope. Do not unescape prompts or normalize Markdown."""
    if not isinstance(output,str):
        return False
    xml=re.fullmatch(r"<codex_delegation>\s*<source_thread_id>"+re.escape(source)
                     +r"</source_thread_id>\s*<input>(.*)</input>\s*</codex_delegation>",output,re.S)
    if not xml:
        return False
    body=xml[1]
    if body==prompt:
        return True
    # Only host XML escaping, exactly once. Never treat a marker or link as the message.
    escaped=html.escape(prompt,quote=True)
    return (body==html.escape(prompt,quote=False)
            or body.replace("&apos;","&#x27;").replace("&#39;","&#x27;")==escaped)


def return_evidence(project, route, turn):
    """Derive this assignment's transport evidence, never a permanent permission."""
    with read_ledger(project) as db:
        if not FLOW["has"](db,"notifications"):
            return []
        rows = db.execute("""SELECT event,state,receipt_key,target_turn FROM notifications
                WHERE route=? AND turn=? ORDER BY rowid DESC LIMIT 8""", (canonical(route), turn)).fetchall()
    results = []
    for event, state, key, dest in rows:
        item = dict(event=event,state=state,targetTurn=dest,submitted=False,received=False,
                    mainFinal=False,coordinated=state=="coordinated",reported=state=="reported")
        results.append(item)
        if not dest or state not in ("submitted","reported","coordinated") or not uuid(dest):
            continue
        try:
            source, main = route["source"], project["main"]
            matches = []
            for ev in host_events(source, key.encode()):
                call = ev.get("item", {})
                args = call.get("arguments") or {}
                result = call.get("result") or {}
                if (ev.get("type") != "item_completed" or ev.get("thread_id") != source
                        or ev.get("turn_id") != turn or call.get("type") != "McpToolCall"
                        or call.get("server") != "codex_app" or call.get("tool") != "send_message_to_thread"
                        or call.get("status") != "completed" or result.get("isError") is not False
                        or args.get("threadId") != main or args.get("hostId") not in (None,"local")
                        or call.get("environmentId") not in (None,"local")
                        or "[大衍回执 " + key + "]" not in args.get("prompt","")):
                    continue
                ack = json.loads(result["content"][0]["text"])
                if not ack.get("error") and ack.get("threadId") == main and ack.get("turnId") == dest:
                    matches.append(args["prompt"])
            if len(matches) != 1:
                continue
            item["submitted"] = True
            terminal=[]
            for ev in host_events(main, dest.encode()):
                if ev.get("turn_id") != dest:
                    continue
                msg = ev.get("item", {})
                if (ev.get("type") == "item_completed" and ev.get("thread_id") == main
                        and msg.get("type") == "FunctionCallOutput" and msg.get("kind") == "delegation"
                        and msg.get("namespace") == "codex_app" and msg.get("name") == "send_message_to_thread"
                        and delegation_matches(msg.get("output"),source,matches[0])):
                    item["received"] = True
                if ev.get("type") in ("task_complete","turn_aborted"):
                    answer=ev.get("last_agent_message")
                    terminal.append(item["received"] and ev["type"]=="task_complete"
                                    and isinstance(answer,str) and bool(answer.strip()))
            item["mainFinal"]=terminal==[True]
        except ERRORS:
            item["incomplete"] = True
    return results


def lookup(data):
    return FLOW["lookup"](globals(),data)


def browser_check(data):
    """Revalidate either an assigned worker or this worker's own live direct request."""
    actor, turn = os.environ["CODEX_THREAD_ID"], data["sourceTurn"]
    route = data.get("route")
    active = False
    if route:
        proof(route, turn)
        check = verify_turn(route, turn)
        active = (check.get("status") == "matched" and check["accessMatched"]
                  and check.get("chromeFallbackAvailable") is True)
    else:
        # A pasted delegation, active controller or unrelated history cannot authorize a direct request.
        project = project_for(data["projectId"], worker=True)
        text = BROWSER["original"](dict(threadId=actor, turnId=turn,
                                        userMessageId=data["userMessageId"]), host_events)
        active = (not BROWSER["DENY"].search(text)
                  and bool(BROWSER["reference"](project["project_id"], host_events)))
    running = False
    for ev in host_events(actor, (b"task_started", b"task_complete", b"turn_aborted")):
        if ev.get("type") == "task_started":
            running = ev["turn_id"] == turn
        elif ev.get("type") in ("task_complete", "turn_aborted") and ev["turn_id"] == turn:
            running = False
    return BROWSER["decide"](data, active and running and BROWSER["clear_since"](actor, turn, host_events))


def time_source(ref):
    return BROWSER["original"](ref, host_events)


def timing_action(data):
    """No tool calls. Only the responsible worker reconciles the scheduler, never the controller."""
    action, route, turn = data["action"], data["route"], data["sourceTurn"]
    worker = action == "scheduleCheck"
    project = validate(route, worker=worker)
    unknown = dict(TRIGGERS["UNCONFIRMED"], claimed=False)
    spec = route.get("timing")
    if (not spec or data.get("timePermissionVerified") is not True or data.get("revoked") is not False
            or data.get("hostAllowed") is not True or data.get("timeDenied") is not False):
        return unknown
    ref = dict(threadId=route["main"], turnId=spec["turnId"], userMessageId=spec["userMessageId"])
    if TRIGGERS["digest"](time_source(ref)) != spec["origin"]:
        return unknown
    if route.get("authorizationKind") == "standing":
        grant = runpy.run_path(str(Path(__file__).with_name("grant.py")))
        if "dispatch" not in grant["status"](route["projectId"])["operations"]:
            return unknown
    scope = request_id(route)
    if worker:
        evidence = proof(route, turn)
        check = verify_turn(route, turn)
        if (check["status"] != "matched" or not check["accessMatched"]
                or check["permissions"]["sandbox"] == "read-only"
                or check["permissions"]["sandbox"] != "danger-full-access" and not route["access"]["ledgerVerified"]):
            return unknown
    with (read_ledger(project) if action == "scheduleStatus" else ledger(project)) as db:
        if worker:
            bind_evidence(db, route, turn, evidence)
        if not db or not db.execute("SELECT 1 FROM assignments WHERE route=? AND turn=?",
                                    (canonical(route), turn)).fetchone():
            return unknown
        if worker:
            return TRIGGERS["check_schedule"](db, scope, spec, data)
        if action == "scheduleStatus":
            return TRIGGERS["status"](db,scope,spec)
        return TRIGGERS["claim"](db,scope,spec,data)


def handle(data):
    action = data["action"]
    if action == "speedPreference":
        return SPEED["change"](globals(),project_for(data["projectId"]),data)
    if action == "overview":
        return FLOW["overview"](globals(),data)
    if action == "lookup":
        return lookup(data)
    if action in ("scheduleCheck", "scheduleStatus", "claimTrigger"):
        try:
            return timing_action(data)
        except ERRORS:
            return dict(TRIGGERS["UNCONFIRMED"], claimed=False)
    if action == "browserCheck":
        try:
            return browser_check(data)
        except ERRORS:
            return dict(allowed=False, next="unverified")
    route = data["route"]
    if action == "verifyTurn":
        return verify_turn(route, data["sourceTurn"])
    if action == "proof":
        return dict(verified=True, evidence=proof(route, data["sourceTurn"]))
    if action=="visibleRef":
        project=validate(route)
        with read_ledger(project) as db:
            if db is None or not db.execute("SELECT 1 FROM assignments WHERE route=? AND turn=?",
                                           (canonical(route),data["sourceTurn"])).fetchone():
                raise ValueError("原单缺签收")
            token=sha("final" if data["event"]=="summary" else data["eventId"])
            return dict(visibleRef=FLOW["reference"](globals(),db,request_id(route),data["event"],token))
    with ledger(validate(route)) as db:
        key = canonical(route)
        row = db.execute("SELECT turn,prompt_hash FROM assignments WHERE route=?", (key,)).fetchone()
        if not row:
            raise ValueError("missing preflight")
        if action == "record":
            result = data.get("receipt") or {}
            turn = result.get("turnId")
            if not turn or data.get("isError") is not False:
                return dict(recorded=False, reason="missing_receipt", notice=NOTICE)
            if (not uuid(turn) or result.get("threadId") != route["source"]
                    or result.get("error") or (row[0] and row[0] != turn)):
                return dict(recorded=False, reason="receipt_mismatch", notice=NOTICE)
            if not row[0] and worker_turn(route, row[1]) not in (None, turn):
                return dict(recorded=False, reason="receipt_mismatch", notice=NOTICE)
            if db.execute("""SELECT 1 FROM attempts WHERE task=? AND parent=? AND worker=?
                            AND kind='business' AND (state='failed' OR prior=?)""",
                          (route["taskId"],route["mainTurn"],route["source"],turn)).fetchone():
                return dict(recorded=False, reason="receipt_mismatch", notice=NOTICE)
            db.execute("""UPDATE attempts SET state='received' WHERE task=? AND parent=? AND worker=?
                          AND kind='business' AND state IN ('planned','sending')""",
                       (route["taskId"],route["mainTurn"],route["source"]))
            db.execute("UPDATE assignments SET turn=?,recorded=1 WHERE route=?", (turn, key))
            observed = ACCESS["observe"](session_file, route["source"], turn)
            result = dict(recorded=True, action="release", wait=False, scheduleConfirmed=False,
                          sourceTurn=turn, taskId=route["taskId"], channel=route["channel"],
                          permissions=observed,stage="accepted",
                          **FLOW["entry"](globals(),route["taskId"],route["source"]))
            if observed["turn"] and not ACCESS["fits_current_turn"](route, observed):
                result["notice"] = "已签收，但执行轮权限不匹配。核实原单和影响，不提权、不重复投递。"
            return result
        if (action=="coordinated" and data["event"] in ("dependency","decision")
                and data.get("confirmed") is True and row[0] and row[0]==data["sourceTurn"]):
            changed=db.execute("""UPDATE notifications SET state='coordinated',brief=''
                WHERE route=? AND turn=? AND receipt_key=? AND event=? AND state!='reported'""",
                (key,row[0],data["key"],data["event"]))
            return dict(coordinated=bool(changed.rowcount))
        if action == "reported" and data["confirmed"] is True and row[0] == data["sourceTurn"] and row[0]:
            event = data["event"]
            scope = request_id(route)
            if data.get("key"):
                token, = db.execute("""SELECT token FROM notifications WHERE request=? AND event=?
                    AND receipt_key=? AND route=? AND turn=?""",
                    (scope,event,data["key"],key,row[0])).fetchone()
            else:
                token = sha("final" if event == "summary" else data["eventId"])
            return FLOW["confirm"](globals(),db,validate(route),data,token)
        raise ValueError("invalid action")


ERRORS = (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, sqlite3.Error)
if __name__ == "__main__":
    try:
        result = handle(json.load(sys.stdin))
    except (OSError, sqlite3.Error):
        result = dict(verified=False, recorded=False, reason="storage_error", notice="本机记录读写失败，按原单核查。")
    except ERRORS:
        result = dict(verified=False, recorded=False, reason="validation_error", notice=NOTICE)
    print(json.dumps(result, ensure_ascii=False))
