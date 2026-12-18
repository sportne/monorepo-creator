"""Standalone migration files, including the examples shown in the README."""
import json
import subprocess

from test_interleave import at, change
from test_migration import ENV, SCRIPT, MigrationCase, commit, git


class ConfigFiles(MigrationCase):
    def setUp(self):
        super().setUp()
        self.config = self.root / "my settings"
        self.config.mkdir()
        self.caller = self.root / "other working directory"
        self.caller.mkdir()
        examples = SCRIPT.parents[1] / "config"
        self.b = json.loads((examples / "migration-b.example.json").read_text())
        self.a = json.loads((examples / "migration-a.example.json").read_text())
        self.a["input"] = "../migration-b/transfer"
        for side, config in (("b", self.b), ("a", self.a)):
            for project in config["projects"]:
                project["source"] = f"../legacy {side}/{project['id']}.git"

    def sources(self):
        for i, project in enumerate(self.b["projects"]):
            name = project["id"]
            up = self.root / "legacy b" / (name + ".git")
            down = self.root / "legacy a" / (name + ".git")
            git(self.root, "init", "-qb", "main", up)
            with at(i + 1):
                (up / "data").write_bytes(b"x" * 500001)
                commit(up, "first")
            git(up, "tag", "v1.0.0")
            change(up, 3 + i, "data", name)
            if i == 0:
                git(up, "tag", "v1.0.1")
            git(self.root, "clone", "-q", "--no-local", up, down)
            git(down, "switch", "-qc", "main-plus")
            change(down, 5 + i, "private", name + "-plus")

    def invoke(self, data, *flags, failure=None):
        path = self.config / "migration.local.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        result = subprocess.run(["bash", SCRIPT, *flags, path], cwd=self.caller, env=ENV,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if failure:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(failure, result.stdout)
            self.assertNotIn("Traceback", result.stdout)
        else:
            self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout

    def test_readme_preview_build_import_and_flag_equivalence(self):
        self.sources()
        preview = self.invoke(self.b, "analyze-tags")
        self.assertIn("v1.0.1\tv1.0.1\tv1.0.0", preview)
        self.assertFalse((self.root / "migration-b").exists())
        self.invoke(self.b)
        self.invoke(self.a)
        up = self.root / "migration-b/monorepo"
        down = self.root / "migration-a/monorepo"
        self.assertEqual(git(down, "branch", "--show-current"), b"main-plus")
        self.assertEqual(git(down, "branch", "--format=%(refname:short)").splitlines(),
                         [b"main", b"main-plus"])
        for ref in git(up, "show-ref").splitlines():
            oid, name = ref.split()
            self.assertEqual(git(down, "rev-parse", name.decode()), oid)
        self.assertEqual(git(down, "diff", "--name-only", "main", "main-plus").splitlines(),
                         [b"api/private", b"web/private"])
        self.assertIn(b"Historical file omitted", git(up, "show", "v1.0.1:web/data"))
        self.assertFalse((down.parent / "transfer").exists())
        # Compare with the original CLI using the same sources via file URLs.
        (self.root / "b").write_text("".join(
            f"{name} {(self.root / 'legacy b' / (name + '.git')).as_uri()} {name}\n"
            for name in ("api", "web")))
        cli = self.run_tool("b", "--history", "interleave", "--large-files", "shrink",
                            "--threshold-bytes", "500000", "--combine-tags", "--tag-strategy",
                            "carry-forward", "--version-order", "components", "--tag-prefix", "v")
        self.assertEqual(git(up, "show-ref"), git(cli, "show-ref"))
        self.invoke(self.b, failure="File exists")

    def test_select_tags_protect_and_skip_one_private_branch(self):
        self.sources()
        self.b.update(protect_tag="v1.0.0", combine_tags=False, combine_tag=["v1.0.1"],
                      tag_prefix="", version_order="semantic", history="merge", large_files="remove")
        self.a["projects"][1]["downstream_ref"] = "-"
        preview = self.invoke(self.b, "analyze-tags").splitlines()
        self.assertEqual(preview, ["Release\tapi\tweb", "1.0.1\tv1.0.1\tv1.0.0"])
        self.invoke(self.b, "--config")
        self.invoke(self.a)
        down = self.root / "migration-a/monorepo"
        self.assertFalse(git(down, "tag", "-l", "1.0.0"))
        self.assertEqual(git(down, "show", "1.0.1:web/data"), b"x" * 500001)
        self.assertFalse((down / "web/private").exists())
        self.assertTrue((down / "api/private").exists())

    def test_disable_combined_tags_and_standalone_preview(self):
        self.sources()
        self.invoke(dict(role="analyze-tags", projects=self.b["projects"]))
        strict = dict(self.b, tag_strategy="strict", version_order=None, tag_prefix=None)
        self.assertEqual(self.invoke(strict, "analyze-tags").splitlines(),
                         ["Release\tapi\tweb", "v1.0.0\tv1.0.0\tv1.0.0"])
        self.b["combine_tags"] = False
        self.assertIn("disabled", self.invoke(self.b, "analyze-tags"))
        self.invoke(self.b)
        up = self.root / "migration-b/monorepo"
        self.assertFalse(git(up, "tag", "-l", "v*"))
        self.assertTrue(git(up, "tag", "-l", "api-v1.0.1"))

    def test_invalid_settings_never_start_migration(self):
        for data, expected in [
            ('{"role":"b","role":"a"}', "Duplicate JSON key"),
            (dict(self.b, threshold_byte=1), "Unknown option"),
            (dict(self.b, threshold_bytes=True), "positive integer"),
            (dict(self.b, combine_tags="false"), "true, false or null"),
            (dict(self.b, combine_tag="v1"), "array"),
            (dict(self.b, combine_tag=["v1"]), "not allowed"),
            (dict(self.b, history="bogus"), "invalid choice"),
            (dict(self.a, history="merge"), "Unknown option"),
            (dict(self.b, projects=self.a["projects"]), "downstream_ref"),
            (dict(self.b, projects=[]), "nonempty array"),
            (dict(self.b, projects=[self.b["projects"][0]] * 2), "duplicate project"),
            (dict(self.b, output=""), "nonempty string"),
            ({k: v for k, v in self.a.items() if k != "input"}, "--input"),
        ]:
            with self.subTest(expected=expected):
                self.invoke(data, failure=expected)
        self.invoke(self.a, "analyze-tags", failure="Use B's config")
        for role in ("a", "b"):
            self.assertFalse((self.root / ("migration-" + role)).exists())
