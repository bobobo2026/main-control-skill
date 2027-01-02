"""Atomic notification state. Transport remains an explicit, separately authorized host call."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import sys

HERE = Path(__file__).resolve().parent
HANDOFF = runpy.run_path(str(HERE / "handoff.py"))
GRANT = runpy.run_path(str(HERE / "grant.py"))


def digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def standing_source(route):
    """A new line with unknown capabilities requires the original user's actual grant."""
    info = GRANT["status"](route["projectId"])
    src = info.get("source", {})
    if ("return" not in info["operations"] or src.get("userMessageId") != route["userMessageId"]
            or not HANDOFF["uuid"](src.get("threadId"))):
        return False
    for record in HANDOFF["host_events"](src["threadId"], src["userMessageId"].encode()):
        item = record.get("item", {})
        if (record.get("type") == "item_completed" and record.get("thread_id") == src["threadId"]
                and record.get("turn_id") == src["turnId"] and item.get("type") == "UserMessage"
                and item.get("id") == src["userMessageId"]):
            text = "".join(c["text"] for c in item["content"] if c.get("type") == "text")
            return bool(text.strip()) and text.strip() == src["text"].strip()
    return False


def permitted(route):
    if route["channel"] not in ("conditional","explicit"):
        return False
    standing = route.get("authorizationKind") == "standing"
    if not GRANT["permitted"](route["projectId"],"return",route["userMessageId"],standing):
        return False
    return route["channel"] == "explicit" or (standing and standing_source(route))


def event_token(data, route):
    if data["event"]=="status":
        # Bound to the signed assignment and, after a correction, its resolution.
        return digest(["status",data["sourceTurn"],data.get("resolvedKey")])
    if data["event"] == "summary":
        if (data.get("goalMet") is not True or data.get("allVerified") is not True
                or data.get("needsUser") is not False or data.get("owner") != route["source"]):
            return None
        if "model" in route or "thinking" in route:
            check = HANDOFF["verify_turn"](route, data["sourceTurn"])
            if check["status"] != "matched" or not check["accessMatched"]:
                return None
        return "final"
    event_id = data.get("eventId")
    if not isinstance(event_id,str) or not event_id.strip():
        return None
    if data.get("needsUser") and (data["event"] != "blocker" or data.get("actionVerified") is not True):
        return None
    return event_id


def valid_source(data, route):
    required = ("matched","explicitPermission","hostAllowed","canSend","soleChannel")
    if any(data.get(k) is not True for k in required):
        return False
    if any(data.get(k) is not False for k in ("revoked","alreadyReported","noNotify")):
        return False
    if (data.get("sourceKind") != "dispatch"
            or data.get("authorizationKind") not in ("standing","userMessage")
            or route.get("authorizationKind","userMessage") != data["authorizationKind"]
            or (data["authorizationKind"] == "standing" and data.get("sourceVerified") is not True)
            or data.get("event") not in ("decision","dependency","blocker","summary","status")
            or data.get("trigger") != data["event"] or data.get("denied") is True
            or not HANDOFF["uuid"](data.get("sourceTurn"))
            or data.get("assignedTurn",data["sourceTurn"]) != data["sourceTurn"]):
        return False
    return all(route[k] == data.get(k) for k in
               ("projectId","main","mainTurn","taskId","source","userMessageId"))


def previous_reservation(route, turn, event, token):
    # 4.9 markers contain the exact dispatch fingerprint even though their filenames
    # were scoped only by task number. Ignore collisions from other commissions.
    scope = [route["projectId"],route["main"],route["taskId"]]
    for kind, item in ((event,token),("summary","final")):
        path = Path.home()/".codex/dayan-receipts"/digest(scope+[kind,item])
        if path.is_file() and not path.is_symlink():
            old = digest(scope+[route["mainTurn"],route["source"],turn,kind,item])
            if path.read_text() == old:
                return True
    return False


