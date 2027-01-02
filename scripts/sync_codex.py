"""Manage only the Codex adapter and its bounded instructions block."""
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile

source = Path(__file__).resolve().parents[1] / "codex-dayan"
home = Path.home() / ".codex"
adapter = home / "skills/codex-dayan"
if adapter.is_symlink():
    sys.exit("Refusing symlinked Codex adapter")
agents = home / "AGENTS.md"
if agents.is_symlink():
    sys.exit("Refusing symlinked AGENTS.md")
old = agents.read_bytes().decode() if agents.exists() else ""
block = (source / "AGENTS.fragment.md").read_text().strip()
start, end = block.splitlines()[0], block.splitlines()[-1]
if start in old or end in old:
    if old.count(start) != 1 or old.count(end) != 1 or old.index(start) >= old.index(end):
        sys.exit("Invalid managed block")
    new = old[:old.index(start)] + block + old[old.index(end)+len(end):]
else:
    legacy = re.search(r"(?m)^## Codex 大衍项目（限已迁移的 T3 会话）\r?\n\s*在带有 T3 Code 迁移记录的会话、[^\n]*?其他会话不受影响。", old)
    if not legacy and "## Codex 大衍项目" in old:
        sys.exit("Ambiguous legacy instructions")
    new = old[:legacy.start()] + block + old[legacy.end():] if legacy else old.rstrip("\n") + "\n\n" + block + "\n"
updates = {adapter / name: (source / name).read_bytes() for name in ("role.py", "SKILL.md", "delivery.py", "EXECUTION.md", "receipt.py", "dispatch.py", "grant.py", "model_policy.py", "guard.py", "access.py", "browser.py", "speed.py", "triggers.py", "continuity.py", "staffing.py", "boundaries.py", "unsent.py", "handoff.py", "app_server.py")}
updates[agents] = new.encode()
updates[adapter / "release.json"] = json.dumps({
    **json.loads((source.parent / "dayan-release.json").read_text()),
    **{name: hashlib.sha256(updates[adapter / name]).hexdigest() for name in ("EXECUTION.md", "receipt.py", "dispatch.py", "grant.py", "model_policy.py", "guard.py", "access.py", "browser.py", "speed.py", "triggers.py", "continuity.py", "staffing.py", "boundaries.py", "unsent.py", "handoff.py", "app_server.py")},
    "adapter": hashlib.sha256(updates[adapter / "SKILL.md"]).hexdigest(),
    "rules": hashlib.sha256((source.parent / "dsh/SKILL.md").read_bytes()).hexdigest()
}).encode()
for path in updates:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        sys.exit("Invalid Codex target: " + str(path))
for path, content in updates.items():
    if path.is_symlink():
        sys.exit("Refusing symlink: " + str(path))
    if path.exists() and path.read_bytes() == content:
        continue
    if sys.argv[1] != "--apply":
        sys.exit("Codex drift: " + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = Path(sys.argv[2]) / "codex-entry" / path.relative_to(home)
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        print("Backup:", backup)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(content)
    os.replace(f.name, path)
