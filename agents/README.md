# Portable Coding-Agent Configuration Architecture

This directory contains portable, nonsecret configuration artifacts, agent definitions, quality policies, lifecycle hooks, and project skills for reproducible deployment of **Claude Code**, **Codex**, and **AGY** environments across Linux and WSL systems.

---

## 1. Directory Structure

```
agents/
├── README.md                      # Architecture, deployment guide, and security model
├── install_agents.sh              # Safe deployment installer (dry-run default)
├── policies/                      # Authoritative cross-agent engineering & recovery policies
│   ├── rollback-policy.md         # Permanent Safe Rollback Policy (10 core invariants)
│   └── engineering-policy.md      # Risk-adaptive quality & testing standards
├── shared/                        # Shared hierarchical instruction files
│   ├── AGENTS.md                  # Global root instructions (graphify + safe rollback)
│   └── GEMINI.md                  # Working agreement for AGY (native /swarm, /model, built-in subagents)
├── claude/                        # Claude Code portable configuration
│   ├── CLAUDE.md                  # Working agreement (native-first: direct work, discretionary subagents)
│   ├── agents/                    # Custom agent definitions (the rest are native subagents)
│   │   ├── researcher.md          # Haiku read-only lookup
│   │   └── reviewer.md            # Sonnet independent read-only review, when the risk warrants it
│   ├── skills/
│   │   └── agy-delegation/SKILL.md # On-demand AGY delegation procedure (explicit owner request only)
│   ├── hooks/
│   │   └── telemetry_hook.py      # Passive telemetry (the only registered hook)
│   ├── scripts/
│   │   └── statusline.sh          # Status line displaying CWD, git branch, and status
│   └── templates/
│       └── settings.json.template # Nonsecret template for ~/.claude/settings.json
├── codex/                         # Codex portable configuration
│   ├── AGENTS.md                  # Working agreement (native-first; Astra and AGY on explicit request only)
│   ├── agents/
│   │   ├── luna_implementer.toml  # Luna scoped implementer (installed, not required)
│   │   └── astra_auditor.toml     # Astra read-only auditor (explicit user request only)
│   ├── skills/
│   │   └── agy-delegation/SKILL.md # On-demand AGY delegation procedure (explicit owner request only)
│   ├── profiles/                  # `codex --profile X` layers, deployed to ~/.codex/ (0600)
│   │   ├── cao_developer.config.toml
│   │   └── cao_supervisor.config.toml
│   ├── rules/
│   │   └── default.rules.template # 11 allow, 26 prompt, 1 forbidden (launchers and destructive git ask the owner)
│   └── templates/
│       ├── config.toml.template   # Nonsecret template for ~/.codex/config.toml
│       └── hooks.json.template    # Hook registrations for Codex (graphify check only)
├── agy/                           # AGY portable configuration (two accounts; role layer kept, unreferenced)
│   ├── agents/<role>/agent.md     # 13 role definitions for the unreferenced role layer; Argon roles retired
│   ├── bin/
│   │   ├── agy-role               # Deterministic fail-closed role launcher
│   │   ├── agy-swarm              # Swarm launcher
│   │   └── agy-profile-link       # Links a second-account profile to the shared configuration
│   ├── delegate/                  # `agy-delegate`: contained delegation from Claude Code or Codex
│   │   ├── agy-delegate           # Wrapper; pins the AGY binary and its agent files by hash
│   │   ├── live-network.py
│   │   ├── agents/                # Pinned research and implement agent definitions
│   │   └── REVALIDATE.md          # What to do after an AGY update
│   ├── hooks/
│   │   ├── hooks.json             # AGY PreToolUse hook registrations
│   │   ├── readonly_guard.py      # Landlock/seccomp read-only enforcement guard
│   │   └── telemetry_hook.py      # Passive telemetry
│   └── templates/
│       └── mcp_config.json.template # Serena MCP entry: reference for opting in, never deployed as mcp_config.json
├── skills/                        # Canonical cross-agent reusable skills
│   ├── registry.json              # Declarative skill scope & eligibility registry
│   ├── cpp98_42_school/SKILL.md   # Strict ISO C++98 and 42 School subject constraints
│   ├── concurrency_invariants/SKILL.md # Concurrency, transactions, and state invariants
│   ├── api_contracts/SKILL.md     # Defensive API validation and boundary contracts
│   └── solution_to_skill/SKILL.md # Continuous learning evaluation & validation skill
├── tools/                         # Safe installation & recovery tooling
│   ├── safe_installer.py          # Ownership-aware, lock-guarded deployment engine
│   └── guarded_rollback.py        # Standalone hash-guarded rollback recovery engine
└── tests/                         # Automated test suites
    ├── test_install_agents.sh     # 25-scenario global installer regression suite
    ├── test_agy_installer_b3.py   # B3 AGY-scoped reproducibility & ownership suite
    ├── test_agy_launcher_b2.py    # B2 launcher & delegation regression suite
    ├── test_agy_readonly.py       # B1 read-only enforcement regression suite
    ├── test_agy_role.sh           # Role launcher & guard integration checks
    ├── test_agy_rollback.py       # Scoped rollback fixture tests
    ├── test_agy_delegate_*.py     # Delegate wrapper suites (fixtures/agy-delegate/), no real AGY
    └── ...                        # Also Agent Sync, swarm, multimodel, settings and telemetry suites
```

