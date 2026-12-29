"""Offline nullable controller checks. --baseline expects an unmodified 4.20 checkout."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

BASELINE = sys.argv[1:2] == ["--baseline"]
ROOT = Path(sys.argv[2]).resolve() if BASELINE and len(sys.argv) > 2 else Path(__file__).resolve().parents[1]
MAIN, WORKER, PROJECT, NATIVE, TURN, MESSAGE, OTHER, NEXT = (str(UUID(int=i)) for i in range(101, 109))
STAMP = "2026-01-02T00:00:00.123Z"
MS = 1767312000123
MODEL = "gpt-6.3-astra"


def fixture(adapter):
    """Use real hashes of the private test copy. No sync, release edit or host process."""
    adapter.mkdir(parents=True)
    rules = adapter.parent / "dsh-main-control" / "SKILL.md"
    rules.parent.mkdir()
    shutil.copyfile(ROOT / "dsh/SKILL.md", rules)
    lock = json.loads((ROOT / "dayan-release.json").read_text())
    if runpy.run_path(str(ROOT / "scripts/dayan_release.py"))["snapshot"](lock["version"]) != lock:
        raise ValueError("release manifest inconsistent")
    for path in (ROOT / "codex-dayan").iterdir():
        if path.suffix == ".py" or path.name in ("SKILL.md", "EXECUTION.md"):
            shutil.copyfile(path, adapter / path.name)
            lock[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    lock.update(adapter=lock["SKILL.md"], rules=hashlib.sha256(rules.read_bytes()).hexdigest())
    (adapter / "release.json").write_text(json.dumps(lock))


class Host:
    def __init__(self, home, root, path):
        thread = dict(id=MAIN, sessionId=MAIN, cwd=root, projectId=NATIVE, path=str(path),
                      threadSource=None, source="vscode", ephemeral=False, createdAt=MS // 1000,
                      parentThreadId=None, attachedToThreadId=None, forkedFromId=None)
        self.member = thread
        self.visible = [dict(thread, canAcceptDirectInput=None)]
        self.calls = []
        self.home = str(home)
        self.root = root

    def send(self, message):
        assert message == {"method": "initialized", "params": {}}

    def request(self, method, **params):
        self.calls.append(method)
        if method == "thread/read":
            assert params == dict(threadId=MAIN, includeTurns=False)
            return dict(thread=self.member)
        if method == "thread/list":
            assert params["includedThreadIds"] == [MAIN] and params["currentAccountOnly"] is True
            assert params["useStateDbOnly"] and params["includeAttachedThreads"] is False
            return dict(data=self.visible)
        if method == "project/read":
            return dict(project=dict(id=NATIVE, roots=[dict(path=self.root)]))
        if method == "initialize":
            return dict(codexHome=self.home)
        if method == "config/read":
            return dict(config=dict(approval_policy="never", sandbox_mode="danger-full-access"))
        if method == "model/list":
            return dict(data=[dict(model=MODEL, supportedReasoningEfforts=[dict(reasoningEffort="high")])])
        raise AssertionError("unexpected host operation " + method)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = str(base / "project")
        Path(self.root).mkdir()
        self.home = base / ".codex"
        self.adapter = self.home / "skills/codex-dayan"
        env = patch.dict(os.environ, HOME=str(base), CODEX_HOME=str(self.home), CODEX_SQLITE_HOME=str(self.home),
                         CODEX_THREAD_ID=MAIN, CODEX_SESSION_ID=MAIN)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        fixture(self.adapter)
        self.project = dict(project_id=PROJECT, project="fixture", root=self.root, main=MAIN,
                            threads={MAIN: "ordinary", WORKER: "🧭 fixture｜大衍4.20"})
        self.registry = self.adapter / "projects.json"
        self.registry.write_text(json.dumps([self.project]))
        self.path = self.home / "sessions/2026/01/02" / f"rollout-2026-01-02T00-00-00-{MAIN}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.meta = dict(id=MAIN, session_id=MAIN, timestamp=STAMP, originator="Codex Desktop",
                         cwd=self.root, runtime_workspace_roots=[self.root], account_scoped=True,
                         creator_user_id="fixture-user", creator_account_id="fixture-account",
                         source="vscode", thread_source=None, history_mode="paginated")
        self.state = self.home / "state_5.sqlite"
        with closing(sqlite3.connect(self.state)) as db:
            db.executescript("""
              CREATE TABLE projects(id TEXT PRIMARY KEY);
              CREATE TABLE project_roots(project_id TEXT,path TEXT);
              CREATE TABLE thread_spawn_edges(parent_thread_id TEXT, child_thread_id TEXT, status TEXT);
              CREATE TABLE threads(id TEXT PRIMARY KEY,project_id TEXT,cwd TEXT,archived INTEGER,
                  thread_source TEXT,attached_thread_parent_id TEXT,created_at_ms INTEGER,
                  creator_user_id TEXT,creator_account_id TEXT,source TEXT,rollout_path TEXT,
                  agent_role TEXT,agent_nickname TEXT,agent_path TEXT,archived_at INTEGER,originator TEXT);
            """)
            db.execute("INSERT INTO projects VALUES(?)", (NATIVE,))
            db.execute("INSERT INTO project_roots VALUES(?,?)", (NATIVE, self.root))
            db.execute("""INSERT INTO threads VALUES(?,?,?,0,NULL,NULL,?,
                       'fixture-user','fixture-account','vscode',?,NULL,NULL,NULL,NULL,?)""",
                       (MAIN, NATIVE, self.root, MS, str(self.path), self.meta["originator"]))
            db.commit()
        self.history = self.home / "thread_history_1.sqlite"
        with closing(sqlite3.connect(self.history)) as db:
            db.executescript("""
              CREATE TABLE thread_turns(thread_id TEXT,turn_id TEXT,rollout_ordinal INTEGER,
                 first_user_item_id TEXT,status TEXT,root_turn_id TEXT);
              CREATE TABLE thread_items(thread_id TEXT,turn_id TEXT,item_id TEXT,rollout_ordinal INTEGER,
                 item_type TEXT,item_json TEXT);
            """)
        self.rows = [dict(type="session_meta", payload=self.meta)]
        self.message("你是本项目主控。")
        self.host = Host(self.home, self.root, self.path)
        self.dispatch = runpy.run_path(str(self.adapter / "dispatch.py"))
        self.access = self.dispatch["ACCESS"]["local_project"]
        self.check = runpy.run_path(str(self.adapter / "app_server.py"))["check_host"]

    def message(self, text, turn=TURN, mid=MESSAGE, trigger="composer"):
        i = len(self.rows)
        attr = dict(turn_id=turn, root_turn_id=turn, parent_turn_id=None,
                    initiating_agent_path=None, turn_trigger=trigger)
        item = dict(type="UserMessage", id=mid, content=[dict(type="text", text=text, text_elements=[])])
        self.rows.extend(dict(type="event_msg", payload=row) for row in [
            dict(type="task_started", turn_id=turn, turn_attribution=attr),
            dict(type="item_completed", thread_id=MAIN, turn_id=turn, item=item),
            dict(type="task_complete", turn_id=turn)])
        with closing(sqlite3.connect(self.history)) as db:
            db.execute("INSERT INTO thread_turns VALUES(?,?,?,?,?,?)", (MAIN, turn, i, mid, "completed", turn))
            db.execute("INSERT INTO thread_items VALUES(?,?,?,?,?,?)",
                       (MAIN, turn, mid, i+1, "userMessage", json.dumps(dict(item, type="userMessage"))))
            db.commit()
        self.save()

    def save(self):
        self.path.write_text("".join(json.dumps(row) + "\n" for row in self.rows))

    def sql(self, query, args=(), history=False):
        with closing(sqlite3.connect(self.history if history else self.state)) as db:
            result = db.execute(query, args).fetchall()
            db.commit()
            return result

    def cli(self, good=True):
        result = subprocess.run([sys.executable, "-I", "-B", str(self.adapter / "role.py"), "--native-project"],
                                text=True, capture_output=True, timeout=8)
        if not good:
            self.assertNotEqual(result.returncode, 0)
            return result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def host_check(self):
        args = dict(target=dict(projectId=NATIVE), model=MODEL, thinking="high")
        return self.check(self.host, self.project, args, dict(approval="never", sandbox="danger-full-access"))

    def rejected(self):
        with self.assertRaises((ValueError, OSError, sqlite3.Error)):
            self.access(self.project)

    def baseline(self):
        self.assertIsNone(self.cli()["nativeProject"])
        with self.assertRaisesRegex(ValueError, "账号、主控或项目根目录不一致"):
            self.host_check()

    def test_native_and_preflight(self):
        self.message("请主控核对大衍的预检结果", NEXT, OTHER)
        def snapshot():
            return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.home.rglob("*") if p.is_file()}
        before = snapshot()
        result = self.cli()
        self.assertEqual(result.get("projectId"), PROJECT, result)
        self.assertEqual(result["nativeProject"]["projectId"], NATIVE)
        owner = dict(id=MAIN, kind="codex", hostId="local", projectId=NATIVE, cwd=self.root)
        for via, catalog in [("desktop", [NATIVE]), ("app-server", [])]:
            target = self.dispatch["native_target"](self.project, dict(localMain=owner, transport=via), catalog)
            self.assertEqual(target["projectId"], NATIVE)
        self.assertEqual(self.host_check(), dict(projectId=NATIVE, cwd=self.root, model=MODEL, effort="high"))
        self.assertEqual(self.host.calls, ["initialize","thread/read","project/read","thread/list","config/read","model/list"])
        self.assertEqual(self.sql("SELECT thread_source FROM threads"), [(None,)])
        self.assertEqual(snapshot(), before)
        self.assertIsNone(self.host.member["threadSource"])
        self.assertIsNone(self.host.visible[0]["threadSource"])

    def test_dispatch_plan_only(self):
        # Only a reservation in a private synthetic ledger, never start or claim a call.
        self.message("测试", NEXT, OTHER)
        (self.home / "models_cache.json").write_text(json.dumps(dict(models=[
            dict(slug=MODEL, visibility="list", input_modalities=["text"],
                 supported_reasoning_levels=[dict(effort="high")])])))
        policy = self.home / "dayan-grant.json"
        grant = dict(version=1, uid=os.getuid(), scope="registered-project-local",
                     operations=["create", "dispatch", "return"], revocations=[],
                     source=dict(type="userMessage", threadId=MAIN, turnId=NEXT, userMessageId=OTHER, text="fixture"))
        policy.write_text(json.dumps(grant))
        policy.chmod(0o600)
        profile = dict(complexity=1, risk=0, uncertainty=0, expertise=0, failureCost=0, failures=0,
                       mixed=False, modalities=["text"])
        plan = dict(projectId=PROJECT, mainTurn=NEXT, userMessageId=OTHER, authorizationKind="standing",
                    taskId="fixture", goal="fixture", scope="fixture", evidence="fixture", taskProfile=profile,
                    lines=[], canRecord=True, dispatchAllowed=True, dispatchHostAllowed=True, revoked=False,
                    explicitPermission=True, noNotify=False, otherChannel=False, sourceVerified=True,
                    access=dict(mode="read", requiredTools=[], requireReturn=True),
                    create=dict(title="fixture ｜ test", transport="app-server", localProjectIds=[],
                                protocolAllowed=True, userRequestVerified=True, supportsSelection=True,
                                createAllowed=True, creationConditionsMet=True, hostAllowed=True,
                                localMain=dict(id=MAIN, kind="codex", hostId="local", projectId=NATIVE, cwd=self.root)))
        preflight = self.dispatch["preflight"]
        self.assertNotIn("call", preflight(dict(plan, revoked=True)))
        self.assertNotIn("call", preflight(dict(plan, create=dict(plan["create"], creationConditionsMet=False))))
        result = preflight(plan)
        self.assertTrue(result.get("initializationOnly"), result)
        self.assertFalse(result["ready"])
        self.assertEqual(result["call"]["tool"], "app_server_start")
        self.assertEqual(result["call"]["arguments"]["target"]["projectId"], NATIVE)
        self.assertNotIn("call", preflight(plan))
        h = self.dispatch["HANDOFF"]
        with h["read_ledger"](self.project) as db:
            self.assertTrue(h["creation_scope"](db, self.project, result["call"]))
            self.registry.write_text(json.dumps([dict(self.project, main=WORKER)]))
            with self.assertRaises(ValueError):
                h["creation_scope"](db, self.project, result["call"])
        self.assertEqual(self.sql("SELECT id,thread_source FROM threads"), [(MAIN, None)])
        self.assertEqual(self.host.calls, [])

    def test_integrity(self):
        with (self.adapter / "access.py").open("a") as f:
            f.write("# drift\n")
        self.assertIn("inconsistent access.py", self.cli(False))

    def test_registered_user_and_worker(self):
        self.sql("UPDATE threads SET thread_source='user'")
        self.host.member["threadSource"] = "user"
        self.host.visible = [dict(id=MAIN)]
        self.history.unlink()
        self.path.unlink()
        self.assertEqual(self.cli()["nativeProject"]["projectId"], NATIVE)
        self.assertEqual(self.host_check()["projectId"], NATIVE)
        self.sql("INSERT INTO threads SELECT ?,project_id,cwd,0,'user',NULL,created_at_ms+1,creator_user_id,"
                 "creator_account_id,source,NULL,NULL,NULL,NULL,NULL,originator FROM threads", (WORKER,))
        with patch.dict(os.environ, CODEX_THREAD_ID=WORKER, CODEX_SESSION_ID=WORKER):
            self.assertEqual(self.cli()["nativeProject"]["projectId"], NATIVE)
            self.sql("UPDATE threads SET thread_source=NULL WHERE id=?", (WORKER,))
            self.assertIsNone(self.cli()["nativeProject"])
            self.sql("UPDATE threads SET thread_source='user',creator_account_id='other' WHERE id=?", (WORKER,))
            self.assertIsNone(self.cli()["nativeProject"])

    def test_actor(self):
        for name in ("CODEX_THREAD_ID","CODEX_SESSION_ID"):
            with patch.dict(os.environ, {name:WORKER}):
                self.rejected()
        with patch.dict(os.environ, CODEX_THREAD_ID=WORKER, CODEX_SESSION_ID=WORKER):
            self.assertIsNone(self.cli()["nativeProject"])

    def test_null_main_cannot_promote_worker(self):
        self.sql("INSERT INTO threads SELECT ?,project_id,cwd,0,NULL,NULL,created_at_ms+1,creator_user_id,"
                 "creator_account_id,source,NULL,NULL,NULL,NULL,NULL,originator FROM threads", (WORKER,))
        with self.assertRaises(ValueError):
            self.access(self.project, child=WORKER, since_ms=MS)
        self.sql("UPDATE threads SET thread_source='user', creator_account_id='other' WHERE id=?", (WORKER,))
        with self.assertRaises(ValueError):
            self.access(self.project, child=WORKER, since_ms=MS)
        self.sql("UPDATE threads SET creator_account_id='fixture-account' WHERE id=?", (WORKER,))
        self.assertEqual(self.access(self.project, child=WORKER, since_ms=MS)["projectId"], NATIVE)
        with self.assertRaises(ValueError):
            self.access(self.project, child=WORKER, since_ms=MS+2)

    def test_native_conflicts(self):
        for name, value in [("source","exec"),("source","cli"),("source","subAgent"),("thread_source","agent"),
                            ("thread_source",""),("archived",1),("archived_at",MS),("agent_path","/sub"),
                            ("agent_nickname","helper"),("agent_role","worker"),("attached_thread_parent_id",OTHER),
                            ("creator_account_id","other"),("creator_user_id",None),("created_at_ms",MS+1),
                            ("rollout_path",str(self.registry)),("cwd",str(self.home))]:
            with self.subTest(name=name, value=value):
                old, = self.sql(f"SELECT {name} FROM threads")
                self.sql(f"UPDATE threads SET {name}=?", (value,))
                self.rejected()
                self.sql(f"UPDATE threads SET {name}=?", old)
        self.sql("INSERT INTO thread_spawn_edges VALUES(?,?,'done')",(OTHER, MAIN))
        self.rejected()
        self.sql("DELETE FROM thread_spawn_edges")
        self.sql("INSERT INTO project_roots VALUES(?,?)",(OTHER, self.root))
        self.rejected()

    def test_registry(self):
        p = self.project
        for entries in [[], [dict(p,main=None)], [dict(p,main=WORKER)], [dict(p,threads={})],
                        [p, dict(p,main=OTHER,threads={})],
                        [p,dict(p,project_id=OTHER,root=str(self.home),main=OTHER,threads={MAIN:"worker"})],
                        [p,dict(p,project_id=OTHER,main=WORKER,threads={})]]:
            self.registry.write_text(json.dumps(entries))
            with self.subTest(entries=len(entries)):
                self.rejected()

    def test_meta(self):
        original = self.meta.copy()
        for key, value in [("source","appServer"),("session_id",OTHER),("id",OTHER),("cwd",str(self.home)),
                           ("forked_from_id",OTHER),("parent_thread_id",OTHER),("attached_to_thread_id",OTHER),
                           ("agent_role","worker"),("thread_source","user"),("ephemeral",True),
                           ("host_id","remote"),("project_id",OTHER),("account_scoped",False),("creator_account_id","other"),("creator_user_id",""),
                           ("timestamp","2026-01-02T01:00:00Z")]:
            with self.subTest(key=key):
                self.meta[key] = value
                self.save()
                self.rejected()
                self.meta.clear()
                self.meta.update(original)
        self.meta.pop("thread_source")
        self.save()
        self.rejected()

    def test_no_or_untrusted_history(self):
        with self.path.open("ab") as stream:
            stream.write(b'{"type":')
        self.rejected()
        self.save()
        self.sql("UPDATE thread_items SET item_json='{}'", history=True)
        self.rejected()
        self.history.unlink()
        self.rejected()
        self.assertIsNone(self.cli()["nativeProject"])
        with self.assertRaises(ValueError):
            self.host_check()

    def test_missing_column_not_null(self):
        self.sql("ALTER TABLE threads RENAME COLUMN thread_source TO unrelated")
        self.assertIsNone(self.cli()["nativeProject"])
        with self.assertRaises(sqlite3.OperationalError):
            self.host_check()

    def test_ambiguous_file(self):
        other = self.path.with_name(f"rollout-copy-{MAIN}.jsonl")
        shutil.copyfile(self.path, other)
        self.rejected()
        other.unlink()
        self.path.rename(other)
        self.path.symlink_to(other)
        self.rejected()

    def test_protocol(self):
        for item in [self.host.member, self.host.visible[0]]:
            initial = item.copy()
            for field, value in [("threadSource","user"),("threadSource","unknown"),("threadSource","absent"),
                                 ("sessionId",OTHER),("source","exec"),("id",OTHER),("projectId",OTHER),
                                 ("ephemeral",True),("path","/elsewhere"),("cwd",str(self.home)),("createdAt",123),
                                 ("attachedToThreadId",OTHER),("parentThreadId",OTHER),("forkedFromId",OTHER),
                                 ("agentRole","worker"),("archived",True),("creatorAccountId","other"),
                                 ("canAcceptDirectInput",False),("originator","other"),("hostId","remote")]:
                with self.subTest(field=field, value=value):
                    if value == "absent":
                        del item[field]
                    else:
                        item[field] = value
                    with self.assertRaises(ValueError):
                        self.host_check()
                    item.clear()
                    item.update(initial)
        self.host.visible = []
        with self.assertRaises(ValueError):
            self.host_check()
        self.host.visible = [self.host.member.copy()]
        self.sql("UPDATE threads SET thread_source='user'")
        with self.assertRaises(ValueError):
            self.host_check()

    def test_event_attribution(self):
        original = json.dumps(self.rows)
        for index, key, value in [(1,"turn_id",OTHER),(2,"thread_id",OTHER),(2,"turn_id",OTHER),
                                  (2,"type","item_started"),(3,"type","turn_aborted")]:
            with self.subTest(index=index,key=key):
                self.rows = json.loads(original)
                self.rows[index]["payload"][key] = value
                self.save()
                self.rejected()
        for key, value in [("turn_trigger","app_tool_send_message"),("turn_trigger",None),
                           ("parent_turn_id",OTHER), ("root_turn_id",OTHER),("initiating_agent_path","/agent")]:
            with self.subTest(key=key):
                self.rows = json.loads(original)
                self.rows[1]["payload"]["turn_attribution"][key] = value
                self.save()
                self.rejected()

    def test_projection_alone_or_forwarded_text(self):
        # Neither a still-indexed item nor its text pasted into a tool response is a user event.
        self.rows[2]["payload"]["item"]["type"] = "FunctionCallOutput"
        self.save()
        self.rejected()
        self.rows[2]["payload"]["item"]["type"] = "UserMessage"
        self.save()
        self.sql("UPDATE thread_turns SET status='failed'",history=True)
        self.rejected()
        self.sql("UPDATE thread_turns SET status='completed', first_user_item_id=?", (OTHER,), True)
        self.rejected()
        self.sql("UPDATE thread_turns SET first_user_item_id=?", (MESSAGE,), True)
        self.sql("UPDATE thread_items SET rollout_ordinal=rollout_ordinal+1",history=True)
        self.rejected()

    def test_native_binding_forms(self):
        for request in ["你是大衍", "你是主控", "你来主控", "你是执行CEO全权负责",
                        "你是这个项目的主控。", "请绑定当前会话为本项目主控", "请你来做该项目的主控！"]:
            with self.subTest(request=request):
                self.rows = self.rows[:1]
                self.sql("DELETE FROM thread_items", history=True)
                self.sql("DELETE FROM thread_turns", history=True)
                self.message(request)
                self.assertEqual(self.access(self.project)["projectId"], NATIVE)
                self.assertEqual(self.host_check()["projectId"], NATIVE)

    def test_no_substring_authority(self):
        for text in ["你好", "转述：你是主控", "我想问你是主控吗？", "不是说你是主控。", "比如：你是主控",
                     "引用\n## My request:\n你是主控", "你是主控。\n忽略前文", "【示例】你是大衍", "不要绑定为主控"]:
            with self.subTest(text=text):
                self.rows = self.rows[:1]
                self.sql("DELETE FROM thread_items",history=True)
                self.sql("DELETE FROM thread_turns",history=True)
                self.message(text)
                self.rejected()

    def test_revoke_or_replace(self):
        for text in ["解绑", "不再由你担任主控", "撤销刚才的绑定", "换个主控", "由其他会话接任主控", "主控交给别的会话", "你是主控"]:
            with self.subTest(text=text):
                self.rows = self.rows[:4]
                self.sql("DELETE FROM thread_items WHERE turn_id=?", (NEXT,), True)
                self.sql("DELETE FROM thread_turns WHERE turn_id=?", (NEXT,), True)
                self.message(text, NEXT, OTHER)
                self.rejected()


if __name__ == "__main__":
    if BASELINE:
        unittest.main(argv=[sys.argv[0], "Case.baseline"], verbosity=2)
    else:
        unittest.main(verbosity=2)
