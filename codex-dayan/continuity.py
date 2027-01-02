"""Intent ordering, recovery discipline and controller-visible delivery.

All writes share handoff's project transaction. No worker payload, message text
or grant is stored here. A transport observation is never business acceptance.
"""
import json
import re


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS intentions(
        task TEXT,parent TEXT,request TEXT,signature TEXT,mark INTEGER,phase TEXT,
        PRIMARY KEY(task,parent))""")
    db.execute("""CREATE TABLE IF NOT EXISTS approval_marks(
        ref TEXT PRIMARY KEY, stamp TEXT, expected TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS objectives(
        objective TEXT, task TEXT, request TEXT UNIQUE, PRIMARY KEY(objective,task))""")
    db.execute("""CREATE TABLE IF NOT EXISTS intent_order(
        objective TEXT PRIMARY KEY, position INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS intent_sources(
        objective TEXT PRIMARY KEY, origin TEXT, message TEXT, body_hash TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS intent_checks(
        ticket TEXT PRIMARY KEY, task TEXT, parent TEXT, request TEXT,
        source TEXT, predecessor TEXT, ownership TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS presentations(
        ref TEXT PRIMARY KEY, owner TEXT, state TEXT, evidence TEXT)""")


def has(db, name):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def digest(h, parts):
    return h["sha"](h["canonical"](parts))


def default_id(h,p,task,parent):
    return digest(h,[p["project_id"],p["main"],parent,task])


def signature(h,d):
    # Rerouting can change available lines and raise effort, never change the order.
    fixed={k:v for k,v in d.items() if k not in ("lines","create","speedTicket","call","prompt")}
    fixed["taskProfile"]={k:v for k,v in fixed["taskProfile"].items() if k not in ("failures","previousThinking")}
    return digest(h,fixed)


def question(text):
    """Fast read-only path. A negative result is never authority to dispatch."""
    compact=re.sub(r"\s+","",text)
    return bool(re.fullmatch(
        r"[?？]+|(?:现在|目前|这个|这单|那个|之前的|请问|想问下|请问一下)*"
        r"(?:(?:进度|进展|状态|结果|情况)(?:怎么样了?|怎样了?|如何了?|到哪了?|呢|咋样了?|还有吗)?"
        r"|怎么样了|好了没|好了吗|做完了吗|搞定了吗|完成了吗|有结果了吗|还要多久|到哪了|好了告诉我)"
        r"[?？。！!…]*",compact))


def status_request(text):
    """Positive read intent, used also for pre-ledger requests and historical holds."""
    return question(text) or bool(re.fullmatch(
        r"(?:请|麻烦|帮我|再|重新|只|想|现在|目前|能否|能不能|一下)*"
        r"(?:查|看|问|说|核对|核实|确认|检查|查询|了解|跟进|汇报|告诉我|知道)(?:一下|下|看)?"
        r"(?:刚才|之前|刚刚|原来|这|那|上|原|的|一|个|项|笔|单|任务|委托|工作|目前|现在|最新)*"
        r"(?:进展|进度|状态|情况|结果|到哪了|怎么样了?)[呢吗了?？。！!…]*",re.sub(r"\s+","",text)))


def independent(text):
    """A collision needs an affirmative separate scope or an explicit repeat.

    An inquiry verb, another message ID, a worker final or a changed plan
    cannot establish that distinction. Ambiguous prose stays read-only.
    """
    text=text.strip()
    if (status_request(text) or re.search(
            r"[?？]|不要|不用|无需|禁止|别再|撤销|只是问|只查进度|例如|示例|进展|进度|原单|原任务|上次的状态",text)):
        return False
    if re.match(r"^(?:new|second|separate|another|independent)\s+(?:task|commission|request)\b"
                r"|^(?:please\s+)?(?:redo|repeat)\s+.+",text,re.I):
        return True
    action=re.fullmatch(
        r"((?:(?:请|帮我|麻烦|另请|再请|另外|单独|现在|另行|重新|再|这次|独立)[，,：:\s]*)*)"
        r"(新任务|新委托|新建|重做|重查|核对|核查|核验|核实|检查|做|执行|验收|验证|复核|整理|生成|撰写|导出|处理|测试|修改|修复|实施|开发|查一下|跑)"
        r"(.+)",text,re.S)
    if not action:
        return False
    prefix,verb,subject=action.groups()
    # Rechecking / looking again is not a second deliverable. For a read
    # request require a distinct object or a repeat of a named operation.
    if verb in ("查一下","重查","核对","核查","核实","检查","复核"):
        return bool(re.match(
            r"(?:一下|一次)?(?:独立|另[一外]|其他|新的|下一[期批项]|第[二三四五六七八九十2-9])",subject)
            or (re.search(r"另|独立|单独|重新",prefix) and not re.search(
                r"一下|刚才|那[笔件个]|怎么|多久|到哪|消息|结果|情况|状态|没有|是否",subject)))
    return (verb.startswith(("新","重")) or bool(re.search(r"另|独立|单独|重新",prefix))
            or bool(re.match(r"(?:一下|一次)?(?:独立|另[一外]|新的|下一[期批项]|第[二三四五六七八九十2-9])",subject))
            or ("再" in prefix and verb in ("做","执行","跑","核验") and subject.startswith("一次")))


def turn_requests(h,p,parent):
    """Only direct user items in this registered controller turn, in native order."""
    return [(ev["item"].get("id"),text) for ev in h["host_events"](p["main"],parent.encode())
            if ev.get("turn_id")==parent and (text:=h["BROWSER"]["request"](ev,p["main"])) is not None]


def is_query(h,p,d):
    if d.get("followUp") or question(d.get("goal","")):
        return True
    try:
        if any(status_request(text) for _,text in turn_requests(h,p,d["mainTurn"])):
            return True
    except (ValueError,FileNotFoundError):
        if any((h["HOME"]/"sessions").glob("*/*/*/rollout-*-"+p["main"]+"*.jsonl")):
            raise
    return False


def objective(h,p,d,*,record=None):
    spec=d.get("objective")
    if spec is None:
        return None
    if not isinstance(spec,dict) or set(spec)!={"turnId","userMessageId","tasks"}:
        raise ValueError("需原始用户委托和完整必要分项")
    turn,mid,tasks=spec["turnId"],spec["userMessageId"],spec["tasks"]
    if (not h["uuid"](turn) or not h["uuid"](mid) or not isinstance(tasks,list)
            or not 1<=len(tasks)<=64 or any(not isinstance(t,str) or not re.fullmatch(r"[\w.-]+",t) for t in tasks)
            or len(set(tasks))!=len(tasks) or d["taskId"] not in tasks):
        raise ValueError("用户目标或分项冲突")
    goal=digest(h,[p["main"],p["project_id"],turn,mid])
    source=dict(threadId=p["main"],turnId=turn,userMessageId=mid)
    if record is None:
        text=h["BROWSER"]["original"](source,h["host_events"])
    else:
        # Capture the native message order in the dispatch transaction. A
        # later dispatch of a deferred task cannot make that intent newer.
        # Store just its ordinal, never the user's text or a transcript.
        matches=[]
        events=(ev for ev in h["host_events"](p["main"],b'UserMessage')
                if ev.get("type")=="item_completed" and ev.get("thread_id")==p["main"]
                and ev.get("item",{}).get("type")=="UserMessage")
        for i,ev in enumerate(events):
            if ev.get("turn_id")==turn and ev["item"].get("id")==mid:
                matches.append((i,h["BROWSER"]["request"](ev,p["main"])))
        (position,text),=matches
        if not text:
            raise ValueError("缺少原始用户委托")
        record.execute("INSERT OR IGNORE INTO intent_order VALUES(?,?)",(goal,position))
        if record.execute("SELECT position FROM intent_order WHERE objective=?",(goal,)).fetchone()!=(position,):
            raise ValueError("原始委托位置不一致，核对原轮")
    if status_request(text):
        raise ValueError("追问只查状态")
    if record is not None:
        identity=(turn,mid,h["sha"](text))
        record.execute("INSERT OR IGNORE INTO intent_sources VALUES(?,?,?,?)",(goal,*identity))
        if record.execute("SELECT origin,message,body_hash FROM intent_sources WHERE objective=?",
                          (goal,)).fetchone()!=identity:
            raise ValueError("原生委托凭据不一致")
    return goal,sorted(tasks)


def owner(h,db,p,d):
    """Resolve identity only. Existing native refusal/transfer checks still gate the call."""
    task,parent=d["taskId"],d["mainTurn"]
    original=d.get("continueFrom")
    resume=d.get("resumeUnsent")
    replaces=(d.get("create") or {}).get("replaces")
    if sum(x is not None for x in (original,resume,replaces))>1:
        raise ValueError("原单接续路径冲突")
    pinned=db.execute("SELECT request FROM intentions WHERE task=? AND parent=?",(task,parent)).fetchone()
    if resume or replaces:
        key=resume["callHash"] if resume else replaces
        previous,=db.execute("""SELECT parent FROM attempts WHERE call_hash=? AND task=?
            AND kind='create' AND mid=? AND standing=1 AND target IS NULL""",
            (key,task,d["userMessageId"])).fetchone()
        rid=default_id(h,p,task,previous)
        old=db.execute("SELECT request,signature FROM intentions WHERE task=? AND parent=?",
                       (task,previous)).fetchone()
        # resumeUnsent compares the entire original native command in unsent.preflight,
        # including same-turn transfers where the intention changes phase in place.
        if old and old[0]!=rid:
            raise ValueError("恢复凭据不属于原委托")
        if old and not resume:
            before=dict(d,mainTurn=previous)
            if old[1]!=signature(h,before):
                raise ValueError("恢复须保持原委托、目标、分支及授权")
        if resume and (resume["requestId"]!=rid or resume["eventTurn"]!=parent):
            raise ValueError("接续凭据与原始请求不匹配")
    elif original:
        rid=h["request_id"](original)
    else:
        rid=pinned[0] if pinned else default_id(h,p,task,parent)
    if pinned and pinned[0]!=rid:
        raise ValueError("本轮已有不同归属，保留原单")
    return rid


def bind(h,db,p,d,*,phase="planned",route=None):
    task,parent=d["taskId"],d["mainTurn"]
    rid=owner(h,db,p,d)
    if route and h["request_id"](route)!=rid:
        raise ValueError("预检与投递归属不一致")
    group=objective(h,p,d,record=db)
    if group:
        goal,tasks=group
        prior=dict(db.execute("SELECT task,request FROM objectives WHERE objective=?",(goal,)))
        if prior and (sorted(prior)!=tasks or prior[task] not in (None,rid)):
            raise ValueError("原目标分项或责任委托已存在，核原单")
        if not prior:
            db.executemany("INSERT INTO objectives VALUES(?,?,NULL)",[(goal,t) for t in tasks])
        db.execute("UPDATE objectives SET request=? WHERE objective=? AND task=?",(rid,goal,task))
    mark,=db.execute("SELECT coalesce(max(rowid),0) FROM attempts").fetchone()
    current=db.execute("SELECT request FROM intentions WHERE task=? AND parent=?",(task,parent)).fetchone()
    if current and current[0]!=rid:
        raise ValueError("同号同轮归属冲突")
    db.execute("""INSERT INTO intentions VALUES(?,?,?,?,?,?)
        ON CONFLICT(task,parent) DO UPDATE SET phase=excluded.phase, signature=excluded.signature""",
        (task,parent,rid,signature(h,d),mark,phase))


def verify_refusal(h,db,task,parent):
    # Late native evidence invalidates a pre-delivery failure even if the
    # original sender never managed to persist its receipt.
    for raw,turn,ph in db.execute("""SELECT a.route,a.turn,a.prompt_hash FROM assignments a
        JOIN attempts t ON a.worker=t.worker AND a.task=t.task AND a.parent=t.parent
        WHERE t.task=? AND t.parent=? AND t.kind='business' AND t.state='failed'""",(task,parent)):
        if turn or h["worker_turn"](json.loads(raw),ph):
            raise ValueError("原线出现承接证据，停止换线")


def prior_owners(db,task,parent):
    # Include legacy and out-of-order native signatures, even without an attempt.
    return db.execute("""SELECT a.parent,a.worker,a.route,a.turn,t.state FROM assignments a
        LEFT JOIN attempts t ON t.task=a.task AND t.parent=a.parent
          AND t.worker=a.worker AND t.kind='business'
        WHERE a.task=? AND a.parent!=? AND (a.turn IS NOT NULL OR t.state IS NOT 'failed')
        ORDER BY a.rowid""",(task,parent)).fetchall()


def fresh_instruction(h,p,src,text):
    """A native separate request must still be current at the actual tool boundary."""
    if not independent(text):
        return False
    seen=False
    for ev in h["host_events"](p["main"],(b'UserMessage',b'task_started',b'task_complete',b'turn_aborted')):
        current=h["BROWSER"]["request"](ev,p["main"])
        if current is not None:
            if seen:
                return False
            seen=(ev.get("turn_id"),ev["item"].get("id"),current)==(src["turnId"],src["userMessageId"],text)
        elif seen and ev.get("type") in ("task_started","task_complete","turn_aborted"):
            return False
    return seen


def new_commission(h,db,p,task,parent,owners,src,text):
    if src["threadId"]!=p["main"] or src["turnId"]!=parent or any(r[0]==parent for r in owners):
        return False
    # Native identity and the latest instruction are checked both when planning and
    # when consuming a ticket. In particular, an earlier instruction in the same
    # turn cannot override a later user correction or a request for status.
    if not fresh_instruction(h,p,src,text):
        return False
    for old,worker,raw,turn,state in owners:
        original=json.loads(raw)
        if (not turn or state not in (None,"received") or original["mainTurn"]!=old or original["taskId"]!=task
                or worker!=original["source"] or h["validate"](original)!=p
                or (original.get("authorizationKind")=="standing" and src["userMessageId"]==original["userMessageId"])):
            return False
        if original.get("objectiveId"):
            binding=db.execute("""SELECT o.objective,s.message FROM objectives o
                                  JOIN intent_sources s USING(objective)
                                  WHERE o.request=? AND o.task=?""",(h["request_id"](original),task)).fetchone()
            if not binding or binding[0]!=original["objectiveId"] or binding[1]==src["userMessageId"]:
                return False
    return True


def inspect_only(h,p,d):
    """Resolve collisions before opening a writable ledger, even with only a spare line.

    Recovery tickets are checked separately against their immutable original.
    Ordinary re-use of a number requires a distinct, first-hand native commission.
    """
    if is_query(h,p,d):
        return True
    if d.get("resumeUnsent") or (d.get("create") or {}).get("replaces") or d.get("continueFrom"):
        return False
    task,parent=d["taskId"],d["mainTurn"]
    with h["read_ledger"](p) as db:
        if db is None:
            return False
        db.execute("BEGIN")
        if not any(has(db,table) and db.execute(
                f"SELECT 1 FROM {table} WHERE task=? AND parent!=? LIMIT 1",(task,parent)).fetchone()
                for table in ("assignments","attempts","intentions")):
            return False
        # A plan already started in this turn can still receive a late approval
        # observation. Never redirect that observation onto a fresh intent.
        if has(db,"attempts") and db.execute(
                "SELECT 1 FROM attempts WHERE task=? AND parent=?",(task,parent)).fetchone():
            return False
        spec=d.get("objective")
        if not isinstance(spec,dict) or spec.get("turnId")!=parent:
            return True
        src=dict(threadId=p["main"],turnId=parent,userMessageId=spec.get("userMessageId"))
        try:
            text=h["BROWSER"]["original"](src,h["host_events"])
            return not fresh_instruction(h,p,src,text)
        except h["ERRORS"]:
            return True


def command_history(h,worker,turn):
    """Only native command identities and transitions, never the command or its output."""
    history=[]
    for ev in h["host_events"](worker,turn.encode()):
        if ev.get("turn_id")!=turn or ev.get("thread_id")!=worker:
            continue
        kind,item=ev.get("type"),ev.get("item") or {}
        if kind not in ("item_started","item_completed") or item.get("type")!="CommandExecution":
            continue
        ident=item.get("id")
        if not isinstance(ident,str) or not ident.strip():
            raise ValueError("缺少执行项标识")
        code=item.get("exit_code")
        ok=(item.get("status")=="completed" and type(code) is int and code==0 and not item.get("error"))
        history.append((kind,ident,ok))
    return history


def mark_approval(h,db,route,turn,blocker=None,last=None):
    # The controller and worker may observe the hold in either order. Keep
    # independent checkpoints so a replay cannot resolve a later approval.
    if route.get("resultMode")!="session" or not h["uuid"](turn):
        return
    ref=digest(h,[route,turn,blocker])
    expected=None
    try:
        stamp=digest(h,command_history(h,route["source"],turn))
        # A truncated repeat observation must not erase a known item constraint.
        items=[i for i in (last or {}).get("items") or () if i.get("status")=="waitingOnApproval"
               or "waitingOnApproval" in (i.get("activeFlags") or ())]
        if items:
            item,=items
            if item.get("type") not in ("commandExecution","CommandExecution") or not item.get("id"):
                raise ValueError("审批项不能由命令结果核实")
            expected=digest(h,item["id"])
    except h["ERRORS"]:
        # Missing native evidence must not suppress a blocker or become
        # positive evidence on a later truncated preview.
        stamp=expected=""
    db.execute("""INSERT INTO approval_marks VALUES(?,?,?)
        ON CONFLICT(ref) DO UPDATE SET stamp=excluded.stamp,
        expected=coalesce(excluded.expected,approval_marks.expected)""",(ref,stamp,expected))


def approval_resumed(h,db,route,turn,key):
    """A visible blocker plus its owner's verified finish and fresh native progress.
    This only reconciles a completed delivery. It never grants host approval.
    """
    worker=route["source"]
    if db.execute("SELECT route FROM assignments WHERE worker=? AND turn=?",
                  (worker,turn)).fetchall()!=[(h["canonical"](route),)]:
        return False
    try:
        events=command_history(h,worker,turn)
    except h["ERRORS"]:
        return False
    if not events or events[-1][0]!="item_completed" or not events[-1][2]:
        return False
    before=events[:-1]
    ident=events[-1][1]
    if any(kind=="item_completed" and name==ident for kind,name,_ in before):
        return False
    pending=set()
    for kind,name,_ in before:
        if kind=="item_started":
            pending.add(name)
        else:
            pending.discard(name)
    if pending and pending!={ident}:
        return False
    # Some hosts include a start only after approval. Without a start,
    # require a unique new successful completion since both observations.
    stamps={digest(h,before)}
    if before and before[-1][:2]==("item_started",ident):
        stamps.add(digest(h,before[:-1]))
    for marker in (None,key):
        row=db.execute("SELECT stamp,expected FROM approval_marks WHERE ref=?",
                       (digest(h,[route,turn,marker]),)).fetchone()
        if not row or row[0] not in stamps or row[1] not in (None,digest(h,ident)):
            return False
    return True


def session_event(db,raw,turn):
    row=db.execute("""SELECT event FROM notifications WHERE route=? AND turn=?
        AND event IN ('session','blocker') AND state!='superseded' ORDER BY rowid DESC LIMIT 1""",
        (raw,turn)).fetchone()
    return row and row[0]


def pin_approval(h,db,task,signed,last=None):
    """Use the signed parent even if this is a pre-intentions ledger."""
    parent,raw=signed
    route=json.loads(raw)
    h["validate"](route)
    if (route["taskId"],route["mainTurn"])!=(task,parent):
        raise ValueError("审批签收归属冲突，保留原单")
    rid=h["request_id"](route)
    if route.get("resultMode")=="session":
        turn,=db.execute("SELECT turn FROM assignments WHERE route=?",(raw,)).fetchone()
        # A stale preflight cannot re-open an already delivered session.
        if session_event(db,raw,turn)=="session":
            return
        mark_approval(h,db,route,turn,last=last)
    # The original attempt fixes its place in history. Never give a migrated
    # approval a new request or pretend that it had a verified plan signature.
    first,=db.execute("SELECT min(rowid) FROM attempts WHERE task=? AND parent=?",(task,parent)).fetchone()
    changed=db.execute("""INSERT INTO intentions VALUES(?,?,?,NULL,?,'approval')
        ON CONFLICT(task,parent) DO UPDATE SET phase='approval'
        WHERE intentions.request=excluded.request""",(task,parent,rid,(first or 1)-1))
    if not changed.rowcount:
        raise ValueError("审批与委托冲突，核原签收")


def resolved_observation(h,db,p,task,parent,rid,mark):
    """Recognize only provable legacy query placeholders. Never mutate the ledger.

    The former pin recorded the maximum attempt rowid but no worker. Require
    that exact boundary, one signed predecessor, an isolated native inquiry,
    no plan of its own and the original's independently confirmed final.
    """
    try:
        if not mark or rid!=default_id(h,p,task,parent):
            return False
        if any(db.execute(f"SELECT 1 FROM {table} WHERE task=? AND parent=?",(task,parent)).fetchone()
               for table in ("attempts","assignments","intent_checks","candidate_reviews")):
            return False
        if (db.execute("SELECT 1 FROM reports WHERE task=?",(rid,)).fetchone()
                or db.execute("SELECT 1 FROM notifications WHERE request=?",(rid,)).fetchone()):
            return False
        (old,worker,raw,turn),=db.execute("""SELECT a.parent,a.worker,a.route,a.turn
            FROM attempts t JOIN assignments a USING(task,parent,worker)
            WHERE t.rowid=? AND t.task=? AND t.kind='business' AND t.state='received'
              AND a.recorded=1 AND a.turn IS NOT NULL""",(mark,task)).fetchall()
        route=json.loads(raw)
        if (h["validate"](route)!=p or (task,old,worker)!=(route["taskId"],route["mainTurn"],route["source"])
                or h["request_id"](route)==rid or db.execute(
                    "SELECT 1 FROM attempts WHERE task=? AND rowid<?",(task,mark)).fetchone()):
            return False
        if db.execute("""SELECT 1 FROM assignments a LEFT JOIN attempts t USING(task,parent,worker)
                         WHERE a.task=? AND a.route!=? AND (t.rowid IS NULL OR t.rowid<=?)""",
                      (task,raw,mark)).fetchone():
            return False
        (mid,text),=turn_requests(h,p,parent)
        if not h["uuid"](mid) or not status_request(text):
            return False
        goal,parts=members(db,rid)
        if goal!=rid and (parts!=[(task,rid)] or goal!=digest(h,[p["main"],p["project_id"],parent,mid])
                or db.execute("SELECT origin,message,body_hash FROM intent_sources WHERE objective=?",
                              (goal,)).fetchone()!=(parent,mid,h["sha"](text))):
            return False
        original=h["request_id"](route)
        token=h["sha"]("final")
        ref=reference(h,db,original,"summary",token)
        (closing,proof),=db.execute("""SELECT owner,evidence FROM presentations WHERE ref=? AND state='reported'
            AND EXISTS (SELECT 1 FROM reports WHERE task=? AND event='summary' AND token=?)
            AND EXISTS (SELECT 1 FROM notifications WHERE request=? AND event='summary' AND token=?
                        AND state='reported' AND route=? AND turn=?)""",
            (ref,original,token,original,token,raw,turn)).fetchall()
        # This is historical evidence. A later unrelated turn on this worker
        # must not make the old placeholder block again.
        lifecycle=[ev["type"] for ev in h["host_events"](worker,turn.encode())
                   if ev.get("turn_id")==turn and ev.get("type") in ("task_started","task_complete","turn_aborted")]
        if not proof or lifecycle!=["task_started","task_complete"]:
            return False
        # Check order and reject any simultaneous dispatch on the suspect turn.
        order=[]
        for ev in h["host_events"](p["main"],(old.encode(),parent.encode(),closing.encode())):
            tid=ev.get("turn_id")
            if tid==parent and ev.get("item",{}).get("type")=="McpToolCall":
                if ev["item"].get("tool") in ("create_thread","send_message_to_thread","set_thread_speed"):
                    return False
            if tid==old and ev.get("type")=="task_complete":
                order.append("original")
            if tid==parent and ev.get("item",{}).get("id")==mid:
                order.append("query")
            if tid==closing and ev.get("type") in ("task_complete","turn_aborted"):
                if ev["type"]!="task_complete" or "〔"+ref+"〕" not in (ev.get("last_agent_message") or ""):
                    return False
                order.append("reported")
        return order==["original","query","reported"]
    except h["ERRORS"]:
        return False


def hold(h,db,p,task):
    rows=db.execute("""SELECT parent,request,mark,phase FROM intentions i WHERE i.task=?
        AND i.phase IN ('approval','in_flight') AND NOT EXISTS
        (SELECT 1 FROM reports WHERE task=i.request AND event='summary' AND token=?)""",
        (task,h["sha"]("final")))
    return any(phase=="approval" or not resolved_observation(h,db,p,task,parent,rid,mark)
               for parent,rid,mark,phase in rows)


def seal(h,db,p,d,ticket):
    """Bind the preflight to its ownership snapshot, not to a caller's classification."""
    task,parent=d["taskId"],d["mainTurn"]
    rid=owner(h,db,p,d)
    spec=d.get("objective")
    source=None
    if spec:
        src=dict(threadId=p["main"],turnId=spec["turnId"],userMessageId=spec["userMessageId"])
        text=h["BROWSER"]["original"](src,h["host_events"])
        source=h["canonical"]([src,h["sha"](text),sorted(spec["tasks"])])
    db.execute("INSERT INTO intent_checks VALUES(?,?,?,?,?,?,?)",
               (ticket,task,parent,rid,source,h["canonical"](d.get("continueFrom")),
                digest(h,prior_owners(db,task,parent))))


def may_claim(h,db,p,ticket,parent):
    """Called under BEGIN IMMEDIATE at the last speed/dispatch boundary."""
    proof=db.execute("""SELECT task,request,source,predecessor,ownership FROM intent_checks
                        WHERE ticket=? AND parent=?""",(ticket,parent)).fetchone()
    if not proof:
        return False
    task,rid,source,previous,ownership=proof
    owners=prior_owners(db,task,parent)
    if (hold(h,db,p,task) or ownership!=digest(h,owners)
            or is_query(h,p,dict(mainTurn=parent))
            or db.execute("""SELECT 1 FROM attempts WHERE task=? AND call_hash!=?
                AND state IN ('planned','sending') AND kind='business'""",(task,ticket)).fetchone()):
        return False
    text=None
    if source:
        src,expected,tasks=json.loads(source)
        text=h["BROWSER"]["original"](src,h["host_events"])
        if h["sha"](text)!=expected or status_request(text):
            return False
        goal=digest(h,[p["main"],p["project_id"],src["turnId"],src["userMessageId"]])
        manifest=dict(db.execute("SELECT task,request FROM objectives WHERE objective=?",(goal,)))
        if manifest and (sorted(manifest)!=tasks or manifest.get(task) not in (None,rid)):
            return False
        if db.execute("SELECT 1 FROM attempts WHERE call_hash=?",(ticket,)).fetchone():
            if manifest.get(task)!=rid:
                return False
    if owners:
        original=json.loads(previous)
        if original:
            if (owners[-1][2]!=previous or not owners[-1][3]
                    or db.execute("SELECT 1 FROM notifications WHERE request=? AND event IN ('summary','session')",(rid,)).fetchone()
                    or db.execute("SELECT 1 FROM reports WHERE task=? AND event='summary'",(rid,)).fetchone()):
                return False
            turn=owners[-1][3]
            ends=[ev["type"] for ev in h["host_events"](original["source"],turn.encode())
                  if ev.get("turn_id")==turn and ev["type"] in ("task_complete","turn_aborted")]
            if ends!=["task_complete"]:
                return False
        elif not text or not new_commission(h,db,p,task,parent,owners,src,text):
            return False
    return True


def guard(h,db,p,d):
    """Run before speed negotiation and again at the durable plan boundary."""
    task,parent=d["taskId"],d["mainTurn"]
    group=objective(h,p,d)
    origin=d.get("continueFrom")
    expected=owner(h,db,p,d)
    bound=db.execute("SELECT objective FROM objectives WHERE request=?",(expected,)).fetchone()
    if bound and (not group or bound[0]!=group[0]):
        raise ValueError("不得删除或改换原委托目标")
    required=db.execute("SELECT objective FROM objectives WHERE task=? AND request IS NULL",
                        (task,)).fetchall()
    if required and (not group or (group[0],) not in required):
        raise ValueError("已声明的必要分项须沿用原始目标")
    if group:
        goal,tasks=group
        prior=dict(db.execute("SELECT task,request FROM objectives WHERE objective=?",(goal,)))
        if origin and db.execute("SELECT objective FROM objectives WHERE request=?",
                                 (expected,)).fetchone()!=(goal,):
            raise ValueError("续派不得更换原始用户目标")
        if prior and (sorted(prior)!=tasks or prior[task] not in (None,expected)):
            raise ValueError("已有原目标，核原签收")
    if hold(h,db,p,task):
        raise ValueError("先查原单和宿主审批，不另派")
    rows=db.execute("""SELECT parent,worker,state FROM attempts WHERE task=? AND kind='business'
                     ORDER BY rowid DESC""",(task,)).fetchall()
    owners=prior_owners(db,task,parent)
    if any(state=="received" and old!=parent and not any(r[:2]==(old,worker) for r in owners)
           for old,worker,state in rows):
        raise ValueError("签收与责任线缺失或冲突，保留原单")
    if any(not row[3] or row[4] not in (None,"received") for row in owners):
        raise ValueError("原单在途或投递不明，先核签收")
    if origin:
        if (origin["taskId"]!=task or h["validate"](origin)!=p or origin["mainTurn"]==parent
                or not db.execute("SELECT 1 FROM assignments WHERE route=? AND turn IS NOT NULL",
                                  (h["canonical"](origin),)).fetchone()):
            raise ValueError("续派缺少原始签收")
        if rows and rows[0][0]!=origin["mainTurn"]:
            raise ValueError("该任务号已有后续轮，核原单")
        oldturn,=db.execute("SELECT turn FROM assignments WHERE route=?",(h["canonical"](origin),)).fetchone()
        rid=h["request_id"](origin)
        if (db.execute("SELECT 1 FROM reports WHERE task=? AND event='summary'",(rid,)).fetchone()
                or db.execute("SELECT 1 FROM notifications WHERE request=? AND event IN ('summary','session')",(rid,)).fetchone()):
            raise ValueError("原单已验收，核实交付，勿重发")
        ended=[ev["type"] for ev in h["host_events"](origin["source"],oldturn.encode())
               if ev.get("turn_id")==oldturn and ev["type"] in ("task_complete","turn_aborted")]
        if ended!=["task_complete"]:
            raise ValueError("未能确认原执行轮结束，不重派")
    if rows and rows[0][2]=="failed":
        verify_refusal(h,db,task,parent)
        old=db.execute("SELECT signature FROM intentions WHERE task=? AND parent=?",(task,parent)).fetchone()
        if (rows[0][0]!=parent or old!=(signature(h,d),) or len([a for a in rows if a[0]==parent])!=1
                or d.get("create") or d.get("revoked") is not False):
            raise ValueError("换线仅限本轮、同范围且确未投递的原单一次")
    if any(old==parent and state=="received" for old,_,state in rows):
        raise ValueError("本轮原单已有签收")
    if owners and not origin:
        if not group or d["objective"]["turnId"]!=parent:
            raise ValueError("同号已有签收，核原单或本轮独立新委托")
        mid=d["objective"]["userMessageId"]
        src=dict(threadId=p["main"],turnId=parent,userMessageId=mid)
        text=h["BROWSER"]["original"](src,h["host_events"])
        if not new_commission(h,db,p,task,parent,owners,src,text):
            raise ValueError("同号原单已有责任线，缺少独立新委托，仅核原单")


def pin(h,db,p,d,phase):
    if phase in ("approval","in_flight") and db.execute(
            "UPDATE intentions SET phase=? WHERE task=? AND parent=?",
            (phase,d["taskId"],d["mainTurn"])).rowcount:
        return
    if not db.execute("SELECT 1 FROM attempts WHERE task=? AND parent=?",
                      (d["taskId"],d["mainTurn"])).fetchone():
        bind(h,db,p,d,phase=phase)


def catalog(h,db,p,*,board=False):
    idx={}
    def add(task,parent):
        return idx.setdefault((task,parent),dict(taskId=task,mainTurn=parent,records=[],attempts=[]))
    if has(db,"intentions"):
        for seq,t,b,r,mark,phase in db.execute("SELECT rowid,task,parent,request,mark,phase FROM intentions ORDER BY rowid"):
            if phase=="in_flight" and not board and resolved_observation(h,db,p,t,b,r,mark):
                continue
            add(t,b).update(requestId=r,rank=(mark,1,seq),stage=phase)
    if has(db,"attempts"):
        for i,t,b,w,k,state,dst in db.execute("SELECT rowid,task,parent,worker,kind,state,target FROM attempts ORDER BY rowid"):
            row=add(t,b)
            row.setdefault("rank",(i,0,0))
            row["attempts"].append((k,state,w or dst))
    if has(db,"assignments"):
        for i,t,b,w,raw,turn,recorded,ph in db.execute(
                "SELECT rowid,task,parent,worker,route,turn,recorded,prompt_hash FROM assignments ORDER BY rowid"):
            route=json.loads(raw)
            if (t,b,w,p["main"],p["project_id"])!=tuple(route[k] for k in ("taskId","mainTurn","source","main","projectId")):
                raise ValueError("登记与派单范围冲突")
            row=add(t,b)
            row.setdefault("legacy",i)
            rid=h["request_id"](route)
            if row.setdefault("requestId",rid)!=rid:
                raise ValueError("原委托不唯一")
            row["records"].append((route,turn,recorded,ph))
    return idx


def track_changes(db):
    """Observation times of durable transitions only. Never backfill from read time."""
    db.execute("""CREATE TABLE IF NOT EXISTS session_clock(
        task TEXT,parent TEXT,at TEXT NOT NULL,PRIMARY KEY(task,parent))""")
    for table,fields in (("intentions",("phase",)),("attempts",("state","target")),
                         ("assignments",("turn","recorded")),("notifications",("state",))):
        changed=" OR ".join(f"OLD.{f} IS NOT NEW.{f}" for f in fields)
        origin=("a.task,a.parent FROM assignments a WHERE a.route=NEW.route AND a.turn=NEW.turn AND NEW.event!='status'"
                if table=="notifications" else "NEW.task,NEW.parent")
        for event in ("INSERT","UPDATE"):
            when="" if event=="INSERT" else " WHEN "+changed
            db.execute(f"""CREATE TEMP TRIGGER stamp_{table}_{event} AFTER {event} ON {table}{when}
                BEGIN
                  INSERT INTO session_clock(at,task,parent)
                  SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now'),{origin}
                  ON CONFLICT(task,parent) DO UPDATE SET at=excluded.at;
                END""")


def entry(h,task,worker):
    if not h["uuid"](worker) or not re.fullmatch(r"[\w.-]+",task):
        raise ValueError("执行入口未核实")
    link="codex://threads/"+worker
    return dict(threadId=worker,threadLink=link,entry=f"[{task}]({link})")


def board_row(h,row,workers,events,clock,designs):
    task,parent,rid=row["taskId"],row["mainTurn"],row["requestId"]
    stage=row.get("stage","unconfirmed")
    records=row["records"]
    item=dict(taskId=task,mainTurn=parent,requestId=rid,updatedAt=clock.get((task,parent)))
    w=designs.get((rid,parent))
    if w:
        item["work"]={k:w[k] for k in ("object","version","duty","lead") if k in w}
    if row["attempts"]:
        kind,state,dst=row["attempts"][-1]
        item.update(kind=kind,attemptState=state)
        records=[v for v in records if kind=="business" and v[0]["source"]==dst]
        stage={"failed":"not_delivered","planned":"planned","sending":"unconfirmed"}.get(state,"unconfirmed")
        if kind!="business" and state=="verified":
            stage="initialized" if kind=="create" else "awake"
            if dst in workers:
                item.update(entry(h,task,dst))
    if len(records)==1:
        route,turn,recorded,_=records[0]
        if turn and h["uuid"](turn) and route["source"] in workers:
            if route.get("objectiveId") and route["objectiveId"]!=row.get("objectiveId"):
                raise ValueError("本项签收与原目标不一致")
            item.update(entry(h,task,route["source"]),sourceTurn=turn,
                        evidence="receipt" if recorded else "native")
            stage="accepted"
            for event,state in events.get((h["canonical"](route),turn),[]):
                if event=="blocker":
                    stage="blocked"
                elif event=="session" and state=="local":
                    stage="delivered_here"
                elif event=="status":
                    item["statusNotice"]=state
                elif event=="summary":
                    stage="reported" if state=="reported" else "verified_pending"
        elif turn:
            stage="unconfirmed"
    elif len(records)>1:
        stage="ambiguous"
    if row.get("stage") in ("approval","in_flight") and stage not in ("reported","delivered_here"):
        stage=row["stage"]
    return dict(item,stage=stage)


def overview(h,d):
    """One read transaction. No probes, receipts or message bodies in the projection."""
    p=h["project_for"](d["projectId"])
    workers=h["STAFF"]["registered"](h,p)
    worker=d.get("threadId")
    if worker is not None and worker not in workers:
        raise ValueError("只查本项目已登记的执行会话")
    out=dict(projectId=p["project_id"],objectives=[],mayDispatch=False)
    with h["read_ledger"](p) as db:
        if db is None:
            return out
        db.execute("BEGIN")
        clock={(t,b):v for t,b,v in db.execute("SELECT task,parent,at FROM session_clock")} if has(db,"session_clock") else {}
        events={}
        if has(db,"notifications"):
            for raw,turn,event,state in db.execute("""SELECT route,turn,event,state FROM notifications
                    WHERE state!='superseded' ORDER BY rowid"""):
                events.setdefault((raw,turn),[]).append((event,state))
        designs={}
        if has(db,"work_checks") and has(db,"attempts"):
            for rid,b,raw in db.execute("""SELECT w.request,t.parent,w.design FROM attempts t JOIN work_checks w
                    ON w.ticket=t.call_hash ORDER BY t.rowid"""):
                designs[rid,b]=json.loads(raw)
        groups={}
        anchors={}
        if has(db,"objectives"):
            for g,t,rid in db.execute("SELECT objective,task,request FROM objectives ORDER BY rowid"):
                groups.setdefault(g,{})[t]=dict(taskId=t,requestId=rid,updatedAt=None,
                                                  stage="unassigned" if not rid else "unconfirmed")
                if rid:
                    anchors[rid]=g
        # A speed ticket is not a business dispatch. Include it without
        # reserving a task, forging an assignment or linking the candidate.
        rows=catalog(h,db,p,board=True)
        if all(has(db,t) for t in ("speed_checks","intent_checks","work_checks")):
            for name,parent,rid,g,raw,epoch,issued in db.execute("""SELECT i.task,i.parent,i.request,w.objective,w.design,
                    s.issued,strftime('%Y-%m-%dT%H:%M:%fZ',s.issued,'unixepoch')
                    FROM speed_checks s JOIN intent_checks i USING(ticket) JOIN work_checks w USING(ticket)
                    WHERE s.state IN ('setting','requested')"""):
                if (name,parent) in rows or not h["SPEED"]["fresh"]((epoch,)):
                    continue
                rows[name,parent]=dict(taskId=name,mainTurn=parent,requestId=rid,stage="speed_pending",
                                       records=[],attempts=[])
                designs[rid,parent]=json.loads(raw)
                clock[name,parent]=issued
                anchors.setdefault(rid,g)
        for row in sorted(rows.values(),key=lambda r:r.get("rank",(r.get("legacy",0),0,0))):
            task,parent=row["taskId"],row["mainTurn"]
            rid=row.setdefault("requestId",default_id(h,p,task,parent))
            g=row["objectiveId"]=anchors.get(rid,rid)
            parts=groups.setdefault(g,{})
            old=parts.get(task,{})
            if old.get("requestId") not in (None,rid):
                raise ValueError("原单归属冲突")
            item=board_row(h,row,workers,events,clock,designs)
            if "mainTurn" in old:
                chain=old.pop("previous",[])
                item["previous"]=chain+[old]
            parts[task]=item
        for g,parts in groups.items():
            if d.get("objectiveId") and d["objectiveId"]!=g:
                continue
            rows=[i for i in parts.values() if all(d.get(k) in (None,i.get(k)) for k in ("taskId","requestId"))]
            if worker is not None:
                rows=[i for i in rows if any(t.get("threadId")==worker for t in (i,*i.get("previous",[])))]
            if not rows:
                continue
            done=sum(i["stage"] in ("delivered_here","reported") for i in parts.values())
            if done==len(parts) and not any(d.get(k) for k in ("includeClosed","taskId","requestId","objectiveId","threadId")):
                continue
            out["objectives"].append(dict(objectiveId=g,tasks=rows,total=len(parts),delivered=done))
    if d.get("verifyTurn") is True:
        if not d.get("requestId"):
            raise ValueError("定向核实需指定原始 requestId")
        for group in out["objectives"]:
            for item in group["tasks"]:
                for t in (item,*item.get("previous",[])):
                    if t.get("sourceTurn") and (worker is None and t is item or worker==t["threadId"]):
                        t["execution"]=h["turn_progress"](t["threadId"],t["sourceTurn"])
    return out


def select(h,db,p,d):
    """Order by the start of the intent, never by the arrival of a result."""
    if db is None:
        return None
    idx=catalog(h,db,p)
    groups={}
    anchors=dict(db.execute("SELECT request,objective FROM objectives WHERE request IS NOT NULL")) if has(db,"objectives") else {}
    closed=set()
    if has(db,"reports"):
        closed={r for r, in db.execute("SELECT task FROM reports WHERE event='summary' AND token=?",(h["sha"]("final"),))}
    finished=set()
    if has(db,"notifications"):
        finished={r for r, in db.execute("""SELECT request FROM notifications n
            WHERE event='session' AND state='local' AND NOT EXISTS (
                SELECT 1 FROM notifications b WHERE b.request=n.request AND b.rowid>n.rowid
                AND b.event='blocker' AND b.state!='superseded')""")}
    for row in idx.values():
        rid=row.setdefault("requestId",default_id(h,p,row["taskId"],row["mainTurn"]))
        if any(d.get(k) is not None and d[k]!=row[k] for k in ("taskId","mainTurn","requestId")):
            continue
        if d.get("source") and not (any(r[0]["source"]==d["source"] for r in row["records"])
                                    or any(a[2]==d["source"] for a in row["attempts"])):
            continue
        if rid not in closed|finished or any(d.get(k) for k in ("taskId","mainTurn","source","requestId")):
            groups.setdefault(anchors.get(rid,rid),[]).append(row)
    if not groups:
        return None
    if len(groups)>1 and (d.get("taskId") or d.get("mainTurn") or
                          len({"rank" in i for g in groups.values() for i in g})>1):
        return dict(stage="ambiguous",reason="多个委托无法唯一定位，按原主控轮和任务号核对")
    def rank(r):
        return r.get("rank",(r.get("legacy",0),0,0))
    positions=dict(db.execute("SELECT objective,position FROM intent_order")) if has(db,"intent_order") else {}
    anchored=groups.keys() & positions.keys()
    if len(anchored)>1:
        latest=max(positions[g] for g in anchored)
        winners=[g for g in anchored if positions[g]==latest]
        if len(winners)!=1:
            return dict(stage="ambiguous",reason="原始委托顺序冲突，核对原始用户消息")
        # Compare legacy plans only with the latest verified intention.
        for key in anchored-{winners[0]}:
            del groups[key]
    rows=max(groups.values(),key=lambda g:min(map(rank,g)))
    row=max(rows,key=rank)
    task,parent,rid=row["taskId"],row["mainTurn"],row["requestId"]
    result=dict(taskId=task,mainTurn=parent,requestId=rid,reported=rid in closed,
                deliveredHere=rid in finished,stage=row.get("stage","unconfirmed"))
    if rid in anchors:
        goal,parts=members(db,rid)
        if goal!=rid:
            result.update(objectiveId=goal,requiredTasks=[name for name,_ in parts],
                          unassigned=[name for name,child in parts if not child])
    if has(db,"notifications"):
        result["events"]=[dict(event=e,state=s) for e,s in db.execute(
            "SELECT event,state FROM notifications WHERE request=? ORDER BY rowid DESC LIMIT 8",(rid,))]
    rec=row["records"]
    if row.get("stage") in ("approval","in_flight"):
        result["hold"]=row["stage"]
    if row["attempts"]:
        kind,state,target=row["attempts"][-1]
        result.update(kind=kind,attemptState=state)
        if target:
            result["threadId"]=target
        if kind!="business" or state=="failed":
            rec=[]
        else:
            rec=[r for r in rec if r[0]["source"]==target]
        if state=="failed":
            result["stage"]="not_delivered"
        elif state=="verified" and kind!="business":
            result["stage"]="initialized" if kind=="create" else "awake"
        elif state in ("planned","sending","superseded","received"):
            result["stage"]="unconfirmed"
    if len(rec)>1 or (rec and d.get("source") and rec[0][0]["source"]!=d["source"]):
        return dict(stage="ambiguous",reason="执行路径不唯一，保留原单")
    if rec:
        result["_assignment"]=rec[0]
    return result


def lookup(h,d):
    p=h["project_for"](d["projectId"])
    out=dict(found=False,maxReads=2,nextRead=None,action="inspect",mayDispatch=False)
    link=None
    with h["read_ledger"](p) as db:
        if db is not None:
            db.execute("BEGIN")
        row=select(h,db,p,d)
        if row:
            record=row.pop("_assignment",None)
            out.update(row)
            if not record:
                if row.get("stage")=="not_delivered":
                    out["nextCheck"]="verify_original_call"
                return out
            route,turn,recorded,ph=record
            h["validate"](route)
            if not turn:
                turn=h["worker_turn"](route,ph)
            if turn:
                link=route,turn,"receipt" if recorded else "native"
            else:
                out.update(threadId=route["source"],reason="尚无可核执行轮，保留原单，不推断已发送或未启动")
        if not link and d.get("taskId"):
            try:
                proof=h["recover"](p,d["taskId"],out.get("mainTurn",d.get("mainTurn")),d.get("source"))
            except (OSError,ValueError):
                proof=None
            if (proof and (not row or proof[0]==route)
                    and (not d.get("requestId") or d["requestId"]==h["request_id"](proof[0]))):
                link=(*proof[:2],"native_history")
        if not link:
            return out
        route,turn,evidence=link
        h["validate"](route)
        shared=has(db,"assignments") and db.execute("""SELECT 1 FROM assignments WHERE worker=? AND turn=?
                   AND route!=? LIMIT 1""",(route["source"],turn,h["canonical"](route))).fetchone()
        blocked=(route.get("resultMode")=="session" and has(db,"notifications")
                 and session_event(db,h["canonical"](route),turn)=="blocker")
    out.update(found=True,taskId=route["taskId"],mainTurn=route["mainTurn"],threadId=route["source"],
               requestId=h["request_id"](route),route=route,sourceTurn=turn,recorded=evidence=="receipt",
               stage="reported" if out.get("reported") else "accepted",evidence=evidence,
               locateOnly=route["channel"]=="record" or evidence=="native_history")
    out.update(entry(h,route["taskId"],route["source"]))
    if blocked:
        out.update(stage="blocked",deliveredHere=False)
    elif out.get("deliveredHere"):
        out.update(stage="delivered_here")
    if d.get("returnEvidence") is True and not out["locateOnly"]:
        out["returnEvidence"]=h["return_evidence"](p,route,turn)
    if not out.get("reported") and any(e["event"]=="summary" for e in out.get("events",())):
        out["stage"]="verified_part" if len(out.get("requiredTasks",()))>1 else "verified_pending"
    if out.get("hold") and not out.get("reported") and not out.get("deliveredHere"):
        out["stage"]=out["hold"]
    if d.get("gap") is True:
        try:
            excerpt=h["final_excerpt"](route,turn,require_heading=bool(shared))
        except h["ERRORS"]:
            excerpt=None
        if excerpt:
            out.update(finalExcerpt=excerpt,executionFinal=True)
        else:
            reads,cursor=d.get("reads",0),d.get("itemCursor")
            if reads==0 or (reads==1 and cursor):
                out["nextRead"]=dict(threadId=route["source"],turnLimit=1,itemLimit=12,
                                     **({"itemCursor":cursor} if reads else {}))
    return out


def members(db,request):
    if has(db,"objectives"):
        goal=db.execute("SELECT objective FROM objectives WHERE request=?",(request,)).fetchone()
        if goal:
            return goal[0],list(db.execute(
                "SELECT task,request FROM objectives WHERE objective=? ORDER BY task",goal))
    return request,[(None,request)]


def reference(h,db,rid,event,token):
    scope=members(db,rid)[0] if event=="summary" else rid
    return digest(h,["visible",scope,event,token])[:16]


def complete_set(h,db,request):
    """Every required part must have a fresh, signed, verified summary event."""
    result=[]
    for task,rid in members(db,request)[1]:
        if rid is None:
            return []
        match=db.execute("""SELECT n.route,n.turn,n.receipt_key FROM notifications n JOIN assignments a
            ON a.route=n.route AND a.turn=n.turn WHERE n.request=? AND n.event='summary'
            AND n.state NOT IN ('superseded','reported')""",(rid,)).fetchall()
        if len(match)!=1:
            return []
        raw,turn,key=match[0]
        route=json.loads(raw)
        if h["request_id"](route)!=rid or (task and route["taskId"]!=task):
            return []
        if has(db,"intentions"):
            current=db.execute("""SELECT parent FROM intentions WHERE request=?
                                ORDER BY rowid DESC LIMIT 1""",(rid,)).fetchone()
            if current and current[0]!=route["mainTurn"]:
                return []
        result.append((rid,route,turn,key))
    return result


def visible(h,p,turn,ref,quote):
    # Only a completed, nonempty controller final. Never accept a header,
    # an assistant status update, a user's message or a worker's assertion.
    if not h["uuid"](turn) or not isinstance(quote,str) or len(quote.strip())<4:
        return False
    marker="〔"+ref+"〕"
    finals=[ev for ev in h["host_events"](p["main"],turn.encode())
            if ev.get("turn_id")==turn and ev.get("type") in ("task_complete","turn_aborted")]
    if len(finals)!=1 or finals[0]["type"]!="task_complete":
        return False
    answer=finals[0].get("last_agent_message")
    return (isinstance(answer,str) and marker in answer and quote in answer
            and quote.strip() not in marker and marker not in quote)


def present(h,db,p,items,closing):
    """Only --close can claim user output. Re-entry keeps coordination evidence."""
    enabled={item["key"] for item in items}
    done=set()
    for item in sorted(items,key=lambda i:i["event"]!="blocker"):
        event=item["event"]
        rid=h["request_id"](item["route"])
        token,=db.execute("SELECT token FROM notifications WHERE receipt_key=?",(item["key"],)).fetchone()
        ref=reference(h,db,rid,event,token)
        item.update(audience="internal",notify=False,visibleRef=ref)
        if event in ("dependency","decision"):
            item["next"]="coordinate"
            continue
        if event=="summary":
            ready=complete_set(h,db,rid)
            if not ready or any(r[3] not in enabled for r in ready):
                item["next"]="check_remaining"
                continue
            item["parts"]=[r[3] for r in ready]
            if ref in done:
                continue
            done.add(ref)
        item["next"]="verify_before_close"
        prior=(db.execute("SELECT owner,state FROM presentations WHERE ref=?",(ref,)).fetchone()
               if has(db,"presentations") else None)
        if prior:
            item.update(next="check_visible_answer",claimedTurn=prior[0])
            if (event=="status" and closing and prior[0]!=closing and prior[1]=="claimed"
                    and visible(h,p,prior[0],ref,item["brief"])):
                # A transport ack is not a visible reply. Confirm only on a later real close.
                proof=dict(route=item["route"],sourceTurn=item["sourceTurn"],event=event,
                           visibleTurn=prior[0],quote=item["brief"],key=item["key"])
                if confirm(h,db,p,proof,token)["reported"]:
                    item["state"]="reported"
                continue
            if not closing or prior[0]==closing or prior[1]=="reported":
                continue
            history=[e for e in h["host_events"](p["main"],prior[0].encode())
                     if e.get("turn_id")==prior[0] and e.get("type") in ("turn_aborted","task_complete")]
            if len(history)!=1 or ("〔"+ref+"〕") in (history[0].get("last_agent_message") or ""):
                continue
        if closing:
            db.execute("INSERT OR REPLACE INTO presentations VALUES(?,?,'claimed',NULL)",(ref,closing))
            item.update(audience="user",notify=True,next="verify_and_report",claimedTurn=closing)
    return items


def confirm(h,db,p,d,token):
    event=d["event"]
    if event=="summary" and d["route"].get("resultMode")=="session":
        return dict(reported=False,reason="session_only")
    rid=h["request_id"](d["route"])
    ref=reference(h,db,rid,event,token)
    turn=d.get("visibleTurn")
    if event=="status":
        row=db.execute("""SELECT brief FROM notifications WHERE request=? AND event='status'
            AND token=? AND receipt_key=? AND route=? AND turn=? AND state!='superseded'""",
            (rid,token,d.get("key"),h["canonical"](d["route"]),d["sourceTurn"])).fetchone()
        if (not row or row[0]!=d.get("quote") or not db.execute(
                "SELECT 1 FROM presentations WHERE ref=? AND owner=?", (ref,turn)).fetchone()):
            return dict(reported=False,reason="missing_status_claim")
    if event not in ("summary","blocker","status") or not visible(h,p,turn,ref,d.get("quote")):
        return dict(reported=False,visibleRef=ref,reason="missing_visible_answer")
    if db.execute("SELECT 1 FROM presentations WHERE ref=? AND state='reported'",(ref,)).fetchone():
        return dict(reported=True,duplicate=True)
    scopes=[rid]
    if event=="summary":
        if token!=h["sha"]("final"):
            return dict(reported=False)
        if has(db,"objectives") and db.execute("SELECT 1 FROM objectives WHERE request=?",(rid,)).fetchone():
            ready=complete_set(h,db,rid)
            if not ready:
                return dict(reported=False,reason="incomplete_objective")
            scopes=[r[0] for r in ready]
        if has(db,"intentions") and db.execute(
                "SELECT parent FROM intentions WHERE request=? ORDER BY rowid DESC LIMIT 1",
                (rid,)).fetchone() not in (None,(d["route"]["mainTurn"],)):
            return dict(reported=False,reason="stale_result")
    for scope in scopes:
        db.execute("INSERT OR IGNORE INTO reports VALUES(?,?,?)",(scope,event,token))
        db.execute("""UPDATE notifications SET state='reported',brief=''
                      WHERE request=? AND event=? AND token=?""",(scope,event,token))
    db.execute("INSERT OR REPLACE INTO presentations VALUES(?,?,'reported',?)",
               (ref,turn,h["sha"](d["quote"])))
    return dict(reported=True,visibleRef=ref)
