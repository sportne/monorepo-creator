#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/common.sh"

REPOS_FILE="$TOOLS_ROOT/config/repos.lst"

update_repo() {
    local repo_key="$1"
    local ssh_url="$2"

    local bare_dir="$TMP_ROOT/${repo_key}.bare.git"

    # Fetch latest from SSH remote into the bare repo (or re-clone if missing)
    if [[ -d "$bare_dir" ]]; then
        pushd "$bare_dir" > /dev/null
        git fetch --all --prune
        popd > /dev/null
    else
        git clone --bare "$ssh_url" "$bare_dir"
        # You may need to re-run filter-repo transformations here, or
        # keep a filtered clone separate from the "raw" bare clone.
    fi

    # In practice, you’ll probably keep a FILTERED clone and fetch from that,
    # or rebuild the filtered clone from raw each time using a hash of last synced commit.
}

merge_updates_into_monorepo() {
    pushd "$MONOREPO_ROOT" > /dev/null

    # Fetch updated remotes
    awk '!/^#/ {print $1}' "$REPOS_FILE" | while read -r repo_key; do
        git fetch "$repo_key" --tags
    done

    # Merge updated baselines again (same logic as in init script)
    # and/or feature branches if desired.

    popd > /dev/null
}

main() {
    awk '!/^#/ && NF >= 3 {print $1, $2}' "$REPOS_FILE" | while read -r repo_key ssh_url; do
        update_repo "$repo_key" "$ssh_url"
    done

    merge_updates_into_monorepo
}

main "$@"
