"""Render versioned titles and lock rule content before any host is changed."""
import argparse
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "dayan-release.json"
# Legacy titles in compatibility examples stay untouched.
STAMP = re.compile(r"(🧭 [^\n`｜]{1,60}｜大衍|大衍 |Dayan |大衍(?=\d+(?:\.\d+)?(?:/主控|\+锁)))\d+(?:\.\d+)?")
VERSION = re.compile(r"[1-9]\d*\.(?:0|[1-9]\d*)")


def sources():
    for name in ("dsh", "dsh-anywhere", "codex-dayan", "claude-code", "t3-code"):
        for p in sorted((ROOT / name).rglob("*")):
            if p.suffix in (".md", ".rb", ".py"):
                yield p
    yield ROOT / "AGENTS.md"
    yield ROOT / "scripts/sync_codex.py"
    yield ROOT / "scripts/sync_gemini.py"
    yield ROOT / "scripts/sync_skills.sh"


def snapshot(version, write=False):
    digest = hashlib.sha256()
    for path in [*sources(), ROOT / "README.md"]:
        raw = path.read_text()
        rendered = STAMP.sub(lambda m: m[1] + version, raw) if path.suffix == ".md" else raw
        if raw != rendered:
            if not write:
                raise SystemExit(f"Title drift: {path}")
            path.write_text(rendered)
        if path != ROOT / "README.md":
            digest.update(str(path.relative_to(ROOT)).encode() + b"\0" + rendered.encode() + b"\0")
    if (ROOT / "dsh/SKILL.md").read_text().count(f"<!-- dayan-title: 🧭 <项目名>｜大衍{version} -->") != 1:
        raise SystemExit("Invalid title marker")
    return {"version": version, "digest": digest.hexdigest()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bump", choices=("minor", "major"))
    args = parser.parse_args()
    old = json.loads(LOCK.read_text())
    v = old["version"]
    if not VERSION.fullmatch(v):
        raise SystemExit("Invalid release number")
    if args.bump:
        major, minor = map(int, v.split("."))
        if snapshot(v) == old:
            print("No release changes", v)
            return
        v = f"{major+1}.0" if args.bump == "major" else f"{major}.{minor+1}"
        old = snapshot(v, write=True)
        LOCK.write_text(json.dumps(old, indent=2) + "\n")
    if snapshot(v) != old:
        raise SystemExit("Unversioned rule change: run python3 scripts/dayan_release.py --bump minor")
    installed = Path.home() / ".codex/skills/codex-dayan/release.json"
    if not args.bump and installed.is_file():
        live = json.loads(installed.read_text())
        if live.get("version") == v and live.get("digest") != old["digest"]:
            raise SystemExit("Already published with different content: " + v)
    print("Dayan", v, old["digest"])


if __name__ == "__main__":
    main()
