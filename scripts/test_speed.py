"""Offline standard-speed routing. Never touches user sessions or starts a host."""
import json
import os
from pathlib import Path
import runpy
import tempfile
from unittest.mock import patch
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "codex-dayan"
MAIN, LINE, ALT, PARENT, ASK, OLD, NEW, NEXT, RESET = [str(UUID(int=i)) for i in range(1,10)]
MODEL = "gpt-6.3-astra"


def append(tid, **ev):
    with logfile(tid).open("a") as f:
        print(json.dumps(dict(type="event_msg",payload=ev)),file=f)


def pref(turn, mid, text, mode):
    append(MAIN,type="task_started",turn_id=turn)
    append(MAIN,type="item_completed",thread_id=MAIN,turn_id=turn,item=dict(
        id=mid,type="UserMessage",content=[dict(type="text",text=text)]))
    return h["handle"](dict(action="speedPreference",mode=mode,turnId=turn,projectId="p",
                             kind="userMessage",verified=True,userMessageId=mid))


def turn(tid, key, tier, *, done=True, effort="medium"):
    if tier != "absent":
        append(tid,type="thread_settings_applied",thread_id=tid,thread_settings=dict(service_tier=tier))
    append(tid,type="task_started",turn_id=key)
    with logfile(tid).open("a") as f:
        print(json.dumps(dict(type="turn_context",payload=dict(turn_id=key,model=MODEL,effort=effort,
              approval_policy="never",sandbox_policy=dict(type="danger-full-access")))),file=f)
    if done:
        append(tid,type="task_complete",turn_id=key)


def plan(task, **changes):
    try:
        return d["preflight"](dict(base,taskId=task,**changes))
    except ValueError:
        return {}


def allowed(tool, args, parent=PARENT):
    return not guard(dict(session_id=MAIN,tool_name="mcp__codex_app__"+tool,
                  hook_event_name="PreToolUse",turn_id=parent,tool_input=args))


def evidence(packet, *, bad=False, parent=PARENT, **diff):
    args = packet["speedCall"]["arguments"]
    payload = dict(args,serviceTier=None)
    payload.update(diff)
    append(MAIN,type="item_completed",thread_id=MAIN,turn_id=parent,item=dict(
        id=str(uuid4()),type="McpToolCall",server="codex_app",environmentId="local",
        tool="set_thread_speed",arguments=args,status="completed",
        result=dict(isError=bad,content=[dict(type="text",text=json.dumps(payload))])))


def ready(task, **kw):
    first = plan(task,**kw)
    assert first["speedOnly"] and not first["ready"] and "call" not in first
    req = first["speedCall"]
    assert allowed(req["tool"],req["arguments"])
    assert not allowed(req["tool"],req["arguments"])
    evidence(first)
    return plan(task,speedTicket=first["speedTicket"],**kw)


