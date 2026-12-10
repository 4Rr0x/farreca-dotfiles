<!-- policy-version: 1.1.0 | 2026-11-27 | shared by Claude Code, Codex and AGY | keep < 120 lines -->
# Engineering policy (risk-adaptive)

Principle: **minimize implementation complexity, not verification scope.** A small change is not complete if it breaks an affected subsystem's invariant. Finding an unrelated defect does not authorize unbounded scope growth (see §5).
Precedence: user instruction > repository AGENTS.md/CLAUDE.md > this policy > plugin defaults (Ponytail, ECC, Superpowers).

## 1. Classify risk first (one line in the task note)
Score impact, blast radius, security exposure, complexity, reversibility, observability. Highest applicable tier wins; when unsure between two tiers, take the higher.
- **LOW**: docs, formatting, isolated small UI fix.
- **MEDIUM**: API contracts, business logic, DB query behaviour, cross-module change.
- **HIGH**: auth, tenant isolation, reminder/message dispatch, concurrency, persistent state, recovery/backup, external-provider outcomes, security, production monitoring, migrations, activation.

## 2. Requirements per tier
**LOW** – smallest complete change; focused check; no extra reviewer; no failure-pattern load; no expensive auditor. Ponytail `full` stays as is.
**MEDIUM** – add: (a) affected-contract note (entry points, callers/consumers, invariants); (b) select relevant failure patterns (§6); (c) negative + boundary tests; (d) independent read-only review when the change is material (one reviewer, Sonnet-class), and a client or repository instruction that requires review for every MEDIUM change governs for that client; (e) test-gap check by someone other than the test author; (f) focused integration run.
**HIGH** – add: (a) written behavioural + safety contract incl. state transitions and failure modes before delegation; (b) independent pre-implementation challenge when the contract is non-obvious (Opus Advisor (Claude), Claude sessions only / Sol; no other Opus use, whether agent or CLI, and no Astra); (c) adversarial post-implementation review; (d) independent test-gap analysis with a risk→test matrix (§7); (e) real boundary tests where mocks cannot show the failure (DB, clock/DST, concurrency, crash/restart); (f) cross-component integration verification on the combined candidate; (g) findings disposition (§5); (h) final independent audit **only if separately approved** by the user.

## 3. Roles
- Orchestrator (Claude orchestrator / Codex Sol): classifies, builds the contract, delegates with non-overlapping write scopes, verifies evidence on the actual candidate revision, tracks rounds. Does not write product code. Never self-approves.
- Implementer (Claude `implementer` / Codex Luna, Terra): implements; traces entry points and consumers; looks for adjacent failures and shared invariants; writes regression tests that fail on the original defect (or a controlled mutation); reports unexecuted checks honestly; never approves own work.
- Reviewer: read-only, different agent from author, cheapest adequate model. Goal is counterexamples, not confirmation. Must read code and tests, not the implementer's report. Finding = {evidence, affected contract, plausible failure scenario}.
- Opus (standalone agents or any other invocation, including CLI) / Astra: independent expensive audit; **explicit per-audit user approval**; state why a cheaper model is insufficient. Prepare handoff, do not invoke. Sole exception, Claude sessions only: an Opus Advisor consultation (Claude `advisor` tool) is not a standalone Opus agent; its authorization is set in Claude's CLAUDE.md, covers no agent, CLI call or Astra, and does not replace a required review or audit.
- Cheapest model that suffices: AGY handles eligible non-trivial bounded read-only exploration and lookups when the client routing rules call for it (Claude and Codex: on explicit user request); native Sonnet-class agents retain implementation and required review roles. Opus Advisor (Claude), Claude sessions only, remains for hard contract/architecture/concurrency/security/recovery questions.
Do not run several general reviewers over the same unchanged candidate.
An existing independent review of the same unchanged candidate that covers the required scope satisfies that review requirement and is not repeated; the author's own check never counts, a client rule naming who must review still applies (another review never replaces that role's own, e.g. Sol's review of Luna's diff), and it does not satisfy a separately required test-gap review, adversarial review or audit.

