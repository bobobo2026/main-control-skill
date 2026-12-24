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
    original = registry.read_bytes()
    for title in ("🧭 名 A｜大衍4（升级中）", "🧠 名 A｜大衍3 升级中",
                  "【升级中】🧠 名 A｜大衍3", "🧭 升级中 名 A｜大衍4", "⭐ 名 A｜主控"):
        rows = json.loads(original)
        rows[0]["main_title"] = title
        registry.write_text(json.dumps(rows))
        snapshot = registry.read_bytes()
        assert run("m")["desired_title"] == "🧭 名 A｜大衍4"
        assert registry.read_bytes() == snapshot
    registry.write_bytes(original)
    before = registry.read_bytes()
    first = run("m")
    assert first == run("m") and first["desired_title"] == "🧭 名 A｜大衍4"
    assert first["rules"] == rules.read_text() and run("e")["role"] == "execution"
    assert run("unknown")["role"] == "unconfigured"
    rules.write_text(rules.read_text().replace("大衍4", "大衍5"))
    assert "load_error" in run("m", ok=False)
    release = folder / "release.json"
    saved = release.read_bytes()
    data = json.loads(saved)
    data["rules"] = hashlib.sha256(rules.read_bytes()).hexdigest()
    release.write_text(json.dumps(data))
    assert run("m")["desired_title"].endswith("大衍5")
    release.write_bytes(saved)
    rules.unlink()
    assert "load_error" in run("m", ok=False) and registry.read_bytes() == before
    rules.write_bytes((repo/"dsh/SKILL.md").read_bytes())
    assert run("new", "--bind")["role"] == "main_control"
    assert run("new", "--confirm-title", first["desired_title"])["main_title"] == first["desired_title"]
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
    x = dict(threadId=a, turnId="one", accepted=True, label="前端")
    y = dict(threadId=b, turnId="two", accepted=True, label="测试")
    done = dict(x, status="completed", verified=True)
    other_done = dict(y, status="completed", verified=True)
    def check(events, action, tasks=(x, y), **flags):
        result = decide(main, tasks, events, **flags)
        assert result["action"] == action, result
        return result
    partial = check([done, done, dict(other_done, turnId="old"), dict(y, status="running"),
                     dict(y, status="timeout")], "wait")
    assert partial["pending"] == [b]
    assert partial["links"] == [f"[前端](codex://threads/{a})", f"[测试](codex://threads/{b})"]
    assert check([], "wait", [x, dict(x, label="文案")])["links"] == [f"[前端、文案](codex://threads/{a})"]
    both = [other_done, done, done]
    check(both, "deliver")
    check(both, "silent", notified=True)
    check([], "silent", dispatch_only=True)
    check([], "fallback", supported=False)
    check([done, dict(other_done, verified=False)], "incomplete")
    for status in ("failed", "interrupted", "cancelled"):
        check([done, dict(y, status=status), other_done], "incomplete")
    blocked = [dict(y, status="blocked")]
    assert check(blocked * 2, "attention")["blocks"] == [[b, "two"]]
    check(blocked, "wait", reported_blocks=[[b, "two"]])
    check(both, "wait", [x, dict(y, turnId="retry")])
    check([done], "incomplete", [x, dict(y, turnId=None)])
    for invalid in (dict(y, accepted=False), dict(y, threadId=main), dict(y, threadId="file:///tmp")):
        assert len(check(both, "incomplete", [x, invalid])["links"]) == 1
    check([done, *blocked], "silent", reported_blocks=[[b, "two"]])
    check([done, other_done, dict(y, status="failed")], "incomplete")
    check([done, dict(y, status="completed")], "incomplete")
    check([done], "wait", [x, dict(x, turnId="later")])
    check([], "fallback", [])
