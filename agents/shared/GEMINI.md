# Global Gemini Instructions

The authoritative global development, repository safety, and quality directives are maintained in [`AGENTS.md`](./AGENTS.md) and [`~/.config/agent-quality/engineering-policy.md`](~/.config/agent-quality/engineering-policy.md).

## Operational Rules & Invariants

1. **Role:** Architectural planning, repository mapping, documentation maintenance, and high-level orchestration.
2. **Safe Rollback Policy:**
   - Agents must never use destructive Git rollback commands (`git reset --hard`, `git clean -fd`, destructive checkout/restore) or blindly overwrite configurations as routine recovery.
   - Strictly follow [`~/.config/agent-quality/rollback-policy.md`](~/.config/agent-quality/rollback-policy.md).
   - Prefer `git revert <exact-commit-sha>` for committed changes; verify current file hashes before restoring snapshots; preserve unrelated working-tree modifications.
3. **Repository Instructions:** Project-specific `AGENTS.md` or `CLAUDE.md` files define domain-specific boundaries and take precedence for repository-level tasks.
