"""Resolve the current Codex thread. A normal invocation never writes."""
import argparse
import hashlib
import fcntl
import json
import os
import re
import sys
import tempfile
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


def load_rules(project):
    adapter = (HERE / "SKILL.md").read_text()
    rules = (HERE.parent / "dsh-main-control/SKILL.md").read_text()
    hashes = json.loads((HERE / "release.json").read_text())
    for name, body in (("adapter", adapter), ("rules", rules)):
        if hashlib.sha256(body.encode()).hexdigest() != hashes[name]:
            raise ValueError("inconsistent " + name)
    marker = re.search(r"^<!-- dayan-title: (.+<项目名>.+) -->$", rules, re.M)
    if not marker or not adapter.strip() or not rules.rstrip().endswith("<!-- dayan:end -->"):
        raise ValueError("incomplete Dayan rules")
    old = project.get("main_title") or ""
    # Temporary migration badges are not part of the project display name.
    badge = r"(?:【升级中】|\[升级中\]|（升级中）|\(升级中\)|升级中)"
    old = re.sub(rf"^\s*{badge}\s*|\s*{badge}\s*$", "", old)
    old = re.sub(rf"^([🧭🧠⭐])\s*{badge}\s*", r"\1 ", old)
    match = re.fullmatch(r"(?:🧠|🧭|⭐(?:\s*👑)?)\s*(.+?)\s*[｜|]\s*(?:大衍\d*|主控)", old)
    name = match[1] if match else project["project"]
    return dict(adapter=adapter, rules=rules,
                desired_title=marker[1].replace("<项目名>", name))


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    for flag in ("list", "bind", "unbind"):
        group.add_argument("--" + flag, action="store_true")
    group.add_argument("--confirm-title")
    args = parser.parse_args()
    tid = os.getenv("CODEX_THREAD_ID")
    if not tid:
        sys.exit("No CODEX_THREAD_ID")
    if args.bind or args.unbind or args.confirm_title:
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
        if args.bind or args.unbind or args.confirm_title:
            sys.exit("ambiguous or missing project")
        print('{"role":"unconfigured"}')
        return
    p = found[0]
    info = {}
    if args.bind or (p["main"] == tid and not args.unbind):
        info = load_rules(p)
    if args.bind or args.unbind or args.confirm_title:
        if args.unbind and p["main"] != tid:
            sys.exit("not current main")
        if args.confirm_title:
            if p["main"] != tid or args.confirm_title != info["desired_title"]:
                sys.exit("not current main or unexpected title")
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
    out = {k: v for k, v in p.items() if k != "threads" or args.list}
    print(json.dumps(dict(out, role=role, **info), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps(dict(role="unconfigured", load_error=str(error))))
        sys.exit(1)
