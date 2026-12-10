## graphify

When `graphify-out/graph.json` exists in the project you are working in, it holds a knowledge graph with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- In a project that has `graphify-out/`, run `graphify update .` after modifying code to keep the graph current (AST-only, no API cost).
- Run graph commands from that project's root. Never target `$HOME` or a folder that only holds several projects.

## Safe Rollback Policy

Never run `git reset --hard`, `git clean -fd` or a destructive checkout/restore (including `git restore .`), or blindly overwrite configurations, as routine recovery. Preserve unrelated user work; stop and ask when uncertain. Before any rollback or restore, read and follow `~/.config/agent-quality/rollback-policy.md` (authoritative procedure).

