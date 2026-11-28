---
name: concurrency_invariants
description: Systems engineering skill for verifying synchronization, atomicity boundaries, clock sampling, and concurrent state invariants in appointment scheduling, reminder state transitions, DB transactions, worker concurrency, and lease management. Trigger only when modifying concurrent state, scheduling transactions, or lifecycle transitions.
---

# Concurrency & State Invariants (S1)

This project-scoped skill provides systems engineering guidance for concurrent operations, database transactions, worker queues, and distributed state management in **Agenda**.

Apply these principles selectively to:
- Appointment scheduling & slot reservation.
- Reminder state transitions & dispatch workers.
- Database transactions & optimistic concurrency.
- Worker concurrency & background polling.
- Lease acquisition, renewal, and retry handling.
- Cancellation and graceful shutdown sequences.

---

## 1. Core Synchronization & Database Transaction Invariants

### 1.1 Atomicity Boundaries & Linearization Points
- **Explicit Transaction Boundaries:** Any operation involving multi-table consistency (e.g. appointment creation + slot reservation + reminder queueing) must execute inside a dedicated, serializable or row-locked transaction (`BEGIN ... COMMIT`).
- **Linearization Points:** Identify the exact instant a state transition becomes durable and visible to concurrent requests. State must never be visible partially or out of order.

### 1.2 Clock Sampling Inside Synchronization / Transaction Boundaries
- **Time-of-Check to Time-of-Use (TOCTOU) Defenses:** When state expiration, validity, or scheduling depends on the current clock (`Date.now()`, `CURRENT_TIMESTAMP`), the clock **MUST be sampled inside the synchronization or transaction boundary**.
- *Anti-Pattern:* Reading `const now = new Date()` outside a transaction and using it seconds later inside a conditional update creates a race window where competing requests or clock drift invalidate the condition.

### 1.3 Optimistic Concurrency Control (OCC)
- For high-frequency read/update entities (appointments, worker jobs), enforce optimistic concurrency via version numbers or updated timestamps:
  ```sql
  UPDATE appointments
  SET status = 'CONFIRMED', version = version + 1, updated_at = NOW()
  WHERE id = ? AND version = ?;
  ```
- Reject updates where affected rows = 0 with a dedicated concurrency conflict exception (`ConcurrencyConflictError`), prompting an immediate, bounded retry or user notification.

---

## 2. Worker Lifecycle Transitions & Capacity Bounds

### 2.1 Complete State Machine Transitions
- Enforce valid state transitions strictly (e.g., `PENDING -> PROCESSING -> COMPLETED | FAILED -> RETRY_SCHEDULED | DEAD_LETTER`).
- Reject invalid or out-of-order state transitions explicitly.
- Ensure that canceled, failed, or timed-out worker jobs clean up held leases and release resources in a `finally` block.

### 2.2 Defensive Isolation & Input Aliasing
- When handling mutable request objects or database records across asynchronous boundaries, create defensive copies or immutable snapshots before passing them to background workers.
- Avoid passing mutable shared references that concurrent worker loops can alter mid-execution.

### 2.3 Recovery, Restart & Shutdown
- A helper shared by live transitions and recovery must have its synchronization preconditions met at every caller, including construction and restart (for example, a condition notification needs the condition's lock held).
- Compare live and replayed histories, not only counts: delivery order, retry counts, active ownership and terminal membership. Allow only differences the chosen restart policy requires; state any unspecified retry placement or unfinished-lease policy explicitly.
- Superseded scheduling entries stay invalid when an item becomes available again. Recovery work that affects delivery needs a stable order.
- Treat admission control, in-flight execution and thread termination separately. Define how drain timeouts relate to joining running workers, and what happens to requests that arrive during shutdown.

---

## 3. Targeted Concurrency Testing Discipline
When modifying scheduling or worker logic:
1. **Contention Testing:** Author automated tests simulating concurrent booking of the exact same slot or simultaneous lease claims on the same worker job.
2. **Cancellation Testing:** Verify that aborted operations cleanly rollback database mutations and do not leave orphaned reservations.
3. **Restart Testing:** Restart with several unfinished leases and equal-priority items, and compare behaviour before and after.
4. **Determinism:** Prefer controlled clocks, events and barriers to sleeps. Repeated runs are evidence for nondeterminism, not duplicate testing.
