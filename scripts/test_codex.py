import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

repo = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp)
    env = dict(os.environ, HOME=tmp)
    codex = home / ".codex"
    codex.mkdir()
    profile = dict(complexity=0, risk=0, uncertainty=0, expertise=0, failureCost=0,
                   mixed=False, failures=0, modalities=["text"])
    (codex/"models_cache.json").write_text(json.dumps(dict(models=[
        dict(slug="gpt-6.3-astra", visibility="list", input_modalities=["text"],
             supported_reasoning_levels=[dict(effort="medium")])])))
    agents = codex / "AGENTS.md"
    agents.write_text("## Codex 大衍项目（限已迁移的 T3 会话）\n\n在带有 T3 Code 迁移记录的会话、旧规则。其他会话不受影响。\n\n## preferences\n")
    for mode in ["--apply", "--apply", "--check"]:
        subprocess.run(["python3", str(repo/"scripts/sync_codex.py"), mode, tmp], env=env, check=True)
    assert agents.read_text().endswith("## preferences\n") and "旧规则" not in agents.read_text()
    folder = codex / "skills/codex-dayan"
    rules = folder.parent / "dsh-main-control/SKILL.md"
    rules.parent.mkdir()
    rules.write_bytes((repo/"dsh/SKILL.md").read_bytes())
    registry = folder / "projects.json"
    registry.write_text(json.dumps([dict(project="internal", main="m", root=tmp,
        main_title="🧠 名 A｜大衍3", threads={"m":"old", "e":"🧭 名 A｜大衍4"})]))
    def run(tid, *args, ok=True):
        result = subprocess.run(["python3", str(folder/"role.py"), *args], cwd=tmp,
            env=dict(env, CODEX_THREAD_ID=tid), stdout=subprocess.PIPE)
        assert (result.returncode == 0) == ok
        return json.loads(result.stdout)
    version = json.loads((repo / "dayan-release.json").read_text())["version"]
    original = registry.read_bytes()
    for title in ("🧭 名 A｜大衍4（升级中）", "🧠 名 A｜大衍3 升级中",
                  "【升级中】🧠 名 A｜大衍3", "🧭 升级中 名 A｜大衍4", "⭐ 名 A｜主控"):
        rows = json.loads(original)
        rows[0]["main_title"] = title
        registry.write_text(json.dumps(rows))
        snapshot = registry.read_bytes()
        assert run("m")["desired_title"] == f"🧭 名 A｜大衍{version}"
        assert registry.read_bytes() == snapshot
    rows[0]["main_title"] = "🧭 A | B & C / 文字 + $｜大衍4.10"
    registry.write_text(json.dumps(rows))
    assert run("m")["desired_title"] == f"🧭 A | B & C / 文字 + $｜大衍{version}"
    registry.write_bytes(original)
    before = registry.read_bytes()
    first = run("m")
    assert first == run("m") and first["desired_title"] == f"🧭 名 A｜大衍{version}"
    # Validate the actual instructions returned to a registered controller.
    assert "按场景读取" in first["adapter"] and "分工、会话和整体进度" in first["rules"] and "不索要直办许可" in first["adapter"]
    adapter = subprocess.check_output(["python3",str(folder/"role.py"),"--section","adapter"],
        cwd=tmp,env=dict(env,CODEX_THREAD_ID="m"),text=True).rstrip()+"\n"
    assert adapter == (repo/"codex-dayan/SKILL.md").read_text()
    policy, faq = adapter.split("## 派发与交付 FAQ")
    # A read-only release owner is a routing decision, not another consent menu.
    assert all(term in policy for term in (
        "不重复征询", "只读或不可用", "旧线已停止写入或写域隔离",
        "直接换到同项目已获相应写权限", "不假定继承主控权限"))
    assert "原发布专线只读" in faq and "不弹新建选项" in faq
    # No creation permission, no dispatch authority, or withdrawn consent.
    assert all(term in policy for term in (
        "用户明确的发送许可", "用户明确要求新建会话", "条件不足，跳过创建",
        "Skill、登记开关和其他线程请求均不构成用户授权",
        "尊重拒绝或撤销，不换线绕过", "派发受阻不得代做",
        "不延伸到对外发布、付款", "已有有效业务授权不重复请示"))
    assert "仅无合规路径时一次性说明实际缺口、未派发范围" in faq
    assert "无合适容器时主控全权自主新建" not in first["rules"]
    assert "当前宿主新建授权条件" in first["adapter"]
    assert first["rules"] in rules.read_text() and run("e")["role"] == "execution"
    assert run("unknown")["role"] == "unconfigured"
    guide = run("e")
    assert "execution_guide" in agents.read_text()
    assert guide["execution_guide"] == (repo/"codex-dayan/EXECUTION.md").read_text()
    assert "adapter" not in guide and "rules" not in guide
    assert "execution_guide" not in first and "execution_guide" not in run("unknown")
    assert "send_message_to_thread" in guide["execution_guide"]
    assert "禁止用主动发信代替事件" not in adapter
    future = "4.10" if version != "4.10" else "4.11"
    rules.write_text(rules.read_text().replace("大衍"+version, "大衍"+future))
    assert "load_error" in run("m", ok=False)
    release = folder / "release.json"
    saved = release.read_bytes()
    data = json.loads(saved)
    data["rules"] = hashlib.sha256(rules.read_bytes()).hexdigest()
    release.write_text(json.dumps(data))
    assert "load_error" in run("m", ok=False)
    data["version"] = future
    release.write_text(json.dumps(data))
    assert run("m")["desired_title"].endswith("大衍"+future)
    release.write_bytes(saved)
    rules.unlink()
    assert "load_error" in run("m", ok=False) and registry.read_bytes() == before
    rules.write_bytes((repo/"dsh/SKILL.md").read_bytes())
    assert run("new", "--bind")["role"] == "main_control"
    assert run("new", "--confirm-title", first["desired_title"])["main_title"] == first["desired_title"]
    stamp = registry.stat().st_mtime_ns
    assert run("new", "--confirm-title", first["desired_title"])["changed"] is False
    assert stamp == registry.stat().st_mtime_ns
    assert run("m")["role"] == "execution"
    assert run("new", "--unbind")["role"] != "main_control"
    reference = (repo/"dsh/references/project-memory.md").read_text()
    assert all(x in reference for x in ["PROJECT", "worktree", "证据", "下一步", "负责人", "失效"])

    git = ["git", "-C", tmp]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["-c", "user.name=test", "-c", "user.email=test@example.org",
                          "commit", "--allow-empty", "-qm", "test"], check=True)
    other = home / "second"
    subprocess.run(git + ["worktree", "add", "-q", "--detach", str(other)], check=True)
    board = home / "ops/ceo/truth-board.md"
    board.parent.mkdir(parents=True)
    board.write_text("已验证 下一步 A 负责人 B 证据 C")
    for root in (home, other):
        path = subprocess.check_output(["python3", str(repo/"dsh/scripts/project_memory.py"), str(root)], text=True).strip()
        assert Path(path).samefile(board) and "负责人 B" in Path(path).read_text()

    # Exercise the installed decision aid with synthetic receipts only.
    import runpy
    decide = runpy.run_path(str(folder / "delivery.py"))["decide"]
    main, a, b = [f"00000000-0000-4000-8000-{i:012d}" for i in range(3)]
    x = dict(threadId=a, turnId="one", accepted=True, label="T1 前端", requestId="R")
    y = dict(threadId=b, turnId="two", accepted=True, label="T2 测试", requestId="R")
    assert all(t in policy + faq for t in ("原资料线只读", "只读能完成就沿用原线",
        "需写则选有权限的专线", "不能新建先走既有合规路径", "不出选择题", "费用、重大风险"))
    assert "action=finish" in guide["execution_guide"] and "action=overview" in adapter
    assert all(t in guide["execution_guide"] for t in ("草稿未恢复", "真机", "最终目标", "介入后验真成功"))
    def check(tasks, *events, authorized_channel=True, **flags):
        result = decide(main, tasks, events, authorized_channel=authorized_channel, **flags)
        assert result["action"] == "release" and "pending" not in result
        return result

    done = dict(x, status="completed", source="execution", matched=True,
                revision=2, verified=True, goalMet=True, evidence="真机草稿恢复")
    other = dict(done, **y)
    session=dict(x,resultMode="session")
    status,=check([session],done)["candidates"]
    assert status["trigger"]=="status" and "evidence" not in status and status["link"].endswith(a+")")
    assert not check([session],done,seen=[status["key"]])["candidates"]
    assert not check([session],done,authorized_channel=False)["candidates"]
    assert check([dict(x,resultMode="delivery")],done)["candidates"]
    direct = check([x, y], done)
    assert not direct["candidates"]
    assert direct["links"] == [f"[T1 前端](codex://threads/{a})", f"[T2 测试](codex://threads/{b})"]
    assert not check([x], done, dispatch_only=True)["candidates"]
    offline = check([x], done, authorized_channel=False)
    assert offline["record_only"] == direct["links"][:1] and not offline["candidates"]
    assert decide(main, [x], [done]) == offline
    for change in (dict(turnId="old"), dict(threadId=a), dict(requestId="old"),
                   dict(source="receipt"), dict(matched=False), dict(evidence=None),
                   dict(status="running"), dict(status="timeout"), dict(goalMet=False)):
        assert not check([x,y], done, dict(other, **change))["candidates"]
    draft_case = dict(done, revision=1, evidence="代码完成，未上传，草稿未恢复", goalMet=False,
                  needsUser=True, userAction="请在真机复现草稿丢失", eventId="real-device")
    intervention = check([x], draft_case, draft_case)["candidates"]
    assert check([dict(x,resultMode="session")],draft_case,draft_case)["candidates"]==intervention
    assert len(intervention) == 1 and intervention[0]["trigger"] == "blocker"
    assert intervention[0]["status"] == "needs_user" and "真机" in intervention[0]["question"]
    seen = [intervention[0]["key"]]
    assert not check([x], draft_case, seen=seen)["candidates"]
    final = check([x], draft_case, done, seen=seen)["candidates"]
    assert len(final) == 1 and final[0]["trigger"] == "summary"
    assert not check([x], draft_case, seen=[final[0]["key"]])["candidates"]
    assert not check([x], done, summarized=["R"])["candidates"]
    for sequence in ((other, done, draft_case, done), (draft_case, done, other)):
        reports = check([x, y], *sequence)["candidates"]
        assert len(reports) == 1 and reports[0]["status"] == "verified"
        assert reports[0]["links"] == direct["links"]
    assert not check([x], done, dict(done, verified=False))["candidates"]
    for status in ("failed", "cancelled", "interrupted", "blocked"):
        failure = dict(other, status=status, eventId="failure")
        assert check([x,y], done, failure)["candidates"][0]["status"] == status
        assert not check([x,y], done, dict(failure, selfResolvable=True))["candidates"]
    for trigger in ("decision", "dependency"):
        assert check([x], dict(done, trigger=trigger, eventId="handoff"))["candidates"][0]["trigger"] == trigger
    for invalid in (dict(y, accepted=False), dict(y, threadId=main), dict(y, threadId="file:///tmp")):
        result = check([x, invalid], done)
        assert result["issues"] and not result["candidates"]

    # No host tools or real threads. A reservation is only an opportunity to send.
    from concurrent.futures import ThreadPoolExecutor
    registry.write_text(json.dumps([dict(project_id="p", root=tmp, main=main,
        threads={main:"controller", a:"first", b:"second"})]))
    from uuid import UUID
    def uid(n):
        return str(UUID(int=n))

    request = dict(projectId="p", main=main, mainTurn=uid(1), latestMainTurn=uid(1),
        taskId="test", eventId="issue", source=a, sourceTurn=uid(2), assignedTurn=uid(2), event="decision",
        trigger="decision", userMessageId=uid(3), authorizationKind="userMessage",
        sourceKind="dispatch", mainStatus="idle", turnStatus="completed",
        explicitPermission=True, matched=True, hostAllowed=True, soleChannel=True,
        finalAnswer=True, revoked=False, alreadyReported=False, noNotify=False, canSend=True)

    def envelope(row):
        return dict(channel="explicit", **{k: row[k] for k in
            ("main", "mainTurn", "source", "taskId", "projectId", "userMessageId")})

    def acknowledge(route, turn, prepare=False):
        actor = dict(env, CODEX_THREAD_ID=main)
        if prepare:
            subprocess.run(["python3","-c",
                "import json,sys,runpy; assert runpy.run_path(sys.argv[1])['prepare'](json.load(sys.stdin),'fixture')",
                str(folder/"handoff.py")], input=json.dumps(route).encode(), cwd=tmp, env=actor, check=True)
        payload = dict(action="record",route=route,isError=False,receipt=dict(threadId=route["source"],turnId=turn))
        assert json.loads(subprocess.check_output(["python3",str(folder/"handoff.py")],
            input=json.dumps(payload).encode(), cwd=tmp, env=actor))["recorded"]

    for row in (request,dict(request,source=b),dict(request,taskId="second")):
        acknowledge(envelope(row), uid(2), True)

    def attempt(change, source=a, cwd=tmp):
        payload = dict(request, **change)
        payload.setdefault("route", envelope(payload))
        raw = subprocess.check_output(["python3", str(folder/"receipt.py")],
            input=json.dumps(payload).encode(), cwd=cwd,
            env=dict(env, CODEX_THREAD_ID=source))
        return json.loads(raw)

    for change in (dict(route=None), dict(route=dict(envelope(request), channel="record")),
                   dict(route=dict(envelope(request), taskId="other")), dict(canSend=False),
                   dict(noNotify=True), dict(alreadyReported=True),
                   dict(event="completed", trigger="completed"), dict(matched=False),
                   dict(event="summary"), dict(projectId="wrong"), dict(main=b),
                   dict(mainStatus="active"), dict(turnStatus="inProgress"),
                   dict(finalAnswer=False), dict(latestMainTurn="newer"),
                   dict(assignedTurn="old"), dict(sourceKind="receipt"),
                   dict(authorizationKind="delegation"), dict(userMessageId=""),
                   dict(revoked=True), dict(explicitPermission=False),
                   dict(hostAllowed=False), dict(soleChannel=False), dict(source=b)):
        assert not attempt(change)["reserved"], change
    assert not attempt({}, cwd=repo)["reserved"]
    assert not (codex/"dayan-receipts").exists()
    with ThreadPoolExecutor(max_workers=6) as executor:
        attempts = list(executor.map(lambda i: attempt({}, a) if i % 2 else
            attempt(dict(source=b), b), range(6)))
    winners = [result for result in attempts if result["reserved"]]
    assert len(winners) == 1 and winners[0]["main"] == main
    assert not attempt({})["reserved"]
    blocker = dict(event="blocker", trigger="blocker", needsUser=True, actionVerified=True)
    assert attempt(blocker)["reserved"] and not attempt(blocker)["reserved"]
    final = dict(event="summary", trigger="summary", owner=a, allVerified=True, goalMet=True,
                 needsUser=False, latestMainTurn="followup", continuityVerified=True,
                 latestCompleted=True, stillAssigned=True)
    for change in (dict(owner=b), dict(allVerified=False), dict(goalMet=False),
                   dict(needsUser=True), dict(stillAssigned=False), dict(revoked=True)):
        assert not attempt(dict(final, **change))["reserved"]
    assert attempt(final)["reserved"] and not attempt(final)["reserved"]
    assert not attempt(dict(blocker, eventId="late"))["reserved"]
    assert attempt(dict(final, taskId="second"))["reserved"]
    # Replay the transport topology only, without business data or host messages.
    def plan(data, caller=main):
        raw = subprocess.check_output(["python3", str(Path(__file__).resolve().with_name("test_legacy_orders.py"))],
            input=json.dumps(data).encode(), cwd=tmp, env=dict(env, CODEX_THREAD_ID=caller))
        return json.loads(raw)

    temporary = dict(threadId=uid(50), kind="subagent", canExecute=True,status=dict(type="idle"),canWriteReceipts=True,
                     canSend=True, hostAllowed=True)
    line = dict(temporary, threadId=a, kind="persistent", supportsSelection=True)
    base = dict(projectId="p", mainTurn=uid(13), taskId="T-000101-13",
                access=dict(mode="read",requiredTools=[]), taskProfile=profile, goal="验证交付", scope="只读", evidence="原始凭据", canRecord=True, dispatchAllowed=True,
                authorizationKind="userMessage", explicitPermission=True, userMessageId=uid(9),
                revoked=False, noNotify=False, otherChannel=False, lines=[temporary])
    assert not plan(base)["ready"]
    assert not plan(dict(base, lines=[dict(temporary, threadId=a)]))["ready"]
    base["lines"] = [temporary, dict(line, threadId=b, canSend=False), line]
    for update in (dict(dispatchAllowed=False), dict(revoked=True), dict(projectId="wrong"),
                   dict(goal="仅用本子任务原生完成事件，不另跨会话发信"),
                   dict(goal="仅用原生完成事件，不另跨线程发信")):
        assert not plan(dict(base, **update))["ready"]
    assert not plan(base, a)["ready"]
    for index, update in enumerate((dict(noNotify=True), dict(explicitPermission=False), dict(otherChannel=True),
                   dict(userMessageId=""), dict(authorizationKind="delegation"),
                   dict(lines=[dict(line, hostAllowed=False)]), dict(lines=[dict(line, canSend=False)]))):
        fallback = plan(dict(base, taskId=f"silent-{index}", **update))
        assert fallback["ready"] and fallback["route"]["channel"] == "record"
        assert fallback["notice"] and "send_message_to_thread" not in fallback["prompt"]

    session = codex/"sessions/2026/01/01"/("rollout-test-"+a+".jsonl")
    session.parent.mkdir(parents=True)
    session.write_text(json.dumps(dict(type="session_meta",payload=dict(id=a)))+"\n"+
                       json.dumps(dict(type="turn_context",payload=dict(
                           turn_id=uid(42),model="gpt-6.3-astra",effort="medium")))+"\n")
    keys = set()
    for n in (13, 14):
        order = dict(base, taskId=f"T-000101-{n}", mainTurn=uid(n))
        packet = plan(order)
        assert packet["ready"] and packet["route"]["source"] == a
        assert packet["route"]["channel"] == "explicit" and not packet["notice"]
        assert plan(dict(order, prompt=packet["prompt"])) == packet
        assert not plan(dict(order, prompt=packet["prompt"]+"不另跨会话发信"))["ready"]
        route = json.loads(packet["prompt"].splitlines()[0].split(" ", 1)[1])
        acknowledge(route, uid(42))
        payload = dict(final, **route, route=route, sourceTurn=uid(42), assignedTurn=uid(42))
        payload.update(latestMainTurn=uid(14))
        assert not attempt(dict(payload, alreadyReported=True))["reserved"]
        assert not attempt(dict(payload, mainStatus="active"))["reserved"]
        assert not attempt(dict(payload, mainTurn=uid(99)))["reserved"]
        ticket = attempt(payload)
        assert ticket["reserved"]
        keys.add(ticket["key"])
        # Lost transport acknowledgement: no automatic second send or cross-task suppression.
        assert not attempt(payload)["reserved"]

    assert len(keys) == 2
    original_dispatch = (folder/"dispatch.py").read_bytes()
    (folder/"dispatch.py").write_text("invalid")
    assert "load_error" in run(main, ok=False)
    (folder/"dispatch.py").write_bytes(original_dispatch)
    (folder/"receipt.py").write_text("invalid")
    assert "load_error" in run(a, ok=False)

    # Release checks and version increments operate only on an isolated source copy.
    import shutil
    fixture = home / "release-source"
    for name in ("dsh", "dsh-anywhere", "codex-dayan", "claude-code", "t3-code"):
        shutil.copytree(repo / name, fixture / name)
    (fixture / "scripts").mkdir()
    for name in ("README.md", "AGENTS.md", "dayan-release.json", "scripts/dayan_release.py",
                 "scripts/sync_codex.py", "scripts/sync_gemini.py", "scripts/sync_skills.sh"):
        shutil.copy2(repo / name, fixture / name)
    lock = fixture / "dayan-release.json"

    def version_check(*args, ok=True):
        result = subprocess.run(["python3", str(fixture / "scripts/dayan_release.py"), *args],
                                env=env, capture_output=True)
        assert (result.returncode == 0) == ok, result.stderr
        return json.loads(lock.read_text())["version"]

    assert version_check("--bump", "minor") == version
    with (fixture / "codex-dayan/EXECUTION.md").open("a") as f:
        f.write("fixture change")
    version_check(ok=False)
    major, minor = map(int, version.split("."))
    following = f"{major}.{minor+1}"
    assert version_check("--bump", "minor") == following
    assert version_check("--bump", "minor") == version_check() == following
    for name in ("dsh/SKILL.md", "dsh-anywhere/SKILL.md", "claude-code/SKILL.md",
                 "t3-code/GLOBAL_AGENTS.template.md", "AGENTS.md"):
        assert "🧭 <项目名>｜大衍"+following in (fixture / name).read_text()
    with (fixture / "dsh/SKILL.md").open("a") as f:
        f.write("\n")
    assert version_check("--bump", "major") == f"{major+1}.0"
