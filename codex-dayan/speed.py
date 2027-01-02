"""Local delegation preference and native, per-turn speed evidence. Never sends a message."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import tempfile
import time
from uuid import uuid4

HOME = Path.home() / ".codex"
FILE = HOME / "dayan-dispatch-speed.json"
SCOPE = "local-codex-delegation"
STOP = "无法确认 Standard，未派发。换已核实的合规目标，不能降档或沿用加速。"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def intent(text):
    # Deliberately narrow. Never treat a question, example or permission to dispatch as consent.
    text = re.sub(r"[\s。！!，,]+", "", text).lower()
    subject = r"(?:以后|所有项目|全部项目|所有|全部|的)*(?:委派|派发|派出|派出去|委派出去|分派)(?:的)?(?:任务|会话)(?:都|全部|一律|统一)?"
    if re.fullmatch(r"(?:我发现)?" + subject + r"是(?:ultra)?fast模式(?:不要这样|不要用加速)", text):
        return "standard"
    if re.fullmatch(subject + r"(?:使用|用|改用|切换到|改为|设为)(?:standard|标准)(?:模式|速度|档)?", text):
        return "standard"
    if re.fullmatch(subject + r"(?:恢复默认(?:速度)?|取消标准速度偏好|撤销标准速度偏好)", text):
        return "inherit"
    raise ValueError("需本人明确指定派单标准速度或恢复默认")


def read_policy(h):
    if not os.path.lexists(FILE):
        return None
    if (HOME.is_symlink() or Path(os.environ.get("CODEX_HOME", HOME)).resolve() != HOME.resolve()
            or not h["BROWSER"]["owned"](FILE) or FILE.stat().st_mode & 0o077):
        raise ValueError("unsafe speed policy")
    doc = json.loads(FILE.read_text())
    ref = doc["source"]
    if (doc["version"] != 1 or doc["scope"] != SCOPE or doc["uid"] != os.getuid()
            or doc["host"] != platform.node() or doc["home"] != str(HOME)
            or ref["type"] != "userMessage"):
        raise ValueError("wrong speed policy scope")
    text = h["BROWSER"]["original"](ref, h["host_events"])
    if digest(text) != ref["requestHash"] or intent(text) != doc["mode"]:
        raise ValueError("invalid speed source")
    return doc


def preference(h):
    try:
        doc = read_policy(h)
        return doc["mode"] if doc else "inherit"
    except (KeyError, TypeError, AttributeError, ValueError, OSError):
        return "unverified"


def change(h, project, data):
    """Only an original, current user request on this project's controller may change the preference."""
    if (data.get("verified") is not True or data.get("kind") != "userMessage"
            or data["projectId"] != project["project_id"] or HOME.is_symlink()
            or Path(os.environ.get("CODEX_HOME", HOME)).resolve() != HOME.resolve()):
        raise ValueError("speed source unverified")
    ref = dict(type="userMessage", threadId=project["main"], turnId=data["turnId"],
               userMessageId=data["userMessageId"])
    text = h["BROWSER"]["original"](ref, h["host_events"])
    mode = intent(text)
    ref["requestHash"] = digest(text)
    if mode != data["mode"]:
        raise ValueError("speed intent mismatch")
    doc = dict(version=1, scope=SCOPE, uid=os.getuid(), host=platform.node(), home=str(HOME),
               mode=mode, source=ref)
    with os.fdopen(os.open(FILE.with_suffix(".lock"),
            os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT, 0o600), "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = read_policy(h)
        if previous == doc:
            return dict(changed=False, delegationSpeed=mode)
        turns = (ev.get("turn_id") for ev in h["host_events"](ref["threadId"], b'task_started')
                 if ev.get("type") == "task_started")
        if next(reversed(list(turns)), None) != ref["turnId"]:
            raise ValueError("stale preference request")
        if previous and previous["source"]["userMessageId"] >= ref["userMessageId"]:
            raise ValueError("older preference request")
        with tempfile.NamedTemporaryFile("w", dir=HOME, delete=False) as f:
            json.dump(doc, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, FILE)
    return dict(changed=True, delegationSpeed=preference(h))


def classify(tier):
    if tier == "default":
        return "standard"
    if tier in ("priority", "fast", "ultrafast", "ultra_fast"):
        return "accelerated"
    return "unknown"


def actual(path, source, turn):
    """Only associate a fresh same-thread settings event with the immediately following turn."""
    pending = marker = None
    found = []
    active = False
    with path.open("rb") as stream:
        if json.loads(stream.readline())["payload"]["id"] != source:
            return "unknown"
        for raw in stream:
            if not any(x in raw for x in (b'thread_settings_applied', b'task_started', b'turn_context',
                                         b'task_complete', b'turn_aborted')):
                continue
            row = json.loads(raw)
            ev = row["payload"]
            if row["type"] == "turn_context" and ev.get("turn_id") == turn:
                if "service_tier" in ev:
                    found.append(classify(ev["service_tier"]))
            if row["type"] != "event_msg":
                continue
            kind = ev.get("type")
            if kind == "thread_settings_applied":
                settings = ev.get("thread_settings") or {}
                same = (ev.get("thread_id") == source and settings.get("thread_id",source) == source
                        and ev.get("turn_id",turn) == turn and settings.get("turn_id",turn) == turn)
                pending = classify(settings.get("service_tier")) if same else "unknown"
                marker = row.get("ordinal")
                if active:
                    found.append(pending)
            elif kind == "task_started":
                active = ev.get("turn_id") == turn
                if active:
                    adjacent = (marker is None and "ordinal" not in row
                                or type(marker) is int and marker + 1 == row.get("ordinal"))
                    matched = ev.get("thread_id",source) == source
                    found.append(pending if pending and adjacent and matched else "unknown")
                pending = None
            elif kind in ("task_complete", "turn_aborted"):
                active = False
                pending = None
    if "accelerated" in found:
        return "accelerated"
    return "standard" if set(found) == {"standard"} else "unknown"


def _protocol_first(path, source, turn, parent):
    """A verified local initialization can apply settings just after its first context.

    Require one contiguous native startup, before any user item, output or usage.
    An event after completion is outside this turn and cannot supply evidence.
    """
    header = root = context = stamp = None
    applied = complete = False
    with path.open("rb") as stream:
        for ordinal, raw in enumerate(stream):
            if not raw.endswith(b"\n"):
                return False
            row = json.loads(raw)
            kind, ev = row["type"], row["payload"]
            event = ev.get("type") if kind == "event_msg" else None
            if complete:
                if kind in ("session_meta", "turn_context") or event in ("task_started", "task_complete", "turn_aborted"):
                    return False
                continue
            if type(row.get("ordinal")) is not int or row["ordinal"] != ordinal:
                return False
            if ordinal == 0:
                if (kind != "session_meta" or ev.get("id") != source or ev.get("session_id") != source
                        or not ev.get("model_provider") or ev.get("history_mode") != "paginated"
                        or ev.get("history_base") is not None or ev.get("forked_from_id") is not None):
                    return False
                header = ev
                continue
            if ordinal == 1:
                attr = ev.get("turn_attribution") or {}
                root = ev.get("root_turn_id")
                if (event != "task_started" or ev.get("thread_id", source) != source
                        or ev.get("turn_id") != turn or attr.get("turn_id") != turn
                        or attr.get("parent_turn_id") != parent or not root or attr.get("root_turn_id") != root):
                    return False
                continue
            if (ev.get("turn_id", turn) != turn or ev.get("thread_id", source) != source
                    or ev.get("root_turn_id", root) != root or kind == "session_meta"
                    or event in ("task_started", "turn_aborted", "thread_rolled_back")):
                return False
            if context is None:
                if kind == "world_state" or (kind == "response_item" and ev.get("role") in ("system", "developer")):
                    continue
                if (kind != "turn_context" or ev.get("turn_id") != turn or ev.get("root_turn_id") != root
                        or not ev.get("model") or not ev.get("effort") or not ev.get("cwd")
                        or ev["cwd"] != header.get("cwd")
                        or ("service_tier" in ev and classify(ev["service_tier"]) != "standard")):
                    return False
                context, stamp = ev, row.get("timestamp")
            elif not applied:
                settings = ev.get("thread_settings") or {}
                if (event != "thread_settings_applied" or ev.get("thread_id") != source
                        or not isinstance(stamp, str) or not stamp or row.get("timestamp") != stamp
                        or settings.get("model") != context["model"] or settings.get("cwd") != context["cwd"]
                        or settings.get("reasoning_effort") != context["effort"]
                        or settings.get("model_provider_id") != header.get("model_provider")
                        or settings.get("runtime_workspace_roots") != [context["cwd"]]
                        or settings.get("turn_id", turn) != turn or settings.get("thread_id", source) != source
                        or settings.get("root_turn_id", root) != root
                        or classify(settings.get("service_tier")) != "standard"):
                    return False
                # classify() saw an explicit applied enum. No preference or request is evidence.
                applied = True
            elif kind == "turn_context" or event == "thread_settings_applied":
                return False
            elif event == "task_complete":
                if ev.get("turn_id") != turn or ev.get("root_turn_id") != root:
                    return False
                complete = True
    return complete and applied


def check_result(result, path, source, turn, required, *, protocol_parent=None):
    if not required:
        return result
    speed = actual(path, source, turn)
    if speed == "unknown" and protocol_parent and _protocol_first(path, source, turn, protocol_parent):
        speed = "standard"
    result.update(actualSpeed=speed, requestedSpeed="standard")
    if speed != "standard":
        result.update(status="mismatch" if speed == "accelerated" else "unverified",
                      reason="speed", recovery="keep_owner")
    return result


def setter(worker):
    return dict(tool="set_thread_speed", arguments=dict(threadId=worker, hostId="local", speed="standard"))


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS speed_checks(
        worker TEXT PRIMARY KEY, parent TEXT, ticket TEXT UNIQUE, fingerprint TEXT,
        marker INTEGER, mid TEXT, standing INTEGER, issued REAL, last_turn TEXT, state TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS speed_bindings(
        call_hash TEXT PRIMARY KEY, ticket TEXT UNIQUE, evidence TEXT UNIQUE)""")


def current(h, project, worker, last_turn):
    if worker == project["main"] or worker not in project["threads"]:
        return False
    if not last_turn or not h["uuid"](last_turn):
        return False
    latest = None
    active = False
    for ev in h["host_events"](worker, (b'task_started', b'task_complete', b'turn_aborted')):
        if ev.get("type") == "task_started":
            latest, active = ev.get("turn_id"), True
        elif ev.get("type") in ("task_complete", "turn_aborted") and ev.get("turn_id") == latest:
            active = False
    return not active and latest == last_turn


def eligible(h, project, worker, last_turn):
    try:
        return current(h, project, worker, last_turn)
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return False


def stream_id(path, stat):
    return digest([str(path), stat.st_dev, stat.st_ino])


def receipt(h, project, worker, parent, marker, fingerprint):
    """Validate the host's typed result after preflight, not caller-supplied JSON or old history."""
    results = []
    path = h["session_file"](project["main"])
    with path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        if (not fingerprint.endswith(":" + stream_id(path, stat))
                or json.loads(stream.readline())["payload"]["id"] != project["main"]
                or not stream.tell() <= marker <= stat.st_size):
            return None
        stream.seek(marker - 1)
        if stream.read(1) != b"\n":
            return None
        for raw in stream:
            if not raw.endswith(b"\n"):
                return None
            if b'McpToolCall' not in raw:
                continue
            row = json.loads(raw)
            ev = row["payload"]
            item = ev.get("item") or {}
            if (row["type"] != "event_msg" or ev.get("type") != "item_completed"
                    or item.get("type") != "McpToolCall" or item.get("server") != "codex_app"
                    or (item.get("arguments") or {}).get("threadId") != worker):
                continue
            if item.get("tool") == "send_message_to_thread":
                return None
            if item.get("tool") != "set_thread_speed":
                continue
            result = item.get("result") or {}
            parts = result.get("content") or []
            if (ev.get("thread_id") != project["main"] or ev.get("turn_id") != parent
                    or item.get("environmentId") != "local" or item.get("status") != "completed"
                    or item.get("arguments") != setter(worker)["arguments"] or not item.get("id")
                    or result.get("isError") is not False or len(parts) != 1 or parts[0].get("type") != "text"
                    or json.loads(parts[0]["text"]) != dict(setter(worker)["arguments"], serviceTier=None)):
                return None
            results.append(digest([parent, item["id"]]))
    return results[0] if len(results) == 1 else None


def fresh(row):
    return row and 0 <= time.time() - row[0] <= 120


def stage(h, project, data, worker, prior, *, staffing=None):
    if not current(h, project, worker, prior):
        raise ValueError("目标执行轮已变化或仍在执行")
    path = h["session_file"](project["main"])
    stat = path.stat()
    fingerprint = digest({k:v for k,v in data.items() if k != "speedTicket"}) + ":" + stream_id(path, stat)
    parent = data["mainTurn"]
    with h["ledger"](project) as db:
        if "speedTicket" in data:
            row = db.execute("""SELECT issued,marker FROM speed_checks WHERE worker=? AND parent=?
                 AND ticket=? AND fingerprint=? AND state IN ('requested','setting')""",
                 (worker,parent,data["speedTicket"],fingerprint)).fetchone()
            if not fresh(row) or not receipt(h,project,worker,parent,row[1],fingerprint):
                raise ValueError(STOP)
            return None
        if db.execute("""SELECT 1 FROM speed_checks JOIN speed_bindings USING(ticket)
                         JOIN attempts USING(call_hash) WHERE speed_checks.worker=?
                         AND attempts.state IN ('planned','sending')""", (worker,)).fetchone():
            raise ValueError("该线尚有未决标准速度派单，保留原单")
        ticket = str(uuid4())
        h["FLOW"]["guard"](h,db,project,data)
        h["UNSENT"]["reserve_speed"](h,db,project,data,worker,ticket)
        h["FLOW"]["seal"](h,db,project,data,ticket)
        h["STAFF"]["seal"](h,db,project,data,ticket,worker,staffing)
        marker = stat.st_size
        db.execute("INSERT OR REPLACE INTO speed_checks VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (worker,parent,ticket,fingerprint,marker,data.get("userMessageId"),
                    data.get("authorizationKind")=="standing",time.time(),prior,"requested"))
    return dict(ready=False,speedOnly=True,speedCall=setter(worker),speedTicket=ticket,
                notice="只设置目标速度。核实原生成功回执后，原输入加 speedTicket 再预检，尚未派单。")


def allow_set(h, project, args, parent, grant):
    worker = args.get("threadId")
    if args != setter(worker)["arguments"] or preference(h) != "standard":
        return False
    with h["ledger"](project) as db:
        row = db.execute("""SELECT issued,mid,standing,last_turn,fingerprint,ticket FROM speed_checks
            WHERE worker=? AND parent=? AND state='requested'""",(worker,parent)).fetchone()
        path = h["session_file"](project["main"])
        if (not fresh(row) or not current(h,project,worker,row[3])
                or not h["STAFF"]["current"](h,db,project,row[5])
                or not h["FLOW"]["may_claim"](h,db,project,row[5],parent)
                or not h["UNSENT"]["recheck"](h,db,project,row[5],parent,worker)
                or not row[4].endswith(":" + stream_id(path, path.stat()))
                or not grant["permitted"](project["project_id"],"dispatch",row[1],row[2])):
            return False
        db.execute("UPDATE speed_checks SET state='setting' WHERE worker=?", (worker,))
        return True


def bind(h, db, project, data, key, worker):
    if "speedTicket" not in data:
        return
    ticket = data["speedTicket"]
    row = db.execute("""SELECT issued,marker,last_turn,fingerprint FROM speed_checks
      WHERE worker=? AND parent=? AND ticket=? AND state IN ('requested','setting')""",
      (worker,data["mainTurn"],ticket)).fetchone()
    if not fresh(row) or not current(h,project,worker,row[2]):
        raise ValueError(STOP)
    proof = receipt(h,project,worker,data["mainTurn"],row[1],row[3])
    if not proof:
        raise ValueError(STOP)
    db.execute("INSERT INTO speed_bindings VALUES(?,?,?)",(key,ticket,proof))
    db.execute("UPDATE speed_checks SET state='bound' WHERE ticket=?",(ticket,))


def before_send(h, db, project, call, key, parent):
    mode = preference(h)
    args = call["arguments"]
    if call["tool"] in ("create_thread","app_server_start"):
        return ((mode == "inherit" and "speed" not in args)
                or (mode == "standard" and args.get("speed") == "standard"))
    binding = db.execute("SELECT ticket,evidence FROM speed_bindings WHERE call_hash=?", (key,)).fetchone()
    if mode == "inherit":
        return not binding
    if mode != "standard" or not binding:
        return False
    worker = args["threadId"]
    row = db.execute("""SELECT issued,marker,last_turn,fingerprint FROM speed_checks
                        WHERE ticket=? AND parent=? AND worker=? AND state='bound'""",
                     (binding[0],parent,worker)).fetchone()
    return bool(fresh(row) and current(h,project,worker,row[2])
                and receipt(h,project,worker,parent,row[1],row[3]) == binding[1])
