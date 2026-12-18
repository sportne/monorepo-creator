#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/common.sh"

REPOS_FILE="$TOOLS_ROOT/config/repos.lst"
BASELINES_FILE="$TOOLS_ROOT/config/baselines.lst"
TAG_PREFIX_FILE="$TOOLS_ROOT/config/tag_prefixes.lst"

# helper: lookup tag prefix by repo_key
get_tag_prefix() {
    local repo_key="$1"
    awk -v key="$repo_key" '$1 == key { print $2 }' "$TAG_PREFIX_FILE"
}

init_monorepo() {
    if [[ ! -d "$MONOREPO_ROOT/.git" ]]; then
        echo "Initializing monorepo at $MONOREPO_ROOT"
        git init "$MONOREPO_ROOT"
    else
        echo "Monorepo already initialized at $MONOREPO_ROOT"
    fi
}

process_repo() {
    local repo_key="$1"
    local ssh_url="$2"
    local subdir="$3"

    local work_dir="$TMP_ROOT/$repo_key"
    local bare_dir="$TMP_ROOT/${repo_key}.bare.git"

    echo "=== Processing $repo_key ($ssh_url) into subdir $subdir ==="

    # Fresh bare clone from SSH
    rm -rf "$work_dir" "$bare_dir"
    git clone --bare "$ssh_url" "$bare_dir"

    pushd "$bare_dir" > /dev/null

    # Replace JAR contents in non-head commits (your existing shrinking logic here)
    # Example placeholder function (you’d replace with your real implementation):
    # shrink_jars_except_head

    # Move repo contents into subdirectory
    run_git_filter_repo --to-subdirectory-filter "$subdir"

    # Prefix tags
    local tag_prefix
    tag_prefix="$(get_tag_prefix "$repo_key")"
    if [[ -n "$tag_prefix" ]]; then
        run_git_filter_repo --tag-rename '':"$tag_prefix"
    fi

    # GC for space savings
    git gc --aggressive --prune=now

    popd > /dev/null

    # Add as remote to monorepo and fetch
    pushd "$MONOREPO_ROOT" > /dev/null

    git remote remove "$repo_key" 2>/dev/null || true
    git remote add "$repo_key" "$bare_dir"
    git fetch "$repo_key" --tags

    popd > /dev/null
}

merge_into_baselines() {
    pushd "$MONOREPO_ROOT" > /dev/null

    # For each baseline branch name, create a monorepo branch and merge
    while read -r baseline_branch; do
        [[ -z "$baseline_branch" || "$baseline_branch" =~ ^# ]] && continue

        echo "=== Building monorepo baseline: $baseline_branch ==="

        # Seed the baseline from the first repo’s baseline branch
        local first_repo_key
        first_repo_key="$(awk '!/^#/ {print $1; exit}' "$REPOS_FILE")"

        # Create or reset branch
        git checkout -B "$baseline_branch" "$first_repo_key/$baseline_branch"

        # Now merge each additional repo’s baseline branch into it
        awk '!/^#/ {print $1}' "$REPOS_FILE" | tail -n +2 | while read -r repo_key; do
            echo "Merging $repo_key/$baseline_branch into $baseline_branch"
            git merge --allow-unrelated-histories --no-edit "$repo_key/$baseline_branch"
        done

    done < "$BASELINES_FILE"

    popd > /dev/null
}

main() {
    init_monorepo

    # Process each legacy repo
    awk '!/^#/ && NF >= 3 {print $1, $2, $3}' "$REPOS_FILE" | while read -r repo_key ssh_url subdir; do
        process_repo "$repo_key" "$ssh_url" "$subdir"
    done

    # Merge baselines
    merge_into_baselines
}

main "$@"