def turn_state(thread, expected, original=None):
    """No timer. Match the current native turn and, for a release, the original final."""
    if not HANDOFF["uuid"](expected):
        return None
    latest = state = None
    original_done = original is None
    for event in HANDOFF["host_events"](thread, b'turn_id'):
        kind, turn = event.get("type"), event.get("turn_id")
        if kind == "task_started":
            latest, state = turn, "active"
            if turn == original:
                original_done = False
        elif kind in ("task_complete", "turn_aborted") and turn == latest:
            final = kind == "task_complete" and bool((event.get("last_agent_message") or "").strip())
            state = "completed" if final else "incomplete"
            if turn == original:
                original_done = final
    return state if latest == expected and original_done else None


def release_at_delivery(db, data, route, turn, key, token, brief, evidence):
    """Only the original live worker may promote an unclaimed local deposit once."""
    if (data.get("key") != key or data.get("deliveryReady") is not True or not brief
            or data.get("mainStatus") != "idle" or data.get("transportUnavailable") is True
            or data.get("turnStatus") != "completed" or data.get("finalAnswer") is not True
            or turn_state(route["source"], turn) != "active"
            or turn_state(route["main"], data["latestMainTurn"], route["mainTurn"]) != "completed"):
        return None
    if not permitted(route):
        return None
    changed = db.execute("""UPDATE notifications SET state='reserved'
        WHERE receipt_key=? AND request=? AND event=? AND token=? AND route=? AND turn=?
          AND state='pending' AND target_turn IS NULL AND brief=?""",
        (key,HANDOFF["request_id"](route),data["event"],HANDOFF["sha"](token),
         HANDOFF["canonical"](route),turn,brief))
    if changed.rowcount != 1:
        return None
    return dict(reserved=True,pending=False,state="reserved",main=route["main"],
                key=key,evidence=evidence,brief=brief)


def finish(data):
    """Commit one task fact. An authorized status may be claimed in the same transaction."""
    r,turn=data["route"],data["sourceTurn"]
    refusal=dict(finished=False,reserved=False)
    if (r.get("resultMode")!="session" or not r.get("objectiveId") or not r.get("handoff")
            or r.get("access",{}).get("ledgerDenied") or data.get("action")!="finish"
            or r.get("timing") or data.get("revoked") is not False or data.get("denied")
            or data.get("owner")!=r["source"] or data.get("needsUser") is not False
            or data.get("goalMet") is not True or data.get("allVerified") is not True):
        return refusal
    p=HANDOFF["validate"](r,worker=True)
    if turn_state(r["source"],turn)!="active":
        return refusal
    check=HANDOFF["verify_turn"](r,turn)
    access=check["permissions"]["sandbox"]
    if (check["status"]!="matched" or not check["accessMatched"] or access in ("unknown","read-only")
            or (access!="danger-full-access" and not r["access"].get("ledgerVerified"))
            or (r["channel"]!="record" and not permitted(r))):
        return refusal
    if data.get("event")=="status":
        return reserve(data, completing=True)
    if data.get("event") is not None:
        return refusal
    evidence=HANDOFF["proof"](r,turn)
    with HANDOFF["ledger"](p) as db:
        return record_completion(db,data,evidence)


