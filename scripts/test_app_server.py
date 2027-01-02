"""Offline protocol and routing tests. No Codex process, personal files or real sessions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import tempfile
import time
from unittest.mock import patch
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
main, parent, next_turn, msg, child, first = (str(UUID(int=i)) for i in range(10,16))
model = "gpt-6.3-astra"
levels = ["xhigh","max","ultra"]
native = "native-local"
title = "fixture ｜ protocol"


def write_events(path, *rows):
    with path.open("a") as f:
        for row in rows:
            print(json.dumps(row),file=f)


def start_event(turn, origin=None):
    return dict(type="event_msg",payload=dict(type="task_started",turn_id=turn,
                turn_attribution=dict(turn_id=turn,parent_turn_id=origin,root_turn_id=turn)))


def context(turn):
    return dict(type="turn_context",payload=dict(turn_id=turn,model=model,effort="max",
                approval_policy="never",sandbox_policy=dict(type="danger-full-access")))


def denied(fn):
    try:
        fn()
    except (ValueError, OSError):
        return
    raise AssertionError("unexpected authorization")


def database(root):
    db = sqlite3.connect(home/"state_5.sqlite")
    db.executescript("""
      CREATE TABLE projects(id TEXT PRIMARY KEY);
      CREATE TABLE project_roots(project_id TEXT,path TEXT);
      CREATE TABLE threads(id TEXT PRIMARY KEY,project_id TEXT,cwd TEXT,archived INTEGER,
        thread_source TEXT,attached_thread_parent_id TEXT,created_at_ms INTEGER,
        creator_user_id TEXT,creator_account_id TEXT,source TEXT);
    """)
    db.execute("INSERT INTO projects VALUES(?)",(native,))
    db.execute("INSERT INTO project_roots VALUES(?,?)",(native,root))
    db.execute("INSERT INTO threads VALUES(?,?,?,0,'user',NULL,1,'u','a','vscode')",(main,native,root))
    db.commit()
    return db


class Fixture:
    def __init__(self, fault=None):
        self.operations = []
        self.fault = fault
        self.tid = {"aborted":str(UUID(int=17)), "fastTier":str(UUID(int=19)), "missingTier":str(UUID(int=20))}.get(fault, child)
        self.thread = dict(projectId=native,id=self.tid,source="appServer",threadSource=None,cwd=root,
                           turns=[],ephemeral=False,createdAt=int(time.time()))

    def send(self, message):
        assert message["method"]=="initialized"

    def request(self, method, **params):
        self.operations.append(method)
        assert not set(params).intersection({"sandbox","permissions","sandboxPolicy","approvalPolicy",
                                              "developerInstructions","baseInstructions","config","threadSource"})
        if method=="initialize":
            assert params["capabilities"]["experimentalApi"]
            return dict(codexHome=str(home))
        if method=="thread/read":
            if params["threadId"]==main:
                return dict(thread=dict(id=main,cwd=root,threadSource="user",projectId=native))
            assert params["threadId"]==child
            return dict(thread=self.thread)
        if method=="project/read":
            return dict(project=dict(id=native,roots=[dict(path=root)]))
        if method=="thread/list":
            assert params["currentAccountOnly"] and params["includedThreadIds"]==[main]
            return dict(data=[] if self.fault=="account" else [dict(id=main)])
        if method=="config/read":
            return dict(config=dict(sandbox_mode="read-only" if self.fault=="limited" else "danger-full-access",
                                    approval_policy="never"))
        if method=="model/list":
            return dict(data=[dict(model=model,supportedReasoningEfforts=[dict(reasoningEffort=v) for v in levels])])
        if method=="thread/start":
            assert params==dict(projectId=native,cwd=root,ephemeral=False,model=model,allowProviderModelFallback=False,
                                **({"serviceTier":"default"} if standard else {}))
            if self.fault=="lost":
                raise TimeoutError("missing response")
            return dict(model=model,thread=self.thread,cwd=root,sandbox=dict(type="dangerFullAccess"),
                        approvalPolicy="never",serviceTier={"missingTier":None,"fastTier":"priority"}.get(self.fault,"default"))
        if method=="turn/start":
            assert (params.get("serviceTier")=="default" if standard else "serviceTier" not in params)
            assert params["threadId"]==self.tid and params["parentTurnId"]==next_turn
            assert params["model"]==model and params["effort"]==effort
            self.text, = params["input"]
            assert self.text["text"].startswith(h["POLICY"]["CREATE_PROMPT"])
            return dict(turn=dict(id=first if not self.fault else str(UUID(int=18))))
        if method=="thread/name/set":
            assert params==dict(threadId=child,name=title)
            self.thread["name"]=title
            return {}
        raise AssertionError(method)

    def finish(self, tid, turn):
        if self.fault=="aborted":
            raise ValueError("missing completion")
        assert (tid,turn)==(child,first)
        db.execute("INSERT INTO threads VALUES(?,?,?,0,NULL,NULL,?,'u','a','appServer')",
                   (child,native,root,time.time_ns()//1_000_000))
        db.commit()
        if migrated:
            start = start_event(first,next_turn)
            start["payload"]["root_turn_id"] = first
            ctx = context(first)
            ctx["payload"].update(root_turn_id=first,cwd=root,effort=effort)
            applied = dict(thread_id=child,type="thread_settings_applied",thread_settings=dict(
                model=model,cwd=root,reasoning_effort=effort,runtime_workspace_roots=[root],
                model_provider_id="fixture",service_tier="default"))
            rows = [dict(type="session_meta",payload=dict(id=child,session_id=child,cwd=root,
                         history_mode="paginated",model_provider="fixture")),start,ctx,
                    dict(type="event_msg",payload=applied),
                    dict(type="event_msg",payload=dict(type="user_message",message=self.text["text"])),
                    dict(type="event_msg",payload=dict(type="task_complete",turn_id=first,
                                                      root_turn_id=first,last_agent_message="READY"))]
            write_events(log(child),*(dict(row,ordinal=i,timestamp="2026-01-02T01:00:00Z")
                                      for i,row in enumerate(rows)))
            return
        write_events(log(child),dict(type="session_meta",payload=dict(id=child,cwd=root)),
                     *([dict(type="event_msg",payload=dict(type="thread_settings_applied",thread_id=child,
                             thread_settings=dict(service_tier="default")))] if standard else []),
                     start_event(first,next_turn),context(first),
                     dict(type="event_msg",payload=dict(type="user_message",message=self.text["text"])),
                     dict(type="event_msg",payload=dict(type="task_complete",turn_id=first,last_agent_message="READY")))


@contextmanager
def isolated():
    here = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        with patch.dict(os.environ,HOME=str(folder),CODEX_THREAD_ID=main,CODEX_HOME=str(folder/".codex"),
                        CODEX_SQLITE_HOME=str(folder/".codex")):
            os.chdir(folder)
            try:
                yield str(folder)
            finally:
                os.chdir(here)


for standard,migrated,sparse,summary in (
        (False,False,False,False),(True,False,False,False),(True,True,False,True),
        (True,True,True,True),(True,True,True,False)):

  with isolated() as root:
    effort="max"
    home = Path(root)/".codex"
    subprocess.run(["python3",str(ROOT/"scripts/sync_codex.py"),"--apply",root],check=True,stdout=subprocess.DEVNULL)
    folder = home/"skills/codex-dayan"
    rules = folder.parent/"dsh-main-control/SKILL.md"
    rules.parent.mkdir()
    rules.write_bytes((ROOT/"dsh/SKILL.md").read_bytes())
    db = database(root)
    project = dict(project="fixture",project_id="p",root=root,main=main,threads={main:"main"})
    (folder/"projects.json").write_text(json.dumps([project]))
    (home/"models_cache.json").write_text(json.dumps(dict(models=[dict(slug=model,visibility="list",
              input_modalities=["text"],supported_reasoning_levels=[dict(effort=l) for l in levels])])))
    grant = dict(version=1,uid=os.getuid(),scope="registered-project-local",operations=["create","dispatch","return"],
                 revocations=[],source=dict(type="userMessage",threadId=main,turnId=parent,userMessageId=msg,text="fixture"))
    policy = home/"dayan-grant.json"
    policy.write_text(json.dumps(grant))
    policy.chmod(0o600)
    sessions = home/"sessions/2026/01/01"
    sessions.mkdir(parents=True)
    log = lambda tid: sessions/("rollout-test-"+tid+".jsonl")
    write_events(log(main),dict(type="session_meta",payload=dict(id=main,cwd=root)),start_event(parent))
    d = runpy.run_path(str(folder/"dispatch.py"))
    runpy.run_path(str(Path(__file__).resolve().with_name("test_legacy_orders.py")))["historical"](d)
    a = runpy.run_path(str(folder/"app_server.py"))
    h = d["HANDOFF"]
    guard = runpy.run_path(str(folder/"guard.py"))
    profile = dict(complexity=2,risk=0,uncertainty=0,expertise=0,failureCost=0,failures=0,mixed=False,modalities=["text"])
    base = dict(projectId="p",mainTurn=parent,userMessageId=msg,authorizationKind="standing",taskId="one",
                goal="fixture",scope="fixture",evidence="fixture",taskProfile=profile,lines=[],canRecord=True,
                dispatchAllowed=True,dispatchHostAllowed=True,revoked=False,explicitPermission=True,
                noNotify=False,otherChannel=False,sourceVerified=True,access=dict(mode="read",requiredTools=[],requireReturn=True))
    desktop = dict(localProjectIds=[native],title=title,createAllowed=True,creationConditionsMet=True,hostAllowed=True,
                   supportsSelection=True,localMain=dict(id=main,cwd=root,projectId=None,kind="codex",hostId="local"))
    if standard:
        desktop.update(supportsSpeed=True)
        write_events(log(main),dict(type="event_msg",payload=dict(type="item_completed",turn_id=parent,
                     thread_id=main,item=dict(type="UserMessage",id=msg,
                     content=[dict(type="text",text="派发任务统一用标准速度")]))))
        assert h["handle"](dict(action="speedPreference",projectId="p",turnId=parent,userMessageId=msg,
                       kind="userMessage",verified=True,mode="standard"))["changed"]
    original = d["preflight"](dict(base,create=desktop))["call"]
    assert (original["arguments"].get("speed")=="standard" if standard else "speed" not in original["arguments"])
    failure = dict(call=original,projectId="p",checkFailure=True)
    detail = f"Unknown projectId: {native}. Call list_projects to find available projects."
    item = dict(type="McpToolCall",server="codex_app",environmentId="local",pluginId="codex-app-tools@openai-bundled",
                tool="create_thread",arguments=original["arguments"],status="failed",
                result=dict(isError=True,content=[dict(type="text",text=detail)]))

    def rejected(row):
        return dict(type="event_msg",payload=dict(type="item_completed",thread_id=main,turn_id=parent,item=row))

    before = log(main).read_text()
    for bad in (dict(item,environmentId="remote"),dict(item,status="completed"),dict(item,arguments={}),
                dict(item,result=dict(item["result"],isError=False)),dict(item,result=dict(item["result"],threadId=child)),
                dict(item,result=dict(isError=True,content=[dict(type="text",text="timeout")])),
                dict(item,result=dict(isError=True,content=[dict(type="text",text=detail+" extra")])),
                dict(item,result=dict(isError=True,content=[dict(type="text",text=detail.replace(native,"other"))]))):
        log(main).write_text(before)
        write_events(log(main),rejected(bad))
        assert d["verify"](failure)["status"]=="unverified"
    log(main).write_text(before)
    write_events(log(main),rejected(item),rejected(item))
    assert d["verify"](failure)["status"]=="unverified"
    log(main).write_text(before)
    write_events(log(main),rejected(item),start_event(next_turn),context(next_turn))
    db.execute("INSERT INTO threads VALUES(?,?,?,0,'user',NULL,?,'u','a','vscode')",
               (child,native,root,time.time_ns()//1_000_000))
    db.commit()
    assert d["verify"](failure)["status"]=="unverified"
    db.execute("DELETE FROM threads WHERE id=?",(child,))
    db.commit()
    proof = d["verify"](failure)
    assert proof["status"]=="not_delivered" and proof["recovery"]=="check_local_protocol",proof
    assert not d["preflight"](dict(base,mainTurn=next_turn,create=desktop))["ready"]
    local = dict(desktop,transport="app-server",protocolAllowed=True,userRequestVerified=True,localProjectIds=[])
    order = dict(base,mainTurn=next_turn,taskProfile=dict(profile,failures=1),create=dict(local,replaces=proof["replaces"]))

    def plan(**kw):
        try:
            return d["preflight"](dict(order,**kw))
        except (ValueError,sqlite3.Error):
            return {}

    for change in (dict(create=local),dict(create=dict(local,replaces="wrong")),dict(taskProfile=profile),
                   dict(create=dict(local,protocolAllowed=False)),dict(create=dict(local,localProjectIds=[native])),
                   dict(create=dict(local,userRequestVerified=False)),dict(noNotify=True),dict(sourceVerified=False)):
        assert "call" not in plan(**change)
    with ThreadPoolExecutor(max_workers=2) as pool:
        packets=list(pool.map(lambda _: plan(),range(2)))
    packet, = [r for r in packets if "call" in r]
    assert packet["call"]["tool"]=="app_server_start" and packet["selection"]["thinking"]=="max"
    assert "call" not in plan(mainTurn=first)
    request = dict(projectId="p",call=packet["call"],hostAllowed=True,creationConditionsMet=True,sourceVerified=True)
    command = "python3 ~/.codex/skills/codex-dayan/dispatch.py --start-local <<'JSON'\n"+json.dumps(request)+"\nJSON"
    assert guard["coordination"](command) and not guard["coordination"](command+"\nls")
    assert not guard["coordination"]("codex app-server --stdio")
    denied(lambda:a["start"](h,dict(request,hostAllowed=False)))
    denied(lambda:a["start"](h,dict(request,sandbox="unsafe")))
    with patch.dict(os.environ,CODEX_THREAD_ID=child):
        denied(lambda:a["start"](h,request))
    policy.write_text(json.dumps(dict(grant,revocations=[dict(projectId="p",operations=["return"])])))
    denied(lambda:a["start"](h,request))
    policy.write_text(json.dumps(grant))

    @contextmanager
    def offline(path):
        assert str(path)==root
        yield fake

    a["start"].__globals__["connection"]=offline
    for failure_mode in ("limited","account"):
        fake=Fixture(failure_mode)
        denied(lambda:a["start"](h,request))
        assert "thread/start" not in fake.operations
    # Exercise an independent fresh request with a lost response. No second RPC is allowed.
    for fault in (("lost","aborted","fastTier","missingTier") if standard else ("lost","aborted")):
        fresh=plan(taskId=fault,create=local)["call"]
        req=dict(request,call=fresh)
        fake=Fixture(fault)
        denied(lambda:a["start"](h,req))
        denied(lambda:a["start"](h,req))
        if fault in ("fastTier","missingTier"):
            assert "turn/start" not in fake.operations
        assert fake.operations.count("thread/start")==1 and "call" not in plan(taskId=fault,create=local,mainTurn=first)

    if sparse:
        # No activity/probes on the unrelated imported directory. Only the new
        # commissioned child may pass enrollment, speed, dispatch and receipt.
        project["threads"].update({str(UUID(int=500+i)):"import" for i in range(137)})
        (folder/"projects.json").write_text(json.dumps([project]))
        grant_id=str(UUID(int=70))
        grant["source"].update(userMessageId=grant_id,turnId=next_turn)
        policy.write_text(json.dumps(grant))
        write_events(log(main),dict(type="event_msg",payload=dict(type="item_completed",turn_id=next_turn,
                     thread_id=main,item=dict(type="UserMessage",id=grant_id,
                     content=[dict(type="text",text="fixture")]))))
        effort="xhigh"
        business=str(UUID(int=680))
        write_events(log(main),dict(type="event_msg",payload=dict(type="item_completed",turn_id=next_turn,
                     thread_id=main,item=dict(type="UserMessage",id=business,
                     content=[dict(type="text",text="请独立校验这份设计稿"+("，完成后由主控汇报" if summary else ""))]))))
        order=dict(base,taskId="proof",userMessageId=grant_id,mainTurn=next_turn,create=local,
                   objective=dict(turnId=next_turn,userMessageId=business,tasks=["proof"]),
                   work=dict(object="catalog",version="second",duty="独立配色审查",independent=True,writes=[],
                             why="作者不能验自己的作品",note="核对色卡和输出色差"))
        if summary:
            order["reportFor"]=business
        assert "call" not in plan(create=dict(local,protocolAllowed=False))
        packet=plan()
        assert packet.get("initializationOnly") and packet["staffing"]["registered"]==137,packet
        request=dict(request,call=packet["call"])
        assert "call" not in plan()
    elif migrated:
        # Two preflights, one commission. No legacy permission records, no supplied
        # explicitPermission flag, and no target visible in the desktop catalog.
        effort="high"
        levels=["high","xhigh","max","ultra"]
        catalog=json.loads((home/"models_cache.json").read_text())
        catalog["models"][0]["supported_reasoning_levels"].append(dict(effort=effort))
        (home/"models_cache.json").write_text(json.dumps(catalog))
        grant_id = str(UUID(int=70))
        grant["source"].update(userMessageId=grant_id)
        policy.write_text(json.dumps(grant))
        order=dict(base,taskId="review",userMessageId=grant_id,mainTurn=next_turn,
                   taskProfile=dict(profile,complexity=1,expertise=1,uncertainty=1),create=local)
        del order["explicitPermission"]
        old=[]
        for n in range(4):
            tid, last = str(UUID(int=80+n)),str(UUID(int=90+n))
            project["threads"][tid]="import"
            db.execute("INSERT INTO threads VALUES(?,?,?,0,'user',NULL,1,'u','a','vscode')",(tid,native,root))
            write_events(log(tid),dict(type="session_meta",payload=dict(id=tid,cwd=root)),start_event(last),
                         dict(type="event_msg",payload=dict(type="task_complete",turn_id=last)))
            old.append(dict(threadId=tid,kind="persistent",cwd=root,hostId="local",wakeAllowed=True,
                         status=dict(type="notLoaded"),lastTurn=dict(id=last,status="completed"),
                         canExecute=True,canSend=None,hostAllowed=None,supportsSelection=True,supportsSpeed=True))
        db.commit()
        (folder/"projects.json").write_text(json.dumps([project]))
        assert "call" not in plan(lines=old)
        write_events(log(main),dict(type="event_msg",payload=dict(type="item_completed",turn_id=parent,
                     thread_id=main,item=dict(type="UserMessage",id=grant_id,
                     content=[dict(type="text",text="fixture")]))))
        assert "call" not in plan()
        for flags in (dict(explicitPermission=False),dict(noNotify=True),dict(otherChannel=True),
                      dict(sourceVerified=False),dict(revoked=True),dict(canRecord=False),
                      dict(userMessageId=msg),dict(projectId="other"),
                      dict(create=dict(local,protocolAllowed=False)),dict(create=dict(local,hostAllowed=False))):
            assert "call" not in plan(lines=old,**flags)
        for status in (dict(type="active"),dict(type="active",activeFlags=["waitingOnApproval"])):
            assert "call" not in plan(lines=[dict(old[0],status=status)]+old[1:])
        for bad in (dict(activeTaskId="review"),dict(denied=True),dict(threadId=main)):
            assert "call" not in plan(lines=[dict(old[0],**bad)]+old[1:])
        assert "call" not in plan(lines=old[:-1])
        for phrase in ("请回复‘直接查’。","请回复你直接做","请回复允许本单直接做并测试"):
            assert "call" not in plan(lines=old,goal=phrase)
        assert "call" not in plan(lines=old,scope="本轮禁止回传")
        checked = plan(create={},lines=old)
        assert checked["recovery"]["counts"]=={"execution_unverified":4}
        assert not any(k in checked for k in ("speedCall","call","route"))
        assert checked["recovery"]["action"]=="check_creation",checked
        assert "call" not in plan(taskId="different") and "call" not in plan(mainTurn=first)
        assert "call" not in plan(scope="another")
        assert "call" not in plan(lines=[dict(old[0],activeTaskId="review")]+old[1:])
        assert "call" not in plan()
        plan(create={},lines=old)
        with h["ledger"](project) as conn:
            conn.execute("UPDATE candidate_reviews SET issued=0")
        assert "call" not in plan()
        plan(create={},lines=old)
        packet=plan()
        assert packet["initializationOnly"] and packet["call"]["tool"]=="app_server_start",packet
        assert packet["call"]["arguments"]["target"]["projectId"]==native
        assert packet["call"]["arguments"]["speed"]=="standard" and packet["selection"]["thinking"]==effort
        request=dict(request,call=packet["call"])
        assert "call" not in plan()
        path=log(old[0]["threadId"])
        original=path.read_bytes()
        write_events(path,start_event(str(UUID(int=111))))
        fake=Fixture()
        denied(lambda:a["start"](h,request))
        assert "thread/start" not in fake.operations
        path.write_bytes(original)
    fake=Fixture()
    original_run=runpy.run_path
    def module(path,*args,**kw):
        if Path(path)==folder/"app_server.py":
            return a
        return original_run(path,*args,**kw)
    with patch.object(runpy,"run_path",module):
        launch=d["start_local"](request)
        assert launch["status"]=="matched" and launch["transport"]=="app-server",launch
        if standard:
            assert launch["actualSpeed"]=="standard"
        receipt=launch["receipt"]
    denied(lambda:a["start"](h,request))
    assert fake.operations.count("thread/start")==fake.operations.count("turn/start")==1
    check=dict(projectId="p",call=packet["call"],receipt=receipt)
    denied(lambda:d["verify"](dict(check,receipt=dict(receipt,turnId=parent))))
    verified=d["verify"](check)
    assert verified["status"]=="matched",verified
    assert d["verify"](dict(projectId="p",call=packet["call"]))["initialization"]==verified["initialization"]
    assert h["created_here"](project,child)
    assert guard["allowed"](dict(tool_name="mcp__codex_app__read_thread",
                  tool_input=dict(threadId=child,includeTurns=False)),project)
    assert not guard["allowed"](dict(tool_name="mcp__codex_app__read_thread",
                  tool_input=dict(threadId=child)),project)
    enroll=dict(projectId="p",threadId=child,turnId=first,title=title,kind="persistent",authorizationKind="standing",
                userMessageId=order["userMessageId"],hostVerified=True,creationAllowed=True,sourceVerified=True,initialization=verified["initialization"])
    assert "call" not in plan()
    subprocess.run(["python3",str(folder/"role.py"),"--enroll"],input=json.dumps(enroll),text=True,check=True,stdout=subprocess.DEVNULL)
    with patch.dict(os.environ,CODEX_THREAD_ID=child):
        info=subprocess.check_output(["python3",str(folder/"role.py"),"--native-project"])
        assert json.loads(info)["nativeProject"]["projectId"]==native
    target=dict(threadId=child,kind="persistent",supportsSelection=True,status=dict(type="idle"),
                canExecute=True,canSend=None,hostAllowed=None)
    assert "call" not in plan()
    if sparse:
        target.update(hostId="local",supportsSpeed=True)
        assert not plan(create={},lines=[target],mainTurn=first).get("speedOnly")
        assert not plan(create={},lines=[target],goal="different").get("speedOnly")
        assert not plan(create={},lines=[target],work=dict(order["work"],version="third")).get("speedOnly")
        assert not plan(create={},lines=[target],work=None).get("speedOnly")
        missing={k:v for k,v in order.items() if k!="work"}
        denied(lambda:d["preflight"](dict(missing,create={},lines=[target])))
        target.pop("supportsSpeed")
    if standard:
        assert "call" not in plan(create={},lines=[target])
        target.update(hostId="local",supportsSpeed=True)
        probe=plan(create={},lines=[target])
        args=probe["speedCall"]["arguments"]
        write_events(log(main),dict(type="event_msg",payload=dict(type="item_completed",thread_id=main,
                     turn_id=next_turn,item=dict(tool="set_thread_speed",type="McpToolCall",id="set",
                     server="codex_app",environmentId="local",arguments=args,status="completed",
                     result=dict(isError=False,content=[dict(type="text",text=json.dumps(dict(args,serviceTier=None)))])))))
        ready=plan(create={},lines=[target],speedTicket=probe["speedTicket"])
    else:
        ready=plan(create={},lines=[target])
    assert ready["ready"] and ready["route"]["source"]==child and ready["route"]["channel"]=="conditional",ready
    if migrated:
        assert guard["allowed"](dict(tool_name="mcp__codex_app__send_message_to_thread",turn_id=next_turn,
                                     tool_input=ready["call"]["arguments"]),json.loads((folder/"projects.json").read_text())[0])
    assert h["handle"](dict(action="record",route=ready["route"],isError=False,
                            receipt=dict(threadId=child,turnId=msg)))["recorded"]
    assert "call" not in plan(create={},lines=[target],mainTurn=first)
    assert "call" not in plan(mainTurn=first)
    if migrated:
        write_events(log(main),dict(type="event_msg",payload=dict(type="task_complete",turn_id=next_turn,
                                                                 last_agent_message="fixture assigned")))
        route=ready["route"]
        start=start_event(msg,next_turn)
        start["payload"]["turn_attribution"]["turn_trigger"]="app_tool_send_message"
        xml=f"<codex_delegation>\n  <source_thread_id>{main}</source_thread_id>\n  <input>{ready['prompt']}</input>\n</codex_delegation>"
        actual=context(msg)
        actual["payload"]["effort"]=effort
        write_events(log(child),dict(type="event_msg",payload=dict(type="thread_settings_applied",
                     thread_id=child,thread_settings=dict(service_tier="default"))),start,actual,
                     dict(type="event_msg",payload=dict(type="item_completed",thread_id=child,turn_id=msg,
                          item=dict(type="FunctionCallOutput",kind="delegation",namespace="codex_app",
                                    name="send_message_to_thread",output=xml))))
        with patch.dict(os.environ,CODEX_THREAD_ID=child):
            receipt_api=runpy.run_path(str(folder/"receipt.py"))
            data=dict(route,route=route,sourceTurn=msg,latestMainTurn=next_turn,event="summary",trigger="summary",
                      sourceKind="dispatch",sourceVerified=True,mainStatus="idle",turnStatus="completed",
                      explicitPermission=True,matched=True,canSend=True,hostAllowed=True,soleChannel=True,
                      goalMet=True,allVerified=True,needsUser=False,owner=child,finalAnswer=True,revoked=False,
                      alreadyReported=False,noNotify=False,brief="fixture verified")
            assert h["proof"](route,msg)=="receipt"
            assert h["verify_turn"](route,msg)["actualSpeed"]=="standard"
            if summary:
                if sparse:
                    assert route["resultMode"]=="delivery"
                assert receipt_api["reserve"](dict(data,brief="请回复允许本单直接做并测试"))["reason"]=="internal_dispatch"
                event=receipt_api["reserve"](data)
                assert event["reserved"] and not receipt_api["reserve"](data)
                ack=dict(threadId=main,turnId=str(UUID(int=109)))
                assert receipt_api["submitted"](dict(data,key=event["key"],receipt=ack,isError=False))["submitted"]
            else:
                assert route["resultMode"]=="session"
                assert receipt_api["reserve"](data)["reason"]=="session_only"
                packet=dict(data,action="finish",trigger="status",event="status")
                event=receipt_api["finish"](packet)
                assert event["finished"] and event["reserved"] and not event["reported"]
                assert event["brief"]==f"[proof](codex://threads/{child}) 已交付"
                assert receipt_api["finish"](packet)["duplicate"]
                ack=dict(threadId=main,turnId=str(UUID(int=109)))
                assert receipt_api["submitted"](dict(packet,key=event["key"],receipt=ack,isError=False))["submitted"]
        if sparse:
            tasks=h["handle"](dict(action="overview",projectId="p",includeClosed=True,taskId="proof"))
            item=tasks["objectives"][0]["tasks"][0]
            assert item["threadId"]==child and item["sourceTurn"]==msg
            assert item["stage"]==("verified_pending" if summary else "delivered_here")
            if not summary:
                assert item["statusNotice"]=="submitted"
        print("PASS:",len(project["threads"])-1,"imports, local creation, first context, enrollment, guarded send",
              "and one synthetic receipt" if summary else "and one synthetic status without result text")
    db.close()

    def stream(*messages):
        class Pipe:
            stdin=StringIO()
            stdout=StringIO("".join(json.dumps(e)+"\n" for e in messages))
        return a["Client"](Pipe())

    done=dict(method="turn/completed",params=dict(threadId=child,turn=dict(id=first,status="completed")))
    incoming=stream(done,dict(id=1,result={}))
    incoming.request("fixture")
    incoming.finish(child,first)
    denied(lambda:stream(done).finish(child,parent))
    denied(lambda:stream().finish(child,first))
    approval=stream(dict(id=1,method="item/commandExecution/requestApproval"))
    denied(approval.receive)
    assert not approval.process.stdin.getvalue()
print("PASS: isolated desktop rejection, protocol exchange, live grant, event checks, one creation and registration")
