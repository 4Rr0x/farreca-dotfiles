---
name: agy-swarm-orchestration
description: Reusable native Swarm orchestration workflow for full Gemini 4 AGY accounts (agy02) enforcing R0-R4 risk-adaptive sizing, exact model pinning, contract-first delegation, disjoint file ownership, workspace isolation, internal Carbon verification, bounded remediation, and separate-session audit handoff. Use manually alongside /swarm on genuinely parallelizable R2-R4 tasks.
disable-model-invocation: true
user-invocable: true
---

# AGY Native Swarm Orchestration Skill (`agy02` / Full Gemini 4)

Use native AGY `/swarm` capabilities — never build a custom orchestration framework.
Swarm is **not** the default for every task; apply the R0–R4 risk-adaptive matrix below before starting a Swarm.

---

## 1. Invocation & Manual `/swarm` Gate

In AGY `1.5.17`, native `swarm` tools require explicit user invocation of `/swarm` (`disable-model-invocation: true` on builtin `native_swarm`). The coordinator cannot unilaterally start a Swarm without `/swarm`.

- **Interactive launch (recommended for R2–R4)**:
  ```bash
  agy02-swarm                        # Coordinator pinned to gemini-4-neon-high (high), --sandbox, no permission bypass
  # Inside the TUI:
  /swarm <goal> — follow agy-swarm-orchestration skill
  ```
- **Escalated coordinator launch (R4 / repeated blockers)**:
  ```bash
  agy02-swarm --escalation           # Coordinator pinned to gemini-4-neon-xhigh (xhigh), --sandbox, no permission bypass
  ```
- **Non-interactive single-run invocation**:
  ```bash
  agy02-swarm -p "/swarm <goal>. Follow agy-swarm-orchestration skill."
  ```
- **Launcher security boundary**: `agy02-swarm` delegates to `agy-swarm` (never `agy02` and never `--dangerously-skip-permissions`), verifies `account_profile.json` (`account_class == "full-gemini-4"` and `swarm_enabled == true`), enforces `--sandbox`, allowlists CLI flags, unsets `AGY_ROLE`, and merges verified `permissions.deny` rules (`invoke_subagent(*)`, `define_subagent(*)`, `manage_subagents(*)`, `run_workflow(*)`).
- **Hydrogen-only accounts (`agy00`, `agy01`)**: `agy-swarm` fails closed on Hydrogen-only accounts; never silently substitute models.

---

## 2. R0–R4 Risk-Adaptive Routing & Worker Pool Sizing

Classify risk before invoking `/swarm`:

| Tier | Scope | Required Mode |
|---|---|---|
| **R0 — Trivial** | Docs, formatting, isolated small fix | Direct Hydrogen execution (`agy02-role implementer-lite`). **No Swarm.** |
| **R1 — Standard** | Single-module feature/fix | Direct Hydrogen execution (`agy02-role implementer`) or focused traditional subagents (`invoke_subagent`). **No Swarm.** |
| **R2 — Complex** | Genuinely parallelizable multi-file/multi-module task | Neon High coordinator + native `/swarm` + Hydrogen workers + Carbon High verifier. |
| **R3 — High Risk** | Auth, persistence, isolation, state transitions, security | Explicit multi-model delegation + internal Carbon High `swarm-verifier` + **separate-session formal audit handoff** (`agy02-role auditor`). |
| **R4 — Critical** | Cross-subsystem architecture, recovery, migrations | Pre-implementation Carbon High `architect` review → Neon High `/swarm` with isolated workspaces → internal Carbon High verification → **separate-session formal Carbon High audit** on frozen revision. |

### Smallest Viable Worker Pool
- **Standard Swarm**: **2 task workers + 1 verifier** (3 workers).
- **Complex Swarm**: **3–4 task workers + 1 verifier** (4–5 workers).
- **Larger Swarms (>4 task workers)**: **Require explicit user approval** before spawning.
- **Platform support agents**: Count any platform-created `monitor` (and `narrator`, if explicitly requested) **separately** from task workers and report their quota impact. Note: if `monitor` is added with `model` omitted, it consumes coordinator (`gemini-4-neon-high`) quota on `*/3 * * * *` stall checks; keep `swarm_pane` instead of adding `narrator`.
- **Prohibitions (hook-enforced fail-closed)**: **No nested Swarms and no unauthorized delegation** — ALL Swarm workers (both write-enabled and read-only) are hard-blocked by `readonly_guard.py` from calling `swarm`, `invoke_subagent`, `define_subagent`, `manage_subagents`, and `run_workflow`. No idle speculative workers and no unbounded worker conversations.

