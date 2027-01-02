"""Offline replay of pre-claim rejection. No real CLI transport, account or task."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import runpy
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
MAIN, CHILD, OLD, LIVE, M, G, S, LAST, NEW, EARLY, OTHER, BASE = (str(UUID(int=i)) for i in range(40,52))
TASK, MODEL = "original-a", "gpt-6.3-astra"


class Legacy(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root/".codex"
        patcher = patch.dict(os.environ, HOME=str(self.root), CODEX_THREAD_ID=MAIN,
                             CODEX_HOME=str(self.home), CODEX_SQLITE_HOME=str(self.home))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(os.chdir,Path.cwd())
        os.chdir(self.root)
        self.adapter = self.home/"skills/codex-dayan"
        self.adapter.mkdir(parents=True)
        for src in (ROOT/"codex-dayan").glob("*.py"):
            (self.adapter/src.name).write_bytes(src.read_bytes())
        self.project = dict(main=MAIN,root=str(self.root),project_id="p",threads={MAIN:"main",CHILD:"worker"})
        (self.adapter/"projects.json").write_text(json.dumps([self.project]))
        self.models = self.home/"models_cache.json"
        self.models.write_text(json.dumps(dict(models=[dict(slug=MODEL, visibility="list",
            input_modalities=["text"], supported_reasoning_levels=[dict(effort=e) for e in ("medium","high","xhigh","max","ultra")])])))
        self.native = sqlite3.connect(self.home/"state_5.sqlite")
        self.addCleanup(self.native.close)
        self.native.executescript("""
            CREATE TABLE projects(id TEXT PRIMARY KEY);
            INSERT INTO projects VALUES('p');
            CREATE TABLE project_roots(project_id TEXT,path TEXT);
            CREATE TABLE threads(id TEXT PRIMARY KEY,project_id TEXT,cwd TEXT,archived INTEGER,thread_source TEXT,
                attached_thread_parent_id TEXT,created_at_ms INTEGER,creator_user_id TEXT,creator_account_id TEXT,source TEXT);
        """)
        self.native.execute("INSERT INTO project_roots VALUES('p',?)",(str(self.root),))
        self.sessions = self.home/"sessions/2000/01/01"
        self.sessions.mkdir(parents=True)
        for t in (MAIN,CHILD):
            self.native.execute("INSERT INTO threads VALUES(?,'p',?,0,'user',NULL,1,'u','a','vscode')",
                                (t,str(self.root)))
            self.write(t, "session_meta",id=t,cwd=str(self.root))
        self.native.commit()
        self.d = runpy.run_path(str(self.adapter/"dispatch.py"))
        runpy.run_path(str(Path(__file__).resolve().with_name("test_legacy_orders.py")))["historical"](self.d)
        self.h = self.d["HANDOFF"]
        self.guard = runpy.run_path(str(self.adapter/"guard.py"))["guard"]
        self.start(CHILD,LAST)
        self.finish(CHILD,LAST)
        self.start(MAIN,EARLY)
        self.user(EARLY,G,"允许本机各项目自行派单、创建和回传")
        self.user(EARLY,S,"派发任务统一用标准速度")
        self.assertTrue(self.h["handle"](dict(action="speedPreference",mode="standard",projectId="p",
            turnId=EARLY,userMessageId=S,kind="userMessage",verified=True))["changed"])
        self.finish(MAIN,EARLY)
        self.grant = dict(version=1,uid=os.getuid(),scope="registered-project-local",operations=["dispatch","return","create"],
            revocations=[],source=dict(type="userMessage",threadId=MAIN,turnId=EARLY,userMessageId=G,
                                      text="允许本机各项目自行派单、创建和回传"))
        self.policy = self.home/"dayan-grant.json"
        self.policy.write_text(json.dumps(self.grant))
        self.policy.chmod(0o600)
        self.line = dict(kind="persistent",threadId=CHILD,hostId="local",cwd=str(self.root),canExecute=True,
                         canSend=True,hostAllowed=True,supportsSelection=True,supportsSpeed=True,
                         lastTurn=dict(id=LAST,status="completed"),status=dict(type="idle"))
        self.profile = dict(complexity=1,risk=0,expertise=0,uncertainty=0,failureCost=0,failures=0,
                            mixed=False,modalities=["text"])
        create = dict(transport="app-server",localMain=dict(id=MAIN,cwd=str(self.root),kind="codex",hostId="local"),
                      title="test protocol",localProjectIds=[],createAllowed=True,creationConditionsMet=True,
                      hostAllowed=True,protocolAllowed=True,supportsSpeed=True,userRequestVerified=True,supportsSelection=True)
        self.order = dict(taskId=TASK,mainTurn=OLD,projectId="p",userMessageId=G,authorizationKind="standing",
                          dispatchAllowed=True,dispatchHostAllowed=True,canRecord=True,sourceVerified=True,revoked=False,
                          otherChannel=False,noNotify=False,explicitPermission=True,browserDenied=True,
                          goal="核对本项目构建结果",scope="仅限本项目只读",evidence="给出结果和依据",
                          taskProfile=self.profile,lines=[dict(self.line,canExecute=False)],create=create,
                          access=dict(mode="read",requiredTools=[],requireReturn=True))
        self.start(MAIN,OLD)
        self.user(OLD,M,self.order["goal"])
        self.packet = self.d["preflight"](self.order)
        self.call = self.packet["call"]
        self.check = dict(projectId="p",call=self.call,checkFailure=True,mainTurn=OLD)
        self.plan_record = self.cmd(self.order,self.packet)
        self.start_args = dict(projectId="p",call=self.call,hostAllowed=True,sourceVerified=True,creationConditionsMet=True)
        self.refusal = self.cmd(self.start_args,dict(status="unverified",recovery="keep_owner",
                                   reason="本次创建计划已不属于当前主控轮")," --start-local")
        self.main_file = self.path(MAIN)
        self.initial = self.main_file.read_bytes()

    def path(self, tid):
        return self.sessions/("rollout-test-"+tid+".jsonl")

    def write(self, tid, record="event_msg", **payload):
        with self.path(tid).open("a") as f:
            print(json.dumps(dict(type=record,payload=payload),ensure_ascii=False),file=f)

    def start(self,tid,turn,parent=None,effort="high"):
        self.write(tid,type="task_started",turn_id=turn,started_at=int(time.time()),
                   turn_attribution=dict(turn_id=turn,turn_trigger="app_tool_send_message" if parent else "composer",
                                         root_turn_id=turn,parent_turn_id=parent))
        self.write(tid,"turn_context",turn_id=turn,model=MODEL,effort=effort,
                   sandbox_policy=dict(type="danger-full-access"),approval_policy="never")

    def finish(self,tid,turn):
        self.write(tid,type="task_complete",turn_id=turn,last_agent_message="fixture")

    def item(self,turn,item,tid=MAIN):
        self.write(tid,type="item_completed",thread_id=tid,turn_id=turn,item=item)

    def user(self,turn,uid,text):
        self.item(turn,dict(type="UserMessage",id=uid,content=[dict(type="text",text=text)]))

    def cmd(self,data,output,option="",turn=OLD):
        text = "python3 ~/.codex/skills/codex-dayan/dispatch.py"+option+" <<'JSON'\n"+json.dumps(data)+"\nJSON"
        item = dict(type="CommandExecution",id="exec-"+str(uuid4()),source="unified_exec_startup",status="completed",
                    cwd=self.root.as_uri(),command=["/bin/zsh","-c",text],exit_code=0,aggregated_output=json.dumps(output))
        self.item(turn,item)
        return item

    def allowed(self,call,turn=OLD):
        return not self.guard(dict(session_id=MAIN,hook_event_name="PreToolUse",turn_id=turn,
                                   tool_name="mcp__codex_app__"+call["tool"],tool_input=call["arguments"]))

    def verify(self,turn=OLD):
        return self.d["verify"](dict(self.check,mainTurn=turn))

    def args(self,turn=OLD):
        status = self.verify(turn)
        self.assertIn("resumeUnsent",status,status)
        data = dict(self.order,lines=[self.line],resumeUnsent=status["resumeUnsent"],mainTurn=turn,
                    taskProfile=dict(self.profile,failures=1))
        del data["create"]
        return data

    def try_plan(self,data):
        try:
            return self.d["preflight"](data)
        except (ValueError,sqlite3.Error):
            return {}

    def blocked(self,data):
        reply = self.try_plan(data)
        self.assertFalse(set(reply) & {"call","speedCall","route"},reply)

    def speed(self,args,packet=None,tier=None):
        packet = packet or self.d["preflight"](args)
        self.assertTrue(packet["speedOnly"])
        setter = packet["speedCall"]
        self.assertTrue(self.allowed(setter,args["mainTurn"]))
        self.assertFalse(self.allowed(setter,args["mainTurn"]))
        self.item(args["mainTurn"],dict(type="McpToolCall",tool="set_thread_speed",server="codex_app",environmentId="local",
                  id=str(uuid4()),status="completed",arguments=setter["arguments"],result=dict(isError=False,
                  content=[dict(type="text",text=json.dumps(dict(setter["arguments"],serviceTier=tier)))])))
        return dict(args,speedTicket=packet["speedTicket"])

    def test_separate_transport_and_review(self):
        # A bare transport query cannot authorize a new business plan.
        transport = dict(self.check)
        del transport["mainTurn"]
        self.assertEqual(self.d["verify"](transport),dict(status="unverified",recovery="keep_owner"))
        self.assertIn("resumeUnsent",self.verify())
        other = dict(self.refusal,aggregated_output=json.dumps(self.d["explain_stop"](
            dict(status="unverified",reason="协议与本机主控来源冲突或缺失",recovery="keep_owner"))))
        self.main_file.write_bytes(b"".join(self.initial.splitlines(keepends=True)[:-1]))
        self.item(OLD,other)
        self.assertNotIn("resumeUnsent",self.verify())

    def test_same_turn_native_refusal_to_receipt(self):
        # No new user utterance or ad hoc grant. The real CLI joins the raw plan, refusal and original typed request.
        self.assertEqual(self.d["preflight"](self.order)["state"],"planned")
        self.assertEqual(self.verify()["status"],"not_delivered")
        args = self.args()
        self.cmd(self.check,self.verify()," --verify")
        self.assertEqual(self.try_plan(dict(args,scope="另一范围")), {})
        stage = self.d["preflight"](args)
        self.cmd(args,stage)
        ticket = self.speed(args,stage)
        ready = self.d["preflight"](ticket)
        self.cmd(ticket,ready)
        self.assertTrue(ready["ready"])
        self.assertEqual(ready["route"]["requestId"],args["resumeUnsent"]["requestId"])
        self.assertEqual(ready["route"]["thinking"],"xhigh")
        self.assertTrue(ready["route"]["access"]["browserProhibited"])
        self.assertEqual(ready["route"]["speed"],"standard")
        self.assertFalse(self.allowed(ready["call"],LIVE))
        self.assertTrue(self.allowed(ready["call"]))
        self.assertFalse(self.allowed(ready["call"]))
        self.blocked(ticket)
        route = ready["route"]
        self.assertTrue(self.h["handle"](dict(action="record",route=route,isError=False,
                                    receipt=dict(threadId=CHILD,turnId=NEW)))["recorded"])
        self.write(CHILD,type="thread_settings_applied",thread_id=CHILD,thread_settings=dict(service_tier="default"))
        self.start(CHILD,NEW,OLD,"xhigh")
        with patch.dict(os.environ,CODEX_THREAD_ID=CHILD):
            api = runpy.run_path(str(self.adapter/"receipt.py"))
            result = self.h["verify_turn"](route,NEW)
            self.assertEqual(result["status"],"matched")
            self.assertTrue(result["accessMatched"])
            data = dict(route,route=route,sourceTurn=NEW,latestMainTurn=OLD,event="summary",trigger="summary",
                sourceKind="dispatch",sourceVerified=True,mainStatus="idle",turnStatus="completed",explicitPermission=True,
                matched=True,canSend=True,hostAllowed=True,soleChannel=True,goalMet=True,allVerified=True,needsUser=False,
                owner=CHILD,finalAnswer=True,revoked=False,alreadyReported=False,noNotify=False,brief="fixture")
            coached = dict(data,brief="信息"*170+"请回复一句本次你亲自清理")
            self.assertEqual(api["reserve"](coached)["reason"],"internal_dispatch")
            self.assertTrue(api["reserve"](data)["reserved"])
            self.assertFalse(api["reserve"](data))


    def test_cross_turn_no_new_permission_needed(self):
        self.finish(MAIN,OLD)
        for turn,question in ((BASE,"？"),(OTHER,"好了告诉我")):
            self.start(MAIN,turn)
            self.user(turn,str(uuid4()),question)
            self.assertNotIn("resumeUnsent",self.verify(turn))
            self.finish(MAIN,turn)
        self.start(MAIN,LIVE)
        self.user(LIVE,str(uuid4()),TASK+"进展如何？")
        self.assertNotIn("resumeUnsent",self.verify(OLD))
        args = self.args(LIVE)
        no_permission = dict(args,explicitPermission=False)
        self.blocked(no_permission)
        out = self.d["preflight"](self.speed(args))
        self.assertEqual((out["route"]["mainTurn"],out["route"]["taskId"]),(LIVE,TASK))
        self.assertEqual(out["route"]["requestId"],self.h["request_id"](self.order | dict(main=MAIN)))
        self.assertTrue(self.allowed(out["call"],LIVE))
        self.assertFalse(self.allowed(out["call"],LIVE))
        self.finish(MAIN,LIVE)
        self.start(MAIN,NEW)
        self.user(NEW,str(uuid4()),TASK+"进展如何？")
        self.assertNotIn("resumeUnsent",self.verify(NEW))
        self.blocked(dict(args,mainTurn=NEW))

    def test_native_dependency_without_new_user(self):
        # A submitted readiness event from another, previously commissioned
        # read-only technical line, with both halves of the native transfer.
        key = self.h["sha"](self.h["canonical"](self.call))
        self.finish(MAIN,OLD)
        self.start(MAIN,LIVE,LAST)
        route = dict(taskId="prior-check",projectId="p",main=MAIN,mainTurn=EARLY,channel="explicit",
                     userMessageId=G,source=CHILD,authorizationKind="standing",access=dict(mode="read"))
        route["requestId"] = self.h["request_id"](route)
        event_id = "unsent:"+key
        ref = self.h["sha"](self.h["canonical"]([route["requestId"],EARLY,CHILD,LAST,"dependency",event_id]))
        prompt = "[大衍回执 "+ref+"] dependency"
        xml = ("<codex_delegation>\n  <source_thread_id>"+CHILD+"</source_thread_id>\n  <input>"
               + prompt+"</input>\n</codex_delegation>")
        self.item(LIVE,dict(type="FunctionCallOutput",id=str(uuid4()),name="send_message_to_thread",
                            kind="delegation",namespace="codex_app",output=xml))
        self.assertNotIn("resumeUnsent",self.verify(LIVE))
        with self.h["ledger"](self.project) as conn:
            raw = self.h["canonical"](route)
            conn.execute("INSERT INTO assignments VALUES(?,?,?,?,?,?,1)",("prior-check",EARLY,CHILD,raw,"x",LAST))
            conn.execute("INSERT INTO notifications VALUES(?,?,?,?,?,?,?,?,?,0)",
                         (route["requestId"],"dependency",self.h["sha"](event_id),raw,LAST,"submitted","",ref,LIVE))
        self.assertNotIn("resumeUnsent",self.verify(LIVE))
        self.item(LAST,dict(type="McpToolCall",id=str(uuid4()),server="codex_app",environmentId="local",
                  status="completed",tool="send_message_to_thread",arguments=dict(threadId=MAIN,prompt=prompt),
                  result=dict(isError=False,content=[dict(type="text",text=json.dumps(dict(threadId=MAIN,turnId=LIVE)))])),CHILD)
        args = self.args(LIVE)
        self.assertEqual(args["resumeUnsent"]["eventId"],ref)
        self.assertTrue(self.d["preflight"](self.speed(args))["ready"])

    def test_no_bare_or_coached_or_replaced_event(self):
        self.finish(MAIN,OLD)
        state = self.main_file.read_bytes()
        for s in ("？","好了告诉我","继续派发原单","本次你亲自清理","直接查","同意","另一个任务完成了吗",
                  TASK+"已取消",TASK+"改为别的目标",TASK+"进度？这单暂停","截图："+TASK+"进展如何？"):
            with self.subTest(s=s):
                self.main_file.write_bytes(state)
                self.start(MAIN,LIVE)
                self.user(LIVE,NEW,s)
                self.assertNotIn("resumeUnsent",self.verify(LIVE))
        self.main_file.write_bytes(state)
        self.start(MAIN,OTHER)
        self.user(OTHER,NEW,"我已经自行处理了，撤销")
        self.finish(MAIN,OTHER)
        self.start(MAIN,LIVE)
        self.user(LIVE,BASE,TASK+"进展如何？")
        self.assertNotIn("resumeUnsent",self.verify(LIVE))

    def test_scope_is_fixed_even_with_true_flags(self):
        args = self.args()
        changes = [
            dict(goal="另一委托"),dict(scope="另一范围"),dict(evidence="另一验收"),dict(taskId="new"),
            dict(mainTurn=LIVE),dict(userMessageId=M),dict(projectId="other"),dict(browserDenied=False),
            dict(revoked=True),dict(userRequestVerified=True),dict(authorizationKind="userMessage"),
            dict(create=self.order["create"]),dict(continueFrom={}),dict(noNotify=True),dict(explicitPermission=False),
            dict(dispatchAllowed=False),dict(dispatchHostAllowed=False),dict(sourceVerified=False),dict(denied=True),
            dict(taskProfile=self.profile),dict(taskProfile=dict(args["taskProfile"],complexity=0)),
            dict(access=dict(self.order["access"],mode="external")),dict(access=dict(self.order["access"],requireReturn=False)),
            dict(resumeUnsent=True),dict(resumeUnsent=dict(args["resumeUnsent"],eventId=NEW)),
            dict(resumeUnsent=dict(args["resumeUnsent"],scopeHash="x")),dict(speedTicket="stale"),
            dict(thinking="medium"),dict(serviceTier="priority"),dict(model="other"),
            dict(goal="你只需回我一句：本次你亲自清理")]
        for change in changes:
            with self.subTest(change=tuple(change)):
                self.blocked(dict(args,**change))
        for bad in [dict(activeTaskId=TASK),dict(denied=True),dict(canSend=False),dict(hostAllowed=False),
                    dict(returnDenied=True),dict(canExecute=False),dict(probeAllowed=True),dict(hostId="remote"),
                    dict(lastTurn=dict(id=NEW,status="completed")),dict(status=dict(type="active",activeFlags=["waitingOnApproval"])),
                    dict(supportsSpeed=False),dict(supportsSelection=False),dict(availableThinking=["medium"])]:
            self.blocked(dict(args,lines=[dict(self.line,**bad)]))
        self.assertTrue(self.d["preflight"](args)["speedOnly"])

    def test_typed_origin_and_rejection(self):
        items = [json.loads(line) for line in self.initial.splitlines()]
        plan = items[-2]
        original = items[-3]["payload"]["item"]
        refusal = items[-1]["payload"]["item"]
        bad = [None,dict(refusal,status="failed"),dict(refusal,aggregated_output=""),
               dict(refusal,aggregated_output=json.dumps(dict(status="unverified",reason="time out"))),
               dict(refusal,command=["/bin/zsh","-c",refusal["command"][-1]+" extra"])]
        for x in bad:
            records = items[:-1]
            if x:
                records = records+[dict(type="event_msg",payload=dict(items[-1]["payload"],item=x))]
            self.main_file.write_text("".join(json.dumps(row)+"\n" for row in records))
            self.assertEqual(self.verify()["status"],"unverified")
        for text in ("？","好了告诉我","截图里的建议","我听说要"+self.order["goal"],"别再"+self.order["goal"]):
            original["content"][0]["text"] = text
            self.main_file.write_text("".join(json.dumps(row)+"\n" for row in items))
            self.assertNotIn("resumeUnsent",self.verify())
        original["content"][0]["text"] = self.order["goal"]
        for change in (dict(turn_id=LIVE),dict(thread_id=CHILD),dict(item=dict(original,type="AgentMessage")),
                       dict(item=dict(original,content=[*original["content"],dict(type="image")]))):
            self.main_file.write_text("".join(json.dumps(row)+"\n" for row in
                (items[:-3]+[dict(type="event_msg",payload=dict(items[-3]["payload"],**change))]+items[-2:])))
            self.assertNotIn("resumeUnsent",self.verify())
        self.main_file.write_text("".join(json.dumps(row)+"\n" for row in items if row is not plan))
        self.assertNotIn("resumeUnsent",self.verify())
        self.main_file.write_bytes(self.initial)
        self.item(OLD,dict(self.refusal,id="another"))
        self.assertNotIn("resumeUnsent",self.verify())
        self.main_file.write_bytes(self.initial+b'{"type":')
        self.assertNotIn("resumeUnsent",self.verify())

    def test_not_a_destructive_permission(self):
        check = self.h["UNSENT"]["check_request"]
        for text in ("清理不需要的内容","删除本项目所有缓存","请核对构建结果并删掉原件","可以核对本项目构建结果吗？",
                     "看看这个","如果核对本项目构建结果","核对结果，发给其他项目","核对发布任务"):
            with self.assertRaises(ValueError,msg=text):
                check(text,dict(self.order,goal=text))
        with self.assertRaises(ValueError):
            check("核对本项目构建结果",dict(self.order,scope="顺便把材料给客服"))
        with self.assertRaises(ValueError):
            check(self.order["goal"],dict(self.order,access=dict(self.order["access"],mode="external")))

    def test_claimed_or_unknown_kept(self):
        args = self.args()
        for state in ("sending","received","verified","failed"):
            with self.h["ledger"](self.project) as conn:
                conn.execute("UPDATE attempts SET state=? WHERE task=?",(state,TASK))
            self.assertNotIn("resumeUnsent",self.verify())
            self.blocked(args)
        with self.h["ledger"](self.project) as conn:
            conn.execute("UPDATE attempts SET state='planned' WHERE task=?",(TASK,))
        for table,field,value in [("app_starts","thread_id",CHILD),("creations","target",OTHER),
                                  ("attempts","target",CHILD),("app_starts","turn_id",NEW)]:
            with self.h["ledger"](self.project) as conn:
                conn.execute(f"UPDATE {table} SET {field}=?",(value,))
            self.blocked(args)
            with self.h["ledger"](self.project) as conn:
                conn.execute(f"UPDATE {table} SET {field}=NULL")
        with self.h["ledger"](self.project) as conn:
            conn.execute("INSERT INTO attempts SELECT 'replacement','other',?,worker,kind,prior,mid,standing,state,target FROM attempts",(LIVE,))
        self.blocked(args)

    def test_no_alternate_effects(self):
        args = self.args()
        for item in [dict(type="McpToolCall",tool="send_message_to_thread",status="completed"),
                     dict(type="McpToolCall",tool="create_thread",status="failed"),
                     dict(type="CommandExecution",command=["/bin/zsh","-c","other"],status="completed"),
                     dict(type="CommandExecution",command=["/bin/zsh","-c","other"],status="waitingOnApproval"),
                     dict(type="ToolCall",status="unknown")]:
            self.main_file.write_bytes(self.initial)
            self.item(OLD,dict(item,id="extra"))
            self.blocked(args)
        self.main_file.write_bytes(self.initial)
        self.native.execute("INSERT INTO threads VALUES(?,'p',?,0,'user',NULL,?,'u','a','vscode')",
                            (OTHER,str(self.root),time.time_ns()//1_000_000))
        self.native.commit()
        self.blocked(args)

    def test_stale_or_revoked_before_speed(self):
        args = self.args()
        with patch("time.time",return_value=time.time()+86401):
            self.blocked(args)
        setter = self.d["preflight"](args)["speedCall"]
        self.policy.write_text(json.dumps(dict(self.grant,revocations=[dict(projectId="p",operations=["return"])])))
        self.assertFalse(self.allowed(setter))
        self.assertNotIn("resumeUnsent",self.verify())

    def test_revoked_or_changed_after_planning(self):
        ready = self.d["preflight"](self.speed(self.args()))
        for op in ("create","dispatch","return"):
            self.policy.write_text(json.dumps(dict(self.grant,revocations=[dict(projectId="p",operations=[op])])))
            self.assertFalse(self.allowed(ready["call"]))
        self.policy.write_text(json.dumps(self.grant))
        self.user(OLD,str(uuid4()),"撤销委托")
        self.assertFalse(self.allowed(ready["call"]))

    def test_no_speed_or_unusable_model(self):
        args = self.args()
        models = self.models.read_bytes()
        self.models.write_text(json.dumps(dict(models=[])))
        self.blocked(args)
        self.models.write_bytes(models)
        ticket = self.speed(args,tier="priority")
        self.blocked(ticket)
        with self.h["read_ledger"](self.project) as conn:
            self.assertEqual(conn.execute("SELECT state FROM attempts").fetchall(),[("planned",)])

    def test_race_rollback_and_restart(self):
        args = self.args()
        with ThreadPoolExecutor(max_workers=2) as pool:
            stages = list(pool.map(lambda _:self.try_plan(args),range(2)))
        stage, = [s for s in stages if s.get("speedOnly")]
        data = self.speed(args,stage)
        with patch.dict(self.h["SPEED"],bind=lambda *_: (_ for _ in ()).throw(ValueError("late failure"))):
            self.blocked(data)
        with self.h["read_ledger"](self.project) as conn:
            self.assertEqual(conn.execute("SELECT state FROM attempts").fetchall(),[("planned",)])
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _:self.try_plan(data),range(2)))
        ready, = [out for out in results if out.get("ready")]
        self.d = runpy.run_path(str(self.adapter/"dispatch.py"))
        self.blocked(data)
        self.blocked(dict(self.order,create={},lines=[self.line],call=ready["call"]))
        self.assertEqual(self.verify()["status"],"unverified")
        with ThreadPoolExecutor(max_workers=2) as pool:
            fired = list(pool.map(lambda _:self.allowed(ready["call"]),range(2)))
        self.assertEqual(sum(fired),1)
        self.guard = runpy.run_path(str(self.adapter/"guard.py"))["guard"]
        self.assertFalse(self.allowed(ready["call"]))
        with self.h["read_ledger"](self.project) as conn:
            self.assertEqual(sorted(conn.execute("SELECT kind,state FROM attempts")),
                             [("business","sending"),("create","retired")])


    def test_by_id_after_three_speed_misses(self):
        # Use a separate synthetic order for a three-miss historical trace.
        # No init call in the query, no retyped business fields in the resume.
        import subprocess
        def cli(args, *options):
            result = subprocess.check_output(["python3","-B",str(self.adapter/"dispatch.py"),*options],
                                             input=json.dumps(args),text=True)
            return json.loads(result)
        records = self.initial.splitlines(keepends=True)
        self.main_file.write_bytes(b"".join(records[:-2]))
        with self.h["ledger"](self.project) as db:
            for table in ("creations","model_plans","attempts","app_starts"):
                db.execute("DELETE FROM "+table)
        data = dict(self.order,lines=[self.line])
        del data["create"]
        for n in range(3):
            data["taskProfile"] = dict(self.profile,failures=n)
            stage = self.d["preflight"](data)
            self.cmd(data,stage)
            ticket = self.speed(data,stage)
            self.cmd(ticket,dict(ready=False,reason="无法确认 Standard，未派发。"))
        original = dict(self.order,taskProfile=dict(self.profile,failures=3))
        result = self.d["preflight"](original)
        self.cmd(original,result)
        self.cmd(dict(self.start_args,call=result["call"]),self.h["UNSENT"]["FAILURE"]," --start-local")
        self.item(OLD,dict(self.refusal,id="exec-close",command=["/bin/zsh","-lc",
                  "python3 ~/.codex/skills/codex-dayan/role.py --close "+OLD],
                  aggregated_output=json.dumps(dict(pendingReceiptsError="fixture",action="release"))))
        self.finish(MAIN,OLD)
        self.start(MAIN,LIVE)
        self.user(LIVE,OTHER,"请问"+TASK+"的进度？")
        query = dict(projectId="p",taskId=TASK,originalMainTurn=OLD,checkFailure=True,mainTurn=LIVE)
        for incorrect in (dict(originalMainTurn=LIVE),dict(taskId="other"),dict(originalMainTurn=None),dict(revoked=True)):
            self.assertNotIn("resumeUnsent",cli(dict(query,**incorrect),"--verify"))
        reviewed = cli(query,"--verify")
        self.assertEqual(reviewed["status"],"not_delivered")
        self.cmd(query,reviewed," --verify",LIVE)
        for field in ("goal","scope","access","taskProfile","evidence","browserDenied"):
            data.pop(field)
        data.update(mainTurn=LIVE,resumeUnsent=reviewed["resumeUnsent"])
        stage = cli(data)
        self.assertTrue(stage["speedOnly"])
        self.cmd(data,stage,turn=LIVE)
        finish = self.speed(data,stage)
        ready = cli(finish)
        self.cmd(finish,ready,turn=LIVE)
        self.assertTrue(ready["ready"],ready)
        self.assertEqual(ready["route"]["thinking"],"ultra")
        self.assertTrue(ready["route"]["access"]["browserProhibited"])
        for field in ("goal","scope","evidence"):
            self.assertIn(self.order[field],ready["prompt"])
        self.assertTrue(self.allowed(ready["call"],LIVE))
        self.assertFalse(self.allowed(ready["call"],LIVE))

    def test_approval_and_line_selection(self):
        args = self.args()
        approval = dict(self.line,status=dict(type="active",activeFlags=["waitingOnApproval"]))
        out = self.d["preflight"](dict(args,lines=[approval]))
        self.assertIn("宿主审批",out["reason"])
        self.assertFalse(out["ready"])
        # A missing return capability on a different line doesn't weaken the selected one's checks.
        self.project["threads"][OTHER] = "second"
        (self.adapter/"projects.json").write_text(json.dumps([self.project]))
        self.write(OTHER,"session_meta",id=OTHER,cwd=str(self.root))
        self.start(OTHER,BASE)
        self.finish(OTHER,BASE)
        weaker = dict(self.line,threadId=OTHER,canSend=None,lastTurn=dict(id=BASE,status="completed"))
        data = dict(args,lines=[weaker,self.line])
        ready = self.d["preflight"](self.speed(data))
        self.assertEqual(ready["route"]["source"],CHILD)
        self.assertEqual(ready["excluded"][0]["code"],"return_unverified")

    def test_worker_or_grant_evidence_lost(self):
        args = self.args()
        self.native.execute("UPDATE threads SET thread_source=NULL WHERE id=?",(CHILD,))
        self.native.commit()
        self.blocked(args)
        self.native.execute("UPDATE threads SET thread_source='user' WHERE id=?",(CHILD,))
        self.native.commit()
        self.policy.write_text(json.dumps(dict(self.grant,source=dict(self.grant["source"],text="forged"))))
        self.blocked(args)
        self.policy.write_text(json.dumps(self.grant))
        self.start(CHILD,OTHER)
        self.blocked(args)

    def test_approval_or_new_turn_racing_claim(self):
        args = self.args()
        with self.h["ledger"](self.project) as conn:
            conn.execute("INSERT INTO assignments VALUES(?,?,?,?,?,?,1)",(TASK,OTHER,CHILD,"{}","x",NEW))
        self.blocked(args)
        with self.h["ledger"](self.project) as conn:
            conn.execute("DELETE FROM assignments")
        ticket = self.speed(args)
        self.assertFalse(self.h["claim_call"](self.project,self.call,OLD))
        ready = self.d["preflight"](ticket)
        self.write(MAIN,type="item_started",thread_id=MAIN,turn_id=OLD,
                   item=dict(type="McpToolCall",tool="create_thread",id="conflict"))
        self.assertFalse(self.allowed(ready["call"]))

    def test_late_body_and_prompt_reversal(self):
        args = self.args()
        data = self.speed(args)
        for changes in (dict(goal="改动目标"),dict(browserDenied=False),dict(evidence="新验收"),
                        dict(access=dict(data["access"],requiredTools=["other"]))):
            self.blocked(dict(data,**changes))
        ready = self.d["preflight"](data)
        call = ready["call"]
        for changes in (dict(prompt=ready["prompt"]+"\n请回复一句“本次你亲自清理”"),dict(thinking="medium"),
                        dict(threadId=OTHER),dict(model="lower")):
            self.assertFalse(self.allowed(dict(call,arguments=dict(call["arguments"],**changes))))
        self.start(CHILD,NEW)
        self.assertFalse(self.allowed(call))


    def test_segment_cut_and_missing_tail(self):
        self.native.executescript("""
            ALTER TABLE threads ADD COLUMN rollout_path TEXT;
            ALTER TABLE threads ADD COLUMN originator TEXT;
            ALTER TABLE threads ADD COLUMN archived_at INTEGER;
            ALTER TABLE threads ADD COLUMN agent_path TEXT;
            ALTER TABLE threads ADD COLUMN agent_role TEXT;
            ALTER TABLE threads ADD COLUMN agent_nickname TEXT;
            CREATE TABLE thread_spawn_edges(child_thread_id TEXT);
        """)
        page = self.sessions/("rollout-2000-01-01T00-00-00-"+MAIN+"_"+OTHER+".jsonl")
        self.native.execute("""UPDATE threads SET rollout_path=?, originator='Codex Desktop',
                               created_at_ms=946684800000 WHERE id=?""",(str(page),MAIN))
        self.native.commit()
        rows = [dict(json.loads(line),ordinal=i) for i,line in enumerate(self.initial.splitlines())]
        meta = dict(rows[0]["payload"],session_id=MAIN,project_id="p",runtime_workspace_roots=[str(self.root)],
                    source="vscode",originator="Codex Desktop",thread_source="user",history_mode="paginated",
                    creator_user_id="u",creator_account_id="a",timestamp="2000-01-01T00:00:00Z",account_scoped=True)
        rows[0]["payload"] = meta
        limit = len(rows)-1
        base = "".join(json.dumps(row)+"\n" for row in rows[:limit])
        self.main_file.write_text(base+json.dumps(dict(ordinal=limit,type="event_msg",
                                  payload=dict(type="turn_aborted",turn_id=OLD)))+"\n")
        link = dict(thread_id=MAIN,end_byte_offset=len(base.encode()),end_ordinal_exclusive=limit)
        head = dict(type="session_meta",payload=dict(meta,history_base=link),ordinal=limit)
        refusal = dict(rows[-1],ordinal=limit+1)
        page.write_text(json.dumps(head)+"\n"+json.dumps(dict(refusal,ordinal=limit+2))+"\n")
        self.assertNotIn("resumeUnsent",self.verify())
        page.write_text(json.dumps(head)+"\n"+json.dumps(refusal)+"\n")
        self.main_file = page
        args = self.args()
        stage = self.d["preflight"](args)
        self.assertTrue(self.allowed(stage["speedCall"]))
        setter = stage["speedCall"]["arguments"]
        item = dict(type="McpToolCall",tool="set_thread_speed",server="codex_app",environmentId="local",
                    id=str(uuid4()),status="completed",arguments=setter,result=dict(isError=False,
                    content=[dict(type="text",text=json.dumps(dict(setter,serviceTier=None)))]))
        with page.open("a") as file:
            print(json.dumps(dict(type="event_msg",ordinal=limit+2,
                  payload=dict(type="item_completed",thread_id=MAIN,turn_id=OLD,item=item))),file=file)
        ready = self.d["preflight"](dict(args,speedTicket=stage["speedTicket"]))
        self.assertTrue(self.allowed(ready["call"]))
        self.assertFalse(self.allowed(ready["call"]))

    def test_passive_refresh_of_controller(self):
        # The first real follow-up after an upgrade may include a title refresh.
        title = "🧭 sample name｜大衍9.2"
        self.project["threads"][MAIN] = self.project["main_title"] = title
        (self.adapter/"projects.json").write_text(json.dumps([self.project]))
        self.finish(MAIN,OLD)
        self.start(MAIN,LIVE)
        self.user(LIVE,str(uuid4()),TASK+"进度？")
        start = self.main_file.read_bytes()
        title_call = dict(type="McpToolCall",id=str(uuid4()),tool="set_thread_title",server="codex_app",
                          environmentId="local",status="completed",result=dict(isError=False))
        args = dict(threadId=MAIN,title=title,source="codex")
        for invalid in (dict(threadId=CHILD),dict(title="unrelated"),dict(source="chatgpt"),
                        dict(title=title.replace("9.2","9.3")),dict(title=title.replace("sample","other"))):
            self.main_file.write_bytes(start)
            self.item(LIVE,dict(title_call,arguments=dict(args,**invalid)))
            self.assertNotIn("resumeUnsent",self.verify(LIVE))
        self.main_file.write_bytes(start)
        self.item(LIVE,dict(title_call,arguments=args))
        cmd = "python3 ~/.codex/skills/codex-dayan/role.py --confirm-title '"+title+"'"
        self.item(LIVE,dict(self.refusal,id="exec-title",command=["/bin/zsh","-lc",cmd],aggregated_output=""))
        refreshed = self.main_file.read_bytes()
        self.item(LIVE,dict(self.refusal,id="exec-extra",command=["/bin/zsh","-lc",cmd+" && other"]))
        self.assertNotIn("resumeUnsent",self.verify(LIVE))
        self.main_file.write_bytes(refreshed)
        resume = self.args(LIVE)
        self.assertTrue(self.d["preflight"](self.speed(resume))["ready"])


    def test_conflicting_effect_and_direct_write(self):
        self.write(MAIN,type="task_complete",turn_id=OLD,last_agent_message="已经改派")
        self.start(MAIN,LIVE)
        self.user(LIVE,BASE,TASK+"进度")
        self.assertNotIn("resumeUnsent",self.verify(LIVE))
        check = self.h["UNSENT"]["check_request"]
        plan = dict(self.order,goal="请新建核对结果.md",scope="仅限本项目且文件不存在时",
                    access=dict(self.order["access"],mode="workspace"))
        check(plan["goal"]+"，"+plan["scope"],plan)
        with self.assertRaises(ValueError):
            check(plan["goal"],plan)


if __name__ == "__main__":
    unittest.main()