def record_completion(db,data,evidence):
    r,turn=data["route"],data["sourceTurn"]
    refusal=dict(finished=False,reserved=False)
    rid=HANDOFF["request_id"](r)
    raw=HANDOFF["canonical"](r)
    current=db.execute("SELECT parent,phase FROM intentions WHERE request=? ORDER BY rowid DESC LIMIT 1",
                       (rid,)).fetchone()
    if (not current or current[0]!=r["mainTurn"] or current[1]=="in_flight"
            or not db.execute("SELECT 1 FROM objectives WHERE objective=? AND request=? AND task=?",
                              (r["objectiveId"],rid,r["taskId"])).fetchone()
            or db.execute("SELECT 1 FROM notifications WHERE request=? AND event='summary'",(rid,)).fetchone()
            or (r["channel"]!="record" and not permitted(r))):
        return refusal
    # An outstanding fault or approval is not erased by a late normal completion.
    blockers=db.execute("""SELECT n.receipt_key,n.state,n.route,n.turn,r.token FROM notifications n
        LEFT JOIN reports r ON r.task=n.request AND r.event=n.event AND r.token=n.token
        WHERE n.request=? AND n.event='blocker' AND n.state!='superseded' ORDER BY n.rowid DESC""",
        (rid,)).fetchall()
    issue=blockers[0][:2] if blockers else None  # Retain the original session deduplication key.
    if (any(b[1]!="reported" or not b[4] for b in blockers)
            or (blockers and blockers[0][:4]!=(data.get("resolvedKey"),"reported",raw,turn))
            or (not issue and data.get("resolvedKey"))):
        return dict(refusal,reason="unresolved_blocker")
    if current[1]=="approval" and (not issue or not HANDOFF["FLOW"]["approval_resumed"](
            HANDOFF,db,r,turn,issue[0]) or turn_state(r["source"],turn)!="active"):
        return dict(refusal,reason="approval_unverified")
    HANDOFF["bind_evidence"](db,r,turn,evidence)
    key=digest([rid,turn,"session",issue])
    added=db.execute("""INSERT OR IGNORE INTO notifications
        (request,event,token,route,turn,state,brief,receipt_key,correction)
        VALUES(?,'session',?,?,?,'local','',?,0)""",(rid,key,raw,turn,key))
    if current[1]=="approval" and added.rowcount:
        db.execute("""UPDATE intentions SET phase='delivered_here' WHERE task=? AND parent=?
                   AND request=? AND phase='approval'""",(r["taskId"],r["mainTurn"],rid))
    return dict(finished=True,reserved=False,reported=False,duplicate=not added.rowcount)


