"""Isolated CLI exercise across restarts, registrations and revocation."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from uuid import UUID


def uid(n):
    return str(UUID(int=n))


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    home = root / ".codex"
    folder = home / "skills/codex-dayan"
    repo = Path(__file__).resolve().parents[1]
    env = dict(os.environ, HOME=tmp)
    def sync():
        subprocess.run(["python3", str(repo/"scripts/sync_codex.py"), "--apply", tmp],
                       env=env, check=True, stdout=subprocess.DEVNULL)
    sync()
    profile = dict(complexity=0, risk=0, uncertainty=0, expertise=0, failureCost=0,
                   mixed=False, failures=0, modalities=["text"])
    (home/"models_cache.json").write_text(json.dumps(dict(models=[
        dict(slug="gpt-6.3-astra", visibility="list", input_modalities=["text"],
             supported_reasoning_levels=[dict(effort="medium")])])))
    rules = folder.parent/"dsh-main-control/SKILL.md"
    rules.parent.mkdir()
    rules.write_bytes((repo/"dsh/SKILL.md").read_bytes())
    registry = folder/"projects.json"
    config = home/"dayan-grant.json"
    rows = []
    def call(n, program, data=None, worker=False):
        return json.loads(subprocess.check_output(["python3", str(Path(__file__).resolve().with_name("test_legacy_orders.py") if program=="dispatch" else folder/(program+".py"))],
            cwd=root/str(n), env=dict(env, CODEX_THREAD_ID=uid(n+int(worker))),
            input=json.dumps(data).encode()))

    for n in (10,20):
        (root/str(n)).mkdir()
        rows.append(dict(project_id=str(n), project=str(n), main=uid(n),
                         threads={uid(n+1):"worker"}, root=str(root/str(n))))
        registry.write_text(json.dumps(rows))
        line = dict(threadId=uid(n+1), kind="persistent", supportsSelection=True, canExecute=True,status=dict(type="idle"),canWriteReceipts=True, canSend=True, hostAllowed=True)
        order = dict(projectId=str(n), access=dict(mode="read",requiredTools=[]), taskProfile=profile, goal="test", scope="local", evidence="proof",
                     canRecord=True, dispatchAllowed=True, dispatchHostAllowed=True, revoked=False,
                     userMessageId=uid(3), sourceVerified=True, authorizationKind="standing",
                     explicitPermission=True, noNotify=False, otherChannel=False, lines=[line],
                     mainTurn=uid(4), taskId="first")
        if n == 10:
            assert not config.exists() and not call(n,"dispatch",order)["ready"]
            config.write_text(json.dumps(dict(version=1, uid=os.getuid(), scope="registered-project-local",
                operations=["create","dispatch","return"], revocations=[],
                source=dict(type="userMessage",threadId=uid(10),turnId=uid(2),userMessageId=uid(3),text="fixture"))))
            config.chmod(0o600)
        role = call(n,"role")
        assert role["desired_title"].endswith("大衍"+role["release_version"])
        assert len(role["standingGrant"]["operations"]) == 3
        check = dict(projectId=str(n), action="create", verified=True, denied=False,
                     hostAllowed=True, creationConditionsMet=True, userMessageId=uid(3))
        assert call(n,"grant",check)["allowed"]
        for k in ("hostAllowed","creationConditionsMet","verified"):
            assert not call(n,"grant",dict(check, **{k:False}))["allowed"]
        assert not call(n,"dispatch",dict(order,dispatchHostAllowed=False))["ready"]
        assert not call(n,"dispatch",dict(order,projectId="wrong"))["ready"]
        assert not call(n,"dispatch",dict(order,lines=[dict(line,threadId=uid(31-n))]))["ready"]
        assert call(n,"dispatch",dict(order,noNotify=True))["route"]["channel"] == "record"
        session = home/"sessions/2026/01/01"/("rollout-fixture-"+uid(n+1)+".jsonl")
        session.parent.mkdir(parents=True, exist_ok=True)
        session.write_text(json.dumps(dict(type="session_meta",payload=dict(id=uid(n+1))))+"\n"+
                           json.dumps(dict(type="turn_context",payload=dict(
                               turn_id=uid(8),model="gpt-6.3-astra",effort="medium")))+"\n")
        for i in (5,6,7):
            route = call(n,"dispatch",dict(order,taskId=str(i),mainTurn=uid(i)))["route"]
            assert route["channel"] == "explicit"
            ack = dict(action="record", route=route, isError=False, receipt=dict(threadId=uid(n+1), turnId=uid(8)))
            assert call(n,"handoff",ack)["recorded"]
            pay = dict(route, route=route, sourceKind="dispatch", sourceVerified=True, sourceTurn=uid(8),
                latestMainTurn=uid(i), assignedTurn=uid(8), event="summary", trigger="summary",
                owner=uid(n+1), mainStatus="idle", turnStatus="completed", revoked=False, matched=True,
                explicitPermission=True, hostAllowed=True, soleChannel=True, finalAnswer=True,
                canSend=True, noNotify=False, alreadyReported=False, goalMet=True, allVerified=True, needsUser=False)
            if i < 7:
                assert call(n,"receipt",pay,True)["reserved"]
        revoke = dict(projectId=str(n), action="revoke", kind="userMessage", verified=True,
                      userMessageId=uid(100+n), turnId=uid(200+n), text="fixture revoke",
                      operations=["return"], scope="project")
        assert call(n,"grant",revoke)["revoked"]
        assert not call(n,"receipt",pay,True)["reserved"]
        assert not call(n,"grant",dict(check,action="return",target=uid(n)),True)["allowed"]
        assert call(n,"dispatch",dict(order,taskId="after-revoke"))["route"]["channel"] == "record"
    assert call(20,"grant",dict(revoke,scope="all",operations=["create","dispatch","return"]))["revoked"]
    before = config.read_bytes()
    sync()
    assert config.read_bytes() == before
    for n in (10,20):
        assert call(n,"role")["standingGrant"]["operations"] == []
        assert not call(n,"dispatch",dict(order,projectId=str(n),lines=[dict(line,threadId=uid(n+1))]))["ready"]
