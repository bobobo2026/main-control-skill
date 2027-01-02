"""Resolve the current Codex thread. A normal invocation never writes."""
import argparse
import hashlib
import fcntl
import json
import os
import re
import runpy
import sys
import tempfile
from uuid import UUID
from pathlib import Path

HERE = Path(__file__).resolve().parent
REGISTRY = HERE / "projects.json"


def project_root(path):
    path = Path(path).resolve()
    for base in (path, *path.parents):
        git = base / ".git"
        if git.is_dir():
            return base
        if git.is_file():
            value = git.read_text().strip()
            if value.startswith("gitdir: "):
                common = base / value[8:] / "commondir"
                if common.is_file():
                    return (common.parent / common.read_text().strip()).resolve().parent
            return base
    return path


SECTIONS = {
    "identity": ("identity","faq"),
    "dispatch": ("staffing","order","model","record"),
    "staffing": ("staffing",),
    "consent": ("consent",),
    "browser": ("browser",),
    "lookup": ("lookup",),
    "wake": ("wake",),
    "create": ("new",),
    "recovery": ("wake","retry","lookup"),
    "receipt": ("returns","receipt"),
    "timing": ("timing",),
    "host": (),
}


def split_rules(adapter,rules):
    blocks={}
    for key in {"daily"}.union(*SECTIONS.values()):
        start,end=f"<!-- section {key} -->",f"<!-- end {key} -->"
        if adapter.count(start)!=1 or adapter.count(end)!=1:
            raise ValueError("missing or duplicate section "+key)
        value,marker,_=adapter.partition(start)[2].partition(end)
        if not marker or not value.strip() or "<!-- section " in value:
            raise ValueError("incomplete section "+key)
        blocks[key]=value.strip()
    if rules.count("<!-- daily -->")!=1 or rules.count("<!-- /daily -->")!=1:
        raise ValueError("missing daily rules")
    core,end,_=rules.partition("<!-- daily -->")[2].partition("<!-- /daily -->")
    if not end or not core.strip():
        raise ValueError("incomplete daily rules")
    parts={key:"\n\n".join(blocks[b] for b in names) for key,names in SECTIONS.items()}
    parts.update(adapter=adapter,rules=rules,host=rules)
    return blocks["daily"],core.strip(),parts


