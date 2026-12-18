"""One-time migration. All destructive Git operations run in disposable clones."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass

from git_tools import check, check_scratch, git, resolve, tag_objects
import interleave
import migration_config
import release_tags
import versions

ROOT = Path(__file__).resolve().parents[1]
FILTER = ROOT / "3rd-party/git-filter-repo.py"
CALLBACK = ROOT / "scripts/large_files.callback"
SNAPSHOT_CALLBACK = ROOT / "scripts/downstream_snapshot.callback"
MAIN = "refs/heads/main"
PLUS = "refs/heads/main-plus"


@dataclass(frozen=True)
class Project:
    key: str
    url: str
    folder: str
    ref: str = MAIN
    plus: str = "main-plus"


def isolate_git():
    # A hook or wrapper may export GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE,
    # etc. Changing cwd alone then leaves Git targeting the caller's repo.
    # Clear them once for the CLI, including filter-repo and its children.
    for key in git(None, "rev-parse", "--local-env-vars").splitlines():
        os.environ.pop(key, None)
    # These reach every Git process, including those run by filter-repo.
    settings = {
        # A user's hooks must not veto or react to commits in disposable clones.
        "core.hooksPath": os.devnull,
        # Old commits can have malformed dates that Git rewrites faithfully.
        # They cannot be repaired here without altering history. Corruption and
        # all other fsck errors still stop the migration.
        "fsck.badTimezone": "warn",
        "fsck.zeroPaddedDate": "warn",
    }
    os.environ["GIT_CONFIG_COUNT"] = str(len(settings))
    for i, (key, value) in enumerate(settings.items()):
        os.environ[f"GIT_CONFIG_KEY_{i}"] = key
        os.environ[f"GIT_CONFIG_VALUE_{i}"] = value
    # The scratch repositories have no remote to download LFS objects from.
    os.environ["GIT_LFS_SKIP_SMUDGE"] = "1"


def downstream_ref(value):
    if re.fullmatch(r"[0-9a-f]{40}", value):
        return value
    ref = value if value.startswith(("refs/heads/", "refs/tags/")) else "refs/heads/" + value
    git(ROOT, "check-ref-format", ref)
    return ref


def projects(rows):
    result = {}
    folders = set()
    for location, fields in rows:
        check(3 <= len(fields) <= 5, f"{location}: expected 3 to 5 fields")
        p = Project(*fields)
        for name in (p.key, p.folder):
            check(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name),
                  f"{location}: invalid project ID or top-level folder {name!r}")
        check(p.key not in result and p.folder.casefold() not in folders,
              f"{location}: duplicate project ID or folder")
        check(p.ref == MAIN or p.ref.startswith("refs/tags/"),
              f"{location}: use refs/heads/main or refs/tags/<name>")
        git(ROOT, "check-ref-format", p.ref)
        result[p.key] = p
        folders.add(p.folder.casefold())
    check(result, "No projects configured")
    return result


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tree(repo, ref):
    return git(repo, "rev-parse", "--verify", ref + "^{tree}")


def tag_names(repo, *tips):
    return git(repo, "for-each-ref", "--format=%(refname)",
               *("--merged=" + tip for tip in tips), "refs/tags").splitlines()


def select_history(repo, base, plus):
    """Keep only the selected tips and commit tags reachable from them."""
    check_scratch(repo, bare=True)
    tips = {MAIN: base}
    if plus:
        tips[PLUS] = plus
    tags = set(tag_names(repo, *tips.values()))
    refs = git(repo, "for-each-ref", "--format=%(refname)").splitlines()
    updates = [f"delete {ref}" for ref in refs if ref not in tips and ref not in tags]
    updates.extend(f"update {ref} {oid}" for ref, oid in tips.items())
    git(repo, "update-ref", "--stdin", data=("\n".join(updates) + "\n").encode())
    git(repo, "symbolic-ref", "HEAD", MAIN)
    return tags


def shared_cleanup_overlap(repo, base, plus, protected, limit):
    """Find large files at A's tip that B's policy cleans in shared history."""
    entries = subprocess.check_output(["git", "ls-tree", "-rlz", plus], cwd=repo)
    candidates = {}
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        metadata, path = entry.split(b"\t", 1)
        mode, _, oid, size = metadata.split()
        if mode in (b"100644", b"100755") and int(size) > limit:
            candidates.setdefault(oid.decode(), []).append(os.fsdecode(path))
    for tip in protected:
        for oid in git(repo, "ls-tree", "-r", "--format=%(objectname)", tip).splitlines():
            candidates.pop(oid, None)
    if not candidates:
        return {}

    # Match by content, even if A renamed or copied a file. Stream object IDs
    # to avoid holding the full legacy object inventory in memory.
    overlap = {}
    with subprocess.Popen(["git", "rev-list", "--objects", "--no-object-names", base],
                          cwd=repo, stdout=subprocess.PIPE, text=True) as proc:
        for line in proc.stdout:
            oid = line.rstrip()
            if oid in candidates:
                overlap[oid] = candidates[oid]
        check(proc.wait() == 0, "Could not inspect shared history for cleanup")
    return overlap


def rewrite(repo, project, policy, protected, overlap, local_trees):
    check_scratch(repo, bare=True)
    # Preserve merge topology and avoid context-dependent rewriting of abbreviated
    # commit IDs embedded in messages when A has additional objects.
    args = [sys.executable, str(FILTER), "--force", "--quiet",
            "--to-subdirectory-filter", project.folder, "--tag-rename", ":" + project.key + "-",
            "--prune-empty", "never", "--prune-degenerate", "never", "--preserve-commit-hashes"]
    env = os.environ.copy()
    sizes = repo.parent / "sizes"
    if policy["action"] != "keep":
        keep = repo.parent / "protected"
        with keep.open("wb") as out:
            for tip in protected:
                subprocess.run(["git", "ls-tree", "-r", "--format=%(objectname)", tip],
                               cwd=repo, stdout=out, check=True)
        env.update(MIGRATION_PROTECTED=str(keep), MIGRATION_SIZES=str(sizes),
                   MIGRATION_LIMIT=str(policy["bytes"]),
                   MIGRATION_ACTION=policy["action"])
        args.extend(["--file-info-callback", str(CALLBACK)])
        if overlap:
            # A's local protections must never change a shared commit.
            ids = set(keep.read_text().splitlines()).difference(overlap)
            keep.write_text("\n".join(sorted(ids)))
        if local_trees:
            env.update(MIGRATION_LOCAL_TREES=json.dumps(local_trees),
                       MIGRATION_FOLDER=project.folder)
            args.extend(["--commit-callback", str(SNAPSHOT_CALLBACK)])
    subprocess.run(args, cwd=repo, env=env, check=True)
    lines = (repo / "filter-repo/commit-map").read_text().splitlines()
    changed = [int(line) for line in sizes.read_text().splitlines()] if sizes.exists() else []
    stats = dict(blobs=len(changed), original_bytes=sum(changed))
    print(f"  {stats['blobs']} historical blobs changed ({stats['original_bytes']} raw bytes)")
    return dict(line.split() for line in lines[1:]), stats


def select_downstream(repo, p, base):
    """A's mirrored main bounds the upstream history admitted through main-plus."""
    mirror = resolve(repo, MAIN)
    git(repo, "merge-base", "--is-ancestor", base, mirror)
    if p.plus == "-":
        return None
    plus = resolve(repo, downstream_ref(p.plus))
    # All history shared with the mirror must be reachable from B's cutover.
    # Include every merge base so this also covers criss-cross merges.
    common = git(repo, "merge-base", "--all", mirror, plus).splitlines()
    extra = git(repo, "rev-list", "-1", *common, "--not", base)
    check(not extra, f"{p.key}: {p.plus} includes upstream history outside B's cutover "
          f"({extra}). Select an earlier A-local tag or commit in column five.")
    return plus