---

## 3. Verified Model Pinning & Actual-vs-Requested Verification

Never assume traditional custom subagents (`invoke_subagent`, limited to `inherit|flash_lite|flash|pro`) can pin exact Gemini 4 models. Use native `swarm{action:"add", model:"<exact-id>", ...}` with live-verified `agy02` model IDs:

| Swarm Worker Role (`name` or `<role>-<N>`) | Enforced Permission Class (`readonly_guard.py`) | Exact `model` Parameter | Effort | Workspace |
|---|---|---|---|---|
| Coordinator *(you)* | Coordinator (`swarm` spawn-gated; no `invoke_subagent`) | `gemini-4-neon-high` (`gemini-4-neon-xhigh` on escalation) | High / XHigh | Working copy (integration owner) |
| `architect` / `architect-<N>` | **Read-only confined** (Landlock/seccomp, no writes/delegation) | `gemini-4-carbon-high` | High | `inherit` (read-only) |
| `architect-argon` / `architect-argon-<N>` *(optional, temp — retires 2026-11-30)* | **Read-only confined** (fail closed if Argon unavailable) | `gemini-4-argon-high` | High | `inherit` (read-only) |
| `researcher` / `researcher-<N>` | **Read-only confined** (`search_web` allowed, no writes/delegation) | `gemini-4-hydrogen-low` | Low | `inherit` (read-only) |
| `planner` / `planner-<N>` | **Read-only confined** (no writes/delegation) | `gemini-4-neon-high` | High | `inherit` (read-only) |
| `implementer-lite` / `implementer-lite-<N>` | **Write-enabled** (no `swarm`/delegation) | `gemini-4-hydrogen-medium` | Medium | `share` (or disjoint serialized `inherit`) |
| `implementer` / `implementer-<N>` | **Write-enabled** (no `swarm`/delegation) | `gemini-4-hydrogen-high` | High | `share` (isolated Git working copy) |
| `implementer-complex` / `implementer-complex-<N>` | **Write-enabled** (no `swarm`/delegation) | `gemini-4-hydrogen-xhigh` | XHigh | `share` (isolated Git working copy) |
| `tester` / `tester-<N>` | **Write-enabled** (no `swarm`/delegation) | `gemini-4-hydrogen-medium` | Medium | `share` (test files only) or `inherit` |
| `swarm-verifier` / `swarm-verifier-<N>` (or `reviewer` / `reviewer-<N>`) | **Read-only confined** (internal verification only; no writes/delegation) | `gemini-4-carbon-high` | High | `inherit` (read-only) |
| `monitor` / `monitor-<N>` *(platform stall monitor)* | **Board/timer-only** (no writes, no `run_command`, no delegation) | Coordinator model (report quota separately) | — | `inherit` |

### Enforced Identity & Role Authorization Contract
1. **Verified identity separate from permissions**: `readonly_guard.py` verifies every Swarm worker against `conversation_summaries.db` (active, non-killed, valid root parent, `nesting_depth == 1`) AND a safe no-symlink read of `<appData>/brain/<coord_id>/.system_generated/swarm/members.json` (verified active coordinator, unique active `role == "worker"` matching `conversation_id` and `agent_name`). Missing, malformed, terminated, symlinked, or contradictory metadata fails closed.
2. **Explicit supported role names required**: Only the canonical roles above (and numbered `<role>-1`..`<role>-999` variants) are permitted. Arbitrary or ambiguous worker names (e.g., `worker-a`, `helper`, `verifier`, `implementer-0`, `""`) fail closed both at `swarm{action:"add"}` and on worker tool calls.
3. **Formal auditors prohibited in Swarm**: `auditor`, `auditor-argon`, and `audit-escalation` (and numbered variants) are **hard-blocked** inside Swarm (at spawn time and on execution). They may only execute as separate fresh root sessions via `agy02-role auditor` / `agy02-role auditor-argon` / `agy02-role audit-escalation`.
4. **Platform trust limitation**: Native AGY `1.5.18` does not attach an independent platform capability token to Swarm workers beyond `conversation_summaries.db` and `members.json`; therefore, the coordinator is trusted for assigning each worker's role name at `swarm{action:"add"}`, after which read-only workers cannot self-escalate.

