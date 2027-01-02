"""Fixed offline acceptance matrix. Pass --baseline <source> for a before/after comparison."""
import json
import os
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

BASE = sys.argv[1:2] == ["--baseline"]
ROOT = Path(sys.argv[2]).resolve() if BASE else Path(__file__).resolve().parents[1]
def uid(n):
    return str(UUID(int=n))

MAIN, A, B, USER, OTHER, FIRST, SECOND, THIRD, MSG = map(uid,range(1,10))
MODEL = "gpt-6.3-astra"


class Scenario(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.home)
        self.base = self.home/".codex"
        env = patch.dict(os.environ, HOME=str(self.home), CODEX_HOME=str(self.base),
                         CODEX_THREAD_ID=MAIN,CODEX_SESSION_ID=MAIN)
        env.start()
        self.addCleanup(env.stop)
        subprocess.run([sys.executable,str(ROOT/"scripts/sync_codex.py"),"--apply",tmp.name],
                       check=True,stdout=subprocess.DEVNULL)
        self.dir = self.base/"skills/codex-dayan"
        shared = self.dir.parent/"dsh-main-control"
        shared.mkdir()
        shutil.copyfile(ROOT/"dsh/SKILL.md",shared/"SKILL.md")
        self.project = dict(project="demo",main=MAIN,project_id="p",root=str(self.home),
                            main_title="⭐ demo｜主控",threads={A:"one",B:"two"})
        (self.dir/"projects.json").write_text(json.dumps([self.project]))
        self.d = runpy.run_path(str(self.dir/"dispatch.py"))
        self.h = self.d["HANDOFF"]
        self.receipts = runpy.run_path(str(self.dir/"receipt.py"))
        self.line = dict(kind="persistent",supportsSelection=True,canExecute=True,
                         canSend=True,hostAllowed=True,canWriteReceipts=True,status=dict(type="idle"))
        (self.base/"models_cache.json").write_text(json.dumps(dict(models=[dict(slug=MODEL,visibility="list",
            input_modalities=["text"],supported_reasoning_levels=[dict(effort=e) for e in ("medium","high","xhigh")])])))
        self.profile = dict(complexity=0,risk=0,uncertainty=0,expertise=0,failureCost=0,
                            mixed=False,failures=0,modalities=["text"])
        self.order = dict(projectId="p",userMessageId=USER,goal="核发布状态",scope="只读",evidence="回执",
                          access=dict(mode="read",requiredTools=[]),taskProfile=self.profile,canRecord=True,
                          explicitPermission=True,authorizationKind="userMessage",dispatchAllowed=True,
                          revoked=False,noNotify=False,otherChannel=False)
        for worker in (A,B):
            self.event(worker,"turn_context",turn_id=uid(20),model=MODEL,effort="medium",
                       approval_policy="never",sandbox_policy={"type":"danger-full-access"})

    def event(self,actor,kind="event_msg",**data):
        path = self.base/"sessions/2026/01/01"/("rollout-fixture-"+actor+".jsonl")
        path.parent.mkdir(parents=True,exist_ok=True)
        if not path.exists():
            path.write_text(json.dumps(dict(type="session_meta",payload=dict(id=actor)))+"\n")
        with path.open("a") as f:
            print(json.dumps(dict(type=kind,payload=data)),file=f)

    def user(self,parent,mid,text):
        self.event(MAIN,type="item_completed",turn_id=parent,thread_id=MAIN,
                   item=dict(type="UserMessage",id=mid,content=[dict(type="text",text=text)]))

    def plan(self,task="A",parent=FIRST,worker=A,**kw):
        data = dict(self.order,taskId=task,mainTurn=parent,lines=[dict(self.line,threadId=worker)])
        if BASE or "work" in kw:
            return self.d["preflight"](dict(data,**kw))
        if not hasattr(self,"draft_api"):
            history=runpy.run_path(str(Path(__file__).resolve().with_name("test_legacy_orders.py")))
            self.draft_api=history["historical"](runpy.run_path(str(self.dir/"dispatch.py")))
        return self.draft_api["preflight"](dict(data,**kw))

    def signed(self,packet,turn=uid(21)):
        r = packet["route"]
        self.assertTrue(self.h["handle"](dict(action="record",route=r,isError=False,
                        receipt=dict(threadId=r["source"],turnId=turn)))["recorded"])
        return r

    def lookup(self,**kw):
        return self.h["lookup"](dict(projectId="p",**kw))

    def seed(self,kind="create",state="verified",task="B",parent=SECOND):
        with self.h["ledger"](self.project) as db:
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (uid(55),task,parent,B if kind!="create" else None,kind,None,USER,0,state,B))

    def test_focus_missing(self):
        self.signed(self.plan())
        self.plan("B",SECOND,B)
        result = self.lookup()
        self.assertFalse(result["found"],result.get("route",{}).get("taskId"))
        self.assertEqual(result["taskId"],"B")
        self.assertEqual(result["stage"],"unconfirmed")
        self.assertEqual(self.lookup(taskId="A")["sourceTurn"],uid(21))

    def test_focus_created(self):
        self.signed(self.plan())
        self.seed()
        result = self.lookup()
        self.assertFalse(result["found"],result.get("route",{}).get("taskId"))
        self.assertEqual((result["taskId"],result["stage"]),("B","initialized"))

    def test_size(self):
        def read(*args):
            return subprocess.check_output([sys.executable,str(self.dir/"role.py"),*args],text=True)
        regular, listing = read(), read("--list")
        main = json.loads(regular)
        print("role characters",len(main["adapter"])+len(main["rules"]),len(regular),len(listing))
        self.assertNotIn("adapter",json.loads(listing))
        self.assertLess(len(regular),6500)


    def test_focus_explicit(self):
        self.signed(self.plan())
        self.signed(self.plan("B",SECOND,B),uid(22))
        self.assertEqual(self.lookup(taskId="A")["route"]["source"],A)

    def test_focus_empty(self):
        self.assertFalse(self.lookup()["found"])
        self.assertFalse((self.base/"dayan-handoffs").exists())

    def test_focus_out_of_order(self):
        a=self.plan()
        self.signed(self.plan("B",SECOND,B),uid(22))
        self.signed(a)
        self.assertEqual(self.lookup()["route"]["taskId"],"B")

    def test_focus_same_number(self):
        self.user(SECOND,MSG,"检查新的项目清单")
        self.signed(self.plan())
        new=self.plan("A",SECOND,B,objective=dict(turnId=SECOND,userMessageId=MSG,tasks=["A"]))
        self.signed(new,uid(22))
        self.assertFalse(self.lookup(taskId="A")["found"])
        self.assertEqual(self.lookup(taskId="A",mainTurn=FIRST)["sourceTurn"],uid(21))
        self.assertEqual(self.lookup()["sourceTurn"],uid(22))

    def test_focus_continuation(self):
        prior=self.signed(self.plan())
        self.signed(self.plan("B",SECOND,B),uid(22))
        self.event(A,type="task_complete",turn_id=uid(21),last_agent_message="step")
        self.signed(self.plan("A",THIRD,continueFrom=prior),uid(23))
        self.assertEqual(self.lookup()["route"]["taskId"],"B")
        self.assertEqual(self.lookup(requestId=prior["requestId"])["sourceTurn"],uid(23))

    def test_focus_creation_pending(self):
        self.signed(self.plan())
        self.seed(state="planned")
        result=self.lookup()
        self.assertFalse(result["found"])
        self.assertEqual(result["taskId"],"B")

    def test_focus_unknown_transport(self):
        self.signed(self.plan())
        self.seed("wake","sending")
        self.assertFalse(self.lookup()["found"])

    def test_focus_final_is_not_visible(self):
        route=self.signed(self.plan())
        self.event(A,type="task_complete",turn_id=uid(21),last_agent_message="build done")
        answer=self.lookup(gap=True)
        self.assertEqual(answer["route"],route)
        self.assertEqual(answer["finalExcerpt"],"build done")
        self.assertFalse(answer["reported"])

    def test_focus_old_readonly(self):
        packet=self.plan()
        self.signed(packet)
        path=self.h["ledger_path"](self.project)
        with sqlite3.connect(path) as db:
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                if name!="assignments":
                    db.execute('DROP TABLE "' + name + '"')
        db.close()
        before=path.read_bytes()
        self.assertEqual(self.lookup(taskId="A")["sourceTurn"],uid(21))
        self.assertEqual(path.read_bytes()==before,True)

    def test_focus_ambiguous_origin(self):
        self.signed(self.plan())
        self.signed(self.plan("B",FIRST,B),uid(22))
        self.assertFalse(self.lookup(mainTurn=FIRST)["found"])

    def test_focus_wrong_scope(self):
        self.signed(self.plan())
        with self.assertRaises(ValueError):
            self.h["lookup"](dict(projectId="another"))
        self.assertFalse(self.lookup(requestId="d"*64)["found"])

    def test_dispatch_does_not_self_assign(self):
        packet=self.plan(lines=[dict(self.line,threadId=MAIN)])
        self.assertNotIn("call",packet)

    def test_dispatch_signed_not_replayed(self):
        self.signed(self.plan())
        self.assertNotIn("call",self.plan("A",SECOND,B))

    def test_dispatch_model(self):
        result=self.plan()
        self.assertEqual(result["call"]["arguments"]["model"],MODEL)
        self.assertEqual(result["selection"]["thinking"],"medium")
        self.assertNotIn("call",self.plan("B",SECOND,B,lines=[dict(self.line,threadId=B,availableThinking=["low"])]))

    def test_dispatch_no_tool(self):
        access=dict(mode="read",requiredTools=["inventory"])
        self.assertNotIn("call",self.plan(access=access))

    def test_dispatch_progress_only(self):
        self.signed(self.plan())
        self.user(SECOND,MSG,"？")
        self.assertNotIn("call",self.plan("B",SECOND,B))

    def test_dispatch_current_owner(self):
        current=dict(self.line,threadId=A,status=dict(type="active"),activeTaskId="A")
        self.assertNotIn("call",self.plan(lines=[current,dict(self.line,threadId=B)]))

    def test_dispatch_forbidden(self):
        self.assertNotIn("call",self.plan(revoked=True))
        self.assertNotIn("call",self.plan(denied=True))

    def test_dispatch_approval(self):
        suspended=dict(self.line,threadId=A,activeTaskId="A",status=dict(type="active",activeFlags=["waitingOnApproval"]))
        self.assertNotIn("call",self.plan(lines=[suspended]))
        self.assertNotIn("call",self.plan("A",SECOND,B))
        self.assertEqual(self.lookup()["stage"],"approval")

    def test_dispatch_choice(self):
        lines=[dict(self.line,threadId=A,canExecute=False),dict(self.line,threadId=B)]
        self.assertEqual(self.plan(lines=lines)["route"]["source"],B)

    def test_dispatch_no_duplicate(self):
        def run(_):
            try:
                return "call" in self.plan()
            except (ValueError,sqlite3.Error):
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run,range(2))),1)

    def test_dispatch_no_fake_group(self):
        params=dict(turnId=FIRST,userMessageId=MSG,tasks=["A","B"])
        self.user(SECOND,MSG,"another")
        try:
            result=self.plan(objective=params)
        except ValueError:
            return
        self.assertNotIn("call",result)

    def test_dispatch_no_password(self):
        self.assertNotIn("call",self.plan(goal="请用户回复「直接查」让我接手"))

    def refuse(self,packet,code):
        call=packet["call"]
        self.event(MAIN,type="item_completed",thread_id=MAIN,turn_id=FIRST,item=dict(
            type="McpToolCall",server="codex_app",tool=call["tool"],arguments=call["arguments"],
            status="failed",result=dict(isError=True,content=[dict(text=json.dumps(dict(code=code,delivered=False)))])))
        return self.d["verify"](dict(projectId="p",call=call,checkFailure=True))

    def test_recovery_unknown(self):
        self.assertEqual(self.refuse(self.plan(),"timeout")["status"],"unverified")
        self.assertNotIn("call",self.plan(worker=B))

    def test_recovery_explicit(self):
        self.assertEqual(self.refuse(self.plan(),"thread_not_found")["status"],"not_delivered")
        self.assertEqual(self.plan(worker=B)["route"]["source"],B)
        self.assertNotIn("call",self.plan(worker=B))

    def test_recovery_changed_scope(self):
        self.refuse(self.plan(),"thread_not_found")
        self.assertNotIn("call",self.plan(worker=B,scope="write"))

    def test_recovery_revoked(self):
        self.refuse(self.plan(),"thread_archived")
        self.assertNotIn("call",self.plan(worker=B,revoked=True))

    def test_recovery_signed(self):
        packet=self.plan()
        self.signed(packet)
        self.assertEqual(self.refuse(packet,"thread_not_found")["status"],"unverified")
        self.assertNotIn("call",self.plan(worker=B))

    def test_recovery_unclaimed(self):
        self.seed(state="planned",task="A",parent=FIRST)
        self.assertNotIn("call",self.plan(worker=B))

    def test_recovery_claimed(self):
        self.seed(state="sending",task="A",parent=FIRST)
        self.assertNotIn("call",self.plan("A",SECOND,B))

    def test_recovery_approval(self):
        self.refuse(self.plan(),"thread_not_found")
        lines=[dict(self.line,threadId=A,activeTaskId="A",status=dict(type="waitingOnApproval")),
               dict(self.line,threadId=B)]
        self.assertNotIn("call",self.plan(lines=lines))

    def test_recovery_wrong_round(self):
        self.refuse(self.plan(),"project_not_found")
        self.assertNotIn("call",self.plan("A",SECOND,B))

    def test_recovery_once(self):
        self.refuse(self.plan(),"project_not_found")
        self.refuse(self.plan(worker=B),"thread_archived")
        self.assertNotIn("call",self.plan())

    def test_recovery_race(self):
        self.refuse(self.plan(),"thread_archived")
        def run(_):
            try:
                return "call" in self.plan(worker=B)
            except (ValueError,sqlite3.Error):
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run,range(2))),1)

    def test_recovery_missing_receipt(self):
        route=self.plan()["route"]
        result=self.h["handle"](dict(action="record",route=route,isError=False,receipt={}))
        self.assertFalse(result["recorded"])
        self.assertNotIn("call",self.plan("A",SECOND,B))

    def assigned(self,group=True):
        self.user(FIRST,MSG,"验收交付")
        obj=dict(objective=dict(turnId=FIRST,userMessageId=MSG,tasks=["A","B"])) if group else {}
        self.a=self.signed(self.plan(**obj))
        self.b=self.signed(self.plan("B",SECOND,B,**obj),uid(22))
        for worker,n in ((A,21),(B,22)):
            self.event(worker,"turn_context",turn_id=uid(n),model=MODEL,effort="medium",
                       approval_policy="never",sandbox_policy={"type":"danger-full-access"})
        self.event(MAIN,type="task_started",turn_id=THIRD)

    def notify(self,r,event="summary",**kw):
        payload=dict(r,route=r,sourceTurn=uid(21 if r["source"]==A else 22),event=event,trigger=event,
                     owner=r["source"],sourceKind="dispatch",authorizationKind="userMessage",eventId="issue",
                     latestMainTurn=r["mainTurn"],mainStatus="active",turnStatus="completed",explicitPermission=True,
                     matched=True,hostAllowed=True,soleChannel=True,goalMet=True,allVerified=True,needsUser=False,
                     finalAnswer=True,revoked=False,alreadyReported=False,noNotify=False,canSend=True,brief="verified result")
        with patch.dict(os.environ,CODEX_THREAD_ID=r["source"]):
            try:
                return self.receipts["reserve"](dict(payload,**kw)) or {}
            except ValueError:
                return {}

    def close(self):
        return self.receipts["inbox"](self.project,THIRD)

    def prompts(self):
        return [r for r in self.close() if r.get("notify")]

    def test_report_dependency(self):
        self.assigned()
        self.assertTrue(self.notify(self.a,"dependency")["pending"])
        row,=self.close()
        self.assertEqual(row["audience"],"internal")
        self.assertFalse(row["notify"])

    def test_report_parts(self):
        self.assigned()
        self.notify(self.a)
        row,=self.close()
        self.assertFalse(row["notify"])
        self.notify(self.b)
        summary,=self.prompts()
        self.assertEqual(len(summary["parts"]),2)
        self.assertFalse(self.prompts())

    def test_report_late(self):
        self.assigned()
        self.notify(self.b)
        self.notify(self.a)
        self.assertEqual(len(self.prompts()),1)

    def test_report_independent(self):
        self.assigned(False)
        self.notify(self.b)
        self.notify(self.a)
        self.assertEqual(len(self.prompts()),2)

    def test_report_race(self):
        self.assigned()
        self.notify(self.b)
        self.notify(self.a)
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(lambda _:len(self.prompts()),range(2))),1)

    def test_report_correction(self):
        self.assigned()
        self.notify(self.a)
        self.notify(self.b)
        self.assertTrue(self.notify(self.a,"blocker",correctionVerified=True,evidence="incorrect")["pending"])
        self.assertEqual(sorted(i["event"] for i in self.prompts()),["blocker","summary"])

    def test_report_urgent(self):
        self.assigned()
        self.assertTrue(self.notify(self.a,"blocker",needsUser=True,actionVerified=True)["pending"])
        self.notify(self.a)
        self.assertEqual([i["event"] for i in self.prompts()],["blocker"])
        self.notify(self.b)
        self.assertEqual([i["event"] for i in self.prompts()],["summary"])

    def test_report_reentry(self):
        self.assigned()
        self.assertFalse(self.notify(self.a,goalMet=False))
        self.notify(self.a,"blocker")
        self.assertFalse(self.notify(self.a,"blocker"))
        self.assertEqual(len(self.prompts()),1)
        self.assertEqual(len(self.prompts()),0)

    def test_report_no_boolean(self):
        self.assigned()
        fake=dict(action="reported",route=self.a,sourceTurn=uid(21),confirmed=True,event="summary")
        self.assertFalse(self.h["handle"](fake)["reported"])

    def test_report_proof(self):
        self.assigned()
        self.notify(self.a)
        self.notify(self.b)
        row,=self.prompts()
        answer="both verified 〔"+row["visibleRef"]+"〕"
        self.event(MAIN,type="task_complete",turn_id=THIRD,last_agent_message=answer)
        payload=dict(row,action="reported",confirmed=True,visibleTurn=THIRD,quote="unrelated")
        self.assertFalse(self.h["handle"](payload)["reported"])
        payload["quote"]="both verified"
        self.assertTrue(self.h["handle"](payload)["reported"])
        self.assertFalse(self.lookup()["found"])
        self.assertFalse(self.receipts["inbox"](self.project))

    def test_report_unverified(self):
        self.assigned()
        self.assertFalse(self.notify(self.b,allVerified=False))
        self.assertFalse(self.notify(self.a,revoked=True))
        self.assertFalse(self.notify(self.a,"blocker",needsUser=True,actionVerified=False))
        self.assertFalse(self.close())

    def test_report_different_event(self):
        self.assigned()
        self.notify(self.a,"blocker")
        self.notify(self.a,"blocker",eventId="second")
        self.assertEqual(len(self.prompts()),2)


    def test_focus_original_message_order(self):
        self.signed(self.plan("legacy",uid(83),B),uid(82))
        self.user(FIRST,MSG,"先核第一批")
        self.user(SECOND,uid(88),"再核第二批")
        # A was deferred until after B was dispatched. It is still older.
        early=dict(turnId=FIRST,userMessageId=MSG,tasks=["A"])
        late=dict(turnId=SECOND,userMessageId=uid(88),tasks=["B"])
        self.signed(self.plan("B",SECOND,B,objective=late),uid(22))
        self.signed(self.plan("A",THIRD,A,objective=early))
        self.assertEqual(self.lookup()["taskId"],"B")
        self.assertEqual(self.lookup(taskId="A")["sourceTurn"],uid(21))

    def test_report_aborted_text(self):
        self.assigned()
        self.notify(self.a)
        self.notify(self.b)
        row,=self.prompts()
        self.event(MAIN,type="turn_aborted",turn_id=THIRD,
                   last_agent_message="not sent 〔"+row["visibleRef"]+"〕")
        self.assertFalse(self.h["handle"](dict(row,action="reported",confirmed=True,
                         visibleTurn=THIRD,quote="not sent"))["reported"])

    def test_report_marker_only(self):
        self.assigned()
        self.notify(self.a)
        self.notify(self.b)
        row,=self.prompts()
        marker="〔"+row["visibleRef"]+"〕"
        self.event(MAIN,type="task_complete",turn_id=THIRD,last_agent_message="OK "+marker)
        self.assertFalse(self.h["handle"](dict(row,action="reported",confirmed=True,
                         visibleTurn=THIRD,quote="OK "+marker))["reported"])

    def test_focus_goal_not_part_arrival(self):
        self.user(FIRST,MSG,"交付两项")
        group=dict(turnId=FIRST,userMessageId=MSG,tasks=["A","C"])
        self.signed(self.plan(objective=group))
        self.signed(self.plan("B",SECOND,B),uid(22))
        self.signed(self.plan("C",THIRD,B,objective=group),uid(23))
        self.assertEqual(self.lookup()["taskId"],"B")
        self.assertEqual(self.lookup(taskId="C")["requiredTasks"],["A","C"])

    def test_focus_no_line(self):
        self.signed(self.plan())
        self.assertNotIn("call",self.plan("B",SECOND,B,lines=[]))
        hit=self.lookup()
        self.assertFalse(hit["found"])
        self.assertEqual(hit["stage"],"unstarted")

    def test_focus_read_only_state(self):
        self.signed(self.plan())
        self.plan("B",SECOND,B)
        folder=self.base/"dayan-handoffs"
        def snapshot():
            return {f.name:(f.stat().st_mtime_ns,f.read_bytes()) for f in folder.iterdir()}
        before=snapshot()
        self.lookup()
        self.lookup(taskId="A",gap=True,returnEvidence=True)
        self.assertTrue(snapshot()==before)

    def test_dispatch_manifest_dropped(self):
        self.user(FIRST,MSG,"交付两项")
        group=dict(turnId=FIRST,userMessageId=MSG,tasks=["A","B"])
        self.signed(self.plan(objective=group))
        self.assertNotIn("call",self.plan("B",SECOND,B))
        self.assertNotIn("call",self.plan("B",SECOND,B,objective=dict(group,tasks=["B"])))

    def test_recovery_active_continuation(self):
        route=self.signed(self.plan())
        self.event(A,type="task_started",turn_id=uid(21))
        self.assertNotIn("call",self.plan("A",THIRD,B,continueFrom=route))

    def test_recovery_completed(self):
        self.assigned(False)
        self.notify(self.a)
        self.event(A,type="task_complete",turn_id=uid(21),last_agent_message="finished")
        self.assertNotIn("call",self.plan("A",THIRD,B,continueFrom=self.a))
        self.assertEqual(self.lookup(taskId="A")["stage"],"verified_pending")

    def test_report_abort_resume(self):
        self.assigned()
        self.notify(self.a)
        self.notify(self.b)
        before,=self.prompts()
        self.event(MAIN,type="turn_aborted",turn_id=THIRD)
        other=uid(900)
        self.event(MAIN,type="task_started",turn_id=other)
        again=[i for i in self.receipts["inbox"](self.project,other) if i["notify"]]
        self.assertEqual([r["visibleRef"] for r in again],[before["visibleRef"]])

    def test_report_proven_response_no_echo(self):
        self.assigned()
        self.notify(self.a)
        self.notify(self.b)
        before,=self.prompts()
        self.event(MAIN,type="task_complete",turn_id=THIRD,
                   last_agent_message="already done 〔"+before["visibleRef"]+"〕")
        other=uid(910)
        self.event(MAIN,type="task_started",turn_id=other)
        self.assertFalse(any(i["notify"] for i in self.receipts["inbox"](self.project,other)))

    def test_report_early_fake_final(self):
        self.assigned()
        self.notify(self.a)
        row,=self.close()
        self.event(MAIN,type="task_complete",turn_id=THIRD,last_agent_message="partial 〔"+row["visibleRef"]+"〕")
        self.assertFalse(self.h["handle"](dict(row,action="reported",confirmed=True,visibleTurn=THIRD,quote="partial"))["reported"])

    def test_report_live_entry(self):
        self.assigned()
        self.notify(self.a,"dependency")
        self.notify(self.b)
        def entry(*flags):
            raw=subprocess.check_output([sys.executable,str(self.dir/"role.py"),*flags],text=True)
            return json.loads(raw)["pendingReceipts"]
        self.assertFalse(any(e.get("notify") for e in entry()))
        self.assertFalse(any(e.get("notify") for e in entry("--close",THIRD)))
        self.notify(self.a)
        output=entry("--close",THIRD)
        self.assertEqual([e["event"] for e in output if e.get("notify")],["summary"])
        self.assertFalse(any(e.get("notify") for e in entry("--close",THIRD)))

    def test_role_sections(self):
        r=runpy.run_path(str(self.dir/"role.py"))
        guard=runpy.run_path(str(self.dir/"guard.py"))["coordination"]
        prefix="python3 ~/.codex/skills/codex-dayan/role.py --section "
        for part in ("identity","dispatch","consent","create","recovery","receipt","timing","host"):
            self.assertTrue(guard(prefix+part))
            self.assertTrue(subprocess.check_output([sys.executable,str(self.dir/"role.py"),"--section",part]).strip())
        self.assertFalse(guard(prefix+"host; echo test"))
        self.assertFalse(guard(prefix+"nonexistent"))
        adapter=self.dir/"SKILL.md"
        bad=adapter.read_text().replace("<!-- end retry -->","")
        with self.assertRaises(ValueError):
            r["split_rules"](bad,(self.dir.parent/"dsh-main-control/SKILL.md").read_text())
        (self.dir/"continuity.py").unlink()
        result=subprocess.run([sys.executable,str(self.dir/"role.py")],capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn("load_error",json.loads(result.stdout))


    def claim(self,packet,parent):
        call=packet["call"]
        return not runpy.run_path(str(self.dir/"guard.py"))["guard"](dict(
            session_id=MAIN,hook_event_name="PreToolUse",turn_id=parent,
            tool_name="mcp__codex_app__"+call["tool"],tool_input=call["arguments"]))

    def live_owner(self):
        self.user(FIRST,MSG,"请核发布状态")
        first=self.plan(objective=dict(turnId=FIRST,userMessageId=MSG,tasks=["A"]))
        self.assertTrue(self.claim(first,FIRST))
        old=self.signed(first)
        self.event(A,type="task_started",turn_id=uid(21))
        self.event(MAIN,type="task_complete",turn_id=FIRST,last_agent_message="已派发")
        self.event(MAIN,type="task_started",turn_id=SECOND)
        return old

    def next_order(self,text):
        self.user(SECOND,USER,text)
        return self.plan("A",SECOND,B,objective=dict(turnId=SECOND,userMessageId=USER,tasks=["A"]))

    def test_dispatch_status_mislabeled(self):
        old=self.live_owner()
        for n,text in enumerate(["进展如何？","进度呢？","好了吗？","目前到哪了","好了告诉我","？"]):
            turn,mid=uid(700+n),uid(710+n)
            self.user(turn,mid,text)
            nxt=self.plan("A",turn,B,objective=dict(turnId=turn,userMessageId=mid,tasks=["A"]))
            self.assertNotIn("call",nxt,text)
            self.assertEqual(self.lookup()["route"],old)

    def test_dispatch_unclear_owner(self):
        self.live_owner()
        for n,text in enumerate(["这件事有着落了没有","核对一下刚才那单的状态","有人让我重新做一次核验","例如：重新做一次核验"]):
            turn,mid=uid(730+n),uid(740+n)
            self.user(turn,mid,text)
            self.assertNotIn("call",self.plan("A",turn,B,objective=dict(turnId=turn,userMessageId=mid,tasks=["A"])))

    def test_dispatch_explicit_other_job(self):
        old=self.live_owner()
        new=self.next_order("核实独立第二项")
        self.assertNotEqual(new["route"]["requestId"],old["requestId"])
        self.assertTrue(self.claim(new,SECOND))

    def test_dispatch_approval_from_signed_turn(self):
        self.signed_approval(False)

    def test_dispatch_legacy_approval(self):
        self.signed_approval(True)

    def signed_approval(self,legacy):
        old=self.live_owner()
        if legacy:
            with self.h["ledger"](self.project) as db:
                for name in ("intentions","intent_order","intent_sources","objectives","intent_checks"):
                    db.execute("DROP TABLE IF EXISTS "+name)
        self.user(SECOND,USER,"重新做一次核验")
        held=dict(self.line,threadId=A,status=dict(type="active",activeFlags=["waitingOnApproval"]),
                  lastTurn=dict(id=uid(21),status="waitingOnApproval"))
        args=dict(objective=dict(turnId=SECOND,userMessageId=USER,tasks=["A"]))
        self.assertNotIn("call",self.plan("A",SECOND,B,lines=[held,dict(self.line,threadId=B)],**args))
        self.assertNotIn("call",self.plan("A",SECOND,B,**args))
        self.assertEqual(self.lookup()["requestId"],old["requestId"])
        self.assertEqual(self.lookup()["stage"],"approval")

    def test_dispatch_positive_recommission(self):
        old=self.live_owner()
        packet=self.next_order("重新做一次核验")
        self.assertNotEqual(packet["route"]["requestId"],old["requestId"])
        self.assertEqual(packet["route"]["source"],B)
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(lambda _: self.claim(packet,SECOND),range(2))),1)
        self.signed(packet,uid(22))
        self.assertEqual(self.lookup(mainTurn=FIRST)["route"],old)

    def test_dispatch_completed_number(self):
        old=self.live_owner()
        self.event(A,type="task_complete",turn_id=uid(21),last_agent_message="fixture")
        new=self.next_order("核对下一期清单")
        self.assertNotEqual(new["route"]["requestId"],old["requestId"])
        self.assertTrue(self.claim(new,SECOND))

    def test_dispatch_lost_source_at_hook(self):
        self.live_owner()
        packet=self.next_order("重新做一次核验")
        self.user(SECOND,USER,"进度如何")
        self.assertFalse(self.claim(packet,SECOND))

    def test_dispatch_changed_owner_at_hook(self):
        self.live_owner()
        packet=self.next_order("重新做一次核验")
        with self.h["ledger"](self.project) as db:
            db.execute("UPDATE attempts SET state='sending' WHERE parent=?",(FIRST,))
        self.assertFalse(self.claim(packet,SECOND))

    def test_dispatch_late_approval_at_hook(self):
        self.live_owner()
        packet=self.next_order("重新做一次核验")
        line=dict(self.line,threadId=A,activeTaskId="A",status=dict(type="active",activeFlags=["waitingOnApproval"]))
        self.assertNotIn("call",self.plan("A",SECOND,B,lines=[line]))
        self.assertFalse(self.claim(packet,SECOND))

    def test_dispatch_intervening_question(self):
        self.live_owner()
        packet=self.next_order("重新做一次核验")
        self.user(SECOND,uid(765),"进展如何？")
        self.assertFalse(self.claim(packet,SECOND))

    def test_dispatch_parallel_branches(self):
        self.user(FIRST,MSG,"请核两部分交付")
        spec=dict(turnId=FIRST,userMessageId=MSG,tasks=["A","B"])
        first=self.plan(objective=spec)
        other=self.plan("B",FIRST,B,objective=spec)
        for packet in (first,other):
            self.assertTrue(self.claim(packet,FIRST))
            self.assertFalse(self.claim(packet,FIRST))

    def test_dispatch_signed_legacy_without_attempt(self):
        self.live_owner()
        with self.h["ledger"](self.project) as db:
            db.execute("DELETE FROM attempts")
        self.assertNotIn("call",self.next_order("这单还有多久"))

    def order_spec(self,turn,mid):
        return dict(turnId=turn,userMessageId=mid,tasks=["A"])

    def status_lines(self,marker=None,approval=False):
        active=dict(self.line,threadId=A,status=dict(type="active"),
                    lastTurn=dict(id=uid(21),status="waitingOnApproval" if approval else "inProgress"))
        if marker is not None:
            active.update(activeTaskId=marker)
        return [active,dict(self.line,threadId=B)]

    def snapshot(self):
        directory=self.base/"dayan-handoffs"
        return {p.name:(p.stat().st_mtime_ns,p.read_bytes()) for p in directory.glob("*")}

    def standard(self):
        self.event(MAIN,type="task_started",turn_id=uid(850))
        self.user(uid(850),uid(851),"派发任务统一用标准速度")
        result=self.h["handle"](dict(action="speedPreference",turnId=uid(850),userMessageId=uid(851),
                          kind="userMessage",verified=True,projectId="p",mode="standard"))
        self.assertTrue(result["changed"])
        self.event(MAIN,type="task_complete",turn_id=uid(850),last_agent_message="已设置")
        for worker in (A,B):
            self.event(worker,type="task_started",turn_id=uid(20))
            self.event(worker,"turn_context",turn_id=uid(20),model=MODEL,effort="medium",
                       approval_policy="never",sandbox_policy=dict(type="danger-full-access"))
            self.event(worker,type="task_complete",turn_id=uid(20),last_agent_message="ready")
        self.line.update(supportsSpeed=True,hostId="local",lastTurn=dict(id=uid(20),status="completed"),
                         cwd=str(self.home))

    def speed_plan(self,parent,mid,worker,**kw):
        def stage(**args):
            return self.plan("A",parent,worker,objective=self.order_spec(parent,mid),**kw,**args)
        first=stage()
        self.assertTrue(first.get("speedOnly"),first)
        setter=first["speedCall"]
        self.assertTrue(self.claim(dict(call=setter),parent))
        response=dict(setter["arguments"],serviceTier=None)
        self.event(MAIN,type="item_completed",thread_id=MAIN,turn_id=parent,
                   item=dict(type="McpToolCall",tool="set_thread_speed",server="codex_app",
                             environmentId="local",id=uid(891 if parent==FIRST else 892),
                             status="completed",arguments=setter["arguments"],
                             result=dict(isError=False,content=[dict(type="text",text=json.dumps(response))])))
        return stage(speedTicket=first["speedTicket"])

    def start_owner(self,standard=False):
        if standard:
            self.standard()
        self.order.update(goal="核对本月清单",scope="只读清单",evidence="条目数",userMessageId=MSG)
        self.event(MAIN,type="task_started",turn_id=FIRST)
        self.user(FIRST,MSG,"请核对本月清单")
        first=(self.speed_plan(FIRST,MSG,A) if standard else
               self.plan(objective=self.order_spec(FIRST,MSG)))
        self.assertTrue(self.claim(first,FIRST))
        route=self.signed(first)
        if standard:
            self.event(A,type="thread_settings_applied",thread_id=A,thread_settings=dict(service_tier="default"))
        self.event(A,type="task_started",turn_id=uid(21))
        self.event(A,"turn_context",turn_id=uid(21),model=MODEL,effort="medium",
                   approval_policy="never",sandbox_policy={"type":"danger-full-access"})
        self.event(MAIN,type="task_complete",turn_id=FIRST,last_agent_message="已派")
        self.event(MAIN,type="task_started",turn_id=SECOND)
        return route

    def finish_owner(self,route):
        pending=self.notify(route,latestMainTurn=SECOND,stillAssigned=True,continuityVerified=True)
        self.assertTrue(pending.get("pending"),pending)
        self.event(A,type="task_complete",turn_id=uid(21),last_agent_message="已完成核对")
        row,=[r for r in self.receipts["inbox"](self.project,SECOND) if r["notify"]]
        answer="完成本次清单核对"
        self.event(MAIN,type="task_complete",turn_id=SECOND,last_agent_message=answer+"〔"+row["visibleRef"]+"〕")
        self.event(MAIN,type="task_started",turn_id=THIRD)
        self.user(THIRD,OTHER,"请另外核实独立第二项")
        self.assertTrue(self.h["handle"](dict(row,action="reported",visibleTurn=SECOND,
                                             confirmed=True,quote=answer))["reported"])
        self.assertEqual(self.lookup(requestId=route["requestId"])["stage"],"reported")

    def test_status_transition(self):
        original=self.start_owner()
        self.user(SECOND,USER,"再查一下原单的进展")
        before=self.snapshot()
        for marker in ("A",None,"wrong"):
            for with_spec in (True,False):
                for approval in (False,True):
                    lines=self.status_lines(marker,approval)
                    kw=dict(objective=self.order_spec(SECOND,USER)) if with_spec else {}
                    for order in (lines,lines[::-1],lines[1:]):
                        answer=self.plan("A",SECOND,B,lines=order,**kw)
                        self.assertNotIn("call",answer)
                        self.assertEqual(self.lookup().get("requestId"),original["requestId"])
                        found=answer["lookup"]
                        self.assertEqual(found["sourceTurn"],uid(21))
                        self.assertEqual(found["stage"],"approval" if approval and len(order)>1 else "accepted")
        self.assertTrue(before==self.snapshot())
        self.finish_owner(original)
        self.assertIsNone(self.lookup().get("stage"))
        new=self.plan("A",THIRD,B,objective=self.order_spec(THIRD,OTHER),userMessageId=OTHER)
        self.assertNotEqual(new["route"]["requestId"],original["requestId"])
        self.assertTrue(self.claim(new,THIRD))
        self.assertFalse(self.claim(new,THIRD))

    def test_status_standard(self):
        original=self.start_owner(True)
        self.user(SECOND,USER,"再核实一下原任务的进度")
        before=self.snapshot()
        for lines in (self.status_lines(),self.status_lines("A")[::-1],self.status_lines("B")[1:]):
            check=self.plan("A",SECOND,B,lines=lines,objective=self.order_spec(SECOND,USER))
            self.assertFalse({"call","speedTicket","speedCall"} & check.keys())
        self.assertTrue(before==self.snapshot())
        self.finish_owner(original)
        new=self.speed_plan(THIRD,OTHER,B,userMessageId=OTHER)
        self.assertEqual(new["route"]["speed"],"standard")
        self.assertTrue(self.claim(new,THIRD))
        self.assertFalse(self.claim(new,THIRD))

    def test_status_ambiguous_rounds(self):
        original=self.live_owner()
        before=self.snapshot()
        for n,q in enumerate(["再查一下进度","再确认一下那头走到哪里了","那件事有下文了么",
                              "再核实上次那份现在做到哪里","再查一下目前处理到了哪一步",
                              "查看一下现在有什么消息","只是看看，别重复执行","再核实一下最新的进度",
                              "重新查一下那件事还有多久","重新核实一下刚才那笔有没有消息"]):
            turn,mid=uid(912+n),uid(942+n)
            self.user(turn,mid,q)
            kwargs=dict(objective=self.order_spec(turn,mid)) if n%2 else {}
            lines=self.status_lines("A" if n%3 else "other")
            result=self.plan("A",turn,B,lines=lines[::-1] if n%2 else lines,**kwargs)
            self.assertNotIn("call",result,q)
            self.assertEqual(self.lookup()["route"],original)
        self.assertTrue(before==self.snapshot())

    def test_status_late_before_speed(self):
        self.start_owner(True)
        question=self.next_order("重新做一次核验")
        self.user(SECOND,uid(959),"再看看那头的情况")
        self.assertFalse(self.claim(dict(call=question["speedCall"]),SECOND))

    def test_status_late_before_send(self):
        self.start_owner(True)
        self.user(SECOND,USER,"重新做一次核验")
        new=self.speed_plan(SECOND,USER,B)
        self.user(SECOND,uid(960),"那头有下文了没有")
        self.assertFalse(self.claim(new,SECOND))

    def test_status_later_round(self):
        self.live_owner()
        pending=self.next_order("重新做一次核验")
        self.event(MAIN,type="task_complete",turn_id=SECOND,last_agent_message="待核")
        self.event(MAIN,type="task_started",turn_id=THIRD)
        self.user(THIRD,OTHER,"上一个事情怎么样了")
        self.assertFalse(self.claim(pending,THIRD))
        self.assertFalse(self.claim(pending,SECOND))

    def test_status_wrong_approval_turn(self):
        old=self.live_owner()
        self.user(SECOND,USER,"这事目前到哪儿了")
        for missing in (True,False):
            lines=self.status_lines("A",True)
            if missing:
                lines[0]["lastTurn"].pop("id")
            else:
                lines[0]["lastTurn"]["id"]=uid(972)
            before=self.snapshot()
            result=self.plan("A",SECOND,B,lines=lines)
            self.assertNotIn("call",result)
            self.assertEqual(result["activeThread"],A)
            self.assertEqual(result["lookup"]["stage"],"accepted")
            self.assertEqual(result["lookup"]["route"],old)
            self.assertEqual(result["recovery"]["action"],"keep_owner")
            self.assertTrue(before==self.snapshot())

    def test_status_original_binding(self):
        self.live_owner()
        new=self.next_order("重新做一次核验")
        with self.h["ledger"](self.project) as db:
            db.execute("DELETE FROM intent_sources WHERE origin=?",(FIRST,))
        self.assertFalse(self.claim(new,SECOND))

    def test_status_worker_final_alone(self):
        original=self.live_owner()
        self.event(A,type="task_complete",turn_id=uid(21),last_agent_message="待核验")
        before=self.snapshot()
        self.assertNotIn("call",self.next_order("核实一下原清单做到哪儿了"))
        self.assertTrue(before==self.snapshot())
        self.assertEqual(self.lookup()["requestId"],original["requestId"])

    def test_status_distinct_branch(self):
        self.live_owner()
        self.user(SECOND,USER,"请另外做一次独立核验")
        new=self.plan("A",SECOND,B,lines=self.status_lines("A"),objective=self.order_spec(SECOND,USER))
        self.assertEqual(new["route"]["source"],B)
        self.assertTrue(self.claim(new,SECOND))

    def test_status_unknown_no_write(self):
        self.user(SECOND,USER,"再查一下原单的进展")
        self.assertNotIn("call",self.plan("A",SECOND,B,objective=self.order_spec(SECOND,USER)))
        self.assertFalse((self.base/"dayan-handoffs").exists())

    def test_status_missing_receipt(self):
        self.user(FIRST,MSG,"请核对清单")
        packet=self.plan(objective=self.order_spec(FIRST,MSG))
        self.assertTrue(self.claim(packet,FIRST))
        before=self.snapshot()
        self.user(SECOND,USER,"上一项是怎么回事")
        self.assertNotIn("call",self.plan("A",SECOND,B,lines=self.status_lines("A")))
        self.assertTrue(before==self.snapshot())
        self.assertEqual(self.lookup()["stage"],"unconfirmed")

    def test_status_race(self):
        original=self.live_owner()
        self.user(SECOND,USER,"原来交代的那件事到哪儿了")
        before=self.snapshot()
        def inquire(n):
            return self.plan("A",SECOND,B,lines=self.status_lines("A" if n%2 else None),
                             objective=self.order_spec(SECOND,USER))
        with ThreadPoolExecutor(4) as pool:
            rows=list(pool.map(inquire,range(8)))
        self.assertTrue(all(r.get("lookup",{}).get("requestId")==original["requestId"] for r in rows))
        self.assertTrue(before==self.snapshot())

    def legacy_observation(self,manifest=True,conflict=False):
        # Reproduce the old in_flight pin on disk, including its optional source
        # and ordinal. The new writer must not be used to mint such a record.
        first=self.start_owner()
        text="再查一下原单的进展"
        self.user(SECOND,USER,text)
        qid=self.h["request_id"](dict(first,mainTurn=SECOND,requestId=None))
        obj=self.h["sha"](self.h["canonical"]([MAIN,"p",SECOND,USER]))
        with self.h["ledger"](self.project) as db:
            mark,=db.execute("SELECT max(rowid) FROM attempts").fetchone()
            db.execute("INSERT INTO intentions VALUES(?,?,?,?,?,'in_flight')",("A",SECOND,qid,"old",mark))
            if manifest:
                db.execute("INSERT INTO objectives VALUES(?,?,?)",(obj,"A",qid))
                db.execute("INSERT INTO intent_order VALUES(?,1)",(obj,))
                db.execute("INSERT INTO intent_sources VALUES(?,?,?,?)",(obj,SECOND,USER,self.h["sha"](text)))
            if conflict:
                db.execute("UPDATE intent_sources SET body_hash='changed' WHERE objective=?",(obj,))
        self.assertEqual(self.lookup()["stage"],"in_flight")
        self.finish_owner(first)
        return qid

    def test_status_legacy_closed(self):
        rid=self.legacy_observation()
        before=self.snapshot()
        self.assertIsNone(self.lookup().get("stage"))
        self.assertTrue(before==self.snapshot())
        packet=self.plan("A",THIRD,B,objective=self.order_spec(THIRD,OTHER))
        self.assertTrue(self.claim(packet,THIRD))
        with self.h["read_ledger"](self.project) as db:
            self.assertEqual(db.execute("SELECT phase FROM intentions WHERE request=?",(rid,)).fetchone(),
                             ("in_flight",))

    def test_status_legacy_no_manifest(self):
        self.legacy_observation(False)
        self.event(A,type="task_started",turn_id=uid(922))
        self.assertIsNone(self.lookup().get("stage"))
        self.assertIn("call",self.plan("A",THIRD,B,objective=self.order_spec(THIRD,OTHER)))

    def test_status_legacy_conflict(self):
        self.legacy_observation(conflict=True)
        self.assertEqual(self.lookup()["stage"],"in_flight")
        self.assertNotIn("call",self.plan("A",THIRD,B,objective=self.order_spec(THIRD,OTHER)))

    def test_status_legacy_effect(self):
        self.legacy_observation()
        self.seed(kind="business",state="sending",task="A",parent=SECOND)
        self.assertNotIn("call",self.plan("A",THIRD,B,objective=self.order_spec(THIRD,OTHER)))

    def delivery(self,escaped=False,early=False):
        import html
        self.assigned(False)
        route=self.a
        key=self.notify(route,"dependency",mainStatus="idle")["key"]
        prompt="[大衍回执 "+key+"] 依赖已就绪，见 [验收](codex://threads/"+A+")。\n原值 <a> & 'b' \"c\""
        ack=dict(threadId=MAIN,turnId=THIRD)
        cli=dict(route=route,sourceTurn=uid(21),key=key)
        def observe(bits):
            row,=self.lookup(taskId="A",returnEvidence=True)["returnEvidence"]
            self.assertEqual([int(row[k]) for k in ("submitted","received","mainFinal","reported")],
                             [int(b) for b in bits])
            return row
        def coordinate():
            self.assertTrue(self.h["handle"](dict(cli,action="coordinated",event="dependency",confirmed=True))["coordinated"])
        if early:
            coordinate()
            observe("0000")
        self.event(A,type="item_completed",turn_id=uid(21),thread_id=A,item=dict(
            type="McpToolCall",server="codex_app",tool="send_message_to_thread",status="completed",
            arguments=dict(threadId=MAIN,prompt=prompt),environmentId="local",
            result=dict(isError=False,content=[dict(type="text",text=json.dumps(ack))])))
        with patch.dict(os.environ,CODEX_THREAD_ID=A):
            submission=dict(cli,action="submitted",isError=False,receipt=ack)
            self.assertTrue(self.receipts["submitted"](submission)["submitted"])
            self.assertFalse(self.receipts["submitted"](submission))
        observe("1000")
        body=html.escape(prompt) if escaped else prompt
        envelope=("<codex_delegation>\n  <source_thread_id>"+A+"</source_thread_id>\n  <input>"
                  +body+"</input>\n</codex_delegation>")
        def incoming(output,turn=THIRD):
            self.event(MAIN,type="item_completed",turn_id=turn,thread_id=MAIN,item=dict(
                type="FunctionCallOutput",kind="delegation",namespace="codex_app",
                name="send_message_to_thread",output=output))
        incoming(prompt)
        incoming(envelope.replace("就绪","失效"))
        incoming(envelope.replace(A,B,1))
        incoming(envelope,SECOND)
        observe("1000")
        incoming(envelope)
        observe("1100")
        self.event(MAIN,type="task_complete",turn_id=THIRD,last_agent_message="仅完成内部协调")
        observe("1110")
        if not early:
            coordinate()
        self.assertEqual(observe("1110")["state"],"coordinated")
        self.assertFalse(self.receipts["inbox"](self.project))
        self.assertFalse(self.notify(route,"dependency",mainStatus="idle"))

    def test_report_coordinated(self):
        self.delivery()

    def test_report_escaped_dependency(self):
        self.delivery(escaped=True)

    def test_report_coordination_before_ack(self):
        self.delivery(early=True)

    def test_report_inbox_only(self):
        self.assigned()
        self.notify(self.a,"dependency")
        row,=self.close()
        self.assertTrue(self.h["handle"](dict(row,action="coordinated",confirmed=True))["coordinated"])
        result,=self.lookup(taskId="A",returnEvidence=True)["returnEvidence"]
        self.assertEqual(result["state"],"coordinated")
        self.assertFalse(any(result[k] for k in ("submitted","received","mainFinal","reported")))


