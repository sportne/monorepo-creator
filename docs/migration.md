# Migration reference

[Back to the migration steps](../README.md)

Run commands from the toolkit root. For help, run
`bash scripts/monorepo_init.sh b --help`. Replace `b` with `a` or `analyze-tags`
to see the options for that command.

## Configuration files

Copy the [B example](../config/migration-b.example.json) or
[A example](../config/migration-a.example.json) to `config/migration.local.json`
on the corresponding system. Git ignores `config/*.local.json`. Keep one file
per system and pass its path as the only argument.

```bash
bash scripts/monorepo_init.sh config/migration.local.json
```

JSON keys follow the CLI names below with underscores in place of hyphens.
Relative paths for local sources, input and output start at the JSON file's
directory. Git URLs and SSH addresses such as `git@host:group/api.git` pass
through unchanged.

| Field | How to set it |
| --- | --- |
| `role` | `"b"` builds the package. `"a"` imports it. |
| `projects` | One entry per repository with `id`, `source`, `folder`, optional `shared_ref` and, on A, optional `downstream_ref`. See [cutover settings](#pin-the-cutover). |
| `output` | A directory that does not yet exist. A failed run removes it, so you can retry with the same path. |
| `input` | A only. Directory containing B's `main.bundle` and `manifest.json`. |
| `history` | B only. `"merge"` or `"interleave"`. |
| `large_files`, `threshold_bytes`, `protect_tag` | B only. Choose `"keep"`, `"remove"` or `"shrink"`, a positive byte count and a tag name or `null` for no extra protection. |
| `combine_tags` | `true` selects all eligible releases. `false` disables automatic selection. `null` on A inherits B's choice. A always retains B's tags. |
| `combine_tag` | Use `[]` for no explicit requests. To select specific releases, set `combine_tags` to `false` and use a list such as `["v2.5.6", "v2.5.7"]`. |
| `tag_strategy` | `"strict"` or `"carry-forward"`. Leave `null` on A to inherit B's strategy. |
| `version_order`, `tag_prefix` | For carry-forward use `"components"` or `"semantic"` and `"v"`, `"V"` or `""`. Set both to `null` for strict matching or to inherit on A. |

To preview B's release selections without writing migration output, run
`bash scripts/monorepo_init.sh analyze-tags config/migration.local.json`.
The preview also stops if B's histories contain submodules.
For a standalone carry-forward preview file, set `role` to `"analyze-tags"`
and include only `projects`, `version_order` and `tag_prefix` alongside it.

### Using flags instead

The original commands still accept a whitespace-separated project list.
Copy [repos.conf](../config/repos.conf) to `config/repos.local` and edit it
separately on each system. The examples below use this format.

```bash
# On B
bash scripts/monorepo_init.sh b --config config/repos.local --output migration-b

# On A, after transfer
bash scripts/monorepo_init.sh a --config config/repos.local --input /incoming/v4 --output migration-a
```

## Pin the cutover

Use a shared tag to freeze the last upstream commit for the new major version.
Pin A's private branch separately if later maintenance merges might reach it.
In JSON, set `"shared_ref": "refs/tags/v4-cutover"` on both systems and
`"downstream_ref": "refs/tags/v4-cutover-plus"` on A. The following project
lists show the equivalent settings for the flag-based commands.

**B's config**

```text
# id    source            folder   shared-ref
api     /srv/b/api.git    api      refs/tags/v4-cutover
web     /srv/b/web.git    web      refs/heads/main
```

**A's config**

```text
# id    source            folder   shared-ref             downstream-ref
api     /srv/a/api.git    api      refs/tags/v4-cutover   refs/tags/v4-cutover-plus
web     /srv/a/web.git    web      refs/heads/main        -
```

| Field | Rules |
| --- | --- |
| ID and folder | Each must be unique. Use letters, digits, underscores, dots and hyphens. Start with a letter, digit or underscore. Folders are top-level directories. |
| Source | Path or Git URL accessible on that system. Use JSON for local paths containing spaces. |
| Shared ref | `refs/heads/main` (default) or `refs/tags/<name>`. A shared tag must identify the same commit on both systems and be reachable from `main`. |
| Downstream ref | On A only. Use a local branch (default `main-plus`), `refs/tags/<name>`, a full 40-character commit ID or `-` to skip private history. |

A's local `main` must contain B's selected commit. Keep the mirror current
through all upstream merges on A. A lagging `main-plus` is fine. A rejects a
branch that has merged upstream commits beyond B's cutover. Review cherry-picks
separately because this check uses ancestry.

## Historical checkouts

The default `--history merge` joins the project histories at cutover. Earlier
commits generally contain just one directory. Choose `--history interleave` on
B for historical checkouts that include the other projects.

Interleaving processes parents before children, then picks the earliest ready
commit by committer time. Project ID and filtered commit ID break ties.
Each checkout includes the project's own snapshot and the latest first-parent
snapshots of the other projects. Side-branch changes enter the main line at
their merge. Empty directories disappear. This timeline cannot guarantee
that every historical combination builds.

On A, private checkouts also include other projects' private snapshots where
available. An imported B hash always shows B's snapshot. Both strategies
preserve merge history and empty commits. Interleaving needs extra disk space
for the filtered repositories and memory for their commit graphs.

### Find a migrated commit

Moving files into directories changes commit IDs. Look up the original full
hash in `projects.<id>.commits`. This example uses the API cutover tag on B.

```bash
old=$(git -C /srv/b/api.git rev-parse 'v4-cutover~1')
new=$(python3 -c 'import json, sys
print(json.load(open(sys.argv[1]))["projects"]["api"]["commits"][sys.argv[2]])' \
  migration-b/transfer/manifest.json "$old")
git -C migration-b/monorepo switch --detach "$new"
git -C migration-b/monorepo switch main
```

On A, use `migration-a/local-report.json` and `migration-a/monorepo`.
Return to `main-plus` after inspecting the checkout.

## Large files

| B option | Effect on eligible historical file versions |
| --- | --- |
| `--large-files keep` | Preserve all contents (default). |
| `--large-files shrink` | Replace the whole file's contents with a one-line marker containing its name, original byte count and blob ID. |
| `--large-files remove` | Delete the path in that snapshot. |

`--threshold-bytes 500000` is the default. Only regular files strictly larger
than the threshold qualify, regardless of extension. Symlinks are excluded.
Git LFS pointers are small, so they are kept as they are.

Protection follows file content across renames. B's cutover and the selected
A-only tip retain their contents. To protect another snapshot, add
`--protect-tag v2.5.6` on B. Every project needs that literal tag at or before
its cutover, matching on A and B. Other historical releases may contain
cleaned files, including combined releases.

**If A still uses a file B cleaned**, the importer warns and continues.
A private copy keeps its bytes. For a file inherited at its original path,
Git's merge of the unfiltered sources determines the result, including
upstream replacements or deletions. A shared ancestor retains B's cleaned
snapshot. See `projects.<id>.cleanup_overlap` in the local report.

## Git LFS

The migration moves LFS pointers, never the objects they refer to. Files tracked
by LFS appear as pointers in `monorepo` until you copy their objects. Run these
commands for each project that uses LFS before publishing. They need access to
that system's source repositories and destination.

```bash
git -C migration-b/monorepo lfs fetch --all file:///srv/b/api.git
git -C migration-b/monorepo lfs checkout
git -C migration-b/monorepo lfs push --all file:///srv/b/monorepo.git
```

On A, use A's sources, destination and `migration-a/monorepo`.

## Submodules

The migration stops if any selected commit contains a submodule, including one
that was later removed. Git reads `.gitmodules` only at the repository root, so
a submodule moved into a project directory can no longer be cloned or updated.

## Release tags

Reachable commit tags become `<id>-<tag>`. Unselected branches and their
unreachable tags are excluded. Keep original signed releases in the source
repositories because rewriting changes the signed objects.

With at least two projects, you can also create lightweight combined tags.
Each points to a separate commit containing the selected project directories.
Neither branch moves. The individual tags remain available.

| B option | Selection |
| --- | --- |
| `--combine-tags` | All exact tag names present in every project. |
| `--combine-tag v2.5.6` | One exact name. Repeat for more releases. A missing project tag stops the run. |
| `--tag-strategy carry-forward` | All recognized versions, with earlier versions filling gaps. |
| `--tag-strategy carry-forward --combine-tag v2.5.6` | One version present in at least one project. |

A keeps B's tag objects, annotations and release selections. A conflicting
target stops the import. When B combines automatically, A can also create
local releases. Use a distinct private name and pass `--combine-tag` on A
to select a specific additional release.

### Carry forward

When projects release independently, each contributes its exact version or
the highest earlier version, even across major versions. Projects with no prior
version are absent. Untagged commits never fill gaps.

| Combined release | API tag | Web tag |
| --- | --- | --- |
| `v2.5.3` | `2.5.3` | Absent |
| `v2.5.4` | `2.5.3` | `V2.5.4` |
| `v2.5.6` | `v2.5.6` | `V2.5.4` |

The preview shows a dash for an absent project. This example on B combines
carry-forward releases with interleaved history and smaller historical files.

```bash
bash scripts/monorepo_init.sh b --config config/repos.local --output migration-b \
  --history interleave --large-files shrink --tag-strategy carry-forward
```

### Version ordering

Both modes ignore a leading `v` or `V` and preserve individual tag spelling.
Combined names default to `v`. Use `--tag-prefix V` or `--tag-prefix ''` for
uppercase or no prefix. Supplying a version order or prefix alone enables
automatic carry-forward.

- **`--version-order components` (default)** splits on dots and hyphens. Start
  with a number, then use any number of ASCII alphanumeric components. The
  first difference wins. Numbers sort numerically before case-insensitive text.
  Shorter matching sequences come first. For example, `2.1.0.1.2.21.0-sprint-55`
  follows `2.1.0.1.2.21.0-sprint-9` and precedes `2.1.0.1.2.21.1`.
- **`--version-order semantic`** uses [SemVer 2.0.0](https://semver.org/spec/v2.0.0.html).
  It requires major, minor and patch numbers. Prereleases precede the final
  release. Build metadata is omitted from ordering and combined names.

Equivalent tags within a project must point to the same original commit.
The first spelling in lexical order wins. Unrecognized tags remain available
as individual project tags. A inherits B's settings and verifies B's selections,
including omitted projects, before adding private releases.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| Output directory already exists | Choose a fresh path, or delete the earlier result if you no longer need it. |
| Submodules are not supported | The message names the commit and path. Leave that project out, or migrate a copy of it whose history has no submodules. Use the same copy as the basis for both systems. |
| `badTimezone` or `zeroPaddedDate` warnings | An old source commit has a malformed date. It is migrated unchanged. A server that checks objects on push might reject it. |
| A includes upstream history beyond cutover | Pin an earlier A-local `downstream_ref` (column five in the list) and reuse B's package. |
| Source merge conflict | In a separate A-local clone, merge B's pinned commit into a temporary branch based on the selected private tip. Resolve the conflict and set `downstream_ref` to that branch. |
| Checksum mismatch | Transfer both files again from the same verified B output over a trusted channel. The checksum detects corruption but cannot authenticate the sender. |
| Shared history or tag mismatch | Compare toolkit and Git versions, project settings, mirror history and tag targets on both systems. Keep B's package unchanged. |

B's `transfer/manifest.json` and A's `local-report.json` list the main hash,
commit maps, cleanup policy and original byte counts. For combined releases,
`combined_tags` maps names to commits. Carry-forward adds `release_sources`
and `ignored_tags`. Keep A's report on A.

To test the toolkit with disposable local Git repositories, run
`python3 -m unittest discover -s tests -v`.