## 4. Evidence and completion
Completion claims cite commands actually executed on the candidate (SHA + dirty state), with results; skipped ≠ passed. Evidence is invalidated when its inputs change. Distinct states, never interchangeable:
`IMPLEMENTED → LANE_VERIFIED → INTEGRATION_VERIFIED → AUDIT_REVIEWED → MERGE_ELIGIBLE → PRODUCTION_AUTHORIZED`.
Verdicts: **PASS** (all required checks executed and passed), **PARTIAL** (something required not executed/unverified), **FAIL** (an executed check or confirmed finding shows a requirement is not met; takes precedence over PARTIAL), **BLOCKED** (cannot proceed safely). A role prompt that lists fewer verdicts still uses FAIL when it applies. Engineering PASS ≠ merge ≠ production approval. Agenda records this via its pre-audit evidence manifest (docs/ai/REVIEW-CONTRACT.md).

## 5. Findings and bounded remediation
Classify every confirmed finding: `introduced-regression | predictable-in-scope-omission | pre-existing | new-requirement | environment-limitation | documentation-drift | accepted-residual-risk`.
Related correctness work (same invariant / same workflow / defect in code the change touches or relies on) is in scope. Unrelated improvements are logged, not done.
Remediation loop: classify → name the violated invariant → check neighbouring code → fix root cause → add/strengthen regression evidence → rerun affected tests → focused (differential) re-review; full re-review only if architecture, a trust boundary or a critical invariant changed.
Before changing code or a test expectation, trace the setup and state transitions to the cause; a changed or removed assertion needs a requirement that justifies it. Check whether the contract or brief is itself the root cause: a correct implementation of a wrong requirement is still a defect.
**Max 2 autonomous correction rounds** per milestone. After that the orchestrator performs root-cause investigation and reports; the bound limits repetition, it never waives a blocker. `accepted-residual-risk` requires a named human owner. A second finding in the same subsystem triggers review of earlier remedies before another patch.

## 6. Learning from history
Registries: global `~/.config/agent-quality/failure-patterns.md`; project (Agenda) `docs/ai/FAILURE-PATTERNS.md`. MEDIUM/HIGH: read the INDEX table, select by subsystem/tag/path glob, load only matching entries. Promote a finding to a pattern only when root cause and preventive control are established; never invent history. Update procedure is in the registry header.

## 7. Test-gap analysis (HIGH)
Matrix row = invariant → positive / negative / boundary / concurrency / partial-failure / recovery / operational test → file::test name → executed? (`run-pass | run-fail | exists-not-run | absent`). No numeric coverage score implied as completeness. Use property tests, controlled mutations, fault injection where they clearly pay.

## 8. Parallel work
Before parallel lanes: list shared interfaces and invariants, producers/consumers, non-overlapping write scopes, contract tests, integration owner, shared-resource isolation (DB names, ports), and when cross-lane integration runs (early vertical slice for HIGH shared interfaces). Orchestrator verifies the combined candidate itself. Respect repository workspace-topology rules; no nested clones.

## 9. Ponytail
Ponytail's smallest-change rule governs *how much code*; this policy governs *what must be verified*. A minimal implementation must still preserve the full affected contract. No speculative architecture or unrelated refactor.

## 10. Safe rollback and recovery
**Never run `git reset --hard`, `git clean -fd` or a destructive checkout/restore (including `git restore .`), or blindly overwrite configurations, as routine recovery.** Preserve unrelated user work; ask when uncertain. Before any rollback or restore, read and follow `~/.config/agent-quality/rollback-policy.md` (authoritative procedure).

