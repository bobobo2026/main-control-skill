"""End idle turns. Validate independent scheduler evidence; never schedule or wait."""
from datetime import datetime, timezone
import hashlib
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

RELEASE = dict(action="release", wait=False)
UNCONFIRMED = dict(**RELEASE, confirmed=False, notice="独立定时未确认，不承诺到点执行，不占轮等待。")
NO_WAIT = "无独立工作即结束本轮。等结果靠真实回执，等时间靠另获授权的独立定时。禁止休眠、轮询、保活或代理代等。"
WAIT_TOOL = re.compile(r"(?:^|__|[./])(?:sleep|clock_sleep|wait_threads|t3_thread_wait|wait_for_threads)$", re.I)
# Deliberately narrow: no grep of arbitrary scripts, quoted examples or file contents.
IDLE_COMMAND = re.compile(
    r"^\s*(?:(?:/usr)?/bin/)?sleep\s+(?:\d+(?:\.\d+)?[smhd]?|infinity)\s*(?:[;&]|$)"
    r"|^\s*(?:while\s+(?:true|:)|until\s+false)\s*;\s*do\s+(?:sleep\b|.*?;\s*sleep\b)"
    r"|^\s*python(?:3)?\s+-c\s+['\"](?:import time;\s*)?time\.sleep\(\s*\d+\s*\)", re.I)
PROXY = re.compile(
    r"(?:(?:代(?:我|主控)|替(?:我|主控)|请|你来|你负责|一直|直接|先|原地|持续|反复|循环|每隔.{1,12})\s*){0,3}"
    r"(?:代等|挂起至|暂停到|等(?:待)?到|等(?:待)?(?:其他)?(?:线程|专线|任务|回执|回调|结果|到点)|"
    r"等\s*\d+\s*(?:秒|分|小时)|轮询|(?:长时间)?(?:暂停|休眠|挂起|保活)(?:\s*\d|到|等|至|直到)|(?:调用|用|执行)?\s*(?:clock\.sleep|wait_threads|sleep\s+\d))",
    re.I)


def takeover_prompt(question):
    """Classify outbound requests only. Never treat an inbound instruction as consent."""
    if not isinstance(question, str):
        return False
    text = re.sub(r"[\s“”‘’「」『』\x22\x27\x60：:*]+", "", question)
    request = (r"(?:回复(?:我)?(?:一句话?|一声)?|回(?:我)?(?:一句话?|一声|个)|回我|说一句|口令|同意|允许|"
               r"授权|批准|放行|确认|是否让|请说|只需说|只要说|需要你说|给我一句|请说句|发一句|改口)")
    action = (r"(?:直接(?:查|做|执行|处理|打包|测试|清理|操作|接手)|直办|代办|代你(?:做|处理|执行)|"
              r"(?:自己|亲自)(?:做|清理|执行|处理|查|操作)|接手执行|主控(?:接管|接手|来做)|改变分工)")
    negative = r"(?:禁止|不得|不再|不要|不应|无需|不用|不必|不让|不需要|不要求|不索要|未要求|没有要求)"
    for sentence in re.split(r"[。！？；!?;]", text):
        # Preserve a comma between a suggested reply and a promised takeover.
        # A preceding prohibition cannot suppress a later positive solicitation.
        for match in re.finditer(request, sentence):
            prefix = re.split(r"[，,]",sentence[max(0,match.start()-24):match.start()])[-1]
            if (re.search(negative + r".{0,16}$",prefix)
                    or re.search(r"(?:已有|已获|已|现有|原有|长期|当前|此前|本人已明确|已明确)$",prefix)
                    or sentence[match.end():].startswith(("范围内","内直接","范围，","后按原单"))):
                continue
            tail = sentence[match.end():match.end()+42]
            if re.search(r"^.{0,25}?" + action,tail) and not re.search(negative+r".{0,10}"+action,tail):
                return True
            if (re.match(r"(?:继续|可以|同意|确认|好|恢复|重试|接着办|继续原单|继续派发原单|允许|接管)"
                         r"(?:即可|就行|，|,|后|我|才|再|就|才能|$)",tail)
                    and re.search(r"(?:恢复原单|继续派发|重新派发|转派|重派|改分工|接手|换线|继续派单|重新开工)",sentence)):
                return True
    return False


def promises_time(text):
    """Catch explicit future commitments, not dates in evidence or a reported limitation."""
    return bool(re.search(
        r"(?:^|[。！？；\n])\s*(?:我(?:会|将)?|保证|承诺|已安排|将|届时)?\s*"
        r"(?:明早|明天|次晨|每天|每周|今晚|稍后|下周|今[天早])[^。！？\n]{0,28}"
        r"(?:\d{1,2}[:：]\d{2}|\d{1,2}点)[^。！？\n]{0,14}(?:发|交付|推送|提醒|汇报|给你|报到)",
        text)) and not re.search(r"未确认|无法承诺|不能承诺|尚未安排|未安排", text)


