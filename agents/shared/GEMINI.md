# Global Gemini Instructions

Authoritative shared policies: [`AGENTS.md`](./AGENTS.md), [`engineering-policy.md`](~/.config/agent-quality/engineering-policy.md), and [`rollback-policy.md`](~/.config/agent-quality/rollback-policy.md). Project-specific `AGENTS.md` / `CLAUDE.md` files take precedence for repository-level tasks.

## Hydrogen-Only Workflow & Roles

Default implementation model: `Gemini 4 Hydrogen (High)` (`gemini-4-hydrogen-high`). Do not rely on Neon, Carbon, Claude, or external paid APIs.

- **Initial global default vs per-role pinning**: The dotfiles installer initializes `~/.gemini/antigravity-cli/settings.json` `"model"` to `"Gemini 4 Hydrogen (High)"` on fresh installations as AGY-owned mutable runtime state (preserving existing user preferences, runtime Hydrogen changes, and reporting non-Hydrogen defaults without silent overwrites). Every role session launched via `~/.gemini/config/bin/agy-role <role>` deterministically pins `--agent`, `--model`, and `--effort` regardless of `settings.json`.

All custom AGY roles set `subagent: false` and omit delegation, workflow, and swarm tools because AGY `1.5.16` `agent.md` frontmatter uses `model: inherit` without per-role reasoning enforcement and native subagents inherit the parent session. **Always launch each role in an explicit session via `~/.gemini/config/bin/agy-role <role>`** (do not invoke custom roles via native subagents or unpinned `agy --agent ...`):

| Role (`agy-role <role>`) | Pinned Model | Reasoning (`--effort`) | Scope & Enforcement |
|---|---|---|---|
| `researcher` | `gemini-4-hydrogen-low` | `low` | Read-only (`read_file`, confined `run_command`, `search_web`); enforced via `readonly_guard.py` (Landlock + seccomp + non-shell exec) + `permissions.deny`; no native delegation |
| `implementer-lite` | `gemini-4-hydrogen-medium` | `medium` | `LOW`-risk scoped edits + focused tests; delegation/workflow/swarm denied |
| `implementer` | `gemini-4-hydrogen-high` | `high` | Default `MEDIUM`/`HIGH` implementation + adversarial regression; delegation/workflow/swarm denied |
| `planner` | `gemini-4-hydrogen-xhigh` | `xhigh` | Risk classification, contracts, explicit `agy-role` session packets; read-only (`read_file`, confined `run_command`, `update_steps`, `ask_question`) enforced via `readonly_guard.py` + `permissions.deny`; no native delegation |
| `reviewer` | `gemini-4-hydrogen-xhigh` | `xhigh` | Fresh-session read-only counterexample review; enforced via `readonly_guard.py` + `permissions.deny`; no native delegation |

Supported `agy-role` CLI interface:
- `agy-role <role> [options]` supports `-p`/`--print`/`--prompt`, `-i`/`--prompt-interactive`, `--print-timeout`, `--output-format`, `--input-format`, `--json-schema`, `--disable-slash-commands`, `-c`/`--continue`, `-r`/`--resume`/`--conversation`, `--add-dir`, `--project`, `--new-project`, `--log-file`, `--sandbox`, and single `--settings` (restricted to `colorScheme`, `useTerminalCursor`, and additive `permissions.deny` rules).
- Conflicting `--agent`/`--model`/`--effort` overrides (single-dash or double-dash), duplicate or policy-weakening `--settings`, unsupported flags (`--mode`, `--dangerously-skip-permissions`, `--remote-agent`), subcommands, and positional arguments (including after `--`) fail closed. Pass prompt strings containing flag-like tokens via `-p "<text>"` or `-p=<text>`.

## Execution Policy Integration

- **Risk-adaptive & contract-first**: Classify `LOW | MEDIUM | HIGH` first per `engineering-policy.md`. `LOW` stays fast (`implementer-lite`); `MEDIUM`/`HIGH` require an affected contract before edits and targeted failure-pattern selection.
- **Bounded scope & minimal context**: Enforce explicit file ownership, reference paths/symbols/SHAs instead of pasting large blocks, and cap autonomous remediation at 2 rounds before root-cause investigation.
- **Verification & escalation**: Verify `git status`/`git diff` against scope, report exact executed commands and observed outputs (`PASS | PARTIAL | BLOCKED`), and escalate to the user on architectural ambiguity.
- **External audit handoff**: Never auto-launch external Codex or Claude audits. When external verification is required, produce an audit-ready handoff (baseline SHA, target SHA/diff, contract, test evidence, risks); same-model Hydrogen review is not equivalent to independent cross-model auditing.
- **Safe rollback**: Never use destructive Git commands (`git reset --hard`, `git clean -fd`, destructive checkout/restore). Follow `rollback-policy.md`.
