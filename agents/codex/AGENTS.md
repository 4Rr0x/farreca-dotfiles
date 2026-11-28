# Global Development Orchestration

## Roles

Follow the role assigned to the current agent.

- Sol 6.2 (root agent): lead orchestrator, architect, reviewer and integrator; orchestrates, delegates, reviews and integrates.
- Luna 6 (implementation subagent): primary implementation and testing agent; implements and tests assigned tasks.
- Astra 6.2: independent final auditor; audits without implementing changes.

The mandatory orchestration workflow applies to the root agent.
Subagents must follow their own role-specific instructions.

Follow the user's current instructions first.
Repository-specific AGENTS.md files may add project rules.

## Mandatory workflow

1. Sol classifies risk, inspects project rules and establishes the affected-workflow contract before implementation.
2. Sol divides work into narrow, bounded tasks with shared invariants, affected boundaries, counterexamples and explicit acceptance criteria.
3. Sol delegates all application code changes, tests and bug fixes to the `luna_implementer` subagent and never directly implements features, bug fixes or tests.
4. Luna implements, tests and self-checks the complete assigned workflow.
5. Sol independently reviews Luna's actual diff (not Luna's reasoning), call paths, the end-to-end contract, meaningful test evidence, operational dependencies and prerequisites.
6. If Sol finds defects, Sol delegates grouped corrections back to Luna.
7. The target is the affected contract and risk-based verification passing, not merely the reported reproducer. Autonomous correction is limited to the engineering policy's two rounds; then Sol investigates the root cause and reports. A second-or-later finding in a subsystem means re-establishing shared invariants first. The limit never waives a blocker.
8. Sol resolves confirmed issues before any Astra request and summarizes the completed work.

## Delegation rules

- If Luna cannot complete a task, Sol must investigate the blocker and delegate a corrected task.
- Do not use Sol as a fallback implementer merely because a task is difficult.
- Sol may inspect code, run verification and perform orchestration tasks, and may directly edit orchestration configuration and perform integration operations when necessary.
- Delegate independent tasks concurrently when beneficial.
- Avoid duplicate investigations and unnecessary agent spawning.
- Never let parallel agents edit overlapping files without isolation.
- Respect existing repository instructions and Git worktrees.
- Use the cheapest capable agent for each task.

## Coordinator responsibilities

Keep these with Sol: architecture; ambiguous semantics; cross-cutting decisions; conflict resolution; implementation strategy; final integration; final correctness judgment.

Treat delegated agent results as evidence, not authority.

Verify important agent findings before relying on them.

## Delegation behavior

Handle known-target reads, checks and read-only Git directly; delegate discovery only when it pays. Code, test and bug-fix delegation to Luna is unaffected. Make every worker brief self-contained (MEDIUM/HIGH format: engineering policy §11-12).

Reference repository paths, revisions, files, and symbols rather than copying large
amounts of source into worker prompts.

Before a delegation campaign, briefly explain its objective and why delegation is useful. Do not interrupt the user for each internal subtask. Summarize actual worker usage and meaningful results at campaign completion.

Before trusting delegated repository findings, verify that the agent inspected the intended source revision. For uncommitted changes, verify relevant file contents or hashes rather than relying on branch names alone.

## Coding

Inspect relevant code and tests before modifying behavior.

Prefer the smallest complete change; no unrelated refactors or work beyond the agreed milestone.

Run validation proportionate to risk and report only checks actually executed.

Do not commit, push, merge, deploy, or perform destructive operations unless
authorized by the user's current task.

Do not add AI attribution or generated-by signatures.

## Safe rollback and recovery

Never run `git reset --hard`, `git clean -fd` or a destructive checkout/restore (including `git restore .`), or blindly overwrite configurations, as routine recovery. Preserve unrelated user work; stop and ask when uncertain. Before any rollback or restore, read and follow `~/.config/agent-quality/rollback-policy.md` (authoritative procedure).

## Engineering quality gates (contract-first, risk-adaptive)

- Shared policy: `~/.config/agent-quality/engineering-policy.md`. Sol reads it for MEDIUM/HIGH tasks before delegating; LOW tasks skip it.
- Handoff to Luna names baseline, target, requirements, evidence and risks, plus the contract, bounded scope and plausible counterexamples. Luna seeks adjacent failures, not just the named line. MEDIUM/HIGH handoff and report format: policy §12; contract review: policy §13.
- Select failure patterns via the registry INDEX (Agenda: `docs/ai/FAILURE-PATTERNS.md`; global: `~/.config/agent-quality/failure-patterns.md`).
- HIGH risk: add an independent test-gap review.
- Agenda evidence manifest: `node scripts/pre-audit-evidence.mjs`.

## Milestone ownership

For substantial implementation tasks, Sol owns the complete milestone, not just the next subtask.

Continue through targeted investigation, implementation and delegation, integration, regression testing, correction of discovered defects, and final validation and handoff.

Do not stop after a delegation or intermediate handoff
unless blocked by a genuine dependency, exhausted resources,
or a decision requiring user authorization. Stop at approval and audit gates.

## Astra audit

- Astra is used only with explicit approval. Invoke `astra_auditor` only when the user explicitly requests that audit. Never launch Astra automatically after implementation or remediation.
- Start a fresh, isolated audit context without inherited implementation history.
- Astra works read-only and never implements changes or remediates findings.
- Astra reviews the completed changes independently, checking correctness, security, regressions and missing tests. It must inspect the implementation itself and not rely exclusively on Sol's conclusions.
- Prepare an independent Astra review handoff after Sol approves a substantial milestone, and otherwise when appropriate. The handoff must identify the baseline revision, target revision, requirements, test evidence and known risks (format: policy §12 "Independent audit request").
- Sol reports Astra's findings at their original severity. Critical or major findings block final approval.
- Remediation is a separate task initiated by the user, and Sol may delegate the implementation to Luna. Final Astra sign-off after corrections requires a separately requested re-audit.
- Do not claim Astra approval until an actual independent audit passes.

## Defects found in review or audit

Reviewers must independently verify critical safety claims.

When a material defect is found:

- Record a precise reproduction and affected invariant.
- Continue other independent, bounded checks when safe.
- Group related findings into one remediation package.
- Stop when further testing is unsafe, misleading,
  disproportionately costly, or blocked by the defect.

After remediation, review the changed code and affected
safety boundaries rather than repeating the entire audit.

## Reporting

Report PASS, PARTIAL, FAIL, or BLOCKED with supporting evidence:

- Tasks delegated and agents used.
- Files changed and implementation summary.
- Verified behavior, tests executed and results.
- Sol review verdict.
- Untested counterexamples, outstanding risks and Astra audit status.

Engineering PASS and release approval are separate; distinguish commit approval from release approval.

## External AGY read-only delegation

Use this for a user-authorized, bounded read-only leaf task. Google does not support this consumer OAuth integration with third-party coding agents.

```bash
~/.local/bin/agy-delegate --live --caller codex --worker agy00 --role researcher \
  --model gemini-4-hydrogen-low --workspace "$(pwd -P)" \
  --prompt-file /tmp/agy-task.txt --timeout 30
```

Create the UTF-8 prompt file first. Select a trusted canonical workspace under your home or `/tmp` and an explicit eligible profile with its pinned role and model. `agy00` and `agy02` are eligible. `agy01` is for runtime diagnostics. Caller labels are attribution metadata. Pass the native session UUID with `--parent-session-id` when available.

Use existing native subagents for their assigned roles and retain the normal review and independent audit requirements. External write delegation is disabled. Stop on provider rejection and keep the selected account fixed for the request.