def idle_tool(event):
    name = event.get("tool_name", "")
    args = event.get("tool_input") or {}
    if WAIT_TOOL.search(name):
        return True
    if name in ("Bash", "exec_command"):
        return bool(IDLE_COMMAND.match(str(args.get("command", args.get("cmd", "")))))
    if name in ("functions.exec", "functions__exec"):
        code = args.get("code", args.get("input", ""))
        return bool(re.match(r"^\s*await\s+(?:tools\.)?clock(?:__|\.)sleep\s*\(", str(code)))
    return False


def check_dispatch(data):
    if any(data.get(k) for k in ("wait", "waitForCompletion", "waitUntil", "sleep", "keepAlive",
                                 "waitForReceipt", "pollInterval", "delegateWait")):
        raise ValueError(NO_WAIT)
    for name in ("goal", "scope", "evidence"):
        for clause in re.split(r"[。；;，,\n]", data[name]):
            if PROXY.match(clause.strip(" -•")):
                raise ValueError(NO_WAIT)
    if not (data.get("timing") or (data.get("continueFrom") or {}).get("timing")):
        if promises_time(data["goal"]) or re.search(r"^(?:请)?(?:创建|新建|设立|设置|配置|设定|承诺|保证)(?:一次性|独立|业务)?(?:定时|闹钟|每[日天周])",
                     data["goal"]) or any("automation" in t or t == "schedule_task" for t in data["access"]["requiredTools"]):
            raise ValueError(UNCONFIRMED["notice"])
    tools = data["access"]["requiredTools"]
    if any(WAIT_TOOL.search(t) for t in tools):
        raise ValueError(NO_WAIT)


def stamp(value, zone):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("必须提供带偏移量的时间")
    try:
        local = dt.astimezone(ZoneInfo(zone))
    except ZoneInfoNotFoundError:
        raise ValueError("时区无法核实") from None
    if local.isoformat() != dt.isoformat():
        raise ValueError("时间与指定时区不一致")
    return dt


FIELDS = ("job", "target", "zone", "nextAt", "frequency")
MODES = ("setup", "time", "either", "both")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def intent(data, main, original):
    """Normalize caller-verified scope. General coordination consent is never sufficient."""
    old = (data.get("continueFrom") or {}).get("timing")
    spec = data.get("timing")
    if not spec and not old:
        if "timing" in data or data.get("schedule") or data.get("promiseAt"):
            raise ValueError(UNCONFIRMED["notice"])
        return None
    if old and spec is None:
        spec = old
    if (data.get("timePermissionVerified") is not True or data.get("timeDenied") is not False
            or spec["userMessageId"] == data["userMessageId"] and data.get("authorizationKind") == "standing"
            or spec["mode"] not in MODES or spec["target"] not in (main, data["projectId"])
            or any(not isinstance(spec[k], str) or not spec[k].strip() for k in FIELDS)
            or spec["frequency"] != "once" and data.get("repeatVerified") is not True
            or spec["mode"] != "setup" and (spec["target"] != main or spec["frequency"] != "once")
            or stamp(spec["nextAt"], spec["zone"]) <= datetime.now(timezone.utc)):
        raise ValueError(UNCONFIRMED["notice"])
    origin = original(dict(threadId=main, turnId=spec["turnId"], userMessageId=spec["userMessageId"]))
    quote = data.get("timeQuote", "").strip()
    if (not quote or quote not in origin or not re.search(r"\d|明早|明天|定时|每[日天周月]|daily|weekly", quote, re.I)
            or re.search(r"(?:不要|禁止|不许|别|取消|撤销).{0,12}(?:定时|提醒|闹钟|安排)", origin)
            or spec["frequency"] != "once" and not re.search(r"每|周期|按日|按周|daily|weekly|monthly|repeat",quote,re.I)):
        raise ValueError("缺本人具体定时委托，不能用派发授权代替")
    out = {k:spec[k] for k in (*FIELDS, "mode", "turnId", "userMessageId")}
    expected = stamp(spec["nextAt"], spec["zone"])
    local_times = re.findall(r"(?<!\d)(\d{1,2})[:：](\d{2})(?!\d)",quote)
    if local_times and (expected.hour,expected.minute) not in [(int(h),int(m)) for h,m in local_times]:
        raise ValueError("时间不符原始用户委托")
    if "dependencyId" in spec:
        if spec["mode"] not in ("either","both") or not isinstance(spec["dependencyId"],str) or not spec["dependencyId"].strip():
            raise ValueError("无效的依赖事件")
        out["dependencyId"] = spec["dependencyId"]
    out["origin"] = digest(origin)
    if old and old != out:
        raise ValueError("续派不能更改定时范围")
    return out


def initialized(db):
    db.execute("""CREATE TABLE IF NOT EXISTS schedules(
        scope TEXT PRIMARY KEY, slot TEXT, state TEXT, schedule_id TEXT,
        time_seen INTEGER DEFAULT 0, result_seen INTEGER DEFAULT 0, claimed INTEGER DEFAULT 0)""")


