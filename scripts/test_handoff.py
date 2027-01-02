"""Exercise both sides of the local protocol. All identities and records are fictitious."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
main, worker, wrong, parent, turn, user, other = [str(UUID(int=n)) for n in range(1, 8)]
profile = dict(complexity=0, risk=0, uncertainty=0, expertise=0, failureCost=0,
               mixed=False, failures=0, modalities=["text"])
line = dict(threadId=worker, kind="persistent", supportsSelection=True, canExecute=True,status=dict(type="idle"),canWriteReceipts=True,
            canSend=True, hostAllowed=True)
order = dict(projectId="test", taskId="check", mainTurn=parent, userMessageId=user, lines=[line],
             access=dict(mode="read",requiredTools=[]), taskProfile=profile, goal="核实发布条件", scope="脱敏样本", evidence="业务证据",
             canRecord=True, explicitPermission=True, authorizationKind="userMessage",
             dispatchAllowed=True, revoked=False, noNotify=False, otherChannel=False)

with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp) / ".codex"
    folder = home / "skills/codex-dayan"
    env = dict(os.environ, HOME=tmp)
    subprocess.run(["python3", str(ROOT/"scripts/sync_codex.py"), "--apply", tmp],
                   cwd=tmp, env=env, check=True, stdout=subprocess.DEVNULL)
    (folder/"projects.json").write_text(json.dumps([dict(project_id="test",root=tmp,main=main,
        threads={worker:"worker",wrong:"second"})]))
    (home/"models_cache.json").write_text(json.dumps(dict(models=[
        dict(slug="gpt-6.3-astra", visibility="list", input_modalities=["text"],
             supported_reasoning_levels=[dict(effort="medium")])])))

    def call(data, actor=main, name="handoff"):
        raw = subprocess.check_output(["python3", str(Path(__file__).resolve().with_name("test_legacy_orders.py") if name=="dispatch" else folder/(name+".py"))],
            cwd=tmp, env=dict(env, CODEX_THREAD_ID=actor), input=json.dumps(data).encode())
        return json.loads(raw)

    def plan(**values):
        return call(dict(order, **values), name="dispatch")

    def proof(route, actor=worker, actual=turn):
        return call(dict(action="proof", route=route, sourceTurn=actual), actor)["verified"]

    def record(route, actual=turn, actor=main, target=worker, fail=False):
        return call(dict(action="record", route=route, receipt=dict(threadId=target,turnId=actual),
                         isError=fail), actor)["recorded"]

    def reserve(route, **updates):
        payload = dict(route, route=route, sourceTurn=turn, event="summary", trigger="summary",
            owner=worker, sourceKind="dispatch", latestMainTurn=route["mainTurn"],
            authorizationKind="userMessage", mainStatus="idle", turnStatus="completed",
            explicitPermission=True, matched=True, hostAllowed=True, soleChannel=True, goalMet=True,
            allVerified=True, needsUser=False, finalAnswer=True, revoked=False,
            alreadyReported=False, noNotify=False, canSend=True)
        return call(dict(payload, **updates), worker, "receipt")["reserved"]

    def lookup(**updates):
        return call(dict(action="lookup", projectId="test", **updates))

    packet = plan()
    route = packet["route"]
    assert route["channel"] == "explicit" and not lookup()["found"]
    offline = plan(taskId="offline",canRecord=False)
    assert offline["notice"] and offline["route"]["channel"] == "record"
    assert not record(route, actor=worker) and not record(route, target=wrong)
    assert not record(route, actual=None) and not record(route, fail=True)
    assert not record(dict(route, mainTurn=other)) and not proof(route)
    assert not reserve(route, assignedTurn=turn)  # Self-assertion is not a receipt.
    assert not proof(dict(route, projectId="foreign"))
    # read_thread preview omits response and sometimes arguments.
    for preview in (dict(status="completed"), dict(status="completed", arguments=packet["call"]["arguments"])):
        assert "turnId" not in preview and not reserve(route, assignedTurn=preview.get("turnId"))
    path = home/"sessions/2026/01/01"/("rollout-fixture-"+worker+".jsonl")
    path.parent.mkdir(parents=True)
    def write_native(prompt, sender=main, base=parent, kind="delegation", end=None, partial=False,
                     model="gpt-6.3-astra", effort="medium", observed_turn=turn):
        raw = (f"<codex_delegation>\n  <source_thread_id>{sender}</source_thread_id>\n  <input>"
               + prompt + "</input>\n</codex_delegation>")
        item = dict(type="FunctionCallOutput", kind=kind, namespace="codex_app",
                    name="send_message_to_thread", output=raw)
        start = dict(type="task_started",turn_id=turn,turn_attribution=dict(
                     turn_id=turn,parent_turn_id=base,turn_trigger="app_tool_send_message"))
        message = dict(type="item_completed",thread_id=worker,turn_id=turn,item=item)
        rows = [dict(type="session_meta",payload=dict(id=worker)),
                dict(type="event_msg",payload=start),
                dict(type="turn_context",payload=dict(turn_id=observed_turn,model=model,effort=effort)),
                dict(type="event_msg",payload=message)]
        if end:
            rows.append(dict(type="event_msg",payload=end))
        path.write_text("".join(json.dumps(r)+"\n" for r in rows) + ("{" if partial else ""))

    prompt = packet["prompt"]
    for kw in [dict(sender=wrong), dict(base=other), dict(kind="userMessage"),dict(partial=True),
               dict(end=dict(type="task_started",turn_id=other)), dict(end=dict(type="task_complete",turn_id=turn))]:
        write_native(prompt, **kw)
        assert not proof(route), kw
    for bad in (prompt[:120], prompt.replace("脱敏样本", "伪造"), "引用 "+prompt):
        write_native(bad)
        assert not proof(route)
    write_native(prompt)
    assert not proof(route, actor=main)
    assert not proof(route, actor=wrong) and not proof(route, actual=other)
    assert not proof(dict(route,taskId="other"))
    assert proof(route) and not lookup(taskId="check")["recorded"]  # executor arrives first
    assert not record(route,actual=other)
    assert record(route) and record(route) and lookup(taskId="check")["recorded"]
    assert not plan()["ready"] and not proof(route, actual=other)
    assert not reserve(route, mainStatus="active") and not reserve(route, revoked=True)
    assert not reserve(route, noNotify=True) and not reserve(route, assignedTurn=other)
    assert not reserve(route, latestMainTurn=other)
    # Same execution turn, another assignment, different parent. Need an exact sender receipt.
    second = plan(taskId="second", mainTurn=other)["route"]
    assert not proof(second)
    assert record(second) and proof(second)
    assert lookup()["route"] == second and lookup(taskId="check")["route"] == route
    assert reserve(second) and not reserve(second)
    told = dict(action="reported", route=second, event="summary", sourceTurn=turn, confirmed=True)
    counter = iter(range(800,850))
    def visible(data):
        ref=call(dict(data,action="visibleRef"))["visibleRef"]
        actual=str(UUID(int=next(counter)))
        f=path.with_name(path.name.replace(worker,main))
        if not f.exists():
            f.write_text(json.dumps(dict(type="session_meta",payload=dict(id=main)))+"\n")
        with f.open("a") as stream:
            print(json.dumps(dict(type="event_msg",payload=dict(type="task_complete",turn_id=actual,
                        last_agent_message="verified fixture 〔"+ref+"〕"))),file=stream)
        return call(dict(data,visibleTurn=actual,quote="verified fixture"))
    assert not call(told)["reported"] and visible(told)["reported"]
    assert lookup()["taskId"]=="offline" and not lookup()["found"]
    assert lookup(taskId="check")["route"] == route
    # 10:00: progress query. Do not enumerate projects, re-dispatch, or infer publishability.
    assert not lookup(taskId="check")["nextRead"]
    directed = lookup(taskId="check",gap=True)["nextRead"]
    assert directed == dict(threadId=worker,turnLimit=1,itemLimit=12)
    assert not lookup(taskId="check",gap=True,reads=1)["nextRead"]
    assert lookup(taskId="check",gap=True,reads=1,itemCursor="next")["nextRead"] == dict(directed,itemCursor="next")
    assert not lookup(taskId="check",gap=True,reads=2,itemCursor="next")["nextRead"]
    decide = runpy.run_path(str(folder/"delivery.py"))["decide"]
    task = dict(threadId=worker,turnId=turn,requestId="check")
    def events(*rows, **kwargs):
        return decide(main,[dict(task,label="发布条件",accepted=True)],rows,
                      authorized_channel=True,**kwargs)["candidates"]
    made = dict(task,source="execution",matched=True,status="completed",revision=1,
                verified=True,goalMet=False,evidence="10:00 视频已完成，发布条件未核实")
    assert not events(made)
    unknown = dict(made,revision=2,status="unverifiable",eventId="account",
                   evidence="10:08:00 账号状态无法核实，不能确认可发布")
    report, = events(made,unknown)
    assert report["trigger"] == "blocker" and report["evidence"] == unknown["evidence"]
    assert not events(dict(unknown,selfResolvable=True))
    assert not events(unknown,seen=[report["key"]])
    problem = dict(trigger="blocker",event="blocker",eventId="account")
    assert reserve(route, **problem) and not reserve(route, **problem)
    assert reserve(route) and not reserve(route)
    correction = dict(unknown,correctionVerified=True,eventId="correction",evidence="此前结论缺证")
    assert events(correction,summarized=["check"])[0]["trigger"] == "blocker"
    assert not events(unknown,summarized=["check"])
    fix = dict(problem,correctionVerified=True,eventId="correction",evidence="此前结论缺证")
    assert reserve(route, **fix) and not reserve(route, **fix)
    # Already answered when asked, before a delayed worker attempts a receipt.
    answered = plan(taskId="answered")["route"]
    assert record(answered)
    assert visible(dict(told, route=answered, **problem))["reported"]
    assert not reserve(answered, **problem) and reserve(answered)
    closed = plan(taskId="closed")["route"]
    assert record(closed) and visible(dict(told,route=closed))["reported"]
    assert not reserve(closed)
    race = plan(taskId="race")
    write_native(race["prompt"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(fn,race["route"]) for fn in (proof,record)]
        assert all(r.result() for r in results)
    assert lookup()["recorded"]
    # Transport success does not bypass a lower actual model or missing turn evidence.
    actual = plan(taskId="actual")
    request = actual["route"]
    assert record(request)
    probe = dict(action="verifyTurn",route=request,sourceTurn=turn)
    for change, expected in [(dict(model="gpt-6.2-astra"), "mismatch"),
                             (dict(model="gpt-6.2-sol"), "mismatch"),
                             (dict(effort="low"), "mismatch"),
                             (dict(effort=None), "unverified"),
                             (dict(observed_turn=other), "unverified")]:
        write_native(actual["prompt"], **change)
        assert call(probe,worker)["status"] == expected
        assert not reserve(request)
    assert reserve(request, event="blocker",trigger="blocker",eventId="model")
    write_native(actual["prompt"])
    assert call(probe,worker)["status"] == "matched"
    assert reserve(request)
    # 4.7 in flight, no preflight ledger. Require matching typed event, not a pasted envelope.
    legacy = dict(route,taskId="legacy")
    for field in ("handoff", "model", "thinking", "requestId"):
        legacy.pop(field)
    old = prompt.partition("\n")[2].rsplit("\n",1)[0] + "\n" + runpy.run_path(str(folder/"handoff.py"))["LEGACY_RETURN"]
    write_native("大衍路由 "+json.dumps(legacy)+"\n"+old)
    assert proof(legacy) and reserve(legacy)
    for file in (home/"dayan-handoffs").glob("*.sqlite"):
        assert "脱敏样本".encode() not in file.read_bytes()
    (home/"dayan-handoffs").chmod(0o755)
    failed = plan(taskId="unsafe")
    assert not failed["ready"] and failed["notice"]
    assert not record(route)
print("PASS: signed-in roles, native proof and sender receipt, races, follow-up budget, unknowns and correction")
