# Monorepo Creator

Start a new major version in a monorepo while keeping the legacy repositories
active for maintenance releases. **B is upstream. A is downstream.** Build the
shared monorepo once on B, then import it on A.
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
identity, full SHA-1 source histories and space for the output and a temporary clone.
The repository includes `git-filter-repo`. Before initializing any repository,
the CLI clears Git's repository-specific environment variables, including
`GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE`. It checks that Git resolves to
the expected temporary repository before rewriting history or updating a worktree.

On **each system**, copy the example and edit the URLs to point to local sources.

```bash
cp config/repos.conf config/repos.local
```

Each line contains three required fields, an optional shared ref and an optional
downstream ref, separated by whitespace. B needs only its own sources and
shared refs. For example, B's configuration might look like this.

```text
# id   source                folder  shared-ref
api    /srv/git/api.git      api     refs/tags/v4-cutover
web    /srv/git/web.git      web     refs/heads/main
docs   /srv/git/docs.git     docs    refs/heads/main
```

- Use the same unique project IDs, top-level directory names and shared refs on
  A and B. Use letters, digits, underscores, dots and hyphens in IDs and folders.
  Start with a letter, digit or underscore. Source paths or URLs cannot contain whitespace.
- The shared ref defaults to `refs/heads/main`. B records its exact commit.
  A must have that commit on its local `main`, even if the branch has advanced.
- For a repeatable cutover while maintenance continues, use a tag such as
  `refs/tags/v4-cutover`. It must resolve to the same commit in the history of
  `main` on both systems. Different projects can use different tags.

### Pin A's cutover separately

The shared tag pins B's contribution only. On A, select the last desired
`main-plus` commit before later maintenance merges. For a reproducible cutover,
put its full 40-character commit ID or a local tag such as
`refs/tags/v4-cutover-plus` in column five. Keep this selection on A.

```text
# id   A-local source            folder  shared-ref             downstream-ref
api    /srv/a/git/api.git        api     refs/tags/v4-cutover   refs/tags/v4-cutover-plus
web    /srv/a/git/web.git        web     refs/heads/main        main-plus
docs   /srv/a/git/docs.git       docs    refs/heads/main        -
```

A branch name such as `main-plus` (the default) reads the branch tip at run time.
Use `-` for a project with no A-specific changes. The selected ref must exist.
An A-local tag or branch must be available in the configured source clone.

Keep A's legacy `main` mirror current through all upstream merges in the selected
history. A rejects a selection that shares commits with that mirror beyond B's
cutover. Choose an earlier A-local ref and retry with the same package. A
lagging branch is fine. The check uses Git ancestry, so review cherry-picks and
changes absent from the mirror separately.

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

### Check out historical commits with the other projects present

Choose `--history interleave` on **B** when you want to check out a migrated
commit and see the other projects as they stood at that point. A reads the
strategy from the transfer package automatically. You can combine it with any
cleanup policy.

```bash
bash scripts/monorepo_init.sh b --config config/repos.local --output migration-b \
  --history interleave --large-files shrink --threshold-bytes 500000
```

The default `--history merge` joins each project's history at cutover. Earlier
commits in that mode generally contain just one project. Interleaving changes
the generated hashes, so choose the strategy before building the package.
Allow extra temporary space for all filtered projects and memory for their
commit graphs.

With interleaving, Git's first-parent history defines each project's main line.
The importer processes parents before children. Among ready commits it picks
the earliest committer timestamp, breaking ties by project ID and then filtered
commit ID. This reconstructs a timeline. It cannot guarantee that independently
developed projects built together at every point.

- A checkout includes the selected commit's own directory and the latest
  main-line snapshots of the other projects. Directories appear once their
  projects start and disappear when empty.
- Side branches retain their own snapshots. Their changes enter the main line
  at the merge. The first parent on the combined line advances across projects,
  and the other merge parents remain attached, including multi-parent merges.
- On A, a private checkout also includes other projects' latest private
  main-line snapshots where available. A lagging project keeps its own version
  until it takes an upstream merge. A separate merge joins histories when
  needed, and a final merge brings in outstanding cutover changes.