def check_schedule(db, scope, spec, data):
    """Compare a fresh normalized host inventory or readback. Creation is never implicit."""
    initialized(db)
    stage = data["stage"]
    slot = digest([spec["target"], spec["job"]])
    row = db.execute("SELECT state,schedule_id,claimed FROM schedules WHERE scope=?", (scope,)).fetchone()
    if stamp(spec["nextAt"], spec["zone"]) <= datetime.now(timezone.utc):
        return UNCONFIRMED
    if row and row[0] == "verified" and stage == "inventory":
        # A newer failed or ambiguous lookup cannot leave an older promise current.
        db.execute("UPDATE schedules SET state='unconfirmed' WHERE scope=?", (scope,))
    if stage == "inventory" and data.get("complete") is True and isinstance(data.get("matches"), list):
        matches = data["matches"]
        if not matches:
            if ((row and (row[0] != "observed" or row[2])) or data.get("createAllowed") is not True or
                    db.execute("SELECT 1 FROM schedules WHERE slot=? AND state='creating'", (slot,)).fetchone()):
                return UNCONFIRMED
            db.execute("""INSERT INTO schedules(scope,slot,state) VALUES(?,?,'creating')
                          ON CONFLICT(scope) DO UPDATE SET state='creating'""", (scope,slot))
            return dict(action="create_once", wait=False, confirmed=False)
        if len(matches) != 1:
            return UNCONFIRMED
        observed, method = matches[0], "reuse"
    elif (stage == "readback" and row and row[:2] == ("creating", None) and data.get("createdId")
          and data["createdId"] == data["observed"]["id"]):
        observed, method = data["observed"], "created"
    else:
        return UNCONFIRMED
    sid = observed.get("id")
    if (not isinstance(sid, str) or not sid.strip() or observed.get("active") is not True
            or observed.get("independent") is not True or observed.get("verified") is not True
            or any(spec[k] != observed.get(k) for k in FIELDS) or row and row[1] not in (None,sid)):
        return UNCONFIRMED
    db.execute("""INSERT INTO schedules(scope,slot,state,schedule_id) VALUES(?,?,'verified',?)
                  ON CONFLICT(scope) DO UPDATE SET state='verified',schedule_id=excluded.schedule_id""",
               (scope,slot,sid))
    return dict(**RELEASE, confirmed=True, active=True, method=method, scheduleId=sid,
                **{k:spec[k] for k in FIELDS})


def status(db, scope, spec, *, future=True):
    if not db or not db.execute("SELECT 1 FROM sqlite_master WHERE name='schedules' AND type='table'").fetchone():
        return UNCONFIRMED
    row = db.execute("SELECT schedule_id FROM schedules WHERE scope=? AND state='verified'",(scope,)).fetchone()
    if not row or (future and stamp(spec["nextAt"], spec["zone"]) <= datetime.now(timezone.utc)):
        return UNCONFIRMED
    return dict(**RELEASE, confirmed=True, active=True, scheduleId=row[0], **{k:spec[k] for k in FIELDS})


def claim(db, scope, spec, data):
    """Serialize real result and time arrivals for *one* follow-up. Never equate a clock with success."""
    mode, kind = spec["mode"], data["kind"]
    if mode == "setup" or kind not in ("time","result") or data.get("eventVerified") is not True:
        return dict(**RELEASE, claimed=False)
    if kind == "time":
        saved = status(db, scope, spec, future=False)
        if (not saved["confirmed"] or saved["scheduleId"] != data.get("scheduleId")
                or data.get("scheduledAt") != spec["nextAt"] or data.get("target") != spec["target"]
                or stamp(spec["nextAt"], spec["zone"]) > datetime.now(timezone.utc)):
            return dict(**RELEASE, claimed=False)
    else:
        dependency = spec.get("dependencyId")
        event = "dependency" if dependency else "summary"
        event_hash = hashlib.sha256((dependency or "final").encode()).hexdigest()
        if mode == "time" or not db.execute("""SELECT 1 FROM notifications WHERE request=?
                AND receipt_key=? AND event=? AND token=? AND state IN ('submitted','presenting','reported')""",
                (scope,data.get("key"),event,event_hash)).fetchone():
            return dict(**RELEASE, claimed=False)
    initialized(db)
    db.execute("INSERT OR IGNORE INTO schedules(scope,slot,state) VALUES(?,?,'observed')",
               (scope,digest([spec["target"],spec["job"]])))
    db.execute("""UPDATE schedules SET time_seen=max(time_seen,?),result_seen=max(result_seen,?)
               WHERE scope=?""",(kind=="time",kind=="result",scope))
    changed = db.execute("""UPDATE schedules SET claimed=1 WHERE scope=? AND claimed=0
        AND (? != 'both' OR (time_seen=1 AND result_seen=1))""",(scope,mode))
    return dict(**RELEASE, claimed=changed.rowcount == 1)