---

## 2. Security & Secret Containment Invariants

All files in this directory are **strictly nonsecret**. Version control never stores:
- OAuth tokens (`~/.claude/.credentials.json`, `~/.codex/auth.json`).
- API keys, session tokens, or private credentials.
- Runtime session databases (`state_5.sqlite`, `logs_2.sqlite`, `goals_1.sqlite`, `memories_1.sqlite`).
- Conversation histories (`history.jsonl`, `session_index.jsonl`, `transcripts`).
- Project-local credentials (`.env`, `.env.production`).

Configuration files that combine settings with machine-specific paths are authored as **templates** (`*.template`). The installer renders these templates during deployment by replacing `{{HOME}}` with the target user's home directory.

---

## 3. Deployment & Preview

### 3.0 Agent Sync staging preview (M1.R2)

`farreca-dotfiles` is the only configuration authority. The Agent Hub produced here is a derived,
staging-only preview. `agents/tools/agent_sync_reconcile.py` has no deploy, repair, install,
subprocess or network path, and writes only inside an authorized stage directory. This section
supersedes the M1 validation claims and the M1 text of this section: M1 was rejected by an
independent audit, and its test and safety statements must not be relied on.

**Provenance.** Agent Sync `1.14.0`, portable ZIP SHA-256
`140cacdfb814d296dfd5b04fa99d5714a6616953e7a9a94289964fb666a38a2c`, MIT. The vendored closure in
`agents/vendor/agent-sync/` is `capability_resolver.py`, `hub_manifest.py`, `host_policy.py`,
`plugin_adapters.py`, `LICENSE` and `VERSION`, byte-identical to the per-file hashes in
`PROVENANCE.json`. They are library-only: `capability_resolver.py` keeps its own command line with a
real subprocess runner, which is outside this tool's containment and must not be run.

#### Commands

Run only against an isolated synthetic home. The stage must be an absolute, symlink-free, owner-only
(exactly `0700`) directory carrying an operator-created marker. The tool never creates the marker.

```bash
fixture_home="$(mktemp -d)"
stage_parent="$(mktemp -d)"
printf 'agent-sync-stage-v1\n%s\n' "$stage_parent" > "$stage_parent/.agent-sync-stage"
chmod 600 "$stage_parent/.agent-sync-stage"

python3 agents/tools/agent_sync_reconcile.py \
  --observed-home "$fixture_home" --stage-parent "$stage_parent"
# optional: --projection agents/agent-sync/projection.json  (relative path only)
#           --deploy-home <absolute root the installed files were rendered for>
#           --host-policy <absolute path to a reviewed host policy>

python3 agents/tools/agent_sync_reconcile.py \
  --verify-digest <candidate_digest from the run above> --stage-parent "$stage_parent"
```

Python 3.12 or 3.13, standard library only. Flags cannot be abbreviated and there is no `--help`.

| Exit | Meaning |
|---|---|
| 0 | Reconcile: candidate verified as published, no actionable finding. Verify: tree matches the digest. |
| 2 | Candidate verified as published, with at least one actionable finding. Never used for an error. |
| 1 | Execution failure. No accepted candidate. |
| 64 | Invalid invocation. Nothing read from the observed home, nothing written. |

On 0 or 2 stdout is one JSON line: `actionable_findings`, `candidate_digest`, `status`
(`converged` or `findings`); for verify, `candidate_digest` and `status` (`verified`). On 1 or 64
stdout is empty and stderr is `agent-sync-reconcile: error: <code>`. Codes: `invalid-invocation`,
`home-unsafe`, `stage-unsafe`, `stage-marker-invalid`, `stage-changed`, `lock-unsafe`,
`projection-invalid`, `canonical-invalid`, `host-policy-invalid`, `resolver-unavailable`,
`resolver-mismatch`, `inputs-changed`, `verification-failed`, `candidate-replaced`,
`destination-conflict`, `publication-failed`, `output-failed`, `interrupted`, `filesystem-error`,
`internal-error`, `final-name-untrusted`. `final-name-untrusted` means quarantine failed: do not
use whatever is at the final name.

