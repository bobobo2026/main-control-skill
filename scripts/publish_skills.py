"""Finalize a maintainer release. No network on import, install or local checks."""
import ast
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import tempfile

from dayan_release import STAMP, VERSION, snapshot

OWNER = "bobobo2026"
URL = f"https://github.com/{OWNER}/main-control-skill.git"
MANIFEST = "dayan-release.json"
DIAGRAM = "docs/assets/dayan.svg"
# Review additions to the export surface explicitly. No directories or wildcards.
FILES = frozenset("""
AGENTS.md
README.md
claude-code/MAIN_CONTROL.template.md
claude-code/SKILL.md
codex-dayan/AGENTS.fragment.md
codex-dayan/EXECUTION.md
codex-dayan/SKILL.md
codex-dayan/access.py
codex-dayan/app_server.py
codex-dayan/browser.py
codex-dayan/delivery.py
codex-dayan/dispatch.py
codex-dayan/grant.py
codex-dayan/guard.py
codex-dayan/handoff.py
codex-dayan/model_policy.py
codex-dayan/receipt.py
codex-dayan/role.py
codex-dayan/speed.py
codex-dayan/triggers.py
codex-dayan/continuity.py
codex-dayan/staffing.py
codex-dayan/boundaries.py
codex-dayan/unsent.py
dayan-release.json
docs/assets/dayan.svg
dsh-anywhere/SKILL.md
dsh/SKILL.md
dsh/references/ceo-ledger-templates.md
dsh/references/ceo-task-board.md
dsh/references/executive-ceo-rsi.md
dsh/references/project-memory.md
dsh/scripts/ceo_gate.py
dsh/scripts/ceo_progress_calc.py
dsh/scripts/dsh_session_tail.py
dsh/scripts/main_control_role.rb
dsh/scripts/project_memory.py
dsh/scripts/register_main_control.rb
dsh/scripts/worktree_preflight.rb
scripts/dayan_hook.py
scripts/dayan_release.py
scripts/publish_skills.py
scripts/sync_codex.py
scripts/sync_gemini.py
scripts/sync_skills.sh
scripts/test_app_server.py
scripts/test_nullable_main.py
scripts/test_codex.py
scripts/test_controller.py
scripts/test_speed.py
scripts/test_continuity.py
scripts/test_staffing.py
scripts/test_legacy_orders.py
scripts/test_unsent.py
scripts/test_grant.py
scripts/test_handoff.py
scripts/test_main_control.rb
scripts/test_publication.py
scripts/test_reporting.py
scripts/test_routing.py
t3-code/GLOBAL_AGENTS.template.md
t3-code/OPENING_PROMPT.template.md
t3-code/PROJECT_AGENTS_GATE.template.md
""".split())


