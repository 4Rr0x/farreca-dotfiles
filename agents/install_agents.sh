#!/usr/bin/env bash
# ==============================================================================
# install_agents.sh — Portable Coding-Agent Configuration Installer
# ==============================================================================
# Front-end CLI for deploying nonsecret coding-agent configurations, custom agent
# definitions, policies, hooks, skills, and templates for Claude Code, Codex, and AGY.
# Supports full global deployment (--scope global) and AGY-scoped deployment (--scope agy).
#
# INVARIANTS:
# 1. DRY-RUN BY DEFAULT: No filesystem mutations occur unless --apply is passed.
# 2. ANTI-CLOBBER PROTECTION: Unmanaged existing files and locally modified managed
#    files halt deployment with blocking conflicts. Silent overwrites are strictly forbidden.
# 3. BASELINE TRACKING: Managed artifacts are cryptographically recorded in
#    ~/.config/agent-quality/dotfiles_manifest.json.
# 4. TARGET ROOT ISOLATION: Supports --target-dir for safe sandbox validation.
# 5. ZERO SECRETS: Only reviewed, nonsecret artifacts are deployed.
# ==============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
AGENTS_ROOT="$REPO_ROOT/agents"
PYTHON_ENGINE="$AGENTS_ROOT/tools/safe_installer.py"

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

# Run diagnostics unless quiet/json
is_json=false
for arg in "$@"; do
  case "$arg" in
    --json) is_json=true ;;
    -h|--help)
      exec python3 "$PYTHON_ENGINE" --help
      ;;
  esac
done

if [ "$is_json" = false ]; then
  check_prerequisites
fi

exec python3 "$PYTHON_ENGINE" "$@"
