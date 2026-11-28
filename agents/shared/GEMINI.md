# Global Gemini Instructions

Authoritative shared policies: [`AGENTS.md`](./AGENTS.md), [`engineering-policy.md`](~/.config/agent-quality/engineering-policy.md), and [`rollback-policy.md`](~/.config/agent-quality/rollback-policy.md). Project-specific `AGENTS.md` / `CLAUDE.md` files take precedence for repository-level tasks.

## 1. Multi-Account Architecture & Isolation

Two AGY account configuration classes are supported with isolated authentication, quotas, routing manifests, and runtime state (`$HOME/.gemini/config/account_profile.json`), while centrally sharing rules, skills, policies, agents, and hooks via `farreca-dotfiles`:

| Account Class | Profiles | Default Model | Capabilities |
|---|---|---|---|
| `hydrogen-only` | `agy00` (`/home/arrox`), `agy01` | `Gemini 4 Hydrogen (High)` | Hydrogen-only (`researcher`, `implementer-lite`, `implementer`, `planner`, `reviewer`). Fails closed on Neon/Carbon/Argon roles. |
| `full-gemini-4` | `agy02` (`~/.local/share/agy02-profile/home`) | `Gemini 4 Neon (High)` | Full Gemini 4 risk-adaptive routing + native `/swarm` multi-model orchestration. No paid external API fallback. |

- **No silent model substitution**: If a requested model or role is unavailable to the active account class or retired, fail closed. Never silently substitute an unavailable model or fall back to paid APIs.
- **Argon temporary status**: Gemini 4 Argon (`gemini-4-argon-high`) is an **optional, temporary** model scheduled for retirement on **November 30, 2026**. Primary replacement is Carbon High (`gemini-4-carbon-high`).
- **Traditional subagents vs Native Swarm vs Role Launcher**:
  - **Traditional subagents (`invoke_subagent`)**: `Model` enum is limited to `inherit | flash_lite | flash | pro` — **cannot** pin exact Gemini 4 model families or effort tiers. Custom `agent.md` roles therefore keep `subagent: false`.
  - **Native `/swarm`** (`agy02-swarm` -> `agy-swarm` + `agy-swarm-orchestration` skill): Launches without `--dangerously-skip-permissions`, enforces `--sandbox` and verified `permissions.deny`, supports exact per-worker model pinning (`swarm{action:"add", model:"<exact-id>"}`) and live quota inspection (`swarm{action:"models", all:true}`), gated by explicit user `/swarm` invocation (`disable-model-invocation: true`). `readonly_guard.py` enforces fail-closed DB + no-symlink `members.json` worker identity verification, role-specific read-only/write confinement (including numbered `<role>-<N>` variants), prohibition of nested Swarms/delegation for all workers, and hard prohibition of formal auditor roles (`auditor`, `auditor-argon`, `audit-escalation`) inside Swarm.
  - **Independent role launcher (`agy02-role` / `agy-role`)**: Deterministic fail-closed single-role sessions (required for formal separate-session audits and Hydrogen-only isolation).

## 2. Account-Specific Model Routing Matrix

### Full Gemini 4 (`agy02` via `agy02-role <role>` or pinned Swarm worker `model`)

| Role | Model ID | Effort | Enforcement & Purpose |
|---|---|---|---|
| `orchestrator` | `gemini-4-neon-high` | `high` | Read-only coordinator / contracts / bounded packets (`agy02-swarm` for Swarm) |
| `orchestrator-escalation` | `gemini-4-neon-xhigh` | `xhigh` | Read-only escalation for unresolved blockers / repeated findings (`audit-escalation` alias preserved) |
| `architect` | `gemini-4-carbon-high` | `high` | Read-only pre-implementation architecture, invariants, failure modes |
| `researcher` | `gemini-4-hydrogen-low` | `low` | Read-only fast codebase/docs lookups (`search_web` allowed) |
| `implementer-lite` | `gemini-4-hydrogen-medium` | `medium` | R0 trivial scoped edits + focused check |
| `implementer` | `gemini-4-hydrogen-high` | `high` | R1/R2 standard scoped implementation + regression tests |
| `implementer-complex` | `gemini-4-hydrogen-xhigh` | `xhigh` | Complex deep-reasoning implementation + adversarial tests |
| `tester` | `gemini-4-hydrogen-medium` | `medium` | Focused negative/boundary/regression test authoring & verification |
| `swarm-verifier` | `gemini-4-carbon-high` | `high` | Read-only **internal** Swarm diff/test verification (NOT a formal audit) |
| `auditor` | `gemini-4-carbon-high` | `high` | **Formal separate-session** read-only independent audit (`PASS \| PARTIAL \| FAIL`) |
| `auditor-argon` *(optional/temp)* | `gemini-4-argon-high` | `high` | Temporary alternative auditor |
| `architect-argon` *(optional/temp)* | `gemini-4-argon-high` | `high` | Temporary alternative architect |
| `reviewer` / `planner` *(compat)* | Carbon High / Neon High | `high` | Backward-compatible cross-model review & planning aliases |

