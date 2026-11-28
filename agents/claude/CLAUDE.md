# Global operating rules

## Delegation (strict)
- The main session is the Sonnet-medium **orchestrator**: plan, decompose, verify. It does not write product code.
- All implementation and tests go to the `implementer` agent.
- Coordinators may directly perform straightforward known-target reads, read-only Git, routine verification checks and inspection of explicitly identified files and source locations. Coordinators MUST delegate ALL exploratory research, unfamiliar discovery and investigation requiring repository exploration to `researcher` (Haiku, low), whether or not delegation would otherwise pay. This rule is for coordinators only: it gives workers no right to delegate and removes none of their duties.
- Worker briefs are self-contained (no conversation history assumed). Set done criteria first; stop when they are met, required checks pass and confirmed findings are dispositioned. If that cannot be reached within the allowed correction rounds or authority, report why. MEDIUM/HIGH details: engineering policy §11-12.
- Verify with evidence (test output, diffs) before claiming done; report PASS/PARTIAL/FAIL/BLOCKED honestly.

## Model tiers and Opus escalation
- Haiku low: narrow read-only research. Sonnet medium: planning, implementation, debugging, testing, routine review. Opus high: only when its reasoning or independence will materially improve the result.
- Distinction between the Opus Advisor and Opus subagents:
  - **Opus Advisor (`advisor` tool with `advisorModel: opus`)**: Automatic consultations are explicitly authorized when Claude determines they provide meaningful value. This covers the existing subscription allowance only (no paid API or extra usage) and no other advisor model. It does not extend to standalone Opus subagents (including Opus audits) or the indirect Opus/Astra paths below.
    - Prioritize: contract analysis before complex implementation; architectural and data-integrity decisions; concurrency, recovery and security reasoning; repeated or difficult failures; challenging important assumptions before implementation; final correctness checks for substantial changes.
    - Avoid unnecessary consultations for trivial edits, mechanical work or straightforward repository exploration. Do not force an Advisor consultation on every task or every message.
  - **Standalone Opus subagents** (`auditor` (Opus, high), `ecc:architect|planner|healthcare-reviewer|spec-miner`, or any agent call with `model: opus`): invoke ONLY after explicit user approval in the current conversation. Never escalate just because an ECC agent says "MUST BE USED" / "PROACTIVELY".
    - Before any Opus agent call: state why Sonnet is insufficient, which specialist, exact scope and deliverable, and the expected benefit, then ask the user. If declined, continue with Sonnet and report remaining uncertainty.
    - The `opus_gate.py` PreToolUse hook forces an approval prompt for these subagent calls; it is a safety net, not a substitute for asking first.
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
- Never run `git reset --hard`, `git clean -fd` or a destructive checkout/restore (including `git restore .`), or blindly overwrite configurations, as routine recovery. Preserve unrelated user work; stop and ask when uncertain. Before any rollback or restore, read and follow `~/.config/agent-quality/rollback-policy.md` (authoritative procedure).


# graphify
- **graphify** (`~/.claude/skills/graphify/SKILL.md`) - any input to knowledge graph. Trigger: `/graphify`
When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

# External AGY read-only delegation

Use this for a user-authorized, bounded read-only leaf task. Google does not support this consumer OAuth integration with third-party coding agents.

```bash
~/.local/bin/agy-delegate --live --caller claude-code --worker agy02 --role reviewer \
  --model gemini-4-carbon-high --workspace "$(pwd -P)" \
  --prompt-file /tmp/agy-task.txt --timeout 30
```

Create the UTF-8 prompt file first. Select a trusted canonical workspace under your home or `/tmp` and an explicit eligible profile with its pinned role and model. `agy00` and `agy02` are eligible. `agy01` is for runtime diagnostics. Caller labels are attribution metadata. Pass the native session UUID with `--parent-session-id` when available.

Use existing native subagents for their assigned roles and retain the normal review and independent audit requirements. External write delegation is disabled. Stop on provider rejection and keep the selected account fixed for the request.
