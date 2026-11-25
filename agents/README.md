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
│   └── GEMINI.md                  # Global AGY instructions
├── claude/                        # Claude Code portable configuration
│   ├── CLAUDE.md                  # Global Claude Code rules & subagent routing
│   ├── agents/                    # Custom agent definitions
│   │   ├── auditor.md             # Opus security & spec compliance auditor
│   │   ├── implementer.md         # Sonnet scoped implementation & red/green testing
│   │   ├── orchestrator.md        # Sonnet task decomposition & coordination
│   │   └── researcher.md          # Haiku fast read-only investigation
│   ├── hooks/                     # PreToolUse and TaskCompleted security hooks
│   │   ├── opus_gate.py           # Interactive gate requiring approval before Opus subagent
│   │   ├── serena_guard.py        # Fail-closed guard blocking unsafe Serena file/symbol mutations
│   │   └── evidence_hook.py       # Advisory pre-audit evidence validation
│   ├── scripts/
│   │   └── statusline.sh          # Status line displaying CWD, git branch, and status
│   └── templates/
│       └── settings.json.template # Nonsecret template for ~/.claude/settings.json
├── codex/                         # Codex portable configuration
│   ├── AGENTS.md                  # Global Codex rules (Sol -> Luna -> Astra hierarchy)
│   ├── agents/
│   │   └── luna_implementer.toml  # Luna scoped implementer configuration
│   ├── hooks/
│   │   └── serena_remind_advisory.py # Converts serena remind deny into advisory context
│   ├── rules/
│   │   └── default.rules.template # Consolidated 25 allow rules
│   └── templates/
│       ├── config.toml.template   # Nonsecret template for ~/.codex/config.toml
│       └── hooks.json.template    # Hook event registrations for Codex
├── agy/                           # AGY Hydrogen-only portable configuration
│   ├── agents/                    # Custom AGY role definitions (subagent: false)
│   │   ├── researcher/agent.md
│   │   ├── implementer-lite/agent.md
│   │   ├── implementer/agent.md
│   │   ├── planner/agent.md
│   │   └── reviewer/agent.md
│   ├── bin/
│   │   └── agy-role               # Deterministic fail-closed role launcher
│   ├── hooks/
│   │   ├── hooks.json             # AGY PreToolUse hook registrations
│   │   └── readonly_guard.py      # Landlock/seccomp read-only enforcement guard
│   └── templates/
│       └── mcp_config.json.template # Portable Serena MCP entry template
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
    └── test_agy_rollback.py       # Scoped rollback fixture tests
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
To deploy only the AGY Hydrogen-only environment and its explicitly identified shared dependencies without touching or failing on unrelated Claude Code or Codex artifacts:
```bash
./agents/install_agents.sh --scope agy          # Dry-run preview (21 managed targets)
./agents/install_agents.sh --scope agy --apply  # Apply AGY + shared dependencies
```

The installer distinguishes three configuration ownership classes in `~/.config/agent-quality/dotfiles_manifest.json`:
1. **Immutable managed artifacts (`managed_immutable`)**: Hash-pinned files owned by dotfiles (`AGENTS.md`, `GEMINI.md`, policies, `guarded_rollback.py`, skills, `.gemini/config/agents/*`, `agy-role`, `readonly_guard.py`, `hooks.json`, `mcp_config.json.template`). Any local drift halts deployment closed.
2. **Installer-initialized JSON entries (`installer_initialized_entry`)**: Active `~/.gemini/config/mcp_config.json` where only `mcpServers.serena` is managed and hash-tracked. Unrelated MCP servers, credentials, and top-level keys are preserved; conflicting `serena` definitions or malformed JSON fail closed.
3. **AGY-owned mutable runtime state (`runtime_mutable_initialized_field`)**: `~/.gemini/antigravity-cli/settings.json` (not hash-pinned as a whole file). Fresh installs initialize `"model": "Gemini 4 Hydrogen (High)"` (`0600`), preserving authentication, preferences, and subsequent runtime Hydrogen model changes. Existing non-Hydrogen defaults are reported and preserved unless `--adopt` is explicitly passed. By contrast, `~/.gemini/config/bin/agy-role <role>` deterministically pins `--agent`, `--model`, and `--effort` on every role invocation regardless of `settings.json`.

### 3.4 Sandboxed Testing
To test the installer in a disposable temporary directory:
```bash
./agents/install_agents.sh --target-dir /tmp/test-sandbox --apply
```

---

## 4. Verification & Testing

Run the automated regression test suites:
```bash
./agents/tests/test_install_agents.sh
python3 -m unittest agents/tests/test_agy_installer_b3.py agents/tests/test_agy_launcher_b2.py agents/tests/test_agy_readonly.py
python3 agents/tests/test_agy_rollback.py
./agents/tests/test_agy_role.sh
```
This verifies:
1. Dry-run safety (zero file writes).
2. Complete artifact deployment (37 global artifacts in `--scope global`; 21 AGY + shared targets in `--scope agy`).
3. Correct executable permissions (`755` on scripts/hooks, `600` on AGY `settings.json`).
4. Template rendering (no residual `{{HOME}}` placeholders).
5. Idempotent re-runs (zero clobbering, runtime settings and unrelated MCP servers preserved).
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