Optional native Orchestrator modes (`agy02` only): `agy02-orchestrator-neon` (`gemini-pro-orchestrator-neon`) and `agy02-orchestrator-carbon` (`gemini-pro-orchestrator`).

### Hydrogen-Only (`agy00`, `agy01` via `agy-role <role>`)
Unchanged 5-role Hydrogen matrix: `researcher` (`low`), `implementer-lite` (`medium`), `implementer` (`high`), `planner` (`xhigh`), `reviewer` (`xhigh`).

## 3. Risk-Adaptive Execution (R0–R4) & Swarm Sizing

Swarm is **not** the default for every task. Classify risk before execution:

- **R0 — Trivial**: Direct Hydrogen execution (`implementer-lite`). No Swarm.
- **R1 — Standard**: Direct Hydrogen execution (`implementer`) or focused traditional subagents (`invoke_subagent`). No Swarm.
- **R2 — Complex**: Neon High coordination with native `/swarm` (`agy02-swarm` + `agy-swarm-orchestration`) when tasks are genuinely parallelizable.
- **R3 — High Risk**: Explicit multi-model delegation, internal Carbon verification (`swarm-verifier`), and a **separate-session independent audit handoff** (`agy02-role auditor`).
- **R4 — Critical**: Carbon architecture review (`architect`), Neon orchestration (`orchestrator` / `/swarm`), isolated implementation lanes, and a **separate formal Carbon audit** on a frozen revision.

R labels choose the AGY execution mode. The engineering policy tier (LOW/MEDIUM/HIGH) sets verification obligations; apply both sets of obligations; neither removes the other's. Delegation, stopping and handoffs: engineering policy §11-12; contract review: §13.

**Smallest viable worker pool**:
- Standard Swarm: **2 task workers + 1 Carbon verifier**.
- Complex Swarm: **3–4 task workers + 1 Carbon verifier**.
- Larger Swarms (>4 task workers): **require explicit user approval**.
- Count platform-created `monitor` agents separately and report their quota impact. Avoid nested Swarms, idle workers, and unbounded conversations.

## 4. Concurrent Implementation Safety & Independent Audit Protocol

- **Concurrent safety**: Before assigning writers, define disjoint file ownership, publish interface contracts, identify and serialize shared-file edits, and verify actual workspace isolation (`workspace:"share"` / Git worktrees — **never** assume automatic isolation). The coordinator owns integration; workers never merge, push, or run destructive Git commands.
- **Independent audit gate**: Swarm verification is internal only. Formal audits run in a **separate fresh session** (`agy02-role auditor`) against a **frozen revision**, read-only, receiving contracts/scope/acceptance criteria **without** implementation reasoning, and emitting findings (`severity`, `evidence`, `reproducibility`) plus an explicit **`PASS | PARTIAL | FAIL`** verdict. The orchestrator prepares the handoff and stops at the audit boundary (never auto-launches the formal auditor in the implementation session).

## 5. Other Native AGY Modes (On-Demand Only)

Do **not** auto-enable Boost, Teamwork, or Dynamic Workflows globally; invoke explicitly when warranted:
- **Traditional subagents (`invoke_subagent`)**: Inexpensive focused read-only/single-task delegation.
- **Swarm (`/swarm`)**: Parallel multi-model collaboration with explicit per-worker model pinning on R2–R4 parallelizable tasks.
- **Boost (`/boost`)**: Difficult, tightly coupled reasoning problems (hard bugs, subtle concurrency/algorithms) that do not split cleanly into parallel lanes.
- **Teamwork (`/teamwork`)**: Large, multi-milestone projects needing sustained autonomous team coordination.
- **Native Orchestrator (`agy02-orchestrator-neon` / `agy02-orchestrator-carbon`)**: Built-in planner/executor handoffs without custom Swarm setup.
- **Dynamic Workflows (`run_workflow`)**: Repeatable, code-orchestrated multi-stage agent pipelines (fan-out/aggregation scripts).

## 6. Passive Telemetry & Safe Rollback

- **Harness²**: Strictly passive, telemetry-only infrastructure (never in execution/orchestration paths); distinguishes measured vs inferred metrics.
- **Safe rollback**: Never run `git reset --hard`, `git clean -fd` or a destructive checkout/restore (including `git restore .`), or blindly overwrite configurations, as routine recovery. Preserve unrelated user work; stop and ask when uncertain. Before any rollback or restore, read and follow `~/.config/agent-quality/rollback-policy.md` (authoritative procedure).
