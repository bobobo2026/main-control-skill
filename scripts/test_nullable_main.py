"""Offline nullable controller checks. --baseline expects an unmodified 4.20 checkout."""
from contextlib import closing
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