class Refused(RuntimeError):
    pass


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(root, *cmd, home=None, capture=True, trim=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="/usr/bin/false",
               SSH_ASKPASS="/usr/bin/false", GH_PROMPT_DISABLED="1", GCM_INTERACTIVE="never",
               BROWSER="/usr/bin/false", GH_BROWSER="/usr/bin/false", GH_NO_UPDATE_NOTIFIER="1")
    if home:
        env["HOME"] = str(home)
    result = subprocess.run(cmd, cwd=root, env=env, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    value = result.stdout or ""
    return value.strip() if trim else value


def git(root, *args):
    return run(root, "git", *args)


def save(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def private(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_uid == os.getuid()
            and not path.stat().st_mode & 0o077, "Missing or unsafe maintainer file: " + path.name)
    return json.loads(path.read_text())


def authority(root, folder):
    # A Git clone, linked checkout, another user or a copied policy is not authorized.
    require(folder == root / ".git/dayan-publication" and folder.resolve() == folder
            and folder.is_dir() and folder.stat().st_uid == os.getuid()
            and not folder.stat().st_mode & 0o077, "No local maintainer authorization")
    policy = private(folder / "authorization.json")
    require(policy.get("enabled") is True and policy.get("origin") == URL
            and policy.get("root") == str(root) and policy.get("host") == platform.node()
            and policy.get("uid") == os.getuid() and policy.get("home") == str(Path.home())
            and policy.get("evidence"),
            "Publication revoked or outside authorized scope")
    # A one-release public-tree review is local to this maintainer checkout.
    # It can only narrow an existing grant. Include it in the pre-push recheck.
    review = folder / "home-redactions.json"
    require("redactions" not in policy, "Unexpected embedded review")
    if review.exists() or review.is_symlink():
        policy["redactions"] = private(review)
    return policy


# Reject rather than silently mask code, credentials or runtime artifacts.
RISK = re.compile(
    r"(?i)-----BEGIN [^-\n]*PRIVATE KEY|(?:github_pat_|gh[pousr]_|xox[baprs]-|sk-|AKIA|ASIA|AIza|glpat-|ya29\.)[\w-]{10,}"
    r"|(?:bearer|basic)\s+[\w+/=.-]{12,}|eyJ[\w-]+\.[\w-]+\.[\w-]+"
    r"|(?:secret|token|password|passwd|api[_-]?key|cookie|authorization|凭证|密码|密钥)['\"]?\s*[:=：](?!\s*event_token\()\s*['\"]?[^\s'\";,]{6,}"
    r"|(?:https?|ssh)://[^\s/@]+@|[?&](?:key|auth|token|signature)="
    r"|/(?:Users|home|Volumes|private/var|private/tmp|tmp|root|var/folders)/|[A-Z]:[\\/]Users[\\/]"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)|(?:\d{1,3}\.){3}\d{1,3}"
    r"|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|\b[0-9a-f]{32,}\b"
    r"|[a-z0-9+_=]{44,}|(?:codex|t3)://threads/[a-f0-9]{6,}"
    r"|(?<!\w)T-\d{6}-\d+|[\x00-\x08\u200b-\u200f\u202a-\u202e\ufeff]"
)


# Exact false positives only: SQL column equality and long test identifiers.
# Still check the deny list, and rescan the entire line on any change.
REVIEWED_LINES = {
    "codex-dayan/receipt.py": {
        '        LEFT JOIN reports r ON r.task=n.request AND r.event=n.event AND r.token' '=n.token',
    },
    "scripts/test_staffing.py": {
        '    def test_content_restriction_' 'preserves_incumbent(self):',
        '    def test_exclusive_owner_conflict_' 'holds_before_speed(self):',
    },
}


def safe_text(name, text, denied):
    for n, line in enumerate(text.splitlines(), 1):
        # Exact synthetic samples used in offline tests and templates.
        check = "" if line in REVIEWED_LINES.get(name, ()) else line
        if name.startswith("scripts/test_") or name == "dsh/references/ceo-task-board.md":
            for fixture in ("test@" + "example.org", "11111111-2222-" + "3333-4444-555555555555",
                            "/Users" + "/demo/", "T-" + "261218-01", "T-" + "261218-02", "T-" + "000101-13"):
                check = check.replace(fixture, "")
        require(not RISK.search(check) and not any(s.casefold() in line.casefold() for s in denied),
                f"Review sensitive content at {name}:{n}")


def normalize(line):
    return STAMP.sub(lambda m: m[1] + "0.0", line)


def project(name, text, policy, version):
    # Per-file, exact reviewed lines only. A change to a private example stops export.
    rules = policy["lines"].get(name, {})
    if rules:
        require(name.endswith(".md") or name.startswith("scripts/test_"), "Code substitution refused")
        used = set()
        result = []
        for line in text.splitlines(keepends=True):
            key = digest((normalize(line) if name.endswith(".md") else line).encode())
            if key in rules:
                line = rules[key]
                if name.endswith(".md"):
                    line = STAMP.sub(lambda m: m[1] + version, line)
                used.add(key)
            # The approved fixture rename also covers its new session-mode assertion.
            elif (name == "scripts/test_codex.py" and version == "5.0"
                  and hashlib.sha256(line.encode()).digest().hex(":", 4) ==
                  "971ab954:73d6f109:6febf320:1a24b040:1ed44b30:56503d76:f2589863:f5d634e8"
                  and any("intervention = check([x], draft_case, draft_case)" in item
                          for item in result)):
                line = ('    assert check([dict(x,resultMode="session")],'
                        'draft_case,draft_case)["candidates"]==intervention\n')
            result.append(line)
        require(used == set(rules), "Review changed private lines in " + name)
        text = "".join(result)
    safe_text(name, text, policy["deny"])
    if name == DIAGRAM:
        actual = digest(text.encode())
        if actual != policy["diagram"]:
            review = policy.get("redactions", {})
            require(version == review.get("version") == "5.0" and review.get("diagram") == actual
                    and hashlib.sha256(text.encode()).digest().hex(":", 4) ==
                    "043d2ccf:895c7acc:290df4b5:3957aba9:32a83e35:52cdd675:eaab0abe:4af141ad", "Diagram needs review")
    if name == "README.md":
        require(f"]({DIAGRAM})" in text and f"大衍 {version}" in text, "Missing README title or diagram")
    return text


def clean_source(root):
    require(git(root, "branch", "--show-current") == "main"
            and not git(root, "status", "--porcelain", "--untracked-files=normal"),
            "Finalize from clean local main only")
    require(git(root, "remote", "get-url", "--all", "origin") == URL and
            git(root, "remote", "get-url", "--push", "--all", "origin") == URL,
            "Unexpected source remote")
    return git(root, "rev-parse", "HEAD")


def reviewed_labels(name, raw, counts, denied):
    # No replacement text from policy. Only approved literals in public prose
    # or whole, static title examples in the one inherited regression fixture.
    require(isinstance(counts, dict) and counts, "Missing label review")
    text = raw.decode()
    test = name == "t3-watchdog/test_watchdog.py"
    require(test or re.fullmatch(r"docs/(?:proposals|reports)/[\w.-]+\.md", name),
            "Invalid label scope")
    if test:
        before = ast.parse(text)
    keys = {digest(word.encode()): word for word in denied}
    require(set(counts) <= keys.keys(), "Unrecognized label review")
    for index, key in enumerate(sorted(counts), 1):
        word = keys[key]
        require(re.fullmatch(r"[\w.-]{2,64}", word) and type(counts[key]) is int
                and text.count(word) == counts[key] > 0, "Label count changed: " + name)
        alias = "示例项目" + str(index)
        require(alias not in text, "Ambiguous example label")
        if test:
            changed = 0
            for item in ast.walk(before):
                if (isinstance(item, ast.Constant) and isinstance(item.value, str)
                        and re.fullmatch(r"(?:🧠|⭐|🧭) " + re.escape(word)
                                         + r"｜(?:主控|大衍(?:\d+(?:\.\d+)?)?)", item.value)):
                    item.value = item.value.replace(word, alias)
                    changed += 1
            require(changed == counts[key], "Only static example titles may change")
        text = text.replace(word, alias)
    if test:
        require(ast.dump(ast.parse(text)) == ast.dump(before), "Unexpected test change")
    return text.encode()


def check_staged_labels(public, denied):
    # Read the index, not private working copies. Keep policy strings out of
    # subprocess arguments and error messages. Unknown formats fail closed.
    entries = run(public, "git", "ls-files", "--stage", "-z", trim=False)
    require(entries.endswith("\0"), "Incomplete public index")
    for entry in entries[:-1].split("\0"):
        meta, path = entry.split("\t", 1)
        mode, blob, stage = meta.split()
        require(mode in ("100644", "100755") and stage == "0", "Unexpected public entry")
        text = run(public, "git", "cat-file", "blob", blob, trim=False)
        folded = (path + "\n" + text).casefold()
        require(not re.search(r"(?i)(?:ou_|oc_|on_)[a-f0-9]{32}\b|mcp:launch:[a-f0-9]{32,}", folded),
                "Personal identifier in public tree")
        require("\0" not in text and not any(word.casefold() in folded for word in denied),
                "Review inherited private label or non-text public entry")


# One fixed set of already-public examples. Pin the entire set of (path,
# old public blob, sanitized SHA-256) before accepting any local review.
# A private review cannot authorize new code, paths or free-form output.
SAMPLE_SET = "84e146ee:ddac6dca:f931a32b:f29bdeae:74f4ecd6:9560c047:4001ac1c:a700ae1c"


def pinned_samples(review):
    rows = sorted((path, r.get("blob"), r.get("result"))
                  for path, r in review["files"].items() if isinstance(r, dict) and "samples" in r)
    if rows:
        raw = json.dumps(rows, separators=(",", ":")).encode()
        require(review["version"] == "5.0" and
                hashlib.sha256(raw).digest().hex(":", 4) == SAMPLE_SET,
                "Unreviewed example set")
    return {row[0] for row in rows}


def mask_samples(data, spans):
    text = data.decode()
    require(isinstance(spans, list) and spans, "Missing sample spans")
    limit = len(text)
    for span in reversed(spans):
        require(isinstance(span, list) and len(span) == 3, "Invalid sample span")
        start, end, alias = span
        require(type(start) is type(end) is int and 0 <= start < end <= limit
                and isinstance(alias, str) and alias and alias.isprintable(), "Invalid sample")
        text = text[:start] + alias + text[end:]
        limit = start
    return text.encode()


def inherited_docs(public, policy, version):
    """Edit only pinned, tracked public blobs, never files from the private checkout."""
    review = policy.get("redactions")
    if review is None:
        return set()
    require(isinstance(review, dict) and review.get("version") == version
            and isinstance(review.get("files"), dict) and review["files"],
            "Missing public document review")
    # An acknowledged push, including recovery from a lost reply, is idempotent.
    if git(public, "rev-parse", "HEAD^{tree}") == review.get("tree"):
        return set()
    require(git(public, "rev-parse", "HEAD") == review.get("base"), "Public review base changed")
    prefix = (policy["home"].rstrip("/") + "/").encode()
    require(len(prefix) > 2, "Invalid home prefix")
    samples = pinned_samples(review)
    changes = {}
    for name, rule in review["files"].items():
        require(isinstance(rule, dict) and name not in FILES
                and (name in samples or re.fullmatch(r"(?:[\w-]+/)+[\w.-]+\.md", name)
                     or name == "t3-watchdog/test_watchdog.py" and rule.get("labels")),
                "Invalid public document scope")
        dst = public / name
        require(dst.resolve() == dst and dst.is_file() and dst.stat().st_nlink == 1,
                "Expected regular public document")
        entry = git(public, "ls-tree", "HEAD", "--", name)
        require(rule.get("mode") in ("100644", "100755")
                and entry == f"{rule['mode']} blob {rule.get('blob')}\t{name}"
                and git(public, "hash-object", "--no-filters", "--", name) == rule["blob"],
                "Public document drift: " + name)
        data = dst.read_bytes()
        require(type(rule.get("count")) is int and data.count(prefix) == rule["count"]
                and (rule["count"] > 0 or rule.get("labels") or name in samples), "Home prefix count changed: " + name)
        if name.endswith(".py"):
            require(rule["count"] == 0, "No path substitution in tests")
        output = data.replace(b"file://" + prefix, b"file:///path/to/user-home/").replace(prefix, b"~/")
        if "labels" in rule:
            output = reviewed_labels(name, output, rule["labels"], policy["deny"])
        if name in samples:
            output = mask_samples(output, rule["samples"])
        require(digest(output) == rule.get("result"), "Unreviewed public document result: " + name)
        changes[name] = output
    for name, output in changes.items():
        (public / name).write_bytes(output)
    return set(changes)


def export(root, public, policy, version):
    # Read committed blobs, never the user's runtime, untracked files or working copies.
    managed = ("scripts/", "dsh/", "dsh-anywhere/", "t3-code/", "codex-dayan/", "claude-code/")
    paths = git(root, "ls-tree", "-r", "--name-only", "HEAD", "--", *managed).splitlines()
    require(set(paths) <= FILES, "Unreviewed file in Skills or release tooling")
    require(not git(public, "status", "--porcelain", "--untracked-files=all"), "Dirty public checkout")
    inherited = inherited_docs(public, policy, version)
    for name in sorted(FILES - {MANIFEST}):
        mode = git(root, "ls-tree", "HEAD", "--", name).split(" ")[0]
        require(mode in ("100644", "100755"), "Expected tracked regular file: " + name)
        dst = public / name
        require(dst.resolve() == dst, "Refusing symbolic link")
        dst.parent.mkdir(parents=True, exist_ok=True)
        data = run(root, "git", "show", "HEAD:" + name, trim=False)
        output = project(name, data, policy, version)
        dst.write_text(output)
        dst.chmod(int(mode, 8) & 0o777)
    manifest = snapshot(version, root=public)
    (public / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
    allowed = FILES | inherited
    git(public, "add", "--", *sorted(allowed))
    git(public, "diff", "--cached", "--check")
    changed = set(git(public, "diff", "--cached", "--name-only").splitlines())
    require(inherited <= changed <= allowed, "Unexpected staged files")
    # Scan the entire staged tree, including unchanged inherited files. Keep the
    # existing strict per-line checks on every managed file.
    found = subprocess.run(["git", "grep", "--cached", "-F", "-q", "-e", policy["home"], "--"],
                           cwd=public, env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")})
    require(found.returncode == 1, "Local home in public tree or incomplete scan")
    check_staged_labels(public, [policy["home"], *policy["deny"]])
    if "redactions" in policy:
        require(git(public, "write-tree") == policy["redactions"].get("tree"),
                "Public tree differs from review")
    return manifest


def acceptance(root, home=None):
    run(root, "scripts/sync_skills.sh", "--apply", home=home, capture=False)
    run(root, "scripts/sync_skills.sh", "--check", home=home, capture=False)
    run(root, "ruby", "scripts/test_main_control.rb", "--check-runtime", home=home, capture=False)

class GitHub:
    def identity(self, root):
        login = run(root, "gh", "api", "--hostname", "github.com", "user", "--jq", ".login")
        require(login == OWNER, "Wrong GitHub account")
        email = git(root, "config", "user.email")
        require(re.fullmatch(r"\d+\+" + OWNER + r"@users\.noreply\.github\.com", email),
                "Use the maintainer's GitHub no-reply identity")
        return OWNER, email

    def clone(self, path):
        git(path.parent, "clone", "--quiet", "--single-branch", "--branch", "main",
            "--no-tags", "--depth", "1", URL, str(path))
        require(git(path, "remote", "get-url", "--push", "--all", "origin") == URL
                and git(path, "remote", "get-url", "--all", "origin") == URL, "URL rewrite refused")

    def push(self, public, sha):
        git(public, "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
            "-c", "push.followTags=false", "push", "--no-follow-tags", "--recurse-submodules=no",
            "origin", sha + ":refs/heads/main")


def verify(path, receipt):
    require(git(path, "rev-parse", "HEAD") == receipt["sha"]
            and git(path, "rev-parse", "HEAD^{tree}") == receipt["tree"]
            and not git(path, "status", "--porcelain"), "Unexpected remote main or tree")
    manifest = json.loads((path / MANIFEST).read_text())
    require(manifest == receipt["manifest"] == snapshot(manifest["version"], root=path),
            "Remote version or public digest mismatch")
    for name in ("README.md", DIAGRAM):
        if name in receipt:
            require(digest((path / name).read_bytes()) == receipt[name], "Remote mismatch: " + name)


def publish(root, folder, local, remote, check):
    policy = authority(root, folder)
    data = private(folder / "state.json")
    src = clean_source(root)
    version = local["version"]
    require(snapshot(version, root=root) == local == json.loads((root / MANIFEST).read_text()),
            "Stale candidate")
    check(root)
    require(authority(root, folder) == policy and clean_source(root) == src, "Source or consent changed")
    print("LOCAL_VERIFIED", version, src, flush=True)
    if remote is None:
        # Explicit terminal stage. No transport, export, queue or state write.
        print("LOCAL_ONLY_COMPLETE", version, flush=True)
        return
    identity = remote.identity(root)
    with tempfile.TemporaryDirectory(prefix="dayan-public-") as tmp:
        base = Path(tmp).resolve()
        public = base / "public"
        remote.clone(public)
        head = git(public, "rev-parse", "HEAD")
        # Recover an accepted push whose acknowledgement/readback was lost.
        if head == data.get("pending", {}).get("sha"):
            verify(public, data["pending"])
            data = {"verified": data["pending"]}
            save(folder / "state.json", data)
        previous = data["verified"]
        require(head == previous["sha"], "Public main advanced independently; review before publishing")
        verify(public, previous)
        git(root, "merge-base", "--is-ancestor", previous["source"], src)
        prior = previous["manifest"]["version"]
        require(VERSION.fullmatch(version) and tuple(map(int, version.split("."))) >=
                tuple(map(int, prior.split("."))), "Version rollback refused")
        manifest = export(root, public, policy, version)
        tree = git(public, "write-tree")
        if tree == previous["tree"]:
            print("GITHUB_VERIFIED", version, head, "unchanged")
            return
        require(version != prior, "Version already published with different content")
        home = base / "empty-home"
        home.mkdir()
        check(public, home)
        require(git(public, "write-tree") == tree, "Staged release changed during tests")
        git(public, "diff", "--exit-code", "--quiet")
        name, email = identity
        git(public, "-c", "user.name=" + name, "-c", "user.email=" + email,
            "commit", "--quiet", "-m", "Release Dayan " + version + " Skills")
        sha = git(public, "rev-parse", "HEAD")
        candidate = dict(source=src, sha=sha, manifest=manifest, tree=tree)
        for path in ("README.md", DIAGRAM):
            candidate[path] = digest((public / path).read_bytes())
        verify(public, candidate)
        require(git(public, "rev-list", "--parents", "-1", "HEAD") == sha + " " + head,
                "Expected one public commit on reviewed base")
        data["pending"] = candidate
        save(folder / "state.json", data)
        require(remote.identity(root) == identity and clean_source(root) == src
                and authority(root, folder) == policy, "Source, identity or consent changed before push")
        remote.push(public, sha)
        readback = base / "readback"
        remote.clone(readback)
        verify(readback, candidate)
        save(folder / "state.json", {"verified": candidate})
        print("GITHUB_VERIFIED", version, sha, manifest["digest"])


def guard_upgrade(root, candidate, installed):
    """Ordinary sync is always local. A maintainer version transition must use finalize."""
    if installed == candidate:
        return
    folder = root / ".git/dayan-publication"
    policy = private(folder / "authorization.json")
    if not policy.get("enabled") or policy.get("home") != str(Path.home()):
        return
    authority(root, folder)
    try:
        with (folder / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return  # finalize holds this checkout's lock throughout its acceptance
    raise SystemExit("Maintainer version change: use scripts/sync_skills.sh --release")


def finalize(root, local, *, local_only=False):
    folder = root / ".git/dayan-publication"
    try:
        authority(root, folder)
        with (folder / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            publish(root, folder, local, None if local_only else GitHub(), acceptance)
    except (Refused, OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        label = "LOCAL_UNVERIFIED" if local_only else "GITHUB_UNVERIFIED"
        raise SystemExit(f"{label}: {exc}") from exc
