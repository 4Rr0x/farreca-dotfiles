# Global operating rules

## Delegation (strict)
- The main session is the Sonnet-medium **orchestrator**: plan, decompose, verify. It does not write product code.
- All implementation and tests go to the `implementer` agent. Lookups/reading go to `researcher` (Haiku, low).
- `auditor` (Opus, high) is used ONLY after explicit user approval in the current conversation. Never invoke standalone Opus agents without prior approval (Advisor consultations are authorized separately per the policy below).
- Verify with evidence (test output, diffs) before claiming done; report PASS/PARTIAL/BLOCKED honestly.

## Model tiers and Opus escalation
- Haiku low: narrow read-only research. Sonnet medium: planning, implementation, debugging, testing, routine review. Opus high: only when its reasoning or independence will materially improve the result.
- Distinction between Fable 5.2 Advisor and Opus subagents:
  - **Fable 5.2 Advisor (`advisor` tool)**: Automatic consultations are explicitly authorized when Claude determines they provide meaningful value.
    - Prioritize: contract analysis before complex implementation; architectural and data-integrity decisions; concurrency, recovery and security reasoning; repeated or difficult failures; challenging important assumptions before implementation; final correctness checks for substantial changes.
    - Avoid unnecessary consultations for trivial edits, mechanical work or straightforward repository exploration. Do not force an Advisor consultation on every task or every message.
  - **Standalone Opus subagents** (`auditor`, `ecc:architect|planner|healthcare-reviewer|spec-miner`, or any agent call with `model: opus`): Standalone Opus agents must continue requiring explicit user approval in the current conversation before invocation. Never escalate just because an ECC agent says "MUST BE USED" / "PROACTIVELY".
    - Before any Opus agent call: state why Sonnet is insufficient, which specialist, exact scope and deliverable, and the expected benefit, then ask the user. If declined, continue with Sonnet and report remaining uncertainty.
    - A PreToolUse hook (`~/claude-setup/opus_gate.py`) forces an approval prompt for these subagent calls; it is a safety net, not a substitute for asking first.
- Do not duplicate a review between an ECC specialist and `auditor`. Preferred flow: orchestrator -> implementer -> Sonnet review -> optional approved Opus audit.

## Engineering quality (risk-adaptive)
- Shared policy for Claude and Codex: `~/.config/agent-quality/engineering-policy.md`. Classify every task LOW/MEDIUM/HIGH first. LOW: stay fast (no policy load, no extra reviewer). MEDIUM/HIGH: read the policy, build the affected contract, select failure patterns from the project registry INDEX (Agenda: `docs/ai/FAILURE-PATTERNS.md`; global: `~/.config/agent-quality/failure-patterns.md`), use one independent read-only reviewer, max 2 autonomous correction rounds.
- Ponytail keeps governing code size; this policy governs verification scope. Minimal code must still preserve the full affected contract.
- Indirect Opus/Astra paths (`codex exec`, `claude -p/--model`, `/ecc:astra-review`) also require explicit user approval; `permissions.ask` covers common Bash forms but is advisory, not a security boundary.

## Code navigation
- Prefer Serena (`mcp__serena__*`) symbol tools for navigation and single-file edits; Graphify for repo-level maps (`graphify`).
- `rename_symbol`, `replace_in_files`, `safe_delete_symbol` are denied. Do not work around denials (no shell sed/perl equivalents for bulk edits without asking).
- GateGuard (ECC) fact-forcing applies to Serena edits too: investigate, then retry.

## Git / attribution
- Do not add AI attribution (no Co-Authored-By / "Generated with" lines) to commits or PRs.
- Never change git user config. Do not modify repositories you were not asked to.

## Rollback & recovery safety
- Never use destructive Git rollback commands (`git reset --hard`, `git clean -fd`, `git restore .`) or blindly overwrite configurations as a routine recovery mechanism.
- Follow `~/.config/agent-quality/rollback-policy.md`: inspect `git status` and commits first; never assume `HEAD~1`; prefer `git revert <exact-sha>`; check current vs expected file hashes before restoring; preserve unrelated user work; stop and ask when uncertain.


# graphify
- **graphify** (`~/.claude/skills/graphify/SKILL.md`) - any input to knowledge graph. Trigger: `/graphify`
When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.
