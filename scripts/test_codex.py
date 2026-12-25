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
    adapter = first["adapter"]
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
    assert "当前宿主新建授权条件" in first["rules"]
    assert first["rules"] == rules.read_text() and run("e")["role"] == "execution"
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
    relay = dict(y, trigger="dependency")
    done = dict(relay, status="completed", source="execution", matched=True,
                evidence="build", verified=True, question="下一棒？")

    def check(tasks, *events, authorized_channel=True, **flags):
        result = decide(main, tasks, events, authorized_channel=authorized_channel, **flags)
        assert result["action"] == "release" and "pending" not in result
        return result

    direct = check([x, y], done)
    assert not direct["candidates"] and not direct["record_only"]
    assert direct["links"] == [f"[T1 前端](codex://threads/{a})", f"[T2 测试](codex://threads/{b})"]
    assert not check([x, relay])["candidates"]
    assert not check([relay], done, dispatch_only=True)["candidates"]
    offline = check([relay], done, authorized_channel=False)
    assert offline["record_only"] == direct["links"][1:] and not offline["candidates"]
    assert decide(main, [relay], [done]) == offline
    for change in (dict(turnId="old"), dict(threadId=a), dict(requestId="old"),
                   dict(source="receipt"), dict(matched=False), dict(trigger="summary"),
                   dict(status="running"), dict(status="timeout")):
        assert not check([relay], dict(done, **change))["candidates"]
    once = check([x, relay], done, done)["candidates"]
    assert len(once) == 1 and once[0]["status"] == "verified"
    assert once[0]["link"] == direct["links"][1] and once[0]["question"] == done["question"]
    assert not check([relay], done, seen=[once[0]["key"]])["candidates"]
    for trigger in ("summary", "decision", "dependency", "blocker"):
        task = dict(relay, trigger=trigger)
        failed = dict(done, trigger=trigger, status="failed")
        assert check([task], failed, done)["candidates"][0]["status"] == "failed"
        assert check([task], dict(failed, status="blocked"))["candidates"][0]["status"] == "blocked"
    assert check([relay], dict(done, evidence=None))["candidates"][0]["status"] == "unverified"
    assert check([dict(relay, turnId=None)], done)["record_only"]
    for invalid in (dict(y, accepted=False), dict(y, threadId=main), dict(y, threadId="file:///tmp")):
        result = check([x, invalid], done)
        assert result["issues"] and result["links"] == direct["links"][:1]
    summaries = [dict(t, trigger="summary") for t in (x, y)]
    receipts = [dict(done, **t) for t in summaries]
    assert len(check(summaries, *receipts)["candidates"]) == 1
    assert not check(summaries, *receipts, summarized=["R"])["candidates"]
    assert not check([dict(y, trigger="blocker")], dict(done, trigger="blocker"))["candidates"]

    # No host tools or real threads. A reservation is only an opportunity to send.
    from concurrent.futures import ThreadPoolExecutor
    registry.write_text(json.dumps([dict(project_id="p", root=tmp, main=main,
        threads={main:"controller", a:"first", b:"second"})]))
    request = dict(projectId="p", main=main, mainTurn="d", latestMainTurn="d",
        taskId="test", source=a, sourceTurn="e", assignedTurn="e", event="decision",
        trigger="decision", userMessageId="u", authorizationKind="userMessage",
        sourceKind="dispatch", mainStatus="idle", turnStatus="completed",
        explicitPermission=True, matched=True, hostAllowed=True, soleChannel=True,
        finalAnswer=True, revoked=False)

    def attempt(change, source=a, cwd=tmp):
        raw = subprocess.check_output(["python3", str(folder/"receipt.py")],
            input=json.dumps(dict(request, **change)).encode(), cwd=cwd,
            env=dict(env, CODEX_THREAD_ID=source))
        return json.loads(raw)

    for change in (dict(event="completed", trigger="completed"), dict(matched=False),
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
            attempt(dict(source=b, taskId="sibling"), b), range(6)))
    winners = [result for result in attempts if result["reserved"]]
    assert len(winners) == 1 and winners[0]["main"] == main
    assert not attempt({})["reserved"]
    for trigger in ("blocker", "dependency", "summary"):
        change = dict(mainTurn=trigger, latestMainTurn=trigger, trigger=trigger, event=trigger)
        assert attempt(change)["reserved"] and not attempt(change)["reserved"]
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
