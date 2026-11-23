#!/usr/bin/env bash
# ==============================================================================
# test_install_agents.sh — Automated Test Suite for Portable Agent Installer
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENTS_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
INSTALLER="$AGENTS_ROOT/install_agents.sh"

fail() {
  printf '\n[FAIL] %s\n' "$1" >&2
  exit 1
}

pass() {
  printf '[PASS] %s\n' "$1"
}

SANDBOX="$(mktemp -d)"
trap 'rm -rf "$SANDBOX"' EXIT

printf '==============================================================================\n'
printf 'Running Automated Test Suite for install_agents.sh\n'
printf 'Temporary Sandbox: %s\n' "$SANDBOX"
printf '==============================================================================\n\n'

# ------------------------------------------------------------------------------
# Test 1: Dry-Run Mode Inspection
# ------------------------------------------------------------------------------
printf 'Test 1: Dry-run mode produces zero filesystem changes...\n'
OUTPUT_DRY="$("$INSTALLER" --target-dir "$SANDBOX" --dry-run)"

# Ensure sandbox is still empty (except possibly .dotfiles-backup if created, but dry run shouldn't create it)
FILE_COUNT="$(find "$SANDBOX" -type f | wc -l)"
[ "$FILE_COUNT" -eq 0 ] || fail "Dry-run created $FILE_COUNT files in sandbox!"
printf '%s\n' "$OUTPUT_DRY" | grep -q "Dry-run preview complete" || fail "Dry-run completion message missing"
pass "Dry-run verified: 0 files written to sandbox."

# ------------------------------------------------------------------------------
# Test 2: Full Application Mode
# ------------------------------------------------------------------------------
printf '\nTest 2: Full application installs all nonsecret artifacts...\n'
OUTPUT_APPLY="$("$INSTALLER" --target-dir "$SANDBOX" --apply)"

# Verify expected files
EXPECTED_FILES=(
  ".config/agent-quality/rollback-policy.md"
  ".config/agent-quality/engineering-policy.md"
  ".config/agent-quality/tools/guarded_rollback.py"
  "AGENTS.md"
  "GEMINI.md"
  ".claude/CLAUDE.md"
  ".claude/agents/auditor.md"
  ".claude/agents/implementer.md"
  ".claude/agents/orchestrator.md"
  ".claude/agents/researcher.md"
  ".claude/scripts/statusline.sh"
  ".claude/hooks/opus_gate.py"
  ".claude/hooks/serena_guard.py"
  ".claude/hooks/evidence_hook.py"
  ".claude/settings.json.template"
  ".codex/AGENTS.md"
  ".codex/agents/luna_implementer.toml"
  ".codex/hooks/serena_remind_advisory.py"
  ".codex/rules/default.rules.template"
  ".codex/config.toml.template"
  ".codex/hooks.json.template"
  ".agents/skills/cpp98_42_school/SKILL.md"
  ".agents/skills/concurrency_invariants/SKILL.md"
  ".agents/skills/api_contracts/SKILL.md"
)

for rel in "${EXPECTED_FILES[@]}"; do
  full="$SANDBOX/$rel"
  [ -f "$full" ] || fail "Expected artifact missing: $rel"
done
pass "All 24 expected artifacts verified present."

# ------------------------------------------------------------------------------
# Test 3: Executable Permissions
# ------------------------------------------------------------------------------
printf '\nTest 3: Verifying executable bits on scripts, hooks, and tools...\n'
EXEC_FILES=(
  ".config/agent-quality/tools/guarded_rollback.py"
  ".claude/scripts/statusline.sh"
  ".claude/hooks/opus_gate.py"
  ".claude/hooks/serena_guard.py"
  ".claude/hooks/evidence_hook.py"
  ".codex/hooks/serena_remind_advisory.py"
)

for rel in "${EXEC_FILES[@]}"; do
  full="$SANDBOX/$rel"
  [ -x "$full" ] || fail "File not executable: $rel"
done
pass "Executable permissions verified on all 6 tool/hook scripts."

# ------------------------------------------------------------------------------
# Test 4: Template Rendering
# ------------------------------------------------------------------------------
printf '\nTest 4: Verifying template placeholder rendering...\n'
TEMPLATE_TARGETS=(
  ".claude/settings.json.template"
  ".codex/rules/default.rules.template"
  ".codex/hooks.json.template"
)

for rel in "${TEMPLATE_TARGETS[@]}"; do
  full="$SANDBOX/$rel"
  if grep -q "{{HOME}}" "$full"; then
    fail "Unrendered template variable {{HOME}} found in $rel"
  fi
  grep -q "$SANDBOX" "$full" || fail "Expected target path $SANDBOX missing in $rel"
done
pass "Template rendering verified: {{HOME}} replaced with $SANDBOX."

# ------------------------------------------------------------------------------
# Test 5: Idempotency
# ------------------------------------------------------------------------------
printf '\nTest 5: Verifying idempotency on secondary apply...\n'
OUTPUT_IDEM="$("$INSTALLER" --target-dir "$SANDBOX" --apply)"

# Count occurrences of [UP-TO-DATE]
UP_COUNT="$(printf '%s\n' "$OUTPUT_IDEM" | grep -c '\[UP-TO-DATE\]' || true)"
[ "$UP_COUNT" -ge 24 ] || fail "Expected at least 24 UP-TO-DATE reports, got $UP_COUNT"
pass "Idempotency verified: all artifacts reported [UP-TO-DATE] with zero mutations."

# ------------------------------------------------------------------------------
# Test 6: Anti-Clobber & Pre-Change Backup
# ------------------------------------------------------------------------------
printf '\nTest 6: Verifying anti-clobber protection and pre-change backup...\n'
TARGET_MOD="$SANDBOX/.claude/CLAUDE.md"
printf '\n# USER MODIFICATION IN SANDBOX\n' >> "$TARGET_MOD"

OUTPUT_BACKUP="$("$INSTALLER" --target-dir "$SANDBOX" --apply)"
printf '%s\n' "$OUTPUT_BACKUP" | grep -q '\[BACKED UP\]' || fail "Installer did not report [BACKED UP] on divergent file"

# Check backup file exists
BACKUP_FILE="$(find "$SANDBOX/.dotfiles-backup" -name "CLAUDE.md" -type f | head -n 1)"
[ -n "$BACKUP_FILE" ] || fail "Backup file not found in $SANDBOX/.dotfiles-backup"
grep -q "USER MODIFICATION IN SANDBOX" "$BACKUP_FILE" || fail "Backup file did not preserve modified user content"
pass "Anti-clobber verified: divergent file backed up before canonical restoration."

# ------------------------------------------------------------------------------
# Test 7: Secret and Credential Exclusion
# ------------------------------------------------------------------------------
printf '\nTest 7: Verifying zero secrets or credentials exist in installed tree...\n'
SENSITIVE_PATTERNS=("auth.json" ".credentials.json" "*.sqlite" "*.key" "session-env" "history.jsonl")
for pat in "${SENSITIVE_PATTERNS[@]}"; do
  found="$(find "$SANDBOX" -name "$pat" | grep -v '\.dotfiles-backup' || true)"
  [ -z "$found" ] || fail "Sensitive file pattern $pat found: $found"
done
pass "Secret exclusion verified: zero sensitive files present in target."

printf '\n==============================================================================\n'
printf 'ALL 7 AUTOMATED INTEGRATION TESTS PASSED CLEANLY (100%% Success Rate)\n'
printf '==============================================================================\n'