def reserve(data, *, completing=False):
    route = data["route"]
    status=data.get("event")=="status"
    if status and (route.get("resultMode")!="session" or route["channel"]=="record"
                   or not completing and data.get("action")!="deliver"):
        return dict(reserved=False,reason="requires_finish")
    if route.get("resultMode")=="session" and data.get("event")=="summary":
        return dict(reserved=False, reason="session_only")
    if not valid_source(data, route):
        return None
    project = HANDOFF["validate"](route, worker=True)
    if not permitted(route):
        return None
    observed = HANDOFF["ACCESS"]["observe"](HANDOFF["session_file"],route["source"],data["sourceTurn"])
    if observed["sandbox"] == "read-only" or (route.get("access")
            and observed["sandbox"] != "danger-full-access" and not route["access"].get("ledgerVerified")):
        return dict(reserved=False, reason="receipt_read_only", notice="不可写回执账本，留本线，不提权或重发。")
    # Busy or unreachable is a local-only deposit. Never infer permission to deliver.
    busy = data.get("mainStatus") in ("active","busy","unavailable") or data.get("transportUnavailable") is True
    if not busy and (data.get("mainStatus") != "idle" or data.get("turnStatus") != "completed"
                     or data.get("finalAnswer") is not True):
        return None
    if data.get("turnStatus") in ("failed","cancelled","interrupted"):
        return None
    if not busy and not data.get("latestMainTurn"):
        return None
    if status and not busy:
        # The parent can have resumed while the worker was finishing.
        busy = turn_state(route["main"],data["latestMainTurn"],route["mainTurn"])!="completed"
    if data.get("latestMainTurn") not in (None,route["mainTurn"]) and (
            data.get("continuityVerified") is not True or data.get("stillAssigned") is not True
            or (not busy and data.get("latestCompleted") is not True)):
        return None
    event, turn = data["event"], data["sourceTurn"]
    token = event_token(data, route)
    if token is None:
        return None
    correction = event == "blocker" and data.get("correctionVerified") is True and bool(data.get("evidence"))
    # A controller status is generated from a verified link. No worker-provided text.
    brief = (HANDOFF["FLOW"]["entry"](HANDOFF,route["taskId"],route["source"])["entry"]+" 已交付"
             if status else data.get("brief",""))
    if not isinstance(brief,str):
        return None
    brief = " ".join(brief.split())
    if HANDOFF["TRIGGERS"]["takeover_prompt"](brief):
        return dict(reserved=False, reason="internal_dispatch",
                    notice="仅报告实际断点与核验依据，保留原单，不向用户请求主控接手。")
    if status and len(brief)>320:
        return dict(reserved=False,reason="invalid_entry")
    brief = brief[:320]
    if busy and not brief:
        return dict(reserved=False, reason="missing_brief")
    if re.search(r"(?i)bearer\s+|(?:token|password|api[_-]?key|密码)\s*[:=]",brief):
        return dict(reserved=False, reason="redact_brief")
    scope = HANDOFF["request_id"](route)
    key = digest([scope,route["mainTurn"],route["source"],turn,event,token])
    evidence = HANDOFF["proof"](route,turn,event,token,correction)
    if not route.get("requestId") and previous_reservation(route,turn,event,token):
        return None
    state = "pending" if busy else "reserved"
    with HANDOFF["ledger"](project) as db:
        if not permitted(route) or HANDOFF["reported"](db,scope,event,token,correction):
            return None
        if event=="summary":
            latest=db.execute("SELECT parent FROM intentions WHERE request=? ORDER BY rowid DESC LIMIT 1",
                              (scope,)).fetchone()
            if latest and latest[0]!=route["mainTurn"]:
                return dict(reserved=False,reason="obsolete_assignment")
            if not brief and db.execute("SELECT 1 FROM objectives WHERE request=?",(scope,)).fetchone():
                return dict(reserved=False,reason="missing_brief")
        spec = route.get("timing")
        triggers = HANDOFF["TRIGGERS"]
        if (event == "summary" and ((spec and spec["mode"] == "setup") or triggers["promises_time"](brief))
                and (not spec or not triggers["status"](db,scope,spec)["confirmed"])):
            return dict(reserved=False, reason="schedule_unconfirmed")
        if status and completing:
            saved=record_completion(db,data,evidence)
            if not saved.get("finished") or saved.get("duplicate"):
                return saved
        if data.get("action") == "deliver":
            return release_at_delivery(db, data, route, turn, key, token, brief, evidence)
        if not correction and (event!="blocker" or not brief) and db.execute(
                "SELECT 1 FROM notifications WHERE request=? AND event='summary'",(scope,)).fetchone():
            return None
        HANDOFF["bind_evidence"](db, route, turn, evidence)
        inserted = db.execute("""INSERT OR IGNORE INTO notifications
            (request,event,token,route,turn,state,brief,receipt_key,correction)
            VALUES(?,?,?,?,?,?,?,?,?)""", (scope,event,HANDOFF["sha"](token),HANDOFF["canonical"](route),
                                          turn,state,brief,key,int(correction)))
        if not inserted.rowcount:
            if status:
                raise ValueError("status collision")
            return None
        if event=="blocker":
            if data.get("needsUser") is True and data.get("actionVerified") is True:
                HANDOFF["FLOW"]["mark_approval"](HANDOFF,db,route,turn,key)
            # Never present an earlier success after a correction or a new block.
            db.execute("""UPDATE notifications SET state='superseded' WHERE request=?
                          AND event='status' AND state NOT IN ('reported','superseded')""",(scope,))
        # An earlier coordination request may still own a dependency.
        # A user-facing summary never consumes an independent event.
    result=dict(reserved=not busy, pending=busy, state=state, main=route["main"],key=key,evidence=evidence)
    if status:
        result.update(finished=True,reported=False,brief=brief)
    return result


def submitted(data):
    """A transport acknowledgement is never a user-visible report."""
    route = data["route"]
    project = HANDOFF["validate"](route, worker=True)
    receipt = data.get("receipt") or {}
    success = (data.get("isError") is False and not receipt.get("error")
               and receipt.get("threadId") == route["main"] and HANDOFF["uuid"](receipt.get("turnId")))
    state = "submitted" if success else "uncertain"
    with HANDOFF["ledger"](project) as db:
        # The controller may coordinate before the worker records the transport ACK.
        # Keep coordination terminal, but allow that one ACK to bind its target.
        change = db.execute("""UPDATE notifications SET
            state=CASE WHEN state='coordinated' THEN state ELSE ? END, target_turn=?
            WHERE receipt_key=? AND route=? AND turn=? AND (state='reserved' OR
              (state='coordinated' AND target_turn IS NULL AND ?=1))""",
            (state,receipt["turnId"] if success else None,data["key"],HANDOFF["canonical"](route),data["sourceTurn"],int(success)))
        if not change.rowcount:
            return None
    return dict(reserved=False,submitted=success,state=state)


