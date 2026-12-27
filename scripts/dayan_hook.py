"""Opt-in user hook registration only. No trust writes, no changes to other hooks."""
import argparse
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile

parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=("install", "check", "remove"))
mode = parser.parse_args().mode
home = Path.home()/".codex"
path = home/"hooks.json"
guard = home/"skills/codex-dayan/guard.py"
if path.is_symlink() or home.is_symlink():
    sys.exit("Refusing symlink")
if mode == "install" and guard.read_bytes() != (Path(__file__).resolve().parents[1]/"codex-dayan/guard.py").read_bytes():
    sys.exit("Sync skills first")
before = path.read_bytes() if path.exists() else None
doc = json.loads(before) if before is not None else {}
groups = doc.setdefault("hooks", {}).setdefault("PreToolUse", [])
command = "python3 -I " + shlex.quote(str(guard))
item = dict(matcher=".*", hooks=[dict(type="command", command=command, timeout=5)])
if mode == "check":
    if groups.count(item) != 1:
        sys.exit("Missing or duplicate guard")
    print("Registered. Check host trust separately.")
    sys.exit(0)
if mode == "install" and item not in groups:
    groups.append(item)
elif mode == "remove" and item in groups:
    groups.remove(item)
else:
    sys.exit(0)
with tempfile.NamedTemporaryFile("w", dir=home, delete=False) as f:
    json.dump(doc, f, ensure_ascii=False, indent=2)
    f.flush()
    os.fsync(f.fileno())
if (path.read_bytes() if path.exists() else None) != before:
    Path(f.name).unlink()
    sys.exit("Concurrent change")
os.replace(f.name, path)
