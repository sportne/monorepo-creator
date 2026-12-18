"""Build complete historical snapshots from the filtered per-project DAGs."""
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import count
import heapq
import subprocess

from git_tools import check, check_scratch, git, resolve, tag_objects


def collect(stage, repo, index):
    """Keep intermediate histories out of the published repository."""
    if not stage.exists():
        git(None, "init", "-q", "--bare", str(stage))
        check_scratch(stage, bare=True)
    git(stage, "fetch", "--quiet", "--no-tags", str(repo),
        f"refs/heads/*:refs/projects/{index}/heads/*",
        f"refs/tags/*:refs/projects/{index}/tags/*")


@dataclass
class Event:
    stamp: int
    parents: list
    local: bool
    advances: bool
    waiting: int


def events(records, stage):
    """Order ready commits by committer time. Only first parents advance a lane."""
    pending = {}
    children = {}
    ready = []
    for key, record in records.items():
        base = record["filtered"]
        plus = record["commits"][record["plus"]] if record["plus"] else None
        main = set(git(stage, "rev-list", "--first-parent", base).splitlines())
        upstream = set(git(stage, "rev-list", base).splitlines())
        private = set()
        if plus:
            private = set(git(stage, "rev-list", "--first-parent", plus).splitlines()) - upstream
        tips = [base, plus] if plus else [base]
        for line in git(stage, "rev-list", "--timestamp", "--parents", *tips).splitlines():
            stamp, oid, *parents = line.split()
            node = key, oid
            pending[node] = Event(int(stamp), parents, oid not in upstream,
                                  oid in main or oid in private, len(parents))
            for parent in parents:
                children.setdefault((key, parent), []).append(node)
            if not parents:
                heapq.heappush(ready, (int(stamp), node))
    while ready:
        _, node = heapq.heappop(ready)
        yield node, pending.pop(node)
        for child in children.pop(node, ()):
            entry = pending[child]
            entry.waiting -= 1
            if not entry.waiting:
                heapq.heappush(ready, (entry.stamp, child))
    check(not pending, "Incomplete interleave graph")


