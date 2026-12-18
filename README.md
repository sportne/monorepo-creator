# Monorepo Creator

Migrate several Git repositories into one for a new major version. Each project
gets its own directory. Keep the original repositories for maintenance releases.

**Data flows only from B to A.** Build `main` on B. A imports that exact history
and merges its private changes into `main-plus`. Keep A's repositories, config,
logs and reports on A. Use your own access controls to enforce isolation.
The tool works in temporary clones and never pushes.

## 1. Configure both systems

Use the same toolkit revision and Git version on both systems. You'll need
Bash, Python 3.9+, Git 2.38+, a configured Git identity and full SHA-1 histories.
The toolkit includes `git-filter-repo`.

From the toolkit root on each system, copy the [example config](config/repos.conf)
and edit the copy to use that system's sources.

```bash
cp config/repos.conf config/repos.local
```

**On B**

```text
# id   source             folder
api    /srv/b/api.git     api
web    /srv/b/web.git     web
```

**On A**

```text
# id   source             folder   shared-ref        downstream-ref
api    /srv/a/api.git     api      refs/heads/main   main-plus
web    /srv/a/web.git     web      refs/heads/main   -
```

Make sure A's local `main` contains B's selected commit for each project.
Match IDs, folders and shared refs across systems. The last two columns
default to `refs/heads/main` and `main-plus`. Use `-` on A for a project with
no private branch. If maintenance work is ongoing, [pin the cutover](docs/migration.md#pin-the-cutover).

## 2. Build on B

Choose a new output directory outside the source repositories. Review
[optional settings](#optional-settings-on-b) before running the build.

```bash
bash scripts/monorepo_init.sh b --config config/repos.local --output migration-b
```

After `Verified`, build and test your project in `migration-b/monorepo`.
Transfer **only** `main.bundle` and `manifest.json` from `migration-b/transfer/`
together through your approved one-way channel. Keep a copy on B for retries.

## 3. Import on A

Point `--input` at the directory containing both transferred files. A reads
the migration settings from B's manifest.

```bash
bash scripts/monorepo_init.sh a --config config/repos.local \
  --input /incoming/v4 --output migration-a
git -C migration-a/monorepo diff --stat main main-plus
```

Build and test `migration-a/monorepo` on `main-plus`. Review any
[cleanup warnings](docs/migration.md#large-files) in `migration-a/local-report.json`.

## 4. Publish

Push to a new repository on each system. Publish `main` on B and both `main`
and `main-plus` on A. Push tags explicitly on each system with `git push <remote> --tags`.
For future work, fast-forward A's `main` from B and merge it into `main-plus` on A.

## Optional settings on B

By default, the tool joins histories at cutover, keeps all file contents and
prefixes project tags with their IDs, such as `api-v2.5.6`. Add flags to the
build command in step 2 to change those defaults.

| Goal | Add to the B command |
| --- | --- |
| [See other projects in historical checkouts](docs/migration.md#historical-checkouts) | `--history interleave` |
| [Shrink or remove old files over 500 KB](docs/migration.md#large-files) | `--large-files shrink` or `--large-files remove` |
| [Combine tags shared by all projects](docs/migration.md#release-tags) | `--combine-tags` |
| [Carry forward earlier project versions](docs/migration.md#carry-forward) | `--tag-strategy carry-forward` |
| [Use Semantic Versioning for carry-forward](docs/migration.md#version-ordering) | `--tag-strategy carry-forward --version-order semantic` |

Preview carry-forward releases without migrating. Add `--version-order semantic`
to preview that ordering.

```bash
bash scripts/monorepo_init.sh analyze-tags --config config/repos.local
```

[Migration reference](docs/migration.md) · [Troubleshooting](docs/migration.md#troubleshooting)