def clone_source(repo, p):
    # --no-local prevents object hardlinks and alternates for local sources.
    git(None, "clone", "--quiet", "--no-local", "--bare", "--", p.url, str(repo))
    check_scratch(repo, bare=True)
    check(git(repo, "rev-parse", "--is-shallow-repository") == "false",
          f"{p.key}: full source history required")


def check_submodules(repo, p, *tips):
    """Git reads .gitmodules only at the root, so moved submodules cannot work."""
    # A combined diff lists a merge's entry only if it differs from every parent,
    # so any submodule appears in the commit that introduced it.
    args = ["git", "-c", "log.showRoot=true", "-c", "log.showSignature=false", "log",
            "--format=%H", "--raw", "-c", "--no-renames", "--ignore-submodules=none", *tips, "--"]
    with subprocess.Popen(args, cwd=repo, stdout=subprocess.PIPE) as proc:
        for line in proc.stdout:
            if not line.startswith(b":"):
                commit = line.strip() or commit
                continue
            metadata, _, path = line.rstrip(b"\n").partition(b"\t")
            # One mode per parent, then the mode in this commit.
            if metadata.split()[metadata.count(b":")] == b"160000":
                proc.kill()
                raise ValueError(f"{p.key}: submodules are not supported. Commit {commit.decode()} "
                                 f"contains one at {os.fsdecode(path)}")
        check(proc.wait() == 0, f"{p.key}: could not inspect history for submodules")


