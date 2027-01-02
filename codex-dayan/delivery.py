"""Classify a complete snapshot of current assignments. No waiting, I/O or sending."""
import json
import re
import runpy
from pathlib import Path
import sys
from uuid import UUID


def identity(row):
    key = tuple(row.get(k) for k in ("requestId", "threadId", "turnId"))
    return key if all(isinstance(v, str) and v.strip() for v in key) else None


takeover_prompt = runpy.run_path(str(Path(__file__).with_name("triggers.py")))["takeover_prompt"]


def decide(main, tasks, events=(), *, authorized_channel=False, seen=(), summarized=(), dispatch_only=False):
    main = str(UUID(main))
    links, issues, record_only, candidates = [], [], [], []
    groups, routes, latest, invalid = {}, {}, {}, set()
    local=set()
    for task in tasks:
        req, tid = task.get("requestId"), task.get("threadId")
        label = re.sub(r"[\\\[\]\r\n]", " ", task["label"]).strip()
        try:
            valid = tid == str(UUID(str(tid))) and tid != main
        except ValueError:
            valid = False
        if not valid or task.get("accepted") is not True or not label:
            invalid.add(req)
            issues.append(task["label"])
            continue
        link = f"[{label}](codex://threads/{tid})"
        links.append(link)
        key = identity(task)
        if not key or key in routes:
            invalid.add(req)
            record_only.append(link)
            continue
        groups.setdefault(req, []).append(key)
        routes[key] = link
        if task.get("resultMode")=="session":
            local.add(req)

    # revision is a monotonic observation sequence within one assigned turn.
    for event in events:
        key = identity(event)
        seq = event.get("revision")
        if (key not in routes or event.get("source") != "execution"
                or event.get("matched") is not True or type(seq) is not int or seq < 0):
            continue
        prior = latest.get(key)
        if not prior or seq > prior["revision"]:
            latest[key] = event
        elif seq == prior["revision"] and event != prior:
            latest[key] = dict(revision=seq, status="conflict")

    consumed = {tuple(key) for key in seen}
    for req, keys in groups.items():
        if dispatch_only:
            continue
        closed = req in summarized or (req, "summary") in consumed
        complete = not closed and req not in local and req not in invalid and None not in invalid
        proof = []
        for key in keys:
            event = latest.get(key, {})
            status = event.get("status")
            trigger = event.get("trigger")
            action = event.get("userAction")
            correction = event.get("correctionVerified") is True and bool(event.get("evidence"))
            if any(takeover_prompt(event.get(k)) for k in ("userAction","question","evidence","brief")):
                complete = False
                issues.append([routes[key], "internal_dispatch"])
                record_only.append(routes[key])
                continue
            if closed and not correction:
                continue
            if event.get("needsUser") is True or correction:
                trigger = "blocker"
            elif event.get("selfResolvable") is True:
                complete = False
                continue
            elif status in ("unverifiable", "failed", "cancelled", "interrupted", "blocked"):
                trigger = "blocker"
            elif trigger not in ("dependency", "decision", "blocker"):
                if (status == "completed" and event.get("verified") is True
                        and event.get("goalMet") is True and event.get("evidence")):
                    if req in local:
                        token=(req,"status",*key[1:])
                        if token not in consumed:
                            consumed.add(token)
                            if authorized_channel is True:
                                candidates.append(dict(key=list(token),trigger="status",link=routes[key],status="delivered_here"))
                            else:
                                record_only.append(routes[key])
                    else:
                        proof.append(event["evidence"])
                else:
                    complete = False
                    if status in ("completed", "conflict"):
                        issues.append([routes[key], "unverified"])
                continue
            complete = False
            if status in ("running", "queued", "timeout") and not event.get("needsUser") and not correction:
                continue
            event_id = event.get("eventId")
            if not event_id or (event.get("needsUser") and not action):
                record_only.append(routes[key])
                continue
            token = (req, trigger, event_id)
            if token in consumed:
                continue
            consumed.add(token)
            if authorized_channel is not True:
                record_only.append(routes[key])
                continue
            candidates.append(dict(key=list(token), trigger=trigger, link=routes[key],
                                   status="needs_user" if event.get("needsUser") else status,
                                   question=action or event.get("question"), evidence=event.get("evidence")))
        if complete:
            targets = [routes[key] for key in keys]
            if authorized_channel is True:
                candidates.append(dict(key=[req, "summary"], trigger="summary", status="verified",
                                       links=targets, evidence=proof))
            else:
                record_only.extend(targets)
    return dict(action="release", links=links, issues=issues, record_only=record_only,
                candidates=candidates)


if __name__ == "__main__":
    print(json.dumps(decide(**json.load(sys.stdin)), ensure_ascii=False))