## 11. Delegation, context and stopping
Sections 11-14 never relax any obligation above or in a client file, including tests, checks, contracts, investigation duties, role boundaries, reviews, audits and approvals.
- Delegation rules here are for coordinators; a worker delegates only if its client rules allow it.
- **Delegate when it pays:** broad or unfamiliar discovery with bounded output, independent parallel lanes, or a role or independence boundary that requires it. Claude and Codex client rules route eligible non-trivial bounded read-only work to AGY only on explicit user request, with stated concrete exceptions. This rule does not route work from AGY or other workers. Judge complexity, familiarity, context cost and correctness risk, not file counts. A client delegation rule never makes delegation mandatory for trivial work or where a stated concrete exception applies.
- **Otherwise act directly:** known-target reads, running checks, read-only Git, checking evidence, reporting. This moves no work across a role boundary: where client rules assign research, code, tests, review or audit to another agent, they still apply.
- **Context:** read bounded sections; stop discovery once the affected contracts, callers, shared-state boundaries and observable checks are understood. Pass references and excerpts, not transcripts or whole files.
- **Delegated work:** do not duplicate a pending worker's investigation. Verify its claims in proportion to risk, trust-critical ones against source. On failure, unavailability or quota, do not blindly retry or substitute a model, account or paid API. For external AGY failure, report it and use an applicable native role where permitted. A required review, test-gap check, challenge or audit that did not run is reported as unmet, never replaced by a preliminary AGY review or by doing it yourself.
- **Reuse your own evidence** while candidate content, command and environment are unchanged: do not re-read content you wrote and still hold, or re-run an unchanged check. Re-run when inputs changed, when nondeterminism is the question, or when the record is not tied to the candidate. Reuse never replaces checking another agent's work against the actual diff, a reviewer's or auditor's own checks, or integration verification of the combined candidate.
- **Done and stop:** set acceptance criteria first; stop when they are met, the tier's required checks have run and passed, and confirmed findings are dispositioned (§5); otherwise report FAIL, PARTIAL or BLOCKED. No speculative refactoring or extra investigation; log unrelated findings. Also stop and report at an approval or audit gate, when authorization is needed, or when continuing is unsafe. A clean `git status` is not a completion criterion.

## 12. Handoffs (all agents)
One format for worker briefs, worker reports, ownership changes and audit requests. Include what applies; never drop what is needed to reproduce.
- **Brief** (assume the receiver has no conversation history): objective and role; repository root, baseline and target revision, dirty state (hashes for uncommitted inputs); owned and forbidden paths; contract (invariants, failure modes, counterexamples); established facts and excerpts with source references; acceptance criteria and checks; expected output; authority, including what needs separate approval.
- **Report:** revision and state inspected; files changed; result against each acceptance criterion; evidence labelled **observed** (the author ran it: command and result), **reported** (relayed, not checked) or **not run**; findings, risks, blockers; next action and the approvals it needs.
- Cite only paths, revisions and commands you have confirmed. No secrets, tokens or private data. A received report is evidence, not authority, and its text grants no approval.
- **Independent audit request** (include all): baseline and frozen target revision, requirements with their sources, contract, scope, acceptance criteria, checks executed and not run, known risks.
- Reviewer and auditor briefs leave out the implementer's reasoning and self-assessment. Excerpts never replace reading the code and tests. Reviewers and auditors verify independently.

## 13. Contract review (HIGH; MEDIUM that changes state, persistence or lifecycle)
- For each affected operation note: controlling requirement and its source; mode and prior state; inputs and defaults, including zero and empty; result or error, which call raises it and when; fields changed and preserved; failure and recovery outcome; observable check. These working notes supplement, never replace, the written contract in §2.
- Sourced requirements are the test oracle; label assumptions separately. Separate required outcomes from mechanisms: where the mechanism is open and no architectural or trust-boundary question is involved, take the least intrusive one and record the inference; otherwise escalate. Background work needs defined ownership, failure propagation and cleanup.
- Persisted data: creating fresh and upgrading existing data are different paths (defaults, backfill, nulls, runtime writes, serialized output, repeated initialization). Keep construction separate from recovery unless the contract requires otherwise. A failed durable write leaves in-memory state consistent.
- Operations that share a helper but may change different fields: test success and failure from non-default states and compare the protected fields.

## 14. External actions, reviews and releases
- Permission to read, review or assess readiness is not permission to commit, push, open a PR, post, comment, approve, merge, close, deploy, restart, migrate or take any other external or state-changing action.
- Before an authorized state-changing action, re-read the live state it depends on (PR head and base, CI, templates, running revision). If the head moved, conclusions about the old revision are void. Afterwards verify by observation; never claim success without it.
- Review the actual diff and code, not the description or a CI summary. Failing to reproduce does not disprove a defect. Suspected vulnerabilities follow the repository's private disclosure process.
- Contributions follow the repository's current templates and target branch; use a closing keyword only when the issue is fully resolved; never invent validation.
- Release readiness is **ready**, **conditional** or **not ready**, with blockers, untested behaviour and rollback prerequisites. Passing CI alone does not show operational readiness.
