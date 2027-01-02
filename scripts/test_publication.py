"""Offline, real Git repositories. Never contacts GitHub or a user installation."""
import contextlib
import io
import json
from pathlib import Path
import os
import platform
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import publish_skills as pub
from dayan_release import snapshot

SKILL = "dsh/SKILL.md"
TEST_FILES = {SKILL, "AGENTS.md", "README.md", pub.DIAGRAM, pub.MANIFEST,
              "scripts/sync_codex.py", "scripts/sync_gemini.py", "scripts/sync_skills.sh"}


def commit(root, message):
    pub.git(root, "add", ".")
    pub.git(root, "-c", "user.name=fixture", "-c", "user.email=test@example.org",
            "commit", "-qm", message)
    return pub.git(root, "rev-parse", "HEAD")


class LocalTransport:
    def __init__(self, repo):
        self.repo = repo
        self.attempts = 0
        self.lose_response = False

    def identity(self, root):
        return "fixture", "test@example.org"

    def clone(self, path):
        pub.git(path.parent, "clone", "--quiet", "--depth", "1", "--no-tags",
                "--branch", "main", self.repo.as_uri(), str(path))

    def push(self, public, sha):
        self.attempts += 1
        pub.git(public, "push", "--quiet", "origin", sha + ":refs/heads/main")
        if self.lose_response:
            raise OSError("lost acknowledgement")