def load_rules(project):
    adapter = (HERE / "SKILL.md").read_text()
    rules = (HERE.parent / "dsh-main-control/SKILL.md").read_text()
    hashes = json.loads((HERE / "release.json").read_text())
    for name, body in (("adapter", adapter), ("rules", rules)):
        if hashlib.sha256(body.encode()).hexdigest() != hashes[name]:
            raise ValueError("inconsistent " + name)
    for filename in ("dispatch.py", "model_policy.py", "guard.py", "access.py", "browser.py", "speed.py", "triggers.py", "continuity.py", "staffing.py", "boundaries.py", "unsent.py", "handoff.py", "receipt.py", "app_server.py"):
        if hashlib.sha256((HERE / filename).read_bytes()).hexdigest() != hashes[filename]:
            raise ValueError("inconsistent " + filename)
    version = hashes["version"]
    title = f"🧭 <项目名>｜大衍{version}"
    marker = (re.fullmatch(r"[1-9]\d*\.(?:0|[1-9]\d*)", version) and
              [line for line in rules.splitlines() if line.startswith("<!-- dayan-title:")] ==
              [f"<!-- dayan-title: {title} -->"])
    if not marker or not adapter.strip() or not rules.rstrip().endswith("<!-- dayan:end -->"):
        raise ValueError("incomplete Dayan rules")
    old = project.get("main_title") or ""
    # Temporary migration badges are not part of the project display name.
    badge = r"(?:【升级中】|\[升级中\]|（升级中）|\(升级中\)|升级中)"
    old = re.sub(rf"^\s*{badge}\s*|\s*{badge}\s*$", "", old)
    old = re.sub(rf"^([🧭🧠⭐])\s*{badge}\s*", r"\1 ", old)
    match = re.fullmatch(r"(?:🧠|🧭|⭐(?:\s*👑)?)\s*(.+?)\s*[｜|]\s*(?:大衍(?:\d+(?:\.\d+)?)?|主控)", old.strip())
    name = match[1] if match else project["project"]
    daily,core,sections=split_rules(adapter,rules)
    return dict(rules=core,adapter=daily,_sections=sections,
                release_version=version, desired_title=title.replace("<项目名>", name))


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    for flag in ("list", "bind", "unbind", "native-project"):
        group.add_argument("--" + flag, action="store_true")
    group.add_argument("--confirm-title")
    group.add_argument("--pending",action="store_true")
    group.add_argument("--close",metavar="CURRENT_TURN")
    group.add_argument("--section", choices=("rules","adapter",*SECTIONS))
    group.add_argument("--enroll", action="store_true")
    args = parser.parse_args()
    tid = os.getenv("CODEX_THREAD_ID")
    if not tid:
        sys.exit("No CODEX_THREAD_ID")
    if args.bind or args.unbind or args.confirm_title or args.enroll:
        lock = REGISTRY.with_suffix(".lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_EX)
    rows = json.loads(REGISTRY.read_text()) if REGISTRY.exists() else []
    found = [p for p in rows if tid == p["main"] or tid in p["threads"]]
    if not found:
        root = project_root(Path.cwd())
        found = [p for p in rows if Path(p["root"]).resolve() == root]
        if not found and args.bind:
            found = [dict(project=root.name, project_id=None, root=str(root),
                          main=None, main_title=None, threads={})]
            rows.extend(found)
    if len(found) != 1:
        if args.bind or args.unbind or args.confirm_title or args.enroll:
            sys.exit("ambiguous or missing project")
        print('{"role":"unconfigured"}')
        return
    p = found[0]
    info = {}
    if args.bind or (p["main"] == tid and not args.unbind):
        info = load_rules(p)
    if args.bind or args.unbind or args.confirm_title or args.enroll:
        if args.unbind and p["main"] != tid:
            sys.exit("not current main")
        if args.enroll:
            d = json.load(sys.stdin)
            grant = runpy.run_path(str(HERE / "grant.py"))
            target = str(UUID(d["threadId"]))
            kind = d["authorizationKind"]
            if (p["main"] != tid or not p["project_id"] or d["projectId"] != p["project_id"]
                    or project_root(Path.cwd()) != Path(p["root"]).resolve()
                    or any(target == r["main"] or target in r["threads"] for r in rows)
                    or kind not in ("standing", "userMessage") or d["kind"] != "persistent"
                    or any(d.get(k) is not True for k in ("hostVerified", "creationAllowed", "sourceVerified"))
                    or not d["title"].strip() or str(UUID(d["turnId"])) != d["turnId"]
                    or str(UUID(d["userMessageId"])) != d["userMessageId"]
                    or not grant["permitted"](p["project_id"], "create", d["userMessageId"], kind == "standing")):
                sys.exit("unverified execution thread")
            check = d.get("initialization", {})
            if (check.get("projectId") != p["project_id"] or check.get("call", {}).get("tool") not in ("create_thread","app_server_start")
                    or check.get("receipt", {}).get("threadId") != target
                    or check["receipt"].get("turnId") != d["turnId"]
                    or check["call"].get("arguments",{}).get("title",d["title"]) != d["title"]):
                sys.exit("missing initialization evidence")
            dispatch = runpy.run_path(str(HERE / "dispatch.py"))
            try:
                handoff = dispatch["HANDOFF"]
                with handoff["read_ledger"](p) as db:
                    key = handoff["sha"](handoff["canonical"](check["call"]))
                    consent = db and db.execute("""SELECT mid,standing FROM attempts
                                WHERE kind='create' AND call_hash=?""", (key,)).fetchone()
                    if handoff["FLOW"]["has"](db,"work_checks") and not handoff["STAFF"]["current"](handoff,db,p,key):
                        sys.exit("creation evidence changed")
                verified = (consent == (d["userMessageId"], int(kind == "standing"))
                            and dispatch["verify"](check)["status"] == "matched")
            except dispatch["HANDOFF"]["ERRORS"]:
                verified = False
            if not verified or not grant["permitted"](p["project_id"], "dispatch", d["userMessageId"], kind == "standing"):
                sys.exit("unverified initialization model")
            p["threads"][target] = d["title"]
        elif args.confirm_title:
            if p["main"] != tid or args.confirm_title != info["desired_title"]:
                sys.exit("not current main or unexpected title")
            if p.get("main_title") == args.confirm_title and p["threads"].get(tid) == args.confirm_title:
                print(json.dumps(dict(role="main_control", confirmed=True, changed=False)))
                return
            p["main_title"] = args.confirm_title
            p["threads"][tid] = args.confirm_title
        else:
            p["main"] = tid if args.bind else None
            if args.bind:
                p["threads"].setdefault(tid, "")
        with tempfile.NamedTemporaryFile("w", dir=HERE, delete=False) as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
        os.replace(f.name, REGISTRY)
    role = "main_control" if p["main"] == tid else "execution" if tid in p["threads"] else "unconfigured"
    if args.list and role!="main_control":
        sys.exit("not current main")
    if role == "execution":
        release = json.loads((HERE / "release.json").read_text())
        for name in ("EXECUTION.md", "receipt.py", "access.py", "browser.py", "speed.py", "triggers.py", "continuity.py", "staffing.py", "boundaries.py", "unsent.py", "handoff.py", "model_policy.py"):
            if hashlib.sha256((HERE / name).read_bytes()).hexdigest() != release[name]:
                raise ValueError("inconsistent " + name)
        info["execution_guide"] = (HERE / "EXECUTION.md").read_text()
    if role != "unconfigured":
        grant = HERE / "grant.py"
        release = json.loads((HERE / "release.json").read_text())
        if hashlib.sha256(grant.read_bytes()).hexdigest() != release["grant.py"]:
            raise ValueError("inconsistent grant.py")
        h = runpy.run_path(str(HERE / "handoff.py"))
        info["delegationSpeed"] = h["SPEED"]["preference"](h)
        info["standingGrant"] = runpy.run_path(str(grant))["status"](p.get("project_id"))
    if args.native_project:
        if (role == "unconfigured" or not p["main"]
                or project_root(Path.cwd()) != Path(p["root"]).resolve()):
            sys.exit("unverified local membership")
        handoff = runpy.run_path(str(HERE / "handoff.py"))
        try:
            child = tid if role == "execution" else None
            native = handoff["ACCESS"]["local_project"](p,child=child,since_ms=0,
                    protocol=bool(child and handoff["created_here"](p,child)))
            print(json.dumps(dict(projectId=p["project_id"], nativeProject=native), ensure_ascii=False))
        except handoff["ERRORS"] as exc:
            print(json.dumps(dict(nativeProject=None, reason=str(exc)), ensure_ascii=False))
        return
    if role == "main_control":
        receipts = runpy.run_path(str(HERE / "receipt.py"))
        if args.list:
            try:
                info["nativeProject"] = receipts["HANDOFF"]["ACCESS"]["local_project"](p)
            except receipts["HANDOFF"]["ERRORS"] as exc:
                info["nativeProjectError"] = str(exc)
        try:
            if not args.list and not args.section:
                inbox = receipts["inbox"](p, args.close)
                info["pendingReceipts"] = inbox if args.pending else receipts["compact"](inbox)
        except receipts["HANDOFF"]["ERRORS"]:
            info["pendingReceiptsError"] = "待报记录读取失败，需按原单核对"
    if args.pending or args.close is not None:
        if role != "main_control":
            sys.exit("not current main")
        answer = {k:v for k,v in info.items() if k.startswith("pendingReceipts")}
        if args.close is not None:
            answer.update(action="release", wait=False, scheduleConfirmed=False,
                          notice="核对本次待报后立即结束本轮。收尾不代表定时成功，只有独立定时核验结果可作依据。")
        print(json.dumps(answer,ensure_ascii=False))
        return
    sections=info.pop("_sections",{})
    if args.section:
        if role != "main_control":
            sys.exit("not current main")
        print(sections[args.section])
        return
    if args.list:
        info={k:v for k,v in info.items() if k in ("release_version","nativeProject","nativeProjectError")}
    out = {k: v for k, v in p.items() if k != "threads" or args.list}
    print(json.dumps(dict(out, role=role, **info), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(json.dumps(dict(role="unconfigured", load_error=str(error))))
        sys.exit(1)
