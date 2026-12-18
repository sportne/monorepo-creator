"""Ordering and selection for carry-forward releases. No Git writes."""
import re
import sys

from git_tools import check, git

_COMPONENTS = re.compile(r"[0-9]+(?:[.-][0-9A-Za-z]+)*")
_NUMBER = r"(?:0|[1-9][0-9]*)"
_IDENTIFIERS = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
_SEMANTIC = re.compile(
    rf"({_NUMBER})\.({_NUMBER})\.({_NUMBER})(?:-({_IDENTIFIERS}))?(?:\+{_IDENTIFIERS})?"
)


def unprefixed(tag):
    return tag[1:] if tag.startswith(("v", "V")) else tag


def component(part):
    return (0, int(part)) if part.isdigit() else (1, part)


def version_key(tag, order):
    """Equal keys denote one release, including across projects."""
    value = unprefixed(tag)
    if order == "components":
        if not _COMPONENTS.fullmatch(value):
            return None
        return tuple(component(part) for part in re.split(r"[.-]", value.lower()))

    check(order == "semantic", f"Unknown version order: {order}")
    match = _SEMANTIC.fullmatch(value)
    if not match:
        return None
    major, minor, patch, pre = match.groups()
    parts = pre.split(".") if pre else []
    if any(part.isdigit() and len(part) > 1 and part.startswith("0") for part in parts):
        return None
    # SemVer 2.0.0: prereleases sort below the release. Build metadata
    # contributes neither to precedence nor to the combined release name.
    return int(major), int(minor), int(patch), pre is None, tuple(map(component, parts))


def tag_commits(repo, names):
    """Peel tags in one batch, including annotated and nested tags."""
    refs = "".join(f"refs/tags/{name}^{{commit}}\n" for name in names)
    lines = git(repo, "cat-file", "--batch-check=%(objectname)", data=refs.encode()).splitlines()
    check(len(lines) == len(names) and all(re.fullmatch("[a-f0-9]{40}", oid) for oid in lines),
          "Cannot resolve a project tag to a commit")
    return dict(zip(names, lines))


def plan(projects, order, prefix, requested=(), *, fixed=None):
    """Walk the union of versions once, keeping each project's last release."""
    events = {}
    ignored = {}
    for key, tags in sorted(projects.items()):
        for tag in sorted(tags):
            version = version_key(tag, order)
            if version is None:
                ignored.setdefault(key, []).append(tag)
                continue
            row = events.setdefault(version, {})
            previous = row.get(key)
            if previous:
                check(tags[previous] == tags[tag],
                      f"{key}: ambiguous version tags {previous} and {tag} point to different commits")
            else:
                row[key] = tag

    wanted = set()
    for name in requested:
        version = version_key(name, order)
        check(version is not None, f"Invalid {order} version: {name}")
        check(version in events, f"No project has a reachable tag for {name}")
        wanted.add(version)

    # A can have earlier private versions or a first tag in a previously
    # absent project. Neither may change the contents or spelling of B's tags.
    pinned = {version_key(name, order): name for name in fixed or {}}
    releases = {}
    latest = {}
    for version, row in sorted(events.items()):
        latest.update(row)
        if version in pinned:
            name = pinned[version]
            releases[name] = fixed[name]
        elif not wanted or version in wanted:
            body = min(unprefixed(tag).split("+", 1)[0] for tag in row.values())
            releases[prefix + body] = latest.copy()
    return releases, ignored


def warn_ignored(ignored):
    for key, tags in ignored.items():
        print(f"{key}: skipped for version comparison: {', '.join(tags)}", file=sys.stderr)
