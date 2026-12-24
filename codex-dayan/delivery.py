"""Pure per-request decision aid. No tools, persistence or notifications."""
import json
import re
import sys
from uuid import UUID


def decide(main, tasks, events, notified=False, dispatch_only=False, supported=True,
           reported_blocks=()):
    """Receive trusted, normalized receipts and ordered observations for ONE request."""
    links, pending, states, issues = {}, {}, {}, []
    main = str(UUID(main))
    for task in tasks:
        tid, turn = task.get("threadId"), task.get("turnId")
        label = re.sub(r"[\\\[\]\r\n]", " ", task["label"]).strip()
        try:
            valid = tid == str(UUID(str(tid))) and tid != main
        except ValueError:
            valid = False
        if not valid or task.get("accepted") is not True or not label:
            issues.append(task["label"])
            continue
        labels = links.setdefault(tid, [])
        if label not in labels:
            labels.append(label)
        if not isinstance(turn, str) or not turn.strip():
            issues.append(label)
            continue
        states[(tid, turn)] = "pending"
    for event in events:
        key = event.get("threadId"), event.get("turnId")
        if states.get(key) not in ("pending", "blocked", "unverified", "verified"):
            continue
        status = event.get("status")
        if status in ("failed", "interrupted", "cancelled", "blocked"):
            states[key] = status
        elif status == "completed" and states[key] != "verified":
            states[key] = "verified" if event.get("verified") is True else "unverified"
    blocks = []
    for (tid, turn), status in states.items():
        if status == "pending":
            pending[tid] = True
        elif status == "blocked":
            if [tid, turn] not in reported_blocks:
                blocks.append([tid, turn])
        elif status != "verified":
            issues.append([tid, turn, status])
    if notified or dispatch_only:
        action = "silent"
    elif blocks:
        action = "attention"
    elif not supported or not states:
        action = "fallback"
    elif pending:
        action = "wait"
    elif "blocked" in states.values():
        action = "silent"
    elif issues:
        action = "incomplete"
    else:
        action = "deliver"
    return dict(action=action, issues=issues, blocks=blocks, pending=list(pending),
                links=[f"[{'、'.join(names)}](codex://threads/{tid})" for tid, names in links.items()])


if __name__ == "__main__":
    print(json.dumps(decide(**json.load(sys.stdin)), ensure_ascii=False))
