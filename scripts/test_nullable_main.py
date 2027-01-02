"""Offline nullable controller checks. --baseline expects an unmodified 4.20 checkout."""
from contextlib import closing, nullcontext
import hashlib
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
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


class Layout:
    """Independent temporary data for CLI and source-level membership checks."""
    def prepare_adapter(self):
        fixture(self.adapter)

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
        self.prepare_adapter()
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
        runpy.run_path(str(Path(__file__).resolve().with_name("test_legacy_orders.py")))["historical"](self.dispatch)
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

class Case(Layout, unittest.TestCase):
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
        with self.assertRaisesRegex(ValueError,"候选核验"):
            preflight(plan)
        self.project["threads"].pop(WORKER)
        self.registry.write_text(json.dumps([self.project]))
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



class SourceLayout(Layout):
    def prepare_adapter(self):
        # Unit tests directly import the modules, with no role.py entrypoint or release.
        self.adapter.mkdir(parents=True)
        for source in (ROOT / "codex-dayan").glob("*.py"):
            shutil.copyfile(source, self.adapter / source.name)


class DesktopUser(SourceLayout):
    """Desktop state-only lists can lose the classification, never the identity."""
    def setUp(self):
        super().setUp()
        self.project["project_id"] = NATIVE
        self.registry.write_text(json.dumps([self.project]))
        self.meta["thread_source"] = "user"
        self.save()
        self.sql("UPDATE threads SET thread_source='user'")
        self.host.member["threadSource"] = "user"
        for view in (self.host.member, self.host.visible[0]):
            view.update(originator="Codex Desktop", canAcceptDirectInput=None)


class ListedUser(DesktopUser, unittest.TestCase):
    def test_list_only_null(self):
        before = {p:p.read_bytes() for p in (self.path, self.state, self.registry)}
        self.assertEqual(self.host_check()["projectId"], NATIVE)
        self.assertEqual(before, {p:p.read_bytes() for p in before})
        self.assertEqual(self.host.calls, ["initialize","thread/read","project/read","thread/list","config/read","model/list"])
        self.assertIsNone(self.host.visible[0]["threadSource"])

    def test_view_conflicts(self):
        for v in (self.host.member, self.host.visible[0]):
            for key, val in (("sessionId",OTHER),("projectId",OTHER),("source","exec"),("agentPath","/x"),
                             ("ephemeral",True),("cwd","/other"),("path","/wrong"),("createdAt",0),
                             ("originator","other"),("archived",True),("attachedToThreadId",OTHER),
                             ("forkedFromId",OTHER),("hostId","remote"),("creatorAccountId","other"),
                             ("creatorUserId","other"),("threadSource","unknown"),("threadSource","agent")):
                with self.subTest(key=key), patch.dict(v, {key:val}), self.assertRaises(ValueError):
                    self.host_check()
        with patch.dict(self.host.member, threadSource=None), self.assertRaises(ValueError):
            self.host_check()
        self.host.visible.append(dict(self.host.visible[0]))
        with self.assertRaises(ValueError):
            self.host_check()

    def test_local_conflicts(self):
        for key, value in (("creator_account_id","different"),("creator_user_id","different"),
                           ("agent_role","worker"),("attached_thread_parent_id",OTHER),("archived",1),
                           ("archived_at",MS),("rollout_path","elsewhere"),("source","cli")):
            old = self.sql("SELECT "+key+" FROM threads")[0][0]
            self.sql("UPDATE threads SET "+key+"=?", (value,))
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.host_check()
            self.sql("UPDATE threads SET "+key+"=?", (old,))
        for key,value in (("thread_source",None),("thread_source","agent"),("forked_from_id",OTHER),
                          ("account_scoped",False),("runtime_workspace_roots",[self.root,"/other"])):
            with patch.dict(self.meta, {key:value}), self.assertRaises(ValueError):
                self.save()
                self.host_check()
        self.save()
        self.registry.write_text(json.dumps([self.project, dict(self.project, main=WORKER)]))
        with self.assertRaises(ValueError):
            self.host_check()
        self.registry.write_text(json.dumps([self.project]))
        self.sql("INSERT INTO project_roots VALUES(?,?)",(OTHER,self.root))
        with self.assertRaises(ValueError):
            self.host_check()


class UnsentFixture(DesktopUser):
    """Fake Desktop metadata and transport. Never start an app-server process."""

    def setUp(self):
        super().setUp()
        self.h = self.dispatch["HANDOFF"]
        self.app = runpy.run_path(str(self.adapter / "app_server.py"))
        self.sql("DELETE FROM thread_turns", history=True)
        self.sql("DELETE FROM thread_items", history=True)
        self.rows = self.rows[:1]
        self.message("以后派发任务统一使用标准速度")
        self.rows.pop()
        self.save()
        self.h["handle"](dict(action="speedPreference", mode="standard", turnId=TURN, projectId=NATIVE,
                              kind="userMessage", verified=True, userMessageId=MESSAGE))
        self.grant = self.home / "dayan-grant.json"
        self.grant.write_text(json.dumps(dict(
            version=1, uid=os.getuid(), scope="registered-project-local",
            operations=["create","dispatch","return"], revocations=[],
            source=dict(type="userMessage", threadId=MAIN, turnId=TURN, userMessageId=MESSAGE, text="fixture"))))
        self.grant.chmod(0o600)
        (self.home / "models_cache.json").write_text(json.dumps(dict(models=[
            dict(slug=MODEL, visibility="list", input_modalities=["text"],
                 supported_reasoning_levels=[dict(effort=e) for e in ("medium","high")])])))
        worker = self.path.with_name(self.path.name.replace(MAIN, WORKER))
        worker.write_text("".join(json.dumps(dict(type=k,payload=v))+"\n" for k,v in [
            ("session_meta",dict(id=WORKER, cwd=self.root)),
            ("event_msg",dict(type="task_started",turn_id=OTHER)),
            ("turn_context",dict(turn_id=OTHER, model=MODEL, effort="medium",
                                 approval_policy="never", sandbox_policy=dict(type="read-only"))),
            ("event_msg",dict(type="task_complete",turn_id=OTHER))]))
        profile = dict(complexity=0,risk=0,uncertainty=0,expertise=0,failureCost=0,failures=0,
                       mixed=False,modalities=["text"])
        line = dict(threadId=WORKER,kind="persistent",hostId="local",status=dict(type="idle"),
                    canExecute=False,supportsSelection=True,supportsSpeed=True)
        self.pre = dict(projectId=NATIVE, mainTurn=TURN, userMessageId=MESSAGE, authorizationKind="standing",
                        taskId="fixture",goal="fixture",scope="fixture",evidence="fixture",taskProfile=profile,
                        lines=self.candidates(line),canRecord=True,dispatchAllowed=True,dispatchHostAllowed=True,revoked=False,
                        explicitPermission=True,noNotify=False,otherChannel=False,sourceVerified=True,
                        access=dict(mode="read",requiredTools=[],requireReturn=True),
                        create=dict(title="fixture ｜ test",transport="app-server",localProjectIds=[],
                                    protocolAllowed=True,userRequestVerified=True,supportsSelection=True,
                                    supportsSpeed=True,createAllowed=True,creationConditionsMet=True,hostAllowed=True,
                                    localMain=dict(id=MAIN,kind="codex",hostId="local",projectId=NATIVE,cwd=self.root)))
        plan = self.dispatch["preflight"](self.pre)
        self.assertTrue(plan.get("initializationOnly"),plan)
        self.old = plan["call"]
        self.assertEqual(self.old["arguments"]["thinking"], "medium")
        self.key = self.h["sha"](self.h["canonical"](self.old))
        self.record("",self.pre,plan)
        failure = self.dispatch["explain_stop"](dict(status="unverified", reason="协议与本机主控来源冲突或缺失",
                                                     recovery="keep_owner"))
        self.record(" --start-local",self.launch(self.old),failure)
        self.rows.extend([dict(type="event_msg",payload=dict(type="task_complete",turn_id=TURN)),
                          dict(type="event_msg",payload=dict(type="task_started",turn_id=NEXT)),
                          dict(type="turn_context",payload=dict(turn_id=NEXT,model=MODEL,effort="high",
                               approval_policy="never",sandbox_policy=dict(type="danger-full-access")))])
        for index,row in enumerate(self.rows):
            row["ordinal"] = index
        self.save()
        self.new = dict(self.pre,mainTurn=NEXT,taskProfile=dict(profile,failures=1),
                        create=dict(self.pre["create"],replaces=self.key))

    def candidates(self, line):
        return [line]

    def launch(self, call):
        return dict(projectId=NATIVE,call=call,sourceVerified=True,hostAllowed=True,creationConditionsMet=True)

    def record(self, flag, data, result, turn=TURN):
        index = len(self.rows)
        cmd = "python3 ~/.codex/skills/codex-dayan/dispatch.py"+flag+" <<'JSON'\n"+json.dumps(data)+"\nJSON"
        argv = ["/bin/zsh","-lc",cmd]
        item = dict(type="CommandExecution",id="exec-"+str(UUID(int=index)),command=argv,
                    cwd=Path(self.root).as_uri(),status="completed",exit_code=0,source="unified_exec_startup",
                    aggregated_output=json.dumps(result))
        self.rows.append(dict(type="event_msg",payload=dict(type="item_completed",thread_id=MAIN,
                                                          turn_id=turn,item=item)))
        view = dict(type="commandExecution",id=item["id"],command=shlex.join(argv),status="completed",
                    cwd=self.root,exitCode=0,source="unifiedExecStartup",aggregatedOutput=item["aggregated_output"])
        self.sql("INSERT INTO thread_items VALUES(?,?,?,?,?,?)",
                 (MAIN,turn,item["id"],index,"commandExecution",json.dumps(view)),history=True)

    def verify(self):
        return self.dispatch["verify"](dict(projectId=NATIVE,call=self.old,checkFailure=True))

    def run_start(self, call, *, lost_response=False):
        # Only the transport is replaced. start(), check_host(), permission,
        # preference, ledger, candidate and ownership checks are production code.
        tid, turn = str(UUID(int=200)), str(UUID(int=201))
        child = dict(id=tid,projectId=NATIVE,cwd=self.root,ephemeral=False,source="appServer",
                     threadSource="user",turns=[],createdAt=int(time.time()))
        real = self.host.request

        def request(method, **params):
            if method == "thread/start":
                self.host.calls.append(method)
                self.assertEqual(params,dict(cwd=self.root,projectId=NATIVE,ephemeral=False,model=MODEL,
                                             allowProviderModelFallback=False,serviceTier="default"))
                if lost_response:
                    raise TimeoutError("no response after sending")
                return dict(thread=child,cwd=self.root,model=MODEL,approvalPolicy="never",
                            sandbox=dict(type="dangerFullAccess"),serviceTier="default")
            if method == "turn/start":
                self.host.calls.append(method)
                self.assertEqual(params,dict(threadId=tid,model=MODEL,effort="high",parentTurnId=NEXT,
                    rootTurnId=NEXT,serviceTier="default",input=[dict(type="text",text=call["arguments"]["prompt"])]))
                return dict(turn=dict(id=turn))
            if method == "thread/name/set":
                self.assertEqual(params["threadId"],tid)
                child["name"] = params["name"]
                return {}
            if method == "thread/read" and params["threadId"] == tid:
                return dict(thread=child)
            return real(method,**params)

        start = self.app["start"]
        with patch.dict(start.__globals__,connection=lambda _:nullcontext(self.host)), \
             patch.object(self.host,"request",request), \
             patch.object(self.host,"finish",lambda t,u:self.assertEqual((t,u),(tid,turn)),create=True):
            return start(self.h,self.launch(call))

    def ledger(self, sql, args=()):
        with self.h["ledger"](self.project) as db:
            return db.execute(sql,args).fetchall()

    def blocked(self):
        self.assertEqual(self.verify(),dict(status="unverified",recovery="keep_owner"))
        self.assertNotIn("call",self.dispatch["preflight"](self.new))
        self.assertNotIn("thread/start",self.host.calls)


