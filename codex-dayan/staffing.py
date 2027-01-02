"""Project-local work attribution. No prompts, transcripts, title inference or grants.

The controller supplies a design. Assignments and receipt evidence, never candidate
claims, supply experience. Speed, creation and send recheck under the project lock.
"""
from collections import defaultdict
import json
from pathlib import Path
import runpy
import re
import unicodedata


BOUNDS=runpy.run_path(str(Path(__file__).with_name("boundaries.py")))


def schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS legacy_writes(ticket TEXT PRIMARY KEY,scope TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS work_excluded(objective TEXT,worker TEXT,PRIMARY KEY(objective,worker))")
    db.execute("CREATE TABLE IF NOT EXISTS work_stale(ticket TEXT PRIMARY KEY)")
    db.execute("""CREATE TABLE IF NOT EXISTS work_busy(
        objective TEXT,worker TEXT,observed TEXT,PRIMARY KEY(objective,worker))""")
    db.execute("""CREATE TABLE IF NOT EXISTS work_checks(
        ticket TEXT PRIMARY KEY, request TEXT NOT NULL, objective TEXT NOT NULL,
        worker TEXT, design TEXT NOT NULL, snapshot TEXT NOT NULL, checked TEXT NOT NULL,
        reason TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS work_request ON work_checks(request)")


def require(ok, reason="分工依据不足，主控核原委托和选线证据"):
    if not ok:
        raise ValueError(reason)


def key(value):
    require(isinstance(value,str) and value.isprintable() and 0 < len(value.strip()) <= 96)
    return " ".join(unicodedata.normalize("NFKC",value).casefold().split())


def design(h,p,d):
    raw=d["work"]
    require(isinstance(raw,dict) and set(raw)<={
        "object","version","duty","series","writes","independent","after","lead",
        "note","why","prefer","reference","separateFrom","exclude"})
    group=h["FLOW"]["objective"](h,p,d)
    require(group,"新分工须关联原始用户目标及必要分项")
    goal,tasks=group
    if "reportFor" in d:
        require(d["reportFor"]==d["objective"]["userMessageId"]
                and d["access"]["requireReturn"] is True,"主控汇报需引用委托本人原消息并核回传条件")
    lead=raw.get("lead",tasks[0] if len(tasks)==1 else None)
    require(lead in tasks,"全目标须指定一个必要分项总负责")
    paths=raw.get("writes")
    require(isinstance(paths,list) and len(paths)<=32 and bool(paths)==(d["access"]["mode"]!="read"),
            "读写方式与写域不一致")
    independent=raw.get("independent",False)
    require(type(independent) is bool)
    for field in ("why","note"):
        value=raw[field]
        require(isinstance(value,str) and value.isprintable() and 4<=len(value.strip())<=240
                and not h["TRIGGERS"]["takeover_prompt"](value))
    after=raw.get("after",[])
    require(isinstance(after,list) and len(after)<=64 and len(after)==len(set(after)))
    for ref in [*after,*(raw[k] for k in ("reference","separateFrom") if k in raw)]:
        require(isinstance(ref,str) and re.fullmatch("[0-9a-f]{64}",ref))
    if "prefer" in raw:
        require(h["uuid"](raw["prefer"]) and raw["prefer"] in set(p["threads"])-{p["main"]})
    work={k:key(raw[k]) for k in ("object","version","duty","series") if k in raw}
    require({"object","version","duty"}<=work.keys())
    work.update(BOUNDS["watch"](h,p,d))
    reporting="reportFor" in d or d.get("timing") or (d.get("continueFrom") or {}).get("timing")
    work["resultMode"]="delivery" if reporting else "session"
    work.update(lead=lead,independent=independent,after=sorted(after),
                writes=sorted(set(map(BOUNDS["relative"],paths))),risk=max(d["taskProfile"]["risk"],d["taskProfile"]["failureCost"]),
                decision=h["sha"](raw["why"]),handover=h["sha"](raw["note"]),
                contract=h["FLOW"]["signature"](h,d))
    for name in ("prefer","reference","separateFrom"):
        if name in raw:
            work[name]=raw[name]
    work["identities"]=BOUNDS["lock_paths"](p,work["writes"])
    return goal,work


def instruction(d):
    w=d["work"]
    fields={k:w[k] for k in ("object","version","duty","series","independent","writes","after","lead") if k in w}
    return "\n分工 "+json.dumps(fields,ensure_ascii=False,sort_keys=True)+"\n交接 "+w["note"]


def inventory(h,db,p):
    """One local metadata join. No reads or probes of individual historical sessions."""
    if not all(h["FLOW"]["has"](db,k) for k in ("attempts","assignments","notifications","reports")):
        return
    # A read-only preview must work on pre-upgrade ledgers as well.
    source=("work_checks" if h["FLOW"]["has"](db,"work_checks") else
            "(SELECT NULL ticket,NULL design,NULL request WHERE 0)")
    # A signed continuation inherits the predecessor's responsibility. Keep
    # history for credit, but a previous round cannot unlock a later one.
    transferred=set()
    if h["FLOW"]["has"](db,"intent_checks"):
        transferred=set(db.execute("""SELECT i.predecessor,i.request
            FROM intent_checks i JOIN attempts t ON t.call_hash=i.ticket
            JOIN assignments a ON a.task=t.task AND a.parent=t.parent AND a.worker=t.worker
            WHERE t.kind='business' AND t.state='received' AND a.turn IS NOT NULL
              AND i.predecessor IS NOT NULL AND i.predecessor!='null'"""))
    # A legacy signature without a plan is still a real commitment. Never
    # treat that worker as a fresh, unassigned nomination.
    for task,parent,worker,state,turn,raw,profile,rid,accepted,signal,corrections,ticket,kind in db.execute(f"""
        WITH activity AS (
            SELECT rowid AS seq,task,parent,worker,target,state,kind,call_hash FROM attempts
            UNION ALL
            SELECT -1,task,parent,worker,NULL,'received','business',NULL FROM assignments a
            WHERE a.turn IS NOT NULL AND NOT EXISTS (
              SELECT 1 FROM attempts t WHERE t.task=a.task AND t.parent=a.parent
              AND t.worker=a.worker AND t.kind='business'))
        SELECT t.task,t.parent,coalesce(t.worker,t.target),t.state,a.turn,a.route,w.design,w.request,
        EXISTS(SELECT 1 FROM reports r JOIN notifications n ON n.request=r.task AND n.token IS r.token
               WHERE r.event='summary' AND n.event=r.event
               AND n.route=a.route AND n.turn=a.turn AND n.state='reported'),
        EXISTS(SELECT 1 FROM notifications n WHERE n.route=a.route AND n.turn=a.turn
               AND NOT EXISTS(SELECT 1 FROM notifications b WHERE b.route=n.route AND b.turn=n.turn
                   AND b.event='blocker' AND b.state!='superseded' AND b.rowid>n.rowid)
               AND ((n.event='dependency' AND n.state='coordinated') OR
                    (n.event='session' AND n.state='local') OR
                    (n.event='summary' AND n.state='reported'))),
        (SELECT count(*) FROM notifications n WHERE n.route=a.route AND n.turn=a.turn
               AND n.event='blocker' AND n.correction=1 AND n.state!='superseded'),t.call_hash,t.kind
        FROM activity t LEFT JOIN assignments a ON a.task=t.task AND a.parent=t.parent
          AND a.worker=t.worker AND t.kind='business'
        LEFT JOIN {source} w ON t.call_hash=w.ticket
        WHERE t.state NOT IN ('failed','superseded','retired')
        AND (t.kind='business' OR t.state IN ('planned','sending') OR
             (w.ticket IS NOT NULL AND t.state='verified' AND NOT EXISTS(
                SELECT 1 FROM attempts b JOIN {source} j ON j.ticket=b.call_hash
                WHERE j.request=w.request AND b.kind='business' AND b.state NOT IN ('failed','retired'))))
        ORDER BY t.seq DESC"""):
        route=json.loads(raw) if raw else {}
        w=json.loads(profile) if profile else {}
        if raw:
            require((route["source"],route["taskId"],route["mainTurn"],route["projectId"],route["main"])==
                    (worker,task,parent,p["project_id"],p["main"]))
            require(not rid or rid==h["request_id"](route))
            rid=h["request_id"](route)
        signed=bool(raw and turn and h["uuid"](turn))
        verified=bool(signed and accepted and not corrections)
        yield dict(task=task,threadId=worker,requestId=rid,turn=turn,work=w,ticket=ticket,kind=kind,
                   signed=signed,verified=verified,corrections=corrections,
                   transferred=bool(signed and (raw,rid) in transferred),
                   released=bool(signed and signal),
                   legacyWrite=not w and route.get("access",{}).get("mode")!="read",
                   state=state)


def facts(row):
    w=row["work"]
    return dict(task=row["task"],requestId=row["requestId"],turn=row["turn"],
                verified=row["verified"],corrections=row["corrections"],
                **{k:w[k] for k in ("object","version","series","duty","risk","writes","lead","after") if k in w})


def provenance(w,history):
    """Expose exact ledger facts. The controller, never a score, chooses the job."""
    signed=[r for r in history if r["signed"]]
    same=[r for r in signed if r["work"].get("object")==w["object"]]
    if w["independent"] and any(not r["work"].get("independent") for r in same):
        return None,"同一对象的参与者不能独立验收"
    if any(r["requestId"]==w.get("separateFrom") for r in signed):
        return None,"按原单证据隔离上下文"
    duty=[r for r in signed if r["work"].get("duty")==w["duty"]
          and r["work"].get("independent")==w["independent"]]
    direct=next((r for r in duty if r in same),None)
    if direct and direct["corrections"]:
        return None,"本对象有纠错，先核交接"
    if direct:
        return "object","同对象同职责有原单"
    if w.get("series") and any(r["verified"] and r["work"].get("series")==w["series"] for r in duty):
        return "series","同系列同职责有已验交付"
    if w.get("reference") and any(r["requestId"]==w["reference"] and not r["corrections"]
            and (not w["independent"] or r in duty) for r in signed):
        return "reference","主控定向引用本项目原单，未验不算实绩"
    return None,"无对应职责或定向原单"


def registered(h,p):
    current=h["project_for"](p["project_id"])
    require(current==p,"登记有变，重新核选线")
    workers=set(p["threads"])-{p["main"]}
    entries=json.loads(h["ROLE"]["REGISTRY"].read_text())
    require(not any(workers.intersection(set(q["threads"])|{q["main"]}) for q in entries if q!=p),
            "登记归属不唯一")
    return workers


def ended(h,tid,turn):
    events=[e["type"] for e in h["host_events"](tid,turn.encode())
            if e.get("turn_id")==turn and e.get("type") in ("task_started","task_complete","turn_aborted")]
    return events==["task_started","task_complete"]


def write_conflict(h,db,p,scope,row):
    """A missing reservation on an in-flight old write means an unknown footprint."""
    prior=row["work"]
    if not (row["legacyWrite"] or prior.get("writes")):
        return False
    if ((row["released"] or row["transferred"]) and row["threadId"] in p["threads"]
            and ended(h,row["threadId"],row["turn"])):
        return False
    if not prior and h["FLOW"]["has"](db,"legacy_writes"):
        saved=db.execute("SELECT scope FROM legacy_writes WHERE ticket=?",(row["ticket"],)).fetchone()
        if saved:
            prior=json.loads(saved[0])
    return not scope or not prior or BOUNDS["conflict"](p,scope,prior)


def claim_legacy_write(h,db,p,ticket,prompt):
    """Run inside claim_call's writer transaction, immediately before sending.

    Only this exact call has both a verified ticket and the original prompt.
    Competing pre-upgrade drafts must take the same lock to become senders.
    """
    if db.execute("SELECT 1 FROM work_checks WHERE ticket=?",(ticket,)).fetchone():
        return
    route=h["parse_prompt"](prompt)
    mode=route["access"]["mode"]
    if mode=="read":
        return
    require(db.execute("SELECT prompt_hash FROM assignments WHERE route=? AND turn IS NULL",
                       (h["canonical"](route),)).fetchone()==(h["sha"](prompt),))
    scope=BOUNDS["legacy_scope"](p,prompt) if mode=="workspace" else None
    for row in inventory(h,db,p):
        if row["ticket"]==ticket or (not row["work"] and
                (row["kind"]!="business" or (row["state"]=="planned" and not row["signed"]))):
            continue
        require(not write_conflict(h,db,p,scope,row),"旧票与未结写单无法确认互斥，保留原单")
    if scope:
        require(scope["identities"]==BOUNDS["lock_paths"](p,scope["writes"]),"旧票写域指向已变")
        db.execute("INSERT INTO legacy_writes VALUES(?,?)",(ticket,h["canonical"](scope)))


def view(h,db,p,w,rid,goal,*,ticket="",fresh=None):
    workers=registered(h,p)
    BOUNDS["recheck"](h,p,w)
    blocked=set(w["exclude"])
    if h["FLOW"]["has"](db,"work_excluded"):
        blocked.update(t for t, in db.execute("SELECT worker FROM work_excluded WHERE objective=?",(goal,)))
        require(not db.execute("SELECT 1 FROM work_stale WHERE ticket=?",(ticket,)).fetchone(),
                "执行线出现忙碌或审批信号，旧票失效")
    history=defaultdict(list)
    busy=set()
    reports=set()
    direct=set()
    confirmed=set()
    siblings=set()
    parts={r for r, in db.execute("SELECT request FROM objectives WHERE objective=?",(goal,))
           if r and r!=rid} if h["FLOW"]["has"](db,"objectives") else set()
    for r in inventory(h,db,p):
        tid,prior,other=r["threadId"],r["work"],r["requestId"]
        if other==rid:
            if r["signed"] and tid in workers:
                history[tid].append(r)
            continue
        if tid in workers:
            history[tid].append(r)
            if other in parts and other not in w["after"]:
                siblings.add(tid)
        if r["signed"] and tid in workers:
            confirmed.add(other)
            if prior.get("object")==w["object"] or (w.get("series") and prior.get("series")==w["series"]):
                direct.add(other)
        released=r["released"] or r["transferred"]
        if r["legacyWrite"] and w["writes"] and write_conflict(h,db,p,w,r):
            raise ValueError("旧写单在途或缺少写域、交接证据，先核原单")
        conflict=prior and ((BOUNDS["overlap"](w["identities"],prior.get("identities",[]))
                              if released else BOUNDS["conflict"](p,w,prior)) or
                  (w["object"]==prior["object"] and (w["duty"]==prior["duty"] or
                   (w["independent"] and prior["writes"]) or (prior["independent"] and w["writes"]))))
        if released:
            if conflict or other in w["after"]:
                require(tid in workers and ended(h,tid,r["turn"]),
                        "交付尚缺对应执行轮正常结束凭据，不能交接")
            if not r["transferred"]:
                reports.add(other)
            continue
        if tid:
            busy.add(tid)
        if conflict:
            raise ValueError("原责任或写域在途、待验或投递未明，先核原单")
    require(set(w["after"])<=reports,"前置交付未签收验真或未确认交接")
    for field in ("reference","separateFrom"):
        require(field not in w or w[field] in confirmed,"原单依据未签收或不在本项目")
    require(not w.get("separateFrom") or w["separateFrom"] in direct,"清洁交接须引用同对象或同系列的真实原单")
    if h["FLOW"]["has"](db,"work_checks"):
        for owner,group,worker,design,issued,state,slot in db.execute("""
            SELECT w.request,w.objective,w.worker,w.design,s.issued,s.state,w.ticket
            FROM work_checks w LEFT JOIN speed_checks s ON w.ticket=s.ticket
            WHERE w.objective=? OR s.state IN ('requested','setting')""",(goal,)):
            other=json.loads(design)
            speed=state in ("requested","setting") and h["SPEED"]["fresh"]((issued,))
            if not speed and not db.execute("SELECT 1 FROM attempts WHERE call_hash=?",(slot,)).fetchone():
                continue
            if group==goal:
                require(other.get("resultMode","delivery")==w.get("resultMode","delivery"),"同一目标的交付通知约定不一致")
                require(other["lead"]==w["lead"],"同一目标总负责分项冲突")
            if speed and slot!=ticket:
                require(owner!=rid,"本单已有调速预检，复核原票据")
                busy.add(worker)
                require(not BOUNDS["conflict"](p,w,other) and
                        (w["object"],w["duty"])!=(other["object"],other["duty"]),"另有相关调速预检")
    basis={}
    rationale={}
    for tid,rows in history.items():
        fact,why=provenance(w,rows)
        if fact:
            basis[tid]=fact
        rationale[tid]=why
    if fresh:
        require(fresh in workers and fresh not in busy and fresh not in history,"新线已被占用")
        basis={fresh:"created"}
        rationale[fresh]="本单已核初始化和登记，只交原新线"
    # Cold nominations never outrank a relevant incumbent. Only a genuinely
    # lone registered worker needs no explicit nomination.
    if not fresh and not w["independent"] and not w["risk"]:
        seed=w.get("prefer") or (next(iter(workers)) if len(workers)==1 and not w.get("separateFrom") else None)
        if seed and seed not in history and seed in workers:
            basis[seed]="nomination"
            rationale[seed]="低风险首次委派，未计历史实绩"
    require(not fresh or fresh not in blocked,"新线已被明确排除，保留原单")
    for tid in blocked:
        basis.pop(tid,None)
        rationale[tid]="本目标禁扰，不调速、不唤醒、不派单"
    for tid in siblings:
        basis.pop(tid,None)
        rationale[tid]="同一目标的独立分项使用不同专线"
    if h["FLOW"]["has"](db,"work_busy"):
        # Never accept a reordered candidate list as evidence that a busy
        # worker is free. Require a later completed native turn.
        for tid,observed in db.execute("SELECT worker,observed FROM work_busy WHERE objective=?",(goal,)):
            if tid in basis and tid not in busy:
                latest=h["ACCESS"]["observe"](h["session_file"],tid)["turn"]
                require(latest and latest!=observed and h["completed"](p,tid,latest),
                        "相关专线忙碌或审批未解除，先核对应执行轮")
    relevant={tid:dict(basis=fact,busy=tid in busy,reason=rationale[tid],
                        versionMatch=any(r["signed"] and r["work"].get("object")==w["object"]
                                         and r["work"].get("version")==w["version"]
                                         and r["work"].get("duty")==w["duty"] for r in history[tid]),
                        recent=[facts(r) for r in history[tid][:3]]) for tid,fact in basis.items()}
    # Only the directory and relevant facts are sealed. Unrelated, isolated
    # branches can proceed concurrently without invalidating each other.
    return dict(snapshot=h["sha"](h["canonical"]([sorted(workers),relevant,goal,sorted(blocked),w["stamp"],w["identities"]])),
                alternatives={t:reason for t,reason in rationale.items() if t not in basis and
                              any(r["work"].get("object")==w["object"] for r in history[t])},
                candidates=relevant,registered=len(workers),skip=rationale,
                active=len(busy),fresh=fresh,excluded=sorted(blocked))


def legacy(h,db,p,d,fresh):
    """Only a verifiable 4.25 operation can continue without a new design.

    The caller cannot turn an arbitrary new task into legacy work with a flag.
    FLOW and the transport still verify the immutable request, rejection or
    signed predecessor. Never promote an old read plan to an unscoped write.
    """
    msg="主控须按原委托补齐 objective、work、责任与写域，再预检。无需用户另行许可"
    resume=d.get("resumeUnsent") or {}
    key=resume.get("callHash") or (d.get("create") or {}).get("replaces")
    before=d.get("continueFrom")
    require(fresh or key or before,msg)
    rid=h["FLOW"]["owner"](h,db,p,d)
    require(not db.execute("SELECT 1 FROM work_checks WHERE request=?",(rid,)).fetchone(),msg)
    if before:
        require(before.get("taskId")==d["taskId"] and h["request_id"](before)==rid
                and any(line.get("threadId")==before["source"] for line in d["lines"])
                and not d.get("create"),msg)
        # An old signature can extend only its own immutable read commission.
        # A signed source alone must not admit a new goal under the same number.
        proof=db.execute("""SELECT i.signature,c.predecessor FROM assignments a
            JOIN attempts t ON t.task=a.task AND t.parent=a.parent AND t.worker=a.worker
            JOIN intent_checks c ON t.call_hash=c.ticket
            JOIN intentions i ON i.task=t.task AND i.parent=t.parent AND c.request=i.request
            WHERE a.route=? AND a.turn IS NOT NULL AND t.kind='business' AND t.state='received'
              AND i.request=?""",(h["canonical"](before),rid)).fetchall()
        require(len(proof)==1,msg)
        signature,predecessor=proof[0]
        earlier=dict(d,mainTurn=before["mainTurn"])
        earlier.pop("continueFrom")
        if previous:=json.loads(predecessor):
            earlier["continueFrom"]=previous
        # A one-off tool reference can be inherited from the exact signed
        # predecessor. ACCESS still checks its typed source and revocation.
        ref=before.get("access",{}).get("browserSource")
        if ref:
            require("browserSource" not in d or d["browserSource"]==ref,msg)
        if ref and "browserSource" not in d and signature!=h["FLOW"]["signature"](h,earlier):
            earlier["browserSource"]=ref
        require(signature==h["FLOW"]["signature"](h,earlier),msg)
    else:
        row=db.execute("""SELECT t.call_hash,t.parent,i.signature,c.target FROM attempts t
            JOIN intentions i ON i.parent=t.parent AND i.task=t.task JOIN creations c ON c.call_hash=t.call_hash
            WHERE i.request=? AND t.task=? AND t.kind='create'""",(rid,d["taskId"])).fetchone()
        require(row and (row[0]==key if key else
                fresh and row[3]==fresh and row[1]==d["mainTurn"] and row[2]==h["FLOW"]["signature"](h,d)),msg)
    require(d.get("access",{}).get("mode")=="read","旧写单无可核写域，仅查原签收，不追加调用")
    require(not BOUNDS["declared"](p,d),"原单有禁扰约束，需重新核实分工")
    if d.get("objective"):
        _,blocked=BOUNDS["messages"](h,p,[d["objective"]["turnId"],d["objective"]["userMessageId"]])
        require(not blocked,"旧单有新增禁扰条件，停止触达")
    else:
        # Old commissions without an objective still honour direct prohibitions.
        original=before["mainTurn"] if before else row[1]
        require(not old_exclusions(h,p,original),"原单有禁扰约束，不追加调用")
    return None


def old_exclusions(h,p,parent):
    if not any((h["HOME"]/"sessions").glob("*/*/*/rollout-*-"+p["main"]+"*.jsonl")):
        return set()
    starts=h["FLOW"]["turn_requests"](h,p,parent)
    if not starts:
        return set()
    return BOUNDS["messages"](h,p,[parent,starts[0][0]])[1]


def observe(h,db,p,d):
    """Monotone exclusions apply to this objective only, never to registration."""
    goal,_=h["FLOW"]["objective"](h,p,d)
    excluded=BOUNDS["declared"](p,d)
    db.executemany("INSERT OR IGNORE INTO work_excluded VALUES(?,?)",[(goal,t) for t in excluded])
    for line in d.get("lines",[]):
        if line.get("threadId") not in p["threads"]:
            continue
        status=line.get("status") or {}
        last=line.get("lastTurn") or {}
        if (status.get("type") in ("active","waitingOnApproval") or status.get("activeFlags")
                or line.get("activeTaskId") or last.get("activeFlags")
                or last.get("status") in ("inProgress","active","waitingOnApproval")):
            tid=line["threadId"]
            seen=h["ACCESS"]["observe"](h["session_file"],tid)["turn"]
            if seen and not h["completed"](p,tid,seen):
                # Its own completion can release a native active turn. If
                # metadata was already idle, require newer completion evidence.
                seen=None
            db.execute("INSERT OR REPLACE INTO work_busy VALUES(?,?,?)",(goal,tid,seen))
            db.execute("""INSERT OR IGNORE INTO work_stale SELECT ticket FROM work_checks
                WHERE worker=? UNION SELECT call_hash FROM attempts WHERE worker=? AND state='planned'
                UNION SELECT ticket FROM speed_checks WHERE worker=?""",(tid,tid,tid))


def inspect(h,db,p,d,*,fresh=None):
    if fresh and h["FLOW"]["has"](db,"work_checks"):
        # The newly enrolled worker belongs to the creation ticket, even
        # when the caller reuses the human-readable number in another turn.
        pinned=db.execute("""SELECT w.request,w.design FROM creations c JOIN work_checks w
                             ON c.call_hash=w.ticket WHERE c.target=? AND c.task=?""",
                          (fresh,d["taskId"])).fetchone()
        if pinned:
            require("work" in d and h["FLOW"]["owner"](h,db,p,d)==pinned[0] and
                    h["FLOW"]["signature"](h,d)==json.loads(pinned[1])["contract"],
                    "新线仅承接原始委托，不能换轮、改目标或省略分工")
    if "work" not in d:
        return legacy(h,db,p,d,fresh)
    goal,w=design(h,p,d)
    if h["FLOW"]["has"](db,"work_excluded"):
        w["exclude"]=sorted(set(w["exclude"])|{t for t, in db.execute(
            "SELECT worker FROM work_excluded WHERE objective=?",(goal,))})
    rid=h["FLOW"]["owner"](h,db,p,d) if h["FLOW"]["has"](db,"intentions") else h["FLOW"]["default_id"](
        h,p,d["taskId"],d["mainTurn"])
    if h["FLOW"]["has"](db,"work_checks"):
        old=db.execute("""SELECT w.design FROM work_checks w JOIN attempts t
                       ON w.ticket=t.call_hash WHERE w.request=? ORDER BY t.rowid DESC LIMIT 1""",(rid,)).fetchone()
        if old:
            prev=json.loads(old[0])
            if d.get("continueFrom"):
                require(all(w.get(k)==prev.get(k) for k in ("object","duty","independent","lead","writes","resultMode")),
                        "接续不得偷换对象、职责、总负责或写域")
            elif not d.get("resumeUnsent") and not (d.get("create") or {}).get("replaces"):
                require(prev["contract"]==w["contract"],"新线仅承接原单，禁止变更目标、分工或范围")
    return dict(view(h,db,p,w,rid,goal,ticket=d.get("speedTicket",""),fresh=fresh),
                design=w,request=rid,objective=goal)


def roster(h,p,d):
    with h["read_ledger"](p) as db:
        result=inspect(h,db,p,d)
        require(result)
        return dict(ready=False,rosterOnly=True,**{k:result[k] for k in
                    ("registered","active","candidates","alternatives","excluded")})


def seal(h,db,p,d,ticket,worker,decision):
    if not decision:
        enrolled=worker and db.execute("SELECT 1 FROM creations WHERE target=? AND task=?",
                                       (worker,d["taskId"])).fetchone()
        require(inspect(h,db,p,d,fresh=worker if enrolled else None) is None)
        return
    live=inspect(h,db,p,d,fresh=decision["fresh"])
    require(all(h["completed"](p,t,v) for t,v in decision["checked"].items()),"复核时执行轮已变更")
    require(live["design"]==decision["design"] and live["snapshot"]==decision["snapshot"],"选线证据有变，保留原单")
    if "speedTicket" in d:
        saved=db.execute("SELECT worker,snapshot FROM work_checks WHERE ticket=?",(d["speedTicket"],)).fetchone()
        require(current(h,db,p,d["speedTicket"]) and saved==(worker,live["snapshot"]),"调速后的责任线或证据有变")
    if worker:
        require(worker in live["candidates"] and not live["candidates"][worker]["busy"])
    checked=h["canonical"]([decision["checked"],live["fresh"]])
    db.execute("INSERT INTO work_checks VALUES(?,?,?,?,?,?,?,?)",
               (ticket,live["request"],live["objective"],worker,h["canonical"](live["design"]),
                live["snapshot"],checked,decision["reason"]))


def old_ticket(h,db,p,ticket):
    """A missing design is not proof of a pre-upgrade ticket."""
    proof=db.execute("""SELECT i.source,i.request,i.parent,coalesce(t.worker,s.worker)
        FROM intent_checks i
        LEFT JOIN attempts t ON t.call_hash=i.ticket AND i.task=t.task AND t.parent=i.parent
        LEFT JOIN speed_checks s ON s.ticket=i.ticket AND s.parent=i.parent
        WHERE i.ticket=? AND (t.call_hash IS NOT NULL OR s.ticket IS NOT NULL)""",(ticket,)).fetchone()
    if not proof or db.execute("SELECT 1 FROM work_stale WHERE ticket=?",(ticket,)).fetchone():
        return False
    source,rid,parent,worker=proof
    if db.execute("SELECT 1 FROM work_checks WHERE request=?",(rid,)).fetchone():
        return False
    if worker:
        if worker not in p["threads"] or worker==p["main"]:
            return False
        if source:
            src,_,_=json.loads(source)
            _,excluded=BOUNDS["messages"](h,p,[src["turnId"],src["userMessageId"]])
            goal=h["FLOW"]["digest"](h,[p["main"],p["project_id"],src["turnId"],src["userMessageId"]])
            if worker in excluded or db.execute(
                    "SELECT 1 FROM work_excluded WHERE objective=? AND worker=?",(goal,worker)).fetchone():
                return False
        elif worker in old_exclusions(h,p,parent):
            return False
        # Existing unscoped tickets cannot leapfrog the new scoped owner.
        if db.execute("SELECT 1 FROM work_checks WHERE worker=?",(worker,)).fetchone():
            for item in inventory(h,db,p):
                if (item["threadId"]==worker and item["work"] and
                        not item["released"] and not item["transferred"]):
                    return False
            if any(h["SPEED"]["fresh"](item) for item in db.execute(
                    """SELECT issued FROM speed_checks JOIN work_checks USING(ticket)
                       WHERE work_checks.worker=? AND state IN ('requested','setting')""",(worker,))):
                return False
    return True


def current(h,db,p,ticket):
    row=db.execute("""SELECT request,objective,worker,design,snapshot,checked FROM work_checks
                      WHERE ticket=?""",(ticket,)).fetchone()
    if not row:
        return old_ticket(h,db,p,ticket)
    rid,goal,worker,design,expected,details=row
    checked,fresh=json.loads(details)
    live=view(h,db,p,json.loads(design),rid,goal,ticket=ticket,fresh=fresh)
    return (live["snapshot"]==expected and (not worker or (worker in checked and worker in live["candidates"]))
            and all(h["completed"](p,tid,turn) for tid,turn in checked.items()))