def compact(items):
    """Keep routes, keys and delivery evidence out of the daily status display."""
    ordinary=[]
    changes=[]
    for item in items:
        if item["event"]!="status":
            ordinary.append(item)
        elif item["notify"]:
            changes.append(item["brief"]+"〔"+item["visibleRef"]+"〕")
        elif item["state"]!="reported":
            ordinary.append(dict(event="status",notify=False,brief=item["brief"],next=item["next"]))
    if changes:
        ordinary.append(dict(event="status",notify=True,brief=" · ".join(changes)))
    return ordinary


def inbox(project, closing_turn=None):
    """Normal reads stay passive. A real closing turn claims pending work before its reply."""
    if not project.get("project_id") or os.getenv("CODEX_THREAD_ID") != project["main"]:
        return []
    path = HANDOFF["ledger_path"](project)
    if not path:
        return []
    closing = closing_turn is not None
    if closing and turn_state(project["main"], closing_turn) != "active":
        raise ValueError("not current active controller turn")
    db = sqlite3.connect(path.as_uri()+("?mode=rw" if closing else "?mode=ro"),uri=True,timeout=0.5)
    result = []
    try:
        if closing:
            db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='notifications'").fetchone():
            return []
        rows = db.execute("""SELECT n.route,n.turn,n.event,n.state,n.brief,n.receipt_key,n.target_turn
            FROM notifications n JOIN assignments a ON n.route=a.route AND n.turn=a.turn
            WHERE n.state IN ('pending','presenting','uncertain','reserved','submitted')
            ORDER BY CASE WHEN n.state='pending' THEN 0 ELSE 1 END,n.rowid""")
        for raw, turn, event, state, brief, key, target in rows.fetchall():
            route = json.loads(raw)
            try:
                HANDOFF["validate"](route)
                if not permitted(route):
                    continue
            except HANDOFF["ERRORS"]:
                continue
            if event=="status":
                expected=HANDOFF["FLOW"]["entry"](HANDOFF,route["taskId"],route["source"])["entry"]+" 已交付"
                if (brief!=expected or route.get("resultMode")!="session" or not db.execute("""
                       SELECT 1 FROM notifications WHERE route=? AND turn=? AND event='session' AND state='local'
                       """,(raw,turn)).fetchone()):
                    continue
            if closing and state == "pending":
                changed = db.execute("""UPDATE notifications SET state='presenting',target_turn=?
                    WHERE receipt_key=? AND route=? AND turn=? AND state='pending'""",
                    (closing_turn,key,raw,turn))
                if changed.rowcount != 1:
                    raise ValueError("receipt conflict")
                state, target = "presenting", closing_turn
            result.append(dict(route=route,sourceTurn=turn,event=event,key=key,state=state,
                               brief=brief,targetTurn=target))
        if closing:
            HANDOFF["FLOW"]["schema"](db)
        HANDOFF["FLOW"]["present"](HANDOFF,db,project,result,closing_turn)
        if closing:
            db.commit()
    finally:
        db.close()
    return result


if __name__ == "__main__":
    try:
        data = json.load(sys.stdin)
        action = data.get("action","reserve")
        if action not in ("reserve","deliver","submitted","finish"):
            raise ValueError("unknown receipt operation")
        result = {"finish":finish,"submitted":submitted}.get(action,reserve)(data)
    except (OSError,sqlite3.Error):
        result = dict(reserved=False,reason="storage_error")
    except HANDOFF["ERRORS"]:
        result = None
    print(json.dumps(result or dict(reserved=False)))