#### Authorized inputs and outputs

* **Canonical:** the projection (pinned in code by the SHA-256 of its canonical JSON, so any row or
  key change is fatal), the sources it lists (including the Codex and AGY Serena templates),
  `skills/registry.json`, and for the AGY checks `agy/bin/agy-profile-link`, `tools/safe_installer.py`
  and the AGY and shared files its table deploys under `.gemini/config/` and `.config/agent-quality/`.
  The two Python sources are read as literals, never imported or run; if extraction fails the run is
  `canonical-invalid`. All are hashed in `inputs.json` and revalidated. A host policy is read only
  when `--host-policy` names it; it never hides an observation.
* **Observed (read-only, links never followed, no credential, token or session file):** the
  projection's profile and target paths, the dotfiles manifest and the AGY paths below. The home must be a real, owned directory with no dot component, no Git checkout at or
  above it, not equal to or containing `HOME`, the login home or this checkout, and not inside this
  checkout. That it is synthetic remains the operator's obligation.
* **Stage:** besides the mode and marker, no path component may start with `.`; neither it nor an
  ancestor may contain `.git` or `agents/tools/safe_installer.py`; it must be disjoint (by path and
  by device/inode) from the observed home, this checkout and every directory named by `CODEX_HOME`,
  `CLAUDE_CONFIG_DIR`, `GEMINI_CLI_HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`; and it
  may not be or contain an active home. A relocated profile with no dot component, listed variable or
  checkout marker is protected only by the deliberate stage marker.
* **Output:** `agent-sync-candidate/` containing `hub/manifest.yaml`,
  `hub/rules/engineering-standards.md`, `hub/mcp/shared-servers.json`,
  `hub/policies/tool-scopes.json`, `hub/skills/solution_to_skill/SKILL.md`, `inputs.json` and
  `report.json`; files `0600`, directories `0700`. The report uses only fixed identifiers and states
  (plus hashes of canonical sources): no observed names, values, paths, content hashes or parser
  messages. M1 requires correct reconciliation, not any particular resolver. The bundled resolver is
  kept only as a cross-check of canonical intent; it receives no observed profile data. The bundled
  upstream CLI entry point is outside the supported surface.

#### The three AGY profiles

AGY00 and AGY01 are both mandatory. No profile is optional and no host policy relaxes its
static checks. One validator runs over this table (classes: `shared/GEMINI.md` section 1):

| Profile | Home under the observed home | Class | Entry wrappers in `.local/bin/` |
|---|---|---|---|
| `agy00` | `.` | `hydrogen-only` | none |
| `agy01` | `.local/share/agy01-profile/home` | `full-gemini-4` | `agy01`, `agy01-role`, `agy01-swarm` |

`static` is `PASS` or `FAIL` with stable failure codes; each code is also a finding. It checks:

* the profile directory (AGY00: `.gemini/config`) is a real directory owned by the caller. For any
  observed directory only identity, type, mode and owner are compared, so a running CLI creating
  unrelated files inside it does not cause `inputs-changed`; replacing it or changing mode or owner
  does, as does a change to any file or link that is read;
* `mcp_config.json` and `settings.json` (isolated profiles also `account_profile.json` and
  `skills.json`) are readable, valid, regular files with one link;
* isolated profiles link `.gemini/config/{agents,hooks,hooks.json,bin}` and
  `.config/agent-quality/{engineering-policy.md,rollback-policy.md,tools}` to exactly
  `<deploy home>/...`, plus `failure-patterns.md` and `skills_registry.json` when AGY00 has them;
* AGY00's deployed launchers, hooks, agent definitions, policies and tools equal canonical bytes
  (rendered for the deploy home), are not group or world writable, and keep `u+x` where executable.
  A failure here fails all three profiles, which reach these files through their links;
* entry wrappers exist, are owned regular files with `u+x` and are not group or world writable.
  Only metadata is read: dotfiles does not manage their contents, which are **not covered**;
* `mcpServers.serena` is present, enabled and equal to the canonical entry, with no second enabled
  Serena provider (other servers are allowed and only counted);
