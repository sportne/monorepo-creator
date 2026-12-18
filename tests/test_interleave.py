"""Exercise the complete migration contract with interleaved histories."""
import json
from unittest.mock import patch

import test_migration as original
from test_migration import ENV, commit, git


def at(second):
    date = f"2001-01-01T00:00:{second:02d}+0000"
    return patch.dict(ENV, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)


def change(repo, second, name, value):
    with at(second):
        (repo / name).write_text(value)
        commit(repo, value)
    return git(repo, "rev-parse", "HEAD").decode()


class InterleavedMigration(original.Migration):
    def run_tool(self, role, *flags, **kwargs):
        if role == "b":
            flags = ("--history", "interleave", *flags)
        return super().run_tool(role, *flags, **kwargs)

    def two_projects(self):
        x, y = self.root / "api", self.root / "web"
        for repo in (x, y):
            git(self.root, "init", "-qb", "main", repo)
        (self.root / "b").write_text(f"x {x} api\ny {y} web\n")
        return x, y

    def test_historical_checkouts_and_private_merges(self):
        x, y = self.two_projects()
        x0 = change(x, 1, "file", "api-one")
        y0 = change(y, 2, "file", "web-one")
        git(x, "switch", "-qc", "topic")
        topic = change(x, 3, "feature", "topic")
        git(x, "tag", "-am", "topic release", "preview")
        git(x, "switch", "-qc", "second", x0)
        second = change(x, 4, "extra", "second topic")
        git(x, "switch", "-q", "main")
        change(x, 5, "file", "api-two")
        y1 = change(y, 6, "file", "web-two")
        with at(9):
            git(x, "merge", "-q", "--no-ff", "-m", "combine", "topic", "second")
        merge = git(x, "rev-parse", "HEAD").decode()
        change(y, 12, "final", "web-three")

        ax, ay = self.root / "a-api", self.root / "a-web"
        for src, dst, base in ((x, ax, x0), (y, ay, y1)):
            git(self.root, "clone", "-q", "--no-local", src, dst)
            git(dst, "switch", "-qc", "main-plus", base)
        first = change(ax, 7, "local", "private-api")
        other = change(ay, 8, "local", "private-web")
        git(ax, "switch", "-qc", "local-topic")
        side = change(ax, 10, "side", "private-side")
        git(ax, "switch", "-q", "main-plus")
        with at(11):
            git(ax, "merge", "-q", "--no-ff", "-m", "take B", "main")
        sync = git(ax, "rev-parse", "HEAD").decode()
        with at(13):
            git(ax, "merge", "-q", "--no-ff", "-m", "private merge", "local-topic")
        private = git(ax, "rev-parse", "HEAD").decode()
        git(ax, "tag", "-am", "private release", "internal")
        # Different config order on A must never alter B's ordering.
        (self.root / "a").write_text(f"y {ay} web\nx {ax} api\n")
        up = self.run_tool("b")
        down = self.run_tool("a")
        manifest = json.loads((up.parent / "transfer/manifest.json").read_text())
        report = json.loads((down.parent / "local-report.json").read_text())
        self.assertEqual((manifest["history"], manifest["version"]), ("interleave", 2))
        for key, record in manifest["projects"].items():
            for old, new in record["commits"].items():
                self.assertEqual(report["projects"][key]["commits"][old], new)
                git(down, "merge-base", "--is-ancestor", new, "main")
        self.assertEqual(git(up, "rev-list", "--objects", "main"),
                         git(down, "rev-list", "--objects", "main"))
        self.assertEqual(git(up, "rev-parse", "x-preview"), git(down, "rev-parse", "x-preview"))
        self.assertFalse(git(up, "tag", "-l", "x-internal"))
        api = report["projects"]["x"]["commits"]
        web = report["projects"]["y"]["commits"]
        self.assertEqual(git(up, "rev-parse", "x-preview^{}").decode(), api[topic])
        self.assertEqual(git(down, "rev-parse", "x-internal^{}").decode(), api[private])
        self.assertEqual(git(up, "show", "-s", "--format=%P", api[merge]).decode().split(),
                         [web[y1], api[topic], api[second]])
        self.assertEqual(git(down, "show", "-s", "--format=%P", api[sync]).decode().split(),
                         [web[other], api[merge]])
        self.assertEqual(git(down, "show", "-s", "--format=%P", api[private]).decode().split(),
                         [api[sync], api[side]])
        self.assertEqual(git(down, "show", "-s", "--format=%B", api[merge]), b"combine")
        self.assertEqual(git(up, "rev-parse", web[y0] + "^").decode(), api[x0])
        git(down, "merge-base", "--is-ancestor", api[first], web[other])
        git(down, "merge-base", "--is-ancestor", "main", "main-plus")
        self.assertEqual((down / "web/final").read_text(), "web-three")
        self.assertEqual((down / "api/side").read_text(), "private-side")

        git(up, "switch", "-q", "--detach", api[topic])
        self.assertEqual((up / "web/file").read_text(), "web-one")
        self.assertEqual((up / "api/feature").read_text(), "topic")
        git(up, "switch", "-q", "--detach", web[y1])
        self.assertEqual((up / "api/file").read_text(), "api-two")
        self.assertFalse((up / "api/feature").exists())
        git(up, "switch", "-q", "--detach", api[merge])
        self.assertEqual((up / "web/file").read_text(), "web-two")
        self.assertEqual((up / "api/feature").read_text(), "topic")
        self.assertFalse((up / "api/local").exists())
        git(down, "switch", "-q", "--detach", web[other])
        self.assertEqual((down / "api/local").read_text(), "private-api")
        self.assertEqual((down / "api/file").read_text(), "api-one")
        git(down, "switch", "-q", "--detach", api[sync])
        self.assertEqual((down / "web/local").read_text(), "private-web")
        self.assertFalse((down / "api/side").exists())
        self.assertFalse((down / "web/final").exists())

    def test_parent_order_ties_empty_trees_and_repeatability(self):
        x, y = self.two_projects()
        first = change(x, 3, "file", "first")
        with at(1):
            (x / "file").unlink()
            commit(x, "clock moved backwards")
        start = change(y, 3, "file", "other")
        change(x, 4, "new", "restored")
        up = self.run_tool("b")
        (self.root / "b").write_text(f"y {y} web\nx {x} api\n")
        again = self.run_tool("b", suffix="-again")
        self.assertEqual(git(up, "rev-parse", "main"), git(again, "rev-parse", "main"))
        projects = json.loads((up.parent / "transfer/manifest.json").read_text())["projects"]
        self.assertEqual(git(up, "rev-parse", "main~3").decode(), projects["x"]["commits"][first])
        self.assertEqual(git(up, "rev-parse", "main~1").decode(), projects["y"]["commits"][start])
        self.assertFalse(git(up, "ls-tree", "main~2"))
        self.assertEqual(git(up, "ls-tree", "--name-only", "main~1"), b"web")
        self.assertEqual(git(up, "ls-tree", "--name-only", "main"), b"api\nweb")

    def test_private_edits_stay_single_parent_when_projects_join(self):
        x, y = self.two_projects()
        change(x, 1, "file", "first")
        change(y, 2, "file", "second")
        self.run_tool("b")
        (self.root / "a").write_text((self.root / "b").read_text())
        for repo in (x, y):
            git(repo, "switch", "-qc", "main-plus")
        # When web goes first, main-plus already includes the api root.
        for order in ((y, x), (x, y)):
            for i, repo in enumerate(order):
                git(repo, "reset", "-q", "--hard", "main")
                change(repo, 3 + i, "local", repo.name + "-private")
            down = self.run_tool("a", suffix=order[0].name)
            edits = git(down, "log", "--no-merges", "--format=%s", "main..main-plus")
            self.assertEqual(edits.decode().splitlines(),
                             [r.name + "-private" for r in reversed(order)])
            joins = git(down, "log", "--merges", "--format=%s", "main..main-plus")
            self.assertEqual(joins, b"" if order[0] == y else b"Join y upstream history to main-plus")

    def test_content_merge_and_project_without_private_branch(self):
        x, y = self.two_projects()
        change(x, 1, "file", "top\n2\n3\n4\nbottom")
        change(y, 2, "file", "shared")
        change(x, 3, "file", "upstream\n2\n3\n4\nbottom")
        self.run_tool("b", "--large-files", "remove", "--threshold-bytes", "8")
        git(x, "switch", "-qc", "main-plus", "main~1")
        change(x, 4, "file", "top\n2\n3\n4\nprivate")
        (self.root / "a").write_text(f"x {x} api\ny {y} web refs/heads/main -\n")
        down = self.run_tool("a")
        self.assertEqual((down / "api/file").read_text(), "upstream\n2\n3\n4\nprivate")
        self.assertEqual((down / "web/file").read_text(), "shared")
        self.assertEqual(git(down, "show", "main-plus^1:api/file"), b"top\n2\n3\n4\nprivate")
        self.assertEqual(git(down, "rev-parse", "main-plus^2"), git(down, "rev-parse", "main"))

    def test_rejects_altered_interior_commit_and_unknown_strategy(self):
        up = self.run_tool("b")
        path = up.parent / "transfer/manifest.json"
        manifest = json.loads(path.read_text())
        mapping = manifest["projects"]["x"]["commits"]
        mapping[git(self.b, "rev-parse", "old").decode()] = manifest["main"]
        path.write_text(json.dumps(manifest))
        down = self.run_tool("a", failure="shared history differs")
        self.assertFalse(down.exists())
        manifest["history"] = "merge"
        path.write_text(json.dumps(manifest))
        self.run_tool("a", failure="Unsupported manifest", suffix="-wrong-strategy")
