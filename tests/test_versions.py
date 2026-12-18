"""Ordering, release selection and one-way transfer of carry-forward tags."""
import json
import subprocess
import sys
import unittest

from test_interleave import change
from test_migration import ENV, SCRIPT, MigrationCase, git

sys.path.insert(0, str(SCRIPT.parent))
from versions import plan, version_key


class Ordering(unittest.TestCase):
    def test_sprint_numbers_and_first_differing_component(self):
        base = "2.1.0.1.2.21.0"
        ordered = [base, base + "-9", base + "-alpha", base + "-sprint-9",
                   base + "-sprint-10", base + "-sprint-55", "2.1.0.1.2.21.1", "2.1.0.1.2.22.0"]
        keys = [version_key(name, "components") for name in ordered]
        self.assertEqual(keys, sorted(set(keys)))
        self.assertEqual(len(keys[5]), 9)
        self.assertEqual(keys[5], version_key("V" + base + ".SPRINT-055", "components"))
        self.assertEqual(keys[5], version_key("v" + ordered[5], "components"))
        for invalid in ("", "v", "vv2", "v1..0", "1--1", "before-refactor", "1/2"):
            self.assertIsNone(version_key(invalid, "components"))

    def test_semantic_precedence_and_validation(self):
        names = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta",
                 "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0", "1.1.0"]
        keys = [version_key(name, "semantic") for name in names]
        self.assertEqual(keys, sorted(set(keys)))
        self.assertEqual(keys[-2], version_key("V1.0.0+build.003", "semantic"))
        self.assertLess(version_key("1.0.0-B", "semantic"), version_key("1.0.0-a", "semantic"))
        for invalid in ("1.2", "1.2.3.4", "01.0.0", "1.0.00", "1.0.0-01",
                        "1.0.0-", "1.0.0+", "1.0.0-a..b", "1.0.0+build_1"):
            self.assertIsNone(version_key(invalid, "semantic"))

    def test_equivalent_tags_must_agree(self):
        projects = {"api": {"v1.2.3": "x", "1.2.3": "x"}, "web": {"V1.2.3": "y"}}
        for order in ("semantic", "components"):
            releases, _ = plan(projects, order, "v")
            self.assertEqual(releases, {"v1.2.3": {"api": "1.2.3", "web": "V1.2.3"}})
        projects["api"]["1.2.3+linux"] = "z"
        with self.assertRaisesRegex(ValueError, "ambiguous version"):
            plan(projects, "semantic", "v")


