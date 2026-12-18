"""Local Git integration tests. No servers, network calls or global identity needed."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/monorepo_init.sh"
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
           GIT_ALLOW_PROTOCOL="file", GIT_AUTHOR_NAME="Tester", GIT_COMMITTER_NAME="Tester",
           GIT_AUTHOR_EMAIL="test@example.org", GIT_COMMITTER_EMAIL="test@example.org")
for key in subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True).splitlines():
    ENV.pop(key, None)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], env=ENV).strip()


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)


class Migration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.b = self.root / "up"
        self.a = self.root / "down"
        self.b.mkdir()
        git(self.b, "init", "-qb", "main")
        (self.b / "lib.jar").write_bytes(b"small")
        (self.b / "exact").write_bytes(b"x" * 500_000)
        (self.b / "pinned").write_bytes(b"p" * 500_001)
        commit(self.b, "first")
        git(self.b, "tag", "protected")
        (self.b / "pinned").unlink()
        (self.b / "exact").unlink()
        (self.b / "lib.jar").write_bytes(b"j" * 500_001)
        (self.b / "asset.dat").write_bytes(b"d" * 500_001)
        commit(self.b, "large")
        git(self.b, "tag", "old")
        (self.b / "asset.dat").unlink()
        (self.b / "lib.jar").write_bytes(b"n" * 500_001)
        commit(self.b, "shared")
        git(self.b, "branch", "maintenance")
        git(self.b, "switch", "-q", "maintenance")
        (self.b / "legacy").write_text("maintenance")
        commit(self.b, "legacy")
        git(self.b, "tag", "legacy")
        git(self.b, "switch", "-q", "main")
        (self.b / "upstream").write_text("new upstream change")
        commit(self.b, "cutover")
        git(self.b, "tag", "-am", "release", "cut")
        git(self.root, "clone", "-q", "--no-local", self.b, self.a)
        git(self.a, "switch", "-qc", "main-plus", "main~1")
        (self.a / "local.bin").write_bytes(b"a" * 500_001)
        commit(self.a, "private")
        git(self.a, "tag", "local")
        self.config("b", self.b)
        self.config("a", self.a)

    def config(self, role, repo, ref="refs/heads/main", plus="main-plus"):
        (self.root / role).write_bytes(f"# test\r\n\r\nx {repo} src {ref} {plus}".encode())

    def run_tool(self, role, *flags, failure=None, env=ENV, suffix=""):
        out = self.root / ("out-" + role + suffix)
        args = ["bash", SCRIPT, role, "--config", self.root / role, "--output", out, *flags]
        if role == "a":
            args.extend(["--input", self.root / "out-b/transfer"])
        result = subprocess.run(args, cwd=self.root, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        if failure:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(failure, result.stdout)
        else:
            self.assertEqual(result.returncode, 0, result.stdout)
        return out / "monorepo"

    def test_inherited_git_environment_cannot_redirect_either_role(self):
        sentinel = self.root / "unrelated"
        git(self.root, "init", "-qb", "main", sentinel)
        path = sentinel / "important"
        path.write_text("original")
        commit(sentinel, "sentinel")
        git(sentinel, "branch", "maintenance")
        git(sentinel, "tag", "release")
        path.write_text("staged")
        git(sentinel, "add", "important")
        path.write_text("unsaved changes")
        metadata = sentinel / ".git"
        env = dict(ENV, GIT_DIR=str(metadata), GIT_WORK_TREE=str(sentinel),
                   GIT_COMMON_DIR=str(metadata), GIT_INDEX_FILE=str(metadata / "index"),
                   GIT_OBJECT_DIRECTORY=str(metadata / "objects"))

        def state():
            return (git(sentinel, "show-ref"), git(sentinel, "ls-files", "--stage"),
                    path.read_bytes(), git(sentinel, "cat-file", "--batch-all-objects",
                                           "--batch-check=%(objectname)"))

        before = state()
        for role in ("b", "a"):
            self.run_tool(role, env=env)
            self.assertEqual(state(), before)

    def advance_maintenance(self):
        git(self.a, "tag", "-am", "A snapshot", "cut-plus", "main-plus")
        git(self.a, "switch", "-q", "main")
        (self.a / "maintenance-fix").write_text("old version only")
        commit(self.a, "maintenance after B cutover")
        git(self.a, "switch", "-q", "main-plus")
        git(self.a, "merge", "-q", "--no-edit", "main")

    def test_live_downstream_rejects_post_cutover_merge(self):
        self.run_tool("b")
        self.advance_maintenance()
        self.run_tool("a", failure="upstream history outside B's cutover")
        self.assertFalse((self.root / "out-a/monorepo").exists())

    def test_downstream_tag_and_sha_freeze_the_a_cutover(self):
        self.config("b", self.b, "refs/tags/cut")
        up = self.run_tool("b", "--large-files", "shrink")
        self.advance_maintenance()
        pinned = git(self.a, "rev-parse", "cut-plus^{commit}").decode()
        self.config("a", self.a, "refs/tags/cut")
        self.run_tool("a", failure="upstream history outside B's cutover")
        for suffix, ref in (("-tag", "refs/tags/cut-plus"), ("-sha", pinned)):
            self.config("a", self.a, "refs/tags/cut", ref)
            down = self.run_tool("a", suffix=suffix)
            self.assertEqual(git(up, "rev-parse", "main"), git(down, "rev-parse", "main"))
            self.assertFalse(git(up, "tag", "-l", "x-cut-plus"))
            self.assertEqual(git(down, "diff", "--name-only", "main", "main-plus"),
                             b"src/local.bin")
            report = json.loads((down.parent / "local-report.json").read_text())
            self.assertEqual(report["projects"]["x"]["plus"], pinned)
            self.assertNotIn(git(self.a, "rev-parse", "main").decode(),
                             report["projects"]["x"]["commits"])

    def test_same_commit_different_annotations_keep_b_tag(self):
        for role, repo in (("a", self.a), ("b", self.b)):
            self.config(role, repo, "refs/tags/cut")
        git(self.a, "tag", "-fam", "downstream annotation", "cut", "main")
        git(self.a, "tag", "-f", "cut-light", "main")
        git(self.b, "tag", "-am", "upstream annotation", "cut-light", "main")
        up = self.run_tool("b")
        down = self.run_tool("a")
        for name in ("x-cut", "x-cut-light"):
            self.assertEqual(git(down, "rev-parse", name), git(up, "rev-parse", name))
            self.assertEqual(git(down, "cat-file", "-t", name), b"tag")
        self.assertEqual(git(down, "tag", "-l", "x-local"), b"x-local")

    def test_conflicting_tag_target_names_the_tag(self):
        git(self.a, "tag", "-f", "old", "main-plus")
        self.run_tool("b")
        self.run_tool("a", failure="tag collision at refs/tags/x-old")
        self.assertFalse((self.root / "out-a/monorepo").exists())

    def test_project_merges_and_one_way_flow(self):
        # One lagging main-plus, one with an existing merge, same tag names.
        for role, repo in (("a", self.a), ("b", self.b)):
            second = self.root / ("second-" + role)
            git(self.root, "clone", "-q", "--bare", "--no-local", repo, second)
            if role == "a":
                git(second, "worktree", "add", "-q", self.root / "work", "main-plus")
                git(self.root / "work", "merge", "-q", "--no-edit", "main")
            with (self.root / role).open("a") as config:
                config.write(f"\ny {second} ui\n")
        before = [git(repo, "show-ref") for repo in (self.a, self.b)]
        up = self.run_tool("b", "--large-files", "shrink", "--protect-tag", "protected")
        down = self.run_tool("a")
        self.assertEqual([git(repo, "show-ref") for repo in (self.a, self.b)], before)
        self.assertEqual(git(up, "rev-parse", "main"), git(down, "rev-parse", "main"))
        git(down, "merge-base", "--is-ancestor", "main", "main-plus")
        self.assertEqual(git(up, "branch", "--format=%(refname:short)"), b"main")
        self.assertFalse(git(up, "tag", "-l", "*local"))
        self.assertFalse(git(down, "tag", "-l", "*legacy"))
        for folder in ("src", "ui"):
            self.assertEqual((down / folder / "upstream").read_text(), "new upstream change")
            self.assertEqual((down / folder / "local.bin").read_bytes(), b"a" * 500_001)
            self.assertEqual((down / folder / "lib.jar").read_bytes(), b"n" * 500_001)
        self.assertEqual(git(down, "diff", "--name-only", "main", "main-plus").splitlines(),
                         [b"src/local.bin", b"ui/local.bin"])
        for repo in (up, down):
            self.assertFalse(git(repo, "remote"))
            self.assertEqual(git(repo, "show", "x-protected:src/pinned"), b"p" * 500_001)
            self.assertEqual(git(repo, "show", "x-protected:src/exact"), b"x" * 500_000)
            for path in ("x-old:src/lib.jar", "y-old:ui/asset.dat"):
                self.assertIn(b"Historical file omitted", git(repo, "show", path))
            git(repo, "fsck", "--full")
        self.assertTrue((down.parent / "local-report.json").exists())
        self.assertFalse((down.parent / "transfer").exists())

    def test_remove_and_tag_pin(self):
        for side, repo in (("a", self.a), ("b", self.b)):
            self.config(side, repo, "refs/tags/cut")
        (self.b / "later").write_text("after cutover")
        commit(self.b, "later")
        up = self.run_tool("b", "--large-files", "remove")
        down = self.run_tool("a")
        for repo in (up, down):
            self.assertFalse((repo / "src/later").exists())
            self.assertFalse(git(repo, "ls-tree", "-r", "x-old"))
            self.assertEqual(git(repo, "show", "x-protected:src/exact"), b"x" * 500_000)
            self.assertTrue((repo / "src/lib.jar").exists())
            self.assertEqual(git(repo, "cat-file", "-t", "x-cut"), b"tag")

    def test_default_keeps_files_and_refuses_overwrite(self):
        up = self.run_tool("b")
        self.assertEqual(git(up, "show", "x-old:src/lib.jar"), b"j" * 500_001)
        self.run_tool("b", failure="File exists")
        self.config("a", self.a, plus="-")
        down = self.run_tool("a")
        self.assertEqual(git(down, "rev-parse", "main"), git(down, "rev-parse", "main-plus"))

    def test_custom_threshold_and_local_history(self):
        (self.a / "obsolete").write_bytes(b"a" * 101)
        commit(self.a, "private history")
        git(self.a, "tag", "older-private")
        (self.a / "obsolete").unlink()
        commit(self.a, "drop private artifact")
        up = self.run_tool("b", "--large-files", "remove", "--threshold-bytes", "100")
        down = self.run_tool("a")
        self.assertFalse(git(up, "ls-tree", "-r", "x-protected", "src/exact"))
        self.assertFalse(git(down, "ls-tree", "-r", "x-older-private", "src/obsolete"))
        report = json.loads((down.parent / "local-report.json").read_text())
        self.assertEqual(report["projects"]["x"]["cleanup"]["blobs"], 5)

    def test_conflict_stops_before_output(self):
        (self.a / "upstream").write_text("conflicting A change")
        commit(self.a, "conflict")
        self.run_tool("b")
        self.run_tool("a", failure="merge-tree failed")
        self.assertFalse((self.root / "out-a/monorepo").exists())

    def test_a_rejects_moved_tag(self):
        for role, repo in (("a", self.a), ("b", self.b)):
            self.config(role, repo, "refs/tags/cut")
        self.run_tool("b")
        git(self.a, "tag", "-f", "cut", "main~1")
        self.run_tool("a", failure="shared tag does not match")

    def test_private_reuse_of_removed_shared_blob_stops(self):
        (self.a / "private-copy").write_bytes(b"j" * 500_001)
        commit(self.a, "reuse shared artifact")
        self.run_tool("b", "--large-files", "remove")
        self.run_tool("a", failure="shared history differs")
        self.assertFalse((self.root / "out-a/monorepo").exists())

    def test_bundle_checksum(self):
        up = self.run_tool("b")
        with (up.parent / "transfer/main.bundle").open("ab") as bundle:
            bundle.write(b"corruption")
        self.run_tool("a", failure="checksum mismatch")

    def test_shared_map_mismatch(self):
        up = self.run_tool("b")
        path = up.parent / "transfer/manifest.json"
        manifest = json.loads(path.read_text())
        record = manifest["projects"]["x"]
        record["commits"][record["source"]] = "0" * 40
        path.write_text(json.dumps(manifest))
        self.run_tool("a", failure="shared history differs")


if __name__ == "__main__":
    unittest.main()