class Publication(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "source"
        self.remote = LocalTransport(base / "remote.git")
        self.folder = self.root / ".git/dayan-publication"
        self.auth = self.folder / "authorization.json"
        self.public = base / "approved"
        self.checks = []
        for repo in (self.root, self.public):
            pub.git(base, "init", "-q", "-b", "main", str(repo))
            for path in TEST_FILES:
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text("safe\n")
            self.write_release(repo, "1.0")
        pub.git(self.root, "remote", "add", "origin", pub.URL)
        (self.root / "private-note").write_text("not part of the release")
        base_source = commit(self.root, "internal history")
        manifest = json.loads((self.public / pub.MANIFEST).read_text())
        base_public = commit(self.public, "approved release")
        pub.git(base, "clone", "--quiet", "--bare", str(self.public), str(self.remote.repo))
        self.folder.mkdir(mode=0o700)
        self.policy = dict(enabled=True, host=platform.node(), uid=os.getuid(), home=str(Path.home()),
                           origin=pub.URL, root=str(self.root), evidence="offline fixture",
                           lines={"AGENTS.md": {pub.digest(b"private example\n"): "generic\n"}},
                           deny=["private example"], diagram=pub.digest(b"safe\n"))
        pub.save(self.auth, self.policy)
        pub.save(self.folder / "state.json", {"verified": dict(
            source=base_source, sha=base_public, manifest=manifest,
            tree=pub.git(self.public, "rev-parse", "HEAD^{tree}"))})
        (self.root / "AGENTS.md").write_text("private example\n")
        self.local = self.write_release(self.root, "1.1")
        commit(self.root, "private source")
        files = patch.object(pub, "FILES", TEST_FILES)
        files.start()
        self.addCleanup(files.stop)

    def write_release(self, repo, version):
        (repo / SKILL).write_text(f"<!-- dayan-title: 🧭 <项目名>｜大衍{version} -->\n")
        (repo / "README.md").write_text(f"大衍 {version} ![demo]({pub.DIAGRAM})\n")
        doc = snapshot(version, root=repo)
        (repo / pub.MANIFEST).write_text(json.dumps(doc))
        return doc

    def check(self, root, home=None):
        self.checks.append("public" if home else "local")

    def release(self, check=None):
        with patch.object(pub, "GitHub", return_value=self.remote), \
                patch.object(pub, "acceptance", side_effect=check or self.check), \
                contextlib.redirect_stdout(io.StringIO()) as log:
            pub.finalize(self.root, self.local)
        self.assertIn("GITHUB_VERIFIED", log.getvalue())
        return log.getvalue()

    def review_docs(self, extra=False):
        name = "docs/legacy.md"
        self.review = self.folder / "home-redactions.json"
        fake_home = self.root.parent / "example-user"
        home_mock = patch.object(Path, "home", return_value=fake_home)
        home_mock.start()
        self.addCleanup(home_mock.stop)
        self.policy["home"] = home = str(fake_home)
        pub.save(self.auth, self.policy)
        original = f"see {home}/guide\nfile://{home}/index.html\n"
        expected = b"see ~/guide\nfile:///path/to/user-home/index.html\n"
        dst = self.public / name
        dst.write_text(original)
        dst.chmod(0o755)
        (self.public / "untouched").write_text(original if extra else "safe")
        (self.root / name).write_text("private draft, do not export")
        commit(self.root, "private document")
        base = commit(self.public, "public baseline")
        pub.git(self.public, "push", "-q", str(self.remote.repo), "main")
        state = pub.private(self.folder / "state.json")
        state["verified"].update(sha=base, tree=pub.git(self.public, "rev-parse", "HEAD^{tree}"))
        pub.save(self.folder / "state.json", state)
        # Construct the expected complete tree independently of the exporter.
        for path in ("README.md", SKILL):
            (self.public / path).write_bytes((self.root / path).read_bytes())
        (self.public / "AGENTS.md").write_text("generic\n")
        (self.public / pub.MANIFEST).write_text(json.dumps(snapshot("1.1", root=self.public), indent=2)+"\n")
        dst.write_bytes(expected)
        pub.git(self.public, "add", ".")
        rule = dict(blob=pub.git(self.public, "rev-parse", "HEAD:"+name), mode="100755",
                    count=2, result=pub.digest(expected))
        self.plan = dict(files={name:rule}, version="1.1", base=base, tree=pub.git(self.public, "write-tree"))
        pub.save(self.review, self.plan)
        return name

    def test_public_blob_only(self):
        name = self.review_docs()
        self.release()
        self.assertIn("unchanged", self.release())
        self.assertEqual(self.remote.attempts, 1)
        self.assertEqual(pub.git(self.remote.repo, "rev-parse", "main^{tree}"), self.plan["tree"])
        self.assertEqual(pub.git(self.remote.repo, "show", "main:"+name),
                         "see ~/guide\nfile:///path/to/user-home/index.html")
        self.assertEqual(pub.git(self.remote.repo, "show", "main:untouched"), "safe")

    def test_review_drift(self):
        name = self.review_docs()
        rule = self.plan["files"][name]
        for patch_data in (dict(base="stale"), dict(version="1.2"), dict(tree="other"),
                           dict(files={"../outside.md":rule}), dict(files={SKILL:rule}),
                           dict(files={name:dict(rule,blob="drift")}),
                           dict(files={name:dict(rule,count=1)}),
                           dict(files={name:dict(rule,mode="100644")}),
                           dict(files={name:dict(rule,result="different")})):
            with self.subTest(fields=patch_data):
                pub.save(self.review, dict(self.plan, **patch_data))
                with self.assertRaises(SystemExit):
                    self.release()
        self.assertEqual(self.remote.attempts, 0)

    def test_unreviewed_home(self):
        self.review_docs(extra=True)
        with self.assertRaisesRegex(SystemExit, "Local home in public tree"):
            self.release()
        self.assertEqual(self.remote.attempts, 0)

    def test_review_withdrawn(self):
        self.review_docs()
        def withdraw(root, home=None):
            if home:
                self.review.unlink()
        with self.assertRaisesRegex(SystemExit, "consent changed"):
            self.release(withdraw)
        self.assertEqual(self.remote.attempts, 0)

    def test_acceptance_push_and_idempotence(self):
        self.release()
        self.assertEqual(self.checks, ["local", "public"])
        self.assertIn("unchanged", self.release())
        self.assertEqual(self.remote.attempts, 1)
        repo = self.remote.repo
        self.assertEqual(pub.git(repo, "rev-list", "--count", "main"), "2")
        self.assertEqual(pub.git(repo, "show", "main:AGENTS.md"), "generic")
        self.assertNotIn("private", pub.git(repo, "log", "--format=%s", "--name-only"))
        self.assertNotEqual(json.loads(pub.git(repo, "show", "main:" + pub.MANIFEST)),
                            self.local)

    def test_local_only_acceptance(self):
        state = self.folder / "state.json"
        before = state.read_bytes()

        def local(root, home=None):
            self.assertEqual(root, self.root)
            self.assertIsNone(home)
            pub.guard_upgrade(root, "1.1", "1.0")
            self.check(root)

        with patch.object(pub, "GitHub", side_effect=AssertionError("transport constructed")), \
                patch.object(pub, "export", side_effect=AssertionError("unexpected export")), \
                patch.object(pub, "save", side_effect=AssertionError("state write")), \
                patch.object(pub, "acceptance", side_effect=local), \
                contextlib.redirect_stdout(io.StringIO()) as log:
            pub.finalize(self.root, self.local, local_only=True)
            self.assertIn("LOCAL_ONLY_COMPLETE", log.getvalue())
            self.assertNotIn("GITHUB_VERIFIED", log.getvalue())
            self.assertEqual(self.checks, ["local"])
            with self.assertRaisesRegex(SystemExit, "Stale candidate"):
                pub.finalize(self.root, dict(self.local, digest="drift"), local_only=True)
            with patch.object(pub, "acceptance", side_effect=OSError("local check failed")):
                with self.assertRaisesRegex(SystemExit, "LOCAL_UNVERIFIED"):
                    pub.finalize(self.root, self.local, local_only=True)
            self.policy["enabled"] = False
            self.auth.write_text(json.dumps(self.policy))
            with self.assertRaisesRegex(SystemExit, "revoked"):
                pub.finalize(self.root, self.local, local_only=True)
        self.assertEqual(state.read_bytes(), before)
        self.assertEqual(self.remote.attempts, 0)

    def test_maintainer_upgrade_gate(self):
        pub.guard_upgrade(self.root, "1.0", "1.0")
        with self.assertRaisesRegex(SystemExit, "--release"):
            pub.guard_upgrade(self.root, "1.1", "1.0")
        self.assertEqual(self.remote.attempts, 0)

        def check(root, home=None):
            if not home:
                pub.guard_upgrade(root, "1.1", "1.0")
        self.release(check)
        self.assertEqual(self.remote.attempts, 1)

    def test_test_failures_stop_both_stages(self):
        for fail_public in (False, True):
            def fail(root, home=None):
                if bool(home) == fail_public:
                    raise subprocess.CalledProcessError(1, "regression")
            with self.assertRaises(SystemExit):
                self.release(fail)
        self.assertEqual(self.remote.attempts, 0)

    def test_private_material_and_unreviewed_files(self):
        for item in ("ghp_" + "Z" * 30, "/Users" + "/fixture/notes", "private example",
                     "password" + "=confidential-value", "someone@" + "example.net",
                     "01abcdef" + "-1234-4321-abcd-" + "a" * 12):
            with self.assertRaises(pub.Refused):
                pub.safe_text("README.md", item, self.policy["deny"])
        readme = self.root / "README.md"
        clean = readme.read_text()
        readme.write_text(clean + "private example")
        commit(self.root, "unexpected sensitive addition")
        with self.assertRaisesRegex(SystemExit, "sensitive"):
            self.release()
        readme.write_text(clean)
        (self.root / "scripts/local.log").write_text("private")
        commit(self.root, "unlisted file")
        with self.assertRaisesRegex(SystemExit, "Unreviewed"):
            self.release()
        self.assertEqual(self.remote.attempts, 0)

    def test_remote_only_change_never_overwritten(self):
        (self.public / "new").write_text("upstream only")
        sha = commit(self.public, "another maintainer")
        pub.git(self.public, "push", "-q", str(self.remote.repo), "main")
        with self.assertRaisesRegex(SystemExit, "advanced"):
            self.release()
        self.assertEqual(self.remote.attempts, 0)
        self.assertEqual(pub.git(self.remote.repo, "rev-parse", "main"), sha)

    def test_recover_lost_ack_without_second_push(self):
        self.remote.lose_response = True
        with self.assertRaisesRegex(SystemExit, "lost acknowledgement"):
            self.release()
        self.assertIn("pending", pub.private(self.folder / "state.json"))
        self.assertIn("unchanged", self.release())
        self.assertEqual(self.remote.attempts, 1)
        self.assertNotIn("pending", pub.private(self.folder / "state.json"))

    def test_revoked_during_testing(self):
        def revoke(root, home=None):
            if home:
                self.auth.unlink()
        with self.assertRaises(SystemExit):
            self.release(revoke)
        self.assertEqual(self.remote.attempts, 0)

    def test_no_installer_or_copied_authority(self):
        pub.save(self.auth, {**self.policy, "root": str(self.public)})
        with self.assertRaises(SystemExit):
            self.release()
        self.auth.unlink()
        with self.assertRaises(SystemExit):
            self.release()
        self.assertEqual((self.checks, self.remote.attempts), ([], 0))


class ReleaseReview(unittest.TestCase):
    def test_sql_and_names_only(self):
        for path, lines in pub.REVIEWED_LINES.items():
            for line in lines:
                self.assertIsNotNone(pub.RISK.search(line))
                pub.safe_text(path, line, [])
                for name, value, deny in [(path, line + "!", []), ("README.md", line, []),
                                          (path, line, [line.strip().upper()])]:
                    with self.assertRaises(pub.Refused):
                        pub.safe_text(name, value, deny)

    def test_diagram_needs_both_pins(self):
        diagram = (Path(__file__).resolve().parents[1] / pub.DIAGRAM).read_text()
        key = pub.digest(diagram.encode())
        plan = dict(version="5.0", diagram=key)
        policy = dict(diagram="old", deny=[], lines={}, redactions=plan)
        self.assertEqual(pub.project(pub.DIAGRAM, diagram, policy, "5.0"), diagram)
        for version, text, review in [("5.0", diagram, {}), ("5.1", diagram, plan),
                                      ("5.0", diagram+"!", dict(plan, diagram=pub.digest((diagram+"!").encode())))]:
            with self.assertRaises(pub.Refused):
                pub.project(pub.DIAGRAM, text, dict(policy, redactions=review), version)

    def test_span_review(self):
        self.assertEqual(pub.mask_samples(b"a bc", [[0, 1, "A"], [2, 4, "B"]]), b"A B")
        for spans in [[], None, [[0, 1, "x"], [0, 1, "y"]], [[0, 1, "x\n"]], [[True, 2, "x"]],
                      [[1, 3, ""]], [[1, 1, "a"]], [[0, 5, "A"]], [[1, 2]]]:
            with self.assertRaises(pub.Refused):
                pub.mask_samples(b"abcd", spans)

    def test_unknown_batch_rejected(self):
        review = dict(version="5.0", files={"docs/a.md": dict(blob="a", result="b", samples=[])})
        with self.assertRaises(pub.Refused):
            pub.pinned_samples(review)


class InheritedPrivacy(unittest.TestCase):
    """Only local fixture blobs and index checks. No transport, install or release."""
    label = "Fixture-Alpha"
    doc = "docs/reports/fixture.md"
    case = "t3-watchdog/test_watchdog.py"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve()
        pub.git(self.repo, "init", "-q", "-b", "main")
        self.data = {self.doc: "Example Fixture-Alpha, Fixture-Alpha.\n",
                     self.case: 'check("🧠 Fixture-Alpha｜大衍3")\n'}
        for path, text in self.data.items():
            dst = self.repo / path
            dst.parent.mkdir(parents=True)
            dst.write_text(text)
        self.base = commit(self.repo, "sample")
        self.key = pub.digest(self.label.encode())
        self.files = {
            path: dict(blob=pub.git(self.repo, "rev-parse", "HEAD:" + path), mode="100644",
                       count=0, labels={self.key: text.count(self.label)},
                       result=pub.digest(text.replace(self.label, "示例项目1").encode()))
            for path, text in self.data.items()
        }
        self.plan = dict(files=self.files, base=self.base, tree="unmatched", version="1.1")
        self.policy = dict(home=str(self.repo), deny=[self.label], redactions=self.plan)

    def test_pinned_public_labels_only(self):
        changed = pub.inherited_docs(self.repo, self.policy, "1.1")
        self.assertEqual(changed, set(self.data))
        for name, text in self.data.items():
            self.assertEqual((self.repo / name).read_text(), text.replace(self.label, "示例项目1"))
        # Unstaged edits must not make the real index look clean.
        with self.assertRaises(pub.Refused):
            pub.check_staged_labels(self.repo, [self.label.lower()])
        commit(self.repo, "reviewed projection")
        pub.check_staged_labels(self.repo, [self.label])
        self.plan["tree"] = pub.git(self.repo, "rev-parse", "HEAD^{tree}")
        self.assertEqual(pub.inherited_docs(self.repo, self.policy, "1.1"), set())

    def test_block_inherited_id(self):
        doc = self.repo / self.doc
        for prefix in ("ou_", "OC_", "on_", "mcp:launch:"):
            doc.write_text(prefix + "f" * 32)
            pub.git(self.repo, "add", "--", self.doc)
            with self.assertRaisesRegex(pub.Refused, "Personal identifier"):
                pub.check_staged_labels(self.repo, [])

    def test_denied_inherited_path(self):
        (self.repo / self.label).write_text("ordinary")
        pub.git(self.repo, "add", "--", self.label)
        pub.git(self.repo, "rm", "--cached", "--", *self.data)
        with self.assertRaises(pub.Refused):
            pub.check_staged_labels(self.repo, [self.label])

    def test_review_drift_is_atomic(self):
        rule = self.files[self.case]
        for edit in (dict(blob="other"), dict(mode="100755"), dict(result="other"), dict(count=1),
                     dict(labels={}), dict(labels={"unknown": 1}), dict(labels={self.key: True}),
                     dict(labels={self.key: 2})):
            with self.subTest(edit=edit):
                self.files[self.case] = dict(rule, **edit)
                with self.assertRaises(pub.Refused):
                    pub.inherited_docs(self.repo, self.policy, "1.1")
                self.assertEqual(pub.git(self.repo, "status", "--porcelain"), "")

    def test_reject_extra_scope(self):
        for path, text in [(self.case, 'grant("Fixture-Alpha")'),
                           (self.case, '# 🧠 Fixture-Alpha｜大衍3'),
                           (self.case, 'print("🧠 Fixture-Alpha｜大衍3") # Fixture-Alpha'),
                           (self.case, 'f"🧠 {name}｜大衍3" # Fixture-Alpha'),
                           ("scripts/other.py", self.data[self.case]),
                           ("elsewhere/note.md", self.data[self.doc]),
                           (self.doc, "Fixture-Alpha 示例项目1")]:
            with self.subTest(path=path, text=text):
                with self.assertRaises(pub.Refused):
                    pub.reviewed_labels(path, text.encode(), {self.key: text.count(self.label)}, [self.label])

    def test_original_home_review_still_required(self):
        name = "docs/legacy.md"
        doc = self.repo / name
        doc.write_text(self.policy["home"] + "/guide\n")
        self.plan.update(base=commit(self.repo, "path"),
                         files={name: dict(blob=pub.git(self.repo, "rev-parse", "HEAD:" + name),
                                           mode="100644", count=1, result=pub.digest(b"~/guide\n"))})
        self.assertEqual(pub.inherited_docs(self.repo, self.policy, "1.1"), {name})
        self.assertEqual(doc.read_text(), "~/guide\n")


if __name__ == "__main__":
    unittest.main()
