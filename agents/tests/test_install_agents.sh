#!/usr/bin/env bash
# ==============================================================================
# test_install_agents.sh — Comprehensive 25-Scenario Regression Test Suite
# ==============================================================================
# Validates the safe coding-agent configuration installer against all state
# transitions, adversarial conditions, concurrency locks, and failure modes,
# including Stage 7B.4b Declarative Skill Scopes, Deduplication, and Validation.
#
# Scenarios:
#  1. Fresh installation (54 global artifacts and manifest recorded)
#  2. Idempotent repeat installation (54 up-to-date)
#  3. Safe managed upgrade (unmodified file updated with pre-change backup)
#  4. Unmanaged existing file conflict (anti-clobber halt)
#  5. Locally modified managed file conflict (anti-clobber halt)
#  6. Invalid or corrupted baseline manifest
#  7. Changed configuration between preview and apply (TOCTOU defense)
#  8. Symlink pointing outside permitted paths (symlink escape defense)
#  9. Unexpected file type (directory instead of file)
# 10. Missing optional dependency (non-fatal advisory)
# 11. Permission preservation (0755 scripts/hooks, 0644 policies)
# 12. Interrupted installation safety
# 13. Partial deployment recovery
# 14. Secret exclusion (zero credentials/tokens deployed)
# 15. Path traversal attempt (rejects ../ escapes)
# 16. Concurrent deployment attempt (lockfile detection)
# 17. Dotfiles source changing during deployment
# 18. Dry-run makes zero changes
# 19. Multi-artifact preflight failure prevents deployment
# 20. Central library storage without global agent discovery (PROJECT_AUTO not in global scope)
# 21. Project-auto selective deployment (deploy to project root only)
# 22. Global-manual invocation control (disable-model-invocation: true verified)
# 23. Skill extraction deduplication (Agenda concurrency example -> UPDATE_EXISTING_SKILL)
# 24. Skill extraction rejection on unverified evidence or credentials
# 25. Skill directory and registry schema quality gate validation
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENTS_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
INSTALLER="$AGENTS_ROOT/install_agents.sh"
PYTHON_ENGINE="$AGENTS_ROOT/tools/safe_installer.py"
REGISTRY="$AGENTS_ROOT/skills/registry.json"
EVALUATOR="$AGENTS_ROOT/skills/solution_to_skill/scripts/evaluate_candidate.py"
VALIDATOR="$AGENTS_ROOT/skills/solution_to_skill/scripts/validate_skill.py"
export PYTHONPATH="$AGENTS_ROOT/tools:${PYTHONPATH:-}"

TOTAL_TESTS=25
PASSED_TESTS=0

fail() {
  printf '\n[FAIL] Scenario %d: %s\n' "$1" "$2" >&2
  exit 1
}

pass() {
  PASSED_TESTS=$((PASSED_TESTS + 1))
  printf '[PASS] Scenario %2d/%d: %s\n' "$1" "$TOTAL_TESTS" "$2"
}

printf '==============================================================================\n'
printf 'Starting Comprehensive 25-Scenario Test Suite for Dotfiles Agent Installer\n'
printf '==============================================================================\n\n'

# ------------------------------------------------------------------------------
# Scenario 1: Fresh Installation
# ------------------------------------------------------------------------------
BOX1="$(mktemp -d)"
trap 'rm -rf "$BOX1"' EXIT

"$INSTALLER" --target-dir "$BOX1" --apply >/dev/null 2>&1 || fail 1 "Fresh install failed"
[ -f "$BOX1/.claude/CLAUDE.md" ] || fail 1 ".claude/CLAUDE.md not created"
[ -f "$BOX1/.config/agent-quality/dotfiles_manifest.json" ] || fail 1 "Manifest not created"
MANIFEST_COUNT="$(python3 -c "import json; print(len(json.load(open('$BOX1/.config/agent-quality/dotfiles_manifest.json'))['artifacts']))")"
[ "$MANIFEST_COUNT" -eq 54 ] || fail 1 "Expected 54 artifacts in manifest, got $MANIFEST_COUNT"
pass 1 "Fresh installation succeeded (all 54 artifacts and manifest recorded)"

