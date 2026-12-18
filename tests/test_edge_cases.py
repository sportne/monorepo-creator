"""Source repositories and user settings that must not break a migration."""
import json
import shutil
import subprocess
import unittest

from test_migration import ENV, SCRIPT, MigrationCase, commit, git


class EdgeCases(MigrationCase):
    def setUp(self):
        super().setUp()
        self.api, self.web = self.root / "api", self.root / "web"
        for repo in (self.api, self.web):
            git(self.root, "init", "-qb", "main", repo)
            (repo / "file").write_text(repo.name)
            commit(repo, "first")
        self.config("b", self.api, self.web)

    def config(self, role, *repos):
        names = ("api", "web")
        (self.root / role).write_text("".join(f"{n} {r} {n}\n" for n, r in zip(names, repos)))

    def mirrors(self):
        """Clone A's copies, each with a main-plus branch at the current main."""
        result = []
        for repo in (self.api, self.web):
            mirror = self.root / ("a-" + repo.name)
            git(self.root, "clone", "-q", "--no-local", repo, mirror)
            git(mirror, "switch", "-qc", "main-plus")
            result.append(mirror)
        self.config("a", *result)
        return result

    def sync(self, *mirrors):
        for mirror in mirrors:
            git(mirror, "fetch", "-q", "origin", "main:main")

    def global_config(self, *settings):
        path = self.root / "gitconfig"
        for name, value in settings:
            subprocess.run(["git", "config", "--file", path, name, value], check=True)
        return dict(ENV, GIT_CONFIG_GLOBAL=str(path))

    def add_submodule(self, repo, path):
        oid = git(self.web, "rev-parse", "HEAD").decode()
        git(repo, "update-index", "--add", "--cacheinfo", f"160000,{oid},{path}")
        git(repo, "commit", "-qm", "add submodule")
        return git(repo, "rev-parse", "HEAD").decode()

    def test_submodule_stops_on_b(self):
        added = self.add_submodule(self.api, "vendor/lib")
        out = self.run_tool("b", failure="api: submodules are not supported")
        self.assertIn(f"Commit {added} contains one at vendor/lib", self.log)
        self.assertFalse(out.parent.exists())
        result = subprocess.run(["bash", SCRIPT, "analyze-tags", "--config", self.root / "b"],
                                cwd=self.root, env=ENV, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("submodules are not supported", result.stderr)

    def test_removed_submodule_still_stops(self):
        # Historical checkouts and releases would be incomplete. User settings
        # that hide submodules or root commits from diffs must not matter.
        self.add_submodule(self.api, "vendor/lib")
        git(self.api, "rm", "-q", "--cached", "vendor/lib")
        git(self.api, "commit", "-qm", "drop submodule")
        env = self.global_config(("diff.ignoreSubmodules", "all"), ("log.showRoot", "false"))
        self.run_tool("b", env=env, failure="submodules are not supported")

    def test_submodule_added_by_a_merge_stops(self):
        git(self.api, "switch", "-qc", "topic")
        (self.api / "topic").write_text("topic")
        commit(self.api, "topic")
        git(self.api, "switch", "-q", "main")
        git(self.api, "merge", "-q", "--no-ff", "--no-commit", "topic")
        added = self.add_submodule(self.api, "vendor/lib")
        self.run_tool("b", failure=f"Commit {added}")

    def test_private_submodule_stops_on_a(self):
        mirror, _ = self.mirrors()
        self.add_submodule(mirror, "private/lib")
        self.run_tool("b")
        out = self.run_tool("a", failure="contains one at private/lib")
        self.assertFalse(out.parent.exists())

    @unittest.skipUnless(shutil.which("git-lfs"), "Git LFS is not installed")
    def test_lfs_filters_leave_pointers(self):
        pointer = (b"version https://git-lfs.github.com/spec/v1\n"
                   b"oid sha256:" + b"1" * 64 + b"\nsize 1234\n")
        (self.api / ".gitattributes").write_text("*.bin filter=lfs diff=lfs merge=lfs -text\n")
        (self.api / "data.bin").write_bytes(pointer)
        commit(self.api, "pointer")
        self.mirrors()
        env = self.global_config(("filter.lfs.smudge", "git-lfs smudge -- %f"),
                                 ("filter.lfs.clean", "git-lfs clean -- %f"),
                                 ("filter.lfs.process", "git-lfs filter-process"),
                                 ("filter.lfs.required", "true"))
        for role in ("b", "a"):
            out = self.run_tool(role, env=env)
            self.assertEqual((out / "api/data.bin").read_bytes(), pointer)

    def check_cutover(self, *flags):
        for history in ("merge", "interleave"):
            with self.subTest(history=history):
                for role in ("b", "a"):
                    shutil.rmtree(self.root / ("out-" + role), ignore_errors=True)
                up = self.run_tool("b", "--history", history, *flags)
                down = self.run_tool("a")
                self.assertEqual(git(up, "rev-parse", "main"), git(down, "rev-parse", "main"))
                git(down, "merge-base", "--is-ancestor", "main", "main-plus")
                yield down

    def test_private_file_in_a_folder_moved_between_projects(self):
        (self.api / "lib").mkdir()
        for name in "abc":
            (self.api / "lib" / name).write_text(f"{name}\n" * 40)
        commit(self.api, "library")
        mirrors = self.mirrors()
        (mirrors[0] / "lib/private").write_text("private")
        commit(mirrors[0], "private library file")
        shutil.move(self.api / "lib", self.web / "lib")
        commit(self.api, "lib moved to web")
        commit(self.web, "lib moved from api")
        self.sync(*mirrors)
        for down in self.check_cutover():
            self.assertEqual(git(down, "ls-tree", "-r", "--name-only", "main-plus").decode().split(),
                             ["api/file", "api/lib/private", "web/file", "web/lib/a", "web/lib/b", "web/lib/c"])

    def test_both_sides_edit_a_cleaned_text_file(self):
        lines = [f"line {i}\n" for i in range(100)]
        (self.api / "lock").write_text("".join(lines))
        commit(self.api, "lock file")
        mirrors = self.mirrors()
        (mirrors[0] / "lock").write_text("".join(lines[:-1] + ["private\n"]))
        commit(mirrors[0], "private edit")
        (self.api / "lock").write_text("".join(["upstream\n"] + lines[1:]))
        commit(self.api, "upstream edit")
        self.sync(*mirrors)
        for down in self.check_cutover("--large-files", "shrink", "--threshold-bytes", "100"):
            self.assertEqual((down / "api/lock").read_text(),
                             "".join(["upstream\n"] + lines[1:-1] + ["private\n"]))

    def test_marker_names_each_file(self):
        payload = b"x" * 200
        (self.api / "lib").mkdir()
        for name in ("lib/old.jar", "lib/a copy.jar"):
            (self.api / name).write_bytes(payload)
        commit(self.api, "jars")
        oid = git(self.api, "rev-parse", "HEAD:lib/old.jar").decode()
        git(self.api, "tag", "jars")
        shutil.rmtree(self.api / "lib")
        commit(self.api, "drop jars")
        up = self.run_tool("b", "--large-files", "shrink", "--threshold-bytes", "100")
        for name in ("old.jar", "a copy.jar"):
            self.assertEqual(git(up, "show", "api-jars:api/lib/" + name).decode(),
                             f"Historical file omitted: {name} (200 bytes, git blob {oid})")
        manifest = json.loads((up.parent / "transfer/manifest.json").read_text())
        self.assertEqual(manifest["projects"]["api"]["cleanup"], {"blobs": 1, "original_bytes": 200})

    def test_malformed_dates_warn_and_survive(self):
        for date in ("1312735823 +051800", "01312735823 +0000"):
            tree = git(self.api, "rev-parse", "HEAD^{tree}").decode()
            parent = git(self.api, "rev-parse", "HEAD").decode()
            data = (f"tree {tree}\nparent {parent}\nauthor T <t@example.org> {date}\n"
                    f"committer T <t@example.org> {date}\n\nold\n")
            oid = subprocess.run(["git", "-C", self.api, "hash-object", "-t", "commit", "-w",
                                  "--literally", "--stdin"], env=ENV, input=data.encode(),
                                 stdout=subprocess.PIPE, check=True).stdout.decode().strip()
            git(self.api, "update-ref", "refs/heads/main", oid)
        self.mirrors()
        for down in self.check_cutover():
            self.assertIn("badTimezone", self.log)
            self.assertIn("zeroPaddedDate", self.log)
            history = git(down, "log", "--format=raw", "main")
            self.assertIn(b" 1312735823 +051800", history)
            self.assertIn(b" 01312735823 +0000", history)

    def test_global_hooks_do_not_run(self):
        hooks = self.root / "hooks"
        hooks.mkdir()
        for name in ("commit-msg", "pre-merge-commit", "reference-transaction"):
            (hooks / name).write_text("#!/bin/sh\necho hook ran\nexit 1\n")
            (hooks / name).chmod(0o755)
        self.mirrors()
        env = self.global_config(("core.hooksPath", str(hooks)))
        for role in ("b", "a"):
            self.run_tool(role, env=env)
            self.assertNotIn("hook ran", self.log)

    def test_failure_is_early_and_output_can_be_reused(self):
        (self.root / "b").write_text(f"api {self.api} api\n")
        out = self.run_tool("b", "--combine-tags", failure="at least two projects")
        self.assertNotIn("Processing", self.log)
        self.assertFalse(out.parent.exists())
        self.run_tool("b")
        self.run_tool("b", failure="File exists")
        self.assertTrue(out.exists())


if __name__ == "__main__":
    unittest.main()
