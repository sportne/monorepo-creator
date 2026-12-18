"""Create tag-only release snapshots without rewriting either branch."""
import versions
from git_tools import check, git, tag_objects


def release_commit(mono, records, name, sources, cache, *, write):
    """Hash a deterministic snapshot from the migrated project tags."""
    entries = []
    parents = []
    timestamps = []
    for key in sorted(sources):
        folder = records[key]["folder"]
        ref = f"refs/tags/{key}-{sources[key]}"
        # Peel annotated tags. An interleaved commit may contain other projects
        # at different versions, so take only this project's directory.
        if (key, ref) not in cache:
            commit, stamp = git(mono, "log", "-1", "--format=%H %ct", ref + "^{commit}", "--").split()
            subtree = git(mono, "ls-tree", "--format=%(objectname)", commit, "--", folder)
            cache[key, ref] = commit, stamp, subtree
        commit, stamp, subtree = cache[key, ref]
        if subtree:
            entries.append(f"040000 tree {subtree}\t{folder}\n")
        parents.append(commit)
        timestamps.append(int(stamp))
    root = git(mono, "mktree", data="".join(entries).encode())
    # A recomputes the ID without writing the commit. Keep release metadata
    # independent of the clock, Git identity, timezone and config order.
    identity = f"Monorepo Creator <monorepo-creator@localhost> {max(timestamps)} +0000"
    headers = [f"tree {root}"]
    headers.extend(f"parent {oid}" for oid in dict.fromkeys(parents))
    headers.extend([f"author {identity}", f"committer {identity}"])
    body = "\n".join(headers) + f"\n\nCombined release {name}\n"
    options = ["-w"] if write else []
    return git(mono, "hash-object", "-t", "commit", *options, "--stdin", data=body.encode())


def verify_inventory(mono, manifest):
    """Verify the versioned bundle's source-tag map before adding A's refs."""
    expected = {}
    for key, record in manifest["projects"].items():
        targets = record["tag_commits"]
        check(isinstance(targets, dict) and set(record["tags"]) == targets.keys(),
              f"{key}: invalid tag inventory")
        for tag, old in targets.items():
            expected[f"{key}-{tag}"] = record["commits"][old]
    refs = set(tag_objects(mono))
    check(refs == {"refs/tags/" + name for name in set(expected) | set(manifest["combined_tags"])},
          "Bundle tags differ from B's manifest")
    check(versions.tag_commits(mono, expected) == expected,
          "Bundle tag targets differ from B's manifest")


def carry_forward(records, common, requested, shared, order, prefix):
    fixed = {}
    if shared and shared.get("tag_strategy") == "carry-forward":
        # Recheck the upstream plan using ONLY B's inventory. This also
        # verifies which projects were absent from early releases.
        upstream = {key: r["tag_commits"] for key, r in shared["projects"].items()}
        fixed, _ = versions.plan(upstream, order, prefix,
                                 () if shared["combine_tags"] else shared["combined_tags"])
        check(fixed == shared["release_sources"] and fixed.keys() == shared["combined_tags"].keys(),
              "Inconsistent release sources in B's manifest")
    projects = {key: record["tag_commits"] for key, record in records.items()}
    plan, ignored = versions.plan(projects, order, prefix, requested, fixed=fixed)
    versions.warn_ignored(ignored)
    if not common and not requested:
        plan = fixed
    return plan, ignored


def strict_plan(membership, common, requested):
    names = set(requested)
    if common:
        names.update(set.intersection(*membership.values()))
    for name in sorted(names):
        missing = [key for key, tags in membership.items() if name not in tags]
        check(not missing, f"Cannot combine {name}: missing reachable tag in {', '.join(missing)}")
    return {name: dict.fromkeys(membership, name) for name in sorted(names)}


def combine(mono, records, common, requested, shared, order, prefix):
    """Verify B's releases and create only additional names in this output."""
    check(len(records) >= 2, "Combined tags require at least two projects")
    inherited = shared.get("combined_tags", {}) if shared else {}
    check(isinstance(inherited, dict), "Invalid combined tag map")
    existing = tag_objects(mono)
    membership = {key: set(record["tags"]) for key, record in records.items()}
    details = {}
    if order:
        plan, ignored = carry_forward(records, common, requested, shared, order, prefix)
        details.update(tag_strategy="carry-forward", version_order=order, tag_prefix=prefix,
                       release_sources=plan, ignored_tags=ignored)
    else:
        plan = strict_plan(membership, common, set(requested) | set(inherited))
    cache = {}
    releases = {}
    updates = []
    for name, sources in plan.items():
        ref = "refs/tags/" + name
        git(mono, "check-ref-format", ref)
        check(name not in ("main", "main-plus", "HEAD", "FETCH_HEAD"),
              f"Combined tag {name} would make a Git ref ambiguous")
        missing = [key for key, tag in sources.items() if tag not in membership[key]]
        check(not missing, f"Cannot combine {name}: missing reachable tag in {', '.join(missing)}")
        if name in inherited:
            check(existing.get(ref) == inherited[name], f"Combined tag {name} differs from B's manifest")
        else:
            check(ref not in existing, f"Combined tag collision at {ref}")
        oid = release_commit(mono, records, name, sources, cache, write=name not in inherited)
        if name in inherited:
            check(oid == inherited[name], f"Combined tag {name} differs from B's project snapshots")
        else:
            updates.append(f"create {ref} {oid}\n")
        releases[name] = oid
    check(inherited.keys() <= releases.keys(), "Missing inherited release tags")
    if updates:
        git(mono, "update-ref", "--stdin", data="".join(updates).encode())
    print(f"Combined release tags: {len(releases)} ({len(updates)} created)")
    return dict(combine_tags=common, combined_tags=releases, **details)
