"""Manage only the bounded T3/Antigravity Dayan block in ~/.gemini/AGENTS.md."""
from pathlib import Path
import os
import re
import shutil
import sys
import tempfile

START = "<!-- t3-dayan:start -->"
END = "<!-- t3-dayan:end -->"
START_RE = re.compile(rf"(?m)^{re.escape(START)}\r?$")
END_RE = re.compile(rf"(?m)^{re.escape(END)}\r?$")

source = Path(__file__).resolve().parents[1] / "t3-code/GLOBAL_AGENTS.template.md"
home = Path.home() / ".gemini"
agents = home / "AGENTS.md"

if home.is_symlink():
    sys.exit("Refusing symlinked ~/.gemini directory")
if agents.is_symlink() or (agents.exists() and not agents.is_file()):
    sys.exit("Refusing symlinked or non-file Gemini AGENTS.md")

old = agents.read_bytes().decode("utf-8") if agents.exists() else ""
body = source.read_text(encoding="utf-8").strip()
if START_RE.search(body) or END_RE.search(body):
    sys.exit("Template must not contain standalone managed block markers")
block = f"{START}\n{body}\n{END}"

starts = list(START_RE.finditer(old))
ends = list(END_RE.finditer(old))
if starts or ends:
    if len(starts) != 1 or len(ends) != 1 or starts[0].start() >= ends[0].start():
        sys.exit("Invalid managed Gemini AGENTS block")
    new = old[:starts[0].start()] + block + old[ends[0].end():]
    if not new.endswith("\n"):
        new += "\n"
elif old.strip():
    new = old.rstrip("\n") + "\n\n" + block + "\n"
else:
    new = block + "\n"

content = new.encode("utf-8")
if agents.exists() and agents.read_bytes() == content:
    sys.exit(0)

if sys.argv[1] != "--apply":
    sys.exit("Gemini global AGENTS drift: " + str(agents))

agents.parent.mkdir(parents=True, exist_ok=True)
if agents.exists():
    backup = Path(sys.argv[2]) / "gemini-entry" / "AGENTS.md"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(agents, backup)
    print("Backup:", backup)

with tempfile.NamedTemporaryFile(dir=agents.parent, delete=False) as f:
    f.write(content)
os.chmod(f.name, 0o644)
os.replace(f.name, agents)
print("[SYNC]", source, "->", agents)