def prepare(repo, p, policy, shared, interleaved, versioned):
    clone_source(repo, p)
    plus = None
    if shared:
        base = shared["source"]
        if p.ref != MAIN:
            check(resolve(repo, p.ref) == base, f"{p.key}: shared tag does not match B")
        plus = select_downstream(repo, p, base)
    else:
        base = resolve(repo, p.ref)
        if p.ref != MAIN:
            git(repo, "merge-base", "--is-ancestor", base, MAIN)
    check_submodules(repo, p, base, *([plus] if plus else []))

    tag = None
    protected = [base]
    if policy["protect_tag"]:
        tag = resolve(repo, "refs/tags/" + policy["protect_tag"])
        git(repo, "merge-base", "--is-ancestor", tag, base)
        if shared:
            check(tag == shared["protected_tag"], f"{p.key}: protected tag differs from B")
        protected.append(tag)

    expected = tree(repo, base)
    overlap = {}
    local_trees = {}
    integration = None
    if shared:
        originals = set(git(repo, "rev-list", base).splitlines())
        check(originals == shared["commits"].keys(),
              f"{p.key}: B's commit map does not cover exactly the shared history")
    if plus:
        # Compute the expected result BEFORE cleanup. A filtered merge must never
        # silently resolve a conflict or change the result of the original merge.
        expected = git(repo, "merge-tree", "--write-tree", base, plus).splitlines()[0]
        if policy["action"] != "keep":
            overlap = shared_cleanup_overlap(repo, base, plus, protected, policy["bytes"])
        # A reference that is itself a shared ancestor must retain B's ID.
        if plus not in shared["commits"]:
            protected.append(plus)
            # Preserve the original A-only snapshot, including files it
            # inherited from an ancestor that was subsequently cleaned.
            local_trees[plus] = tree(repo, plus)
            if git(repo, "merge-base", base, plus) != base:
                # Merging again in the monorepo can invent a conflict. Cleanup
                # may have replaced the merge base, and Git may mistake code
                # moved between projects for a renamed directory. Record the
                # clean merge of the unfiltered sources here instead.
                integration = git(repo, "commit-tree", expected, "-p", plus, "-p", base,
                                  "-m", f"Merge upstream cutover into {p.key} on A")
                local_trees[integration] = expected
    snapshots = {tip: tree(repo, tip) for tip in protected}
    tags = select_history(repo, base, integration or plus)
    names = {ref[len("refs/tags/"):] for ref in tags}
    if versioned:
        targets = versions.tag_commits(repo, sorted(names))
        if shared:
            for name, oid in shared.get("tag_commits", {}).items():
                check(targets.setdefault(name, oid) == oid, f"{p.key}: tag collision at refs/tags/{p.key}-{name}")
    mapping, stats = rewrite(repo, p, policy, protected, overlap, local_trees)
    expected_tags = {"refs/tags/" + p.key + "-" + ref[len("refs/tags/"):] for ref in tags}
    check(set(tag_objects(repo)) == expected_tags, f"{p.key}: tag set changed during filtering")
    if shared and not interleaved:
        check(mapping.get(base) == shared["filtered"] and
              all(mapping.get(old) == new for old, new in shared["commits"].items()),
              f"{p.key}: shared history differs from B. Check the toolkit and source history.")
    for old, original in snapshots.items():
        verify_folder(repo, mapping[old], p.folder, original)
    record = dict(folder=p.folder, ref=p.ref, source=base, filtered=resolve(repo, MAIN),
                  commits=mapping, plus=plus, expected_tree=expected, base_tree=snapshots[base],
                  protected_tag=tag, cleanup=stats)
    if integration:
        record["integration"] = mapping.pop(integration)
        verify_folder(repo, record["integration"], p.folder, expected)
    if overlap:
        record["cleanup_overlap"] = overlap
        for oid, paths in sorted(overlap.items()):
            print(f"WARNING: {p.key}: A's selection uses {paths!r} ({oid}) cleaned by B "
                  f"({policy['action']}). Keeping B's history and the original merge result "
                  "on A. See cleanup_overlap in local-report.json.",
                  file=sys.stderr)
    if versioned:
        record["tag_commits"] = targets
    return record, names


