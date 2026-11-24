#!/usr/bin/env bash
# Deterministic unit tests for agy-role launcher and readonly_guard.py hook.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENTS_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
LAUNCHER="$AGENTS_ROOT/agy/bin/agy-role"
GUARD="$AGENTS_ROOT/agy/hooks/readonly_guard.py"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

MOCK_AGY="$TMP/mock-agy"
cat << 'EOF' > "$MOCK_AGY"
#!/usr/bin/env python3
import json, os, sys
print(json.dumps({"role_env": os.environ.get("AGY_ROLE", ""), "argv": sys.argv[1:]}))
EOF
chmod +x "$MOCK_AGY"

export AGY_BIN="$MOCK_AGY"
PASSED=0
pass() { PASSED=$((PASSED + 1)); printf '[PASS] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1" >&2; exit 1; }

# 1. Verify all 5 roles map to exact Hydrogen models & effort levels
check_role() {
  local role="$1" effort="$2"
  local out
  out="$("$LAUNCHER" "$role" -p "hello" --output-format json)"
  python3 - "$out" "$role" "$effort" << 'PY'
import json, sys
d = json.loads(sys.argv[1])
role, effort = sys.argv[2], sys.argv[3]
argv = d["argv"]
assert d["role_env"] == role, f"AGY_ROLE mismatch: {d}"
assert argv[:6] == ["--agent", role, "--model", f"gemini-4-hydrogen-{effort}", "--effort", effort], f"bad prefix: {argv}"
assert "-p" in argv and "hello" in argv and "--output-format" in argv and "json" in argv, f"args lost: {argv}"
if role in ("researcher", "reviewer"):
    assert "--settings" in argv, f"missing --settings for {role}: {argv}"
    s = json.loads(argv[argv.index("--settings") + 1])
    deny = s["permissions"]["deny"]
    assert "write_file(*)" in deny and "edit_file(*)" in deny and "mcp(serena/create_text_file)" in deny, f"missing deny rules: {deny}"
PY
  pass "Role '$role' -> gemini-4-hydrogen-$effort / --effort $effort + arg forwarding"
}

check_role researcher low
check_role implementer-lite medium
check_role implementer high
check_role planner xhigh
check_role reviewer xhigh

# 2. Unknown role fails closed
if "$LAUNCHER" bogus-role -p "hi" >/dev/null 2>&1; then
  fail "Unknown role should fail closed"
fi
pass "Unknown role rejected (fail-closed)"

# 3. Conflicting -/-- model / effort / agent flags fail closed
for bad in "--model claude-sonnet-4-6" "-model claude-sonnet-4-6" "--model=gemini-3.8-flash-low" "-model=foo" "--effort low" "-effort max" "--effort=max" "--agent planner" "-agent=planner"; do
  # shellcheck disable=SC2086
  if "$LAUNCHER" implementer $bad -p "hi" >/dev/null 2>&1; then
    fail "Conflicting flag '$bad' was not rejected"
  fi
done
pass "Conflicting -/-- model, effort, and agent flags rejected"

# 4. Prompt values resembling flags work via -p/-i, while positional args after '--' fail closed (matching AGY 1.5.16)
OUT_PROMPT="$("$LAUNCHER" implementer -p "--model")"
python3 - "$OUT_PROMPT" << 'PY'
import json, sys
argv = json.loads(sys.argv[1])["argv"]
idx = argv.index("-p")
assert argv[idx:idx+2] == ["-p", "--model"], argv
PY
if "$LAUNCHER" implementer -p "ok" -- --model literal-arg >/dev/null 2>&1; then
  fail "Positional arguments after '--' should fail closed"
fi
pass "Flag-like prompt preserved via -p and positional args after '--' rejected"

# 5. Caller --settings on read-only role preserves mandatory deny rules
OUT_MERGE="$("$LAUNCHER" researcher --settings '{"colorScheme":"light","permissions":{"deny":["command(curl)"]}}' -p "hi")"
python3 - "$OUT_MERGE" << 'PY'
import json, sys
argv = json.loads(sys.argv[1])["argv"]
s = json.loads(argv[argv.index("--settings") + 1])
assert s["colorScheme"] == "light"
assert "command(curl)" in s["permissions"]["deny"]
assert "write_file(*)" in s["permissions"]["deny"]
assert "edit_file(*)" in s["permissions"]["deny"]
assert "mcp(serena/create_text_file)" in s["permissions"]["deny"]
PY
pass "Caller --settings merged safely with read-only permissions.deny"

# 6. readonly_guard.py deterministic unit tests (with isolated conversation DB)
python3 - "$GUARD" "$TMP" << 'PY'
import json, os, shlex, sqlite3, subprocess, sys

guard, tmp = sys.argv[1], sys.argv[2]
db = os.path.join(tmp, "conv.db")
con = sqlite3.connect(db)
con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, agent_name TEXT NOT NULL DEFAULT '')")
for r in ("researcher", "planner", "reviewer", "implementer"):
    con.execute("INSERT INTO conversation_summaries VALUES (?, ?)", (f"cid-{r}", r))
con.commit()
con.close()

def call(role, tool, args):
    env = dict(os.environ, AGY_ROLE=role, AGY_CONV_DB=db)
    payload = {"conversationId": f"cid-{role}", "toolCall": {"name": tool, "args": args}}
    p = subprocess.run(["/usr/bin/python3", "-I", guard], input=json.dumps(payload),
                       text=True, capture_output=True, env=env, check=True)
    return p.stdout.strip()

# Non-read-only role passes through with empty stdout
assert call("implementer", "write_file", {"Path": "/tmp/x"}) == ""
assert call("implementer", "run_command", {"CommandLine": "rm -rf /tmp/x"}) == ""

for ro in ("researcher", "planner", "reviewer"):
    assert call(ro, "read_file", {"Path": "/tmp/x"}) == ""
    for safe_cmd in ("git status", "git diff HEAD~1 | head -n 20", 'graphify query "auth"'):
        out = json.loads(call(ro, "run_command", {"CommandLine": safe_cmd}))
        assert out["decision"] == "allow" and "landlock" in out["overwrite"]["CommandLine"], out
    assert call(ro, "call_mcp_tool", {"ServerName": "serena", "ToolName": "find_symbol", "Arguments": {}}) == ""

    for bad_cmd in [
        "touch /tmp/x",
        "echo hi > /tmp/x",
        "python3 -c 'open(\"/tmp/x\",\"w\")'",
        "git status && rm -f /tmp/x",
        "sh -c 'ls'",
        "$(touch /tmp/x)",
        "./graphify query auth",
    ]:
        out = json.loads(call(ro, "run_command", {"CommandLine": bad_cmd}))
        assert out["decision"] == "deny", f"{ro} allowed {bad_cmd!r}: {out}"

    for bad_mcp in ["create_text_file", "replace_content", "replace_in_files", "execute_shell_command", "write_memory", "rename_symbol", "activate_project"]:
        out = json.loads(call(ro, "call_mcp_tool", {"ServerName": "serena", "ToolName": bad_mcp, "Arguments": {}}))
        assert out["decision"] == "deny", f"{ro} allowed serena/{bad_mcp}: {out}"

    for bad_tool in ["write_file", "edit_file", "invoke_subagent", "swarm"]:
        out = json.loads(call(ro, bad_tool, {}))
        assert out["decision"] == "deny", f"{ro} allowed {bad_tool}: {out}"

print("readonly_guard unit checks passed")
PY
pass "readonly_guard.py fail-closed allowlist/denylist + confined overwrite verified"

printf '\nALL %d LAUNCHER & GUARD TESTS PASSED\n' "$PASSED"