- A verifies every shared commit ID against B's manifest before
  importing the private history. Checking out a B hash on A always shows B's
  snapshot. Only A's private hashes can include A-only changes.

To check out a specific hash, look up the **original** full commit ID in
`projects.<id>.commits`. For example, set `old` to an original API commit and
run the following on B. On A use `migration-a/local-report.json` and
`migration-a/monorepo` instead.

```bash
old=$(git -C /srv/git/api.git rev-parse 'v4-cutover~1')
new=$(python3 -c 'import json, sys
print(json.load(open(sys.argv[1]))["projects"]["api"]["commits"][sys.argv[2]])' \
  migration-b/transfer/manifest.json "$old")
git -C migration-b/monorepo switch --detach "$new"
git -C migration-b/monorepo switch main
```

### Combined release tags

By default the migration keeps individual project tags such as
`api-v2.1.2` and `web-v2.1.2`. If those projects released together, add
`--combine-tag v2.1.2` to create a third tag, `v2.1.2`. Repeat the option
for other releases, or use `--combine-tags` to combine **all** tag names
shared by every configured project. This is the default `strict` strategy.
Both merge and interleaved histories also support carry-forward releases below.

```bash
bash scripts/monorepo_init.sh b --config config/repos.local --output migration-b \
  --history interleave --combine-tag v2.1.2
git -C migration-b/monorepo switch --detach refs/tags/v2.1.2
git -C migration-b/monorepo switch main
```

The combined tag is a lightweight tag on a separate commit. Its tree takes
each directory from that project's own migrated tag, even when the projects
were tagged weeks apart. Its parents are the distinct tagged commits in
project ID order. Neither branch moves. Publish the tags explicitly, for
example with `git push <remote> --tags`, since a branch push alone can omit
these snapshots.

- At least two projects must be configured. Only commit tags reachable from
  the selected histories qualify. In strict mode, automatic selection skips
  incomplete releases and an explicit tag must exist in every project.
  Name collisions also stop the migration.
- Cleanup still applies. To retain the original bytes of a particular shared
  release, use `--protect-tag v2.1.2` alongside `--combine-tag v2.1.2` on B.
  Use `--large-files keep` to retain all historical contents.
- A imports B's combined tags unchanged and verifies their hashes against the
  manifest and the individual project snapshots. With `--combine-tags` on B,
  A also combines additional common names automatically. Give private releases
  distinct names such as `v2.1.2-plus`. Pass `--combine-tag v2.1.2-plus` on A
  to select just that additional release. B's releases always stay in place.
- The `combined_tags` map in the manifest and local report lists release names
  and commit IDs. A-only releases stay on A.

### Carry forward earlier versions

When projects have different release schedules, add `--tag-strategy carry-forward`
on **B**. Each distinct recognized version from any project becomes a combined
release. Each project contributes its exact version or its highest earlier
version, even across minor or major version boundaries. A project with no
eligible version yet is absent. Untagged changes never fill a gap.

| Combined release | API source | Web source |
| --- | --- | --- |
| `v2.5.3` | `2.5.3` | Absent |
| `v2.5.4` | `2.5.3` | `V2.5.4` |
| `v2.5.6` | `v2.5.6` | `V2.5.4` |

Preview the selection on B before migrating. The preview uses temporary
clones at the configured cutovers and prints a tab-separated table. A dash
means the project has no eligible tag. It creates no migration output.

```bash
bash scripts/monorepo_init.sh analyze-tags --config config/repos.local
bash scripts/monorepo_init.sh b --config config/repos.local --output migration-b \
  --history interleave --combine-tags --tag-strategy carry-forward
```

Use `--combine-tag v2.5.6` in place of `--combine-tags` to select specific
releases. At least one project must have each requested version. Selecting
carry-forward or a version option alone enables automatic combination.

#### Version ordering

Both the preview and migration accept `--version-order`. They ignore one
leading `v` or `V` and keep the original project tag spelling. Combined
releases default to a lowercase `v`. Use `--tag-prefix V` or `--tag-prefix ''`
to change or omit that prefix.

