<!-- policy-version: 1.0.0 | 2026-11-16 | shared by Claude Code and Codex | keep < 120 lines -->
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
**MEDIUM** – add: (a) affected-contract note (entry points, callers/consumers, invariants); (b) select relevant failure patterns (§6); (c) negative + boundary tests; (d) independent read-only review when the change is material (one reviewer, Sonnet-class); (e) test-gap check by someone other than the test author; (f) focused integration run.
**HIGH** – add: (a) written behavioural + safety contract incl. state transitions and failure modes before delegation; (b) independent pre-implementation challenge when the contract is non-obvious (Advisor / Sol, not Opus/Astra); (c) adversarial post-implementation review; (d) independent test-gap analysis with a risk→test matrix (§7); (e) real boundary tests where mocks cannot show the failure (DB, clock/DST, concurrency, crash/restart); (f) cross-component integration verification on the combined candidate; (g) findings disposition (§5); (h) final independent audit **only if separately approved** by the user.

## 3. Roles
- Orchestrator (Claude orchestrator / Codex Sol): classifies, builds the contract, delegates with non-overlapping write scopes, verifies evidence on the actual candidate revision, tracks rounds. Does not write product code. Never self-approves.
- Implementer (Claude `implementer` / Codex Luna, Terra): implements; traces entry points and consumers; looks for adjacent failures and shared invariants; writes regression tests that fail on the original defect (or a controlled mutation); reports unexecuted checks honestly; never approves own work.
- Reviewer: read-only, different agent from author, cheapest adequate model. Goal is counterexamples, not confirmation. Must read code and tests, not the implementer's report. Finding = {evidence, affected contract, plausible failure scenario}.
- Opus agents / Astra: independent expensive audit; **explicit per-audit user approval**; state why a cheaper model is insufficient. Prepare handoff, do not invoke.
- Cheapest model that suffices: Haiku lookups; Sonnet-class implement/review; Fable Advisor for hard contract/architecture/concurrency/security/recovery questions.
Do not run several general reviewers over the same unchanged candidate.

## 4. Evidence and completion
Completion claims cite commands actually executed on the candidate (SHA + dirty state), with results; skipped ≠ passed. Evidence is invalidated when its inputs change. Distinct states, never interchangeable:
`IMPLEMENTED → LANE_VERIFIED → INTEGRATION_VERIFIED → AUDIT_REVIEWED → MERGE_ELIGIBLE → PRODUCTION_AUTHORIZED`.
Verdicts: **PASS** (all required checks executed and passed), **PARTIAL** (something required not executed/unverified), **BLOCKED** (cannot proceed safely). Engineering PASS ≠ merge ≠ production approval. Agenda records this via its pre-audit evidence manifest (docs/ai/REVIEW-CONTRACT.md).

## 5. Findings and bounded remediation
Classify every confirmed finding: `introduced-regression | predictable-in-scope-omission | pre-existing | new-requirement | environment-limitation | documentation-drift | accepted-residual-risk`.
Related correctness work (same invariant / same workflow / defect in code the change touches or relies on) is in scope. Unrelated improvements are logged, not done.
Remediation loop: classify → name the violated invariant → check neighbouring code → fix root cause → add/strengthen regression evidence → rerun affected tests → focused (differential) re-review; full re-review only if architecture, a trust boundary or a critical invariant changed.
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
Principle: **never use destructive Git commands (`git reset --hard`, `git clean -fd`) or blindly overwrite configurations as routine recovery.** Follow `~/.config/agent-quality/rollback-policy.md`: inspect `git status` and commits first; never assume `HEAD~1`; prefer `git revert <exact-sha>`; for file recovery restore only targeted files after checking current vs expected SHA-256 hashes; preserve unrelated user work; ask when uncertain.

