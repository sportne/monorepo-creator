"""Create tag-only release snapshots without rewriting either branch."""
from git_tools import check, git, tag_objects


def release_commit(mono, records, name, *, write):
    """Hash a deterministic snapshot from the migrated project tags."""
    entries = []
    parents = []
    timestamps = []
    for key in sorted(records):
        folder = records[key]["folder"]
        ref = f"refs/tags/{key}-{name}"
        # Peel annotated tags. An interleaved commit may contain other projects
        # at different versions, so take only this project's directory.
        commit, stamp = git(mono, "log", "-1", "--format=%H %ct", ref + "^{commit}", "--").split()
        subtree = git(mono, "ls-tree", "--format=%(objectname)", commit, "--", folder)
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


def combine(mono, records, common, requested, inherited):
    """Verify B's releases and create only additional names in this output."""
    check(len(records) >= 2, "Combined tags require at least two projects")
    check(isinstance(inherited, dict), "Invalid combined tag map")
    existing = tag_objects(mono)
    names = set(requested) | set(inherited)
    membership = {key: set(record["tags"]) for key, record in records.items()}
    if common:
        names.update(set.intersection(*membership.values()))
    releases = {}
    updates = []
    for name in sorted(names):
        ref = "refs/tags/" + name
        git(mono, "check-ref-format", ref)
        check(name not in ("main", "main-plus", "HEAD", "FETCH_HEAD"),
              f"Combined tag {name} would make a Git ref ambiguous")
        missing = [key for key, tags in membership.items() if name not in tags]
        check(not missing, f"Cannot combine {name}: missing reachable tag in {', '.join(missing)}")
        if name in inherited:
            check(existing.get(ref) == inherited[name], f"Combined tag {name} differs from B's manifest")
        else:
            check(ref not in existing, f"Combined tag collision at {ref}")
        oid = release_commit(mono, records, name, write=name not in inherited)
        if name in inherited:
            check(oid == inherited[name], f"Combined tag {name} differs from B's project snapshots")
        else:
            updates.append(f"create {ref} {oid}\n")
        releases[name] = oid
    if updates:
        git(mono, "update-ref", "--stdin", data="".join(updates).encode())
    print(f"Combined release tags: {len(releases)} ({len(updates)} created)")
    return releases
