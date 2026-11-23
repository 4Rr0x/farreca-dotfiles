---
name: solution_to_skill
description: Evaluates whether a successfully verified engineering solution or critical bug remediation warrants distillation into a reusable, cross-project or project-scoped skill. Trigger only on explicit user request or when a complex, recurring systems problem has been definitively resolved.
disable-model-invocation: true
user-invocable: true
scope: GLOBAL_MANUAL
version: 1.0.0
---

# Solution-to-Skill: Continuous Engineering Learning Workflow

This skill defines the authoritative, human-in-the-loop procedure for evaluating, distilling, and formalizing verified engineering solutions into reusable skills in the central library.

---

## 1. Trigger & Activation Policy

### When to Trigger
- **Explicit User Request:** The user invokes `/learn`, asks "can we make a skill for this?", or requests extraction from a completed task.
- **Complex Multi-Cycle Remediation:** A difficult, multi-turn bug fix or architectural failure uncovered subtle, transferable invariants that future agents would otherwise fail to respect.
- **Novel Integration Standard:** A repeatable verification, defensive boundary, or concurrency protocol was established and proven through automated tests.

### When NOT to Trigger
- Routine coding tasks, syntax fixes, typo corrections, or simple unit test additions.
- Unverified hypotheses or speculative code patterns that lack test evidence.
- Highly project-specific business logic or one-off configuration adjustments.
- Ordinary development conversations (never interrupt normal flows without explicit warrant).

---

## 2. The 10-Question Decision Filter

Every proposed candidate must be evaluated against the 10 core criteria:

1. **Technically Verified?** Is the solution proven by passing tests, automated benchmarks, or static inspection?
2. **Likely to Recur?** Will other developers or agents encounter this failure mode again?
3. **Generalizable?** Can the underlying invariant apply across multiple files, modules, or projects?
4. **Sufficiently Distinct?** Is the procedure substantially different from existing skills in the library?
5. **Existing Skill Target?** Would an existing skill be better updated rather than creating a new one?
6. **Project Scope Bound?** Is this principle strictly tied to a single codebase (`PROJECT_AUTO`/`PROJECT_MANUAL`)?
7. **Reusable Fixtures Available?** Are there minimal worked examples, test commands, or verification scripts?
8. **Zero Secret Leakage?** Can all credentials, tokens, internal URLs, and PII be completely scrubbed?
9. **Low Token Overhead?** Does the skill provide high leverage without bloating agent prompt context?
10. **Maintenance Justified?** Is the long-term value worth ongoing maintenance and review?

---

## 3. Decision Outcomes & Classification

The evaluation yields exactly one of four outcomes:

```mermaid
flowchart TD
    Candidate["Verified Solution / Task Evidence"] --> Eval["Evaluate 10 Filter Questions"]
    
    Eval --> Q4{"Matches existing skill domain?"}
    Q4 -- Yes --> Update["UPDATE_EXISTING_SKILL\n(Incorporate new invariant / test fixture)"]
    Q4 -- No --> Q6{"Generalizable beyond single project?"}
    
    Q6 -- No, project-only --> ProjDoc{"Warrants standalone project skill?"}
    ProjDoc -- Yes --> CreateProj["CREATE_SKILL\n(Scope: PROJECT_AUTO / PROJECT_MANUAL)"]
    ProjDoc -- No --> LocalDoc["PROJECT_DOCUMENTATION_ONLY\n(Record in README or project docs)"]
    
    Q6 -- Yes, cross-project --> Worth{"Passes value & verification thresholds?"}
    Worth -- Yes --> CreateGlobal["CREATE_SKILL\n(Scope: GLOBAL_AUTO / GLOBAL_MANUAL)"]
    Worth -- No / Trivial --> NoAction["NO_ACTION\n(Discard candidate)"]
```

1. **`CREATE_SKILL`**: Only when the solution is novel, verified, and either broadly applicable (`GLOBAL_AUTO`/`GLOBAL_MANUAL`) or represents an essential project domain (`PROJECT_AUTO`/`PROJECT_MANUAL`).
2. **`UPDATE_EXISTING_SKILL`**: Default preferred outcome when an existing skill touches the same problem domain (e.g. adding a new boundary case to `api_contracts` or a new transaction rule to `concurrency_invariants`).
3. **`PROJECT_DOCUMENTATION_ONLY`**: For solutions that are valuable to maintainers of a single repository but do not warrant a full agent skill. Document in `README.md`, `AGENTS.md`, or architecture notes.
4. **`NO_ACTION`**: The solution is routine, trivial, or lacks sufficient verification evidence.

---

## 4. Reusable Skill Quality Standard

When drafting a new skill or updating an existing skill:

### Knowledge Classification
- **Verified Procedure:** Backed by deterministic tests, compiler flags, or verified code inspection.
- **Hypothesis:** Clearly labeled if theoretical; must never be presented as an authoritative rule.
- **Project-Specific Fact:** Scoped explicitly to its target environment; never generalized without checking preconditions.

### Required Skill Structure
A valid skill directory must follow the canonical layout:
```text
skills/<skill_id>/
├── SKILL.md          # Frontmatter, triggers, invariants, procedure, verification
├── scripts/          # Optional: executable validation helpers
└── examples/         # Optional: minimal reproducible test fixtures
```

Frontmatter must specify:
```yaml
---
name: <kebab-case-id>
description: <1-2 lines with concrete trigger cues and boundary conditions>
disable-model-invocation: true  # If manual-only / high-impact
user-invocable: true
scope: <GLOBAL_AUTO | GLOBAL_MANUAL | PROJECT_AUTO | PROJECT_MANUAL>
version: <semantic-version>
---
```

---

## 5. Human Approval & Safety Contract

- **Agents May Propose, Never Auto-Commit:** An agent must present a concise proposal to the user with the proposed decision, diff or draft, and target scope.
- **No Background Harvesting:** Never scrape historical chat logs, bash history, or private repos to auto-generate skills.
- **Zero Secrets Invariant:** All extracted examples must use generic placeholders (`user_id`, `127.0.0.1`, mock tokens).

---

## 6. Verification Helpers

Automated evaluation and validation scripts:
- Candidate Evaluator: `python3 scripts/evaluate_candidate.py --evidence <file>`
- Skill Validator: `python3 scripts/validate_skill.py --skill-dir <dir>`
