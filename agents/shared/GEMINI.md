# Global Gemini Instructions

Authoritative shared policies: [`AGENTS.md`](./AGENTS.md), [`engineering-policy.md`](~/.config/agent-quality/engineering-policy.md), and [`rollback-policy.md`](~/.config/agent-quality/rollback-policy.md). Project-specific `AGENTS.md` / `CLAUDE.md` files take precedence for repository-level tasks.

## Hydrogen-Only Workflow & Roles

Default implementation model: `Gemini 4 Hydrogen (High)` (`gemini-4-hydrogen-high`). Do not rely on Neon, Carbon, Claude, or external paid APIs.

Because AGY custom `agent.md` frontmatter supports `model: inherit` without per-agent `effort` enforcement—and native subagents inherit the parent session's reasoning tier—launch each role in an explicit session via `~/.gemini/config/bin/agy-role <role>` (or `agy --agent <role> --model gemini-4-hydrogen-<level> --effort <level>`):

| Role (`--agent`) | Reasoning (`--effort`) | Scope & Tool Access |
|---|---|---|
| `researcher` | `low` | Read-only (`read_file`, confined `run_command`, `search_web`); enforced via `readonly_guard.py` (OS Landlock + seccomp + non-shell exec) + `permissions.deny` |
| `implementer-lite` | `medium` | `LOW`-risk scoped edits + focused tests; no subagent spawning |
| `implementer` | `high` | Default `MEDIUM`/`HIGH` implementation + adversarial regression; no subagent spawning |
| `planner` | `xhigh` | Risk classification, contracts, explicit role-session packets; read-only (`read_file`, confined `run_command`, `update_steps`, `ask_question`) enforced via `readonly_guard.py` + `permissions.deny`; no native delegation |
| `reviewer` | `xhigh` | Fresh-session read-only counterexample review; enforced via `readonly_guard.py` + `permissions.deny` |

## Execution Policy Integration

- **Risk-adaptive & contract-first**: Classify `LOW | MEDIUM | HIGH` first per `engineering-policy.md`. `LOW` stays fast (`implementer-lite`); `MEDIUM`/`HIGH` require an affected contract before edits and targeted failure-pattern selection.
- **Bounded scope & minimal context**: Enforce explicit file ownership, reference paths/symbols/SHAs instead of pasting large blocks, and cap autonomous remediation at 2 rounds before root-cause investigation.
- **Verification & escalation**: Verify `git status`/`git diff` against scope, report exact executed commands and observed outputs (`PASS | PARTIAL | BLOCKED`), and escalate to the user on architectural ambiguity.
- **External audit handoff**: Never auto-launch external Codex or Claude audits. When external verification is required, produce an audit-ready handoff (baseline SHA, target SHA/diff, contract, test evidence, risks); same-model Hydrogen review is not equivalent to independent cross-model auditing.
- **Safe rollback**: Never use destructive Git commands (`git reset --hard`, `git clean -fd`, destructive checkout/restore). Follow `rollback-policy.md`.