def verify_folder(repo, commit, folder, expected):
    empty = git(repo, "hash-object", "-t", "tree", "--stdin", data=b"")
    entry = git(repo, "ls-tree", "--format=%(objectname)", commit, "--", folder)
    check((entry or empty) == expected,
          f"{folder}: migrated tree differs from the unfiltered source. "
          "Check the merge or retry with --large-files keep.")


def integrate(mono, repo, p, downstream, first):
    check_scratch(mono, bare=False)
    tip = PLUS if downstream and p.plus != "-" else MAIN
    commit = resolve(repo, tip)
    tags = tag_objects(repo)
    existing = tag_objects(mono)
    specs = [tip]
    for ref in tags:
        if ref not in existing:
            specs.append(f"{ref}:{ref}")
            continue
        # B owns shared tag metadata. Two distinct annotations can point to
        # the same rewritten commit. Never overwrite B's tag with A's copy.
        if tags[ref] != existing[ref]:
            check(downstream and resolve(repo, ref) == resolve(mono, ref),
                  f"{p.key}: tag collision at {ref}: different target commits")
        tags[ref] = existing[ref]
    git(mono, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--stdin",
        str(repo), data=("\n".join(specs) + "\n").encode())
    imported = tag_objects(mono)
    for ref, expected in tags.items():
        check(imported.get(ref) == expected,
              f"{p.key}: tag collision at {ref}")
    if downstream and p.plus == "-":
        return
    if first and not downstream:
        git(mono, "reset", "--hard", commit)
    else:
        options = [] if downstream else ["--allow-unrelated-histories"]
        git(mono, "merge", "--no-ff", "--no-edit", *options, "-m",
            f"Integrate {p.key} into {'main-plus' if downstream else 'main'}", commit)


def import_main(mono, incoming, config):
    check_scratch(mono, bare=False)
    manifest = json.loads((incoming / "manifest.json").read_text())
    history = manifest.get("history", "merge")
    if manifest["version"] == 3:
        check(history in ("merge", "interleave") and manifest["tag_strategy"] == "carry-forward"
              and manifest["version_order"] in ("components", "semantic")
              and manifest["tag_prefix"] in ("v", "V", "") and isinstance(manifest["combine_tags"], bool)
              and isinstance(manifest["combined_tags"], dict), "Invalid carry-forward manifest")
    else:
        check((manifest["version"], history) in ((1, "merge"), (2, "interleave"))
              and "tag_strategy" not in manifest, "Unsupported manifest version or history strategy")
    policy = manifest["policy"]
    check(policy["action"] in ("keep", "remove", "shrink") and policy["bytes"] > 0,
          "Invalid cleanup policy")
    check(set(config) == set(manifest["projects"]), "Project list differs from B")
    for key, p in config.items():
        shared = manifest["projects"][key]
        check((p.folder, p.ref) == (shared["folder"], shared["ref"]),
              f"{key}: folder or shared ref differs from B")
    bundle = incoming / "main.bundle"
    check(sha256(bundle) == manifest["sha256"], "Bundle checksum mismatch")
    git(mono, "bundle", "verify", str(bundle))
    git(mono, "fetch", "--quiet", "--no-tags", str(bundle), MAIN, "refs/tags/*:refs/tags/*")
    check(resolve(mono, "FETCH_HEAD") == manifest["main"], "Bundle main differs from manifest")
    if manifest["version"] == 3:
        release_tags.verify_inventory(mono, manifest)
    git(mono, "reset", "--hard", "FETCH_HEAD")
    git(mono, "switch", "-q", "-c", "main-plus")
    return manifest


