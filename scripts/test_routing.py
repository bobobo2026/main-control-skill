"""Run both installed endpoints against an isolated registry, ledger and host transcript."""
import json
import hashlib
import platform
import os
from pathlib import Path
import subprocess
import tempfile
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]


def uid(n):
    return str(UUID(int=n))


main, worker, parent, turn, user, consent, next_turn = map(uid, range(1,8))
model = "gpt-6.3-astra"
with tempfile.TemporaryDirectory() as tmp:
    env = dict(os.environ,HOME=tmp,CODEX_HOME=str(Path(tmp)/".codex"))
    base = Path(tmp)/".codex"
    folder = base/"skills/codex-dayan"
    subprocess.run(["python3",str(ROOT/"scripts/sync_codex.py"),"--apply",tmp],
                   cwd=tmp,env=env,check=True,stdout=subprocess.DEVNULL)
    rules = folder.parent/"dsh-main-control/SKILL.md"
    rules.parent.mkdir()
    rules.write_bytes((ROOT/"dsh/SKILL.md").read_bytes())
    registry = folder/"projects.json"
    registry.write_text(json.dumps([dict(project="fixture",project_id="p",root=tmp,
        main=main,threads={worker:"worker"})]))
    config = base/"dayan-grant.json"
    grant = dict(version=1,uid=os.getuid(),scope="registered-project-local",
                 operations=["dispatch","return"],revocations=[],
                 source=dict(type="userMessage",threadId=main,turnId=consent,userMessageId=user,text="fixture grant"))
    config.write_text(json.dumps(grant))
    config.chmod(0o600)
    (base/"models_cache.json").write_text(json.dumps(dict(models=[dict(slug=model,visibility="list",
        input_modalities=["text"],supported_reasoning_levels=[dict(effort="medium")])])))
    line = dict(threadId=worker,kind="persistent",supportsSelection=True,canExecute=True,status=dict(type="idle"),canWriteReceipts=True)
    profile = dict(complexity=0,risk=0,uncertainty=0,expertise=0,failureCost=0,failures=0,
                   mixed=False,modalities=["text"])
    order = dict(projectId="p",mainTurn=parent,userMessageId=user,authorizationKind="standing",
                 access=dict(mode="read",requiredTools=[]), taskProfile=profile,goal="fixture",scope="local",evidence="proof",lines=[line],
                 dispatchAllowed=True,dispatchHostAllowed=True,sourceVerified=True,canRecord=True,
                 revoked=False,explicitPermission=True,noNotify=False,otherChannel=False)

    def call(name,data=None,actor=main,*flags):
        return json.loads(subprocess.check_output(["python3",str(Path(__file__).resolve().with_name("test_legacy_orders.py") if name=="dispatch" and not flags else folder/(name+".py")),*flags],
            input=json.dumps(data).encode(),cwd=tmp,env=dict(env,CODEX_THREAD_ID=actor)))

    def plan(task, **kw):
        return call("dispatch",dict(order,taskId=task,**kw))

    def record(route,actual=turn,**kw):
        data = dict(action="record",route=route,receipt=dict(threadId=worker,turnId=actual),isError=False)
        return call("handoff",dict(data,**kw))

    def proof(route,actual=turn):
        return call("handoff",dict(action="proof",route=route,sourceTurn=actual),worker)

    def lookup(task,**kw):
        return call("handoff",dict(action="lookup",projectId="p",taskId=task,**kw))

    def notify(route,actual=turn,**kw):
        payload = dict(route,route=route,sourceTurn=actual,event="summary",trigger="summary",owner=worker,
            latestMainTurn=route["mainTurn"],sourceKind="dispatch",sourceVerified=True,
            mainStatus="idle",turnStatus="completed",explicitPermission=True,matched=True,
            canSend=True,hostAllowed=True,soleChannel=True,goalMet=True,allVerified=True,
            needsUser=False,finalAnswer=True,revoked=False,alreadyReported=False,noNotify=False,
            brief="fixture verified")
        return call("receipt",dict(payload,**kw),worker)

    def pending():
        return call("role",None,main,"--pending")["pendingReceipts"]

    visible_ids=iter(range(9000,9100))
    def reported(row):
        if row["event"] in ("decision","dependency"):
            return call("handoff",dict(row,action="coordinated",confirmed=True))["coordinated"]
        actual=uid(next(visible_ids))
        append(main,"event_msg",type="task_complete",turn_id=actual,
               last_agent_message="fixture answer 〔"+row["visibleRef"]+"〕")
        return call("handoff",dict(row,action="reported",confirmed=True,
                    visibleTurn=actual,quote="fixture answer"))["reported"]

    def append(thread,kind,**data):
        directory = base/"sessions/2026/01/01"
        directory.mkdir(parents=True,exist_ok=True)
        path = directory/("rollout-test-"+thread+".jsonl")
        if not path.exists():
            path.write_text(json.dumps(dict(type="session_meta",payload=dict(id=thread)))+"\n")
        with path.open("a") as file:
            file.write(json.dumps(dict(type=kind,payload=data))+"\n")

    def item(thread,actual,**fields):
        append(thread,"event_msg",type="item_completed",thread_id=thread,turn_id=actual,item=fields)

    def start(actual,origin):
        append(worker,"event_msg",type="task_started",turn_id=actual,turn_attribution=dict(
            turn_id=actual,parent_turn_id=origin,turn_trigger="app_tool_send_message"))
        append(worker,"turn_context",turn_id=actual,model=model,effort="medium")

    def delegate(packet,actual,source=main):
        prompt = packet["prompt"]
        xml = f"<codex_delegation>\n  <source_thread_id>{source}</source_thread_id>\n  <input>{prompt}</input>\n</codex_delegation>"
        item(worker,actual,type="FunctionCallOutput",kind="delegation",namespace="codex_app",
             name="send_message_to_thread",output=xml)

    def host_sent(packet,actual):
        receipt = dict(threadId=worker,turnId=actual)
        item(main,packet["route"]["mainTurn"],type="McpToolCall",server="codex_app",tool="send_message_to_thread",
             arguments=packet["call"]["arguments"],status="completed",
             result=dict(isError=False,content=[dict(type="text",text=json.dumps(receipt))]))

    # Explicitly unavailable stays record. It still needs an immutable, queryable assignment.
    silent = plan("silent",lines=[dict(line,canSend=False,hostAllowed=False)])
    r = silent["route"]
    assert r["channel"]=="record" and r["userMessageId"]==""
    assert not lookup("silent")["found"]
    assert record(r,receipt={})["reason"]=="missing_receipt"
    assert record(r)["recorded"] and lookup("silent")["sourceTurn"]==turn
    assert not record(dict(r,userMessageId=user))["recorded"]
    assert not notify(dict(r,userMessageId=user))["reserved"]
    assert not notify(dict(r,userMessageId=user,channel="conditional"))["reserved"]
    assert not plan("silent",mainTurn=next_turn,continueFrom=r)["ready"]
    for n,option in enumerate([dict(canSend=False),dict(hostAllowed=False),dict(returnDenied=True)]):
        assert plan("deny"+str(n),lines=[dict(line,**option)])["route"]["channel"]=="record"
    for n,option in enumerate([dict(noNotify=True),dict(explicitPermission=False),dict(otherChannel=True)]):
        assert plan("none"+str(n),**option)["route"]["channel"]=="record"
    assert not plan("unverified",sourceVerified=False)["ready"]

    # Never sent before. The worker must prove the typed native delegation AND the user's standing grant.
    fresh = plan("first",lines=[dict(line,canSend="unknown",hostAllowed=None)])
    route = fresh["route"]
    assert route["channel"]=="conditional" and route["userMessageId"]==user
    start(turn,parent)
    assert record(route)["recorded"] and not proof(route)["verified"]
    delegate(fresh,turn,uid(99))
    assert not proof(route)["verified"]
    delegate(fresh,turn)
    assert proof(route)["verified"] and not notify(route)["reserved"]
    item(main,consent,type="UserMessage",id=user,content=[dict(type="text",text="fixture grant")])
    for bad in (dict(canSend=False),dict(hostAllowed=False),dict(revoked=True),
                dict(noNotify=True),dict(sourceVerified=False),dict(denied=True),dict(projectId="q")):
        assert not notify(route,**bad)["reserved"]
    first = notify(route)
    assert first["reserved"] and not notify(route)["reserved"]
    ack = dict(action="submitted",route=route,key=first["key"],sourceTurn=turn,isError=False,
               receipt=dict(threadId=main,turnId=uid(90)))
    assert call("receipt",ack,worker)["submitted"]
    sent, = pending()
    assert sent["state"]=="submitted" and sent["targetTurn"]==uid(90)
    def return_path():
        return lookup("first",returnEvidence=True)["returnEvidence"][0]
    assert not return_path()["submitted"]  # local state alone cannot prove transport
    payload = "[大衍回执 "+sent["key"]+"] fixture"
    item(worker,turn,type="McpToolCall",server="codex_app",tool="send_message_to_thread",status="completed",
         arguments=dict(threadId=main,prompt=payload),
         result=dict(isError=False,content=[dict(text=json.dumps(ack["receipt"]))]))
    assert return_path()["submitted"] and not return_path()["received"]
    xml = f"<codex_delegation>\n  <source_thread_id>{worker}</source_thread_id>\n  <input>{payload}</input>\n</codex_delegation>"
    item(main,uid(90),type="FunctionCallOutput",kind="delegation",namespace="codex_app",
         name="send_message_to_thread",output=xml)
    assert return_path()["received"] and not return_path()["mainFinal"]
    append(main,"event_msg",type="task_complete",turn_id=uid(90),last_agent_message="fixture answer")
    assert return_path()["mainFinal"] and not return_path()["reported"]
    assert reported(sent) and not pending()
    assert return_path()["reported"] and return_path()["received"]
    assert "returnEvidence" not in lookup("silent",returnEvidence=True)

    # Shared execution turn: an unlabelled final answer cannot be attributed to either job.
    append(worker,"event_msg",type="task_complete",turn_id=turn,last_agent_message="combined result")
    assert "finalExcerpt" not in lookup("silent",gap=True)
    assert "finalExcerpt" not in lookup("first",gap=True)

    # Busy before main release. A new commission can reuse the same human-facing task ID.
    item(main,next_turn,type="UserMessage",id=uid(999),content=[dict(type="text",text="second commission")])
    again = plan("first",mainTurn=next_turn,objective=dict(turnId=next_turn,userMessageId=uid(999),tasks=["first"]))
    route2 = again["route"]
    assert route2["requestId"] != route["requestId"]
    start(next_turn,next_turn)
    delegate(again,next_turn)
    assert proof(route2,next_turn)["evidence"]=="native"
    assert lookup("first",mainTurn=parent)["sourceTurn"]==turn
    assert not record(route2,turn)["recorded"] and record(route2,next_turn)["recorded"]
    busy = dict(mainStatus="active",turnStatus="inProgress",finalAnswer=False)
    problem = dict(event="blocker",trigger="blocker",eventId="gate",brief="fixture blocked")
    assert notify(route2,next_turn,**busy,**problem)["pending"]
    assert not notify(route2,next_turn,**problem)["reserved"]
    blocked, = pending()
    assert blocked["event"]=="blocker" and reported(blocked)
    assert notify(route2,next_turn,**busy)["pending"]
    append(worker,"event_msg",type="task_complete",turn_id=next_turn,last_agent_message="fixture verified")
    for n in range(30,35):
        start(uid(n),uid(n))
    assert lookup("first",mainTurn=next_turn,gap=True)["finalExcerpt"]=="fixture verified"
    waiting, = call("role")["pendingReceipts"]
    assert waiting["state"]=="pending" and waiting["sourceTurn"]==next_turn
    assert waiting["brief"]=="fixture verified" and not waiting["targetTurn"]
    assert reported(waiting) and not pending()
    assert lookup("first",mainTurn=next_turn)["found"]

    # 09:00 two unsuccessful attempts, controller busy 09:01:00–09:02:00,
    # worker delivers 09:03:30. Synthetic busy-to-idle sequence.
    def active_controller(n, at):
        append(main,"event_msg",type="task_started",turn_id=uid(n),started_at=at)
    def finish_controller(n, at):
        append(main,"event_msg",type="task_complete",turn_id=uid(n),completed_at=at,
               last_agent_message="fixture controller result")
    def deposit(n, **event):
        active_controller(n, "09:01:00")
        order = plan("busy-"+str(n),mainTurn=uid(n))
        start(uid(n+1),uid(n))
        delegate(order,uid(n+1))
        current = order["route"]
        assert record(current,uid(n+1))["recorded"]
        result = notify(current,uid(n+1),**busy,**event)
        assert result["pending"] and not result["reserved"]
        return current,dict(event,key=result["key"],action="deliver",deliveryReady=True)
    outage = dict(problem,eventId="connect",brief="09:00 simulated timeout twice")
    outage_route, promoted = deposit(101,**outage)
    # Stale idle assertion, lost key, mismatching latest turn or permission cannot send.
    assert not notify(outage_route,uid(102),**promoted)["reserved"]
    assert not notify(outage_route,uid(102),**busy,**promoted)["reserved"]
    finish_controller(101, "09:02:00")
    for bad in (dict(key="wrong"),dict(brief="unrelated"),dict(noNotify=True),dict(revoked=True),
                dict(continuityVerified=True,latestCompleted=True,stillAssigned=True,latestMainTurn=uid(99)),
                dict(hostAllowed=False),dict(deliveryReady=False),dict(alreadyReported=True)):
        assert not notify(outage_route,uid(102),**dict(promoted,**bad))["reserved"]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        deliveries = list(pool.map(lambda _: notify(outage_route,uid(102),**promoted), range(2)))
    assert sum(d["reserved"] for d in deliveries)==1
    entry, = pending()
    assert entry["state"]=="reserved" and entry["brief"]==outage["brief"]
    assert reported(entry) and not notify(outage_route,uid(102),**promoted)["reserved"]
    append(worker,"event_msg",type="task_complete",turn_id=uid(102),completed_at="09:03:30",
           last_agent_message="fixture only")
    # Completed while busy: only the current controller can collect. Reading isn't acknowledgement.
    closing, deposited = deposit(103)
    assert "pendingReceiptsError" in call("role",None,main,"--close",uid(101))
    collected, = call("role",None,main,"--close",uid(103))["pendingReceipts"]
    assert collected["state"]=="presenting" and collected["targetTurn"]==uid(103)
    finish_controller(103,"09:02:00")
    assert not notify(closing,uid(104),**deposited)["reserved"]
    assert pending()[0]['key']==collected['key'] and reported(collected) and not pending()
    # No delivery event: stay passive after the worker ends. Later real controller
    # usage can recover the result; a fabricated delivery or stale closure cannot.
    abandoned, deferred = deposit(105)
    append(worker,"event_msg",type="task_complete",turn_id=uid(106),last_agent_message="fixture")
    finish_controller(105,"09:02:00")
    assert not notify(abandoned,uid(106),**deferred)["reserved"]
    active_controller(107,"09:05:00")
    assert "pendingReceiptsError" in call("role",None,main,"--close",uid(105))
    old_entry, = call("role",None,main,"--close",uid(107))["pendingReceipts"]
    assert old_entry["sourceTurn"]==uid(106) and reported(old_entry)
    finish_controller(107,"09:05:10")
    # A busy follow-up after the original dispatch is covered only with continuity evidence.
    later, follow = deposit(109)
    finish_controller(109,"09:02:00")
    active_controller(111,"09:03:10")
    assert not notify(later,uid(110),**follow)["reserved"]
    finish_controller(111,"09:03:20")
    assert not notify(later,uid(110),**follow,latestMainTurn=uid(111))["reserved"]
    assert notify(later,uid(110),**follow,latestMainTurn=uid(111),stillAssigned=True,
                  continuityVerified=True,latestCompleted=True)["reserved"]
    assert reported(pending()[0])

    # Legacy record has no preflight. Do not grant it a new return path.
    old = dict(projectId="p",main=main,mainTurn=uid(40),source=worker,taskId="old",
               authorizationKind="standing",channel="record",userMessageId="")
    old_prompt = "大衍路由 "+json.dumps(old)+"\n目标 fixture\n仅留可接续记录，不跨会话发信。"
    args = dict(model=model,thinking="medium",threadId=worker,prompt=old_prompt)
    packet = dict(route=old,prompt=old_prompt,call=dict(tool="send_message_to_thread",arguments=args))
    host_sent(packet,uid(41))
    assert not lookup("old")["found"]
    start(uid(41),uid(40))
    delegate(packet,uid(41))
    append(worker,"event_msg",type="task_complete",turn_id=uid(41),last_agent_message="legacy result")
    found = lookup("old",gap=True)
    assert found["locateOnly"] and not found["recorded"] and found["finalExcerpt"]=="legacy result"
    assert not record(old,uid(41))["recorded"] and not notify(old,uid(41))["reserved"]
    check = dict(call=packet["call"],receipt=dict(threadId=worker,turnId=uid(41)),
                 observation=dict(source="turn",projectId="p",threadId=worker,turnId=uid(41),
                                  model=model,reasoningEffort="medium"))
    assert call("dispatch",check,main,"--verify")["status"]=="matched"
    changed = dict(check,call=dict(packet["call"],arguments=dict(args,thinking="high")))
    assert call("dispatch",changed,main,"--verify")["status"]=="unverified"
    assert call("dispatch",dict(check,observation={}),main,"--verify")["status"]=="unverified"

    # A continuation and a different assignment with the same number must not collide.
    continuation = plan("first",mainTurn=uid(20),continueFrom=route)
    assert not continuation["ready"]  # the same number has a later owner
    forged = dict(route,requestId=route2["requestId"])
    assert not plan("first",mainTurn=uid(22),continueFrom=forged)["ready"]
    current_order=plan("follow",mainTurn=uid(19))
    original=current_order["route"]
    assert record(original,uid(19))["recorded"]
    append(worker,"event_msg",type="task_complete",turn_id=uid(19),last_agent_message="first step")
    follow=plan("follow",mainTurn=uid(20),continueFrom=original)
    assert follow["route"]["requestId"]==original["requestId"]
    start(uid(21),uid(20))
    delegate(follow,uid(21))
    assert record(follow["route"],uid(21))["recorded"]
    assert "route" not in continuation and not notify(route,turn)["reserved"]

    # Lost response after transport: never send twice, retain enough evidence for the next controller turn.
    known = dict(line,canSend=True,hostAllowed=True)
    lost = plan("lost",mainTurn=uid(65),lines=[known])
    start(uid(66),uid(65))
    delegate(lost,uid(66))
    current = lost["route"]
    assert record(current,uid(66))["recorded"]
    reservation = notify(current,uid(66))
    assert reservation["reserved"]
    missing = dict(action="submitted",route=current,key=reservation["key"],
                   sourceTurn=uid(66),isError=True,receipt={})
    assert call("receipt",missing,worker)["state"] == "uncertain"
    assert not notify(current,uid(66))["reserved"]
    unresolved, = pending()
    assert unresolved["state"]=="uncertain" and not unresolved["targetTurn"]
    assert reported(unresolved) and not pending()

    # Legacy explicit order without route model. Both typed endpoints AND actual turn metadata required.
    legacy = dict(old,channel="explicit",taskId="legacy",mainTurn=uid(71),userMessageId=user,handoff="a"*64)
    ending = "依 execution_guide 核实许可并去重，整项验真 summary，需本人介入、实质无法核实或须纠错立即 blocker，仅用 send_message_to_thread 单次回原主控。"
    prompt = "大衍路由 "+json.dumps(legacy)+"\n目标 fixture\n"+ending
    outbound = dict(route=legacy,prompt=prompt,call=dict(tool="send_message_to_thread",
                    arguments=dict(args,prompt=prompt)))
    host_sent(outbound,uid(72))
    start(uid(72),uid(71))
    delegate(outbound,uid(72))
    sample = dict(check,call=outbound["call"],receipt=dict(check["receipt"],turnId=uid(72)),
                  observation=dict(check["observation"],turnId=uid(72)))
    assert call("dispatch",sample,main,"--verify")["evidence"]=="legacy_native"
    append(worker,"turn_context",turn_id=uid(72),model=model,effort="high")
    assert call("dispatch",sample,main,"--verify")["status"]=="unverified"

    # An unfinished preflight cannot fall back to an older, unrelated legacy order with the same ID.
    recent = plan("old",mainTurn=uid(80))
    assert recent["ready"] and not lookup("old")["found"]
    assert lookup("old",mainTurn=uid(40))["locateOnly"]

    # A signed assignment is not a write grant. Replay the 09 race with the original
    # conditional envelope, then a restricted execution turn and a non-writable directory.
    constrained = plan("approval",mainTurn=uid(81))
    cr = constrained["route"]
    assert cr["channel"] == "conditional"
    start(uid(82),uid(81))
    append(worker,"turn_context",turn_id=uid(82),model=model,effort="medium",
           approval_policy="on-request",sandbox_policy={"type":"read-only"})
    delegate(constrained,uid(82))
    ledger = base/"dayan-handoffs"
    def check_without_write(expected):
        before = {p:p.read_bytes() for p in ledger.iterdir()}
        ledger.chmod(0o500)
        try:
            for file in before:
                file.chmod(0o400)
            check = proof(cr,uid(82))
            assert check["verified"] and check["evidence"] == expected
            verification = call("handoff",dict(action="verifyTurn",route=cr,sourceTurn=uid(82)),worker)
            assert verification["status"] == "matched" and not verification["accessMatched"]
            gate = notify(cr,uid(82))
            assert not gate["reserved"] and gate["reason"]=="receipt_read_only"
            assert {p:p.read_bytes() for p in ledger.iterdir()} == before and not pending()
        finally:
            ledger.chmod(0o700)
            for file in before:
                file.chmod(0o600)
    check_without_write("native")
    result = record(cr,uid(82))
    assert result["recorded"] and result["notice"] and result["permissions"]["sandbox"]=="read-only"
    check_without_write("receipt")

    # Do not reinterpret unknown return capability, or use the controller's global defaults.
    read = plan("noreturn",lines=[dict(line,canSend=True,hostAllowed=True,canWriteReceipts=True)])
    assert read["route"]["channel"]=="record" and read["notice"]
    assert read["observed"]["approval"]=="on-request"
    assert not plan("required",access=dict(order["access"],requireReturn=True))["ready"]
    assert not plan("write",access=dict(mode="workspace",requiredTools=[]),
                    lines=[dict(line,writeVerified=True)])["ready"]
    assert not plan("unverified",access=None)["ready"]
    busy_status = dict(type="active",activeFlags=["waitingOnApproval"])
    suspended = dict(line,status=busy_status,activeTaskId="approval")
    refused = plan("approval",lines=[suspended],mainTurn=uid(89))
    assert not refused["ready"] and refused["activeThread"]==worker and "call" not in refused
    assert not plan("unknown-state",lines=[dict(line,status=None)])["ready"]
    for tool in ("iab.createBrowserTab","iab.listTabs"):
        spec = dict(mode="read",requiredTools=[tool])
        for state in ("unknown","denied","requiresApproval"):
            blocked = plan("browser",access=spec,lines=[dict(line,tools={tool:state})])
            assert not blocked["ready"] and "call" not in blocked
    search = plan("public",access=dict(mode="read",requiredTools=["search"]),
                  lines=[dict(line,tools={"search":"allowed","iab.listTabs":"denied"})])
    assert search["ready"] and search["route"]["access"]["requiredTools"]==["search"]
    assert "iab.listTabs" not in search["prompt"] and "非必需" in search["prompt"]

    # Fallback is an already authorized line, never a way to resume a live suspended request.
    alternate = uid(83)
    projects = json.loads(registry.read_text())
    projects[0]["threads"][alternate]="alternate"
    registry.write_text(json.dumps(projects))
    append(alternate,"turn_context",turn_id=uid(84),model=model,effort="medium",
           approval_policy="never",sandbox_policy={"type":"danger-full-access"})
    good = dict(line,threadId=alternate,writeVerified=True,canSend=True,hostAllowed=True)
    preferred = plan("switch",access=dict(mode="external",requiredTools=[],requireReturn=True),
                     lines=[dict(line,writeVerified=True),good])
    assert preferred["route"]["source"]==alternate and preferred["route"]["channel"]=="explicit"
    assert preferred["excluded"][0]["threadId"]==worker
    assert not plan("approval",lines=[good,suspended])["ready"]
    assert not plan("approval",lines=[good,dict(suspended,canExecute=False)])["ready"]
    # The user's multi-project session hit notLoaded for *all* imported lines.
    # Keep diagnostics distinct from authorization, including with no capable lines.
    migrated = dict(hostAllowed=True,creationConditionsMet=True,createAllowed=True,
                    supportsSelection=True,localProjectIds=[])
    cold = dict(line,canExecute=False,status=dict(type="notLoaded"))
    cold2 = dict(cold,threadId=alternate)
    for candidates in ([cold,cold2], [cold2,cold]):
        frozen = plan("cold",lines=candidates,create=migrated)
        assert not frozen["ready"] and not any(k in frozen for k in ("call","prompt","route"))
        assert frozen["recovery"] == dict(action="check_existing_session",counts={"not_loaded":2},
            projectMissing=True,grantsPermission=False,continueIndependent=True,uncheckedCount=0)
        assert "未加载" in frozen["reason"] and "Astra" not in frozen["reason"]
    assert plan("only_one",lines=[cold])["recovery"]["uncheckedCount"] == 1
    assert plan("empty",lines=[])["recovery"]["action"] == "check_registered_candidates"
    assert plan("empty",lines=[])["recovery"]["uncheckedCount"] == 2
    assert plan("duplicate",lines=[good,dict(good,status=busy_status)])["ready"] is False
    assert plan("wrong-kind",lines=[dict(cold,kind="temporary")])["recovery"]["counts"] == {}
    assert plan("bad-id",lines=[dict(cold,threadId=uid(214))])["recovery"]["counts"] == {}
    for st, code in [(dict(type="active"),"in_use"),(busy_status,"waiting_approval"),
                     (None,"unknown_status"), (dict(type="idle"),"execution_unverified")]:
        finding = plan("status",lines=[dict(cold,status=st)])
        assert finding["recovery"]["counts"] == {code:1} and "call" not in finding
    assert plan("declined",lines=[dict(cold,denied=True)])["recovery"]["counts"] == {"denied":1}
    assert plan("model",lines=[dict(good,supportsSelection=False)])["recovery"]["counts"] == {"model_unavailable":1}
    assert plan("limited",lines=[line],access=dict(mode="workspace",requiredTools=[]))["recovery"]["counts"] == {"write_unverified":1}
    assert plan("limited",lines=[line],access=dict(mode="read",requiredTools=[],requireReturn=True))["recovery"]["counts"] == {"return_unverified":1}
    assert plan("missing-tool",lines=[good],access=dict(mode="read",requiredTools=["absent"]))["recovery"]["counts"] == {"tool_unavailable":1}
    for catalog in ["p",{},None,[{}],[""]]:
        assert "call" not in plan("malformed",lines=[],create=dict(migrated,localProjectIds=catalog))
    # The standing fixture above permits dispatch/return only. A matching
    # catalog cannot supply the separate right to create a thread.
    assert "call" not in plan("no-create",lines=[cold],create=dict(migrated,localProjectIds=["p"]))
    one_off = dict(authorizationKind="userMessage",userMessageId=uid(207))
    assert "call" not in plan("registry-only",lines=[],create=dict(migrated,localProjectIds=["p"]),**one_off)
    native_main = dict(hostId="local",id=main,projectId="p",kind="codex",cwd=tmp)
    init = plan("can-init",lines=[cold],create=dict(migrated,localProjectIds=["p"],localMain=native_main),**one_off)
    assert init.get("initializationOnly") and init["call"]["tool"]=="create_thread", init
    assert "call" not in plan("cannot-init",lines=[cold],create=dict(migrated,localProjectIds=["q"]),**one_off)
    assert "call" not in plan("empty-catalog",lines=[cold],create=migrated,**one_off)
    for candidates in ([good,suspended],[suspended,good]):
        untouched = plan("approval",lines=candidates,create=migrated)
        assert "call" not in untouched and untouched["recovery"]["action"]=="keep_owner"
        assert untouched["recovery"]["grantsPermission"] is False
        independent = plan("other-work-"+candidates[0]["threadId"],lines=candidates,create=migrated)
        assert independent["ready"] and independent["route"]["source"]==alternate
    chosen = plan("warm",lines=[cold,good],create=migrated)
    assert chosen["ready"] and chosen["route"]["source"]==alternate
    assert chosen["excluded"][0]["code"]=="not_loaded"
    assert "call" not in plan("no-grant",lines=[good],dispatchAllowed=False)
    assert "call" not in plan("revoked",lines=[good],revoked=True)
    assert not plan("required-tool",access=dict(mode="read",requiredTools=["iab.listTabs"]),
                    lines=[good])["ready"]
    append(alternate,"turn_context",turn_id=uid(85),model=model,effort="medium",
           approval_policy="on-request",sandbox_policy={"type":"workspace-write"})
    limited = dict(good,canWriteReceipts=False)
    assert not plan("outside",access=dict(mode="external",requiredTools=[]),lines=[limited])["ready"]
    assert plan("in-project",access=dict(mode="workspace",requiredTools=[]),
                lines=[limited])["route"]["channel"]=="record"
    assert not plan("needs-receipt",access=dict(order["access"],requireReturn=True),
                    lines=[limited])["ready"]
    append(worker,"turn_context",turn_id=uid(86),model=model,effort="medium",
           approval_policy="never",sandbox_policy={"type":"danger-full-access"})

    # Cold lifecycle. All session events here are synthetic. No actual app calls.
    def new_cold(n, sandbox="danger-full-access", root=tmp):
        tid, last = uid(n), uid(n+1)
        projects[0]["threads"][tid] = "cold"
        registry.write_text(json.dumps(projects))
        path = base/"sessions/2026/01/01"/("rollout-test-"+tid+".jsonl")
        path.write_text(json.dumps(dict(type="session_meta",payload=dict(id=tid,cwd=root)))+"\n")
        append(tid,"event_msg",type="task_started",turn_id=last)
        append(tid,"turn_context",turn_id=last,model=model,effort="medium",
               approval_policy="on-request",sandbox_policy={"type":sandbox})
        append(tid,"event_msg",type="task_complete",turn_id=last)
        return dict(cold,threadId=tid,hostId="local",cwd=tmp,lastTurn=dict(id=last,status="completed"),
                    wakeAllowed=True,probeAllowed=True,canExecute=True,writeVerified=True)

    def guard(packet):
        return call("guard",dict(session_id=main,hook_event_name="PreToolUse",turn_id=parent,
                    tool_name="mcp__codex_app__"+packet["call"]["tool"],tool_input=packet["call"]["arguments"]))

    def transport(packet, payload, error=False):
        item(main,parent,type="McpToolCall",server="codex_app",tool="send_message_to_thread",
             arguments=packet["call"]["arguments"],status="completed",
             result=dict(isError=error,content=[dict(text=json.dumps(payload))]))

    ready_line = new_cold(300)
    for bad in [dict(hostId="remote"),dict(archived=True),dict(wakeAllowed=False),dict(cwd=str(base)),
                dict(status=busy_status),dict(status=dict(type="notLoaded",activeFlags=["waitingOnApproval"])),
                dict(lastTurn=dict(id=uid(299),status="completed")),dict(lastTurn=dict(id=uid(301),status="inProgress")),
                dict(denied=True),dict(supportsSelection=False),dict(canExecute=False,probeAllowed=False)]:
        assert "call" not in plan("negative",lines=[dict(ready_line,**bad)]),bad
    assert not plan("wrong-root",lines=[new_cold(302,root=str(base))])["ready"]
    for changes in (dict(dispatchHostAllowed=False),dict(revoked=True),dict(sourceVerified=False),
                    dict(canRecord=False),dict(noNotify=True,access=dict(order["access"],requireReturn=True))):
        assert "call" not in plan("revoked-cold",lines=[ready_line],**changes)
    assert "call" not in plan("pending-owner",lines=[good,dict(ready_line,activeTaskId="pending-owner",
                                    status=dict(type="notLoaded",activeFlags=["waitingOnApproval"]))])
    ro = new_cold(304,"read-only")
    assert "call" not in plan("ro-write",lines=[ro],access=dict(mode="workspace",requiredTools=[]))
    assert "call" not in plan("ro-return",lines=[ro],access=dict(order["access"],requireReturn=True))
    assert plan("ro-cold",lines=[ro])["route"]["channel"] == "record"
    direct = plan("direct",lines=[ready_line],access=dict(mode="external",requiredTools=[],requireReturn=True))
    assert direct["ready"] and direct["wakeAndDispatch"] and direct["route"]["channel"]=="conditional"
    assert not guard(direct) and guard(direct)
    assert "call" not in plan("direct",lines=[good])
    assert "call" not in plan("direct",lines=[good],mainTurn=uid(310))
    assert "call" not in plan("other-cold",lines=[ready_line])
    direct_ack = dict(threadId=uid(300),turnId=uid(311))
    assert not record(direct["route"],receipt=dict(direct_ack,turnId=uid(301)))["recorded"]
    assert record(direct["route"],receipt=direct_ack)["recorded"]
    assert "call" not in plan("direct",lines=[good])

    migrated_line = new_cold(350,"unknown")
    assert plan("metadata-only",lines=[migrated_line])["wakeOnly"]
    probe_line = dict(new_cold(312),canExecute=False)
    probe = plan("probe",lines=[probe_line],goal="business-sentinel")
    assert probe["wakeOnly"] and not probe["ready"] and "route" not in probe
    args = probe["call"]["arguments"]
    assert "business-sentinel" not in args["prompt"] and not guard(probe) and guard(probe)
    ack = dict(threadId=uid(312),turnId=uid(314))
    sample = dict(call=probe["call"],receipt=ack,
                  observation=dict(ack,source="turn",projectId="p",model=model,reasoningEffort="medium"))
    transport(probe,ack)
    append(uid(312),"event_msg",type="task_started",turn_id=uid(314),turn_attribution=dict(
        turn_trigger="app_tool_send_message",parent_turn_id=parent,turn_id=uid(314)))
    append(uid(312),"turn_context",turn_id=uid(314),model=model,effort="medium",
           approval_policy="never",sandbox_policy={"type":"danger-full-access"})
    assert call("dispatch",sample,main,"--verify")["status"]=="unverified"
    assert "call" not in plan("probe",lines=[good])
    append(uid(312),"event_msg",type="task_complete",turn_id=uid(314),last_agent_message=args["prompt"].split()[-1])
    assert call("dispatch",sample,main,"--verify")["wakeOnly"]
    assert "call" not in plan("probe",lines=[dict(probe_line,lastTurn=dict(id=uid(314),status="completed"))])
    assert plan("probe",lines=[dict(line,threadId=uid(312))])["ready"]

    for n,details in [(320,dict(code="timeout")),(322,dict(code="thread_not_found",delivered=False))]:
        candidate = new_cold(n)
        attempt = plan("failure-"+str(n),lines=[candidate])
        assert not guard(attempt)
        failure = dict(call=attempt["call"],checkFailure=True,projectId="p")
        assert call("dispatch",failure,main,"--verify")["status"]=="unverified"
        transport(attempt,details,True)
        check = call("dispatch",failure,main,"--verify")
        fallback = plan("failure-"+str(n),lines=[candidate,good])
        if n==320:
            assert check["status"]=="unverified" and "call" not in fallback
        else:
            assert check["status"]=="not_delivered" and fallback["route"]["source"]==alternate
    race = new_cold(330)
    queued = plan("race",lines=[race])
    append(uid(330),"event_msg",type="task_started",turn_id=uid(332))
    assert guard(queued)
    revoked_plan = plan("revoked-at-send",lines=[new_cold(340)])
    config.write_text(json.dumps(dict(grant,revocations=[dict(projectId="p",operations=["dispatch"])])))
    assert guard(revoked_plan)
    assert not call("handoff",dict(action="verifyTurn",route=revoked_plan["route"],
                    sourceTurn=uid(341)),uid(340))["accessMatched"]
    config.write_text(json.dumps(grant))

    # Local-browser permission belongs to the specific user commission, not the tool
    # or the coordinator's dispatch grant. Only fixture user events; no browser.
    browser_access = dict(mode="read",requiredTools=["local_browser"],requireReturn=True)
    web_line = dict(line,tools={"local_browser":"allowed"})
    source = dict(threadId=main,turnId=uid(120),userMessageId=uid(121))
    permission = dict(access=browser_access,lines=[web_line],mainTurn=uid(120),
                      browserSource=source,browserDenied=False,browserScopeVerified=True)
    item(main,uid(120),type="UserMessage",id=uid(121),content=[dict(type="text",text="全部授权，自主调度")])
    assert not plan("browser-access",**permission)["ready"]
    source = dict(threadId=main,turnId=uid(122),userMessageId=uid(123))
    permission.update(browserSource=source,mainTurn=uid(122))
    item(main,uid(122),type="UserMessage",id=uid(123),content=[dict(type="text",
         text="我允许本次任务使用本机已登录浏览器核查。")])
    for bad in (dict(browserSource=dict(source,threadId=worker)),dict(browserDenied=True),
                dict(browserScopeVerified=False),dict(mainTurn=uid(129)),dict(lines=[line])):
        assert not plan("browser-access",**dict(permission,**bad))["ready"]
    authorized = plan("browser-access",**permission)
    assert authorized["ready"] and authorized["route"]["access"]["browserSource"] == source
    assert "AI 专窗" in authorized["prompt"] and record(authorized["route"],uid(124))["recorded"]
    append(worker,"event_msg",type="task_complete",turn_id=uid(124),last_agent_message="step")
    retry = dict(permission,mainTurn=uid(125),continueFrom=authorized["route"])
    del retry["browserSource"]
    second = plan("browser-access",**retry)
    assert second["route"]["access"]["browserSource"] == source
    assert second["route"]["requestId"]==authorized["route"]["requestId"]
    assert not plan("unrelated-task",**retry)["ready"]
    item(main,uid(126),type="UserMessage",id=uid(127),content=[dict(type="text",
         text="现在不要使用本地浏览器。")])
    assert not plan("browser-access",**dict(retry,mainTurn=uid(128)))["ready"]
    assert "本单不使用本机浏览器" in plan("ordinary")["prompt"]

    # Independent personal preference, issued once on this simulated machine.
    personal = base/"dayan-browser.json"
    prefs = base/"AGENTS.md"
    assert not personal.exists()
    local_text = "测试偏好：仅限必要的条件切换。"
    saved = prefs.read_text()
    prefs.write_text(saved+"\n## 浏览器操作偏好（所有会话）\n"+local_text+"\n")
    issued = "内置功能不支持时允许自动切换 Chrome。"
    origin = dict(type="userMessage",threadId=uid(500),turnId=uid(501),userMessageId=uid(502),
                  requestHash=hashlib.sha256(issued.encode()).hexdigest())
    item(uid(500),uid(501),type="UserMessage",id=uid(502),
         content=[dict(type="text",text="ignored\n## My request:\n"+issued)])
    policy = dict(version=1,enabled=True,uid=os.getuid(),host=platform.node(),home=str(base),
                  scope="delegated-chrome-fallback",source=origin,revoked=[],
                  sectionHash=hashlib.sha256(local_text.encode()).hexdigest())
    def install_pref(**changes):
        personal.write_text(json.dumps(dict(policy,**changes)))
        personal.chmod(0o600)

    def signed_user(tid,t,m,text):
        item(tid,uid(t),type="UserMessage",id=uid(m),content=[dict(type="text",text=text)])

    signed_user(main,503,504,"核对模拟清单")
    allowed_line = dict(web_line,tools=dict(local_browser="allowed",iab="missing"),canSend=True,hostAllowed=True)
    settings = dict(mainTurn=uid(503),lines=[allowed_line],access=browser_access)
    def fallback(task,**values):
        return plan(task,**dict(settings,**values))

    assert not fallback("no-pref")["ready"]
    for n,changes in enumerate([dict(enabled=False),dict(host="other-host"),
                                dict(source=dict(origin,userMessageId=uid(505))),
                                dict(sectionHash="tampered"),dict(revoked=["*"])]):
        install_pref(**changes)
        assert not fallback("negative-"+str(n))["ready"]
    install_pref()
    personal.chmod(0o644)
    assert not fallback("public-file")["ready"]
    install_pref()
    protected = prefs.read_bytes(), personal.read_bytes()
    subprocess.run(["python3",str(ROOT/"scripts/sync_codex.py"),"--apply",tmp],
                   cwd=tmp,env=env,check=True,stdout=subprocess.DEVNULL)
    assert (prefs.read_bytes(),personal.read_bytes())==protected
    assert "browserCheck" in call("role",None,worker)["execution_guide"]
    for n,changes in enumerate([dict(browserDenied=True),dict(scope="本单不使用本机浏览器"),
                    dict(goal="仅用内置"),dict(browserScopeVerified=False),
                    dict(lines=[dict(web_line,tools=dict(local_browser="allowed",iab="denied"))]),
                    dict(lines=[dict(web_line,tools=dict(local_browser="allowed",chrome="approval_required"))])]):
        assert not fallback("restricted-"+str(n),**changes)["ready"]
    auto = fallback("optional",access=order["access"])
    assert "chromeFallback" in auto["route"]["access"] and "本单不使用" not in auto["prompt"]
    packet = fallback("fallback")
    route = packet["route"]
    assert "chromeFallback" in route["access"] and "browserSource" not in route["access"]
    assert "browserCheck" in packet["prompt"] and "无需另问" in packet["prompt"]
    assert issued not in packet["prompt"] and origin["threadId"] not in packet["prompt"]
    def route_guard(out):
        return call("guard",dict(session_id=main,hook_event_name="PreToolUse",turn_id=out["route"]["mainTurn"],
                    tool_name="mcp__codex_app__send_message_to_thread",tool_input=out["call"]["arguments"]))
    assert not route_guard(packet)
    start(uid(506),uid(503))
    append(worker,"turn_context",turn_id=uid(506),model=model,effort="medium",
           approval_policy="never",sandbox_policy={"type":"danger-full-access"})
    delegate(packet,uid(506))
    assert record(route,uid(506))["recorded"]
    check = dict(action="browserCheck",route=route,sourceTurn=uid(506),browserNeeded=True,
                 browserDenied=False,browserScopeVerified=True,hostAllowed=True,hostGate="clear",
                 revoked=False,previousSubmission="none",browser="chrome",iabState="connection_failed")
    def decision(**changes):
        return call("handoff",dict(check,**changes),worker)

    for state in ("missing","connection_failed","page_unavailable","login_unavailable","feature_unavailable"):
        observed = decision(iabState=state)
        assert observed == dict(allowed=True,next="chrome",window="Codex AI",isolatedTab=True,background=True), observed
    assert decision(iabState="usable")["next"]=="use_iab"
    assert decision(browserNeeded=False)["next"]=="prefer_api"
    assert decision(previousSubmission="possible")["next"]=="verify_result"
    assert decision(previousSubmission="submitted")["next"]=="already_submitted"
    assert decision(previousSubmission="verified_absent")["allowed"]
    for changes in [dict(browser="edge"),dict(browser="safari"),dict(iabState="unknown"),
            dict(hostGate="approval_required"),dict(hostGate="identity_verification"),
            dict(hostAllowed=False),dict(browserDenied=True),dict(browserScopeVerified=False),
            dict(revoked=True),dict(sourceTurn=uid(505)),dict(route=dict(route,source=alternate))]:
        assert not decision(**changes)["allowed"]
    assert not call("handoff",check,main)["allowed"]
    prefs.write_text(prefs.read_text()+"changed")
    assert not decision()["allowed"]
    prefs.write_bytes(protected[0])
    append(worker,"event_msg",type="task_complete",turn_id=uid(506),last_agent_message="step")
    signed_user(main,507,508,"继续原单")
    swapped = fallback("fallback",mainTurn=uid(507),continueFrom=route,
        lines=[dict(allowed_line,tools=dict(local_browser="allowed",iab="denied")),
               dict(good,tools=dict(local_browser="allowed"))])["route"]
    assert swapped["source"]==alternate and swapped["requestId"]==route["requestId"]
    assert swapped["access"]["browserStart"]==uid(503)
    signed_user(worker,506,521,"不要使用本地 Chrome")
    assert not decision()["allowed"]
    signed_user(main,522,523,"仍是同一次委托")
    assert not fallback("fallback",mainTurn=uid(522),continueFrom=route)["ready"]
    before_veto = fallback("pre-veto")
    signed_user(main,509,510,"本任务禁止使用本地 Chrome")
    assert route_guard(before_veto) and not decision()["allowed"]
    assert not fallback("fallback",mainTurn=uid(509),continueFrom=route)["ready"]

    # Direct user request and a second registered project on the same machine.
    start(uid(511),uid(503))
    append(worker,"turn_context",turn_id=uid(511),model=model,effort="medium",
           approval_policy="never",sandbox_policy={"type":"danger-full-access"})
    signed_user(worker,511,512,"查看演示表单")
    direct = dict(check,sourceTurn=uid(511),userMessageId=uid(512),projectId="p")
    del direct["route"]
    assert call("handoff",direct,worker)["allowed"]
    assert not call("handoff",dict(direct,userMessageId=uid(501)),worker)["allowed"]
    saved_registry = registry.read_bytes()
    peer = dict(project="other",project_id="other",root=tmp,main=uid(513),threads={uid(514):"other-worker"})
    registry.write_text(json.dumps(projects+[peer]))
    signed_user(uid(513),515,516,"校对另一个示例")
    append(uid(514),"turn_context",turn_id=uid(525),model=model,effort="medium",
           approval_policy="never",sandbox_policy={"type":"danger-full-access"})
    def peer_plan(task):
        return call("dispatch",dict(order,projectId="other",taskId=task,mainTurn=uid(515),
                     lines=[dict(allowed_line,threadId=uid(514))],access=browser_access),uid(513))
    assert "chromeFallback" in peer_plan("other-project")["route"]["access"]
    revoke = dict(action="revokeChrome",projectId="p",scope="project",kind="userMessage",
                  verified=True,turnId=uid(511),userMessageId=uid(512))
    assert not call("grant",revoke,worker).get("revoked")
    signed_user(main,517,518,"撤销这个项目的 Chrome 条件许可")
    assert call("grant",dict(revoke,turnId=uid(517),userMessageId=uid(518)))["revoked"]
    assert not call("handoff",direct,worker)["allowed"]
    assert peer_plan("still-authorized")["ready"]
    signed_user(main,519,520,"撤销所有项目的 Chrome 条件许可")
    assert call("grant",dict(revoke,scope="all",turnId=uid(519),userMessageId=uid(520)))["revoked"]
    subprocess.run(["python3",str(ROOT/"scripts/sync_codex.py"),"--apply",tmp],
                   cwd=tmp,env=env,check=True,stdout=subprocess.DEVNULL)
    assert not peer_plan("all-revoked")["ready"]
    registry.write_bytes(saved_registry)
    prefs.write_text(saved)
    personal.unlink()
    print("Conditional Chrome routing: personal scope, handoff, live checks, retry, veto, revocation OK")

    # No real scheduler. Use the installed endpoints and an isolated synthetic host.
    from concurrent.futures import ThreadPoolExecutor
    quote = "请在明天 10:40 安排一次演示报表提醒"
    signed_user(main,600,601,quote)
    spec = dict(turnId=uid(600),userMessageId=uid(601),mode="setup",job="demo",
                target=main,zone="Asia/Shanghai",nextAt="2099-08-08T10:40:00+08:00",frequency="once")
    signed_user(main,602,603,"请每天 10:40 定时生成演示报表")
    timed = dict(lines=[dict(line,canSend=True,hostAllowed=True)],mainTurn=uid(600),
                 timing=spec,timePermissionVerified=True,timeDenied=False,timeQuote=quote)
    def prepare(task,**kw):
        return plan(task,**dict(timed,**kw))
    for n,bad in enumerate([dict(timePermissionVerified=False),dict(timeDenied=True),
             dict(timeQuote="未出现在原文的时间"),dict(timing=dict(spec,target=uid(99))),
             dict(timing=dict(spec,userMessageId=user)),dict(timing=dict(spec,frequency="daily")),
             dict(timing=dict(spec,zone="UTC")),dict(timing=dict(spec,nextAt="2001-01-01T10:40:00+08:00")),
             dict(timing=dict(spec,nextAt="2099-08-08T10:40:00")),dict(timing=dict(spec,zone="Bad/Zone"))]):
        assert not prepare("reject-time-"+str(n),**bad)["ready"], bad
    assert not prepare("wrong-clock",timing=dict(spec,nextAt="2099-08-08T11:10:00+08:00"))["ready"]
    unscheduled = plan("no-clock",mainTurn=uid(600),lines=timed["lines"])
    start(uid(699),uid(600))
    assert record(unscheduled["route"],uid(699))["recorded"]
    assert notify(unscheduled["route"],uid(699),brief="我会明早 10:40 给你发日报")["reason"]=="schedule_unconfirmed"
    packet = prepare("demo-report")
    sr = packet["route"]
    assert "scheduleCheck" in packet["prompt"] and packet["afterReceipt"]=="release"
    start(uid(604),uid(600))
    delegate(packet,uid(604))
    accepted = record(sr,uid(604))
    assert accepted["recorded"] and accepted["action"]=="release" and not accepted["wait"]
    assert not accepted["scheduleConfirmed"]
    append(main,"event_msg",type="task_started",turn_id=uid(605))
    closed = call("role",None,main,"--close",uid(605))
    assert closed["action"]=="release" and not closed["wait"] and not closed["scheduleConfirmed"]
    query = dict(route=sr,sourceTurn=uid(604),timePermissionVerified=True,revoked=False,
                 hostAllowed=True,timeDenied=False)
    def schedule(actor=worker, **kw):
        return call("handoff",dict(dict(query,action="scheduleCheck",stage="inventory",
                    complete=True,matches=[],createAllowed=True),**kw),actor)
    example = dict(id="scheduled-example",active=True,independent=True,verified=True,
                   **{k:spec[k] for k in ("target","job","zone","frequency","nextAt")})
    assert not schedule(main,action="scheduleStatus")["confirmed"]
    assert notify(sr,uid(604))["reason"]=="schedule_unconfirmed"
    for bad in [dict(complete=False),dict(matches=None),dict(matches=[example,example]),
                dict(matches=[dict(example,active=False)]),dict(matches=[dict(example,verified=False)]),
                dict(matches=[dict(example,id="")]),dict(matches=[dict(example,target=worker)]),
                dict(matches=[dict(example,independent=False)]),dict(matches=[dict(example,zone="UTC")]),
                dict(matches=[dict(example,frequency="daily")]),dict(matches=[dict(example,nextAt="wrong")]),
                dict(matches=[dict(example,job="other")]),dict(hostAllowed=False),dict(revoked=True),
                dict(timeDenied=True),dict(createAllowed=False),dict(sourceTurn=uid(611))]:
        res = schedule(**bad)
        assert not res["confirmed"] and res["action"]=="release",res
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _:schedule()["action"],range(2)))==["create_once","release"]
    assert not schedule(stage="readback",createdId="wrong",observed=example)["confirmed"]
    assert not schedule(stage="readback",createdId=example["id"],observed={})["confirmed"]
    assert schedule()["action"]=="release"
    confirmed = schedule(stage="readback",createdId=example["id"],observed=example)
    assert confirmed["confirmed"] and confirmed["method"]=="created"
    assert schedule(main,action="scheduleStatus")["scheduleId"]==example["id"]
    assert not schedule(main,action="scheduleStatus",revoked=True)["confirmed"]
    assert notify(sr,uid(604))["reserved"] and not notify(sr,uid(604))["reserved"]
    assert reported(next(x for x in pending() if x["route"]==sr))
    cycle = dict(spec,frequency="daily",turnId=uid(602),userMessageId=uid(603))
    periodic = prepare("cycle",timing=cycle,repeatVerified=True,mainTurn=uid(602),timeQuote="每天 10:40")
    start(uid(606),uid(602))
    assert record(periodic["route"],uid(606))["recorded"]
    reuse = schedule(route=periodic["route"],sourceTurn=uid(606),matches=[dict(example,frequency="daily")])
    assert reuse["confirmed"] and reuse["method"]=="reuse"

    # Fake the date only in the isolated process. The live CLI cannot override its clock.
    def due(d):
        program = """
from datetime import datetime as Actual
import json,runpy,sys
class Future(Actual):
    @classmethod
    def now(cls, tz=None):
        return Actual(2099,8,9,tzinfo=tz)
h = runpy.run_path(sys.argv[1])
h["TRIGGERS"]["stamp"].__globals__["datetime"] = Future
print(json.dumps(h["handle"](json.load(sys.stdin))))
"""
        raw = subprocess.check_output(["python3","-c",program,str(folder/"handoff.py")],
                   input=json.dumps(d).encode(),cwd=tmp,env=dict(env,CODEX_THREAD_ID=main))
        return json.loads(raw)["claimed"]
    for index,mode in enumerate(["time","either","both","both"]):
        n = 620+index
        details = dict(spec,mode=mode,job=str(n))
        ready_event = {}
        if index==3:
            details["dependencyId"] = "source-ready"
            ready_event = dict(event="dependency",trigger="dependency",eventId="source-ready")
        objective = prepare("trigger-"+str(n),timing=details)
        assignment = objective["route"]
        start(uid(n),uid(600))
        assert record(assignment,uid(n))["recorded"]
        args = dict(query,route=assignment,sourceTurn=uid(n))
        assert schedule(**args,matches=[dict(example,job=str(n),id=str(n))])["confirmed"]
        result = notify(assignment,uid(n),**ready_event)
        assert result["reserved"]
        submission = dict(action="submitted",route=assignment,sourceTurn=uid(n),key=result["key"],
                          isError=False,receipt=dict(threadId=main,turnId=uid(700+n)))
        assert call("receipt",submission,worker)["submitted"]
        tick = dict(args,action="claimTrigger",eventVerified=True,kind="time",target=main,
                    scheduleId=str(n),scheduledAt=spec["nextAt"])
        done = dict(args,action="claimTrigger",eventVerified=True,kind="result",key=result["key"])
        assert not call("handoff",tick)["claimed"]  # too early
        assert not due(dict(tick,scheduleId="other")) and not due(dict(done,key="other"))
        assert not due(dict(tick,revoked=True)) and not due(dict(done,eventVerified=False))
        if mode=="both":
            first_event,second_event = (done,tick) if index==2 else (tick,done)
            assert not due(first_event) and due(second_event)
        elif mode=="time":
            assert not due(done) and due(tick)
        else:
            with ThreadPoolExecutor(2) as pool:
                assert sum(pool.map(due,[tick,done]))==1
        assert not due(tick) and not due(done)
        assert reported(next(x for x in pending() if x["route"]==assignment))
    print("Release and independent schedules: reuse, failure, concurrency, either/both and dedup OK")

    # A later task attached to an existing worker turn needs sender evidence for that specific parent.
    start(uid(51),uid(50))
    extra = plan("extra",mainTurn=uid(52))
    delegate(extra,uid(51))
    assert record(extra["route"],uid(51))["recorded"]
    assert not proof(extra["route"],uid(51))["verified"]
    host_sent(extra,uid(51))
    assert proof(extra["route"],uid(51))["verified"]
    result = notify(extra["route"],uid(51),mainStatus="unavailable")
    assert result["pending"] and not result["reserved"]
    grant["revocations"].append(dict(projectId="p",operations=["return"]))
    config.write_text(json.dumps(grant))
    assert not pending() and not notify(extra["route"],uid(51))["reserved"]
    assert plan("revoked")["route"]["channel"]=="record"

    # Real filesystem failure in an isolated HOME. Never confuse it with missing authorization.
    ledger = base/"dayan-handoffs"
    ledger.rename(base/"saved-ledger")
    ledger.write_text("not a directory")
    assert record(r)["reason"]=="storage_error"
print("PASS: record indexing, conditional native proof, old lookup, scoped outbox and passive delivery")
