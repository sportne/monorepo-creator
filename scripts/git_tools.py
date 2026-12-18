"""Git operations shared by both history strategies."""
from pathlib import Path
import subprocess


def git(repo, *args, data=None):
    result = subprocess.run(["git", *args], cwd=repo, input=data, stdout=subprocess.PIPE)
    if result.returncode:
        raise ValueError(f"{repo}: git {args[0]} failed. {result.stdout.decode(errors='replace')}")
    return result.stdout.decode().strip()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def check_scratch(repo, *, bare):
    expected = repo if bare else repo / ".git"
    actual = Path(git(repo, "rev-parse", "--absolute-git-dir")).resolve()
    is_bare = git(repo, "rev-parse", "--is-bare-repository") == "true"
    check(actual == expected and is_bare == bare, f"Unexpected Git directory for {repo}: {actual}")
    if not bare:
        root = Path(git(repo, "rev-parse", "--show-toplevel")).resolve()
        check(root == repo, f"Unexpected worktree for {repo}: {root}")


def resolve(repo, ref):
    return git(repo, "rev-parse", "--verify", ref + "^{commit}")


def tag_objects(repo):
    refs = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/tags")
    return dict(line.split() for line in refs.splitlines())