class UnsentStart(UnsentFixture, unittest.TestCase):
    def test_transfer(self):
        self.assertEqual(self.verify(), dict(status="not_delivered", recovery="retry_local_preflight",
                                             replaces=self.key))
        result = self.dispatch["preflight"](self.new)
        self.assertIn("call",result)
        args = result["call"]["arguments"]
        self.assertEqual((args["model"],args["thinking"],args["speed"]), (MODEL,"high","standard"))
        self.assertEqual(self.ledger("SELECT state FROM attempts ORDER BY rowid"),[("superseded",),("planned",)])
        with self.assertRaises(ValueError):
            self.run_start(self.old)
        self.assertNotIn("call",self.dispatch["preflight"](self.new))
        self.assertEqual(self.run_start(result["call"])["threadId"],str(UUID(int=200)))
        for call in (self.old,result["call"]):
            with self.assertRaises(ValueError):
                self.run_start(call)
        self.assertEqual(self.host.calls.count("thread/start"),1)
        self.assertEqual(self.host.calls.count("turn/start"),1)
        self.assertEqual(self.ledger("SELECT completed,replaces FROM app_starts"),[(1,self.key)])
        self.assertEqual(self.ledger("SELECT count(*) FROM assignments"),[(0,)])
        self.assertEqual(self.verify()["recovery"],"keep_owner")

    def test_ambiguous_or_missing(self):
        conflict = dict(projectId=NATIVE,call=self.old,checkFailure=True,receipt=dict(threadId=WORKER))
        self.assertEqual(self.dispatch["verify"](conflict)["recovery"],"keep_owner")
        raw = self.rows[4]["payload"]["item"]
        for changes in (dict(aggregated_output="{}"),dict(exit_code=1),dict(status="inProgress"),
                        dict(source="other"),dict(command=raw["command"][:-1]+["other command"])):
            with self.subTest(field=list(changes)), patch.dict(raw,changes):
                self.save()
                self.blocked()
        self.rows.insert(5,self.rows[4])
        self.save()
        self.blocked()
        self.rows.pop(5)
        self.save()
        self.sql("DELETE FROM thread_items WHERE rollout_ordinal=4",history=True)
        self.blocked()
        self.assertEqual(self.ledger("SELECT state FROM attempts"),[("planned",)])

    def test_transfer_requires_same_live_commission(self):
        create = self.new["create"]
        for changes in (dict(scope="different"),dict(mainTurn=TURN),dict(mainTurn=OTHER),
                        dict(taskProfile=self.pre["taskProfile"]),dict(create=dict(create,title="changed")),
                        dict(create=dict(create,replaces="0"*64)),dict(lines=[]),dict(revoked=True),
                        dict(lines=[dict(self.new["lines"][0],status=dict(type="active",
                             activeFlags=["waitingOnApproval"]))]),dict(create=dict(create,hostAllowed=False)),
                        dict(create=dict(create,supportsSpeed=False))):
            with self.subTest(field=list(changes)):
                self.assertNotIn("call",self.dispatch["preflight"](dict(self.new,**changes)))
        with patch.dict(self.rows[-1]["payload"],approval_policy="unknown"):
            self.save()
            self.assertNotIn("call",self.dispatch["preflight"](self.new))
        self.save()
        self.assertEqual(self.ledger("SELECT state FROM attempts"),[("planned",)])
        self.assertEqual(self.ledger("SELECT parent FROM candidate_reviews"),[(TURN,)])
        self.grant.unlink()
        self.blocked()

    def test_conflicting_ledger(self):
        for change,undo in [
                ("UPDATE attempts SET state='sending'","UPDATE attempts SET state='planned'"),
                ("UPDATE app_starts SET replaces='other'","UPDATE app_starts SET replaces=NULL"),
                ("UPDATE app_starts SET thread_id='unknown'","UPDATE app_starts SET thread_id=NULL"),
                ("UPDATE creations SET target='unknown'","UPDATE creations SET target=NULL"),
                ("INSERT INTO assignments(task,turn) VALUES('fixture','received')","DELETE FROM assignments"),
                ("INSERT INTO attempts(call_hash,task,state) VALUES('other','different','planned')",
                 "DELETE FROM attempts WHERE task='different'")]:
            with self.subTest(change=change):
                self.ledger(change)
                self.blocked()
                self.ledger(undo)
        self.sql("INSERT INTO threads(id,project_id,cwd,created_at_ms) VALUES(?,?,?,?)",
                 (str(UUID(int=202)),NATIVE,self.root,time.time_ns()//1000000))
        self.blocked()

    def test_lost_reply_never_replays(self):
        call = self.dispatch["preflight"](self.new)["call"]
        with self.assertRaises(TimeoutError):
            self.run_start(call,lost_response=True)
        for attempted in (self.old,call):
            result = self.dispatch["verify"](dict(projectId=NATIVE,call=attempted,checkFailure=True))
            self.assertEqual(result["recovery"],"keep_owner")
            with self.assertRaises(ValueError):
                self.run_start(attempted)
        self.assertEqual(self.ledger("SELECT state FROM attempts ORDER BY rowid"),[("superseded",),("sending",)])
        self.assertEqual(self.host.calls.count("thread/start"),1)
        self.assertNotIn("turn/start",self.host.calls)

    def test_recheck_before_sending(self):
        call = self.dispatch["preflight"](self.new)["call"]
        with patch.dict(self.host.member,threadSource="agent"),self.assertRaises(ValueError):
            self.run_start(call)
        with patch.dict(self.rows[-1]["payload"],approval_policy="on-request"):
            self.save()
            with self.assertRaises(ValueError):
                self.run_start(call)
        self.save()
        self.ledger("INSERT INTO attempts(call_hash,task,state) VALUES('other','different','planned')")
        with self.assertRaises(ValueError):
            self.run_start(call)
        self.ledger("DELETE FROM attempts WHERE task='different'")
        self.ledger("UPDATE candidate_reviews SET scope='changed'")
        with self.assertRaises(ValueError):
            self.run_start(call)
        self.grant.unlink()
        with self.assertRaises(ValueError):
            self.run_start(call)
        self.assertNotIn("thread/start",self.host.calls)
        self.assertEqual(self.ledger("SELECT state FROM attempts WHERE call_hash!=?",(self.key,)),[("planned",)])


class IndependentStarts(UnsentFixture, unittest.TestCase):
    """One native delegation and one unrelated composer turn, same controller and grant."""

    def pair(self, **changes):
        self.peer = self.old
        self.peer_key = self.key
        self.parent, root, message, client = [str(UUID(int=k)) for k in range(301,305)]
        complete, *current = self.rows[-3:]
        self.rows = self.rows[:-3]
        self.sql("ALTER TABLE thread_turns ADD COLUMN rollout_end_ordinal INTEGER",history=True)
        self.sql("ALTER TABLE thread_turns ADD COLUMN error_json TEXT",history=True)
        self.rows[2]["payload"]["item"]["client_id"] = client
        self.sql("UPDATE thread_items SET item_json=json_set(item_json,'$.clientId',?) WHERE item_id=?",
                 (client,MESSAGE),history=True)
        missing = self.dispatch["explain_stop"](dict(status="unverified",reason="新建回执缺失、冲突或目标已登记"))
        self.record(" --verify",dict(projectId=NATIVE,call=self.peer),missing)
        self.sql("UPDATE thread_turns SET rollout_end_ordinal=? WHERE turn_id=?",(len(self.rows),TURN),history=True)
        self.rows.append(complete)
        if getattr(self,"with_objective",False):
            mid = str(UUID(int=650))
            self.rows.extend(dict(type="event_msg",payload=v) for v in [
                dict(type="task_started",turn_id=root),
                dict(type="item_completed",thread_id=MAIN,turn_id=root,
                     item=dict(type="UserMessage",id=mid,content=[dict(type="text",text="核对完整交付")])),
                dict(type="task_complete",turn_id=root)])
            self.save()
            changes["objective"]=dict(turnId=root,userMessageId=mid,tasks=["original"])
        self.begin = len(self.rows)
        attr = dict(turn_id=self.parent,root_turn_id=root,parent_turn_id=root,initiating_agent_path=None,
                    turn_trigger="app_tool_send_message")
        item = dict(id=message,type="FunctionCallOutput",namespace="codex_app",kind="delegation",
                    name="send_message_to_thread",output="<codex_delegation>original</codex_delegation>")
        self.rows.extend(dict(type="event_msg",payload=v) for v in [
            dict(type="task_started",turn_id=self.parent,turn_attribution=attr),
            dict(type="item_completed",thread_id=MAIN,turn_id=self.parent,item=item)])
        self.sql("INSERT INTO thread_items VALUES(?,?,?,?,?,?)",
                 (MAIN,self.parent,message,self.begin+1,"functionCallOutput",
                  json.dumps(dict(item,type="functionCallOutput"))),history=True)
        self.pre = dict(self.pre,taskId="original",mainTurn=self.parent,goal="goal",scope="scope",
                        evidence="evidence",create=dict(self.pre["create"],title="independent"))
        self.pre.update(changes)
        plan = self.dispatch["preflight"](self.pre)
        self.assertIn("call",plan)
        self.old = plan["call"]
        self.key = self.h["sha"](self.h["canonical"](self.old))
        self.record("",self.pre,plan,self.parent)
        failure = json.loads(self.rows[4]["payload"]["item"]["aggregated_output"])
        self.record(" --start-local",self.launch(self.old),failure,self.parent)
        self.record(" --verify",dict(projectId=NATIVE,call=self.old),missing,self.parent)
        self.sql("INSERT INTO thread_turns VALUES(?,?,?,?,?,?,?,NULL)",
                 (MAIN,self.parent,self.begin,message,"completed",root,len(self.rows)),history=True)
        self.rows.append(dict(type="event_msg",payload=dict(type="task_complete",turn_id=self.parent)))
        self.rows.extend(current)
        for i,row in enumerate(self.rows):
            row["ordinal"] = i
        self.save()
        self.new = dict(self.pre,mainTurn=NEXT,taskProfile=dict(self.pre["taskProfile"],failures=1),
                        create=dict(self.pre["create"],replaces=self.key))

    def untouched(self):
        with self.h["read_ledger"](self.project) as db:
            return [db.execute(f"SELECT * FROM {name} WHERE task='fixture'").fetchall()
                    for name in ("attempts","creations","app_starts","candidate_reviews","model_plans","assignments")]

    def test_one_concurrent_transfer(self):
        self.pair()
        before = self.untouched()
        self.assertEqual(self.verify(),dict(status="not_delivered",recovery="retry_local_preflight",replaces=self.key))
        for old in (self.peer,self.old):
            with self.assertRaises(ValueError):
                self.run_start(old)
        # Two separate CLI processes contend for the same single unused slot.
        commands = [subprocess.Popen([sys.executable,"-I","-B",str(self.adapter/"dispatch.py")],
                    text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE) for _ in range(2)]
        for proc in commands:
            proc.stdin.write(json.dumps(self.new))
            proc.stdin.close()
            proc.stdin = None
        answers = [json.loads(proc.communicate(timeout=8)[0]) for proc in commands]
        call, = [answer["call"] for answer in answers if "call" in answer]
        self.assertEqual(self.run_start(call)["threadId"],str(UUID(int=200)))
        with self.assertRaises(ValueError):
            self.run_start(call)
        self.assertEqual(self.host.calls.count("thread/start"),1)
        self.assertEqual(self.host.calls.count("turn/start"),1)
        self.assertEqual(self.untouched(),before)

    def test_not_independent(self):
        self.pair(goal=" Fix Ture ")
        self.blocked()

    def test_origin_and_projection(self):
        self.pair()
        for index,change in ((1,dict(turn_attribution={})),(4,dict(turn_id=NEXT)),
                             (5,dict(turn_id=NEXT)),(6,dict(type="turn_aborted")),
                             (self.begin,dict(turn_attribution=dict(
                                 self.rows[self.begin]["payload"]["turn_attribution"],
                                 root_turn_id=TURN,parent_turn_id=TURN)))):
            with self.subTest(index=index),patch.dict(self.rows[index]["payload"],change):
                self.save()
                self.blocked()
        self.save()
        self.sql("UPDATE thread_turns SET status='inProgress' WHERE turn_id=?",(TURN,),history=True)
        self.blocked()
        self.sql("UPDATE thread_turns SET status='completed' WHERE turn_id=?",(TURN,),history=True)
        self.rows.append(dict(self.rows[4],ordinal=18))
        self.save()
        self.blocked()

    def test_peer_not_reusable(self):
        self.pair()
        before = self.untouched()
        for changed in (dict(taskId="fixture"),dict(create=dict(self.new["create"],replaces=self.peer_key)),
                        dict(mainTurn=TURN),dict(userMessageId=NEXT),dict(revoked=True)):
            self.assertNotIn("call",self.dispatch["preflight"](dict(self.new,**changed)))
        self.assertEqual(self.untouched(),before)
        for statement,undo in [
            ("UPDATE attempts SET state='sending'", "UPDATE attempts SET state='planned'"),
            ("UPDATE app_starts SET replaces='newer'", "UPDATE app_starts SET replaces=NULL"),
            ("UPDATE app_starts SET thread_id='id'", "UPDATE app_starts SET thread_id=NULL"),
            ("UPDATE creations SET target='id'", "UPDATE creations SET target=NULL")]:
            with self.subTest(statement=statement):
                self.ledger(statement+" WHERE task='fixture'")
                self.blocked()
                self.ledger(undo+" WHERE task='fixture'")
        self.ledger("INSERT INTO assignments(task,turn) VALUES('fixture','received')")
        self.blocked()

    def test_recheck_entire_set_at_claim(self):
        self.pair()
        self.ledger("INSERT INTO attempts(call_hash,task,kind,state) VALUES('third','other','create','planned')")
        self.blocked()
        self.ledger("DELETE FROM attempts WHERE task='other'")
        call = self.dispatch["preflight"](self.new)["call"]
        self.ledger("INSERT INTO attempts(call_hash,task,state) VALUES('new','other','sending')")
        with self.assertRaises(ValueError):
            self.run_start(call)
        self.ledger("DELETE FROM attempts WHERE task='other'")
        with patch.dict(self.host.member,threadSource="agent"), self.assertRaises(ValueError):
            self.run_start(call)
        with patch.dict(self.rows[-1]["payload"],approval_policy="on-request"):
            self.save()
            with self.assertRaises(ValueError):
                self.run_start(call)
        self.save()
        # Even a still-valid pair cannot be replaced with a different proof.
        self.ledger("UPDATE app_starts SET original_ms=original_ms+1 WHERE task='fixture'")
        self.ledger("UPDATE creations SET planned_ms=planned_ms+1 WHERE task='fixture'")
        with self.assertRaises(ValueError):
            self.run_start(call)
        self.ledger("UPDATE app_starts SET original_ms=original_ms-1 WHERE task='fixture'")
        self.ledger("UPDATE creations SET planned_ms=planned_ms-1 WHERE task='fixture'")
        self.ledger("DELETE FROM app_starts WHERE task='fixture'")
        self.ledger("DELETE FROM attempts WHERE task='fixture'")
        with self.assertRaises(ValueError):
            self.run_start(call)
        self.assertNotIn("thread/start",self.host.calls)

    def test_revoked_after_transfer(self):
        self.pair()
        call = self.dispatch["preflight"](self.new)["call"]
        grant = json.loads(self.grant.read_text())
        grant["revocations"].append(dict(projectId=NATIVE,operations=["create"]))
        self.grant.write_text(json.dumps(grant))
        with self.assertRaises(ValueError):
            self.run_start(call)
        self.assertNotIn("thread/start",self.host.calls)

    def test_lost_response_protects_both(self):
        self.pair()
        before = self.untouched()
        call = self.dispatch["preflight"](self.new)["call"]
        with self.assertRaises(TimeoutError):
            self.run_start(call,lost_response=True)
        for attempted in (self.old,self.peer,call):
            result = self.dispatch["verify"](dict(projectId=NATIVE,call=attempted,checkFailure=True))
            self.assertEqual(result["recovery"],"keep_owner")
            with self.assertRaises(ValueError):
                self.run_start(attempted)
        self.assertEqual(self.host.calls.count("thread/start"),1)
        self.assertNotIn("turn/start",self.host.calls)
        self.assertEqual(self.untouched(),before)

    def test_stale_peer_cannot_claim(self):
        self.pair()
        before = self.untouched()
        with self.assertRaises(ValueError):
            self.h["claim_call"](self.project,self.peer,TURN)
        self.assertEqual(self.untouched(),before)
        self.sql("INSERT INTO threads(id,project_id,cwd,created_at_ms) VALUES(?,?,?,?)",
                 (str(UUID(int=305)),NATIVE,self.root,self.ledger("SELECT MIN(original_ms) FROM app_starts")[0][0]))
        self.blocked()

    def test_ceiling_and_speed_rechecked(self):
        self.pair()
        call = self.dispatch["preflight"](self.new)["call"]
        cache = self.home / "models_cache.json"
        saved = cache.read_text()
        cache.write_text('{"models":[]}')
        with self.assertRaises(ValueError):
            self.run_start(call)
        cache.write_text(saved)
        self.h["SPEED"]["FILE"].unlink()
        with self.assertRaises(ValueError):
            self.run_start(call)
        self.assertNotIn("thread/start",self.host.calls)


class RecoveredDelivery(UnsentFixture, unittest.TestCase):
    """Two local refusals through one synthetic receipt. No real session or network."""
    pair = IndependentStarts.pair
    untouched = IndependentStarts.untouched

    def prepare_adapter(self):
        fixture(self.adapter)

    def candidates(self, line):
        # Include migrated workers lacking permission history and a separate
        # synthetic grant, so a first-time return has to pass conditional proof.
        doc = json.loads(self.grant.read_text())
        owner, origin = [str(UUID(int=n)) for n in (455,456)]
        doc["source"].update(threadId=owner,turnId=origin)
        self.grant.write_text(json.dumps(doc))
        grant_log = self.path.with_name(self.path.name.replace(MAIN,owner))
        grant_log.write_text("".join(json.dumps(row)+"\n" for row in [
            dict(type="session_meta",payload=dict(id=owner,cwd=self.root)),
            dict(type="event_msg",payload=dict(type="item_completed",thread_id=owner,turn_id=origin,
                 item=dict(type="UserMessage",id=MESSAGE,content=[dict(type="text",text=doc["source"]["text"])])))]))
        lines = [line]
        for n in range(3):
            tid, last = str(UUID(int=460+n)),str(UUID(int=470+n))
            self.project["threads"][tid] = "imported"
            path = self.path.with_name(self.path.name.replace(MAIN,tid))
            path.write_text("".join(json.dumps(row)+"\n" for row in [
                dict(type="session_meta",payload=dict(id=tid,cwd=self.root)),
                dict(type="event_msg",payload=dict(type="task_started",turn_id=last)),
                dict(type="event_msg",payload=dict(type="task_complete",turn_id=last))]))
            lines.append(dict(line,threadId=tid,status=dict(type="notLoaded"),wakeAllowed=True,cwd=self.root,
                              lastTurn=dict(id=last,status="completed"),canExecute=True))
        self.registry.write_text(json.dumps([self.project]))
        return lines

    def write_first(self, receipt, call, answer="READY"):
        self.tid, self.first = receipt["threadId"], receipt["turnId"]
        self.log = self.path.with_name(self.path.name.replace(MAIN,self.tid))
        self.sql("""INSERT INTO threads SELECT ?,project_id,cwd,0,NULL,NULL,?,creator_user_id,
                 creator_account_id,'appServer',?,NULL,NULL,NULL,NULL,originator FROM threads WHERE id=?""",
                 (self.tid,time.time_ns()//1_000_000,str(self.log),MAIN))
        self.context = dict(cwd=self.root,model=MODEL,effort="high",approval_policy="never",
                            sandbox_policy=dict(type="danger-full-access"),root_turn_id=NEXT,turn_id=self.first)
        self.settings = dict(type="thread_settings_applied",thread_id=self.tid,thread_settings=dict(
            model=MODEL,cwd=self.root,reasoning_effort="high",runtime_workspace_roots=[self.root],
            model_provider_id="fixture",service_tier="default"))
        rows = [
            ("session_meta",dict(id=self.tid,session_id=self.tid,history_mode="paginated",
                                 model_provider="fixture",cwd=self.root)),
            ("event_msg",dict(type="task_started",turn_id=self.first,root_turn_id=NEXT,
                              turn_attribution=dict(parent_turn_id=NEXT,turn_id=self.first,root_turn_id=NEXT))),
            ("turn_context",self.context),("event_msg",self.settings),
            ("event_msg",dict(type="user_message",message=call["arguments"]["prompt"])),
            ("event_msg",dict(type="task_complete",turn_id=self.first,root_turn_id=NEXT,last_agent_message=answer))]
        self.log.write_text("".join(json.dumps(dict(type=k,payload=v,ordinal=i,timestamp=STAMP))+"\n"
                                    for i,(k,v) in enumerate(rows)))

    def begin(self):
        self.pair()
        self.peer_snapshot = self.untouched()
        self.assertEqual(self.verify(),dict(status="not_delivered",recovery="retry_local_preflight",replaces=self.key))
        req = dict(self.new,lines=self.new["lines"][:-1])
        self.assertNotIn("call",self.dispatch["preflight"](req))
        start = self.dispatch["preflight"](self.new)
        self.assertEqual(start["selection"]["thinking"],"high")
        self.assertEqual(start["call"]["arguments"]["speed"],"standard")
        self.call = start["call"]
        self.first_receipt = self.run_start(self.call)
        for stale in (self.old,self.peer,self.call):
            with self.assertRaises(ValueError):
                self.run_start(stale)
        self.assertEqual((self.host.calls.count("thread/start"),self.host.calls.count("turn/start")),(1,1))
        self.check = dict(projectId=NATIVE,call=self.call,receipt=self.first_receipt)
        self.order = dict(self.new)
        del self.order["create"]

    def enroll(self):
        self.begin()
        self.write_first(self.first_receipt,self.call)
        verified = self.dispatch["verify"](self.check)
        self.assertTrue(verified["initializationOnly"])
        self.assertEqual((verified["status"],verified["actualSpeed"],verified["actualThinking"]),
                         ("matched","standard","high"))
        self.assertNotIn("call",self.dispatch["preflight"](self.order))
        self.assertNotIn(self.tid,json.loads(self.registry.read_text())[0]["threads"])
        payload = dict(projectId=NATIVE,threadId=self.tid,turnId=self.first,title=self.call["arguments"]["title"],
                       kind="persistent",authorizationKind="standing",userMessageId=MESSAGE,sourceVerified=True,
                       hostVerified=True,creationAllowed=True,initialization=verified["initialization"])
        enrolled = json.loads(subprocess.check_output([sys.executable,"-I","-B",str(self.adapter/"role.py"),"--enroll"],
                              input=json.dumps(payload),text=True,timeout=10))
        self.assertEqual(enrolled["role"],"main_control")
        self.project, = json.loads(self.registry.read_text())
        self.assertEqual(self.project["threads"][self.tid],payload["title"])
        self.assertEqual(self.untouched(),self.peer_snapshot)
        self.target = dict(self.order["lines"][0],threadId=self.tid,canExecute=True,canSend=None,hostAllowed=None,
                           status=dict(type="notLoaded"),cwd=self.root,wakeAllowed=True,
                           lastTurn=dict(id=self.first,status="completed"))
        self.guard = runpy.run_path(str(self.adapter/"guard.py"))["allowed"]

    def test_registered_scope_is_fixed(self):
        self.enroll()
        target = dict(self.order,lines=[self.target])
        for change in (dict(goal="unrelated"),dict(scope="elsewhere"),dict(evidence="substitute"),
                       dict(mainTurn=OTHER),dict(taskProfile=self.pre["taskProfile"]),
                       dict(access=dict(self.order["access"],mode="workspace")),dict(noNotify=True),
                       dict(lines=self.order["lines"]),dict(create=self.new["create"]),
                       dict(lines=[dict(self.target,probeAllowed=True)]),
                       dict(lines=[dict(self.target,status=dict(type="active",activeFlags=["waitingOnApproval"]))])):
            with self.subTest(change=list(change)):
                response = self.dispatch["preflight"](dict(target,**change))
                self.assertFalse(set(response) & {"speedCall","call","route"},response)
        self.assertFalse(self.ledger("SELECT ticket FROM speed_checks"))
        self.assertFalse(self.ledger("SELECT route FROM assignments"))
        self.assertTrue(self.dispatch["preflight"](target)["speedOnly"])
        self.assertEqual(self.untouched(),self.peer_snapshot)

    def test_no_ready_no_handoff(self):
        self.begin()
        self.write_first(self.first_receipt,self.call,"not ready")
        with self.assertRaises(ValueError):
            self.dispatch["verify"](self.check)
        self.assertNotIn("call",self.dispatch["preflight"](self.new))
        self.assertNotIn(self.tid,json.loads(self.registry.read_text())[0]["threads"])
        self.assertFalse(self.ledger("SELECT route FROM assignments"))
        self.assertEqual(self.untouched(),self.peer_snapshot)

    def allowed(self, call):
        return self.guard(dict(tool_name="mcp__codex_app__"+call["tool"],turn_id=NEXT,
                               tool_input=call["arguments"]),self.project)

    @staticmethod
    def delegated(source, prompt):
        xml = f"<codex_delegation>\n  <source_thread_id>{source}</source_thread_id>\n  <input>{prompt}</input>\n</codex_delegation>"
        return dict(type="FunctionCallOutput",namespace="codex_app",kind="delegation",
                    name="send_message_to_thread",output=xml)

    def test_cross_turn_objective_to_one_return(self):
        self.with_objective=True
        self.test_original_to_one_return()
        stored,=self.ledger("SELECT route FROM assignments")
        route=json.loads(stored[0])
        self.assertEqual(route["requestId"],self.h["request_id"](dict(self.pre,main=MAIN)))
        self.assertEqual(route["mainTurn"],NEXT)
        self.assertEqual(self.ledger("SELECT request FROM objectives WHERE task='original'"),[(route["requestId"],)])

    def test_original_to_one_return(self):
        self.enroll()
        target = dict(self.order,lines=[self.target])
        pre = self.dispatch["preflight"]
        self.assertNotIn("speedCall",pre(self.order))
        stage = pre(target)
        self.assertTrue(stage["speedOnly"],stage)
        setter = stage["speedCall"]
        self.assertEqual(setter["arguments"]["threadId"],self.tid)
        self.assertTrue(self.allowed(setter))
        self.assertFalse(self.allowed(setter))

        def append(path, typ, payload):
            with path.open("a") as stream:
                print(json.dumps(dict(type=typ,payload=payload)),file=stream)

        def tool(path, actor, turn, call, receipt):
            result = dict(isError=False,content=[dict(type="text",text=json.dumps(receipt))])
            item = dict(call,type="McpToolCall",status="completed",id="event-"+turn,server="codex_app",
                        environmentId="local",result=result)
            append(path,"event_msg",dict(type="item_completed",thread_id=actor,turn_id=turn,item=item))

        tool(self.path,MAIN,NEXT,setter,dict(setter["arguments"],serviceTier=None))
        resubmit = dict(target,speedTicket=stage["speedTicket"])
        for change in (dict(goal="substituted"),dict(taskProfile=self.pre["taskProfile"]),
                       dict(mainTurn=OTHER),dict(lines=self.order["lines"]),dict(revoked=True)):
            self.assertNotIn("call",pre(dict(resubmit,**change)))
        self.assertFalse(self.ledger("SELECT route FROM assignments"))
        ready = pre(resubmit)
        self.assertTrue(ready["ready"],ready)
        route, call = ready["route"], ready["call"]
        self.assertEqual((route["taskId"],route["source"],route["model"],route["thinking"],route["speed"],
                          route["channel"]),("original",self.tid,MODEL,"high","standard","conditional"))
        # Recheck the actual parent at the final transport edge, even if
        # the hook receives the previously valid plan and original turn ID.
        parent_state = self.path.read_bytes()
        append(self.path,"event_msg",dict(type="task_complete",turn_id=NEXT,last_agent_message="fixture"))
        try:
            with self.assertRaises(ValueError):
                self.allowed(call)
        finally:
            self.path.write_bytes(parent_state)
        self.assertTrue(self.allowed(call))
        self.assertFalse(self.allowed(call))
        business, notify = [str(UUID(int=i)) for i in (530,531)]
        sent = dict(threadId=self.tid,turnId=business)
        tool(self.path,MAIN,NEXT,call,sent)
        signed = self.h["handle"](dict(action="record",route=route,receipt=sent,isError=False))
        self.assertTrue(signed["recorded"])
        self.assertFalse(signed["wait"])
        append(self.path,"event_msg",dict(type="task_complete",turn_id=NEXT,last_agent_message="fixture"))
        append(self.log,"event_msg",self.settings)
        append(self.log,"event_msg",dict(type="task_started",turn_id=business,
            turn_attribution=dict(turn_id=business,parent_turn_id=NEXT,turn_trigger="app_tool_send_message")))
        append(self.log,"turn_context",dict(self.context,turn_id=business))
        append(self.log,"event_msg",dict(type="item_completed",thread_id=self.tid,turn_id=business,
            item=self.delegated(MAIN,ready["prompt"])))
        self.assertNotIn("call",pre(target))
        with patch.dict(os.environ,CODEX_THREAD_ID=self.tid,CODEX_SESSION_ID=self.tid):
            self.assertEqual(self.h["proof"](route,business),"receipt")
            observed = self.h["verify_turn"](route,business)
            self.assertTrue(observed["accessMatched"])
            self.assertEqual((observed["status"],observed["actualThinking"],observed["actualSpeed"]),
                             ("matched","high","standard"))
            api = runpy.run_path(str(self.adapter/"receipt.py"))
            data = dict(route,route=route,sourceTurn=business,latestMainTurn=NEXT,event="summary",trigger="summary",
                        sourceKind="dispatch",sourceVerified=True,mainStatus="idle",turnStatus="completed",
                        explicitPermission=True,matched=True,canSend=True,hostAllowed=True,soleChannel=True,
                        goalMet=True,allVerified=True,needsUser=False,owner=self.tid,finalAnswer=True,revoked=False,
                        alreadyReported=False,noNotify=False,brief="fixture")
            reserved = api["reserve"](data)
            self.assertTrue(reserved["reserved"])
            self.assertFalse(api["reserve"](data))
            key = reserved["key"]
            answer = "[大衍回执 "+key+"] fixture"
            ack = dict(threadId=MAIN,turnId=notify)
            tool(self.log,self.tid,business,dict(tool="send_message_to_thread",
                 arguments=dict(threadId=MAIN,prompt=answer)),ack)
            self.assertTrue(api["submitted"](dict(data,key=key,receipt=ack,isError=False))["submitted"])
            self.assertFalse(api["reserve"](data))
        result, = self.h["return_evidence"](self.project,route,business)
        self.assertTrue(result["submitted"])
        self.assertFalse(result["received"])
        append(self.path,"event_msg",dict(type="task_started",turn_id=notify))
        append(self.path,"event_msg",dict(type="item_completed",thread_id=MAIN,turn_id=notify,
                                          item=self.delegated(self.tid,answer)))
        ref=self.h["handle"](dict(action="visibleRef",route=route,sourceTurn=business,event="summary"))["visibleRef"]
        append(self.path,"event_msg",dict(type="task_complete",turn_id=notify,last_agent_message="fixture 〔"+ref+"〕"))
        result, = self.h["return_evidence"](self.project,route,business)
        self.assertTrue(result["received"] and result["mainFinal"])
        self.assertTrue(self.h["handle"](dict(action="reported",route=route,sourceTurn=business,
                            confirmed=True,event="summary",key=key,visibleTurn=notify,quote="fixture"))["reported"])
        self.assertEqual(self.untouched(),self.peer_snapshot)
        self.assertEqual(self.ledger("SELECT worker,turn FROM assignments"),[(self.tid,business)])


class Segmented(SourceLayout, unittest.TestCase):
    """Same user thread, new paginated file. No host or transport."""
    def setUp(self):
        super().setUp()
        self.project["project_id"] = NATIVE
        self.registry.write_text(json.dumps([self.project]))
        self.meta.update(thread_source="user", timestamp="2026-01-01T00:00:00.123Z")
        for n, row in enumerate(self.rows):
            row["ordinal"] = n
        self.save()
        self.limit = self.path.stat().st_size
        self.rows.append(dict(ordinal=4, type="event_msg", payload=dict(type="task_started", turn_id=OTHER)))
        self.save()  # Superseded bytes beyond the native boundary.
        self.segment = self.path.parent.parent / "03" / (self.path.stem + "_" + OTHER + ".jsonl")
        self.segment.parent.mkdir()
        self.link = dict(thread_id=MAIN, end_ordinal_exclusive=4, end_byte_offset=self.limit)
        self.head = dict(self.meta, timestamp=STAMP, history_base=self.link)
        self.sql("UPDATE threads SET thread_source='user',rollout_path=?", (str(self.segment),))
        self.h = self.dispatch["HANDOFF"]
        self.speed = self.h["SPEED"]
        self.server = runpy.run_path(str(self.adapter / "app_server.py"))
        self.receipts = runpy.run_path(str(self.adapter / "receipt.py"))
        self.write_segment()

    def write_segment(self, **changes):
        rows = [dict(type="session_meta", ordinal=4, payload=dict(self.head, **changes)),
                dict(type="event_msg", ordinal=5, payload=dict(type="task_started", turn_id=NEXT))]
        self.segment.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.marker = self.segment.stat().st_size
        self.fingerprint = "fixture:" + self.speed["stream_id"](self.segment, self.segment.stat())

    def setter(self, turn=NEXT):
        args = self.speed["setter"](WORKER)["arguments"]
        text = json.dumps(dict(args, serviceTier=None))
        item = dict(id=MESSAGE, type="McpToolCall", server="codex_app", tool="set_thread_speed",
                    arguments=args, status="completed", environmentId="local",
                    result=dict(isError=False, content=[dict(type="text", text=text)]))
        event = dict(type="item_completed", thread_id=MAIN, turn_id=turn, item=item)
        with self.segment.open("a") as stream:
            print(json.dumps(dict(type="event_msg", ordinal=6, payload=event)), file=stream)

    def proof(self):
        return self.speed["receipt"](self.h, self.project, WORKER, NEXT, self.marker, self.fingerprint)

    def test_speed(self):
        self.assertIsNone(self.proof())
        self.setter(TURN)
        self.assertIsNone(self.proof())
        self.write_segment()
        self.setter()
        self.assertTrue(self.proof())
        self.setter()
        self.assertIsNone(self.proof())

    def test_page_ticket(self):
        worker = self.path.with_name(self.path.name.replace(MAIN, WORKER))
        worker.write_text("".join(json.dumps(row) + "\n" for row in (
            dict(type="session_meta", payload=dict(id=WORKER)),
            dict(type="event_msg", payload=dict(type="task_started", turn_id=TURN)),
            dict(type="event_msg", payload=dict(type="task_complete", turn_id=TURN)))))
        def stage(data):
            return self.speed["stage"](self.h, self.project, data, WORKER, TURN)
        request = dict(mainTurn=NEXT, taskId="one")
        packet = stage(request)
        check = dict(request, speedTicket=packet["speedTicket"])
        with self.assertRaises(ValueError):
            stage(check)
        self.setter()
        with self.assertRaises(ValueError):
            stage(dict(check, taskId="two"))
        self.assertIsNone(stage(check))
        with self.h["ledger"](self.project) as db:
            self.speed["bind"](self.h, db, self.project, check, "call", WORKER)
        # A copy with the same name and bytes cannot reuse a live ticket.
        self.write_segment()
        check.update(speedTicket=stage(request)["speedTicket"])
        self.setter()
        self.assertIsNone(stage(check))
        copy = self.segment.with_suffix(".copy")
        shutil.copyfile(self.segment, copy)
        copy.replace(self.segment)
        with self.assertRaises(ValueError):
            stage(check)

    def test_create_parent(self):
        self.assertEqual(self.server["active_parent"](self.h, self.project, NEXT), NEXT)
        with self.assertRaises(ValueError):
            self.server["active_parent"](self.h, self.project, TURN)

    def test_close(self):
        with self.h["ledger"](self.project):
            pass
        self.assertEqual(self.receipts["inbox"](self.project, closing_turn=NEXT), [])
        with self.assertRaises(ValueError):
            self.receipts["inbox"](self.project, closing_turn=OTHER)

    def test_prefix_and_cut(self):
        events = list(self.h["host_events"](MAIN, b"turn_id"))
        self.assertEqual([ev["turn_id"] for ev in events], [TURN, TURN, TURN, NEXT])
        self.assertEqual(events[1]["item"]["id"], MESSAGE)

    def test_untrusted_history(self):
        for change in (dict(id=OTHER), dict(creator_account_id="other"), dict(creator_user_id="other"),
                       dict(project_id=OTHER), dict(thread_source=None), dict(cwd="/wrong"),
                       dict(history_base=dict(self.link, thread_id=OTHER)),
                       dict(history_base=dict(self.link, end_byte_offset=self.limit - 1)),
                       dict(history_base=dict(self.link, end_ordinal_exclusive=3))):
            with self.subTest(change=change):
                self.write_segment(**change)
                with self.assertRaises(ValueError):
                    self.h["session_file"](MAIN)
        self.write_segment()
        for assignment in ("thread_source=NULL", "agent_role='child'", "rollout_path='other'",
                           "creator_account_id='other'", "project_id='other'"):
            self.sql("UPDATE threads SET " + assignment)
            with self.assertRaises(ValueError):
                self.h["session_file"](MAIN)
            self.sql("UPDATE threads SET thread_source='user',agent_role=NULL,rollout_path=?,"
                     "creator_account_id='fixture-account',project_id=?", (str(self.segment), NATIVE))
        self.sql("INSERT INTO project_roots VALUES(?,?)", (OTHER, self.root))
        with self.assertRaises(ValueError):
            self.h["session_file"](MAIN)

    def test_conflict_and_symlink(self):
        duplicate = self.segment.with_name(self.path.stem + "_" + NEXT + ".jsonl")
        shutil.copyfile(self.segment, duplicate)
        with self.assertRaises(ValueError):
            self.h["session_file"](MAIN)
        duplicate.unlink()
        target = self.segment.rename(self.home / "renamed")
        with self.assertRaises(ValueError):
            self.h["session_file"](MAIN)
        self.segment.symlink_to(target)
        with self.assertRaises(ValueError):
            self.h["session_file"](MAIN)


class Legacy(SourceLayout, unittest.TestCase):
    """Source-level checks only. No installation, version changes or host writes."""
    request = "你是这个项目的主控，完成绑定并核验项目归属。你的首要目标是整理计划。"

    def setUp(self):
        super().setUp()
        self.project["project_id"] = NATIVE
        self.registry.write_text(json.dumps([self.project]))
        del self.meta["thread_source"]
        self.host.member["canAcceptDirectInput"] = None
        self.host.visible[0]["originator"] = self.meta["originator"]
        self.seed()

    def seed(self, request=None, *, action=True, trigger="composer", project_id=None):
        self.rows = self.rows[:1]
        self.sql("DELETE FROM thread_turns", history=True)
        self.sql("DELETE FROM thread_items", history=True)
        self.message(request or self.request, trigger=trigger)
        if not action:
            return
        self.cmd = ["/bin/zsh", "-lc", "python3 ~/.codex/skills/codex-dayan/role.py --bind"]
        self.output = dict(role="main_control", main=MAIN, root=self.root, project_id=project_id)
        result = json.dumps(self.output)
        key = str(UUID(int=121))
        self.item = dict(type="CommandExecution", id=key, command=self.cmd, cwd=Path(self.root).as_uri(),
                         status="completed", exit_code=0, source="unified_exec_startup", aggregated_output=result)
        self.command = dict(type="item_completed", thread_id=MAIN, turn_id=TURN, item=self.item)
        self.rows.insert(-1, dict(type="event_msg", payload=self.command))
        self.projected = dict(type="commandExecution", id=key, command=shlex.join(self.cmd), cwd=self.root,
                              status="completed", exitCode=0, source="unifiedExecStartup", aggregatedOutput=result)
        self.sql("INSERT INTO thread_items VALUES (?,?,?,?,?,?)",
                 (MAIN, TURN, key, 3, "commandExecution", json.dumps(self.projected)), True)
        self.save()

    def test_legacy_read_and_preflight(self):
        self.message('大衍发现问题。是否授权把这项兼容修复单独转交给示例维护主控？"授权本次转交示例维护主控"', NEXT, OTHER)
        self.message("授权本次将技术任务转交给示例项目主控，原负责人继续负责。", str(UUID(int=131)), str(UUID(int=132)))
        before = {p:p.read_bytes() for p in (self.path, self.state, self.history, self.registry)}
        self.assertEqual(self.access(self.project)["projectId"], NATIVE)
        self.assertEqual(self.host_check()["projectId"], NATIVE)
        owner = dict(id=MAIN, kind="codex", hostId="local", projectId=NATIVE, cwd=self.root)
        target = self.dispatch["native_target"](self.project, dict(localMain=owner, transport="app-server"), [])
        self.assertEqual(target["projectId"], NATIVE)
        self.assertEqual(self.sql("SELECT thread_source FROM threads"), [(None,)])
        self.assertNotIn("thread_source", self.meta)
        self.assertEqual(before, {p:p.read_bytes() for p in before})
        self.assertEqual(self.host.calls, ["initialize","thread/read","project/read","thread/list","config/read","model/list"])

    def test_followup_attachment_and_question(self):
        self.message("整理进度", NEXT, OTHER)
        before = self.rows[-2]["payload"]["item"]
        before["content"].append(dict(type="local_image", path="fixture.png"))
        self.save()
        msg = dict(before, type="userMessage", content=[before["content"][0],
                   dict(type="localImage", path="fixture.png", detail=None)])
        def project():
            self.sql("UPDATE thread_items SET item_json=? WHERE item_id=?", (json.dumps(msg), OTHER), True)
        project()
        self.message("识别错误。委托大衍维护主控修复。", str(UUID(int=141)), str(UUID(int=142)))
        self.assertEqual(self.access(self.project)["projectId"], NATIVE)
        self.assertEqual(self.host_check()["projectId"], NATIVE)
        for change in (dict(path="another.png"), dict(detail="high"), dict(type="image"),
                       dict(unexpected=True)):
            msg["content"][1] = dict(dict(type="localImage", path="fixture.png", detail=None), **change)
            project()
            self.rejected()
        msg["content"] = msg["content"][:1]
        project()
        self.rejected()

    def test_actual_denial_after_recognition_error(self):
        for text in ("识别错误。别再当主控了", "别做主控", "识别错误，解除主控", "取消主控绑定"):
            self.seed()
            self.message(text, NEXT, OTHER)
            self.rejected()

    def test_bind_command_and_projection_required(self):
        for request in [self.request, "你是主控"]:
            self.seed(request, action=False)
            self.rejected()
        for key, value in [("status","failed"),("exit_code",1),("source","agent"),("cwd","file:///other"),
                           ("command",["echo",self.cmd[-1]]),("aggregated_output","{}")]:
            with self.subTest(key=key):
                self.seed()
                self.item[key] = value
                self.save()
                self.rejected()
        for key, value in [("turn_id",OTHER),("thread_id",OTHER)]:
            self.seed()
            self.command[key] = value
            self.save()
            self.rejected()
        for key, value in [("status","failed"),("exitCode",1),("command","echo --bind"),("cwd","/other"),
                           ("source","agent"),("aggregatedOutput","{}")]:
            self.seed()
            self.sql("UPDATE thread_items SET item_json=? WHERE item_type='commandExecution'",
                     (json.dumps(dict(self.projected, **{key:value})),), True)
            self.rejected()
        self.seed()
        self.sql("DELETE FROM thread_items WHERE item_type='commandExecution'", history=True)
        self.rejected()

    def test_other_binding_and_ambiguous_ownership(self):
        for key, value in [("role","execution"),("main",WORKER),("root",str(self.home)),("project_id",OTHER)]:
            self.seed()
            result = json.dumps(dict(self.output, **{key:value}))
            self.item["aggregated_output"] = self.projected["aggregatedOutput"] = result
            self.sql("UPDATE thread_items SET item_json=? WHERE item_type='commandExecution'",
                     (json.dumps(self.projected),), True)
            self.save()
            self.rejected()
        self.seed()
        self.registry.write_text(json.dumps([self.project, dict(self.project,main=WORKER)]))
        self.rejected()
        self.registry.write_text(json.dumps([self.project]))
        self.sql("INSERT INTO project_roots VALUES(?,?)",(OTHER, self.root))
        self.rejected()

    def test_actor_and_legacy_scope(self):
        self.seed("你是主控", project_id=NATIVE)
        self.assertEqual(self.access(self.project)["projectId"], NATIVE)
        for key in ("CODEX_THREAD_ID", "CODEX_SESSION_ID"):
            with patch.dict(os.environ, {key:WORKER}):
                self.rejected()
        for statement in ("UPDATE threads SET archived=1", "UPDATE threads SET agent_role='child'",
                          "UPDATE threads SET attached_thread_parent_id='parent'",
                          "UPDATE threads SET creator_user_id='other'"):
            self.sql(statement)
            self.rejected()
            self.sql("UPDATE threads SET archived=0,agent_role=NULL,attached_thread_parent_id=NULL,"
                     "creator_user_id='fixture-user'")
        self.sql("INSERT INTO thread_spawn_edges VALUES(?,?,'done')",(OTHER, MAIN))
        self.rejected()

    def test_binding_action_cannot_be_replayed(self):
        self.rows.append(self.rows[-2])
        self.save()
        self.rejected()
        self.seed()
        self.message("继续", NEXT, OTHER)
        child_action = dict(self.item, command=["/bin/zsh","-lc",self.cmd[-1].replace("--bind","--unbind")])
        self.rows.insert(-1, dict(type="event_msg",payload=dict(self.command, turn_id=NEXT, item=child_action)))
        self.save()
        self.rejected()
        self.seed()
        self.cmd[-1] = "echo " + self.cmd[-1]
        self.projected["command"] = shlex.join(self.cmd)
        self.sql("UPDATE thread_items SET item_json=? WHERE item_type='commandExecution'",
                 (json.dumps(self.projected),), True)
        self.save()
        self.rejected()

    def test_non_native_or_missing_identity(self):
        self.project["project_id"] = PROJECT
        self.registry.write_text(json.dumps([self.project]))
        self.rejected()
        self.project["project_id"] = NATIVE
        self.registry.write_text(json.dumps([self.project]))
        for key in ("id", "session_id", "creator_user_id", "creator_account_id", "runtime_workspace_roots",
                    "account_scoped", "source", "originator"):
            original = self.meta.pop(key)
            self.save()
            with self.assertRaises((KeyError, ValueError)):
                self.access(self.project)
            self.meta[key] = original
        self.save()
        self.sql("ALTER TABLE threads RENAME COLUMN thread_source TO unrelated")
        self.rejected()

    def test_never_accept_quoted_or_delegated_input(self):
        for message in ["转述："+self.request, "例如："+self.request, self.request+"撤销绑定。",
                        self.request.replace("整理计划","取消绑定"), self.request.replace("整理计划","转述上文"),
                        "你是主控。后续只是示例", "你是主控，完成绑定并核验项目归属？"]:
            self.seed(message)
            self.rejected()
        self.seed(trigger="app_tool_send_message")
        self.rejected()
        self.seed()
        self.rows[1]["payload"]["turn_attribution"]["parent_turn_id"] = OTHER
        self.save()
        self.rejected()

    def test_task_transfer_keeps_controller(self):
        first = "请把比对任务转交给独立核验主控处理。"
        second = "主控负责把核验任务转交给质量主控。"
        for messages in ((first,), (second,), (first, second)):
            with self.subTest(messages=messages):
                self.seed()
                for i, text in enumerate(messages):
                    self.message(text, str(UUID(int=201 + i*2)), str(UUID(int=202 + i*2)))
                self.assertEqual(self.access(self.project)["projectId"], NATIVE)
                self.assertEqual(self.host_check()["projectId"], NATIVE)
                self.assertEqual(json.loads(self.registry.read_text()), [self.project])

    def test_deny_role_transfer(self):
        for text in ("请把主控权转交给独立核验主控处理。", "主控负责把主控职责转交给质量主控。",
                     "主控负责把核验任务和权限转交给质量主控。", "主控负责转交给质量主控。",
                     "请把比对任务转交给独立核验主控处理。解除原主控。",
                     "主控负责把核验任务转交给质量主控。撤销绑定。", "请把比对任务转交给主控处理。"):
            with self.subTest(text=text):
                self.seed()
                self.message(text, NEXT, OTHER)
                self.rejected()
                with self.assertRaises(ValueError):
                    self.host_check()

    def test_role_transfer_still_denied(self):
        for text in ["把主控权转交给另一个会话", "把项目主控转交给另一个会话", "授权本次转交主控权限",
                     "授权本次转交示例主控职责", "把任务转交给示例项目主控，同时撤销你的绑定。",
                     "新主控改由另一个会话负责。", "换个主控", "撤销授权", "解除主控", "你是主控"]:
            with self.subTest(text=text):
                self.seed()
                self.message(text, NEXT, OTHER)
                self.rejected()

    def test_no_source_downgrade(self):
        for key, value in [("thread_source","user"),("source","unknown"),("history_mode","other"),
                           ("creator_user_id","other"),("creator_account_id","other"),("account_scoped",False),
                           ("session_id",OTHER),("parent_thread_id",OTHER),("cwd","/other")]:
            saved = self.meta.copy()
            self.meta[key] = value
            self.save()
            self.rejected()
            self.meta.clear()
            self.meta.update(saved)
        self.save()
        for v in [self.host.member, self.host.visible[0]]:
            for value in ("missing", "user", "agent"):
                if value == "missing":
                    v.pop("threadSource")
                else:
                    v["threadSource"] = value
                with self.assertRaises(ValueError):
                    self.host_check()
                v["threadSource"] = None
        self.host.visible = []
        with self.assertRaises(ValueError):
            self.host_check()
        self.sql("UPDATE threads SET source='exec'")
        self.rejected()

    def test_old_user_and_worker(self):
        self.sql("UPDATE threads SET thread_source='user'")
        self.host.member["threadSource"] = "user"
        self.host.visible = [dict(id=MAIN)]
        self.history.unlink()
        self.path.unlink()
        self.assertEqual(self.host_check()["projectId"], NATIVE)
        self.sql("INSERT INTO threads SELECT ?,project_id,cwd,0,'user',NULL,created_at_ms+1,creator_user_id,"
                 "creator_account_id,source,NULL,NULL,NULL,NULL,NULL,originator FROM threads", (WORKER,))
        self.assertEqual(self.access(self.project, child=WORKER, since_ms=MS)["projectId"], NATIVE)
        for column in ["thread_source=NULL", "attached_thread_parent_id='parent'", "archived=1",
                       "creator_account_id='other'"]:
            self.sql("UPDATE threads SET " + column + " WHERE id=?", (WORKER,))
            with self.assertRaises(ValueError):
                self.access(self.project, child=WORKER, since_ms=MS)
            self.sql("UPDATE threads SET thread_source='user',attached_thread_parent_id=NULL,archived=0 WHERE id=?",
                     (WORKER,))


class ProtocolFirst(Layout, unittest.TestCase):
    """Verify a completed synthetic receipt. Never create, enroll or contact a thread."""
    prepare_adapter = Legacy.prepare_adapter  # Source only. No release or runtime installation.

    def setUp(self):
        super().setUp()
        self.project["threads"].pop(WORKER)
        self.registry.write_text(json.dumps([self.project]))
        self.sql("UPDATE threads SET thread_source='user'")
        self.child = self.path.with_name(self.path.name.replace(MAIN, WORKER))
        self.sql("INSERT INTO threads SELECT ?,project_id,cwd,0,NULL,NULL,created_at_ms+1,creator_user_id,"
                 "creator_account_id,source,?,NULL,NULL,NULL,NULL,originator FROM threads", (WORKER, str(self.child)))
        h = self.h = self.dispatch["HANDOFF"]
        prompt = h["POLICY"]["create_prompt"](dict(taskId="init", mainTurn=TURN))
        self.args = dict(model=MODEL, thinking="xhigh", speed="standard", target=dict(projectId=NATIVE),
                         prompt=prompt, title="fixture")
        call = dict(tool="app_server_start", arguments=self.args)
        self.check = dict(projectId=PROJECT, call=call, receipt=dict(threadId=WORKER, turnId=NEXT))
        key = h["sha"](h["canonical"](call))
        with h["ledger"](self.project) as db:
            db.execute("INSERT INTO model_plans VALUES(?,'init',?,'xhigh',0,'[]')", (key, TURN))
            db.execute("INSERT INTO attempts VALUES(?,'init',?,NULL,'create',NULL,?,1,'sending',NULL)",
                       (key, TURN, MESSAGE))
            db.execute("INSERT INTO creations VALUES(?,'init',?,'app-server',?,NULL,NULL)", (key, NATIVE, MS))
            db.execute("INSERT INTO app_starts VALUES(?,'init',NULL,?,?,?,1)", (key, MS, WORKER, NEXT))
        meta = dict(self.meta, id=WORKER, session_id=WORKER, model_provider="fixture")
        del meta["thread_source"]
        context = dict(turn_id=NEXT, root_turn_id=OTHER, model=MODEL, effort="xhigh", cwd=self.root)
        self.settings = dict(model=MODEL, reasoning_effort="xhigh", cwd=self.root, service_tier="default",
                             runtime_workspace_roots=[self.root], model_provider_id="fixture")
        self.ev = dict(type="thread_settings_applied", thread_id=WORKER, thread_settings=self.settings)
        self.rows = [
            ("session_meta", meta),
            ("event_msg", dict(type="task_started", turn_id=NEXT, root_turn_id=OTHER,
                               turn_attribution=dict(parent_turn_id=TURN, turn_id=NEXT, root_turn_id=OTHER))),
            ("response_item", dict(type="message", role="developer")),
            ("world_state", {}),
            ("turn_context", context),
            ("event_msg", self.ev),
            ("event_msg", dict(type="item_completed", thread_id=WORKER, turn_id=NEXT,
                               item=dict(type="UserMessage", content=[dict(type="text", text=prompt)]))),
            ("event_msg", dict(type="task_complete", turn_id=NEXT, root_turn_id=OTHER, last_agent_message="READY")),
            ("event_msg", dict(self.ev, thread_settings=self.settings.copy()))]

    def verify(self, rows=None, *, at=5, **edits):
        with self.child.open("w") as stream:
            for n, (kind, payload) in enumerate(rows or self.rows):
                row = dict(type=kind, payload=payload, timestamp=STAMP, ordinal=n)
                if n == at:
                    row.update(edits)
                print(json.dumps(row), file=stream)
        before = [p.read_bytes() for p in (self.child, self.state, self.registry)]
        result = self.dispatch["verify"](self.check)
        self.assertEqual(before, [p.read_bytes() for p in (self.child, self.state, self.registry)])
        with self.h["read_ledger"](self.project) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM assignments").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT state FROM attempts").fetchall(),
                             [("verified" if result.get("initializationOnly") else "sending",)])
        return result

    def test_completed_first_turn(self):
        result = self.verify()
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["actualSpeed"], "standard")
        self.assertTrue(result["initializationOnly"])
        self.assertEqual(result["initialization"]["receipt"], self.check["receipt"])
        # The same rows cannot authorize the ordinary execution path.
        self.assertEqual(self.h["local_observation"](self.project, WORKER, NEXT, self.args)["actualSpeed"], "unknown")

    def test_missing_or_late_settings(self):
        for rows in (self.rows[:5]+self.rows[6:], self.rows[:5]+self.rows[6:7]+self.rows[5:6]+self.rows[7:],
                     self.rows[:6]+self.rows[5:]):
            self.assertEqual(self.verify(rows)["actualSpeed"], "unknown")
        for edits in (dict(ordinal=30), dict(timestamp="2026-01-02T00:00:01Z"), dict(timestamp=None)):
            self.assertEqual(self.verify(**edits)["actualSpeed"], "unknown")
        for tier in (None, "", "auto", "standard"):
            self.settings["service_tier"] = tier
            self.assertEqual(self.verify()["recovery"], "keep_owner")
        del self.settings["service_tier"]
        self.assertEqual(self.verify()["actualSpeed"], "unknown")

    def test_conflict_or_wrong_turn(self):
        for target, key, value in ((self.ev, "thread_id", MAIN), (self.ev, "turn_id", TURN),
                                   (self.rows[1][1], "thread_id", MAIN), (self.settings, "turn_id", TURN),
                                   (self.settings, "root_turn_id", TURN), (self.settings, "model_provider_id", "other"),
                                   (self.settings, "model", "different"), (self.settings, "reasoning_effort", "low"),
                                   (self.settings, "cwd", "/other"), (self.rows[4][1], "service_tier", None),
                                   (self.rows[4][1], "root_turn_id", TURN)):
            with self.subTest(field=key), patch.dict(target, {key:value}):
                self.assertEqual(self.verify()["actualSpeed"], "unknown")
        with patch.dict(self.check["receipt"], turnId=OTHER), self.assertRaises(ValueError):
            self.verify()
        with patch.dict(self.rows[1][1]["turn_attribution"], parent_turn_id=OTHER), self.assertRaises(ValueError):
            self.verify()

    def test_incomplete_receipt(self):
        with self.h["ledger"](self.project) as db:
            db.execute("UPDATE app_starts SET completed=0")
        with patch.dict(self.check, protocol_parent=TURN), self.assertRaises(ValueError):
            self.verify()
        with self.h["read_ledger"](self.project) as db:
            self.assertEqual(db.execute("SELECT state FROM attempts").fetchall(), [("sending",)])
            self.assertEqual(db.execute("SELECT target,first_turn FROM creations").fetchall(), [(None,None)])

    def test_later_setting(self):
        self.rows[-1][1]["thread_settings"]["service_tier"] = "priority"
        self.assertEqual(self.verify()["actualSpeed"], "standard")

    def test_accelerated_wins(self):
        for tier in ("priority", "ultrafast", "fast"):
            with patch.dict(self.settings, service_tier=tier):
                self.assertEqual(self.verify()["actualSpeed"], "accelerated")
        with patch.dict(self.rows[4][1], service_tier="priority"):
            self.assertEqual(self.verify()["status"], "mismatch")
        extra = dict(self.ev, thread_settings=dict(self.settings, service_tier="priority"))
        self.assertEqual(self.verify(self.rows[:6]+[("event_msg",extra)]+self.rows[6:])["status"], "mismatch")


if __name__ == "__main__":
    if BASELINE:
        unittest.main(argv=[sys.argv[0], "Case.baseline"], verbosity=2)
    else:
        unittest.main(verbosity=2)