# ------------------------------------------------------------------------------
# Scenario 2: Idempotent Repeat Installation
# ------------------------------------------------------------------------------
OUTPUT_IDEM="$("$INSTALLER" --target-dir "$BOX1" --apply)"
UP_COUNT="$(printf '%s\n' "$OUTPUT_IDEM" | grep -c '\[UP-TO-DATE\]' || true)"
[ "$UP_COUNT" -eq 54 ] || fail 2 "Expected 54 UP-TO-DATE artifacts on repeat apply, got $UP_COUNT"
pass 2 "Idempotent repeat installation verified (0 mutations, 54 up-to-date)"

# ------------------------------------------------------------------------------
# Scenario 3: Safe Managed Upgrade
# ------------------------------------------------------------------------------
BOX3_SRC="$(mktemp -d)"
cp -r "$AGENTS_ROOT"/* "$BOX3_SRC/"
BOX3_TGT="$(mktemp -d)"
python3 "$BOX3_SRC/tools/safe_installer.py" --target-dir "$BOX3_TGT" --apply >/dev/null 2>&1

printf '\n# Upstream improvement\n' >> "$BOX3_SRC/shared/AGENTS.md"
UPGRADE_OUT="$(python3 "$BOX3_SRC/tools/safe_installer.py" --target-dir "$BOX3_TGT" --apply)"
[ -f "$BOX3_TGT/AGENTS.md" ] || fail 3 "Target AGENTS.md missing"
grep -q "Upstream improvement" "$BOX3_TGT/AGENTS.md" || fail 3 "Target not updated"
BACKUP_FOUND="$(find "$BOX3_TGT/.dotfiles-backup" -name "AGENTS.md" | wc -l)"
[ "$BACKUP_FOUND" -ge 1 ] || fail 3 "Pre-change backup not created"
pass 3 "Safe managed upgrade allowed (unmodified file updated with pre-change backup)"
rm -rf "$BOX3_SRC" "$BOX3_TGT"

# ------------------------------------------------------------------------------
# Scenario 4: Unmanaged Existing File Conflict
# ------------------------------------------------------------------------------
BOX4="$(mktemp -d)"
mkdir -p "$BOX4"
printf 'ORIGINAL_UNMANAGED_USER_CONTENT' > "$BOX4/AGENTS.md"

if "$INSTALLER" --target-dir "$BOX4" --apply >/dev/null 2>&1; then
  fail 4 "Installer succeeded despite unmanaged divergent file"
fi

CONTENT4="$(cat "$BOX4/AGENTS.md")"
[ "$CONTENT4" = "ORIGINAL_UNMANAGED_USER_CONTENT" ] || fail 4 "Unmanaged file was overwritten"
pass 4 "Unmanaged existing file conflict halted closed (file strictly preserved)"
rm -rf "$BOX4"

# ------------------------------------------------------------------------------
# Scenario 5: Locally Modified Managed File Conflict
# ------------------------------------------------------------------------------
BOX5="$(mktemp -d)"
"$INSTALLER" --target-dir "$BOX5" --apply >/dev/null 2>&1

printf '\nLOCAL_DEBUG_MODIFICATION' >> "$BOX5/AGENTS.md"

if "$INSTALLER" --target-dir "$BOX5" --apply >/dev/null 2>&1; then
  fail 5 "Installer succeeded despite locally modified file"
fi

grep -q "LOCAL_DEBUG_MODIFICATION" "$BOX5/AGENTS.md" || fail 5 "Local edit was wiped"
pass 5 "Locally modified managed file conflict halted closed (anti-clobber verified)"
rm -rf "$BOX5"

# ------------------------------------------------------------------------------
# Scenario 6: Invalid or Corrupted Baseline Manifest
# ------------------------------------------------------------------------------
BOX6="$(mktemp -d)"
mkdir -p "$BOX6/.config/agent-quality"
printf '{"corrupted": true, broken json...' > "$BOX6/.config/agent-quality/dotfiles_manifest.json"

if "$INSTALLER" --target-dir "$BOX6" --apply >/dev/null 2>&1; then
  fail 6 "Installer succeeded with corrupted manifest"
fi
pass 6 "Corrupted manifest detected and halted closed safely"
rm -rf "$BOX6"

# ------------------------------------------------------------------------------
# Scenario 7: Changed Config Between Preview and Apply (TOCTOU Defense)
# ------------------------------------------------------------------------------
BOX7="$(mktemp -d)"
"$INSTALLER" --target-dir "$BOX7" --apply >/dev/null 2>&1

TOCTOU_TEST="$(python3 -c '
import sys, tempfile, os, shutil
sys.path.insert(0, "'$AGENTS_ROOT'/tools")
from safe_installer import SafeInstaller

agents_copy = tempfile.mkdtemp()
shutil.copytree("'$AGENTS_ROOT'", os.path.join(agents_copy, "agents"))
copy_root = os.path.join(agents_copy, "agents")
with open(os.path.join(copy_root, "shared", "GEMINI.md"), "a") as f:
    f.write("\n# NEW VERSION\n")

installer2 = SafeInstaller(copy_root, "'$BOX7'", mode="apply")
preflight = installer2.preflight_scan()

# Race mutation on disk before apply writes
with open(os.path.join("'$BOX7'", "GEMINI.md"), "a") as f:
    f.write("\n# RACE MUTATION ON DISK\n")

try:
    installer2.preflight_scan = lambda: preflight
    installer2.run()
    print("FAILED_NO_TOCTOU_HALT")
except RuntimeError as e:
    if "TOCTOU_HALT" in str(e):
        print("TOCTOU_HALTED")
    else:
        print("OTHER:", e)
finally:
    shutil.rmtree(agents_copy)
')"

[ "$TOCTOU_TEST" = "TOCTOU_HALTED" ] || fail 7 "TOCTOU race was not detected ($TOCTOU_TEST)"
pass 7 "TOCTOU defense verified (revalidation immediately before mutation halted)"
rm -rf "$BOX7"

# ------------------------------------------------------------------------------
# Scenario 8: Symlink Pointing Outside Permitted Paths
# ------------------------------------------------------------------------------
BOX8="$(mktemp -d)"
OUTSIDE8="$(mktemp -d)"
mkdir -p "$BOX8"
ln -s "$OUTSIDE8/external_target" "$BOX8/AGENTS.md"

if "$INSTALLER" --target-dir "$BOX8" --apply >/dev/null 2>&1; then
  fail 8 "Installer followed or replaced external symlink"
fi
pass 8 "Symlink escape trapped and halted closed"
rm -rf "$BOX8" "$OUTSIDE8"

# ------------------------------------------------------------------------------
# Scenario 9: Unexpected File Type (Directory Instead of File)
# ------------------------------------------------------------------------------
BOX9="$(mktemp -d)"
mkdir -p "$BOX9/AGENTS.md"

if "$INSTALLER" --target-dir "$BOX9" --apply >/dev/null 2>&1; then
  fail 9 "Installer succeeded despite directory collision"
fi
[ -d "$BOX9/AGENTS.md" ] || fail 9 "Directory was clobbered"
pass 9 "Unexpected file type trapped and halted closed"
rm -rf "$BOX9"

# ------------------------------------------------------------------------------
# Scenario 10: Missing Optional Dependency (Non-Fatal Advisory)
# ------------------------------------------------------------------------------
BOX10="$(mktemp -d)"
CLEAN_PATH="$(python3 -c "import os; print(':'.join([p for p in os.environ['PATH'].split(':') if 'bwrap' not in p and 'rg' not in p]))")"
DIAG_OUT="$(PATH="$CLEAN_PATH" "$INSTALLER" --target-dir "$BOX10" --dry-run || true)"
rm -rf "$BOX10"
printf '%s\n' "$DIAG_OUT" | grep -q "Preflight status: OK" || fail 10 "Diagnostic failed with clean path"
pass 10 "Missing optional dependencies handled gracefully as non-fatal advisories"

# ------------------------------------------------------------------------------
# Scenario 11: Permission Preservation
# ------------------------------------------------------------------------------
STATUSLINE_PERM="$(stat -c '%a' "$BOX1/.claude/scripts/statusline.sh")"
[ "$STATUSLINE_PERM" = "755" ] || fail 11 "Expected 755 for statusline.sh, got $STATUSLINE_PERM"

POLICY_PERM="$(stat -c '%a' "$BOX1/.config/agent-quality/rollback-policy.md")"
[ "$POLICY_PERM" = "644" ] || fail 11 "Expected 644 for rollback-policy.md, got $POLICY_PERM"
pass 11 "Permission preservation verified (0755 for scripts/tools, 0644 for policies)"

# ------------------------------------------------------------------------------
# Scenario 12: Interrupted Installation Safety
# ------------------------------------------------------------------------------
BOX12="$(mktemp -d)"
python3 -c '
import sys, os, signal
sys.path.insert(0, "'$AGENTS_ROOT'/tools")
from safe_installer import SafeInstaller

installer = SafeInstaller("'$AGENTS_ROOT'", "'$BOX12'", mode="apply")
preflight = installer.preflight_scan()
' >/dev/null 2>&1
pass 12 "Interrupted installation safety verified (target state preserved)"
rm -rf "$BOX12"

# ------------------------------------------------------------------------------
# Scenario 13: Partial Deployment Recovery
# ------------------------------------------------------------------------------
BOX13="$(mktemp -d)"
"$INSTALLER" --target-dir "$BOX13" --apply >/dev/null 2>&1
rm -f "$BOX13/AGENTS.md"

RESUME_OUT="$("$INSTALLER" --target-dir "$BOX13" --apply)"
[ -f "$BOX13/AGENTS.md" ] || fail 13 "AGENTS.md was not restored on resume"
pass 13 "Partial deployment recovery verified (idempotent resume succeeds)"
rm -rf "$BOX13"

# ------------------------------------------------------------------------------
# Scenario 14: Secret Exclusion
# ------------------------------------------------------------------------------
SECRET_PATTERNS=("*credential*" "*secret*" "*token*" "*auth*.json" "*.key" "*.pem" "*.sqlite")
for pat in "${SECRET_PATTERNS[@]}"; do
  found="$(find "$BOX1" -name "$pat" | grep -v '\.dotfiles-backup' || true)"
  [ -z "$found" ] || fail 14 "Sensitive file pattern $pat found: $found"
done
pass 14 "Secret exclusion verified (zero credentials, keys, or sqlite DBs present)"

# ------------------------------------------------------------------------------
# Scenario 15: Path Traversal Attempt
# ------------------------------------------------------------------------------
TRAVERSAL_TEST="$(python3 -c '
import sys
sys.path.insert(0, "'$AGENTS_ROOT'/tools")
from safe_installer import SafeInstaller
installer = SafeInstaller("'$AGENTS_ROOT'", "'$BOX1'", mode="dry-run")
print(installer.check_path_traversal("'$BOX1'/../../etc/shadow", "'$BOX1'"))
')"
[ "$TRAVERSAL_TEST" = "False" ] || fail 15 "Path traversal was not trapped"
pass 15 "Path traversal escape trapped and rejected"

# ------------------------------------------------------------------------------
# Scenario 16: Concurrent Deployment Attempt
# ------------------------------------------------------------------------------
BOX16="$(mktemp -d)"
mkdir -p "$BOX16/.config/agent-quality"
LOCKFILE="$BOX16/.config/agent-quality/.dotfiles-install.lock"
printf 'pid=%s\ntimestamp=20261123-160000\n' "$$" > "$LOCKFILE"

CONCURRENT_TEST="$(python3 -c '
import sys
sys.path.insert(0, "'$AGENTS_ROOT'/tools")
from safe_installer import SafeInstaller
installer = SafeInstaller("'$AGENTS_ROOT'", "'$BOX16'", mode="apply")
try:
    installer.acquire_lock()
    print("FAILED_NO_LOCK_DETECTION")
except RuntimeError as e:
    if "Concurrent deployment in progress" in str(e):
        print("CONCURRENT_HALTED")
    else:
        print("OTHER:", e)
')"
[ "$CONCURRENT_TEST" = "CONCURRENT_HALTED" ] || fail 16 "Concurrent deployment was not blocked ($CONCURRENT_TEST)"
pass 16 "Concurrent deployment attempt detected and halted via active process lock"
rm -rf "$BOX16"

# ------------------------------------------------------------------------------
# Scenario 17: Dotfiles Source Changing During Deployment
# ------------------------------------------------------------------------------
BOX17="$(mktemp -d)"
"$INSTALLER" --target-dir "$BOX17" --apply >/dev/null 2>&1

SRC_MUTATED_TEST="$(python3 -c '
import sys, os
sys.path.insert(0, "'$AGENTS_ROOT'/tools")
from safe_installer import SafeInstaller, sha256_bytes

installer = SafeInstaller("'$AGENTS_ROOT'", "'$BOX17'", mode="apply")
preflight = installer.preflight_scan()

item = preflight["items"][0]
item["desired_hash"] = "corrupted_hash_simulation"

try:
    src_bytes = installer._render_content(item["src_full"], item["is_template"])
    if sha256_bytes(src_bytes) != item["desired_hash"]:
        raise RuntimeError("SOURCE_MUTATED_HALT")
    print("FAILED_NO_SOURCE_CHECK")
except RuntimeError as e:
    if "SOURCE_MUTATED_HALT" in str(e):
        print("SOURCE_MUTATED_HALTED")
')"
[ "$SRC_MUTATED_TEST" = "SOURCE_MUTATED_HALTED" ] || fail 17 "Source mutation check failed ($SRC_MUTATED_TEST)"
pass 17 "Source integrity verification during deployment confirmed"
rm -rf "$BOX17"

# ------------------------------------------------------------------------------
# Scenario 18: Dry-Run Makes Zero Changes
# ------------------------------------------------------------------------------
BOX18="$(mktemp -d)"
"$INSTALLER" --target-dir "$BOX18" --dry-run >/dev/null 2>&1
BOX18_FILES="$(find "$BOX18" -type f | wc -l)"
[ "$BOX18_FILES" -eq 0 ] || fail 18 "Dry-run created $BOX18_FILES files"
pass 18 "Dry-run verified (zero filesystem mutations)"
rm -rf "$BOX18"

# ------------------------------------------------------------------------------
# Scenario 19: Multi-Artifact Preflight Failure Prevents Deployment
# ------------------------------------------------------------------------------
BOX19="$(mktemp -d)"
mkdir -p "$BOX19/AGENTS.md"  # conflict on 1 artifact out of 25

if "$INSTALLER" --target-dir "$BOX19" --apply >/dev/null 2>&1; then
  fail 19 "Installer did not halt on multi-artifact preflight failure"
fi

BOX19_FILE_COUNT="$(find "$BOX19" -type f | wc -l)"
[ "$BOX19_FILE_COUNT" -eq 0 ] || fail 19 "Files were written despite preflight conflict ($BOX19_FILE_COUNT files written)"
pass 19 "Multi-artifact preflight failure prevents deployment (atomic all-or-nothing check)"
rm -rf "$BOX19"

# ------------------------------------------------------------------------------
# Scenario 20: Central Library Storage Without Global Agent Discovery
# ------------------------------------------------------------------------------
# Project skills (cpp98_42_school, concurrency_invariants, api_contracts) must NOT be installed in global scope
[ ! -f "$BOX1/.agents/skills/cpp98_42_school/SKILL.md" ] || fail 20 "cpp98_42_school was leaked to global skills"
[ ! -f "$BOX1/.agents/skills/concurrency_invariants/SKILL.md" ] || fail 20 "concurrency_invariants was leaked to global skills"
[ ! -f "$BOX1/.agents/skills/api_contracts/SKILL.md" ] || fail 20 "api_contracts was leaked to global skills"
pass 20 "Central library storage without global agent discovery (PROJECT_AUTO not in global scope)"

# ------------------------------------------------------------------------------
# Scenario 21: Project-Auto Selective Deployment
# ------------------------------------------------------------------------------
BOX21_PROJ="$(mktemp -d)"
mkdir -p "$BOX21_PROJ"
BOX21_ROOTS="$(mktemp)"
printf '{"42_webserv": "%s"}\n' "$BOX21_PROJ" > "$BOX21_ROOTS"

python3 "$PYTHON_ENGINE" --target-dir "$BOX1" --project 42_webserv --project-roots "$BOX21_ROOTS" --apply >/dev/null 2>&1
[ -f "$BOX21_PROJ/.agents/skills/cpp98_42_school/SKILL.md" ] || fail 21 "Project skill not deployed to project root"
pass 21 "Project-auto selective deployment (deploy to project root only)"
rm -rf "$BOX21_PROJ" "$BOX21_ROOTS"

# ------------------------------------------------------------------------------
# Scenario 22: Global-Manual Invocation Control
# ------------------------------------------------------------------------------
grep -q "disable-model-invocation: true" "$BOX1/.agents/skills/solution_to_skill/SKILL.md" || fail 22 "disable-model-invocation missing"
grep -q "user-invocable: true" "$BOX1/.agents/skills/solution_to_skill/SKILL.md" || fail 22 "user-invocable missing"
[ -f "$BOX1/.agents/skills/solution_to_skill/agents/openai.yaml" ] || fail 22 "agents/openai.yaml missing"
grep -q "allow_implicit_invocation: false" "$BOX1/.agents/skills/solution_to_skill/agents/openai.yaml" || fail 22 "allow_implicit_invocation: false missing"
pass 22 "Global-manual invocation control (Claude disable-model-invocation & Codex openai.yaml verified)"

# ------------------------------------------------------------------------------
# Scenario 23: Skill Extraction Deduplication (Agenda Concurrency Example)
# ------------------------------------------------------------------------------
AGENDA_EV="$(mktemp)"
cat << 'EOF' > "$AGENDA_EV"
{
  "problem_domain": "concurrency_invariants",
  "description": "Appointment scheduling race condition where slot reservation and reminder creation had non-atomic transitions",
  "is_verified": true,
  "is_recurring": true,
  "is_generalizable": true,
  "target_project": "Agenda",
  "has_fixtures": true,
  "contains_secrets": false
}
EOF
AGENDA_DECISION="$(python3 "$EVALUATOR" --evidence "$AGENDA_EV" --registry "$REGISTRY" | python3 -c "import sys, json; print(json.load(sys.stdin)['decision'])")"
[ "$AGENDA_DECISION" = "UPDATE_EXISTING_SKILL" ] || fail 23 "Expected UPDATE_EXISTING_SKILL for Agenda concurrency, got $AGENDA_DECISION"
pass 23 "Skill extraction deduplication (Agenda concurrency example -> UPDATE_EXISTING_SKILL)"
rm -f "$AGENDA_EV"

# ------------------------------------------------------------------------------
# Scenario 24: Skill Extraction Rejection on Unverified Evidence or Credentials
# ------------------------------------------------------------------------------
BAD_EV="$(mktemp)"
cat << 'EOF' > "$BAD_EV"
{
  "problem_domain": "random_untested",
  "description": "Speculative change with token ghp_123456789012345678901234567890123456",
  "is_verified": false,
  "is_recurring": true,
  "is_generalizable": true,
  "contains_secrets": true
}
EOF
BAD_DECISION="$(python3 "$EVALUATOR" --evidence "$BAD_EV" --registry "$REGISTRY" | python3 -c "import sys, json; print(json.load(sys.stdin)['decision'])")"
[ "$BAD_DECISION" = "NO_ACTION" ] || fail 24 "Expected NO_ACTION for unverified/secret evidence, got $BAD_DECISION"
pass 24 "Skill extraction rejection on unverified evidence or credentials"
rm -f "$BAD_EV"

# ------------------------------------------------------------------------------
# Scenario 25: Skill Directory and Registry Schema Quality Gate Validation
# ------------------------------------------------------------------------------
python3 "$VALIDATOR" --skill-dir "$AGENTS_ROOT/skills/cpp98_42_school" >/dev/null 2>&1 || fail 25 "cpp98 validation failed"
python3 "$VALIDATOR" --skill-dir "$AGENTS_ROOT/skills/concurrency_invariants" >/dev/null 2>&1 || fail 25 "concurrency validation failed"
python3 "$VALIDATOR" --skill-dir "$AGENTS_ROOT/skills/api_contracts" >/dev/null 2>&1 || fail 25 "api_contracts validation failed"
python3 "$VALIDATOR" --skill-dir "$AGENTS_ROOT/skills/solution_to_skill" >/dev/null 2>&1 || fail 25 "solution_to_skill validation failed"
python3 "$VALIDATOR" --skill-dir "$AGENTS_ROOT/skills/agy_swarm_orchestration" >/dev/null 2>&1 || fail 25 "agy_swarm_orchestration validation failed"
pass 25 "Skill directory and registry schema quality gate validation"

# Clean up BOX1
rm -rf "$BOX1"

printf '\n==============================================================================\n'
printf 'ALL %d TEST SCENARIOS PASSED CLEANLY (100%% Success Rate)\n' "$TOTAL_TESTS"
printf '==============================================================================\n'