* isolated `account_profile.json` and `skills.json` equal what `agy-profile-link` writes. AGY00 needs
  no `account_profile.json`; if present it must stay `hydrogen-only` and not widen id, allowed models
  or swarm, a `default_model` must be the class default, and `temporary_models` (`{}`) and
  `experimental_models` (`[]`) must be empty;
* the persisted `settings.json` model is allowed for the class. Temporary and experimental ids are not
  accepted as a default;
* no provider paid-API key name (such as `GEMINI_API_KEY`) occurs anywhere in the parsed settings,
  MCP or account files, and no generic `apiKey` occurs in the settings or account files, or in the MCP
  file outside the definitions of servers other than `serena` (an unrelated server may have its own).
  This is a bounded indicator, not proof of subscription routing.

`runtime` is always `UNVERIFIED` (`runtime-smoke-test-not-executed`): the tool has no runtime input.
Authentication, model availability, subscription routing and account routing are listed in
`not_covered`; session and keyring isolation live in the entry wrappers. The success line on stdout
carries `agy: {agy00: {static, runtime}, ...}`, so **exit 0 never means the profiles are operational**.

#### Host policy

A policy supports only `selection: disabled`. An enabled Serena registration in a disabled target is
`registration-violates-host-policy` (unmanaged Claude ones included). With `codex` disabled, an absent
or disabled registration is correct, but the Codex config file is still required. Disabling `gemini`
cannot relax the AGY checks and adds `host-policy-conflicts-mandatory-agy-profiles`.

#### Ownership and report states (schema 3)

Dotfiles owns the canonical sources and the Hub derivation. `safe_installer.py` owns deployment and
the manifest. The CLIs own runtime files; the AGY runtime `model` is only classified. Whole-file
targets (engineering policy, Codex `AGENTS.md`, Claude settings template) and the single
`mcpServers.serena` entry are listed as owned targets; user-owned servers are only counted.

* Input states: `ok`, `missing` (a true "no such file" only), `symlink`, `unsafe-ancestor`,
  `not-regular`, `hardlinked`, `foreign-owner`, `unreadable`, `oversize`, `changed-during-read`,
  `malformed`, `unsupported-schema`. A linked per-account MCP config is a failure: the linker
  isolates it per account.
* Registration states: `matching`, `divergent` (`command`, `args`, `transport`, `settings`),
  `unexpected-provider`, `unmanaged`, `disabled`, `absent`, `invalid-entry`, `not-evaluated`.
  Codex and AGY are each compared with their own template. Dotfiles has no canonical Claude Serena
  definition, so an enabled Claude registration is `unmanaged`: visible, neither drift nor actionable
  by itself. Duplicates and conflicts across the two Claude files, and invalid entries, still are.
* Each profile lists at most 32 redacted candidate records; `omitted_candidates` counts the rest.
  Registration state, scope findings and actionable findings are computed over all entries, so a
  finding can come from an entry that has no listed record.
* Scope findings: `duplicate-capability`, `conflicting-providers`.
* Owned-target states: `matching`, `installed-target-drift`, `canonical-source-drift`,
  `manifest-entry-missing`, `manifest-source-mismatch`, `manifest-owner-mismatch`,
  `manifest-hash-missing`, `manifest-entry-invalid`, `target-<input state>`, `not-evaluated`.
* Manifests: versions 1 and 2, as `safe_installer.py` wrote them; any other is
  `manifest-unsupported-schema`. A row with `ownership` is `"ownership": "declared"` (a wrong value is
  `manifest-owner-mismatch`). A row without it (written before ownership was recorded) is never
  assigned an owner: it is `"unresolved"` with the finding `ownership-unresolved`, and its content
  state is reported separately. A version 1 manifest has no Serena entry row, so that target is
  `manifest-entry-missing`.
* Actionable: any owned state other than `matching`; unresolved ownership; a manifest that is not
  `ok`; any input state other than `ok` or `missing`; a missing required profile (Codex, AGY00,
  AGY01); a required profile not `matching`; `divergent`, `unexpected-provider` or
  `invalid-entry` anywhere; any AGY static failure, host-policy finding or scope finding. Claude
  `missing`/`absent` is not actionable.
* `.claude.json` project-level servers are excluded and only counted. A renamed wrapper that never
  mentions `serena` cannot be recognized. `intended_delivery` is canonical intent, not observation.

Installed whole files are hashed unmodified; `{{HOME}}` is rendered only into the canonical side,
using `--deploy-home` (default: the observed home). A copy of a deployed home needs the original root.
As in `safe_installer.py`, a literal `"disabled": false` in the Serena entry equals omitting it. No
other difference is neutral.

