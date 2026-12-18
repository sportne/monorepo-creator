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


class MigrationCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_tool(self, role, *flags, failure=None, env=ENV, suffix=""):
        out = self.root / ("out-" + role + suffix)
        args = ["bash", SCRIPT, role, "--config", self.root / role, "--output", out, *flags]
        if role == "a":
            args.extend(["--input", self.root / "out-b/transfer"])
        result = subprocess.run(args, cwd=self.root, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        self.log = result.stdout
        if failure:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(failure, result.stdout)
        else:
            self.assertEqual(result.returncode, 0, result.stdout)
        return out / "monorepo"


class Migration(MigrationCase):
    def setUp(self):
        super().setUp()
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

    def check_shared(self, up, down):
        transfer = up.parent / "transfer"
        manifest = json.loads((transfer / "manifest.json").read_text())
        report = json.loads((down.parent / "local-report.json").read_text())
        shared = manifest["projects"]["x"]["commits"]
        local = report["projects"]["x"]
        self.assertEqual({oid: local["commits"][oid] for oid in shared}, shared)
        self.assertEqual(git(up, "rev-parse", "main"), git(down, "rev-parse", "main"))
        git(down, "merge-base", "--is-ancestor", "main", "main-plus")
        self.assertFalse((down.parent / "transfer").exists())
        self.assertNotIn("cleanup_overlap", manifest["projects"]["x"])
        return local

    def test_local_copy_of_cleaned_blob_survives_and_next_bundle_merges(self):
        # A keeps an old shared JAR at two new paths, after taking B's cutover.
        git(self.a, "merge", "-q", "--no-edit", "main")
        payload = b"j" * 500_001
        for path in ("private-copy", "second copy.jar"):
            (self.a / path).write_bytes(payload)
        commit(self.a, "reuse shared artifact")
        git(self.a, "tag", "-am", "A release", "cut-plus")
        self.config("a", self.a, plus="refs/tags/cut-plus")
        old = git(self.a, "rev-parse", "old:lib.jar").decode()
        up = self.run_tool("b", "--large-files", "remove")
        self.assertNotIn("WARNING:", self.log)
        self.assertFalse(git(up, "ls-tree", "-r", "x-old"))
        self.assertNotIn(old.encode(), git(up, "rev-list", "--objects", "--all"))
        down = self.run_tool("a")
        self.assertIn("WARNING: x:", self.log)
        self.assertIn("private-copy", self.log)
        record = self.check_shared(up, down)
        self.assertEqual(record["cleanup_overlap"][old], ["private-copy", "second copy.jar"])
        self.assertEqual(git(down, "show", "x-cut-plus:src/private-copy"), payload)
        self.assertFalse(git(down, "ls-tree", "-r", "x-old"))
        self.assertNotIn(old.encode(), git(down, "rev-list", "--objects", "main"))

        # Normal post-migration development on B still reaches A by bundle only.
        (up / "src/upstream").write_text("next version")
        commit(up, "upstream release")
        update = self.root / "update.bundle"
        git(up, "bundle", "create", update, "main~1..refs/heads/main")
        git(down, "fetch", "-q", "--no-tags", update, "refs/heads/main:refs/heads/main")
        git(down, "merge", "-q", "--no-edit", "main")
        self.assertEqual(git(up, "rev-parse", "main"), git(down, "rev-parse", "main"))
        self.assertEqual((down / "src/upstream").read_text(), "next version")
        self.assertEqual((down / "src/private-copy").read_bytes(), payload)
        self.assertEqual((down / "src/second copy.jar").read_bytes(), payload)

    def check_lagging_cutover(self, action):
        # A inherited two files. B has since updated one and deleted the other.
        git(self.a, "switch", "-qc", "lagging", "old")
        (self.a / "private").write_text("A local")
        (self.a / "copied.jar").write_bytes(b"j" * 500_001)
        commit(self.a, "private change on a lagging branch")
        git(self.a, "tag", "lagging-tip")
        self.config("a", self.a, plus="lagging")
        original = git(self.a, "show-ref")
        up = self.run_tool("b", "--large-files", action)
        down = self.run_tool("a")
        self.assertIn("WARNING: x:", self.log)
        self.assertIn("lib.jar", self.log)
        self.assertIn("asset.dat", self.log)
        record = self.check_shared(up, down)
        self.assertEqual(len(record["cleanup_overlap"]), 2)
        self.assertEqual(git(self.a, "show-ref"), original)
        self.assertEqual(git(down, "rev-parse", "x-lagging-tip:src"),
                         git(self.a, "rev-parse", "lagging^{tree}"))
        self.assertEqual(git(down, "rev-parse", "x-old"), git(up, "rev-parse", "x-old"))
        if action == "shrink":
            self.assertIn(b"Historical file omitted", git(down, "show", "x-old:src/lib.jar"))
        else:
            self.assertFalse(git(down, "ls-tree", "-r", "x-old"))
        self.assertEqual((down / "src/private").read_text(), "A local")
        self.assertEqual((down / "src/copied.jar").read_bytes(), b"j" * 500_001)
        self.assertEqual((down / "src/lib.jar").read_bytes(), b"n" * 500_001)
        self.assertFalse((down / "src/asset.dat").exists())

    def test_shrink_with_lagging_cutover(self):
        self.check_lagging_cutover("shrink")

    def test_remove_with_lagging_cutover(self):
        self.check_lagging_cutover("remove")

    def test_shared_only_ancestor_remains_cleaned(self):
        self.config("a", self.a, plus="refs/tags/old")
        up = self.run_tool("b", "--large-files", "remove")
        down = self.run_tool("a")
        self.assertIn("WARNING: x:", self.log)
        self.check_shared(up, down)
        self.assertEqual(git(down, "rev-parse", "main-plus"), git(down, "rev-parse", "main"))
        self.assertFalse(git(down, "ls-tree", "-r", "x-old"))

    def test_incomplete_shared_map_stops_even_with_overlap(self):
        (self.a / "copy").write_bytes(b"j" * 500_001)
        commit(self.a, "reuse old artifact")
        up = self.run_tool("b", "--large-files", "remove")
        path = up.parent / "transfer/manifest.json"
        manifest = json.loads(path.read_text())
        manifest["projects"]["x"]["commits"].pop(git(self.b, "rev-parse", "old").decode())
        path.write_text(json.dumps(manifest))
        self.run_tool("a", failure="commit map does not cover")
        self.assertFalse((self.root / "out-a/monorepo").exists())

    def test_overlap_does_not_hide_source_conflict(self):
        git(self.a, "switch", "-qc", "conflict", "old")
        (self.a / "copied.jar").write_bytes(b"j" * 500_001)
        (self.a / "lib.jar").write_bytes(b"local replacement")
        commit(self.a, "modify the same artifact as B")
        self.config("a", self.a, plus="conflict")
        self.run_tool("b", "--large-files", "remove")
        self.run_tool("a", failure="merge-tree failed")
        self.assertFalse((self.root / "out-a/monorepo").exists())

    def test_protected_shared_file_needs_no_warning(self):
        (self.a / "copy").write_bytes(b"j" * 500_001)
        commit(self.a, "keep protected copy")
        up = self.run_tool("b", "--large-files", "shrink", "--protect-tag", "old")
        down = self.run_tool("a")
        self.assertNotIn("WARNING:", self.log)
        record = self.check_shared(up, down)
        self.assertNotIn("cleanup_overlap", record)
        self.assertEqual(git(down, "show", "x-old:src/lib.jar"), b"j" * 500_001)
        self.assertEqual((down / "src/copy").read_bytes(), b"j" * 500_001)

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