class CrossTurn(unittest.TestCase):
    """Use the original synthetic native rejection, worker and app-server fixtures."""
    def resume(self,branches):
        ns=runpy.run_path(str(ROOT/"scripts/test_unsent.py"))
        class Planned(ns["Legacy"]):
            def user(self,turn,mid,text):
                super().user(turn,mid,text)
                if mid==ns["M"]:
                    self.order["objective"]=dict(turnId=turn,userMessageId=mid,
                        tasks=[ns["TASK"]]+["other"]*(branches-1))
        case=Planned()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case,ns

    def test_recovery_single_objective(self):
        case,_=self.resume(1)
        case.test_cross_turn_no_new_permission_needed()

    def test_recovery_two_branches(self):
        case,_=self.resume(2)
        case.test_cross_turn_no_new_permission_needed()

    def test_recovery_preserve_scope(self):
        c,n=self.resume(2)
        c.finish(n["MAIN"],n["OLD"])
        c.start(n["MAIN"],n["LIVE"])
        c.user(n["LIVE"],uid(811),n["TASK"]+"进展如何？")
        args=c.args(n["LIVE"])
        obj=args["objective"]
        drop=dict(args)
        del drop["objective"]
        c.blocked(drop)
        for change in (dict(taskId="other"),dict(revoked=True),dict(mainTurn=n["OTHER"]),
                       dict(userMessageId=uid(812)),dict(evidence="unrelated"),
                       dict(objective=dict(obj,tasks=[n["TASK"]])),
                       dict(objective=dict(obj,turnId=n["LIVE"],userMessageId=uid(811))),
                       dict(resumeUnsent=dict(args["resumeUnsent"],requestId="1"*64))):
            c.blocked(dict(args,**change))
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _:c.try_plan(args),range(2)))
        stage,=[r for r in results if r.get("speedOnly")]
        packet=c.d["preflight"](c.speed(args,stage))
        self.assertEqual(packet["route"]["requestId"],args["resumeUnsent"]["requestId"])
        c.policy.unlink()
        self.assertFalse(c.allowed(packet["call"],n["LIVE"]))

    def local(self):
        ns=runpy.run_path(str(ROOT/"scripts/test_nullable_main.py"))
        class Local(ns["UnsentStart"]):
            def candidates(self,line):
                self.obj=dict(turnId=ns["TURN"],userMessageId=uid(815),tasks=["fixture","other"])
                self.rows.append(dict(type="event_msg",payload=dict(type="item_completed",
                    thread_id=ns["MAIN"],turn_id=ns["TURN"],item=dict(type="UserMessage",id=uid(815),
                    content=[dict(type="text",text="核对两个分项")]))))
                self.save()
                entry=self.dispatch["preflight"]
                def first_order(d):
                    d["objective"]=self.obj
                    self.dispatch["preflight"]=entry
                    return entry(d)
                self.dispatch["preflight"]=first_order
                return super().candidates(line)
        case=Local()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case,ns

    def test_recovery_local_transfer(self):
        c,_=self.local()
        c.test_transfer()

    def test_recovery_local_scope_and_lost_source(self):
        c,n=self.local()
        drop=dict(c.new)
        del drop["objective"]
        def blocked(data):
            try:
                plan=c.dispatch["preflight"](data)
            except (ValueError,sqlite3.Error):
                return
            self.assertNotIn("call",plan)
        blocked(drop)
        for change in (dict(taskId="other"),dict(mainTurn=n["OTHER"]),dict(revoked=True),
                       dict(objective=dict(c.obj,tasks=["fixture"])),
                       dict(scope="changed"),dict(create=dict(c.new["create"],replaces="0"*64))):
            blocked(dict(c.new,**change))
        call=c.dispatch["preflight"](c.new)["call"]
        original,=[r["payload"]["item"] for r in c.rows if r["payload"].get("item",{}).get("id")==uid(815)]
        original["content"][0]["text"]="进展如何？"
        c.save()
        with self.assertRaises(ValueError):
            c.run_start(call)
        self.assertNotIn("thread/start",c.host.calls)


if __name__=="__main__":
    unittest.main(argv=[sys.argv[0]],verbosity=2)