- **`components` (default)** splits on dots and hyphens. The first component
  must be numeric. Subsequent components can contain ASCII letters and digits.
  Compare from left to right until one differs. Numbers sort numerically,
  before text. Text sorts alphabetically without regard to case. A shorter
  matching sequence sorts first. There is no fixed component count.
- **`semantic`** uses [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html).
  It requires major, minor and patch numbers, sorts prereleases before the
  corresponding release, and ignores build metadata for ordering and combined
  names. Run `analyze-tags --version-order semantic` to see which tags qualify.

For example, component ordering places `2.1.0.1.2.21.0-sprint-55` after
`2.1.0.1.2.21.0-sprint-9` and before `2.1.0.1.2.21.1`. It puts `2.5.6-rc.1`
after `2.5.6`. Semantic ordering puts that release candidate first.

Unrecognized tags remain available as individual project tags and appear
in the skipped-tag report. Equivalent tags in one project must point to the
same original commit. Conflicting aliases stop the run. The importer chooses
the lexicographically first equivalent spelling in each project.

#### Carry-forward on A

Use the normal import command. A reads B's version 3 manifest, verifies B's
tag inventory and reuses B's exact release selections, including omissions.
A private tag can contribute to new local releases without changing an existing
B release. A rejects conflicting version settings. The manifest and A's local
report record the source tag for each participating project in `release_sources`
and excluded names in `ignored_tags`.

Cleanup applies to the selected project snapshots. `--protect-tag` still
requires the same literal tag name in every project. Use `--large-files keep`
when every carried-forward file must retain its original bytes.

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

Protection follows file **content**, even across renames. B's selected snapshot
and the selected A-only commit retain their exact contents. An older version
of a file can be cleaned even if the path still exists. To preserve one more snapshot
while migrating from `main`, add `--protect-tag v3-release` on B. The tag must
exist in every project, be an ancestor of the selected commit, and resolve to
the same commit on A. Other historical tags can point to cleaned snapshots.
Build old releases from the legacy repositories.

### When A still uses a file that B cleaned

A prints a **warning and continues**. The warning names the project, local
paths, original blob ID and cleanup action. These details are also recorded in
`projects.<id>.cleanup_overlap` in A's `local-report.json`. Keep the log and
report on A. No return transfer or new export from B is needed.

For example, suppose B replaced an old JAR and then removed its historical
contents. A copied the old JAR to a private path. B's rewritten commits and
shared tags stay identical on A. The private copy keeps its original bytes.
If A simply inherited the old JAR at its original path, the ordinary merge
result applies there, including B's replacement or deletion.

The importer computes the merge on the original files before filtering. When
an affected A-only tip has diverged from the cutover, the importer records that
clean merge in a temporary clone on A, preserving both parents. The selected
A-only commit remains intact even if that keeps some large objects on A.
If the selected ref is itself a shared ancestor, it keeps B's cleaned history.

An actual source merge conflict, an incomplete or inconsistent shared commit
map, or a different final directory tree still stops the migration.

### Transfer from B to A

After the command prints `Verified`, run your build and tests in
`migration-b/monorepo`. Transfer **only** the two files in `migration-b/transfer/`
together through the approved channel.

- `main.bundle` contains B's monorepo `main`, prefixed tags and any combined releases.
- `manifest.json` records the main SHA, selected commits, original-to-rewritten
  commit maps, cleanup policy, per-project counts and bundle SHA-256. Counts
  measure original blob bytes, not compressed disk savings.

Use a trusted transfer mechanism. The checksum detects corruption but does not
authenticate the sender. Keep B's original package so retries use the same commit.

## 3. Import on A

Use A's own `config/repos.local` with the downstream refs chosen above.
Supply the **local directory** containing both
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

Moving files into directories changes commit IDs. Both strategies preserve
merge history and empty commits. Commit tags reachable from selected histories become
`<id>-<tag>`. Other branches and tags outside these histories are excluded.
If a shared tag points to the same rewritten commit on both systems, A keeps
B's tag object and annotation. A conflicting target stops the import and
identifies the tag. Tags unique to A stay on A.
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
