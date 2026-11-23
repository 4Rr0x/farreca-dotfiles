## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).

## Safe Rollback Policy

Agents must never use destructive Git rollback commands (`git reset --hard`, `git clean -fd`, destructive checkout/restore) or blindly overwrite configurations as a routine recovery mechanism.
Follow the authoritative policy at `~/.config/agent-quality/rollback-policy.md`:
- Inspect `git status`, branch, target revision, and subsequent commits before any rollback. Never assume `HEAD~1`.
- Prefer an independently reviewed `git revert <exact-commit-sha>` when reversing committed changes.
- For file-level rollback, restore only intended files from verified snapshots. Compare current hash against expected post-change hash before overwriting; stop and reconcile if changed.
- Preserve unrelated working-tree modifications, untracked files, branches, and commits.
- Verify restored state using file hashes, Git diffs, configuration validation, and applicable tests. If safe restoration cannot be established, ask the user.

