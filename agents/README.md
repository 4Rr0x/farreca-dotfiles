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
├── skills/                        # Canonical cross-agent reusable skills
│   ├── cpp98_42_school/SKILL.md   # Strict ISO C++98 and 42 School subject constraints
│   ├── concurrency_invariants/SKILL.md # Concurrency, transactions, and state invariants
│   └── api_contracts/SKILL.md     # Defensive API validation and boundary contracts
├── tools/                         # Safe recovery tooling
│   └── guarded_rollback.py        # Standalone hash-guarded rollback recovery engine
└── tests/                         # Automated test suite
    └── test_install_agents.sh     # Comprehensive offline regression test harness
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

### 3.3 Sandboxed Testing
To test the installer in a disposable temporary directory:
```bash
./agents/install_agents.sh --target-dir /tmp/test-sandbox --apply
```

---

## 4. Verification & Testing

Run the automated regression test suite:
```bash
./agents/tests/test_install_agents.sh
```
This verifies:
1. Dry-run safety (zero file writes).
2. Complete artifact deployment (all 24 artifacts).
3. Correct executable permissions (`755` on scripts/hooks).
4. Template rendering (no residual `{{HOME}}` placeholders).
5. Idempotent re-runs (zero clobbering).
6. Anti-clobber protection with verified pre-change backups.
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