#### Publication versus consumption integrity

*Publication:* the expected inventory comes only from bytes in memory. Under the stage lock the
scratch tree is written, checked and published with atomic no-replace. After the rename and its
fsync, in this order: revalidate all inputs and the stage authorization; require the stage path to
still be the pinned directory; require the final name to be the directory that was published; run the
strict tree verification; report success. The verification is the last check, and only the success
output follows it. A failure after the rename (including SIGTERM, SIGHUP or SIGINT) renames whatever
is at the final name to `.agent-sync.rejected.<random>` and exits 1. An existing candidate is first
verified (a divergent one is refused at once), then goes through the same ordered checks, ending with
a second verification; a failure there never modifies or moves it. This order narrows the window for a
change during the checks; it does not close it.

*Consumption:* take `candidate_digest` from the output of the original run, never from the stage.
Canonical inputs alone cannot reproduce it, because `report.json` also depends on the observed
inputs: a rerun gives the same digest only with the same canonical **and** observed inputs (and the
same flags). Read through `load_verified_candidate(stage_parent, digest)`, which checks the stage
binding and final name, verifies the tree last and returns the bytes it verified. Do not reopen
staged files. `--verify-digest` is a point-in-time check that protects no later read.

Keep the digest outside the stage: nothing stored beside the artifacts is trusted.

**Residual same-UID risk (not accepted here; it needs a named human owner).** Interference by a
process of the same user after verification is outside the protection boundary. A process running as
the same user can alter the stage or inputs at any instant after a check, including while a tree walk
is still reading other files, and can interfere with the reconciler itself (ptrace, replacing its
code, forging its output). So exit 0 or 2 describes the moment of the last check, not later. Excluding
this needs a separate UID, a read-only or immutable mount, or a sandbox the other process cannot
enter.

#### Limits, deployment and rollback

Staging only: nothing here is installed or promoted. Deployment and rollback stay with
`safe_installer.py` and `guarded_rollback.py`. To discard a preview, confirm its location and
contents and remove that stage yourself; the tool deletes only its own unpublished scratch. SIGKILL
or power loss can leave private `.agent-sync.*` scratch, and failures can leave
`.agent-sync.rejected.*` trees; inspect them, the tool does not guess what is safe to delete.

Known upstream limitations, all outside the executed paths: `agent-sync sync --dry-run` is excluded
because it was reproduced mutating Hermes configuration, and upstream Hub initialization and cache
creation were reproduced failing on setgid directories. Neither module is vendored.

### 3.1 Dry-Run Preview (Default)
The installer executes in **read-only dry-run mode** by default:
```bash
./agents/install_agents.sh
```
This inspects the target `$HOME` directory, verifies file existence, compares SHA-256 hashes, and displays planned actions without mutating any files.

### 3.2 Safe Application
To deploy configurations to `$HOME`:
```bash
./agents/install_agents.sh --apply
```
- Existing divergent files are automatically backed up to `~/.dotfiles-backup/<timestamp>/agents/` before replacement.
- Files matching source hashes are reported `[UP-TO-DATE]` and left untouched.
- Executable permissions (`755`) are preserved on hook scripts and recovery tools.

### 3.3 AGY-Scoped Installation & Ownership Model
To deploy only the AGY environment and its explicitly identified shared dependencies without touching or failing on unrelated Claude Code or Codex artifacts:
```bash
./agents/install_agents.sh --scope agy          # Dry-run preview (38 managed targets)
./agents/install_agents.sh --scope agy --apply  # Apply AGY + shared dependencies
```

The installer distinguishes two configuration ownership classes in `~/.config/agent-quality/dotfiles_manifest.json`:
1. **Immutable managed artifacts (`managed_immutable`)**: Hash-pinned files owned by dotfiles (`AGENTS.md`, `GEMINI.md`, policies, `guarded_rollback.py`, skills, `.gemini/config/agents/*`, `agy-role`, `readonly_guard.py`, `hooks.json`, `mcp_config.json.template`). Any local drift halts deployment closed. A live file that already equals the new source but carries a stale manifest pin is rebaselined without being rewritten or backed up.
2. **AGY-owned mutable runtime state (`runtime_mutable_initialized_field`)**: `~/.gemini/antigravity-cli/settings.json` (not hash-pinned as a whole file). Fresh installs initialize `"model": "Gemini 4 Hydrogen (High)"` (`0600`), preserving authentication, preferences, and subsequent runtime Hydrogen model changes. Existing non-Hydrogen defaults are reported and preserved unless `--adopt` is explicitly passed. By contrast, `~/.gemini/config/bin/agy-role <role>` deterministically pins `--agent`, `--model`, and `--effort` on every role invocation regardless of `settings.json`.