def analyze_tags(config, args):
    """Preview B's selected histories without filtering or creating an output."""
    projects = {}
    if hasattr(args, "combine_tag"):  # Preview the exact settings in a B file.
        common, order, prefix = release_options(args, None)
        requested = args.combine_tag
        if not common and not requested:
            print("Combined release tags are disabled.")
            return
        check(len(config) >= 2, "Combined tags require at least two projects")
    else:
        common, requested = True, []
        order = args.version_order or "components"
        prefix = "v" if args.tag_prefix is None else args.tag_prefix
    for key, project in sorted(config.items()):
        with tempfile.TemporaryDirectory() as scratch:
            repo = Path(scratch).resolve() / "source.git"
            clone_source(repo, project)
            base = resolve(repo, project.ref)
            git(repo, "merge-base", "--is-ancestor", base, MAIN)
            check_submodules(repo, project, base)
            names = [ref[len("refs/tags/"):] for ref in tag_names(repo, base)]
            projects[key] = versions.tag_commits(repo, names)
    if order:
        plan, skipped = versions.plan(projects, order, prefix, requested)
        versions.warn_ignored(skipped)
    else:
        plan = release_tags.strict_plan({k: set(v) for k, v in projects.items()}, common, requested)
    print("Release", *projects, sep="\t")
    for name, sources in plan.items():
        print(name, *(sources.get(key, "-") for key in projects), sep="\t")


def release_options(args, shared):
    automatic = args.combine_tags or (not args.combine_tag and bool(shared and shared.get("combine_tags")))
    strategy = args.tag_strategy
    if shared and "combined_tags" in shared:
        upstream = shared.get("tag_strategy", "strict")
        check(strategy in (None, upstream), "Tag strategy differs from B")
        strategy = upstream
    if args.disable_automatic_tags:
        # An explicit false in JSON overrides automatic selection, but A
        # must still verify all existing releases against B's settings.
        automatic = False
        if not shared or "version_order" not in shared:
            return False, None, None
    if strategy == "carry-forward" or args.version_order or args.tag_prefix is not None:
        check(strategy != "strict", "Version ordering and prefixes require carry-forward")
        if shared and shared.get("tag_strategy") == "carry-forward":
            check(args.version_order in (None, shared["version_order"]) and
                  args.tag_prefix in (None, shared["tag_prefix"]), "Version settings differ from B")
            return automatic, shared["version_order"], shared["tag_prefix"]
        prefix = "v" if args.tag_prefix is None else args.tag_prefix
        return not args.combine_tag, args.version_order or "components", prefix
    return automatic or (args.tag_strategy == "strict" and not args.combine_tag), None, None


@contextmanager
def new_output(output):
    """Work inside a new directory, and free its name for a retry on failure."""
    output.mkdir(parents=True, exist_ok=False)
    try:
        with tempfile.TemporaryDirectory(dir=output) as scratch:
            yield Path(scratch)
    except BaseException:
        try:
            output.rmdir()  # Succeeds only when empty.
        except OSError:
            pass
        raise


