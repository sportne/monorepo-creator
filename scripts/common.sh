#!/usr/bin/env bash
set -euo pipefail

# Resolve tools repo root (directory containing this scripts/ dir)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOLS_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# Path to vendored git-filter-repo
GIT_FILTER_REPO_PY="$TOOLS_ROOT/3rd-party/git-filter-repo.py"

# Directories for monorepo and temp clones
MONOREPO_ROOT="$TOOLS_ROOT/monorepo"
TMP_ROOT="$TOOLS_ROOT/tmp"

mkdir -p "$MONOREPO_ROOT" "$TMP_ROOT"

# Helper: run git-filter-repo on the current repo
run_git_filter_repo() {
    # All args passed through
    python3 "$GIT_FILTER_REPO_PY" "$@"
}