with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp, CODEX_HOME=str(Path(tmp)/".codex"),
                                                       CODEX_THREAD_ID=MAIN):
    root = str(Path(tmp).resolve())
    os.chdir(root)
    home = Path(tmp)/".codex"
    folder = home/"skills/codex-dayan"
    folder.mkdir(parents=True)
    for src in ADAPTER.glob("*.py"):
        (folder/src.name).write_bytes(src.read_bytes())
    project = dict(root=root,main=MAIN,project_id="p",threads={MAIN:"main",LINE:"a",ALT:"b"})
    (folder/"projects.json").write_text(json.dumps([project]))
    (home/"models_cache.json").write_text(json.dumps(dict(models=[dict(slug=MODEL, visibility="list",
            input_modalities=["text"],supported_reasoning_levels=[dict(effort=v) for v in ("medium","high","xhigh")])])))
    sessions = home/"sessions/2000/01/01"
    sessions.mkdir(parents=True)
    def logfile(tid):
        return sessions/("rollout-test-"+tid+".jsonl")
    for tid in project["threads"]:
        logfile(tid).write_text(json.dumps(dict(type="session_meta",payload=dict(id=tid,cwd=root)))+"\n")
    turn(LINE, OLD, "priority")
    turn(ALT, OLD, "default")
    d = runpy.run_path(str(folder/"dispatch.py"))
    runpy.run_path(str(Path(__file__).resolve().with_name("test_legacy_orders.py")))["historical"](d)
    h = d["HANDOFF"]
    guard = runpy.run_path(str(folder/"guard.py"))["guard"]
    profile = dict(complexity=0,risk=0,uncertainty=0,expertise=0,failureCost=0,failures=0,
                   mixed=False,modalities=["text"])
    line = dict(threadId=LINE,kind="persistent",hostId="local",status=dict(type="idle"),
                supportsSelection=True,canExecute=True,supportsSpeed=True)
    new = dict(supportsSelection=True,supportsSpeed=True,createAllowed=True,hostAllowed=True,
               creationConditionsMet=True,localProjectIds=["native"],
               localMain=dict(id=MAIN,kind="codex",hostId="local",cwd=root,projectId="native"))
    base = dict(projectId="p",mainTurn=PARENT,goal="fixture",scope="fixture",evidence="fixture",
                userMessageId=ASK,authorizationKind="userMessage",taskProfile=profile,lines=[line],
                dispatchAllowed=True,dispatchHostAllowed=True,canRecord=True,revoked=False,
                access=dict(mode="read",requiredTools=[]))
    old = plan("old")
    assert old["ready"] and "speed" not in old["route"]
    assert "speed" not in plan("inherit",lines=[],create=new)["call"]["arguments"]
    setter = "set_thread_speed"
    args = dict(threadId=LINE,hostId="local",speed="standard")
    assert not allowed(setter,args)
    assert pref(PARENT,ASK,"以后派发任务统一使用标准速度","standard")["changed"]
    for rejected in (dict(denied=True), dict(revoked=True), dict(dispatchHostAllowed=False),
                     dict(lines=[dict(line, denied=True)]), dict(projectId="other")):
        denied = plan("declined", **rejected)
        assert not any(k in denied for k in ("route","call","speedCall"))
    pending = dict(line, activeTaskId="waiting", status=dict(type="active", activeFlags=["waitingOnApproval"]))
    stopped = d["explain_stop"](plan("waiting", lines=[pending]))
    assert stopped["recovery"]["counts"] == {"waiting_approval":1} and "call" not in stopped
    assert "不打断" in stopped["controllerGuidance"]
    assert "不重发" in d["explain_stop"](dict(status="unverified"))["controllerGuidance"]
    assert "不向用户索要" in d["explain_stop"](dict(ready=False,reason=h["SPEED"]["STOP"]))["controllerGuidance"]
    assert not allowed(old["call"]["tool"],old["call"]["arguments"])
    assert "call" not in plan("missing",lines=[dict(line,supportsSpeed=False)])
    assert "call" not in plan("override",speed="fast")
    assert "call" not in plan("no-create",lines=[],create=dict(new,supportsSpeed=False))
    create = plan("new",lines=[],create=new)["call"]
    assert create["arguments"]["speed"]=="standard"
    assert not allowed("create_thread",dict(create["arguments"],speed="fast"))
    assert allowed("create_thread",create["arguments"])
    for index,changes in enumerate([dict(speed="fast"),dict(speed="ultrafast"),dict(serviceTier="priority"),
                dict(serviceTier="default"),dict(hostId="remote"),dict(threadId=ALT),dict(bad=True),dict(parent=NEXT)]):
        job = "bad-"+str(index)
        first = plan(job)
        assert first["speedCall"]["arguments"]==args
        for k in [dict(threadId=MAIN),dict(threadId=ALT),dict(hostId="remote"),dict(speed="fast")]:
            assert not allowed(setter,dict(args,**k))
        assert not allowed(setter,args,NEXT)
        evidence(first,**changes)
        assert "call" not in plan(job,speedTicket=first["speedTicket"])
    first = plan("stale")
    assert "call" not in plan("stale",speedTicket=first["speedTicket"])
    evidence(first)
    assert "call" not in plan("different",speedTicket=first["speedTicket"])
    packet = ready("reuse")
    assert packet["selection"]["speedStatus"]=="setting_verified"
    assert packet["route"]["speed"]=="standard" and packet["selection"]["thinking"]=="medium"
    call = packet["call"]
    assert "speed" not in call["arguments"] and "serviceTier" not in call["arguments"]
    assert allowed(call["tool"],call["arguments"]) and not allowed(call["tool"],call["arguments"])
    for repeat in range(2):
        unresolved = d["explain_stop"](plan("reuse"))
        assert unresolved["recovery"]["action"] == "keep_owner" and unresolved["state"] == "sending"
        assert not any(k in unresolved for k in ("call","speedCall","route","userAction"))
        assert "不重发" in unresolved["controllerGuidance"]
    assert d["explain_stop"](packet) == packet
    ack = dict(threadId=LINE,turnId=NEW)
    check = dict(receipt=ack,call=call,observation=dict(ack,source="turn",projectId="p",model=MODEL,
                                                       reasoningEffort="medium"))
    original = logfile(LINE).read_bytes()
    for model, effort in [(MODEL, "low"), ("gpt-6.2-astra", "high")]:
        logfile(LINE).write_bytes(original)
        turn(LINE, NEW, "default", effort=effort)
        logfile(LINE).write_bytes(logfile(LINE).read_bytes().replace(MODEL.encode(), model.encode()))
        assert d["verify"](check)["status"] != "matched"
        with patch.dict(os.environ,CODEX_THREAD_ID=LINE):
            assert h["verify_turn"](packet["route"], NEW)["status"] != "matched"
    for tier,state in [("priority","mismatch"),("ultrafast","mismatch"),("fast","mismatch"),
                       ("absent","unverified"),(None,"unverified"),("other","unverified"),("default","matched")]:
        logfile(LINE).write_bytes(original)
        turn(LINE,NEW,tier)
        assert d["verify"](check)["status"]==state
        with patch.dict(os.environ,CODEX_THREAD_ID=LINE):
            assert h["verify_turn"](packet["route"],NEW)["status"]==state
            assert h["verify_turn"](old["route"],OLD)["status"]=="matched"
    successful = logfile(LINE).read_bytes()
    for conflict in (dict(turn_id=OLD),dict(thread_id=ALT)):
        rows = [json.loads(x) for x in successful.splitlines()]
        setting = rows[-4]["payload"]
        assert setting["type"] == "thread_settings_applied"
        setting.update(conflict)
        logfile(LINE).write_text("".join(json.dumps(row)+"\n" for row in rows))
        assert d["verify"](check)["status"] == "unverified"
    logfile(LINE).write_bytes(successful)
    assert h["handle"](dict(action="record",route=packet["route"],receipt=ack,isError=False))["recorded"]
    swap = ready("retry",lines=[dict(line,supportsSpeed=False),dict(line,threadId=ALT)],
                 taskProfile=dict(profile,failures=1))
    assert swap["route"]["source"]==ALT and swap["selection"]["thinking"]=="high"
    # A separate completed line avoids sharing a pending pre-upgrade assignment.
    init = str(uuid4())
    project["threads"][init] = "cold"
    (folder/"projects.json").write_text(json.dumps([project]))
    logfile(init).write_bytes(logfile(LINE).read_bytes().replace(LINE.encode(),init.encode()))
    cold = dict(line,threadId=init,status=dict(type="notLoaded"),lastTurn=dict(id=NEW,status="completed"),
                cwd=root,wakeAllowed=True,probeAllowed=True)
    direct = ready("cold",lines=[cold])
    assert direct["wakeAndDispatch"]
    assert h["handle"](dict(action="record",route=direct["route"],
                            receipt=dict(threadId=init,turnId=NEXT),isError=False))["recorded"]
    turn(init,NEXT,"default")
    cold["lastTurn"] = dict(id=NEXT,status="completed")
    probe = ready("probe",lines=[dict(cold,canExecute=False)])
    assert probe["wakeOnly"] and allowed(probe["call"]["tool"],probe["call"]["arguments"])
    assert not allowed(swap["call"]["tool"],dict(swap["call"]["arguments"],speed="standard"))
    assert pref(NEXT,RESET,"派发任务恢复默认速度","inherit")["changed"]
    assert not allowed(swap["call"]["tool"],swap["call"]["arguments"])
    assert "speed" not in plan("reset",mainTurn=NEXT)["route"]
    (home/"dayan-dispatch-speed.json").write_text("{}")
    assert "call" not in plan("unsafe")
print("PASS: Standard preference, two-phase dispatch, typed receipts, retries, wake, first turn and withdrawal")