class CarryForward(MigrationCase):
    def setUp(self):
        super().setUp()
        self.api, self.web = self.root / "api", self.root / "web"
        for repo in (self.api, self.web):
            git(self.root, "init", "-qb", "main", repo)
        (self.root / "b").write_text(f"api {self.api} backend\nweb {self.web} ui\n")
        change(self.api, 1, "file", "first")
        git(self.api, "tag", "2.5.3")
        git(self.api, "tag", "v2.5.3")
        git(self.api, "tag", "before-refactor")
        change(self.web, 2, "file", "released web")
        git(self.web, "tag", "-am", "web release", "V2.5.4")
        change(self.web, 3, "file", "untagged web")
        change(self.api, 4, "file", "next")
        git(self.api, "tag", "v2.5.6")

    def transfer(self, history):
        ax, ay = self.root / "ax", self.root / "ay"
        for src, dst in ((self.api, ax), (self.web, ay)):
            git(self.root, "clone", "-q", "--no-local", src, dst)
            git(dst, "switch", "-qc", "main-plus")
            change(dst, 5, "file", "private " + src.name)
        git(ay, "tag", "-d", "V2.5.4")
        git(ay, "tag", "v2.5.5")
        git(ax, "tag", "2.5.7")
        (self.root / "a").write_text(f"web {ay} ui\napi {ax} backend\n")
        up = self.run_tool("b", "--history", history, "--combine-tags", "--tag-strategy", "carry-forward")
        down = self.run_tool("a")
        b = json.loads((up.parent / "transfer/manifest.json").read_text())
        a = json.loads((down.parent / "local-report.json").read_text())
        self.assertEqual(b["version_order"], "components")
        self.assertEqual(b["ignored_tags"], {"api": ["before-refactor"]})
        self.assertEqual(b["release_sources"], {
            "v2.5.3": {"api": "2.5.3"},
            "v2.5.4": {"api": "2.5.3", "web": "V2.5.4"},
            "v2.5.6": {"api": "v2.5.6", "web": "V2.5.4"}})
        for name, source in b["release_sources"].items():
            self.assertEqual(a["release_sources"][name], source)
        self.assertEqual(a["release_sources"]["v2.5.7"], {"api": "2.5.7", "web": "v2.5.5"})
        for line in git(up, "show-ref").splitlines():
            oid, ref = line.split()
            self.assertEqual(git(down, "rev-parse", ref.decode()), oid)
        for tag in ("api-v2.5.3", "api-2.5.3", "api-before-refactor", "web-V2.5.4"):
            self.assertTrue(git(up, "tag", "-l", tag))
        self.assertFalse(git(up, "tag", "-l", "v2.5.5"))
        self.assertEqual(git(up, "ls-tree", "--name-only", "v2.5.3"), b"backend")
        self.assertEqual(git(down, "show", "v2.5.6:ui/file"), b"released web")
        self.assertEqual(git(down, "show", "v2.5.7:ui/file"), b"private web")
        self.assertEqual(git(down, "show", "v2.5.5:backend/file"), b"first")
        self.assertEqual(git(down, "show", "main:ui/file"), b"untagged web")

    def test_merge(self):
        self.transfer("merge")

    def test_interleave(self):
        self.transfer("interleave")

    def test_explicit_release_and_manifest_verification(self):
        up = self.run_tool("b", "--combine-tag", "V2.5.6", "--version-order", "semantic",
                           "--tag-prefix", "")
        self.assertEqual(git(up, "tag", "-l", "2.*"), b"2.5.6")
        self.assertEqual(git(up, "show", "2.5.6:ui/file"), b"released web")
        (self.root / "a").write_text(f"api {self.api} backend refs/heads/main -\n"
                                    f"web {self.web} ui refs/heads/main -\n")
        down = self.run_tool("a")
        self.assertEqual(git(up, "rev-parse", "2.5.6"), git(down, "rev-parse", "2.5.6"))
        self.run_tool("a", "--version-order", "components", suffix="-wrong", failure="differ from B")
        path = up.parent / "transfer/manifest.json"
        manifest = json.loads(path.read_text())
        del manifest["release_sources"]["2.5.6"]["web"]
        path.write_text(json.dumps(manifest))
        self.run_tool("a", failure="Inconsistent release sources", suffix="-tampered")

    def test_semantic_changes_selected_snapshot(self):
        git(self.api, "tag", "v2.5.6-rc.1", "main~1")
        git(self.web, "tag", "2.5.7")
        regular = self.run_tool("b", "--tag-strategy", "carry-forward")
        semver = self.run_tool("b", "--version-order", "semantic", suffix="-semver")
        self.assertEqual(git(regular, "show", "v2.5.7:backend/file"), b"first")
        self.assertEqual(git(semver, "show", "v2.5.7:backend/file"), b"next")

    def test_preview_and_ambiguous_or_missing_versions(self):
        before = git(self.web, "show-ref")
        result = subprocess.run(["bash", SCRIPT, "analyze-tags", "--config", self.root / "b"],
                                env=ENV, cwd=self.root, capture_output=True, text=True, check=True)
        self.assertIn("v2.5.3\t2.5.3\t-", result.stdout)
        self.assertIn("v2.5.6\tv2.5.6\tV2.5.4", result.stdout)
        self.assertIn("before-refactor", result.stderr)
        self.assertEqual(before, git(self.web, "show-ref"))
        self.run_tool("b", "--tag-strategy", "carry-forward", "--combine-tag", "v2.5.5",
                      failure="No project has a reachable tag")
        git(self.api, "tag", "V2.5.3")
        self.run_tool("b", "--tag-strategy", "carry-forward", suffix="-conflict",
                      failure="ambiguous version tags")

    def test_sprint_series_and_cleanup(self):
        base = "2.1.0.1.2.21.0"
        git(self.api, "tag", "V" + base + "-sprint-9", "main~1")
        git(self.api, "tag", base + "-sprint-10")
        git(self.web, "tag", "v" + base + "-sprint-55", "main~1")
        git(self.api, "tag", "2.1.0.1.2.21.1", "main~1")
        up = self.run_tool("b", "--tag-strategy", "carry-forward", "--tag-prefix", "V",
                           "--large-files", "remove", "--threshold-bytes", "8")
        tag = "V" + base + "-sprint-55"
        self.assertEqual(git(up, "show", tag + ":backend/file"), b"next")
        self.assertEqual(git(up, "ls-tree", "--name-only", tag), b"backend")
        self.assertEqual(git(up, "show", "V2.1.0.1.2.21.1:backend/file"), b"first")
        (self.root / "a").write_text(f"api {self.api} backend refs/heads/main -\n"
                                    f"web {self.web} ui refs/heads/main -\n")
        down = self.run_tool("a")
        self.assertEqual(git(up, "rev-parse", tag), git(down, "rev-parse", tag))

    def test_corrupt_inventory_stops_before_a_can_add_tags(self):
        up = self.run_tool("b", "--tag-strategy", "carry-forward")
        (self.root / "a").write_text((self.root / "b").read_text())
        path = up.parent / "transfer/manifest.json"
        manifest = json.loads(path.read_text())
        targets = manifest["projects"]["api"]["tag_commits"]
        targets["v2.5.6"] = targets["v2.5.3"]
        path.write_text(json.dumps(manifest))
        self.run_tool("a", failure="Bundle tag targets differ")
