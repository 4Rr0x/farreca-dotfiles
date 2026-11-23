#!/usr/bin/env bash
# ==============================================================================
# install_agents.sh — Portable Coding-Agent Configuration Installer
# ==============================================================================
# Installs nonsecret configuration artifacts, custom agent definitions, policies,
# hooks, skills, and templates for Claude Code, Codex, and AGY.
#
# INVARIANTS:
# 1. DRY-RUN BY DEFAULT: No filesystem mutations occur unless --apply is passed.
# 2. ANTI-CLOBBER BACKUP: Existing divergent files are backed up to ~/.dotfiles-backup/
#    before replacement; identical files are reported up-to-date.
# 3. NO LIVE SYMLINK SWITCH: Respects Stage 7B.4 constraint 5.5.
# 4. TARGET ROOT ISOLATION: Supports --target-dir for safe offline sandbox validation.
# 5. ZERO SECRETS: Only reviewed, nonsecret artifacts are deployed.
# ==============================================================================

set -euo pipefail

MODE="dry-run"
TARGET_DIR="${HOME:-/home/$(id -un)}"
VERBOSE=false

usage() {
  cat <<'HELP'
Usage: ./install_agents.sh [OPTIONS]

Options:
  --apply             Execute changes (default is dry-run preview).
  --dry-run           Inspect target state and show actions without modifying files (default).
  --target-dir <DIR>  Install into alternative root directory (default: $HOME).
  -v, --verbose       Show detailed cryptographic hashes and inspections.
  -h, --help          Show this help message.

Examples:
  ./install_agents.sh                  # Dry-run inspection against $HOME
  ./install_agents.sh --apply          # Apply nonsecret configurations to $HOME
  ./install_agents.sh --target-dir /tmp/sandbox --apply
HELP
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --apply)
      MODE="apply"
      ;;
    --dry-run)
      MODE="dry-run"
      ;;
    --target-dir)
      shift
      [ "$#" -gt 0 ] || { printf 'Error: --target-dir requires a path\n' >&2; exit 1; }
      TARGET_DIR="$1"
      ;;
    -v|--verbose)
      VERBOSE=true
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      printf 'Error: Unknown option: %s\n\n' "$1" >&2
      usage >&2
      exit 1
      ;;
  esac
  shift
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
AGENTS_ROOT="$REPO_ROOT/agents"
BACKUP_TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="$TARGET_DIR/.dotfiles-backup/$BACKUP_TIMESTAMP/agents"

compute_sha256() {
  local file="$1"
  if [ -f "$file" ]; then
    sha256sum "$file" | cut -d' ' -f1
  else
    printf 'MISSING'
  fi
}

check_prerequisites() {
  printf '=== Coding-Agent Environment Diagnostic ===\n'
  local tools=("bash" "python3" "git" "claude" "codex" "agy" "serena" "graphify" "uv" "bwrap" "rg")
  for tool in "${tools[@]}"; do
    if command -v "$tool" >/dev/null 2>&1; then
      local path
      path="$(command -v "$tool")"
      printf '  [FOUND]     %-12s -> %s\n' "$tool" "$path"
    else
      printf '  [OPTIONAL]  %-12s -> not found in PATH (non-fatal advisory)\n' "$tool"
    fi
  done
  printf '\n'
}

install_file() {
  local src="$1"
  local dest="$2"
  local mode_bits="${3:-644}"
  local render_template="${4:-false}"

  local dest_dir
  dest_dir="$(dirname "$dest")"

  local src_hash=""
  local temp_rendered=""

  if [ "$render_template" = "true" ]; then
    temp_rendered="$(mktemp)"
    sed "s|{{HOME}}|$TARGET_DIR|g" "$src" > "$temp_rendered"
    src_hash="$(compute_sha256 "$temp_rendered")"
  else
    src_hash="$(compute_sha256 "$src")"
  fi

  local dest_hash="MISSING"
  if [ -f "$dest" ]; then
    dest_hash="$(compute_sha256 "$dest")"
  fi

  if [ "$src_hash" = "$dest_hash" ]; then
    printf '  [UP-TO-DATE] %s\n' "$dest"
    [ -n "$temp_rendered" ] && rm -f "$temp_rendered"
    return 0
  fi

  if [ "$MODE" = "dry-run" ]; then
    if [ "$dest_hash" = "MISSING" ]; then
      printf '  [WOULD INSTALL] %s (new file, mode %s)\n' "$dest" "$mode_bits"
    else
      printf '  [WOULD BACKUP & UPDATE] %s (hash %s -> %s)\n' "$dest" "${dest_hash:0:12}" "${src_hash:0:12}"
    fi
    [ -n "$temp_rendered" ] && rm -f "$temp_rendered"
    return 0
  fi

  # Apply mode
  mkdir -p "$dest_dir"

  if [ -f "$dest" ] || [ -L "$dest" ]; then
    local rel_dest="${dest#$TARGET_DIR/}"
    local backup_target="$BACKUP_DIR/$rel_dest"
    mkdir -p "$(dirname "$backup_target")"
    cp -P "$dest" "$backup_target"
    printf '  [BACKED UP]  %s -> %s\n' "$dest" "$backup_target"
  fi

  if [ "$render_template" = "true" ]; then
    mv "$temp_rendered" "$dest"
  else
    cp "$src" "$dest"
  fi

  chmod "$mode_bits" "$dest"
  printf '  [INSTALLED]  %s (mode %s)\n' "$dest" "$mode_bits"
}