`~/.gemini/config/mcp_config.json` is **not** managed. Native-first AGY registers no MCP servers; the installer never creates, reads or merges it, and `agy-profile-link` only creates an empty `{"mcpServers": {}}` for a new profile. Serena is opt-in per project (`.agents/mcp_config.json`).

### 3.4 Sandboxed Testing
To test the installer in a disposable temporary directory:
```bash
./agents/install_agents.sh --target-dir /tmp/test-sandbox --apply
```

### Not deployed by the installer

The installer only places rendered `*.template` copies and the files in its table; it never writes
`~/.claude/settings.json`, `~/.codex/config.toml`, `~/.codex/rules/default.rules`, `~/.codex/hooks.json`,
`~/.claude.json`, an AGY `settings.json` or an AGY launcher wrapper. A new machine reaches the accepted
native-first configuration with the by-hand steps below; the installer alone leaves the old defaults of those files.

**Claude Code.** Merge the whole `~/.claude/settings.json.template` into `~/.claude/settings.json`, replacing
`{{HOME}}`. What it carries beyond the permission rules:

* `autoMode.soft_deny` holds the classifier rule "Launch Another Agent CLI". With the classifier and the task
  instruction, that rule replaces the launcher `ask` rules (Option B). Do not add launcher ask rules back.
  `autoMode.environment` ships as `$defaults` only: append your own trusted repositories, sensitive-data locations
  and host notes locally. Those entries name private archives and collaborators' repositories, so they stay out of
  this public repository.
* `syncClaudeAiPlugins: false`. Plugins synchronized from claude.ai, and the MCP servers they bring, are not loaded.
  Standalone synchronized skills (`syncClaudeAiSkills`) and Artifacts (`enableArtifact`) are separate switches and
  stay unset, so both keep working. The owner tested it as a session override before it was made persistent.
* `deniedMcpServers: serena`. Serena is opt-in per session or project, not a user-scope registration (the old
  `claude mcp add --scope user serena` step is retired).
* The advisor keys: `advisorModel` `"opus"`; env `CLAUDE_CODE_ENABLE_EXPERIMENTAL_ADVISOR_TOOL=1` (needed because
  `DO_NOT_TRACK=1` stops the feature-flag fetch that enables the advisor; in Claude Code 2.1.332 it skips that
  `tengu_sage_compass2` flag check and also the advisor model-compatibility checks; `CLAUDE_CODE_DISABLE_ADVISOR_TOOL=1`
  and the provider check are still applied first; re-check after Claude Code updates); env `DISABLE_ERROR_REPORTING=1`
  (not redundant: `DO_NOT_TRACK` does not stop error reporting); and `forceLoginMethod` `"claudeai"` (at user level it
  only steers sign-in; it does NOT block API keys at runtime; managed settings block most such paths, but in 2.1.332
  a saved `/login` Console key, or a shell-set `CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST` with an API key or auth token,
  still passed).
* env `GEMINI_API_KEY=""`: a stopgap that overrides an exported key inside Claude Code sessions. The owner
  confirmed the key's revocation on 2026-12-10; removing the stopgap is a separate cleanup.
* The only registered hook is the passive telemetry hook. The Opus gate, Serena guard, evidence hook and AGY routing
  reminder are retired and no longer shipped.

**Codex.** Merge `~/.codex/config.toml.template` into `~/.codex/config.toml` (keep the machine's own `[projects]`
trust and `[hooks.state]` entries). It sets `approvals_reviewer = "user"` (you answer escalations; no reviewer model),
defines Serena but off (`-c mcp_servers.serena.enabled=true` for one session), disables the ponytail plugin and
exposes per-spawn model overrides. Copy `~/.codex/rules/default.rules.template` to `~/.codex/rules/default.rules`
(11 allow, 26 prompt, 1 forbidden: `git commit --no-verify`) and `~/.codex/hooks.json.template` to
`~/.codex/hooks.json` (graphify check only). A syntax error makes Codex drop every rules file, so check the copy with
`codex execpolicy check --rules ~/.codex/rules/default.rules -- git push` (expect `prompt`). If
`~/.codex/config.toml` still has `[profiles.cao_developer]` / `[profiles.cao_supervisor]`, back it up and delete both
tables; otherwise `codex --profile` is rejected even with the new profile files installed.

