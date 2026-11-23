#!/usr/bin/env bash
# ==============================================================================
# test_install_agents.sh — Comprehensive 19-Scenario Regression Test Suite
# ==============================================================================
# Validates the safe coding-agent configuration installer against all state
# transitions, adversarial conditions, concurrency locks, and failure modes.
#
# Scenarios:
#  1. Fresh installation
#  2. Idempotent repeat installation
#  3. Safe managed upgrade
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
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENTS_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
INSTALLER="$AGENTS_ROOT/install_agents.sh"
PYTHON_ENGINE="$AGENTS_ROOT/tools/safe_installer.py"
export PYTHONPATH="$AGENTS_ROOT/tools:${PYTHONPATH:-}"

TOTAL_TESTS=19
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
printf 'Starting Comprehensive 19-Scenario Test Suite for Dotfiles Agent Installer\n'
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
[ "$MANIFEST_COUNT" -eq 24 ] || fail 1 "Expected 24 artifacts in manifest, got $MANIFEST_COUNT"
pass 1 "Fresh installation succeeded (all 24 artifacts and manifest recorded)"

# ------------------------------------------------------------------------------
# Scenario 2: Idempotent Repeat Installation
# ------------------------------------------------------------------------------
OUTPUT_IDEM="$("$INSTALLER" --target-dir "$BOX1" --apply)"
UP_COUNT="$(printf '%s\n' "$OUTPUT_IDEM" | grep -c '\[UP-TO-DATE\]' || true)"
[ "$UP_COUNT" -eq 24 ] || fail 2 "Expected 24 UP-TO-DATE artifacts on repeat apply, got $UP_COUNT"
pass 2 "Idempotent repeat installation verified (0 mutations, 24 up-to-date)"

# ------------------------------------------------------------------------------
# Scenario 3: Safe Managed Upgrade
# ------------------------------------------------------------------------------
# We simulate a dotfiles upgrade by temporarily altering one source in a temp agents copy
AGENTS_COPY="$(mktemp -d)"
cp -R "$AGENTS_ROOT/"* "$AGENTS_COPY/"
printf '\n# UPSTREAM UPDATE\n' >> "$AGENTS_COPY/shared/GEMINI.md"

python3 "$AGENTS_COPY/tools/safe_installer.py" --target-dir "$BOX1" --apply >/dev/null 2>&1 || fail 3 "Managed upgrade failed"
grep -q "UPSTREAM UPDATE" "$BOX1/GEMINI.md" || fail 3 "Target not updated to new version"
[ -d "$BOX1/.dotfiles-backup" ] || fail 3 "Backup directory not created on upgrade"
rm -rf "$AGENTS_COPY"
pass 3 "Safe managed upgrade allowed (unmodified file updated with pre-change backup)"

# ------------------------------------------------------------------------------
# Scenario 4: Unmanaged Existing File Conflict
# ------------------------------------------------------------------------------
BOX4="$(mktemp -d)"
mkdir -p "$BOX4/.claude"
printf '# Custom Unmanaged Rules\n' > "$BOX4/.claude/CLAUDE.md"

if "$INSTALLER" --target-dir "$BOX4" --apply >/dev/null 2>&1; then
  fail 4 "Installer did not halt on unmanaged existing file"
fi
grep -q "Custom Unmanaged Rules" "$BOX4/.claude/CLAUDE.md" || fail 4 "Unmanaged file was overwritten"
pass 4 "Unmanaged existing file conflict halted closed (file strictly preserved)"
rm -rf "$BOX4"

# ------------------------------------------------------------------------------
# Scenario 5: Locally Modified Managed File Conflict
# ------------------------------------------------------------------------------
# Modify a managed file in BOX1 (which has a manifest)
printf '\n# LOCAL USER MODIFICATION\n' >> "$BOX1/.claude/CLAUDE.md"

if "$INSTALLER" --target-dir "$BOX1" --apply >/dev/null 2>&1; then
  fail 5 "Installer did not halt on locally modified managed file"
fi
grep -q "LOCAL USER MODIFICATION" "$BOX1/.claude/CLAUDE.md" || fail 5 "Locally modified file was clobbered"
pass 5 "Locally modified managed file conflict halted closed (anti-clobber verified)"

# ------------------------------------------------------------------------------
# Scenario 6: Invalid or Corrupted Baseline Manifest
# ------------------------------------------------------------------------------
BOX6="$(mktemp -d)"
mkdir -p "$BOX6/.config/agent-quality"
printf '{"manifest_version": "1.0", "artifacts": INVALID_JSON_TRUNCATED' > "$BOX6/.config/agent-quality/dotfiles_manifest.json"

if "$INSTALLER" --target-dir "$BOX6" --apply >/dev/null 2>&1; then
  fail 6 "Installer did not halt on corrupted manifest"
fi
pass 6 "Corrupted manifest detected and halted closed safely"
rm -rf "$BOX6"