@contextmanager
def objects(stage):
    """Read only commit metadata and top-level trees, never file contents."""
    with subprocess.Popen(["git", "cat-file", "--batch"], cwd=stage,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        def read(oid, kind):
            proc.stdin.write(oid.encode() + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            check(len(header) == 3 and header[1] == kind, f"Expected {kind!r} at {oid}")
            data = proc.stdout.read(int(header[2]))
            check(proc.stdout.read(1) == b"\n", "Short read from git cat-file")
            return data

        try:
            yield read
        finally:
            proc.stdin.close()


def snapshot(read, oid, folder):
    header, _, message = read(oid, b"commit").partition(b"\n\n")
    root, *lines = header.split(b"\n")
    tree = read(root.split()[1].decode(), b"tree")
    # The preceding filter produces exactly one top-level directory or none.
    prefix = b"40000 " + folder.encode() + b"\0"
    check(not tree or (tree.startswith(prefix) and len(tree) == len(prefix) + 20),
          f"Unexpected filtered tree at {oid}")
    metadata = [line for line in lines if not line.startswith(b"parent ")]
    check(all(line.startswith((b"author ", b"committer ", b"encoding ")) for line in metadata),
          f"Unexpected filtered commit metadata at {oid}")
    return tree[len(prefix):].hex(), b"\n".join(metadata), message


def emit(stream, number, parents, state, metadata, message):
    # Reset prevents fast-import inferring a parent for an independent root.
    stream.write(b"reset refs/heads/generated\n\ncommit refs/heads/generated\n")
    stream.write(f"mark :{number}\n".encode() + metadata + b"\n")
    stream.write(f"data {len(message)}\n".encode() + message + b"\n")
    for i, parent in enumerate(parents):
        stream.write((b"merge " if i else b"from ") + parent.encode() + b"\n")
    stream.write(b"deleteall\n")
    for folder, subtree in state.items():
        if subtree:
            stream.write(f"M 040000 {subtree} {folder}\n".encode())
    stream.write(b"\n")


def include_ancestors(graph, parents):
    """Mark commits already reachable on main-plus, visiting each edge once."""
    stack = parents.copy()
    while stack:
        mark = stack.pop()
        stack.extend(graph.pop(mark, ()))


def weave(stage, records):
    """Replay B independently of A. A-only snapshots overlay B's current state."""
    main, private = {}, {}
    tips = {False: None, True: None}
    marks = {key: {} for key in records}
    numbers = count(1)
    # On A, keep edges only until main-plus has incorporated the commit.
    graph = {}
    downstream = any(record["plus"] for record in records.values())
    operator = None
    marks_file = stage / "generated.marks"
    args = ["git", "fast-import", "--quiet", "--done", "--date-format=raw-permissive",
            f"--export-marks={marks_file}"]
    with objects(stage) as read, subprocess.Popen(args, cwd=stage, stdin=subprocess.PIPE) as proc:
        for (key, oid), event in events(records, stage):
            folder = records[key]["folder"]
            subtree, metadata, message = snapshot(read, oid, folder)
            state = main.copy()
            if event.local:
                state.update(private)
            parents = [marks[key][parent] for parent in event.parents]
            prior = tips[event.local]
            if event.advances and prior:
                # Our project's previous first parent is normally already
                # reachable through the combined first-parent history.
                if event.local and parents and parents[0] in graph:
                    # This project forked from a B commit not yet on main-plus.
                    # Join it separately so a normal edit stays a normal edit.
                    state[folder] = snapshot(read, event.parents[0], folder)[0]
                    join = next(numbers)
                    if operator is None:
                        operator = git(stage, "var", "GIT_COMMITTER_IDENT").encode().rsplit(b" ", 2)[0]
                    # Attribute synthetic joins to the migration operator at
                    # the point in history where the project joins main-plus.
                    committer = next(line for line in metadata.split(b"\n") if line.startswith(b"committer "))
                    join_info = b"committer " + operator + b" " + committer.rsplit(b" ", 2)[1] + b" +0000"
                    emit(proc.stdin, join, [prior, parents[0]], state, join_info,
                         f"Join {key} upstream history to main-plus\n".encode())
                    include_ancestors(graph, parents[:1])
                    prior = f":{join}"
                parents[:1] = [prior]

            state[folder] = subtree
            index = next(numbers)
            emit(proc.stdin, index, parents, state, metadata, message)
            mark = marks[key][oid] = f":{index}"
            if event.advances:
                lane = private if event.local else main
                lane[folder] = subtree
                tips[event.local] = mark
            if event.local and event.advances:
                include_ancestors(graph, parents)
            elif downstream:
                graph[mark] = parents
        proc.stdin.write(b"done\n")
        proc.stdin.close()
        check(proc.wait() == 0, "Could not write interleaved history")
    final = dict(line.split() for line in marks_file.read_text().splitlines())
    for mapping in marks.values():
        for oid, mark in mapping.items():
            mapping[oid] = final[mark]
    return marks, final[tips[False]], final.get(tips[True])


def remap_tags(stage, mono, records, mappings):
    """Retarget lightweight and nested annotated tags, giving B's tags priority."""
    existing = tag_objects(mono)
    updates = {}
    with objects(stage) as read:
        for index, key in enumerate(records):
            prefix = f"refs/projects/{index}/tags/"
            refs = git(stage, "for-each-ref", "--format=%(refname) %(objectname)", prefix)
            for line in refs.splitlines():
                name, oid = line.split()
                ref = "refs/tags/" + name[len(prefix):]
                annotations = []
                while oid not in mappings[key]:
                    target, _, rest = read(oid, b"tag").partition(b"\n")
                    annotations.append(rest)
                    oid = target.split()[1].decode()
                oid = mappings[key][oid]
                if ref in existing:
                    check(resolve(mono, ref) == oid, f"{key}: tag collision at {ref}: different target commits")
                    continue
                check(ref not in updates, f"{key}: tag collision at {ref}")
                for rest in reversed(annotations):
                    oid = git(stage, "hash-object", "-t", "tag", "-w", "--stdin",
                              data=f"object {oid}\n".encode() + rest)
                updates[ref] = oid
    if updates:
        git(stage, "update-ref", "--stdin",
            data="".join(f"create {ref} {oid}\n" for ref, oid in updates.items()).encode())


def finish(stage, mono, records, shared):
    mappings, main, plus = weave(stage, records)
    for key, record in records.items():
        mapping = mappings[key]
        record["commits"] = {old: mapping[oid] for old, oid in record["commits"].items()}
        record["filtered"] = mapping[record["filtered"]]
        record.pop("integration", None)
        if shared:
            expected = shared["projects"][key]
            check(record["filtered"] == expected["filtered"] and
                  all(record["commits"].get(old) == new for old, new in expected["commits"].items()),
                  f"{key}: shared history differs from B. Check the toolkit and source history.")
    if shared:
        check(main == shared["main"], "Interleaved main differs from B")
    remap_tags(stage, mono, records, mappings)
    tip = main
    if plus:
        # Bring lagging private projects up to the cutover using the verified
        # original merges, including any files recovered after B's cleanup.
        empty = git(stage, "hash-object", "-t", "tree", "--stdin", data=b"")
        entries = "".join(f"040000 tree {r['expected_tree']}\t{r['folder']}\n"
                          for r in records.values() if r["expected_tree"] != empty)
        tree = git(stage, "mktree", data=entries.encode())
        if (git(stage, "merge-base", main, plus) == main and
                git(stage, "rev-parse", plus + "^{tree}") == tree):
            tip = plus
        else:
            tip = git(stage, "commit-tree", tree, "-p", plus, "-p", main,
                      "-m", "Merge upstream cutover into main-plus")
    check_scratch(mono, bare=False)
    git(stage, "update-ref", "refs/heads/result", tip)
    git(mono, "fetch", "--quiet", "--no-tags", str(stage), "refs/heads/result", "refs/tags/*:refs/tags/*")
    git(mono, "reset", "--hard", tip)