def migrate(args):
    isolate_git()
    config = projects(args.project_rows)
    if args.role == "analyze-tags":
        return analyze_tags(config, args)
    output = args.output.resolve()
    downstream = args.role == "a"
    with new_output(output) as scratch:
        mono = scratch / "monorepo"
        git(None, "init", "-q", "-b", "main", str(mono))
        shared = import_main(mono, args.input.resolve(), config) if downstream else None
        if downstream:
            policy = shared["policy"]
        else:
            check(args.threshold_bytes > 0, "Threshold must be positive")
            if args.protect_tag:
                git(ROOT, "check-ref-format", "refs/tags/" + args.protect_tag)
            policy = dict(action=args.large_files, bytes=args.threshold_bytes,
                          protect_tag=args.protect_tag)
        interleaved = (shared.get("history") if downstream else args.history) == "interleave"
        inherited = shared.get("combined_tags", {}) if downstream else {}
        common, order, prefix = release_options(args, shared)
        combining = bool(common or args.combine_tag or inherited or order)
        check(not combining or len(config) >= 2, "Combined tags require at least two projects")
        if downstream:
            imported_tags = tag_objects(mono)
        stage = scratch / "interleaved.git"
        records = {}
        for i, (key, project) in enumerate(config.items()):
            print(f"Processing {key} into {project.folder}/", flush=True)
            with tempfile.TemporaryDirectory(dir=scratch) as work:
                repo = Path(work) / "source.git"
                source = shared["projects"][key] if downstream else None
                record, tags = prepare(repo, project, policy, source, interleaved, bool(order))
                if combining:
                    # Keep exact membership. Project IDs can themselves contain
                    # hyphens, so splitting the final tag names is ambiguous.
                    if source:
                        tags.update(source.get("tags", []))
                    record["tags"] = sorted(tags)
                records[key] = record
                if interleaved:
                    interleave.collect(stage, repo, i)
                else:
                    integrate(mono, repo, project, downstream, first=(i == 0))
        if interleaved:
            interleave.finish(stage, mono, records, shared)

        main = resolve(mono, MAIN)
        if downstream:
            check(main == shared["main"], "Imported main changed")
            git(mono, "merge-base", "--is-ancestor", MAIN, PLUS)
        for record in records.values():
            verify_folder(mono, MAIN, record["folder"], record["base_tree"])
            git(mono, "merge-base", "--is-ancestor", record["filtered"], MAIN)
            if record["plus"]:
                git(mono, "merge-base", "--is-ancestor", record["commits"][record["plus"]], PLUS)
            verify_folder(mono, "HEAD", record["folder"], record["expected_tree"])
        if combining:
            releases = release_tags.combine(mono, records, common, args.combine_tag, shared, order, prefix)
        if downstream:
            final_tags = tag_objects(mono)
            for ref, oid in imported_tags.items():
                check(final_tags.get(ref) == oid, f"Imported tag changed: {ref}")
        git(mono, "fsck", "--full", "--no-dangling")
        check(not git(mono, "status", "--porcelain"), "Dirty output tree")
        report = dict(version=1, main=main, policy=policy, projects=records)
        if interleaved:
            report.update(version=2, history="interleave")
        if combining:
            report.update(releases)
            if order:
                report.update(version=3, history="interleave" if interleaved else "merge")
        if downstream:
            report["main_plus"] = resolve(mono, PLUS)
            result = destination = scratch / "local-report.json"
        else:
            result = transfer = scratch / "transfer"
            transfer.mkdir()
            bundle = transfer / "main.bundle"
            git(mono, "bundle", "create", str(bundle), MAIN, "--tags")
            git(mono, "bundle", "verify", str(bundle))
            report["sha256"] = sha256(bundle)
            destination = transfer / "manifest.json"
        destination.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        result.rename(output / result.name)
        mono.rename(output / mono.name)
    print(f"Verified {output / 'monorepo'} (main {main})")


def cli():
    parser = argparse.ArgumentParser(
        description=__doc__,
        usage="%(prog)s FILE.json | %(prog)s {b,a,analyze-tags} [options]",
        epilog="Use a standalone JSON file, or analyze-tags FILE.json to preview B's releases. "
               "See config/migration-b.example.json and config/migration-a.example.json.")
    roles = parser.add_subparsers(dest="role", required=True, prog=parser.prog)
    b = roles.add_parser("b", help="Build main and a one-way transfer package")
    b.add_argument("--history", choices=["merge", "interleave"], default="merge",
                   help="Merge project histories (default) or interleave historical snapshots")
    b.add_argument("--large-files", choices=["keep", "remove", "shrink"], default="keep")
    b.add_argument("--threshold-bytes", type=int, default=500_000)
    b.add_argument("--protect-tag", help="Also protect this tag in every project")
    a = roles.add_parser("a", help="Import B's main and merge local main-plus histories")
    a.add_argument("--input", type=Path, required=True, help="Local copy of B's transfer directory")
    preview = roles.add_parser("analyze-tags", help="Preview release tags on B",
                               epilog="Use analyze-tags FILE.json to preview a complete B config.")
    for role in (a, b, preview):
        role.add_argument("--config", type=Path, default=ROOT / "config/repos.conf")
        role.add_argument("--version-order", choices=["components", "semantic"],
                          help="Compare dot/hyphen components (default) or use SemVer 2.0.0")
        role.add_argument("--tag-prefix", choices=["v", "V", ""], metavar="PREFIX",
                          help="Prefix for versioned release tags (v, V or empty)")
    for role in (a, b):
        role.add_argument("--tag-strategy", choices=["strict", "carry-forward"],
                          help="Match exact names (default) or carry earlier versions forward")
        tags = role.add_mutually_exclusive_group()
        tags.add_argument("--combine-tags", action="store_true",
                          help="Combine all eligible release tags")
        tags.add_argument("--combine-tag", action="append", default=[], metavar="NAME",
                          help="Combine this release (repeatable)")
        role.add_argument("--output", type=Path, required=True, help="A new directory")
    try:
        migrate(migration_config.parse_args(parser, sys.argv[1:]))
    except (ValueError, OSError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Migration stopped: {exc}")


if __name__ == "__main__":
    cli()