**AGY delegation.** The installer places the wrapper under `~/.local/share/agy-delegate-kit/m1m4r1/tools/agy-delegate/`
but makes no `PATH` entry and no workspace allowlist. By hand:

* `ln -s ~/.local/share/agy-delegate-kit/m1m4r1/tools/agy-delegate/agy-delegate ~/.local/bin/agy-delegate`
  (the instructions and skills call that path).
* `~/.config/agy-delegate/workspaces.json`: the owner's allowlist, specific to the machine; without it a live call
  returns `invalid_workspace`. Each entry is the top level of a Git work tree.
* Run `agy-delegate --self-check`. If the installed AGY differs from the pinned build, every live call fails closed
  until `agy/delegate/REVALIDATE.md` has been followed.

**What a live `agy-delegate` research call accepts and returns.**

* Workspace: only a Git work tree or linked worktree, exported from committed `HEAD`; the live directory is never
  handed over. Everything else returns `invalid_workspace`: a plain folder (including an external work tree set with
  `--work-tree` or `core.worktree`), and a repository that cannot be exported (no commits, partial clone, alternates,
  submodule, separate Git directory, bare, damaged, Git failing, over the snapshot or Git metadata limits).
* Prompt file: a single-link file owned by the caller, under `/tmp` and outside any repository; otherwise
  `invalid_request`.
* Answer: withheld (`invalid_response`, `reject: secret_in_output`) when it contains any value of 16 or more
  characters from the profile's token file, the account e-mail excepted.

**Known `agy-delegate` defects** (recorded 2026-12-10). The three findings (unsupported repository states read as plain
directories, unscanned research answers, unrestricted `--prompt-file`) were reproduced with a stand-in worker and are
fixed in this source; `tests/test_agy_delegate_boundaries.py` covers them. An installed copy has the fix only after
`diff` against the source shows none. Adding workspaces to the allowlist remains the owner's decision. Limits:

* The token scan is a literal substring match. An encoded, split or partial token passes it. The token is still mounted
  in the sandbox behind an exact-path `read_file` deny; whether AGY can be led around that deny is unverified.
* Any file you own under `/tmp` outside a repository is accepted as a prompt, including other programs' scratch files.
* The repository top level that serves as the allowlist key is not rechecked against forbidden roots. Only the
  requested directory, which is checked, is exported.
* A stray `.git` in any parent of a prompt file refuses it; `/tmp` is world-writable.
* `--verify-run` against an unsupported repository reports `error: SnapshotError` instead of its checks.

**AGY.** The installer deploys `~/GEMINI.md`, the role files and the shared policies. By hand, per profile
(`~/.gemini/antigravity-cli/settings.json` for AGY00, `<profile home>/.gemini/antigravity-cli/settings.json` for
AGY01; both profiles use absolute paths, because AGY01 runs with `HOME` set to its profile directory):

* `permissions.deny` in both: `read_file(<real home>/<p>)` for `.ssh`, `.gnupg`, `.aws`, `.bashrc`,
  `.claude/.credentials.json`, `.codex/auth.json`, `.gemini/antigravity-cli/antigravity-oauth-token`, the AGY01
  profile's copy of that token, `.config/gh/hosts.yml` and `.docker/config.json`; and
  `write_file(<real home>/<p>)` for `.config/agy-delegate` and `.local/share/agy-delegate-kit`.
* AGY01 only: `toolPermission: "proceed-in-sandbox"`, `enableTerminalSandbox: true` and `agentMode: "accept-edits"`.
  `agentMode` matters: AGY 1.5.7 and later default to Auto mode, where a reviewer model approves an escape from the
  sandbox and treats the owner's own request as consent. `accept-edits` makes `toolPermission` govern, so an escape
  is a human prompt.
* The `agy01` wrapper in `~/.local/bin` execs the real binary without `--dangerously-skip-permissions`
  (Maestrum passes its own flags). Wrappers are machine-specific and not managed here.
* `mcp_config.json` in both profiles is `{"mcpServers": {}}`. Serena is opt-in per project (`.agents/mcp_config.json`).
* AGY00 is unchanged beyond the deny rules. Start AGY sessions in a project directory, not in `$HOME`: a sandboxed
  session started in `$HOME` mounts the whole home read-write. The `commands` ask rules (ten local-destruction git
  forms) are not shipped and stay inactive; there is no Graphify sandbox integration.

