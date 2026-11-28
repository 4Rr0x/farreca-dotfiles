#!/usr/bin/env python3
"""Offline tests for Claude telemetry_hook.py and telemetry_ctl.py (HT-2)."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

AGENTS_ROOT = Path(__file__).resolve().parents[1]
HOOK_PY = AGENTS_ROOT / "claude" / "hooks" / "telemetry_hook.py"
CTL_PY = AGENTS_ROOT / "tools" / "telemetry_ctl.py"


class TelemetryDotfilesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        (self.home / ".claude" / "hooks").mkdir(parents=True)
        self.settings_path = self.home / ".claude" / "settings.json"
        self.initial_settings = {
            "model": "sonnet",
            "env": {"DO_NOT_TRACK": "1"},
            "hooks": {
                "TaskCompleted": [
                    {"hooks": [{"type": "command", "command": "/usr/bin/python3 -I /x/evidence_hook.py", "timeout": 30}]}
                ],
                "PreToolUse": [
                    {"matcher": "Agent", "hooks": [{"type": "command", "command": "/bin/sh -c '/usr/bin/python3 -I /x/opus_gate.py || exit 2'", "timeout": 10, "onFailure": "block"}]},
                    {"matcher": "mcp__serena__.*", "hooks": [{"type": "command", "command": "/bin/sh -c '/usr/bin/python3 -I /x/serena_guard.py || exit 2'", "timeout": 20, "onFailure": "block"}]},
                ],
            },
        }
        self.settings_path.write_text(json.dumps(self.initial_settings, indent=2), encoding="utf-8")

    def test_hook_is_silent_fail_open_and_redacts_secrets(self):
        log_path = self.home / ".local" / "state" / "harness2" / "hook_events.jsonl"
        env = {
            **os.environ,
            "HOME": str(self.home),
            "XDG_STATE_HOME": str(self.home / ".local" / "state"),
            "HARNESS2_TELEMETRY_HOOK_LOG": str(log_path),
            "HARNESS2_TELEMETRY_AUTO_SYNC": "0",
        }
        # 1. Valid PostToolUse with secret in tool_input (must NEVER be persisted!)
        payload = {
            "hook_event_name": "PostToolUse",
            "session_id": "s-1",
            "tool_name": "REPL",
            "tool_use_id": "toolu_cc_99",
            "cwd": "/tmp/myproj",
            "permission_mode": "dontAsk",
            "tool_input": {"code": "API_KEY=sk-ant-secret1234567890abcdef"},
            "tool_response": "SENSITIVE_OUTPUT",
            "prompt": "SENSITIVE_PROMPT",
        }
        p = subprocess.run(
            ["/usr/bin/python3", "-I", str(HOOK_PY)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
        )
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout, "")
        self.assertEqual(p.stderr, "")
        text = log_path.read_text(encoding="utf-8")
        self.assertNotIn("sk-ant-", text)
        self.assertNotIn("SENSITIVE_OUTPUT", text)
        self.assertNotIn("SENSITIVE_PROMPT", text)
        rec = json.loads(text.strip())
        self.assertTrue(rec["is_nested"])
        self.assertEqual(rec["tool_name"], "REPL")
        self.assertEqual(stat.S_IMODE(log_path.stat().st_mode), 0o600)

        # 2. Failure isolation: garbage stdin & unwritable log path must STILL exit 0 cleanly
        bad_env = {**env, "HARNESS2_TELEMETRY_HOOK_LOG": "/proc/1/cannot_write/hook.jsonl"}
        p_bad = subprocess.run(
            ["/usr/bin/python3", "-I", str(HOOK_PY)],
            input="{malformed json",
            text=True,
            capture_output=True,
            env=bad_env,
        )
        self.assertEqual(p_bad.returncode, 0)
        self.assertEqual(p_bad.stdout, "")
        self.assertEqual(p_bad.stderr, "")

    def test_ctl_enable_disable_preserves_existing_hooks_and_rollback(self):
        before_sha = hashlib.sha256(self.settings_path.read_bytes()).hexdigest()

        # Dry-run makes zero changes
        dry = subprocess.run(
            [sys.executable, str(CTL_PY), "--home", str(self.home), "--json", "enable"],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertFalse(json.loads(dry.stdout)["apply"])
        self.assertEqual(hashlib.sha256(self.settings_path.read_bytes()).hexdigest(), before_sha)

        # Apply enable
        en = subprocess.run(
            [sys.executable, str(CTL_PY), "--home", str(self.home), "--json", "enable", "--apply"],
            text=True,
            capture_output=True,
            check=True,
        )
        en_res = json.loads(en.stdout)
        self.assertTrue(en_res["changed"])
        self.assertIsNotNone(en_res["backup_path"])
        cfg = json.loads(self.settings_path.read_text(encoding="utf-8"))
        # Existing TaskCompleted & PreToolUse must remain identical!
        self.assertEqual(cfg["hooks"]["TaskCompleted"], self.initial_settings["hooks"]["TaskCompleted"])
        self.assertEqual(cfg["hooks"]["PreToolUse"], self.initial_settings["hooks"]["PreToolUse"])
        for ev in ("SessionStart", "UserPromptSubmit", "SubagentStart", "SubagentStop", "PostToolUse", "Stop", "SessionEnd"):
            self.assertIn(ev, cfg["hooks"])

        # Apply disable restores exact original hook set
        dis = subprocess.run(
            [sys.executable, str(CTL_PY), "--home", str(self.home), "--json", "disable", "--apply"],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertTrue(json.loads(dis.stdout)["changed"])
        cfg2 = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(cfg2["hooks"], self.initial_settings["hooks"])


if __name__ == "__main__":
    unittest.main()
