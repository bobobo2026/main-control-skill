"""Print the shared project entry path without creating or modifying it."""
import subprocess
import sys
from pathlib import Path


def locate(root):
    root = Path(root).resolve()
    try:
        result = subprocess.run(["git", "-C", str(root), "worktree", "list", "--porcelain", "-z"],
                                capture_output=True, check=True)
        root = Path(result.stdout.split(b"\0", 1)[0].decode()[len("worktree "):]).resolve()
    except (FileNotFoundError, subprocess.CalledProcessError):
        if any((p / ".git").exists() for p in (root, *root.parents)):
            raise
    choices = [root / name for name in ("PROJECT.md", "ops/ceo/PROJECT.md", "ops/ceo/truth-board.md")]
    return next((p for p in choices if p.is_file()), choices[1])


if __name__ == "__main__":
    print(locate(sys.argv[1]))
