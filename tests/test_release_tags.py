"""End-to-end release snapshots across both migration strategies and systems."""
import json

from test_interleave import change
from test_migration import MigrationCase, git


class ReleaseTags(MigrationCase):
    def setUp(self):
        super().setUp()
        api, web = self.api, self.web = self.root / "api", self.root / "web"
        for repo in (api, web):
            git(self.root, "init", "-qb", "main", repo)
        (self.root / "b").write_text(f"core-api {api} backend\nweb {web} frontend\n")
        # Neither interleaved tag has the complete release.
        change(web, 1, "index", "old")
        change(api, 2, "data", "release" * 100)
        git(api, "tag", "-am", "signed off", "v2.1.2")
        git(api, "tag", "api-only")
        change(api, 3, "data", "new")
        change(web, 4, "index", "released")
        git(web, "tag", "v2.1.2")
        change(web, 5, "index", "new")
        for repo in (api, web):
            git(repo, "tag", "releases/next")
        self.ax, self.ay = self.root / "ax", self.root / "ay"
        for repo, dst in ((api, self.ax), (web, self.ay)):
            git(self.root, "clone", "-q", "--no-local", repo, dst)
            git(dst, "switch", "-qc", "main-plus")
            change(dst, 6, "private", repo.name)
            git(dst, "tag", "v2.1.2-plus")
            change(dst, 7, "private", "later")
        (self.root / "a").write_text(f"web {self.ay} frontend\ncore-api {self.ax} backend\n")

    def check_transfer(self, history):
        # B's tags are authoritative even if a local mirror lacks one.
        git(self.ax, "tag", "-d", "v2.1.2")
        up = self.run_tool("b", "--history", history, "--combine-tags")
        down = self.run_tool("a")
        manifest = json.loads((up.parent / "transfer/manifest.json").read_text())
        report = json.loads((down.parent / "local-report.json").read_text())
        self.assertEqual(set(manifest["combined_tags"]), {"v2.1.2", "releases/next"})
        self.assertEqual(set(report["combined_tags"]), {"v2.1.2", "releases/next", "v2.1.2-plus"})
        for name, oid in manifest["combined_tags"].items():
            self.assertEqual(report["combined_tags"][name], oid)
            self.assertEqual(git(up, "rev-parse", name).decode(), oid)
        for line in git(up, "show-ref").splitlines():
            oid, ref = line.split()
            self.assertEqual(git(down, "rev-parse", ref.decode()), oid)
        self.assertEqual(git(up, "cat-file", "-t", "core-api-v2.1.2"), b"tag")
        self.assertEqual(git(up, "cat-file", "-t", "web-v2.1.2"), b"commit")
        self.assertFalse(git(up, "tag", "-l", "*plus"))
        self.assertFalse(git(up, "tag", "-l", "api-only"))
        self.assertTrue(git(up, "tag", "-l", "core-api-api-only"))
        self.assertFalse(git(up, "branch", "--contains", "v2.1.2"))
        self.assertFalse(git(down, "branch", "--contains", "v2.1.2-plus"))
        self.assertEqual(git(up, "show", "-s", "--format=%P", "v2.1.2").split(),
                         [git(up, "rev-parse", ref + "^{}") for ref in ("core-api-v2.1.2", "web-v2.1.2")])
        git(down, "switch", "-q", "--detach", "v2.1.2")
        self.assertEqual((down / "backend/data").read_text(), "release" * 100)
        self.assertEqual((down / "frontend/index").read_text(), "released")
        self.assertFalse((down / "backend/private").exists())
        git(down, "switch", "-q", "--detach", "v2.1.2-plus")
        self.assertEqual((down / "backend/private").read_text(), "api")
        self.assertEqual((down / "frontend/private").read_text(), "web")

    def test_merge_transfer(self):
        self.check_transfer("merge")

    def test_interleave_transfer(self):
        self.check_transfer("interleave")

    def test_explicit_names_and_cleanup(self):
        up = self.run_tool("b", "--combine-tag", "v2.1.2", "--large-files", "remove",
                           "--threshold-bytes", "100")
        self.assertFalse(git(up, "tag", "-l", "releases/next"))
        self.assertEqual(git(up, "ls-tree", "--name-only", "v2.1.2"), b"frontend")
        down = self.run_tool("a", "--combine-tag", "v2.1.2-plus", "--combine-tag", "releases/next")
        self.assertEqual(git(up, "rev-parse", "v2.1.2"), git(down, "rev-parse", "v2.1.2"))
        self.assertTrue(git(down, "tag", "-l", "v2.1.2-plus"))
        self.assertTrue(git(down, "tag", "-l", "releases/next"))

    def test_opt_in_keeps_all_existing_hashes(self):
        flags = ("--history", "interleave", "--large-files", "shrink", "--threshold-bytes", "100")
        plain = self.run_tool("b", *flags)
        self.assertFalse(git(plain, "tag", "-l", "v2.1.2"))
        combined = self.run_tool("b", *flags, "--combine-tags", suffix="-combined")
        for line in git(plain, "show-ref").splitlines():
            oid, ref = line.split()
            self.assertEqual(git(combined, "rev-parse", ref.decode()), oid)
        content = git(combined, "show", "v2.1.2:backend/data")
        self.assertIn(b"Historical file omitted", content)
        self.assertEqual(content, git(plain, "show", "core-api-v2.1.2:backend/data"))

    def test_missing_and_colliding_names_stop(self):
        out = self.run_tool("b", "--combine-tag", "api-only", failure="missing reachable tag in web")
        self.assertFalse(out.exists())
        for repo in (self.api, self.web):
            git(repo, "tag", "core-api-v2.1.2")
        out = self.run_tool("b", "--combine-tags", failure="Combined tag collision", suffix="-collision")
        self.assertFalse(out.exists())

    def test_changed_manifest_is_rejected(self):
        up = self.run_tool("b", "--combine-tags")
        path = up.parent / "transfer/manifest.json"
        manifest = json.loads(path.read_text())
        manifest["combined_tags"]["v2.1.2"] = manifest["main"]
        path.write_text(json.dumps(manifest))
        out = self.run_tool("a", failure="Combined tag v2.1.2 differs")
        self.assertFalse(out.exists())

    def test_protected_release_contents_and_deterministic_hash(self):
        flags = ("--combine-tag", "v2.1.2", "--large-files", "remove",
                 "--threshold-bytes", "100", "--protect-tag", "v2.1.2")
        up = self.run_tool("b", *flags)
        config = self.root / "b"
        config.write_text("".join(reversed(config.read_text().splitlines(keepends=True))))
        again = self.run_tool("b", *flags, suffix="-reversed")
        down = self.run_tool("a")
        for repo in (up, down, again):
            self.assertEqual(git(up, "rev-parse", "v2.1.2"), git(repo, "rev-parse", "v2.1.2"))
            for src, folder in ((self.api, "backend"), (self.web, "frontend")):
                self.assertEqual(git(src, "rev-parse", "v2.1.2^{tree}"),
                                 git(repo, "rev-parse", "v2.1.2:" + folder))

    def test_a_can_opt_in_locally_with_an_ordinary_b_package(self):
        up = self.run_tool("b")
        down = self.run_tool("a", "--combine-tag", "v2.1.2-plus")
        self.assertFalse(git(up, "tag", "-l", "v2.1.2*"))
        self.assertFalse(git(down, "tag", "-l", "v2.1.2"))
        self.assertTrue(git(down, "tag", "-l", "v2.1.2-plus"))
        self.assertEqual(git(up, "rev-parse", "main"), git(down, "rev-parse", "main"))

    def test_a_cannot_retarget_b_release(self):
        self.run_tool("b", "--history", "interleave", "--combine-tags")
        git(self.ay, "tag", "-f", "v2.1.2", "main-plus")
        down = self.run_tool("a", failure="tag collision at refs/tags/web-v2.1.2")
        self.assertFalse(down.exists())