**Orphans on an existing machine.** The installer never deletes. After an upgrade these live files are no longer
managed, referenced or shipped; delete them when you choose (the installer ignores their stale manifest rows):
`~/.claude/agents/{auditor,implementer,orchestrator}.md`,
`~/.claude/hooks/{opus_gate,serena_guard,evidence_hook,agy_routing_reminder}.py`,
`~/.codex/hooks/{serena_remind_advisory,agy_routing_reminder}.py`,
`~/.gemini/config/agents/{architect-argon,auditor-argon}` and the `agy01-argon-exp` wrapper (the shipped Codex rules
keep a `prompt` line for it, so Codex asks while the wrapper exists). The rest of the AGY role layer (`agy-role`, `agy-swarm`,
the other role agents, `readonly_guard.py`, `agy01-role`, `agy01-swarm`, `agy01-orchestrator-*`) is deliberately
still installed and no longer referenced by the instructions. Retire it after two weeks without a role launch;
`readonly_guard.py` last, because Maestrum workers inherit its hook entry.

**Agent Sync staging preview.** It still treats Serena in both AGY profiles as canonical. On the accepted
configuration it therefore reports `mcp-serena-absent` and `registration-absent` for AGY00 and AGY01 and
`manifest-entry-missing` for `gemini-serena-entry`. The Codex side matches: the canonical entry is defined but off, a disabled registration equal to it is correct, and an
enabled copy of the same definition also reads as `matching` (a persistent opt-in is not drift; the comparison covers
the definition, not the flag). Resolving the AGY side means changing that tool's model, which is an owner decision;
the tests pin the current behaviour (`RealInstallerTests`).

Excluded, nothing to apply: the local-directory marketplace `claude-code-playground-mods` and its
plugin `blast-radius`. The plugin is disabled in the installed configuration (`enabled: false` since
2026-11-28 00:02) and the marketplace is a path on one machine. Do not add or enable either from this
repository. The exclusion awaits owner approval.

### Upgrading and recovering an existing machine

`./agents/install_agents.sh` (dry run) on a machine carrying the previous generation reports instructions, skills and
role files `UP-TO-DATE` (a stale manifest pin is rebaselined without rewriting the file) and `UPDATE` for the four
`*.template` copies and `agy-profile-link`; nothing conflicts. `--apply` backs up each replaced file to
`~/.dotfiles-backup/<timestamp>/agents/`. To go back, restore those copies, or use `guarded_rollback.py` with the
manifest (`~/.config/agent-quality/tools/guarded_rollback.py`, see `policies/rollback-policy.md`). Re-merging the
by-hand files is a comparison first, never an overwrite.

---

## 4. Verification & Testing

Run every suite with one command (needs `bwrap`):
```bash
./agents/tests/run-offline.sh
```
It has no network, mounts the filesystem read-only apart from `/tmp`, and replaces `agy`, `codex`, `claude` and
`opencode` with stubs, so no suite can start a real agent or call a model. AGY role discovery is therefore checked
only against a stub. Running a suite directly does not give those guarantees: `test_agy_installer_b3.py` runs the `agy`
found on `PATH`, and `test_agent_sync_publication.py` snapshots all of `$HOME`.

This verifies:
1. Dry-run safety (zero file writes).
2. Complete artifact deployment (54 global artifacts in `--scope global`; 38 AGY + shared targets in `--scope agy`).
3. Correct executable permissions (`755` on scripts/hooks, `600` on AGY `settings.json`).
4. Template rendering (no residual `{{HOME}}` placeholders).
5. Idempotent re-runs (zero clobbering, runtime settings preserved, `mcp_config.json` never touched, retired artifacts never redeployed).
6. Anti-clobber protection with verified pre-change backups and scoped manifest preservation.
7. Secret exclusion (zero sensitive credentials).

---

## 5. Machine-Specific Prerequisites

The portable configuration works on Ubuntu, Debian, and WSL environments. The installer automatically checks for prerequisites and reports advisories for missing optional components:

| Tool | Status | Purpose | Fallback / Behavior if Missing |
| :--- | :---: | :--- | :--- |
| `bash`, `python3`, `git` | **Required** | Installer execution and hook scripts | Fatal error if missing |
| `claude`, `codex`, `agy` | **Primary** | Coding agents | Installed per agent documentation |
| `serena` | Optional | Language-server symbol navigation MCP | Hooks fail open or advisory; basic file search used |
| `graphify` | Optional | Architecture dependency graph navigation | Codex hook skips check if binary missing |
| `uv` | Optional | Fast Python tool runner | Standard Python/pip can be used |
| `bwrap` (bubblewrap) | Optional | Codex sandbox isolation | Codex uses bundled bubblewrap fallback |
| `rg` (ripgrep) | Optional | Fast text search | Claude and Codex use bundled internal binaries |
