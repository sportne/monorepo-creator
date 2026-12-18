# Monorepo Creator

Start a new major version in a monorepo while keeping the legacy repositories
active for maintenance releases. Run the migration once on B and once on A.
The scripts read the legacy repositories, work in disposable clones and leave
publication to you. There is no legacy update step.

| System | New branch | Starting point |
| --- | --- | --- |
| B | `main` | Selected commits from B's projects, each under its own directory |
| A | `main` | The exact monorepo commit built on B |
| A | `main-plus` | Imported `main` merged with each project's A-only branch |

**The only cross-system transfer is B → A.** Use your approved one-way channel.
Give the migration process access only to sources on its own system. Keep A's
repositories, configuration, reports and logs on A. The scripts do not enforce
network isolation or push to any server.

## 1. Choose the cutover

Use the same toolkit revision and Git version on both systems. You need Bash,
Python 3.9+, Git 2.38+ with `git merge-tree --write-tree`, a Git author/committer
identity, full source histories and space for the output and a temporary clone.
The repository includes `git-filter-repo`.

On **each system**, copy the example and edit the URLs to point to local sources.

```bash
cp config/repos.conf config/repos.local
```

Each line contains three required fields and two optional fields, separated by
whitespace. For example, on B you might use the following paths.

```text
# id   source                folder  shared-ref             A-branch
api    /srv/git/api.git      api     refs/tags/v4-cutover   main-plus
web    /srv/git/web.git      web     refs/heads/main        main-plus
docs   /srv/git/docs.git     docs    refs/heads/main        -
```

- Use the same unique project IDs, top-level directory names and shared refs on
  A and B. Use letters, digits, underscores, dots and hyphens in IDs and folders.
  Start with a letter, digit or underscore. Source paths or URLs cannot contain whitespace.
- The shared ref defaults to `refs/heads/main`. B records its exact commit.
  A must have that commit on its local `main`, even if the branch has advanced.
- For a repeatable cutover while maintenance continues, use a tag such as
  `refs/tags/v4-cutover`. It must resolve to the same commit on both systems.
  Different projects can use different tags.
- The last column is read on A. It defaults to `main-plus`. Use `-` for a project
  with no A-specific development. A missing configured branch is an error.
  Review each A tip before migration. All its ancestors will be included.

## 2. Build on B

From the toolkit root, choose a fresh output directory outside the source repos.

```bash
bash scripts/monorepo_init.sh b --config config/repos.local --output migration-b
```

This keeps all file contents by default. To **shrink old files**, use the
following command instead. Choose the policy on B before transferring anything.

```bash
bash scripts/monorepo_init.sh b --config config/repos.local --output migration-b \
  --large-files shrink --threshold-bytes 500000
```

### Optional historical file cleanup

| `--large-files` | Treatment of eligible historical file versions |
| --- | --- |
| `keep` (default) | Retain original contents |
| `shrink` | Replace contents with a short text marker containing the original Git blob ID and byte count |
| `remove` | Delete the path in the affected snapshot, even if a smaller version existed before it |

The default threshold is **strictly greater than 500,000 bytes** (500 decimal KB).
It applies to regular files of any extension, including JARs, archives and data
files. Symlinks and submodule entries are excluded. Git LFS pointers are small
Git files. This tool does not transfer external LFS objects or submodule repos.

Protection follows file **content**, even across renames. The selected B snapshot
and A's selected branch tip retain their exact contents. An older version of a
file can be cleaned even if the path still exists. To preserve one more snapshot
while migrating from `main`, add `--protect-tag v3-release` on B. The tag must
exist in every project, be an ancestor of the selected commit, and resolve to
the same commit on A. Other historical tags can point to cleaned snapshots.
Build old releases from the legacy repositories.

If A still needs a blob that B cleaned from shared history, A stops on the
commit-map mismatch. For a cutover where this is possible, use `keep` or a
prearranged protected tag on B. Never send A's blob IDs or reports back to B.

### Transfer from B to A

After the command prints `Verified`, run your build and tests in
`migration-b/monorepo`. Transfer **only** the two files in `migration-b/transfer/`
together through the approved channel.

- `main.bundle` contains B's monorepo `main` and prefixed tags.
- `manifest.json` records the main SHA, selected commits, original-to-rewritten
  commit maps, cleanup policy, per-project counts and bundle SHA-256. Counts
  measure original blob bytes, not compressed disk savings.

Use a trusted transfer mechanism. The checksum detects corruption but does not
authenticate the sender. Keep B's original package so retries use the same commit.

## 3. Import on A

Use A's own `config/repos.local`. Supply the **local directory** containing both
transferred files. The following example assumes `/incoming/v4`.

```bash
bash scripts/monorepo_init.sh a --config config/repos.local \
  --input /incoming/v4 --output migration-a
```

A verifies the package, imports `main`, and creates `main-plus` from it. For each
project, it applies B's policy and compares the shared commit map. It then
merges the selected local history into `main-plus`. A checks that the result in
each directory matches Git's merge of the **unfiltered** source commits. This
also handles a branch that has yet to take the latest change from B.

The output is `migration-a/monorepo`, checked out on `main-plus`. Keep
`migration-a/local-report.json` on A. Run A's build and tests there.

## 4. Review and publish locally

The scripts check protected file trees, tag imports, branch ancestry, worktree
status and `git fsck`. Inspect the result before pushing to a new repository on
each system. No legacy remotes are configured in either output.

```bash
# On B
git -C migration-b/monorepo log --graph --oneline --decorate --all -30

# On A
git -C migration-a/monorepo merge-base --is-ancestor main main-plus
git -C migration-a/monorepo diff --stat main main-plus
git -C migration-a/monorepo tag --list
```

Publish `main` and the imported tags on B. Publish `main`, `main-plus` and the
local tags on A. For subsequent new-version work, use your existing one-way
process to fast-forward A's `main` and merge it into `main-plus` on A. Keep
prior-version maintenance in the original repositories.

## History and retries

Moving files into directories changes commit IDs. The rewrite preserves merge
parents and empty commits. Commit tags reachable from selected histories become
`<id>-<tag>`. Other branches and tags outside these histories are excluded.
Original signatures cannot attest to rewritten objects. Keep original signed
releases in the source repositories.

An existing output directory is never reused. On failure, read the error and
retry with a new output path. For a source merge conflict, resolve the merge of
the pinned B commit into a temporary branch in a separate **A-local** clone,
then select that branch in A's last column. Reuse the same transfer package.
Publish only after verification succeeds.

## Test the toolkit

```bash
python3 -m unittest discover -s tests -v
```

Tests use disposable local Git repositories and restrict Git transport to local files.
