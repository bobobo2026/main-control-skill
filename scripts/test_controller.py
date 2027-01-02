"""Exercise the installed CLI and PreToolUse protocol with synthetic data only."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

REPO = Path(__file__).resolve().parents[1]
MAIN, LINE, OTHER, TURN, MSG, NEW = [str(UUID(int=i)) for i in range(1,7)]
APP = "mcp__codex_app__"
LEVELS = ["low","medium","high","xhigh","max","ultra","persistent"]
ASTRA = "gpt-6.3-astra"
LOWER = ["gpt-6-luna", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.2-astra", "gpt-6-astra"]


def run(name, *args, data=None, actor=MAIN):
    path = REPO/"scripts"/name if name in ("dayan_hook.py","sync_codex.py") else folder/name
    raw = subprocess.check_output(["python3","-I",str(Path(__file__).resolve().with_name("test_legacy_orders.py") if name=="dispatch.py" and not args else path),*args], cwd=tmp,
            input=json.dumps(data).encode(), env=dict(env,CODEX_THREAD_ID=actor))
    return json.loads(raw) if data is not None else raw


def blocked(tool, args, actor=MAIN, **extra):
    event = dict(session_id=actor, hook_event_name="PreToolUse", turn_id=extra.pop("turn_id",TURN),
                 tool_name=tool, tool_input=args, **extra)
    answer = run("guard.py", data=event, actor=actor)
    if answer:
        assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    return bool(answer)


with tempfile.TemporaryDirectory() as tmp:
    env = dict(os.environ, HOME=tmp)
    home = Path(tmp)/".codex"
    folder = home/"skills/codex-dayan"
    run("sync_codex.py", "--apply", tmp)
    rules = folder.parent/"dsh-main-control/SKILL.md"
    rules.parent.mkdir()
    rules.write_bytes((REPO/"dsh/SKILL.md").read_bytes())
    (folder/"projects.json").write_text(json.dumps([
        dict(main=MAIN, project_id="p", project="fixture", root=tmp, threads={MAIN:"main",LINE:"line"})]))
    hooks = home/"hooks.json"
    existing = {"hooks":{"PreToolUse":[{"matcher":"other","hooks":[]}]}}
    hooks.write_text(json.dumps(existing))
    for mode in ("install","install","check","remove"):
        run("dayan_hook.py",mode)
    assert json.loads(hooks.read_text()) == existing

    controls = "python3 ~/.codex/skills/codex-dayan/"
    assert not blocked("Bash",dict(command=controls+"role.py"))
    assert not blocked("Bash",dict(command=controls+"role.py --close "+TURN))
    assert blocked("Bash",dict(command=controls+"role.py --close "+TURN+"; echo unsafe"))
    assert not blocked(APP+"read_thread",dict(threadId=LINE))
    assert blocked(APP+"set_thread_title",dict(threadId=LINE,title="wrong"))
    assert blocked(APP+"read_thread",dict(threadId=OTHER))
    for op, args in [
            ("Bash",dict(command="ls fictional-recordings")),
            ("Bash",dict(command="sqlite3 fictional.db")),
            ("Bash",dict(command="python3 ceo_gate.py")),
            ("Bash",dict(command=controls+"role.py; cat business")),
            ("Bash",dict(command=controls+"dispatch.py <<'JSON'\n{}\nJSON\nls")),
            ("apply_patch",{}),("mcp__browser__open",{}),("web_search",{}),
            ("view_image",{}),("mcp__filesystem__read_file",{}),("spawn_agent",{})]:
        assert blocked(op,args), op
        assert not blocked(op,args,LINE) and not blocked(op,args,OTHER)
    assert not blocked("Bash",dict(command="ls"),agent_id=OTHER)
    # Follow-up / compaction must never unlock a controller.
    for action in ("record", "lookup", "reported", "proof", "arbitrary"):
        cmd = controls+"handoff.py <<'JSON'\n"+json.dumps(dict(action=action))+"\nJSON"
        assert blocked("Bash",dict(command=cmd)) == (action in ("proof", "arbitrary"))
        assert blocked("Bash",dict(command=cmd+"\ncat fake.wav"))
    for context in ("followup","compaction","failed","noLine"):
        assert blocked("Bash",dict(command="cat fake.wav"),context=context)

    # Synthetic hook inputs only. Never call a clock or scheduler.
    for tool,args in [
            ("clock.sleep",dict(duration_ms=3002000)),("clock__sleep",{}),
            ("wait_threads",{}),("mcp__codex_app__wait_threads",{}),
            ("Bash",dict(command="sleep 3002")),("exec_command",dict(cmd="while true; do sleep 30; done")),
            ("functions.exec",dict(code="await clock.sleep({duration_ms:3002000})"))]:
        assert blocked(tool,args) and blocked(tool,args,LINE)
        assert not blocked(tool,args,OTHER) and not blocked(tool,args,LINE,agent_id=OTHER)
    assert blocked(APP+"update_up_next",dict(status="waiting"))
    assert blocked(APP+"automation_update",dict(mode="create"))
    for cmd in ("ruby tests.rb", "python3 -m unittest", "rg sleep example.txt",
                "python3 worker.py --timeout 45", "echo 'sleep 3002'"):
        assert not blocked("exec_command",dict(cmd=cmd,yield_time_ms=60000),LINE)
    assert not blocked("write_stdin",dict(session_id=4,chars="",yield_time_ms=30000),LINE)
    assert not blocked("Bash",dict(command=controls+"dispatch.py --start-local <<'JSON'\n{}\nJSON"))
    for action in ("scheduleStatus","claimTrigger","scheduleCheck"):
        args = dict(command=controls+"handoff.py <<'JSON'\n"+json.dumps(dict(action=action))+"\nJSON")
        assert blocked("Bash",args) == (action=="scheduleCheck")

    catalog = [dict(slug=s, visibility="list", supported_reasoning_levels=[dict(effort=l) for l in LEVELS],
                    input_modalities=["text","audio","image"]) for s in LOWER+[ASTRA]]
    (home/"models_cache.json").write_text(json.dumps(dict(models=catalog)))
    line = dict(threadId=LINE, kind="persistent", supportsSelection=True,
                canExecute=True,status=dict(type="idle"),canWriteReceipts=True, canSend=True, hostAllowed=True)
    simple = dict(mixed=False, complexity=0, risk=0, uncertainty=0, expertise=0,
                  failureCost=0, failures=0, modalities=["text"])
    base = dict(projectId="p", mainTurn=TURN, goal="虚构录音盘点", scope="只读", evidence="专线交付凭据",
                taskId="fixture", userMessageId=MSG, canRecord=True, dispatchAllowed=True, revoked=False, noNotify=False,
                otherChannel=False, explicitPermission=True, authorizationKind="userMessage",
                access=dict(mode="read",requiredTools=[]), taskProfile=simple, lines=[line])
    def plan(**kw):
        return run("dispatch.py",data=dict(base,**kw))

    for n,change in enumerate([dict(goal="替主控等到明早再发"),dict(goal="请持续轮询执行进展"),
            dict(scope="先 sleep 3002"),dict(goal="调用clock.sleep"),dict(waitForReceipt=True),
            dict(keepAlive=True),dict(goal="设置定时日报"),dict(promiseAt="tomorrow"),
            dict(access=dict(mode="read",requiredTools=["wait_threads"]))]):
        assert "call" not in plan(taskId="proxy-"+str(n),**change)
    safe = plan(taskId="review",goal="检查等待相关文案",scope="不得用 clock.sleep 或轮询")
    assert safe["ready"] and safe["afterReceipt"]=="release" and "禁止休眠" in safe["prompt"]
    assert not safe["scheduleConfirmed"]

    for label, profile, effort in [
        ("轻量验收", simple, "medium"),
        ("虚构录音盘点", simple, "medium"),
        ("多段中文转写和交叉校对", dict(simple,modalities=["audio"],expertise=1), "high"),
        ("看图", dict(simple,modalities=["image"]), "high"),
        ("口播策划与分镜协作", dict(simple,complexity=1), "high"),
        ("疑难口音与敏感法律内容复核",dict(simple,risk=2), "xhigh"),
        ("能力不足升级",dict(simple,failures=1), "high"),
        ("跨模块失败",dict(simple,complexity=1,failures=1), "xhigh"),
        ("高风险失败",dict(simple,risk=2,failures=1), "max"),
        ("升级封顶",dict(simple,risk=2,failures=10), "ultra")]:
        data = dict(base,taskId="job-"+label,goal=label,taskProfile=profile)
        cmd = controls+"dispatch.py <<'JSON'\n"+json.dumps(data)+"\nJSON"
        assert not blocked("Bash",dict(command=cmd))
        result = run("dispatch.py",data=data)
        assert result["ready"] and result["selection"]["status"]=="requested", result
        call = result["call"]
        args = call["arguments"]
        assert call["tool"]=="send_message_to_thread" and args["threadId"]==LINE
        assert args["model"] == ASTRA and args["thinking"] == effort
        assert not blocked(APP+call["tool"],args)
        assert blocked(APP+call["tool"],dict(args,prompt=result["prompt"]+"改写"))
        if effort != "medium":
            assert blocked(APP+call["tool"],dict(args,thinking="medium"))
    for override in (dict(model=LOWER[0]),dict(thinking="low"),dict(reasoningEffort="low"),
                     dict(call={"tool":"create_thread","arguments":{}})):
        assert "call" not in plan(**override)
    assert not plan(lines=[])["ready"]
    assert not plan(taskProfile=dict(simple,mixed=True))["ready"]
    assert not run("dispatch.py",data=base,actor=LINE)["ready"]
    for limits in (dict(supportsSelection=False),dict(supportsThinking=False),
                   dict(availableModels=LOWER),dict(availableModels="fake-"+ASTRA),
                   dict(availableModels=[]),dict(availableThinking=["low","persistent"])):
        assert "call" not in plan(lines=[dict(line,**limits)])
    low = dict(line, currentModel=LOWER[0], currentThinking="low")
    reuse = plan(taskId="reuse",lines=[low])["call"]["arguments"]
    assert (reuse["model"],reuse["thinking"]) == (ASTRA,"medium")
    native = dict(id=MAIN,kind="codex",hostId="local",cwd=tmp,projectId="native")
    new = dict(localProjectIds=["native"],localMain=native,hostAllowed=True,creationConditionsMet=True,createAllowed=True,supportsSelection=True)
    assert not blocked(APP+"list_projects",{})
    for bad in (dict(new, localProjectIds=[]),dict(new,localMain=None),dict(new,localMain=dict(native,id=LINE)),
                dict(new,localMain=dict(native,kind="chatgpt")),dict(new,localMain=dict(native,hostId="remote"))):
        assert "call" not in plan(lines=[],create=bad)
    init = plan(lines=[],create=new,taskId="init")
    assert not init["ready"] and init["initializationOnly"]
    assert init["call"]["arguments"]["target"]["projectId"] == "native"
    assert "call" not in plan(lines=[],create=new,taskId="init")
    for limits in (dict(creationConditionsMet=False),dict(availableModels=LOWER),
                   dict(availableThinking=["low"]),dict(supportsThinking=False)):
        assert "call" not in plan(lines=[],create=dict(new,**limits))
    assert plan(taskId="unsupported-line",lines=[dict(low,supportsSelection=False)],create=new)["initializationOnly"]
    # A restricted line can raise the floor. Preserve that floor after switching lines.
    high = plan(taskId="retry",lines=[dict(line,availableThinking=["high","xhigh"])])
    assert high["selection"]["thinking"] == "high"
    assert "call" not in plan(taskId="retry",mainTurn=MSG,taskProfile=dict(simple,failures=1))
    assert run("handoff.py", data=dict(action="record",route=high["route"],
           receipt=dict(threadId=LINE,turnId=TURN),isError=False))["recorded"]
    assert "call" not in plan(taskId="retry",mainTurn=MSG,taskProfile=dict(simple,failures=1))
    original_log=home/"sessions/2026/01/01"/("rollout-test-"+LINE+".jsonl")
    original_log.parent.mkdir(parents=True,exist_ok=True)
    original_log.write_text("".join(json.dumps(row)+"\n" for row in [
        dict(type="session_meta",payload=dict(id=LINE)),
        dict(type="event_msg",payload=dict(type="task_complete",turn_id=TURN,last_agent_message="step"))]))
    retry = plan(taskId="retry",mainTurn=MSG,continueFrom=high["route"],taskProfile=dict(simple,failures=1))
    assert retry["selection"]["thinking"] == "xhigh"
    assert blocked(APP+"send_message_to_thread", high["call"]["arguments"])
    assert "call" not in plan(taskId="retry",mainTurn=NEW,lines=[dict(line,availableThinking=["high"])])
    assert plan(taskId="resume",taskProfile=dict(simple,failures=1,previousThinking="xhigh"))["selection"]["thinking"]=="max"
    opt_out = plan(taskId="record",noNotify=True,taskProfile=dict(simple,risk=2))
    assert opt_out["route"]["channel"]=="record"
    elevated = plan(taskId="new",lines=[],create=new,taskProfile=dict(simple,risk=2))
    assert elevated["selection"]["thinking"]=="xhigh"
    def observation_file(tid, model, effort):
        path = home/"sessions/2026/01/01"/("rollout-test-"+tid+".jsonl")
        path.parent.mkdir(parents=True,exist_ok=True)
        rows = [dict(type="session_meta",payload=dict(id=tid,cwd=tmp)),
                dict(type="event_msg",payload=dict(type="task_started",turn_id=TURN)),
                dict(type="turn_context",payload=dict(turn_id=TURN,model=model,effort=effort)),
                dict(type="event_msg",payload=dict(type="task_complete",turn_id=TURN))]
        path.write_text("".join(json.dumps(row)+"\n" for row in rows))

    extra = str(UUID(int=18))
    for packet,tid in ((init,NEW),(plan(),LINE),(opt_out,LINE),(elevated,extra)):
        call = packet["call"]
        args = call["arguments"]
        tool = APP+call["tool"]
        assert not blocked(tool,args)
        assert blocked(tool,args,turn_id=MSG)
        receipt = dict(threadId=tid,turnId=TURN)
        seen = dict(receipt,source="turn",projectId="p",model=ASTRA,reasoningEffort=args["thinking"])
        correct = dict(call=call,receipt=receipt,observation=seen,projectId="p")
        assert blocked(tool,args)
        if tid in (NEW,extra):
            seen["projectId"] = "native"
            sender = home/"sessions/2026/01/01"/("rollout-test-"+MAIN+".jsonl")
            sender.parent.mkdir(parents=True,exist_ok=True)
            if not sender.exists():
                sender.write_text(json.dumps(dict(type="session_meta",payload=dict(id=MAIN,cwd=tmp)))+"\n")
            item = dict(type="McpToolCall",server="codex_app",tool="create_thread",arguments=args,
                        status="completed",result=dict(isError=False,content=[dict(text=json.dumps(receipt))]))
            with sender.open("a") as stream:
                stream.write(json.dumps(dict(type="event_msg",payload=dict(type="item_completed",
                             thread_id=MAIN,turn_id=TURN,item=item)))+"\n")
            assert not blocked(APP+"read_thread",dict(threadId=tid,includeTurns=False))
            assert blocked(APP+"read_thread",dict(threadId=NEW))
        observation_file(tid,LOWER[0],"low")
        assert run("dispatch.py","--verify",data=correct)["status"] == "mismatch"
        observation_file(tid,ASTRA,args["thinking"])
        for delta, expected in (({},"matched"),(dict(model=LOWER[1]),"mismatch"),
                                (dict(reasoningEffort="low"),"mismatch"),(dict(projectId="other"),"unverified"),
                                (dict(turnId=MSG),"unverified"),(dict(source="thread"),"unverified")):
            data = dict(correct,observation=dict(seen,**delta))
            assert run("dispatch.py","--verify",data=data)["status"] == expected
        tampered = [dict(model=m) for m in LOWER+["invented",None]]
        tampered += [dict(thinking=t) for t in ("none","minimal","low","persistent",None)]
        tampered += [dict(thinking="medium" if args["thinking"]=="xhigh" else "high"),
                     dict(prompt=args["prompt"]+"extra"),dict(reasoningEffort="low")]
        for change in tampered:
            fake = dict(args,**change)
            assert blocked(tool,fake), fake
            # Even matching falsified request and observation fields must not pass.
            observation = dict(seen,model=fake.get("model"),reasoningEffort=fake.get("thinking"))
            data = dict(correct,call=dict(call,arguments=fake),observation=observation)
            assert run("dispatch.py","--verify",data=data)["status"] != "matched"
    original = catalog[-1]
    for available in (catalog[:-1], [dict(original,visibility="hide")],
                      [dict(original,supported_reasoning_levels=[dict(effort="low")])],
                      [dict(original,input_modalities=["image"])], []):
        (home/"models_cache.json").write_text(json.dumps(dict(models=available)))
        denied = plan(taskId="unsupported",create=new)
        assert "call" not in denied and "Astra" in denied["reason"]
        assert blocked(APP+"create_thread",init["call"]["arguments"])
    (home/"models_cache.json").write_text(json.dumps(dict(models=catalog)))
    creation = dict(projectId="p",call=init["call"], receipt=dict(threadId=NEW,turnId=TURN),
                    observation=dict(source="turn",projectId="native",threadId=NEW,turnId=TURN,
                                     model=ASTRA,reasoningEffort="medium"))
    observation_file(NEW,ASTRA,"medium")
    enroll = dict(initialization=creation,projectId="p", threadId=NEW, turnId=TURN, title="fixture ｜ 转写",
                  kind="persistent", userMessageId=MSG, authorizationKind="userMessage",
                  hostVerified=True, creationAllowed=True, sourceVerified=True)
    downgraded = dict(creation,observation=dict(creation["observation"],reasoningEffort="low"))
    for bad, actor in ((dict(enroll, initialization={}), MAIN),
                       (dict(enroll, initialization=downgraded), MAIN),
                       (dict(enroll, kind="subagent"), MAIN), (dict(enroll, projectId="wrong"), MAIN),
                       (enroll, LINE), (dict(enroll, threadId=MAIN), MAIN)):
        try:
            run("role.py", "--enroll", data=bad, actor=actor)
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError("invalid registration")
    run("role.py","--enroll",data=enroll)
    alternate = plan(taskId="init",lines=[dict(low,availableModels=LOWER),dict(line,threadId=NEW)])
    assert alternate["call"]["arguments"]["threadId"] == NEW
    assert alternate["call"]["arguments"]["model"] == ASTRA
    # A previous session's capability is a snapshot. A restriction appearing after
    # preflight must still block delivery, including read tasks requiring receipt writes.
    logfile = home/"sessions/2026/01/01"/("rollout-test-"+LINE+".jsonl")
    assert not plan(taskId="no-context",access=dict(mode="read",requiredTools=[],requireReturn=True))["ready"]
    with logfile.open("a") as stream:
        stream.write(json.dumps(dict(type="turn_context",payload=dict(
            turn_id=TURN,model=ASTRA,effort="medium",approval_policy="never",
            sandbox_policy=dict(type="danger-full-access"))))+"\n")
    ready = plan(taskId="permissions",access=dict(mode="read",requiredTools=[],requireReturn=True))
    assert ready["ready"] and not blocked(APP+"send_message_to_thread",ready["call"]["arguments"])
    with logfile.open("a") as stream:
        stream.write(json.dumps(dict(type="turn_context",payload=dict(
            turn_id=TURN,model=ASTRA,effort="medium",approval_policy="on-request",
            sandbox_policy=dict(type="read-only"))))+"\n")
    assert blocked(APP+"send_message_to_thread",ready["call"]["arguments"])
    assert not plan(taskId="limited",access=dict(mode="workspace",requiredTools=[]),
                    lines=[dict(line,writeVerified=True)])["ready"]
    assert not blocked("Bash",dict(command="fixture"),LINE)
    assert json.loads(run("role.py",actor=NEW))["role"] == "execution"
    assert run("role.py","--section","rules").decode().strip() == rules.read_text().strip()

    # The desktop projection can be empty while Codex has native membership.
    state = home / "state_5.sqlite"
    db = sqlite3.connect(state)
    db.executescript("""
        CREATE TABLE projects(id TEXT PRIMARY KEY);
        CREATE TABLE project_roots(project_id TEXT,path TEXT);
        CREATE TABLE threads(id TEXT PRIMARY KEY,project_id TEXT,cwd TEXT,archived INTEGER,
          thread_source TEXT,attached_thread_parent_id TEXT,created_at_ms INTEGER,
          creator_user_id TEXT,creator_account_id TEXT);
        INSERT INTO projects VALUES ('native');
    """)
    db.execute("INSERT INTO project_roots VALUES('native',?)",(tmp,))
    db.execute("INSERT INTO threads VALUES(?,'native',?,0,'user',NULL,1,'u','a')",(MAIN,tmp))
    db.commit()
    view = dict(new,localProjectIds=[],localMain=dict(native,projectId=None),title="fixture ｜ verification")
    assert json.loads(run("role.py","--list"))["nativeProject"]["projectId"] == "native"
    assert not blocked("Bash",dict(command=controls+"role.py --native-project"))
    assert json.loads(run("role.py","--native-project"))["nativeProject"]["projectId"]=="native"
    assert json.loads(run("role.py","--native-project",actor=LINE))["nativeProject"] is None
    # A native project is not a desktop creation target until listed there.
    assert "call" not in plan(taskId="hidden-native",lines=[],create=view)
    assert "call" not in plan(taskId="wrong-catalog",lines=[],create=dict(view,localProjectIds=["other"]))
    assert "call" not in plan(taskId="ambiguous",lines=[],create=dict(view,localProjectIds=["native","native"]))
    view = dict(view,localProjectIds=["native"])
    assert "call" not in plan(taskId="conflict",lines=[],create=dict(view,localMain=dict(native,projectId="wrong")))
    for bad in ("UPDATE threads SET project_id=NULL", "UPDATE threads SET archived=1",
                "UPDATE threads SET thread_source='subagent'", "UPDATE project_roots SET path='wrong'"):
        db.execute(bad)
        db.commit()
        assert "call" not in plan(taskId="inconsistent",lines=[],create=view)
        db.execute("UPDATE threads SET project_id='native',archived=0,thread_source='user'")
        db.execute("UPDATE project_roots SET path=?",(tmp,))
        db.commit()

    def initialize():
        return plan(taskId="native-init",lines=[],create=view)
    with ThreadPoolExecutor(max_workers=2) as pool:
        packets = list(pool.map(lambda _: initialize(),range(2)))
    packet, = [x for x in packets if "call" in x]
    assert packet["initializationOnly"] and packet["nativeProject"]["projectId"] == "native"
    call = packet["call"]
    args = call["arguments"]
    assert args["target"]["projectId"]=="native" and args["title"]==view["title"]
    assert "call" not in plan(taskId="native-init",mainTurn=MSG,lines=[],create=view)
    assert "call" not in plan(taskId="return-denied",lines=[],create=view,noNotify=True,
                             access=dict(mode="read",requiredTools=[],requireReturn=True))
    assert "call" not in plan(taskId="native-init",lines=[],create=view,call=call)
    db.execute("UPDATE threads SET archived=1")
    db.commit()
    assert blocked(APP+"create_thread",args)
    db.execute("UPDATE threads SET archived=0")
    db.commit()
    assert not blocked(APP+"create_thread",args) and blocked(APP+"create_thread",args)
    child = str(UUID(int=45))
    ack = dict(threadId=child,turnId=TURN)
    parent_item = dict(type="McpToolCall",server="codex_app",tool="create_thread",arguments=args,
                       status="completed",result=dict(isError=False,content=[dict(text=json.dumps(ack))]))
    with sender.open("a") as stream:
        stream.write(json.dumps(dict(type="event_msg",payload=dict(type="item_completed",
                     thread_id=MAIN,turn_id=TURN,item=parent_item)))+"\n")

    def verify_creation(**changes):
        check = dict(projectId="p",call=call,receipt=ack)
        return run("dispatch.py","--verify",data=dict(check,**changes))

    observation_file(child,ASTRA,"medium")
    assert verify_creation()["status"] == "unverified"
    db.execute("INSERT INTO threads VALUES(?,'native',?,0,'user',NULL,1,'u','a')",(child,tmp))
    db.commit()
    assert verify_creation()["status"] == "unverified"  # pre-existing
    db.execute("UPDATE threads SET created_at_ms=? WHERE id=?",(time.time_ns()//1_000_000,child))
    db.commit()
    for col,value in (("creator_account_id","other"),("project_id","p"),("cwd","other"),
                      ("thread_source","subagent"),("archived",1),("attached_thread_parent_id",MAIN)):
        original = db.execute("SELECT "+col+" FROM threads WHERE id=?",(child,)).fetchone()[0]
        db.execute("UPDATE threads SET "+col+"=? WHERE id=?",(value,child))
        db.commit()
        assert verify_creation()["status"] == "unverified"
        db.execute("UPDATE threads SET "+col+"=? WHERE id=?",(original,child))
        db.commit()
    assert verify_creation(receipt=dict(ack,threadId=LINE))["status"] == "unverified"
    assert verify_creation(receipt=dict(ack,threadId=MAIN))["status"] == "unverified"
    assert verify_creation(receipt=dict(ack,turnId=MSG))["status"] == "unverified"
    assert blocked(APP+"fork_thread",dict(threadId=MAIN,environment={"type":"same-directory"}))
    child_log = home/"sessions/2026/01/01"/("rollout-test-"+child+".jsonl")
    lines = child_log.read_text().splitlines(True)
    child_log.write_text("".join(lines[:-1]))
    assert verify_creation()["status"] == "unverified"  # busy
    child_log.write_text("".join(lines+[lines[1]]))
    assert verify_creation()["status"] == "unverified"  # more than one turn
    child_log.write_text("".join(lines))
    verified = verify_creation()
    assert verified["status"]=="matched" and verified["initializationOnly"]
    assert verified["initialization"]["observation"]["projectId"]=="native"
    assert "call" not in plan(taskId="native-init",lines=[line],mainTurn=MSG)
    run("role.py","--enroll",data=dict(enroll,initialization=verified["initialization"],threadId=child,
                                       title=args["title"]))
    assert json.loads(run("role.py",actor=child))["role"]=="execution"
    assert json.loads(run("role.py","--native-project",actor=child))["nativeProject"]["projectId"]=="native"
    assert "call" not in initialize()
    assert "call" not in plan(taskId="native-init",lines=[],mainTurn=MSG,create=view)
    assert "call" not in plan(taskId="native-init",lines=[line])
    selected = plan(taskId="native-init",lines=[line,dict(line,threadId=child)])
    assert selected["ready"] and selected["route"]["source"]==child
    assert not blocked(APP+"send_message_to_thread",selected["call"]["arguments"])
    assert blocked(APP+"send_message_to_thread",selected["call"]["arguments"])
    # A tool that only returned threadId needs exact native first-message evidence.
    packet = plan(taskId="short-result",lines=[],create=view)
    call = packet["call"]
    args = call["arguments"]
    child = str(UUID(int=46))
    ack = dict(threadId=child)
    parent_item.update(arguments=args,result=dict(isError=False,content=[dict(text=json.dumps(ack))]))
    with sender.open("a") as stream:
        stream.write(json.dumps(dict(type="event_msg",payload=dict(type="item_completed",
                     thread_id=MAIN,turn_id=TURN,item=parent_item)))+"\n")
    db.execute("INSERT INTO threads VALUES(?,'native',?,0,'user',NULL,?,'u','a')",
               (child,tmp,time.time_ns()//1_000_000))
    db.commit()
    observation_file(child,ASTRA,"medium")
    assert verify_creation()["status"]=="unverified"
    logfile = home/"sessions/2026/01/01"/("rollout-test-"+child+".jsonl")
    rows = logfile.read_text().splitlines(True)
    rows.insert(-1,json.dumps(dict(type="event_msg",payload=dict(type="user_message",
                message=args["prompt"])))+"\n")
    logfile.write_text("".join(rows))
    assert verify_creation()["initialization"]["receipt"]["turnId"] == TURN
    db.close()
shared = [REPO/"AGENTS.md",REPO/"README.md",REPO/"codex-dayan/SKILL.md",
          REPO/"dsh/SKILL.md",REPO/"dsh-anywhere/SKILL.md",REPO/"claude-code/SKILL.md",
          *list((REPO/"t3-code").glob("*template.md"))]
for doc in shared:
    text = doc.read_text()
    assert "GPT-6.3 Astra medium" in text and "初级和低推理" not in text, doc
print("PASS: controller scope, Astra floor, retry escalation, guard and local turn verification")
