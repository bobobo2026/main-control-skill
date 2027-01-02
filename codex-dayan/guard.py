"""Codex PreToolUse. A matching controller gets a coordination-only allowlist.

Pass-through is an empty response: never approve a tool or override host policy.
"""
import json
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import sys

HERE = Path(__file__).resolve().parent
DENY = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": "登记主控只能协调。业务须派给持久专线，按派前核定参数投递，最低 GPT-6.3 Astra medium。"}}


def coordination(command):
    # Exact single calls only. A quoted, one-line JSON here-document permits
    # metadata as data without admitting pipelines, redirects or shell expansion.
    for base in ("~/.codex/skills/codex-dayan", str(HERE)):
        prefix = "python3 " + base + "/"
        if not command.startswith(prefix):
            continue
        tail = command[len(prefix):]
        if (tail.startswith("role.py --section ")
                and tail.removeprefix("role.py --section ") in runpy.run_path(str(HERE/"role.py"))["SECTIONS"]):
            return True
        if tail in ("role.py", "role.py --list", "role.py --native-project", "role.py --pending", "role.py --bind", "role.py --unbind",
                    "role.py --section adapter", "role.py --section rules"):
            return True
        if re.fullmatch(r"role\.py --close [0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", tail):
            return True
        if tail.startswith("role.py --confirm-title "):
            title = tail[len("role.py --confirm-title "):]
            values = shlex.split(title)
            return len(values) == 1 and title == shlex.quote(values[0]) and "\n" not in title
        lines = tail.split("\n")
        if (len(lines) == 3 and lines[2] == "JSON" and lines[0] in
                ("role.py --enroll <<'JSON'", "dispatch.py <<'JSON'", "dispatch.py --verify <<'JSON'", "grant.py <<'JSON'",
                "handoff.py <<'JSON'", "dispatch.py --start-local <<'JSON'")):
            data = json.loads(lines[1])
            return isinstance(data, dict) and (not lines[0].startswith("handoff.py")
                    or data.get("action") in ("record", "lookup", "overview", "reported", "visibleRef", "coordinated", "scheduleStatus", "claimTrigger", "speedPreference"))
    return False


def allowed(event, project):
    tool = event["tool_name"]
    args = event["tool_input"]
    if tool in ("Bash", "exec_command"):
        return coordination(args.get("command", args.get("cmd", "")))
    prefix = "mcp__codex_app__"
    if tool == prefix + "set_thread_speed":
        handoff = runpy.run_path(str(HERE / "handoff.py"))
        grant = runpy.run_path(str(HERE / "grant.py"))
        return handoff["SPEED"]["allow_set"](handoff, project, args, event.get("turn_id"), grant)
    if not tool.startswith(prefix) or args.get("hostId"):
        return False
    action = tool[len(prefix):]
    tid = args.get("threadId")
    main = project["main"]
    if action in ("list_threads","list_projects"):
        return True
    if action == "set_thread_title":
        return tid == main
    if action == "read_thread":
        if tid == main or tid in project["threads"]:
            return True
        grant = runpy.run_path(str(HERE / "grant.py"))["status"](project["project_id"])
        if tid is not None and tid == grant.get("source", {}).get("threadId"):
            return True
        # Before enrollment only allow metadata for a native, planned creation.
        if not tid or args.get("includeTurns") is not False:
            return False
        handoff = runpy.run_path(str(HERE / "handoff.py"))
        return handoff["created_here"](project, tid)
    if action not in ("send_message_to_thread", "create_thread"):
        return False
    policy = runpy.run_path(str(HERE / "model_policy.py"))
    handoff = runpy.run_path(str(HERE / "handoff.py"))
    call = dict(tool=action, arguments=args)
    if not handoff["matches_plan"](project, call, event.get("turn_id"), before_send=True):
        return False
    if action == "create_thread":
        target = args["target"]
        return (target.get("type") == "project" and target.get("projectId")
                and target.get("environment") == {"type":"local"}
                and args["prompt"].startswith(policy["CREATE_PROMPT"] + "\n")
                and handoff["claim_call"](project,call,event.get("turn_id")))
    if policy["is_probe"](call):
        return (tid != main and tid in project["threads"]
                and handoff["claim_call"](project,call,event.get("turn_id")))
    route = json.loads(args["prompt"].splitlines()[0].removeprefix("大衍路由 "))
    if tid == main or tid not in project["threads"] or not handoff["prepared"](project, route, args["prompt"]):
        return False
    access = handoff["ACCESS"]
    if "access" not in route or not access["fits_current_turn"](
            route, access["observe"](handoff["session_file"], tid)):
        return False
    ref = route["access"].get("browserSource")
    if "chromeFallback" in route["access"] and not handoff["browser_current"](project, route):
        return False
    if ref and not access["specific_consent"](ref, handoff["host_events"]):
        return False
    return (args["prompt"].startswith("大衍路由 ") and tid != main and tid in project["threads"]
            and route["main"] == main and route["projectId"] == project["project_id"]
            and route["source"] == tid and route.get("channel") in ("record", "conditional", "explicit")
            and route.get("taskId") and route.get("mainTurn")
            and event.get("turn_id") == route["mainTurn"]
            and handoff["claim_call"](project,call,event["turn_id"]))


def guard(event):
    tid = event.get("session_id")
    if not tid or event.get("hook_event_name") != "PreToolUse" or event.get("agent_id"):
        return {}
    try:
        entries = json.loads((HERE / "projects.json").read_text())
        matches = [p for p in entries if p.get("main") == tid or tid in p.get("threads", {})]
    except (OSError, ValueError, TypeError, AttributeError):
        return {}  # Unknown identity: never impose controller restrictions on others.
    if len(matches) != 1:
        return {}
    controller = matches[0]["main"] == tid
    try:
        triggers = runpy.run_path(str(HERE / "triggers.py"))
        if triggers["idle_tool"](event):
            return {"hookSpecificOutput": dict(DENY["hookSpecificOutput"],
                                              permissionDecisionReason=triggers["NO_WAIT"])}
        if not controller:
            return {}
        return {} if allowed(event, matches[0]) else DENY
    except (OSError, KeyError, ValueError, AttributeError, IndexError, TypeError, sqlite3.Error):
        return DENY if controller else {}


if __name__ == "__main__":
    print(json.dumps(guard(json.load(sys.stdin)), ensure_ascii=False))