### Mandatory Startup Verification
1. Call `swarm{action:"models", all:true}` to inspect live model availability and `quota_remaining` before spawning workers.
2. Spawn every worker with explicit `name`, `model`, `workspace`, and complete contract `brief`.
3. Immediately after adding workers, call `swarm{action:"status"}` and **verify actual model identifiers in the roster against requested models**.
4. **Never silently substitute models.** If a model is unavailable or exhausts quota, stop and report the exact model, reason, and proposed replacement (`swarm{action:"model"}`) before substituting.

---

## 4. Contract-First Delegation & Concurrent Implementation Safety

Before assigning any write-enabled worker:
1. **Define disjoint file ownership**: list exact owned file globs and forbidden paths in every worker's brief.
2. **Establish interface contracts**: publish shared signatures, schemas, invariants, and acceptance criteria on the board before parallel edits start.
3. **Identify shared-file conflicts**: serialize edits to any shared file (manifests, registries, lockfiles, shared headers) under one owner or after parallel lanes land.
4. **Verify workspace isolation — never assume it is automatic**:
   - Native Swarm defaults to `workspace:"inherit"` (shared working copy!).
   - For concurrent writers in a Git repo, pass `workspace:"share"` (shared `.git` / worktree-style working copy) or `workspace:"branch"` (isolated clone) and verify paths via `swarm{action:"status"}`.
   - Readers and verifiers keep `workspace:"inherit"`.
   - Outside a Git repo or where `share`/`branch` is unavailable, serialize write tasks strictly.
5. **Coordinator owns integration**:
   - Workers must NEVER merge into main, push to remotes, or run destructive Git commands (`git reset --hard`, `git clean -fd`, destructive checkout/restore).
   - Because `swarm{action:"kill"}` **deletes** a `share`/`branch` workspace permanently, land/merge/cherry-pick the worker's verified work BEFORE calling `kill`.

---

## 5. Worker Brief Template & Structured Handoffs

Every `swarm{action:"add"}` brief is public and is the worker's complete starting context. Core brief and report fields, including observed / reported / not-run evidence labels, follow engineering policy §12. Include these Swarm specifics:
- **Role & pinned model**: explicit role name, requested model ID, and read-only vs write scope.
- **Owned files & forbidden paths**: exact disjoint paths.
- **Contract & dependencies**: invariants, interface signatures, upstream board `#seq` references.
- **Acceptance criteria**: exact commands/checks required for completion.
- **Handoff format**: instruct workers to post `@<next-peer-or-coordinator> [done]` containing:
  1. `Files modified` (or `Read-only — 0 files modified`)
  2. `Contract compliance`
  3. `Commands executed & observed outputs`
  4. `Risks / open questions`
- Use `#seq` references when routing between workers (never copy-paste full reports).

---

## 6. Internal Verification, Bounded Remediation & Audit Boundary

1. **Internal Swarm verification**: Route completed implementation posts (`#seq`) to the `gemini-4-carbon-high` verifier (`workspace:"inherit"`, read-only). Verifier reports `{severity, file:line, evidence, affected_contract, reproduction}` and verdict `PASS | PARTIAL | FAIL`; authors fix, verifiers never edit code.
2. **Bounded remediation**: Cap remediation at **max 2 autonomous cycles** per milestone. After 2 cycles with unresolved or repeated findings, halt autonomous patching, escalate to `agy02-role orchestrator-escalation` (Neon XHigh) or report root-cause analysis to the user.
3. **Controlled shutdown**:
   - Land/verify all work from any `share`/`branch` workspaces first.
   - Post `[done] <summary>` (no `@` mention) so any `monitor` stops its cron cleanly.
   - Kill finished task workers only after their work is landed and verified; report final roster (task workers vs monitor), requested vs actual models, any quota/substitution events, and verification evidence.
4. **Formal Independent Audit Boundary (R3 / R4)**:
   - Internal Swarm verification **never** satisfies a formal independent audit gate.
   - Stop at the audit boundary and output a clean handoff packet for a **separate fresh session** with every field of engineering policy §12 (independent audit request):
     - Baseline and exact frozen revision SHA & `git status`
     - Requirements with their sources, behavioral/safety contract, scope, and acceptance criteria (**without** implementation reasoning)
     - Executed verification commands and outputs, checks not run, and known risks
     - Explicit launch command for the user: `agy02-role auditor` (Carbon High) or optional temporary `agy02-role auditor-argon` (Argon High, retiring 2026-11-30).
   - Do **not** auto-launch the formal independent auditor inside the implementation/Swarm session.
