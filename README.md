# Monorepo Creator

Migrate several Git repositories into one for a new major version. Each project
gets its own directory. Keep the originals for maintenance releases.

**Run once on B, then once on A.** Each run takes a single JSON file containing
the project list, paths and migration settings. The tool uses temporary clones
and never pushes.

| System | Example file | Result |
| --- | --- | --- |
| B (upstream) | [migration-b.example.json](config/migration-b.example.json) | `main` and a transfer package |
| A (downstream) | [migration-a.example.json](config/migration-a.example.json) | An identical `main` and a checked-out `main-plus` with A's private changes |

Use the same toolkit revision and Git version on both systems. You'll need
Bash, Python 3.9+, Git 2.38+, a configured Git identity and full SHA-1 histories.
[Submodules are not supported](docs/migration.md#submodules), even in old commits.
Run the commands below from the toolkit root.

## 1. Build on B

```bash
cp config/migration-b.example.json config/migration.local.json
```

Edit `config/migration.local.json`. Replace the example `api` and `web` projects
with your own. Set each `source` to a B-local path or Git URL. Choose a new
`output` directory outside the source repositories. Relative paths start at
the JSON file's directory, so `../migration-b` puts the output in the toolkit root.

The example [interleaves histories](docs/migration.md#historical-checkouts),
[shrinks historical files over 500 KB](docs/migration.md#large-files) and
[carries earlier versions forward](docs/migration.md#carry-forward) for release
tags. Set `"large_files": "keep"` to retain all historical bytes.

Preview the release table, then run the migration with the same file.

```bash
bash scripts/monorepo_init.sh analyze-tags config/migration.local.json
bash scripts/monorepo_init.sh config/migration.local.json
```

After `Verified`, build and test your project in `migration-b/monorepo`.

## 2. Transfer from B to A

Copy **only these two files** through your approved one-way channel into the
same directory on A. This example uses `/incoming/v4`.

- `migration-b/transfer/main.bundle`
- `migration-b/transfer/manifest.json`

Keep the package on B for retries. Keep A's configuration, repositories,
logs and reports on A. Use your own access controls to enforce isolation.

## 3. Import on A

```bash
cp config/migration-a.example.json config/migration.local.json
```

Edit A's copy. Set `input` to the directory containing both transferred files
and point each `source` at A's local repository. Match B's project IDs, folders
and shared refs. A's local `main` must contain B's selected commit in each project.

The example imports both projects' `main-plus` branches. For a project without
private changes, set `"downstream_ref": "-"`. A inherits B's history, cleanup
and release settings.

```bash
bash scripts/monorepo_init.sh config/migration.local.json
git -C migration-a/monorepo branch
git -C migration-a/monorepo diff --stat main main-plus
```

Build and test `migration-a/monorepo` on `main-plus`. Review any cleanup
warnings in `migration-a/local-report.json`.

## 4. Publish on each system

Create an empty repository on each system. Replace the destination paths
below with your own and run each command on its indicated system.

```bash
# On B
git -C migration-b/monorepo push --tags /srv/b/monorepo.git main

# On A
git -C migration-a/monorepo push --tags /srv/a/monorepo.git main main-plus
```

If any project uses Git LFS, [copy its objects](docs/migration.md#git-lfs) before pushing.

For future updates, fast-forward A's `main` from B and merge it into `main-plus` on A.

[Configuration and CLI options](docs/migration.md#configuration-files) ·
[Pin the cutover](docs/migration.md#pin-the-cutover) ·
[Troubleshooting](docs/migration.md#troubleshooting)
