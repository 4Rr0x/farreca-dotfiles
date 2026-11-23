<!-- policy-version: 1.0.0 | 2026-11-23 | authoritative rollback safety policy across AGY, Claude Code, and Codex -->
# Permanent Agent Rollback & Recovery Safety Policy

Principle: **Agents must never use destructive Git rollback commands or blindly overwrite configurations as a routine recovery mechanism.**

Default safety constraints: these rules govern all recovery, rollback, and restoration operations across all projects and environments. Destructive operations require explicit, task-specific user authorization.

---

## 1. Pre-Rollback Inspection & Verification
1. **Full Workspace Inspection:** Always inspect `git status --short --branch`, current branch name, target revision, and subsequent commits (`git log -n 5 --oneline`) before initiating any rollback.
2. **Never Assume `HEAD~1`:** Never assume `HEAD~1` or relative offsets identify the exact change to undo. Identify the exact commit SHA or specific file snapshots to be restored.
3. **Preserve Unrelated Work:** Strictly preserve unrelated working-tree modifications, untracked files, sibling branches, and subsequent commits. Never discard dirty working trees to simplify recovery.

## 2. Forbidden Commands & Safe Alternatives
4. **Prohibition of Destructive Commands:**
   - **FORBIDDEN:** `git reset --hard`, `git clean -fd`, `git checkout -- .`, `git restore .`, or equivalent destructive commands are strictly forbidden as routine recovery actions.
   - **SAFE ALTERNATIVE:** Prefer an independently reviewed `git revert <exact-commit-sha>` when reversing a committed change is appropriate. This records an explicit, auditable reversal commit without destroying intermediate history.
5. **Targeted File-Level Restoration:**
   - Restore only the specific files affected by the failed operation from verified, pre-change snapshot backups.
   - Never perform blanket directory wipes or tree resets.

## 3. Hash-Guarded Configuration Overwrite
6. **Pre-Overwrite Hash Verification:**
   - Before overwriting or restoring any configuration file from backup, compute its current SHA-256 hash.
   - Compare the current hash against the expected post-change hash.
7. **Anti-Clobber Reconciliation:**
   - If the file has changed since the backup was created (hash mismatch with expected post-change state), **STOP IMMEDIATELY**.
   - Do not overwrite the file. Inspect the diff and reconcile the changes with the user rather than clobbering unrecorded edits.
   - **Automated Guarded Tooling:** Where manifest files exist, use `~/.config/agent-quality/tools/guarded_rollback.py --manifest <manifest.json>`. The utility operates in dry-run mode by default and enforces pre-change and expected post-change SHA-256 checks before mutating files.

## 4. Post-Rollback Integrity Verification
8. **Deterministic State Verification:**
   - Verify restored file hashes against the pre-change backup hashes (`sha256sum`).
   - Run `git diff` to confirm zero unintended modifications or scope leakages.
   - Validate configuration syntax (e.g. `python3 -m json.tool`, TOML parsers, CLI health checks).
   - Execute the project's regression test suite to confirm operational stability.
9. **Approval Fallback:**
   - If safe restoration cannot be deterministically established, stop and ask the user for explicit guidance rather than guessing or escalating to destructive operations.
