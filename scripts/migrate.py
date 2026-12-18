"""One-time migration. All destructive Git operations run in disposable clones."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass

ROOT = Path(__file__).resolve().parents[1]
FILTER = ROOT / "3rd-party/git-filter-repo.py"
CALLBACK = ROOT / "scripts/large_files.callback"
MAIN = "refs/heads/main"
PLUS = "refs/heads/main-plus"


@dataclass(frozen=True)
class Project:
    key: str
    url: str
    folder: str
    ref: str = MAIN
    plus: str = "main-plus"


def git(repo, *args, data=None):
    result = subprocess.run(["git", *args], cwd=repo, input=data, stdout=subprocess.PIPE)
    if result.returncode:
        raise ValueError(f"{repo}: git {args[0]} failed. {result.stdout.decode(errors='replace')}")
    return result.stdout.decode().strip()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def projects(path):
    result = {}
    folders = set()
    for number, line in enumerate(path.read_text().splitlines(), 1):
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        location = f"{path}:{number}"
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
        if p.plus != "-":
            git(ROOT, "check-ref-format", "refs/heads/" + p.plus)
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


def resolve(repo, ref):
    return git(repo, "rev-parse", "--verify", ref + "^{commit}")


def tree(repo, ref):
    return git(repo, "rev-parse", "--verify", ref + "^{tree}")


def tag_names(repo, *tips):
    return git(repo, "for-each-ref", "--format=%(refname)",
               *("--merged=" + tip for tip in tips), "refs/tags").splitlines()


def select_history(repo, base, plus):
    """Keep only the selected tips and commit tags reachable from them."""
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


def rewrite(repo, project, policy, protected):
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
    subprocess.run(args, cwd=repo, env=env, check=True)
    lines = (repo / "filter-repo/commit-map").read_text().splitlines()
    changed = [int(line) for line in sizes.read_text().splitlines()] if sizes.exists() else []
    stats = dict(blobs=len(changed), original_bytes=sum(changed))
    print(f"  {stats['blobs']} historical blobs changed ({stats['original_bytes']} raw bytes)")
    return dict(line.split() for line in lines[1:]), stats


def prepare(repo, p, policy, shared):
    # --no-local prevents object hardlinks and alternates for local sources.
    git(None, "clone", "--quiet", "--no-local", "--bare", "--", p.url, str(repo))
    check(git(repo, "rev-parse", "--is-shallow-repository") == "false",
          f"{p.key}: full source history required")
    base = resolve(repo, p.ref)
    plus = None
    if shared:
        pinned = shared["source"]
        if p.ref == MAIN:
            # A's legacy main may have moved forward since B's export.
            git(repo, "merge-base", "--is-ancestor", pinned, base)
        else:
            check(base == pinned, f"{p.key}: shared tag does not match B")
        base = pinned
        if p.plus != "-":
            plus = resolve(repo, "refs/heads/" + p.plus)

    tag = None
    protected = [base]
    if policy["protect_tag"]:
        tag = resolve(repo, "refs/tags/" + policy["protect_tag"])
        git(repo, "merge-base", "--is-ancestor", tag, base)
        if shared:
            check(tag == shared["protected_tag"], f"{p.key}: protected tag differs from B")
        protected.append(tag)

    expected = tree(repo, base)
    if plus:
        # Compute the expected result BEFORE cleanup. A filtered merge must never
        # silently resolve a conflict or change the result of the original merge.
        expected = git(repo, "merge-tree", "--write-tree", base, plus).splitlines()[0]
        protected.append(plus)
    snapshots = {tip: tree(repo, tip) for tip in protected}
    tags = select_history(repo, base, plus)
    mapping, stats = rewrite(repo, p, policy, protected)
    expected_tags = {"refs/tags/" + p.key + "-" + ref[len("refs/tags/"):] for ref in tags}
    check(set(tag_objects(repo)) == expected_tags, f"{p.key}: tag set changed during filtering")
    if shared:
        check(mapping.get(base) == shared["filtered"] and
              all(mapping.get(old) == new for old, new in shared["commits"].items()),
              f"{p.key}: shared history differs from B. Check the filter version and "
              "protected blobs. Retry both migrations with --large-files keep if needed.")
    for old, original in snapshots.items():
        verify_folder(repo, mapping[old], p.folder, original)
    return dict(folder=p.folder, ref=p.ref, source=base, filtered=resolve(repo, MAIN),
                commits=mapping, plus=plus, expected_tree=expected, base_tree=snapshots[base],
                protected_tag=tag, cleanup=stats)


def verify_folder(repo, commit, folder, expected):
    empty = git(repo, "hash-object", "-t", "tree", "--stdin", data=b"")
    entry = git(repo, "ls-tree", "--format=%(objectname)", commit, "--", folder)
    check((entry or empty) == expected,
          f"{folder}: migrated tree differs from the unfiltered source. "
          "Check the merge or retry with --large-files keep.")


def tag_objects(repo):
    refs = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/tags")
    return dict(line.split() for line in refs.splitlines())


def integrate(mono, repo, p, downstream, first):
    # Use FETCH_HEAD so the output has no legacy remotes or temporary refs.
    tip = PLUS if downstream and p.plus != "-" else MAIN
    tags = tag_objects(repo)
    git(mono, "fetch", "--quiet", "--no-tags", str(repo), tip, "refs/tags/*:refs/tags/*")
    imported = tag_objects(mono)
    for ref, expected in tags.items():
        check(imported.get(ref) == expected,
              f"{p.key}: tag collision at {ref}")
    if downstream and p.plus == "-":
        return
    if first and not downstream:
        git(mono, "reset", "--hard", "FETCH_HEAD")
    else:
        options = [] if downstream else ["--allow-unrelated-histories"]
        git(mono, "merge", "--no-ff", "--no-edit", *options, "-m",
            f"Integrate {p.key} into {'main-plus' if downstream else 'main'}", "FETCH_HEAD")


def import_main(mono, incoming, config):
    manifest = json.loads((incoming / "manifest.json").read_text())
    check(manifest["version"] == 1, "Unsupported manifest version")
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
    git(mono, "reset", "--hard", "FETCH_HEAD")
    git(mono, "switch", "-q", "-c", "main-plus")
    return manifest


def migrate(args):
    config = projects(args.config)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    downstream = args.role == "a"
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        mono = Path(scratch) / "monorepo"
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
        records = {}
        for i, (key, project) in enumerate(config.items()):
            print(f"Processing {key} into {project.folder}/", flush=True)
            with tempfile.TemporaryDirectory(dir=scratch) as work:
                repo = Path(work) / "source.git"
                records[key] = prepare(repo, project, policy,
                                       shared["projects"][key] if downstream else None)
                integrate(mono, repo, project, downstream, first=(i == 0))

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
        git(mono, "fsck", "--full", "--no-dangling")
        check(not git(mono, "status", "--porcelain"), "Dirty output tree")
        report = dict(version=1, main=main, policy=policy, projects=records)
        if downstream:
            report["main_plus"] = resolve(mono, PLUS)
            destination = output / "local-report.json"
        else:
            transfer = output / "transfer"
            transfer.mkdir()
            bundle = transfer / "main.bundle"
            git(mono, "bundle", "create", str(bundle), MAIN, "--tags")
            git(mono, "bundle", "verify", str(bundle))
            report["sha256"] = sha256(bundle)
            destination = transfer / "manifest.json"
        destination.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        mono.rename(output / "monorepo")
    print(f"Verified {output / 'monorepo'} (main {main})")


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    roles = parser.add_subparsers(dest="role", required=True)
    b = roles.add_parser("b", help="Build main and a one-way transfer package")
    b.add_argument("--large-files", choices=["keep", "remove", "shrink"], default="keep")
    b.add_argument("--threshold-bytes", type=int, default=500_000)
    b.add_argument("--protect-tag", help="Also protect this tag in every project")
    a = roles.add_parser("a", help="Import B's main and merge local main-plus histories")
    a.add_argument("--input", type=Path, required=True, help="Local copy of B's transfer directory")
    for role in (a, b):
        role.add_argument("--config", type=Path, default=ROOT / "config/repos.conf")
        role.add_argument("--output", type=Path, required=True, help="A new directory")
    try:
        migrate(parser.parse_args())
    except (ValueError, OSError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Migration stopped: {exc}")


if __name__ == "__main__":
    cli()