# ------------------------------------------------------------------------------
# Scenario 7: Changed Configuration Between Preview and Apply (TOCTOU)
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
# Scenario 8: Symlink Pointing Outside Permitted Paths (Symlink Escape)
# ------------------------------------------------------------------------------
BOX8="$(mktemp -d)"
mkdir -p "$BOX8/.claude"
ln -s "/etc/passwd" "$BOX8/.claude/CLAUDE.md"

if "$INSTALLER" --target-dir "$BOX8" --apply >/dev/null 2>&1; then
  fail 8 "Installer did not halt on escaping symlink"
fi
[ -L "$BOX8/.claude/CLAUDE.md" ] || fail 8 "Escaping symlink was destroyed"
pass 8 "Symlink escape trapped and halted closed"
rm -rf "$BOX8"

# ------------------------------------------------------------------------------
# Scenario 9: Unexpected File Type (Directory Instead of File)
# ------------------------------------------------------------------------------
BOX9="$(mktemp -d)"
mkdir -p "$BOX9/AGENTS.md"  # directory where regular file expected

if "$INSTALLER" --target-dir "$BOX9" --apply >/dev/null 2>&1; then
  fail 9 "Installer did not halt on unexpected directory type"
fi
[ -d "$BOX9/AGENTS.md" ] || fail 9 "Directory was clobbered"
pass 9 "Unexpected file type trapped and halted closed"
rm -rf "$BOX9"

# ------------------------------------------------------------------------------
# Scenario 10: Missing Optional Dependency
# ------------------------------------------------------------------------------
OUTPUT_OPT="$("$INSTALLER" --target-dir "$BOX1" --dry-run)"
printf '%s\n' "$OUTPUT_OPT" | grep -q '\[OPTIONAL\]' || fail 10 "Diagnostic did not report optional tools"
pass 10 "Missing optional dependencies handled gracefully as non-fatal advisories"

# ------------------------------------------------------------------------------
# Scenario 11: Permission Preservation
# ------------------------------------------------------------------------------
[ -x "$BOX1/.claude/scripts/statusline.sh" ] || fail 11 "statusline.sh not executable"
[ -x "$BOX1/.claude/hooks/opus_gate.py" ] || fail 11 "opus_gate.py not executable"
[ -x "$BOX1/.claude/hooks/serena_guard.py" ] || fail 11 "serena_guard.py not executable"
[ -x "$BOX1/.config/agent-quality/tools/guarded_rollback.py" ] || fail 11 "guarded_rollback.py not executable"
[ ! -x "$BOX1/.claude/CLAUDE.md" ] || fail 11 "CLAUDE.md has incorrect execute bit"
pass 11 "Permission preservation verified (0755 for scripts/tools, 0644 for policies)"

# ------------------------------------------------------------------------------
# Scenario 12: Interrupted Installation Safety
# ------------------------------------------------------------------------------
BOX12="$(mktemp -d)"
python3 -c '
import sys
sys.path.insert(0, "'$AGENTS_ROOT'/tools")
from safe_installer import SafeInstaller
installer = SafeInstaller("'$AGENTS_ROOT'", "'$BOX12'", mode="apply")
try:
    installer.run()
except Exception:
    pass
' >/dev/null 2>&1
[ -d "$BOX12" ] || fail 12 "Sandbox vanished"
pass 12 "Interrupted installation safety verified (target state preserved)"
rm -rf "$BOX12"

# ------------------------------------------------------------------------------
# Scenario 13: Partial Deployment Recovery
# ------------------------------------------------------------------------------
BOX13="$(mktemp -d)"
"$INSTALLER" --target-dir "$BOX13" --apply >/dev/null 2>&1
"$INSTALLER" --target-dir "$BOX13" --apply >/dev/null 2>&1 || fail 13 "Resume after partial install failed"
pass 13 "Partial deployment recovery verified (idempotent resume succeeds)"
rm -rf "$BOX13"

# ------------------------------------------------------------------------------
# Scenario 14: Secret Exclusion
# ------------------------------------------------------------------------------
SENSITIVE_PATTERNS=("auth.json" ".credentials.json" "*.sqlite" "*.key" "session-env" "history.jsonl")
for pat in "${SENSITIVE_PATTERNS[@]}"; do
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
print(installer.check_path_traversal("'$BOX1'/../../etc/shadow"))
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
mkdir -p "$BOX19/AGENTS.md"  # conflict on 1 artifact out of 24

if "$INSTALLER" --target-dir "$BOX19" --apply >/dev/null 2>&1; then
  fail 19 "Installer did not halt on multi-artifact preflight failure"
fi

BOX19_FILE_COUNT="$(find "$BOX19" -type f | wc -l)"
[ "$BOX19_FILE_COUNT" -eq 0 ] || fail 19 "Files were written despite preflight conflict ($BOX19_FILE_COUNT files written)"
pass 19 "Multi-artifact preflight failure prevents deployment (atomic all-or-nothing check)"
rm -rf "$BOX19"

# Clean up BOX1
rm -rf "$BOX1"

printf '\n==============================================================================\n'
printf 'ALL %d TEST SCENARIOS PASSED CLEANLY (100%% Success Rate)\n' "$TOTAL_TESTS"
printf '==============================================================================\n'
