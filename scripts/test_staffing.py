"""Synthetic projects and real local entry points, never a live host or a user's ledger."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor

MEASURE = sys.argv[1:2] == ["--prompt-baseline"]
BASE = MEASURE or sys.argv[1:2]==["--compare-busy"] or sys.argv[1:2] == ["--baseline"]
ROOT = Path(sys.argv[2]).resolve() if BASE else Path(__file__).resolve().parents[1]
fixture = runpy.run_path(str(ROOT / "scripts/test_continuity.py"))
uid = fixture["uid"]
MAIN, A, B, FIRST, SECOND, THIRD, MSG = (fixture[k] for k in "MAIN A B FIRST SECOND THIRD MSG".split())


def work(**kw):
    return dict(dict(object="glass", version="v1", duty="剪辑", series="gallery", writes=[],
                     why="保留镜头节奏与交付连续性", note="按分镜核对成片，以导出时间码验收"), **kw)


class Route(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture["Scenario"]()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.line.update(hostId="local",writeVerified=True)
        self.members = f.dir/"projects.json"
        self.register(A,B)
        for worker in (A,B):
            self.idle(worker,uid(20))
        self.begin(FIRST, MSG)

    def register(self,*actors):
        self.f.project["threads"].update({worker:"同名" for worker in actors})
        self.members.write_text(json.dumps([self.f.project]))

    def begin(self,parent,mid):
        self.parent, self.mid = parent, mid
        self.f.event(MAIN,type="task_started",turn_id=parent)
        self.f.user(parent,mid,"请完成这批独立作品的制作和验收")

    def idle(self, worker, turn, sandbox="danger-full-access"):
        f = self.f
        f.event(worker,type="task_started",turn_id=turn)
        f.event(worker,"turn_context",turn_id=turn,model=fixture["MODEL"],effort="medium",
                approval_policy="never",sandbox_policy=dict(type=sandbox))
        f.event(worker,type="task_complete",turn_id=turn,last_agent_message="finished")
        path=f.h["session_file"](worker)
        rows=path.read_text().splitlines()
        rows[0]=json.dumps(dict(type="session_meta",payload=dict(id=worker,cwd=str(f.home))))
        path.write_text("\n".join(rows)+"\n")

    def order(self, task="film", actors=(A,B), spec=None, **kw):
        f=self.f
        lines=[dict(f.line,threadId=tid) for tid in actors]
        obj=dict(turnId=self.parent,userMessageId=self.mid,tasks=[task])
        spec=spec or work()
        access=dict(mode="workspace" if spec["writes"] else "read",requiredTools=[],requireReturn=True)
        result=dict(f.order,goal="交付成片",scope="展览",evidence="导出校验",taskId=task,
                    objective=obj,mainTurn=self.parent,access=access,lines=lines,work=spec)
        return dict(result,**kw)

    def cli(self,d):
        return json.loads(subprocess.check_output([sys.executable,str(self.f.dir/"dispatch.py")],
                         input=json.dumps(d),text=True))

    def start(self,**kw):
        f=self.f
        d=self.order(spec=kw.pop("spec",work(prefer=A)),**kw)
        first=self.cli(d)
        self.assertTrue(first.get("ready"),first)
        self.assertTrue(f.claim(first,FIRST))
        r=f.signed(first)
        f.event(A,type="task_started",turn_id=uid(21))
        f.event(A,"turn_context",turn_id=uid(21),model=fixture["MODEL"],effort="medium",
                approval_policy="never",sandbox_policy={"type":"danger-full-access"})
        f.event(MAIN,type="task_complete",turn_id=FIRST,last_agent_message="已派")
        f.event(MAIN,type="task_started",turn_id=SECOND)
        return r

    def prior(self,**kw):
        r=self.start(reportFor=self.mid,**kw)
        self.f.finish_owner(r)
        self.parent,self.mid=THIRD,fixture["OTHER"]
        return r

    def board(self,**kw):
        d=dict(action="overview",projectId="p",**kw)
        before=self.f.snapshot()
        r=self.f.h["handle"](d)
        self.assertEqual(before,self.f.snapshot())
        self.assertFalse(r["mayDispatch"])
        return r["objectives"]

    def finish(self,r,**kw):
        import os
        message=dict(action="finish",route=r,sourceTurn=uid(21),owner=A,needsUser=False,
                     goalMet=True,allVerified=True,revoked=False)
        return json.loads(subprocess.check_output([sys.executable,str(self.f.dir/"receipt.py")],
                         env=dict(os.environ,CODEX_THREAD_ID=r["source"]),text=True,
                         input=json.dumps(dict(message,**kw))))

    def test_overview_readonly(self):
        self.assertEqual(self.board(),[])
        self.assertFalse((self.f.base/"dayan-handoffs").exists())
        with self.assertRaises(ValueError):
            self.f.h["handle"](dict(action="overview",projectId="other"))
        guard=runpy.run_path(str(self.f.dir/"guard.py"))["coordination"]
        self.assertTrue(guard("python3 ~/.codex/skills/codex-dayan/handoff.py <<'JSON'\n"
                              +json.dumps(dict(action="overview",projectId="p"))+"\nJSON"))
        self.f.seed()
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"initialized")
        self.assertNotIn("sourceTurn",self.board()[0]["tasks"][0])

    def test_receipt_first_entry(self):
        packet=self.cli(self.order(spec=work(prefer=A)))
        r=packet["route"]
        self.assertEqual(r["resultMode"],"session")
        self.assertNotIn("summary",packet["prompt"])
        a=self.board()[0]["tasks"][0]
        self.assertEqual(a["stage"],"planned")
        self.assertNotIn("entry",a)
        self.assertTrue(self.f.claim(packet,FIRST))
        self.assertFalse(self.f.h["handle"](dict(action="record",route=r,isError=False,receipt={}))["recorded"])
        b=self.board()[0]["tasks"][0]
        self.assertEqual(b["stage"],"unconfirmed")
        self.assertNotIn("entry",b)
        response=self.f.h["handle"](dict(action="record",route=r,isError=False,
                                  receipt=dict(threadId=A,turnId=uid(21))))
        self.assertEqual(response["entry"],f"[film](codex://threads/{A})")
        self.assertEqual(response["stage"],"accepted")
        c=self.board()[0]["tasks"][0]
        self.assertEqual(c["entry"],response["entry"])
        self.assertEqual(c["sourceTurn"],uid(21))
        self.assertTrue(c["updatedAt"].endswith("Z"))
        self.assertEqual(c["work"]["object"],"glass")
        self.assertTrue(a["updatedAt"]<=b["updatedAt"]<=c["updatedAt"])
        self.assertNotIn("userMessageId",json.dumps(c))
        self.assertNotIn("route",c)
        self.assertNotIn("brief",c)
        self.assertNotIn("note",c["work"])
        self.assertEqual(self.f.lookup()["entry"],c["entry"])
        self.f.event(MAIN,type="task_complete",turn_id=FIRST,last_agent_message="已派")
        self.begin(SECOND,uid(431))
        self.f.user(SECOND,uid(432),"现在做到哪了？")
        before=self.f.snapshot()
        self.stop(self.order(spec=work(prefer=B),followUp=True))
        self.assertEqual(before,self.f.snapshot())
        self.assertEqual(self.board()[0]["tasks"][0],c)

    def test_session_delivery(self):
        r=self.start()
        self.assertEqual(self.f.notify(r)["reason"],"session_only")
        for change in (dict(needsUser=True),dict(goalMet=False),dict(allVerified=False),dict(revoked=True),
                       dict(owner=B),dict(sourceTurn=uid(25)),dict(route=dict(r,source=B))):
            self.assertFalse(self.finish(r,**change).get("finished"))
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"accepted")
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies=list(pool.map(self.finish,(r,r)))
        self.assertTrue(all(i.get("finished") and not i["reserved"] and not i["reported"] for i in replies),replies)
        self.assertEqual(sum(i["duplicate"] for i in replies),1)
        self.assertFalse(self.f.receipts["inbox"](self.f.project,SECOND))
        self.assertEqual(self.board(),[])
        one=self.board(taskId="film")[0]
        self.assertEqual((one["delivered"],one["tasks"][0]["stage"]),(1,"delivered_here"))
        lookup=self.f.lookup(requestId=r["requestId"])
        self.assertTrue(lookup["deliveredHere"])
        self.assertFalse(lookup["reported"])
        self.assertFalse(self.f.lookup()["found"])
        self.assertTrue(self.f.notify(r,"blocker",correctionVerified=True,evidence="correction")["pending"])
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"blocked")
        self.assertFalse(self.finish(r).get("finished"))
        row,=self.f.receipts["inbox"](self.f.project,SECOND)
        self.assertTrue(row["notify"])
        self.assertEqual(row["event"],"blocker")

    def status(self,r,**kw):
        data=dict(r,sourceKind="dispatch",authorizationKind="userMessage",event="status",trigger="status",
                  latestMainTurn=SECOND,mainStatus="active",turnStatus="completed",explicitPermission=True,
                  matched=True,hostAllowed=True,soleChannel=True,stillAssigned=True,continuityVerified=True,
                  finalAnswer=True,revoked=False,alreadyReported=False,noNotify=False,canSend=True,
                  owner=r["source"],sourceTurn=uid(21 if r["source"]==A else 22),brief="private fixture text")
        return self.finish(r,**dict(data,**kw))

    def closing(self,turn):
        return json.loads(subprocess.check_output([sys.executable,str(self.f.dir/"role.py"),"--close",turn],
                                                  text=True))["pendingReceipts"]

    def test_status_busy_and_visible(self):
        r=self.start()
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies=list(pool.map(self.status,(r,r)))
        self.assertEqual(sum(bool(i.get("pending")) for i in replies),1,replies)
        self.assertEqual(sum(bool(i.get("duplicate")) for i in replies),1)
        row=self.board(threadId=A)[0]["tasks"][0]
        self.assertEqual(row["statusNotice"],"pending")
        self.assertEqual(row["stage"],"delivered_here")
        self.assertEqual(self.board(threadId=B),[])
        with self.assertRaises(ValueError):
            self.board(threadId=MAIN)
        first,=self.closing(SECOND)
        self.assertTrue(first["notify"])
        self.assertTrue(first["brief"].startswith(row["entry"]+" 已交付〔"))
        self.assertNotIn("private",str(first))
        self.assertNotIn("route",first)
        self.assertFalse(any(i["notify"] for i in self.closing(SECOND)))
        self.f.event(MAIN,type="task_complete",turn_id=SECOND,last_agent_message=first["brief"])
        self.f.event(MAIN,type="task_started",turn_id=THIRD)
        self.assertEqual(self.closing(THIRD),[])
        self.assertEqual(self.board(threadId=A)[0]["tasks"][0]["statusNotice"],"reported")
        self.assertFalse(self.f.lookup(requestId=r["requestId"])["reported"])

    def test_status_late_busy(self):
        r=self.start()
        # The native controller is already in SECOND even though the caller saw idle.
        res=self.status(r,latestMainTurn=FIRST,mainStatus="idle")
        self.assertTrue(res["pending"] and not res["reserved"])
        self.f.event(MAIN,type="task_complete",turn_id=SECOND,last_agent_message="working")
        claimed=self.status(r,action="deliver",deliveryReady=True,latestCompleted=True,mainStatus="idle",
                            key=res["key"],brief=res["brief"])
        self.assertTrue(claimed["reserved"])
        self.assertFalse(self.status(r,action="deliver",deliveryReady=True,latestCompleted=True,mainStatus="idle",
                                     key=res["key"],brief=res["brief"])["reserved"])

    def test_status_no_new_permission(self):
        r=self.start()
        for kw in (dict(goalMet=False),dict(needsUser=True),dict(noNotify=True),dict(denied=True),
                   dict(soleChannel=False),dict(canSend=False),dict(hostAllowed=False),dict(revoked=True),
                   dict(alreadyReported=True),dict(owner=B),dict(continuityVerified=False)):
            res=self.status(r,**kw)
            self.assertFalse(res.get("pending") or res.get("reserved") or res.get("finished"),res)
        self.assertFalse(self.f.notify(r,"status").get("pending"))
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"accepted")
        self.assertEqual(self.closing(SECOND),[])
        self.assertTrue(self.status(r)["pending"])
        alert=self.f.notify(r,"blocker",correctionVerified=True,evidence="fixture correction")
        self.assertTrue(alert["pending"])
        self.assertEqual(self.board(threadId=A)[0]["tasks"][0]["stage"],"blocked")
        only,=self.closing(SECOND)
        self.assertEqual(only["event"],"blocker")

    def test_status_batch(self):
        f=self.f
        group=dict(turnId=FIRST,userMessageId=MSG,tasks=["film","sound"])
        a=self.start(spec=work(prefer=A,lead="film"),objective=group)
        self.parent=SECOND
        item=self.order("sound",(B,),work(object="music",duty="混音",lead="film",prefer=B),objective=group)
        q=self.cli(item)
        self.assertTrue(q.get("ready"),q)
        self.assertTrue(f.claim(q,SECOND))
        b=f.signed(q,uid(22))
        f.event(B,type="task_started",turn_id=uid(22))
        f.event(B,"turn_context",turn_id=uid(22),model=fixture["MODEL"],effort="medium",
                approval_policy="never",sandbox_policy=dict(type="danger-full-access"))
        self.assertEqual({i["threadId"] for i in self.board()[0]["tasks"]},{A,B})
        self.assertTrue(self.status(b,turnStatus="inProgress",finalAnswer=False)["pending"])
        self.assertEqual(self.board()[0]["delivered"],1)
        self.assertTrue(self.status(a)["pending"])
        first,=self.closing(SECOND)
        self.assertTrue(first["notify"])
        self.assertEqual(first["brief"].count("已交付"),2)
        self.assertIn("[film](codex://threads/"+A+")",first["brief"])
        self.assertIn("[sound](codex://threads/"+B+")",first["brief"])
        self.assertLess(len(json.dumps(first,ensure_ascii=False)),250)
        self.assertEqual(self.board(),[])
        self.assertEqual(self.board(includeClosed=True)[0]["delivered"],2)
        f.event(MAIN,type="task_complete",turn_id=SECOND,last_agent_message=first["brief"].split(" · ")[0])
        f.event(MAIN,type="task_started",turn_id=THIRD)
        retry,=self.closing(THIRD)
        self.assertTrue(retry["notify"])
        self.assertEqual(retry["brief"],first["brief"].split(" · ")[1])
        self.assertTrue(self.board(threadId=B)[0]["tasks"][0]["statusNotice"]=="reported")

    def test_delivery_preserves_exception(self):
        self.stop(self.order(spec=work(prefer=A),reportFor=uid(444)))
        r=self.start(reportFor=MSG)
        self.assertEqual(r["resultMode"],"delivery")
        self.assertFalse(self.finish(r)["finished"])
        self.assertTrue(self.f.notify(r,"blocker",needsUser=True,actionVerified=True)["pending"])
        self.assertTrue(self.f.notify(r)["pending"])
        alerts=self.f.receipts["inbox"](self.f.project,SECOND)
        self.assertEqual({i["event"] for i in alerts if i["notify"]},{"blocker","summary"})

    def test_handoff_keeps_previous(self):
        r=self.start()
        f=self.f
        f.event(A,type="task_complete",turn_id=uid(21),last_agent_message="交接")
        self.parent=SECOND
        f.user(SECOND,uid(445),"把同一项交给另一条线继续")
        q=self.cli(self.order(actors=(B,),spec=work(prefer=B,exclude=[A]),continueFrom=r,
                      objective=dict(turnId=FIRST,userMessageId=MSG,tasks=["film"])))
        self.assertTrue(q.get("ready"),q.get("reason"))
        self.assertTrue(f.claim(q,SECOND))
        z=f.signed(q,uid(22))
        self.assertEqual(r["requestId"],z["requestId"])
        a=self.board()[0]["tasks"][0]
        self.assertEqual((a["threadId"],a["sourceTurn"]),(B,uid(22)))
        self.assertEqual(a["previous"][0]["entry"],f"[film](codex://threads/{A})")
        self.assertEqual(self.board(threadId=A),self.board(threadId=B))
        self.assertEqual(self.board(threadId=A,requestId=z["requestId"],verifyTurn=True)[0]["tasks"][0]
                         ["previous"][0]["execution"]["state"],"ended")
        self.assertFalse(self.finish(r).get("finished"))

    def test_branch_separation(self):
        group=dict(turnId=FIRST,userMessageId=MSG,tasks=["film","sound"])
        r=self.start(spec=work(prefer=A,lead="film"),objective=group)
        first=self.board()[0]
        self.assertEqual(first["total"],2)
        self.assertEqual(first["tasks"][1]["stage"],"unassigned")
        self.assertNotIn("entry",first["tasks"][1])
        self.parent=SECOND
        item=self.order("sound",(A,),work(object="music",duty="混音",lead="film",prefer=A),objective=group)
        self.stop(item)
        self.assertTrue(self.finish(r)["finished"])
        self.f.event(A,type="task_complete",turn_id=uid(21),last_agent_message="交付")
        self.stop(item)
        item["work"]["prefer"]=B
        item["lines"]=[dict(self.f.line,threadId=B)]
        self.stop(dict(item,reportFor=MSG))
        q=self.cli(item)
        self.assertTrue(q.get("ready"),q.get("reason"))
        self.assertTrue(self.f.claim(q,SECOND))
        self.f.signed(q,uid(22))
        goal,=self.board()
        self.assertEqual((goal["delivered"],goal["total"]),(1,2))
        self.assertEqual({t["threadId"] for t in goal["tasks"]},{A,B})
        self.assertEqual(self.f.lookup()["taskId"],"sound")
        self.assertFalse(self.f.receipts["inbox"](self.f.project))

    def test_busy_distinct_work(self):
        c,d,e=map(uid,range(451,454))
        self.register(c,d,e)
        self.idle(c,uid(20))
        self.idle(d,uid(20),"read-only")
        self.idle(e,uid(20))
        f=self.f
        for i,worker in enumerate((A,B,c)):
            if i:
                self.begin(uid(460+i),uid(470+i))
            task="draft"+str(i)
            order=self.order(task,(worker,),work(object=task,prefer=worker,writes=["src/"+task]))
            if BASE:
                del order["work"]
            ready=self.cli(order)
            self.assertTrue(ready.get("ready"),ready.get("reason"))
            self.assertTrue(f.claim(ready,self.parent))
            f.signed(ready,uid(480+i))
            f.event(worker,type="task_started",turn_id=uid(480+i))
            f.event(worker,"turn_context",turn_id=uid(480+i),model=fixture["MODEL"],effort="medium",
                    approval_policy="never",sandbox_policy=dict(type="danger-full-access"))
            f.event(MAIN,type="task_complete",turn_id=self.parent,last_agent_message="已派")
        self.begin(uid(490),uid(491))
        order=self.order("proof",(A,B,c,d,e),work(object="proof",duty="审稿",prefer=d,writes=["out"]),
                         create=self.desktop())
        for i,line in enumerate(order["lines"][:3]):
            line.update(activeTaskId="draft"+str(i),status=dict(type="active"),
                        lastTurn=dict(id=uid(480+i),status="inProgress"))
        order["lines"][4].update(cwd=str(f.home/"outside"),canExecute=False)
        if BASE:
            del order["work"]
            res=self.stop(order)
            self.assertEqual([s["code"] for s in res["excluded"]].count("in_use"),3)
            return
        self.stop(dict(order,work=dict(order["work"],writes=["src/draft1"])))
        self.stop(dict(order,taskId="draft1"))
        res=self.cli(order)
        self.assertTrue(res.get("initializationOnly"),res)
        self.assertEqual(res["call"]["tool"],"create_thread")
        self.assertTrue(f.claim(res,self.parent))
        self.assertFalse(f.claim(res,self.parent))
        self.stop(order)

    def test_unconfirmed_and_approval(self):
        route=self.start()
        with self.f.h["ledger"](self.f.project) as db:
            self.f.h["FLOW"]["pin_approval"](self.f.h,db,"film",(FIRST,self.f.h["canonical"](route)))
        row=self.board()[0]["tasks"][0]
        self.assertEqual((row["stage"],row["threadId"]),("approval",A))
        self.assertFalse(self.finish(route).get("finished"))
        self.assertTrue(self.f.notify(route,"blocker",needsUser=True,actionVerified=True).get("pending"))
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"approval")
        self.stop(self.order("film",(B,),work(prefer=B),create=self.desktop()))

    def approval_line(self,turn=uid(21),**kw):
        d=self.order(spec=work(prefer=A))
        d["lines"][0].update(status=dict(type="active",activeFlags=["waitingOnApproval"]),
                             lastTurn=dict(id=turn,status="inProgress"),**kw)
        return d

    def command(self,name="export",worker=A,turn=uid(21),kind="item_completed",**fields):
        self.f.event(A,type=kind,thread_id=worker,turn_id=turn,
                     item=dict(dict(type="CommandExecution",id=name,status="completed",exit_code=0),**fields))

    def reported_issue(self,r,*,pin=True,reverse=False):
        if pin and not reverse:
            self.stop(self.approval_line())
        issue=self.f.notify(r,"blocker",needsUser=True,actionVerified=True,goalMet=False,allVerified=False)
        if reverse:
            self.stop(self.approval_line())
        self.assertTrue(issue["pending"])
        self.assertFalse(self.status(r,resolvedKey=issue["key"]).get("finished"))
        row,=self.closing(SECOND)
        self.assertEqual((row["event"],row["key"]),("blocker",issue["key"]))
        self.f.event(MAIN,type="task_complete",turn_id=SECOND,
                     last_agent_message=row["brief"]+"〔"+row["visibleRef"]+"〕")
        self.f.event(MAIN,type="task_started",turn_id=THIRD)
        seen=self.f.h["handle"](dict(row,action="reported",visibleTurn=SECOND,confirmed=True,quote=row["brief"]))
        self.assertTrue(seen.get("reported"),seen)
        return dict(resolvedKey=issue["key"],latestMainTurn=THIRD)

    def test_approval_resolves_once(self):
        r=self.start()
        proof=self.reported_issue(r)
        for change in ({},dict(resolvedKey="unrelated")):
            self.assertFalse(self.status(r,**dict(proof,**change)).get("finished"))
        self.command()
        for change in (dict(resolvedKey="unrelated"),dict(needsUser=True),dict(goalMet=False),
                       dict(revoked=True),dict(sourceTurn=uid(22)),dict(allVerified=False)):
            self.assertFalse(self.status(r,**dict(proof,**change)).get("finished"))
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"approval")
        self.assertEqual(self.closing(THIRD),[])
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _:self.status(r,**proof),range(2)))
        self.assertEqual(sum(bool(i.get("pending")) for i in results),1,results)
        self.assertEqual(sum(bool(i.get("duplicate")) for i in results),1,results)
        self.f.event(A,type="task_complete",turn_id=uid(21),last_agent_message="本线交付")
        self.stop(self.approval_line())
        stale=self.stop(dict(self.approval_line(),followUp=True))["lookup"]
        row=self.board(threadId=A,requestId=r["requestId"],verifyTurn=True)[0]["tasks"][0]
        self.assertEqual((row["execution"]["state"],row["stage"]),("ended","delivered_here"))
        self.assertEqual(self.board(threadId=B),[])
        for result in (stale,self.f.lookup(requestId=r["requestId"])):
            self.assertEqual(result["stage"],"delivered_here")
            self.assertNotIn("hold",result)
            self.assertFalse(result["reported"])
        with self.f.h["read_ledger"](self.f.project) as db:
            self.assertFalse(self.f.h["FLOW"]["hold"](self.f.h,db,self.f.project,"film"))
        notice,=self.closing(THIRD)
        self.assertTrue(notice["brief"].startswith(row["entry"]+" 已交付〔"))
        self.assertFalse(any(i["notify"] for i in self.closing(THIRD)))

    def test_approval_no_cross_turn_or_replay(self):
        r=self.start()
        self.command("prior")
        proof=self.reported_issue(r,reverse=True)
        self.command("elsewhere",worker=B)
        self.command("later",turn=uid(22))
        self.assertFalse(self.status(r,**proof).get("finished"))
        self.command("prior")
        self.assertFalse(self.status(r,**proof).get("finished"))
        self.f.event(A,type="task_complete",turn_id=uid(21),last_agent_message="结束")
        self.command()
        self.assertFalse(self.status(r,**proof).get("finished"))
        self.assertEqual(self.f.lookup(requestId=r["requestId"])["stage"],"approval")
        self.assertEqual(self.closing(THIRD),[])

    def test_approval_mismatched_command(self):
        r=self.start()
        self.command(kind="item_started",status="inProgress",exit_code=None)
        proof=self.reported_issue(r)
        self.command("other")
        self.assertFalse(self.status(r,**proof).get("finished"))
        self.assertEqual(self.closing(THIRD),[])

    def test_approval_named_item_cannot_be_replaced(self):
        r=self.start()
        d=self.approval_line()
        d["lines"][0]["lastTurn"]["items"]=[dict(type="commandExecution",id="pending",
                                                status="waitingOnApproval")]
        self.stop(d)
        proof=self.reported_issue(r)  # repeat with a shorter preview
        self.command("different")
        self.assertFalse(self.status(r,**proof).get("finished"))
        self.assertEqual(self.closing(THIRD),[])

    def test_approval_missing_history(self):
        r=self.start()
        proof=self.reported_issue(r)
        with self.f.h["ledger"](self.f.project) as db:
            db.execute("DROP TABLE approval_marks")
        self.command()
        self.assertFalse(self.status(r,**proof).get("finished"))
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"approval")
        self.assertEqual(self.closing(THIRD),[])

    def test_approval_denial_stays_held(self):
        r=self.start()
        proof=self.reported_issue(r)
        self.command(status="declined",exit_code=1)
        self.assertFalse(self.status(r,**proof).get("finished"))
        self.command("unrelated")
        self.assertFalse(self.status(r,**proof).get("finished"))
        self.assertEqual(self.closing(THIRD),[])

    def test_approval_local_only(self):
        r=self.start()
        proof=self.reported_issue(r,reverse=True)
        self.command(kind="item_started",status="inProgress",exit_code=None)
        self.command()
        self.assertTrue(self.finish(r,**proof)["finished"])
        self.assertEqual(self.f.lookup(requestId=r["requestId"])["stage"],"delivered_here")
        self.assertTrue(self.status(r,**proof)["duplicate"])
        self.assertEqual(self.closing(THIRD),[])

    def test_approval_newer_blocker(self):
        r=self.start()
        proof=self.reported_issue(r)
        self.command()
        other=self.f.notify(r,"blocker",eventId="again",needsUser=True,actionVerified=True)
        self.assertTrue(other["pending"])
        self.assertFalse(self.status(r,**proof).get("finished"))
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"approval")
        self.assertEqual([i["event"] for i in self.closing(THIRD)],["blocker"])

    def test_approval_wrong_turn_not_pinned(self):
        r=self.start()
        self.stop(self.approval_line(uid(22),activeTaskId="film"))
        self.assertNotIn("hold",self.f.lookup(requestId=r["requestId"]))
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"accepted")

    def test_resolved_nonapproval(self):
        r=self.start()
        proof=self.reported_issue(r,pin=False)
        self.assertEqual(self.f.lookup(requestId=r["requestId"])["stage"],"blocked")
        self.assertFalse(self.status(r).get("finished"))
        self.assertTrue(self.status(r,**proof)["pending"])
        self.assertEqual(len(self.closing(THIRD)),1)

    def test_race_same_conversation(self):
        tasks=["first","second"]
        group=dict(turnId=FIRST,userMessageId=MSG,tasks=tasks)
        def issue(task):
            d=self.order(task,(A,),work(object=task,prefer=A,lead=tasks[0],writes=["src/"+task]),objective=group)
            return self.cli(d)
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(issue,tasks))
        chosen,=[r for r in result if r.get("ready")]
        self.assertTrue(self.f.claim(chosen,FIRST))
        self.assertFalse(self.f.claim(chosen,FIRST))
        self.assertEqual(len(self.board()),1)
        self.assertEqual(self.board()[0]["total"],2)

    def test_delivery_same_number(self):
        r=self.prior()
        q=self.cli(self.order("film",(A,),work(prefer=A,version="next")))
        self.assertTrue(q.get("ready"),q.get("reason"))
        self.assertNotEqual(r["requestId"],q["route"]["requestId"])
        self.assertEqual(len(self.board(taskId="film")),2)
        self.assertEqual(self.board(requestId=r["requestId"])[0]["tasks"][0]["stage"],"reported")
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"planned")

    def test_record_only_local(self):
        r=self.start(noNotify=True,access=dict(mode="read",requiredTools=[],requireReturn=False))
        self.assertEqual(r["channel"],"record")
        self.assertEqual(r["resultMode"],"session")
        self.assertFalse(self.status(r).get("pending"))
        self.assertFalse(self.f.notify(r,"blocker").get("reserved"))
        self.assertFalse(self.f.notify(r).get("reserved"))
        self.assertTrue(self.finish(r).get("finished"))
        self.assertEqual(self.board(includeClosed=True)[0]["tasks"][0]["stage"],"delivered_here")
        self.assertFalse(self.f.receipts["inbox"](self.f.project))

    def test_sibling_after_completion(self):
        group=dict(turnId=FIRST,userMessageId=MSG,tasks=["film","print"])
        r=self.start(spec=work(prefer=A,lead="film"),objective=group)
        self.assertTrue(self.finish(r)["finished"])
        self.parent=SECOND
        d=self.order("print",(A,),work(lead="film",prefer=A,after=[r["requestId"]]),objective=group)
        self.stop(d)
        self.f.event(A,type="task_complete",turn_id=uid(21),last_agent_message="ready")
        self.assertTrue(self.cli(d).get("ready"))

    def test_turn_facts_scoped(self):
        r=self.start()
        f=self.f
        with unittest.mock.patch.dict(f.h["handle"].__globals__,turn_progress=unittest.mock.Mock(side_effect=AssertionError)):
            self.assertNotIn("execution",self.board()[0]["tasks"][0])
        def execution():
            row=self.board(requestId=r["requestId"],verifyTurn=True)[0]["tasks"][0]
            self.assertEqual(row["stage"],"accepted")
            return row["execution"]
        self.assertEqual(execution(),dict(state="started",at=None))
        f.event(B,type="turn_aborted",turn_id=uid(21))
        self.assertEqual(execution()["state"],"started")
        when="2026-01-01T11:45:20Z"
        with f.h["session_file"](A).open("a") as file:
            print(json.dumps(dict(timestamp=when,type="event_msg",
                   payload=dict(turn_id=uid(21),type="turn_aborted",thread_id=A))),file=file)
        self.assertEqual(execution(),dict(state="interrupted",at=when.replace("Z","+00:00")))
        self.assertFalse(self.finish(r).get("finished"))
        with self.assertRaises(ValueError):
            self.board(verifyTurn=True)

    def test_speed_no_assignment(self):
        self.standard()
        d=self.order(spec=work(prefer=A))
        result=self.cli(d)
        self.assertTrue(result["speedOnly"])
        task=self.board()[0]["tasks"][0]
        self.assertEqual(task["stage"],"speed_pending")
        self.assertNotIn("entry",task)
        self.assertTrue(task["updatedAt"])
        self.assertNotIn("sourceTurn",task)

    def test_no_ledger_permission(self):
        r=self.start(noNotify=True,access=dict(mode="read",requiredTools=[],requireReturn=False),
                     lines=[dict(self.f.line,threadId=A,canWriteReceipts=False)])
        before=self.f.snapshot()
        self.assertFalse(self.finish(r).get("finished"))
        self.assertEqual(self.f.snapshot(),before)
        self.assertEqual(self.board()[0]["tasks"][0]["stage"],"accepted")

    def test_clean_handoff_to_named_newcomer(self):
        r=self.prior()
        d=self.order("edit",(B,A),work(separateFrom=r["requestId"],prefer=B,version="v3"))
        q=self.cli(d)
        self.assertEqual(q["route"]["source"],B)
        self.assertTrue(self.f.claim(q,THIRD))

    def test_original_over_first(self):
        self.prior()
        result=self.cli(self.order("revise",(B,A),work(version="v2")))
        self.assertEqual(result.get("route",{}).get("source"),A,result.get("reason"))

    def test_omitted_creator(self):
        self.prior()
        result=self.cli(self.order("revise",(B,),work(version="v2")))
        self.assertNotIn("call",result)
        self.assertIn(A,result["review"])

    def test_independent(self):
        self.prior()
        result=self.cli(self.order("proof",(A,),work(duty="审片",independent=True)))
        self.assertNotIn("call",result)

    def test_conflicting_writes(self):
        d=self.order("ui",(A,),work(writes=["src/ui"],prefer=A))
        first=self.cli(d)
        self.assertTrue(first.get("ready"),first)
        self.begin(SECOND,uid(80))
        other=self.cli(self.order("other",(B,),work(object="box",writes=["SRC/ui/button"],prefer=B)))
        self.assertNotIn("call",other)

    def desktop(self):
        return dict(title="独立复核",localProjectIds=["native"],supportsSelection=True,
                    supportsSpeed=True,hostAllowed=True,createAllowed=True,creationConditionsMet=True,
                    localMain=dict(id=MAIN,hostId="local",kind="codex",cwd=str(self.f.home),projectId="native"))

    def stop(self,d):
        result=self.cli(d)
        self.assertFalse(set(result)&{"speedCall","route","call"},result)
        return result

    def test_roster_no_probe(self):
        self.register(*map(uid,range(180,340)))
        with unittest.mock.patch.dict(self.f.d["ACCESS"],observe=unittest.mock.Mock(side_effect=AssertionError)):
            result=self.f.d["preflight"](self.order(actors=(),rosterOnly=True))
        self.assertEqual(result["registered"],162)
        self.assertFalse(result["candidates"])
        self.assertFalse((self.f.base/"dayan-handoffs").exists())

    def test_only_registered_low_risk(self):
        del self.f.project["threads"][B]
        self.register(A)
        self.assertTrue(self.cli(self.order(actors=(A,)))["ready"])

    def test_cold_guess(self):
        d=self.order(actors=(B,))
        d["lines"][0].update(verified=True,owner=True,score=100,duty="剪辑",hits=12)
        self.stop(d)
        self.stop(dict(d,work=work(prefer=B),taskProfile=dict(self.f.profile,risk=2)))
        self.stop(dict(d,work=work(prefer=B,verified=True)))
        self.stop(dict(d,work=work(prefer=B,reference="0"*64)))
        self.stop(dict(d,work=work(prefer=B),objective=None))

    def test_series_over_self_report(self):
        r=self.prior()
        self.register(*map(uid,range(180,340)))
        d=self.order("second",(B,A),work(object="lamp",prefer=B))
        d["lines"][0].update(verified=True,deliveries=[r],score=100)
        result=self.cli(d)
        self.assertEqual(result["route"]["source"],A)
        match=result["staffing"]["candidates"][A]
        self.assertNotIn("rank",match)
        self.assertEqual(match["basis"],"series")
        self.assertTrue(match["recent"][0]["verified"])
        self.assertEqual(match["recent"][0]["requestId"],r["requestId"])
        self.assertNotIn(r["requestId"],result["prompt"])
        self.assertNotIn(B,result["prompt"])

    def test_producer_is_not_distributor(self):
        self.prior(spec=work(prefer=A,duty="发行"))
        d=self.order("edit",(A,),work(),create=self.desktop())
        result=self.cli(d)
        self.assertTrue(result.get("initializationOnly"),result)
        self.assertNotIn("交接",result["call"]["arguments"]["prompt"])
        self.assertIn(A,result["staffing"]["alternatives"])
        self.assertTrue(self.f.claim(result,self.parent))
        self.assertFalse(self.f.claim(result,self.parent))

    def test_independent_clean_handoff(self):
        self.prior()
        d=self.order("proof",(B,A),work(duty="审片",independent=True,prefer=A),create=self.desktop())
        ready=self.cli(d)
        self.assertTrue(ready.get("initializationOnly"),ready)
        self.assertIn("独立",ready["staffing"]["alternatives"][A])
        self.stop(d)

    def test_clean_by_request(self):
        r=self.prior()
        d=self.order("redo",(A,),work(separateFrom=r["requestId"]),create=self.desktop())
        self.stop(dict(d,work=work(separateFrom="a"*64)))
        self.assertTrue(self.cli(d)["initializationOnly"])

    def test_design_separate_from_implementation(self):
        self.prior(spec=work(prefer=A,duty="交互设计",object="settings",series="web"))
        d=self.order("api",(A,B),work(object="settings",series="web",duty="接口实现",writes=["api"],prefer=B))
        result=self.cli(d)
        self.assertEqual(result["route"]["source"],B)
        self.assertIn("接口实现",result["prompt"])
        self.assertNotIn("交互设计",result["prompt"])

    def test_wrong_work_and_missing_profile(self):
        self.prior()
        d=self.order("redo",(B,),work(prefer=B),create=self.desktop())
        self.assertIn(A,self.stop(d)["review"])
        del d["work"]
        self.stop(d)
        self.stop(dict(d,lines=[]))

    def test_new_object_new_series(self):
        self.prior()
        d=self.order("new",(A,),work(object="rain",series="weather"),create=self.desktop())
        self.assertTrue(self.cli(d)["initializationOnly"])

    def test_readonly_alternative(self):
        self.prior()
        self.idle(A,uid(81),"read-only")
        d=self.order("rewrite",(A,B),work(prefer=B,writes=["graphics/layer"]))
        result=self.cli(d)
        self.assertEqual(result.get("route",{}).get("source"),B,result)
        self.assertIn("write_unverified",{row["code"] for row in result["excluded"]})
        self.assertTrue(self.f.claim(result,self.parent))

    def test_missing_return(self):
        self.prior()
        d=self.order("rewrite",(A,),work(writes=["pkg"]),create=self.desktop())
        d["lines"][0].update(canSend=False)
        res=self.cli(d)
        self.assertTrue(res.get("initializationOnly"),res)
        self.assertEqual(res["excluded"][0]["code"],"return_unverified")
        self.f.event(A,type="task_started",turn_id=uid(140))
        self.assertFalse(self.f.claim(res,self.parent))

    def test_busy_unrelated_creation(self):
        self.start()
        self.parent,self.mid=SECOND,uid(402)
        self.f.user(SECOND,self.mid,"请另做一份新的排期")
        d=self.order("new",(A,),work(object="schedule",series="events",duty="排期"),create=self.desktop())
        d["lines"][0]["status"]={"type":"active"}
        self.assertTrue(self.cli(d)["initializationOnly"])

    def test_approval_not_replaced(self):
        self.prior()
        d=self.order("rewrite",(A,B),work(prefer=B),create=self.desktop())
        d["lines"][0]["status"]=dict(type="active",activeFlags=["waitingOnApproval"])
        self.stop(d)
        self.stop(dict(d,lines=d["lines"][1:]))
        self.stop(dict(d,lines=[],revoked=True))

    def test_pending_and_same_target(self):
        d=self.order(spec=work(prefer=A,writes=["src/base"]))
        first=self.cli(d)
        self.assertTrue(self.f.claim(first,self.parent))
        self.assertFalse(self.f.h["handle"](dict(action="record",route=first["route"],
                         isError=False,receipt={}))["recorded"])
        self.begin(SECOND,uid(45))
        self.stop(self.order("new",(B,),work(prefer=B,writes=["src/other"]),create=self.desktop()))
        self.stop(self.order("retry",(B,),work(object="other",duty="测试",prefer=B,writes=["src"])))
        self.stop(self.order("retry",(A,),work(object="other",duty="测试",prefer=A)))
        self.stop(self.order("film",(B,),work(prefer=B)))
        self.begin(THIRD,uid(46))
        self.assertTrue(self.cli(self.order("docs",(B,),work(object="guide",duty="撰写",prefer=B,
                                                               writes=["docs"])))["ready"])

    def test_parallel_unique_lead(self):
        group=dict(turnId=FIRST,userMessageId=MSG,tasks=["ui","api"])
        left=self.order("ui",(A,),work(object="screen",writes=["app/ui"],duty="设计",lead="ui",prefer=A),objective=group)
        right=self.order("api",(B,),work(object="service",writes=["app/api"],duty="实现",lead="ui",prefer=B),objective=group)
        self.stop(dict(left,work=work(prefer=A,writes=["app/ui"])))
        x=self.cli(left)
        self.assertTrue(x["ready"])
        self.stop(dict(right,work=dict(right["work"],lead="api")))
        y=self.cli(right)
        self.assertTrue(y["ready"],y)
        self.assertTrue(self.f.claim(y,FIRST))
        self.assertTrue(self.f.claim(x,FIRST))
        self.assertEqual(y["staffing"]["lead"],x["staffing"]["lead"])

    def test_dependency_unconfirmed(self):
        r=self.start()
        self.parent,self.mid=SECOND,uid(402)
        self.f.user(SECOND,self.mid,"请开始排版")
        d=self.order("print",(B,),work(object="page",after=[r["requestId"]],prefer=B))
        self.stop(d)
        self.f.event(A,type="task_complete",turn_id=uid(21),last_agent_message="完成")
        self.stop(d)

    def test_confirmed_dependency(self):
        r=self.prior()
        result=self.cli(self.order("print",(B,),work(object="page",duty="排版",after=[r["requestId"]],prefer=B)))
        self.assertTrue(result["ready"],result)

    def test_registration_changed_before_claim(self):
        result=self.cli(self.order(spec=work(prefer=A)))
        self.register(uid(200))
        self.assertFalse(self.f.claim(result,FIRST))

    def test_late_activity_without_speed(self):
        result=self.cli(self.order(spec=work(prefer=A)))
        self.f.event(A,type="task_started",turn_id=uid(210))
        self.assertFalse(self.f.claim(result,FIRST))

    def test_policy_and_write_scope(self):
        d=self.order(spec=work(prefer=A))
        for values in [dict(revoked=True),dict(dispatchAllowed=False),dict(projectId="other"),
                       dict(authorizationKind="standing"),dict(thinking="low"),dict(model="other"),
                       dict(speed="fast"),dict(access=dict(mode="workspace",requiredTools=[])),
                       dict(work=work(writes=["outside"])),dict(work=work(prefer=uid(660)))]:
            self.stop(dict(d,**values))
        for bad in ("../src","/other","x/./y","x//y","*"):
            self.stop(self.order(spec=work(prefer=A,writes=[bad])))
        result=self.cli(dict(d,taskProfile=dict(self.f.profile,expertise=2)))
        self.assertEqual(result["selection"]["thinking"],"xhigh")

    def test_concurrent_writes(self):
        group=dict(turnId=FIRST,userMessageId=MSG,tasks=["ui","dev"])
        def issue(worker):
            task="ui" if worker==A else "dev"
            return self.cli(self.order(task,(worker,),work(object=task,writes=["src"],duty=task,lead="ui",
                                                            prefer=worker),objective=group))
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies=list(pool.map(issue,(A,B)))
        self.assertEqual(sum("call" in r for r in replies),1,replies)

    def standard(self):
        self.f.event(MAIN,type="task_complete",turn_id=FIRST,last_agent_message="记录")
        self.f.standard()
        self.begin(SECOND,uid(216))

    def speed_ticket(self,d,event=uid(451)):
        first=self.cli(d)
        self.assertTrue(first.get("speedOnly"),first)
        args=first["speedCall"]["arguments"]
        self.assertEqual(args["speed"],"standard")
        self.assertTrue(self.f.claim(dict(call=first["speedCall"]),SECOND))
        self.f.event(MAIN,type="item_completed",thread_id=MAIN,turn_id=SECOND,
                     item=dict(type="McpToolCall",tool="set_thread_speed",server="codex_app",
                     environmentId="local",id=event,status="completed",arguments=args,
                     result=dict(isError=False,content=[dict(type="text",text=json.dumps(dict(args,serviceTier=None)))])))
        return first["speedTicket"]

    def test_speed_evidence(self):
        self.standard()
        d=self.order(spec=work(prefer=A))
        retry=dict(d,speedTicket=self.speed_ticket(d))
        self.stop(dict(retry,work=work(prefer=B)))
        self.stop(dict(retry,lines=d["lines"][::-1]))
        self.stop(dict(retry,work=work(prefer=A,duty="发行")))
        result=self.cli(retry)
        self.assertTrue(result.get("ready"),result)
        self.assertEqual(result["route"]["speed"],"standard")
        self.assertTrue(self.f.claim(result,SECOND))
        self.assertFalse(self.f.claim(result,SECOND))

    def test_prompt_path(self):
        """Count the real controller entry, complete normal instructions and outbound prompt separately."""
        self.standard()
        f=self.f

        def role(*args):
            return subprocess.check_output([sys.executable,str(f.dir/"role.py"),*args],text=True)

        entry=role()
        info=json.loads(entry)
        self.assertEqual((info["role"],info["delegationSpeed"]),("main_control","standard"))
        dispatch=role("--section","dispatch")
        listing=role("--list")
        fragment=(f.base/"AGENTS.md").read_text()
        if MEASURE and "STAFF" not in f.h:
            self.assertEqual(info["release_version"],"4.25")
            self.assertIn("taskProfile",dispatch)
            total=sum(map(len,(fragment,entry,dispatch)))
            close=role("--close",SECOND)
            print("prompt chars",dict(agents=len(fragment),entry=len(entry),rules=len(info["rules"]),
                  adapter=len(info["adapter"]),dispatch=len(dispatch),regular=total,
                  listing=len(listing),close=len(close),with_directory_and_close=total+len(listing)+len(close),
                  project_agents=len((ROOT/"AGENTS.md").read_text())))
            return
        self.assertTrue(all(k in dispatch for k in (
            "objective","work","rosterOnly","writes","independent","taskProfile","access","requireReturn",
            "standingGrant","canRecord","canSend","speedTicket","call","record","sourceTurn","--verify")))
        if not BASE:
            self.assertTrue(info["rules"].startswith("你是这个项目的 CEO"))
            for term in ("work.exclude","禁扰","旧写单","写域别名"):
                self.assertIn(term,dispatch)
            self.assertTrue(all(k in info["adapter"] for k in ("dispatch","lookup","pendingReceipts","--close")))
            self.assertLess(len(fragment)+len(entry)+len(dispatch),5500)
            self.assertLess(len(info["rules"]),150)
            self.assertIn("overview",info["adapter"])
            self.assertIn("reportFor",dispatch)
            self.assertIn("action=overview",role("--section","lookup"))
            self.assertNotIn("主控验齐合报",dispatch)
            self.assertFalse(any(k in info["rules"] for k in ("审批","阈值","联想","打分","相似度","评分")))
            self.assertFalse(any(k in dispatch for k in ("revokeChrome","speedPreference","wakeOnly","--enroll")))
            guard=runpy.run_path(str(f.dir/"guard.py"))["coordination"]
            for section in ("wake","lookup","browser","receipt","create","consent","recovery"):
                self.assertTrue(guard("python3 ~/.codex/skills/codex-dayan/role.py --section "+section))
                self.assertTrue(role("--section",section).strip())
        order=self.order(spec=work(prefer=A))
        roster=self.cli(dict(order,lines=[],rosterOnly=True))
        self.assertIn("candidates",roster)
        self.assertNotIn("call",roster)
        packet=self.cli(dict(order,speedTicket=self.speed_ticket(order)))
        prompt=packet["call"]["arguments"]["prompt"]
        self.assertTrue(packet["ready"])
        self.assertEqual(packet["route"]["speed"],"standard")
        self.assertTrue(all(s in prompt for s in (order["goal"],order["scope"],order["evidence"],
                                  order["work"]["note"],"execution_guide")))
        self.assertTrue(f.claim(packet,SECOND))
        self.assertFalse(f.claim(packet,SECOND))
        record=dict(action="record",route=packet["route"],isError=False,receipt=dict(threadId=A,turnId=uid(21)))
        signed=json.loads(subprocess.check_output([sys.executable,str(f.dir/"handoff.py")],
                          input=json.dumps(record),text=True))
        self.assertTrue(signed["recorded"])
        route=packet["route"]
        self.assertEqual(route["source"],A)
        close=role("--close",SECOND)
        self.assertFalse(json.loads(close)["wait"])
        f.event(MAIN,type="task_complete",turn_id=SECOND,last_agent_message="已派")
        f.event(MAIN,type="task_started",turn_id=THIRD)
        f.user(THIRD,uid(217),"？")
        followup=role("--section","lookup")
        self.assertIn("action=lookup",followup)
        self.assertIn("gap=true",followup)
        before=json.loads(subprocess.check_output([sys.executable,str(f.dir/"handoff.py")],
                          input=json.dumps(dict(action="lookup",projectId="p")),text=True))
        self.assertEqual(before["route"]["requestId"],route["requestId"])
        self.assertEqual(before["sourceTurn"],uid(21))
        self.stop(dict(order,mainTurn=THIRD))
        self.assertEqual(f.lookup()["route"]["requestId"],route["requestId"])
        print("prompt chars",dict(agents=len(fragment),entry=len(entry),
              rules=len(info["rules"]),adapter=len(info["adapter"]),dispatch=len(dispatch),
              regular=len(fragment)+len(entry)+len(dispatch),lookup=len(followup),
              listing=len(listing),close=len(close),outbound=len(prompt),
              with_directory_and_close=sum(map(len,(fragment,entry,dispatch,listing,close))),
              project_agents=len((ROOT/"AGENTS.md").read_text())))

    def test_legacy_signature(self):
        old=self.f.plan()
        self.f.signed(old)
        with self.f.h["ledger"](self.f.project) as db:
            db.execute("DELETE FROM attempts")
            db.execute("DROP TABLE work_checks")
        self.begin(SECOND,uid(89))
        preview=self.cli(self.order("consult",(),work(prefer=A),rosterOnly=True))
        self.assertEqual(preview.get("active"),1,preview)
        self.assertNotIn(A,preview["candidates"])
        self.stop(self.order("consult",(A,),work(prefer=A)))
        self.assertTrue(self.cli(self.order("consult",(B,),work(prefer=B)))["ready"])

    def test_hold_after_correction(self):
        r=self.prior()
        self.assertTrue(self.f.notify(r,"blocker",correctionVerified=True,evidence="incorrect",eventId="fix")["pending"])
        d=self.order("revise",(A,),work(separateFrom=r["requestId"]),create=self.desktop())
        self.stop(d)

    def test_release_only_after_handback(self):
        r=self.start(spec=work(prefer=A,writes=["scene"]))
        for e in ["format","style"]:
            self.assertTrue(self.f.notify(r,"blocker",correctionVerified=True,evidence=e,eventId=e)["pending"])
        handoff=self.f.notify(r,"dependency",eventId="handover")
        self.assertTrue(handoff["pending"])
        self.f.event(A,type="task_complete",turn_id=uid(21),last_agent_message="已交回")
        self.parent,self.mid=SECOND,uid(58)
        self.f.user(self.parent,self.mid,"请另做一个剪辑版本")
        d=self.order("edit",(A,),work(version="v2",writes=["scene"],after=[r["requestId"]]),create=self.desktop())
        self.stop(d)
        self.assertTrue(self.f.h["handle"](dict(action="coordinated",event="dependency",key=handoff["key"],
                            route=r,sourceTurn=uid(21),confirmed=True))["coordinated"])
        q=self.cli(d)
        self.assertTrue(q.get("initializationOnly"),q.get("reason"))
        self.assertIn("纠错",q["staffing"]["alternatives"][A])

    def test_cross_registry(self):
        self.members.write_text(json.dumps([self.f.project,dict(self.f.project,main=uid(555),project_id="q",threads={A:"foreign"})]))
        self.stop(self.order(actors=(A,),spec=work(prefer=A)))

    def test_missing_module(self):
        role=[sys.executable,str(self.f.dir/"role.py"),"--section","staffing"]
        ok=subprocess.check_output(role)
        self.assertIn(b"rosterOnly",ok)
        (self.f.dir/"staffing.py").unlink()
        check=subprocess.run(role,capture_output=True)
        self.assertNotEqual(check.returncode,0)

    def test_resumed_owner(self):
        r=self.start(spec=work(prefer=A,writes=["scene"]))
        self.f.event(A,type="task_complete",turn_id=uid(21),last_agent_message="交付第一部分")
        self.parent=SECOND
        self.f.user(self.parent,uid(80),"请接着完成后半段")
        d=self.order(spec=work(prefer=A,writes=["scene"]),continueFrom=r,
                  objective=dict(turnId=FIRST,userMessageId=MSG,tasks=["film"]))
        q=self.cli(d)
        self.assertTrue(q.get("ready"),q.get("reason"))
        self.assertTrue(self.f.claim(q,self.parent))
        z=self.f.signed(q,uid(28))
        self.f.event(A,type="task_started",turn_id=uid(28))
        self.f.event(A,"turn_context",turn_id=uid(28),model=fixture["MODEL"],effort="medium",
                  approval_policy="never",sandbox_policy={"type":"danger-full-access"})
        self.assertEqual(r["requestId"],z["requestId"])
        hand=self.f.notify(z,"dependency",sourceTurn=uid(28),eventId="hand")
        self.assertTrue(hand.get("pending"),hand)
        self.assertTrue(self.f.h["handle"](dict(action="coordinated",event="dependency",key=hand["key"],
                           route=z,sourceTurn=uid(28),confirmed=True))["coordinated"])
        self.f.event(A,type="task_complete",turn_id=uid(28),last_agent_message="交接")
        self.f.event(MAIN,type="task_complete",turn_id=self.parent,last_agent_message="完成")
        self.begin(THIRD,uid(82))
        d=self.order("final",(B,),work(object="new",duty="调色",writes=["scene"],after=[r["requestId"]],prefer=B))
        res=self.cli(d)
        self.assertTrue(res.get("ready"),res.get("reason"))

    def test_missing_work_initial(self):
        d=self.order(actors=(B,))
        del d["work"]
        self.stop(d)
        del d["objective"]
        self.stop(d)

    def pair(self,left,right):
        group=dict(turnId=self.parent,userMessageId=self.mid,tasks=["ui","api"])
        return [self.order(task,(tid,),work(object=task,duty=task,writes=[path],lead="ui",prefer=tid),
                           objective=group) for task,tid,path in (("ui",A,left),("api",B,right))]

    def test_no_scope_full_directory(self):
        self.standard()
        for total in (2,104):
            self.register(*map(uid,range(1000,1000+total-2)))
            actors=list(self.f.project["threads"])
            for ids in (actors,actors[::-1]):
                for flag in (True,False):
                    d=self.order(actors=ids,spec=work(writes=["out/common"],prefer=A))
                    del d["work"]
                    d["access"]["requireReturn"]=flag
                    for data in (d,dict(d,lines=[],create=self.desktop()),dict(d,lines=d["lines"][:1])):
                        self.assertEqual(self.stop(data).get("recovery"),"complete_assignment")
                    del d["objective"]
                    self.stop(d)
        with self.f.h["read_ledger"](self.f.project) as db:
            for table in ("attempts","work_checks","speed_checks","intentions"):
                self.assertIsNone(db.execute("SELECT 1 FROM "+table).fetchone())

    def test_omitted_work_and_scope(self):
        self.standard()
        left,right=self.pair("out/common","out/common")
        for name in ("duty","object","version","writes","lead","note","why"):
            raw=dict(left["work"])
            del raw[name]
            self.stop(dict(left,work=raw))
        self.stop(dict(left,objective=None))
        self.stop(dict(left,work=dict(left["work"],writes=[])))
        self.assertTrue(self.cli(left)["speedOnly"])
        for field in ("work","objective"):
            del right[field]
            self.stop(right)

    def test_named_user_and_prefer(self):
        self.standard()
        self.f.user(SECOND,uid(715),"给本次再加一条，先不要联系 "+A+"。")
        for order in ((A,B),(B,A),(A,)):
            d=self.order(actors=order,spec=work(prefer=A))
            self.assertNotIn(A,self.cli(dict(d,rosterOnly=True))["candidates"])
            self.stop(d)
        d=self.order(spec=work(prefer=B))
        self.assertEqual(self.cli(d)["speedCall"]["arguments"]["threadId"],B)

    def test_scope_id_and_roster(self):
        self.standard()
        d=self.order(spec=work(prefer=B),scope="只写副本。Do not disturb "+B)
        self.assertIn(B,self.cli(dict(d,rosterOnly=True,lines=[]))["excluded"])
        self.stop(d)
        self.stop(dict(d,scope="只写副本"))
        self.assertTrue(self.cli(self.order(spec=work(prefer=A)))["speedOnly"])

    def test_named_role_is_negative_only(self):
        self.f.project["threads"].update({A:"展览 ｜ 字幕复核",B:"展览 ｜ 视频剪辑"})
        self.register()
        self.f.user(FIRST,uid(714),"字幕复核这次别拉进来，另选负责人。")
        self.stop(self.order(spec=work(prefer=A)))
        self.stop(self.order())
        self.assertEqual(self.cli(self.order(spec=work(prefer=B)))["route"]["source"],B)

    def test_content_restriction_preserves_incumbent(self):
        self.f.project["threads"].update({A:"原片校准员",B:"备份校准员"})
        self.register()
        self.prior()
        self.f.user(THIRD,uid(716),"仅由原片校准员返修既有字幕，不要改音轨。")
        d=self.order("edit",(B,A),work(version="v2",writes=["edit/captions"],prefer=B))
        ro=self.cli(dict(d,lines=[],rosterOnly=True))
        self.assertEqual(ro["excluded"],[])
        self.assertEqual(set(ro["candidates"]),{A,B})
        q=self.cli(d)
        self.assertEqual(q["route"]["source"],A)
        self.assertTrue(self.f.claim(q,THIRD))

    def test_prohibition_targets_only_its_object(self):
        self.f.project["threads"].update({A:"数据整理",B:"备份校对"})
        self.register()
        named=self.f.h["STAFF"]["BOUNDS"]["named"]
        for text,expected in [
                ("让数据整理核对，只读，不要改表头",set()),
                ("数据整理不要改表头和列顺序",set()),
                ("数据整理不使用旧快照",set()),
                ("数据整理不要修改通知文案",set()),
                ("数据整理禁止更换联系方式",set()),
                ("Only "+A+", do not touch the audio",set()),
                ("仅由"+A+"复算；不要删旧表",set()),
                ("只让数据整理返修，别打扰备份校对",{B}),
                ("交给数据整理但别联系备份校对",{B}),
                ("不要打扰数据整理和备份校对",{A,B}),
                ("备份校对这次先别拉进来",{B}),
                ("Do not disturb "+B+", leave the source file alone",{B})]:
            with self.subTest(text=text):
                self.assertEqual(named(self.f.project,text),expected)

    def test_exclusive_owner_conflict_holds_before_speed(self):
        self.standard()
        self.f.user(SECOND,uid(715),"只让"+A+"修正清单，不要改价格。")
        d=self.order(spec=work(prefer=B,exclude=[A]))
        self.assertIn("主控先核",self.stop(d)["reason"])
        self.f.user(SECOND,uid(716),"请不要再联系 "+A)
        self.stop(self.order(spec=work(prefer=B)))

    def test_ambiguous_targets(self):
        for scope in ("别打扰上一位负责人","Do not wake the other worker", "不要打扰 "+uid(707)):
            self.stop(self.order(spec=work(prefer=B),scope=scope))
        for worker in (B,A):
            self.stop(self.order(spec=work(prefer=worker),scope="同名这轮先不参与"))

    def test_declared_exclusions(self):
        self.standard()
        for invalid in ([MAIN],[uid(555)],A,[None]):
            self.stop(self.order(spec=work(prefer=A,exclude=invalid)))
        self.stop(self.order(spec=work(prefer=A,exclude=[A])))
        self.stop(self.order(actors=(A,),spec=work(prefer=A)))
        self.assertEqual(self.cli(self.order(spec=work(prefer=B)))["speedCall"]["arguments"]["threadId"],B)

    def test_late_direct_exclusion(self):
        self.standard()
        first=self.cli(self.order(spec=work(prefer=A)))
        self.f.user(THIRD,uid(711),"排除 "+A)
        self.assertFalse(self.f.claim(dict(call=first["speedCall"]),SECOND))

    def test_late_scope_exclusion(self):
        first=self.cli(self.order(spec=work(prefer=A)))
        self.stop(self.order(scope="这次禁止打扰 "+A,spec=work(prefer=A)))
        self.assertFalse(self.f.claim(first,FIRST))

    def test_late_line_denial(self):
        self.standard()
        d=self.order(spec=work(prefer=A))
        first=self.cli(d)
        d["lines"][0]["denied"]=True
        self.stop(d)
        self.assertFalse(self.f.claim(dict(call=first["speedCall"]),SECOND))

    def test_late_approval(self):
        d=self.order(spec=work(prefer=A))
        first=self.cli(d)
        d["lines"][0]["status"]=dict(type="active",activeFlags=["waitingOnApproval"])
        self.stop(d)
        self.assertFalse(self.f.claim(first,FIRST))

    def test_exclusion_before_create(self):
        d=self.order(actors=(),spec=work(duty="审片",independent=True),create=self.desktop())
        first=self.cli(d)
        self.f.user(FIRST,uid(762),"别再动 "+B)
        self.assertFalse(self.f.claim(first,FIRST))

    def test_blocked_speed_after_repoint(self):
        self.standard()
        Path("base").mkdir()
        Path("new").mkdir()
        alias=Path("draft")
        alias.symlink_to("base")
        result=self.cli(self.order(spec=work(prefer=A,writes=["draft/temp"])))
        alias.unlink()
        alias.symlink_to("new")
        self.assertFalse(self.f.claim(dict(call=result["speedCall"]),SECOND))

    def test_repoint_before_send(self):
        Path("base").mkdir()
        Path("other").mkdir()
        Path("alias").symlink_to("base")
        first=self.cli(self.order(spec=work(prefer=A,writes=["alias/out"])))
        Path("alias").unlink()
        Path("alias").symlink_to("other")
        self.assertFalse(self.f.claim(first,FIRST))

    def test_uncertain_links(self):
        for dest in ("not-found","loop/again","../escape",".","/"):
            alias=Path("loop")
            alias.symlink_to(dest)
            self.stop(self.order(spec=work(prefer=A,writes=["loop"])))
            alias.unlink()
        Path("plain").touch()
        self.stop(self.order(spec=work(prefer=A,writes=["plain/child"])))

    def test_symlink_leaf_or_tree(self):
        Path("assets").mkdir()
        Path("assets/current").mkdir()
        Path("inbox").symlink_to("assets/current")
        one,two=self.pair("inbox/future/card","assets/current/future/card")
        first=self.cli(one)
        self.assertTrue(self.f.claim(first,FIRST))
        self.stop(two)
        self.stop(dict(two,work=dict(two["work"],writes=["assets"])))
        self.stop(dict(two,work=dict(two["work"],writes=["assets/current/future"])))
        other=self.cli(dict(two,work=dict(two["work"],writes=["assets/current/future/cover"])))
        self.assertTrue(self.f.claim(other,FIRST))

    def test_hard_link_added_in_flight(self):
        Path("raw").touch()
        one,two=self.pair("raw","export")
        first=self.cli(one)
        self.assertTrue(self.f.claim(first,FIRST))
        Path("export").hardlink_to("raw")
        self.stop(two)

    def test_alias_races(self):
        Path("work").mkdir()
        Path("work/source").touch()
        Path("other").hardlink_to("work/source")
        orders=self.pair("other","work/source")
        with ThreadPoolExecutor(max_workers=2) as pool:
            plans=list(pool.map(self.cli,orders))
        winner,=[r for r in plans if r.get("ready")]
        self.assertTrue(self.f.claim(winner,FIRST))
        self.assertFalse(self.f.claim(winner,FIRST))

    def test_retarget_in_flight(self):
        Path("folder").mkdir()
        Path("next").mkdir()
        Path("ref").symlink_to("folder")
        one,two=self.pair("ref/source","next/source")
        self.assertTrue(self.f.claim(self.cli(one),FIRST))
        Path("ref").unlink()
        Path("ref").symlink_to("next")
        self.stop(two)
        self.stop(dict(two,work=dict(two["work"],writes=["folder/source"])))

    def test_speed_parent_child_race(self):
        self.standard()
        Path("box").mkdir()
        Path("alias").symlink_to("box")
        orders=self.pair("alias/nested/new.txt","box/nested")
        with ThreadPoolExecutor(max_workers=2) as pool:
            plans=list(pool.map(self.cli,orders))
        winner,=[r for r in plans if r.get("speedOnly")]
        self.assertTrue(self.f.claim(dict(call=winner["speedCall"]),SECOND))
        self.assertNotIn("speedCall",self.cli(orders[0]))
        self.assertNotIn("speedCall",self.cli(orders[1]))

    def test_busy_turn_must_end(self):
        d=self.order(spec=work(prefer=A))
        pending=dict(d["lines"][0],status=dict(type="active",activeFlags=["waitingOnApproval"]))
        self.stop(dict(d,lines=[pending]))
        self.stop(d)
        self.stop(dict(d,lines=d["lines"][::-1]))
        self.idle(A,uid(812))
        self.assertTrue(self.cli(d)["ready"])

    def test_symlink_after_speed(self):
        self.standard()
        Path("target").mkdir()
        Path("second").mkdir()
        Path("ref").symlink_to("target")
        d=self.order(spec=work(prefer=A,writes=["ref/v1"]))
        first=self.cli(d)
        self.assertTrue(self.f.claim(dict(call=first["speedCall"]),SECOND))
        args=first["speedCall"]["arguments"]
        self.f.event(MAIN,type="item_completed",thread_id=MAIN,turn_id=SECOND,
                     item=dict(type="McpToolCall",tool="set_thread_speed",server="codex_app",
                     environmentId="local",id=uid(743),status="completed",arguments=args,
                     result=dict(isError=False,content=[dict(type="text",text=json.dumps(dict(args,serviceTier=None)))])))
        Path("ref").unlink()
        Path("ref").symlink_to("second")
        self.stop(dict(d,speedTicket=first["speedTicket"]))

    def test_restrictions_are_local(self):
        self.stop(self.order(spec=work(prefer=A,exclude=[A])))
        self.begin(SECOND,uid(841))
        self.assertTrue(self.cli(self.order(task="fresh",spec=work(prefer=A)))["ready"])

    def test_busy_then_completed(self):
        turn=uid(853)
        d=self.order(spec=work(prefer=A))
        self.f.event(A,type="task_started",turn_id=turn)
        self.f.event(A,"turn_context",turn_id=turn,model=fixture["MODEL"],effort="medium",
                     approval_policy="never",sandbox_policy=dict(type="danger-full-access"))
        active=dict(d["lines"][0],status=dict(type="active"),lastTurn=dict(id=turn,status="inProgress"))
        self.stop(dict(d,lines=[active]))
        self.stop(d)
        self.f.event(A,type="task_complete",turn_id=turn,last_agent_message="done")
        self.assertTrue(self.cli(d)["ready"])

    def test_unknown_old_ticket(self):
        with self.f.h["ledger"](self.f.project) as db:
            self.assertFalse(self.f.h["STAFF"]["current"](self.f.h,db,self.f.project,"unissued"))

    def test_speed_revoked_target(self):
        self.standard()
        first=self.cli(self.order(spec=work(prefer=A,writes=["common"])))
        self.assertTrue(first.get("speedOnly"),first)
        self.stop(self.order("conflict",(B,),work(object="doc",prefer=B,writes=["common"])))
        self.register(uid(650))
        self.assertFalse(self.f.claim(dict(call=first["speedCall"]),SECOND))


class Upgrade(unittest.TestCase):
    """Optional integration with a local archive of the preceding release.

    The original 4.25 runtime creates the records. No version emulation.
    """
    def setUp(self):
        old=previous_root
        self.assertEqual(json.loads((old/"dayan-release.json").read_text())["version"],"4.25")
        original=runpy.run_path(str(old/"scripts/test_continuity.py"))
        f=self.f=original["Scenario"]()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.assertNotIn("STAFF",f.h)

    def upgrade(self):
        f=self.f
        registry=(f.dir/"projects.json").read_bytes()
        subprocess.run([sys.executable,str(ROOT/"scripts/sync_codex.py"),"--apply",str(f.home)],
                        check=True,stdout=subprocess.DEVNULL)
        self.assertEqual(registry,(f.dir/"projects.json").read_bytes())
        f.d=runpy.run_path(str(f.dir/"dispatch.py"))
        f.h=f.d["HANDOFF"]
        f.receipts=runpy.run_path(str(f.dir/"receipt.py"))
        self.assertIn("STAFF",f.h)

    def test_passive_transition(self):
        import shutil
        f=self.f
        def role():
            return json.loads(subprocess.check_output([sys.executable,str(f.dir/"role.py")]))
        before=role()
        self.assertEqual(before["release_version"],"4.25")
        saved=(f.dir/"projects.json").read_bytes()
        self.upgrade()
        mismatch=subprocess.run([sys.executable,str(f.dir/"role.py")],capture_output=True)
        self.assertNotEqual(mismatch.returncode,0)
        self.assertIn("load_error",json.loads(mismatch.stdout))
        shutil.copyfile(ROOT/"dsh/SKILL.md",f.dir.parent/"dsh-main-control/SKILL.md")
        now=role()
        self.assertEqual(now["release_version"],json.loads((ROOT/"dayan-release.json").read_text())["version"])
        self.assertEqual(now["desired_title"],"🧭 demo｜大衍"+now["release_version"])
        self.assertEqual(now,role())
        self.assertEqual(saved,(f.dir/"projects.json").read_bytes())
        self.assertNotIn("objectives",now)
        self.assertIn("overview",now["adapter"])
        self.assertIn("分工、会话和整体进度",now["rules"])

    def test_legacy_board(self):
        f=self.f
        route=f.start_owner()
        self.upgrade()
        data=dict(action="overview",projectId="p",includeClosed=True)
        before=f.snapshot()
        item=f.h["handle"](data)["objectives"][0]["tasks"][0]
        self.assertEqual(before,f.snapshot())
        self.assertEqual(item["entry"],f"[A](codex://threads/{A})")
        self.assertEqual(item["stage"],"accepted")
        self.assertIsNone(item["updatedAt"])
        f.finish_owner(route)
        latest=f.h["handle"](data)["objectives"][0]["tasks"][0]
        self.assertEqual(latest["stage"],"reported")
        self.assertIsNotNone(latest["updatedAt"])

    def test_active_to_report(self):
        f=self.f
        route=f.start_owner(standard=True)
        self.upgrade()
        before=f.snapshot()
        self.assertEqual(f.lookup()["route"],route)
        self.assertEqual(before,f.snapshot())
        f.finish_owner(route)
        self.assertEqual(f.lookup(requestId=route["requestId"])["stage"],"reported")

    def test_pending_result(self):
        f=self.f
        route=f.start_owner()
        self.assertTrue(f.notify(route,latestMainTurn=SECOND,stillAssigned=True,continuityVerified=True)["pending"])
        self.upgrade()
        row,=f.receipts["inbox"](f.project,SECOND)
        self.assertTrue(row["notify"])
        self.assertEqual(row["route"],route)
        self.assertFalse(f.notify(route,latestMainTurn=SECOND,stillAssigned=True,continuityVerified=True).get("reserved"))

    def test_unchanged_read_only(self):
        f=self.f
        route=f.live_owner()
        f.event(A,type="task_complete",turn_id=uid(21),last_agent_message="first")
        self.upgrade()
        body=dict(f.order,taskId="A",mainTurn=SECOND,continueFrom=route,
                  objective=f.order_spec(FIRST,MSG),lines=[dict(f.line,threadId=A)])
        def cli(**options):
            return json.loads(subprocess.check_output([sys.executable,str(f.dir/"dispatch.py")],
                              input=json.dumps(dict(body,**options)),text=True))
        for wrong in (dict(goal="改为交付别的内容"),dict(lines=[dict(f.line,threadId=B)]),
                      dict(objective=None),dict(access=dict(mode="workspace",requiredTools=[]))):
            self.assertNotIn("call",cli(**wrong))
        next_order=cli()
        self.assertEqual(next_order.get("route",{}).get("requestId"),route["requestId"],next_order)
        self.assertTrue(f.claim(next_order,SECOND))
        self.assertFalse(f.claim(next_order,SECOND))

    def test_unresolved_write(self):
        f=self.f
        f.user(FIRST,MSG,"请提交修订")
        packet=f.plan(access=dict(mode="workspace",requiredTools=[]),lines=[dict(f.line,threadId=A,writeVerified=True)],
                      objective=f.order_spec(FIRST,MSG))
        self.assertTrue(f.claim(packet,FIRST))
        self.upgrade()
        self.assertFalse(f.claim(packet,FIRST))
        f.user(SECOND,uid(711),"请提交另一修订")
        args=dict(f.order,taskId="B",mainTurn=SECOND,objective=dict(turnId=SECOND,userMessageId=uid(711),tasks=["B"]),
                  lines=[],work=work(prefer=B,writes=["elsewhere"]),access=dict(mode="workspace",requiredTools=[]))
        with self.assertRaisesRegex(ValueError,"旧写单"):
            f.d["preflight"](dict(args,rosterOnly=True))

    def old_pair(self,left="data/map.json",right="data/map.json",standard=False):
        f=self.f
        if standard:
            f.standard()
        f.event(MAIN,type="task_started",turn_id=SECOND)
        f.user(SECOND,MSG,"请分别生成打印和归档适配")
        group=dict(turnId=SECOND,userMessageId=MSG,tasks=["print","archive"])
        runner=Route()
        runner.f=f
        result=[]
        for n,(task,worker,path) in enumerate(zip(group["tasks"],(A,B),(left,right))):
            d=dict(f.order,taskId=task,mainTurn=SECOND,objective=group,goal="生成"+task,
                   access=dict(mode="workspace" if path else "read",requiredTools=[]),
                   scope="只写 "+path if path else "只读",
                   lines=[dict(f.line,threadId=worker,writeVerified=True)])
            if standard:
                d["speedTicket"]=runner.speed_ticket(d,uid(750+n))
            packet=runner.cli(d)
            self.assertTrue(packet.get("ready"),packet)
            result.append(packet)
        return result

    def test_old_standard_claim_race(self):
        plans=self.old_pair(standard=True)
        self.upgrade()
        def claim(plan):
            call=plan["call"]
            event=dict(session_id=MAIN,hook_event_name="PreToolUse",turn_id=SECOND,
                       tool_name="mcp__codex_app__"+call["tool"],tool_input=call["arguments"])
            return not json.loads(subprocess.check_output([sys.executable,str(self.f.dir/"guard.py")],
                                   input=json.dumps(event),text=True))
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(claim,plans)),1)
        self.assertFalse(any(map(claim,plans)))
        with self.f.h["read_ledger"](self.f.project) as db:
            self.assertEqual(sorted(s for s, in db.execute("SELECT state FROM attempts")),["planned","sending"])

    def test_old_lost_send(self):
        a,b=self.old_pair()
        self.assertTrue(self.f.claim(a,SECOND))
        self.upgrade()
        self.assertFalse(self.f.claim(b,SECOND))
        self.assertFalse(self.f.claim(a,SECOND))

    def test_old_active_signature(self):
        a,b=self.old_pair()
        self.assertTrue(self.f.claim(a,SECOND))
        self.f.signed(a)
        self.f.event(A,type="task_started",turn_id=uid(21))
        self.upgrade()
        self.assertFalse(self.f.claim(b,SECOND))
        self.assertEqual(self.f.lookup(taskId="print")["sourceTurn"],uid(21))

    def test_old_alias_after_claim(self):
        root=self.f.home
        (root/"data").mkdir()
        (root/"data/map.json").touch()
        a,b=self.old_pair(right="copy.json")
        self.upgrade()
        self.assertTrue(self.f.claim(a,SECOND))
        (root/"copy.json").hardlink_to(root/"data/map.json")
        self.assertFalse(self.f.claim(b,SECOND))

    def test_old_unknown_scope(self):
        a,b=self.old_pair(left="多处，含 data/map.json")
        self.upgrade()
        self.assertTrue(self.f.claim(a,SECOND))
        self.assertFalse(self.f.claim(b,SECOND))

    def test_old_independent_writes(self):
        a,b=self.old_pair(right="docs/list")
        self.upgrade()
        self.assertTrue(self.f.claim(b,SECOND))
        self.assertTrue(self.f.claim(a,SECOND))

    def test_old_reader_during_write(self):
        a,b=self.old_pair(right=None)
        self.assertTrue(self.f.claim(a,SECOND))
        self.upgrade()
        self.assertTrue(self.f.claim(b,SECOND))

    def test_old_claim_and_new_design(self):
        f=self.f
        f.user(FIRST,MSG,"请提交数据修订")
        a=f.plan(access=dict(mode="workspace",requiredTools=[]),scope="只写 data/map.json",
                 lines=[dict(f.line,threadId=A,writeVerified=True)],objective=f.order_spec(FIRST,MSG))
        self.upgrade()
        self.assertTrue(f.claim(a,FIRST))
        route=f.signed(a)
        f.event(A,type="task_started",turn_id=uid(21))
        f.event(A,"turn_context",turn_id=uid(21),model=fixture["MODEL"],effort=route["thinking"],
                approval_policy="never",sandbox_policy=dict(type="danger-full-access"))
        f.user(SECOND,uid(711),"另做一份索引")
        def preview(path):
            return f.d["preflight"](dict(f.order,taskId="index",mainTurn=SECOND,lines=[],rosterOnly=True,
                access=dict(mode="workspace",requiredTools=[]),work=work(prefer=B,writes=[path]),
                objective=dict(turnId=SECOND,userMessageId=uid(711),tasks=["index"])))
        self.assertIn(B,preview("docs/list")["candidates"])
        with self.assertRaisesRegex(ValueError,"旧写单"):
            preview("data")
        hand=f.notify(route,"dependency",eventId="handover")
        self.assertTrue(hand.get("pending"),hand)
        self.assertTrue(f.h["handle"](dict(action="coordinated",event="dependency",key=hand["key"],
                             route=route,sourceTurn=uid(21),confirmed=True))["coordinated"])
        with self.assertRaisesRegex(ValueError,"旧写单"):
            preview("data/map.json")
        f.event(A,type="task_complete",turn_id=uid(21),last_agent_message="已交回")
        self.assertIn(B,preview("data/map.json")["candidates"])

    def test_veto_unscoped_draft(self):
        f=self.f
        f.user(FIRST,MSG,"请另核库存清单")
        packet=f.plan()
        self.upgrade()
        f.user(SECOND,uid(712),"暂时不要打扰 "+A)
        self.assertFalse(f.claim(packet,FIRST))

    def test_excluded_old_ticket(self):
        f=self.f
        f.user(FIRST,MSG,"请核实仓库的库存批次")
        packet=f.plan(objective=f.order_spec(FIRST,MSG))
        self.upgrade()
        f.user(SECOND,uid(711),"现在不要打扰 "+A)
        self.assertFalse(f.claim(packet,FIRST))

if __name__=="__main__":
    comparison=["Route.test_conflicting_writes","Route.test_independent",
                "Route.test_omitted_creator","Route.test_original_over_first"]
    if sys.argv[1:2]==["--upgrade"]:
        previous_root=Path(sys.argv[2]).resolve()
        tests=["Upgrade"]
    elif sys.argv[1:2]==["--compare-busy"]:
        tests=["Route.test_busy_distinct_work"]
    elif MEASURE:
        tests=["Route.test_prompt_path"]
    else:
        tests=comparison if BASE else ["Route"]
    unittest.main(argv=[sys.argv[0],*tests],verbosity=2)