run_deployment() {
  printf '=== Deployment Execution Mode: %s ===\n' "$MODE"
  printf 'Target root: %s\n\n' "$TARGET_DIR"

  # 1. Policies & Engineering Standards
  printf '%s\n' '--- 1. Shared Policies & Guidelines ---'
  install_file "$AGENTS_ROOT/policies/rollback-policy.md" "$TARGET_DIR/.config/agent-quality/rollback-policy.md" 644 false
  install_file "$AGENTS_ROOT/policies/engineering-policy.md" "$TARGET_DIR/.config/agent-quality/engineering-policy.md" 644 false
  install_file "$AGENTS_ROOT/shared/AGENTS.md" "$TARGET_DIR/AGENTS.md" 644 false
  install_file "$AGENTS_ROOT/shared/GEMINI.md" "$TARGET_DIR/GEMINI.md" 644 false

  # 2. Safety Tools
  printf '\n%s\n' '--- 2. Guarded Rollback Recovery Tooling ---'
  install_file "$AGENTS_ROOT/tools/guarded_rollback.py" "$TARGET_DIR/.config/agent-quality/tools/guarded_rollback.py" 755 false

  # 3. Claude Code Architecture
  printf '\n%s\n' '--- 3. Claude Code Architecture & Agents ---'
  install_file "$AGENTS_ROOT/claude/CLAUDE.md" "$TARGET_DIR/.claude/CLAUDE.md" 644 false
  install_file "$AGENTS_ROOT/claude/agents/auditor.md" "$TARGET_DIR/.claude/agents/auditor.md" 644 false
  install_file "$AGENTS_ROOT/claude/agents/implementer.md" "$TARGET_DIR/.claude/agents/implementer.md" 644 false
  install_file "$AGENTS_ROOT/claude/agents/orchestrator.md" "$TARGET_DIR/.claude/agents/orchestrator.md" 644 false
  install_file "$AGENTS_ROOT/claude/agents/researcher.md" "$TARGET_DIR/.claude/agents/researcher.md" 644 false
  install_file "$AGENTS_ROOT/claude/scripts/statusline.sh" "$TARGET_DIR/.claude/scripts/statusline.sh" 755 false
  install_file "$AGENTS_ROOT/claude/hooks/opus_gate.py" "$TARGET_DIR/.claude/hooks/opus_gate.py" 755 false
  install_file "$AGENTS_ROOT/claude/hooks/serena_guard.py" "$TARGET_DIR/.claude/hooks/serena_guard.py" 755 false
  install_file "$AGENTS_ROOT/claude/hooks/evidence_hook.py" "$TARGET_DIR/.claude/hooks/evidence_hook.py" 755 false
  install_file "$AGENTS_ROOT/claude/templates/settings.json.template" "$TARGET_DIR/.claude/settings.json.template" 644 true

  # 4. Codex Architecture
  printf '\n%s\n' '--- 4. Codex Architecture & Roles ---'
  install_file "$AGENTS_ROOT/codex/AGENTS.md" "$TARGET_DIR/.codex/AGENTS.md" 644 false
  install_file "$AGENTS_ROOT/codex/agents/luna_implementer.toml" "$TARGET_DIR/.codex/agents/luna_implementer.toml" 644 false
  install_file "$AGENTS_ROOT/codex/hooks/serena_remind_advisory.py" "$TARGET_DIR/.codex/hooks/serena_remind_advisory.py" 755 false
  install_file "$AGENTS_ROOT/codex/rules/default.rules.template" "$TARGET_DIR/.codex/rules/default.rules.template" 644 true
  install_file "$AGENTS_ROOT/codex/templates/config.toml.template" "$TARGET_DIR/.codex/config.toml.template" 644 true
  install_file "$AGENTS_ROOT/codex/templates/hooks.json.template" "$TARGET_DIR/.codex/hooks.json.template" 644 true

  # 5. Cross-Agent Reusable Project Skills
  printf '\n%s\n' '--- 5. Canonical Reusable Project Skills ---'
  install_file "$AGENTS_ROOT/skills/cpp98_42_school/SKILL.md" "$TARGET_DIR/.agents/skills/cpp98_42_school/SKILL.md" 644 false
  install_file "$AGENTS_ROOT/skills/concurrency_invariants/SKILL.md" "$TARGET_DIR/.agents/skills/concurrency_invariants/SKILL.md" 644 false
  install_file "$AGENTS_ROOT/skills/api_contracts/SKILL.md" "$TARGET_DIR/.agents/skills/api_contracts/SKILL.md" 644 false

  printf '\n==============================================================================\n'
  if [ "$MODE" = "dry-run" ]; then
    printf 'Dry-run preview complete. Zero files were modified.\n'
    printf 'To apply these nonsecret configurations, rerun with: ./install_agents.sh --apply\n'
  else
    printf 'Application complete. All nonsecret artifacts installed.\n'
    if [ -d "$BACKUP_DIR" ]; then
      printf 'Pre-existing configurations backed up to: %s\n' "$BACKUP_DIR"
    fi
  fi
  printf '==============================================================================\n'
}

check_prerequisites
run_deployment
