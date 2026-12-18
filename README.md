# **Monorepo Construction Toolkit**

This project provides scripts and configuration to **build a unified monorepo** from multiple legacy Git repositories. It supports scenarios where development continues in the old repos during migration, where multiple baselines must be maintained, and where tags and history must be preserved.

The toolkit automates:

* Cloning N remote Git repositories defined via configuration file
* Rewriting each repo into an assigned subdirectory
* Prefixing legacy tags to prevent collisions
* Optional artifact-shrinking (ex. replacing old `.jar` files)
* Merging unrelated histories into one monorepo
* Creating local branches that track every per-project branch
* Supporting multiple baselines and unified tagging later

---

## **Example Use Cases**

### 1. Build a first-generation monorepo

```bash
scripts/build-monorepo.sh config/repos.txt monorepo/ baseline-main baseline-2 baseline-3
```

### 2. Add additional commits from legacy repos

```bash
scripts/update-monorepo.sh monorepo/
```

### 3. Create local branches for every project branch

```bash
scripts/create-branches.sh monorepo/
```

### 4. Create unified tags later

```bash
cd monorepo
git tag v1.2.3 projA-v1.2.3 -m "Unified release v1.2.3"
```

---

## **Notes**

* Old tags are preserved but renamed (`repoA-<tag>`).
* Pushing the monorepo will **not push all branches automatically** — scripts are provided to create and push them.
* Large binary history can be pruned; Java JAR shrink is already supported.

