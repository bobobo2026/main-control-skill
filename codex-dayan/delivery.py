"""Render dispatch links and classify already received events. No I/O beyond CLI JSON."""
import json
import re
import sys
from uuid import UUID


def identity(row):
    key = tuple(row.get(k) for k in ("requestId", "threadId", "turnId"))
    return key if all(isinstance(v, str) and v.strip() for v in key) else None


def decide(main, tasks, events=(), *, authorized_channel=False, seen=(), summarized=(), dispatch_only=False):
    """One snapshot of current assignments. The host owns authorization and deduplication."""
    main = str(UUID(main))
    links, issues, routes, candidates, record_only = [], [], {}, [], []
    for task in tasks:
        tid = task.get("threadId")
        label = re.sub(r"[\\\[\]\r\n]", " ", task["label"]).strip()
        try:
            valid = tid == str(UUID(str(tid))) and tid != main
        except ValueError:
            valid = False
        if not valid or task.get("accepted") is not True or not label:
            issues.append(task["label"])
            continue
        link = f"[{label}](codex://threads/{tid})"
        links.append(link)
        trigger = task.get("trigger")
        if not trigger or dispatch_only:
            continue
        key = identity(task)
        if (authorized_channel is not True or not key or
                trigger not in ("decision", "dependency", "blocker", "summary")):
            record_only.append(link)
            continue
        routes[key] = (trigger, link)

    consumed = {tuple(key) for key in seen}
    summaries = set(summarized)
    for event in events:
        key = identity(event)
        if key not in routes or key in consumed:
            continue
        trigger, link = routes[key]
        if (event.get("source") != "execution" or event.get("matched") is not True
                or event.get("trigger") != trigger):
            continue
        if trigger == "summary" and key[0] in summaries:
            continue
        status = event.get("status")
        if status == "completed":
            if trigger == "blocker":
                continue
            status = "verified" if event.get("verified") is True and event.get("evidence") else "unverified"
        elif status not in ("failed", "interrupted", "cancelled", "blocked"):
            continue
        consumed.add(key)
        if trigger == "summary":
            summaries.add(key[0])
        candidates.append(dict(key=list(key), trigger=trigger, link=link, status=status,
                               question=event.get("question"), evidence=event.get("evidence")))
    return dict(action="release", links=links, issues=issues, record_only=record_only,
                candidates=candidates)


if __name__ == "__main__":
    print(json.dumps(decide(**json.load(sys.stdin)), ensure_ascii=False))
