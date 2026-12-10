#!/usr/bin/env python3
"""Adversarial regression suite for AGY multi-account / full Gemini 4 routing,
read-only enforcement, profile linking, and passive Harness2 telemetry.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENTS_ROOT = REPO_ROOT / "agents"
LAUNCHER = AGENTS_ROOT / "agy" / "bin" / "agy-role"
PROFILE_LINK = AGENTS_ROOT / "agy" / "bin" / "agy-profile-link"
GUARD = AGENTS_ROOT / "agy" / "hooks" / "readonly_guard.py"
TELEMETRY_HOOK = AGENTS_ROOT / "agy" / "hooks" / "telemetry_hook.py"
AGENTS_DIR = AGENTS_ROOT / "agy" / "agents"

FULL_GEMINI_4_EXPECTED = {
    "orchestrator": ("orchestrator", "gemini-4-neon-high", "high", True),
    "orchestrator-escalation": ("orchestrator-escalation", "gemini-4-neon-xhigh", "xhigh", True),
    "architect": ("architect", "gemini-4-carbon-high", "high", True),
    "researcher": ("researcher", "gemini-4-hydrogen-low", "low", True),
    "implementer-lite": ("implementer-lite", "gemini-4-hydrogen-medium", "medium", False),
    "implementer": ("implementer", "gemini-4-hydrogen-high", "high", False),
    "implementer-complex": ("implementer-complex", "gemini-4-hydrogen-xhigh", "xhigh", False),
    "tester": ("tester", "gemini-4-hydrogen-medium", "medium", False),
    "swarm-verifier": ("swarm-verifier", "gemini-4-carbon-high", "high", True),
    "reviewer": ("reviewer", "gemini-4-carbon-high", "high", True),
    "auditor": ("auditor", "gemini-4-carbon-high", "high", True),
    "auditor-argon": ("auditor-argon", "gemini-4-argon-high", "high", True),
    "architect-argon": ("architect-argon", "gemini-4-argon-high", "high", True),
    "audit-escalation": ("audit-escalation", "gemini-4-neon-xhigh", "xhigh", True),
    "planner": ("planner", "gemini-4-neon-high", "high", True),
    "orchestrator-neon": ("orchestrator", "gemini-pro-orchestrator-neon", None, True),
    "orchestrator-carbon": ("orchestrator", "gemini-pro-orchestrator", None, True),
}

HYDROGEN_ONLY_EXPECTED = {
    "researcher": ("researcher", "gemini-4-hydrogen-low", "low", True),
    "implementer-lite": ("implementer-lite", "gemini-4-hydrogen-medium", "medium", False),
    "implementer": ("implementer", "gemini-4-hydrogen-high", "high", False),
    "planner": ("planner", "gemini-4-hydrogen-xhigh", "xhigh", True),
    "reviewer": ("reviewer", "gemini-4-hydrogen-xhigh", "xhigh", True),
}


class TestAgyMultiModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="agy_mm_")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.mock_agy = self.root / "mock-agy"
        self.mock_agy.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "print(json.dumps({\n"
            "  'argv': sys.argv[1:],\n"
            "  'env': {k: os.environ.get(k) for k in ('AGY_ROLE','AGY_REQUESTED_ROLE','AGY_REQUESTED_MODEL','AGY_REQUESTED_EFFORT','AGY_ACCOUNT_CLASS','AGY_ACCOUNT_ID')}\n"
            "}))\n",
            encoding="utf-8",
        )
        os.chmod(self.mock_agy, 0o755)

        self.h_home = self.root / "hydrogen-home"
        self.h_home.mkdir()
        self.f_home = self.root / "full-home"
        (self.f_home / ".gemini" / "config").mkdir(parents=True)
        (self.f_home / ".gemini" / "config" / "account_profile.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "account_id": "agy01",
                    "account_class": "full-gemini-4",
                    "default_model": "Gemini 4 Neon (High)",
                    "allowed_models": [
                        "gemini-4-neon-low",
                        "gemini-4-neon-medium",
                        "gemini-4-neon-high",
                        "gemini-4-neon-xhigh",
                        "gemini-4-carbon-low",
                        "gemini-4-carbon-medium",
                        "gemini-4-carbon-high",
                        "gemini-4-hydrogen-low",
                        "gemini-4-hydrogen-medium",
                        "gemini-4-hydrogen-high",
                        "gemini-4-hydrogen-xhigh",
                        "gemini-pro-orchestrator-neon",
                        "gemini-pro-orchestrator",
                    ],
                    "temporary_models": {
                        "gemini-4-argon-high": {
                            "status": "temporary_optional",
                            "retires_on": "2026-11-30",
                            "replacement": "gemini-4-carbon-high",
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def _run_role(self, home: Path, args: list[str], extra_env: dict[str, str] | None = None):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("AGY_")
        }
        env["HOME"] = str(home)
        env["AGY_BIN"] = str(self.mock_agy)
        if extra_env:
            env.update(extra_env)
        return subprocess.run([str(LAUNCHER)] + args, env=env, text=True, capture_output=True)

    def test_01_full_gemini_4_routing_matrix(self):
        for role, (agent, model, effort, restricted) in FULL_GEMINI_4_EXPECTED.items():
            p = self._run_role(self.f_home, [role, "-p", "check"])
            self.assertEqual(p.returncode, 0, f"{role} failed: {p.stderr}")
            data = json.loads(p.stdout)
            argv = data["argv"]
            if effort:
                self.assertEqual(argv[:6], ["--agent", agent, "--model", model, "--effort", effort])
            else:
                self.assertEqual(argv[:4], ["--agent", agent, "--model", model])
                self.assertNotIn("--effort", argv)
            self.assertEqual(data["env"]["AGY_ROLE"], agent)
            self.assertEqual(data["env"]["AGY_REQUESTED_ROLE"], role)
            self.assertEqual(data["env"]["AGY_REQUESTED_MODEL"], model)
            self.assertEqual(data["env"]["AGY_ACCOUNT_CLASS"], "full-gemini-4")
            self.assertEqual(data["env"]["AGY_ACCOUNT_ID"], "agy01")
            settings = json.loads(argv[argv.index("--settings") + 1])
            deny = settings["permissions"]["deny"]
            self.assertIn("invoke_subagent(*)", deny)
            if restricted:
                self.assertIn("write_file(*)", deny)
                self.assertIn("edit_file(*)", deny)
            else:
                self.assertNotIn("write_file(*)", deny)

    def test_02_hydrogen_only_isolation_and_no_silent_substitution(self):
        for role, (agent, model, effort, _) in HYDROGEN_ONLY_EXPECTED.items():
            p = self._run_role(self.h_home, [role, "-p", "check"])
            self.assertEqual(p.returncode, 0, f"hydrogen {role} failed: {p.stderr}")
            data = json.loads(p.stdout)
            self.assertEqual(data["argv"][:6], ["--agent", agent, "--model", model, "--effort", effort])
            self.assertEqual(data["env"]["AGY_ACCOUNT_CLASS"], "hydrogen-only")

        # Full-only roles and Argon MUST fail closed on hydrogen-only accounts
        for forbidden in (
            "orchestrator",
            "orchestrator-escalation",
            "architect",
            "architect-argon",
            "implementer-complex",
            "tester",
            "swarm-verifier",
            "auditor",
            "auditor-argon",
            "audit-escalation",
            "orchestrator-neon",
            "orchestrator-carbon",
            "argon",
        ):
            p = self._run_role(self.h_home, [forbidden, "-p", "check"])
            self.assertNotEqual(p.returncode, 0, f"hydrogen-only unexpectedly allowed {forbidden}")

        # Temporary Argon roles emit retirement warning and fail closed if Argon is removed
        p_arg_ok = self._run_role(self.f_home, ["auditor-argon", "-p", "check"])
        self.assertEqual(p_arg_ok.returncode, 0, p_arg_ok.stderr)
        self.assertIn("2026-11-30", p_arg_ok.stderr)

        no_argon_profile = self.root / "no-argon-profile.json"
        no_argon_profile.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "account_id": "agy01",
                    "account_class": "full-gemini-4",
                    "allowed_models": ["gemini-4-carbon-high"],
                    "temporary_models": {},
                }
            ),
            encoding="utf-8",
        )
        p_arg_fail = self._run_role(
            self.f_home,
            ["auditor-argon", "-p", "check"],
            extra_env={"AGY_PROFILE_CONFIG": str(no_argon_profile)},
        )
        self.assertNotEqual(p_arg_fail.returncode, 0)
        self.assertIn("No silent model substitution", p_arg_fail.stderr)

        # Env spoofing without account_profile.json must fail closed
        p_spoof = self._run_role(
            self.h_home,
            ["orchestrator", "-p", "check"],
            extra_env={"AGY_ACCOUNT_CLASS": "full-gemini-4"},
        )
        self.assertNotEqual(p_spoof.returncode, 0)

        # Argon excluded from standard roles even on full-gemini-4
        p_argon = self._run_role(self.f_home, ["argon", "-p", "check"])
        self.assertNotEqual(p_argon.returncode, 0)

        # Model removed from allowed_models fails closed without silent substitution
        bad_profile = self.root / "restricted-profile.json"
        bad_profile.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "account_id": "agy01",
                    "account_class": "full-gemini-4",
                    "allowed_models": ["gemini-4-hydrogen-high"],
                }
            ),
            encoding="utf-8",
        )
        p_missing = self._run_role(
            self.f_home,
            ["auditor", "-p", "check"],
            extra_env={"AGY_PROFILE_CONFIG": str(bad_profile)},
        )
        self.assertNotEqual(p_missing.returncode, 0)
        self.assertIn("No silent model substitution", p_missing.stderr)

    def test_03_all_new_agent_definitions_disable_native_subagents(self):
        for role in (
            "orchestrator",
            "orchestrator-escalation",
            "architect",
            "implementer-complex",
            "tester",
            "swarm-verifier",
            "auditor",
            "audit-escalation",
        ):
            agent_md = AGENTS_DIR / role / "agent.md"
            self.assertTrue(agent_md.is_file(), f"missing {agent_md}")
            text = agent_md.read_text(encoding="utf-8")
            m = re.match(r"^---\n(.*?)\n---\n", text, flags=re.DOTALL)
            self.assertIsNotNone(m)
            fm = m.group(1)
            self.assertRegex(fm, r"(?m)^subagent:\s*false\s*$")
            self.assertRegex(fm, r"(?m)^mainAgent:\s*true\s*$")
            self.assertRegex(fm, r"(?m)^model:\s*inherit\s*$")
            self.assertRegex(fm, r"(?m)^commandExecutionPolicy:\s*sandbox\s*$")
            tools_found = re.findall(r"(?m)^\s*-\s*([A-Za-z0-9_]+)\s*$", fm)
            for forbidden in ("invoke_subagent", "define_subagent", "manage_subagents", "run_workflow", "swarm"):
                self.assertNotIn(forbidden, tools_found)

        # Argon is retired (2026-11-30): its role definitions are no longer shipped
        for gone in ("architect-argon", "auditor-argon"):
            self.assertFalse((AGENTS_DIR / gone).exists(), gone)

        # Verify global Swarm orchestration skill exists with manual invocation guard
        swarm_skill = AGENTS_ROOT / "skills" / "agy_swarm_orchestration" / "SKILL.md"
        self.assertTrue(swarm_skill.is_file())
        stext = swarm_skill.read_text(encoding="utf-8")
        self.assertIn("disable-model-invocation: true", stext)
        self.assertIn("workspace:\"share\"", stext)
        self.assertIn("PASS | PARTIAL | FAIL", stext)

    def test_04_readonly_guard_covers_new_roles_and_isolated_home(self):
        db = self.root / "conv.db"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, agent_name TEXT NOT NULL DEFAULT '')")
        for r in (
            "orchestrator",
            "orchestrator-escalation",
            "architect",
            "architect-argon",
            "swarm-verifier",
            "auditor",
            "auditor-argon",
            "audit-escalation",
            "implementer-complex",
            "tester",
        ):
            con.execute("INSERT INTO conversation_summaries VALUES (?, ?)", (f"cid-{r}", r))
        con.commit()
        con.close()

        for ro in (
            "orchestrator",
            "orchestrator-escalation",
            "architect",
            "architect-argon",
            "swarm-verifier",
            "auditor",
            "auditor-argon",
            "audit-escalation",
        ):
            for bad_tool in ("write_file", "edit_file", "invoke_subagent", "swarm"):
                p = subprocess.run(
                    ["/usr/bin/python3", "-I", str(GUARD)],
                    input=json.dumps({"conversationId": f"cid-{ro}", "toolCall": {"name": bad_tool, "args": {}}}),
                    text=True,
                    capture_output=True,
                    env={**os.environ, "HOME": str(self.f_home), "AGY_ROLE": ro, "AGY_CONV_DB": str(db)},
                    check=True,
                )
                self.assertEqual(json.loads(p.stdout)["decision"], "deny")

        # implementer-complex & tester pass through unrestricted
        for wr in ("implementer-complex", "tester"):
            p_ok = subprocess.run(
                ["/usr/bin/python3", "-I", str(GUARD)],
                input=json.dumps({"conversationId": f"cid-{wr}", "toolCall": {"name": "write_file", "args": {}}}),
                text=True,
                capture_output=True,
                env={**os.environ, "HOME": str(self.f_home), "AGY_ROLE": wr, "AGY_CONV_DB": str(db)},
                check=True,
            )
            self.assertEqual(p_ok.stdout.strip(), "")

    def test_04b_readonly_guard_swarm_worker_verification_and_spoof_rejection(self):
        agy_dir = self.root / "swarm_agy"
        agy_dir.mkdir()
        db = agy_dir / "conversation_summaries.db"
        con = sqlite3.connect(db)
        con.execute(
            "CREATE TABLE conversation_summaries "
            "(conversation_id TEXT PRIMARY KEY, agent_name TEXT NOT NULL DEFAULT '', parent_conversation_id TEXT NOT NULL DEFAULT '')"
        )
        con.execute("INSERT INTO conversation_summaries VALUES ('cid-coord', '', '')")
        con.execute("INSERT INTO conversation_summaries VALUES ('cid-impl', 'implementer-1', 'cid-coord')")
        con.execute("INSERT INTO conversation_summaries VALUES ('cid-wa', 'worker-a', 'cid-coord')")
        con.execute("INSERT INTO conversation_summaries VALUES ('cid-sv', 'swarm-verifier', 'cid-coord')")
        con.execute("INSERT INTO conversation_summaries VALUES ('cid-spoof', 'implementer-1', '')")
        con.execute("INSERT INTO conversation_summaries VALUES ('cid-unreg', 'rogue-worker', 'cid-coord')")
        con.commit()
        con.close()

        swarm_dir = agy_dir / "brain" / "cid-coord" / ".system_generated" / "swarm"
        swarm_dir.mkdir(parents=True)
        (swarm_dir / "members.json").write_text(
            json.dumps(
                {
                    "title": "Test Swarm",
                    "members": {
                        "coordinator": {"conversation_id": "cid-coord", "role": "coordinator", "killed": False},
                        "implementer-1": {"conversation_id": "cid-impl", "role": "worker", "killed": False, "desired_model": "gemini-4-hydrogen-medium"},
                        "worker-a": {"conversation_id": "cid-wa", "role": "worker", "killed": False, "desired_model": "gemini-4-hydrogen-medium"},
                        "swarm-verifier": {"conversation_id": "cid-sv", "role": "worker", "killed": False, "desired_model": "gemini-4-carbon-high"},
                    },
                }
            ),
            encoding="utf-8",
        )

        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("AGY_")}
        clean_env["AGY_CONV_DB"] = str(db)

        # Verified supported write-enabled Swarm worker (implementer-1) passes through on read/write but denies swarm
        p_impl = subprocess.run(
            ["/usr/bin/python3", "-I", str(GUARD)],
            input=json.dumps({"conversationId": "cid-impl", "toolCall": {"name": "read_file", "args": {}}}),
            text=True, capture_output=True, env=clean_env, check=True,
        )
        self.assertEqual(p_impl.stdout.strip(), "")
        p_impl_nested = subprocess.run(
            ["/usr/bin/python3", "-I", str(GUARD)],
            input=json.dumps({"conversationId": "cid-impl", "toolCall": {"name": "swarm", "args": {"action": "add", "name": "implementer-2"}}}),
            text=True, capture_output=True, env=clean_env, check=True,
        )
        self.assertEqual(json.loads(p_impl_nested.stdout)["decision"], "deny")

        # Unknown Swarm worker name ('worker-a') MUST fail closed even when present in members.json (F-SEC-01)
        p_wa = subprocess.run(
            ["/usr/bin/python3", "-I", str(GUARD)],
            input=json.dumps({"conversationId": "cid-wa", "toolCall": {"name": "read_file", "args": {}}}),
            text=True, capture_output=True, env=clean_env, check=True,
        )
        self.assertEqual(json.loads(p_wa.stdout)["decision"], "deny")

        # Verified read-only Swarm verifier allows post_message/read_board but STILL denies write_file
        p_sv_board = subprocess.run(
            ["/usr/bin/python3", "-I", str(GUARD)],
            input=json.dumps({"conversationId": "cid-sv", "toolCall": {"name": "post_message", "args": {}}}),
            text=True, capture_output=True, env=clean_env, check=True,
        )
        self.assertEqual(p_sv_board.stdout.strip(), "")
        p_sv_write = subprocess.run(
            ["/usr/bin/python3", "-I", str(GUARD)],
            input=json.dumps({"conversationId": "cid-sv", "toolCall": {"name": "write_file", "args": {}}}),
            text=True, capture_output=True, env=clean_env, check=True,
        )
        self.assertEqual(json.loads(p_sv_write.stdout)["decision"], "deny")

        # Unparented spoof and unregistered child still fail closed
        for bad_cid in ("cid-spoof", "cid-unreg"):
            p_bad = subprocess.run(
                ["/usr/bin/python3", "-I", str(GUARD)],
                input=json.dumps({"conversationId": bad_cid, "toolCall": {"name": "read_file", "args": {}}}),
                text=True, capture_output=True, env=clean_env, check=True,
            )
            self.assertEqual(json.loads(p_bad.stdout)["decision"], "deny")

    def test_05_agy_telemetry_hook_passive_failopen_and_redacted(self):
        log_path = self.root / "state" / "hook_events.jsonl"
        env = {
            **os.environ,
            "HOME": str(self.f_home),
            "AGY_ACCOUNT_ID": "agy01",
            "AGY_ACCOUNT_CLASS": "full-gemini-4",
            "AGY_ROLE": "auditor",
            "AGY_REQUESTED_ROLE": "auditor",
            "AGY_REQUESTED_MODEL": "gemini-4-carbon-high",
            "AGY_REQUESTED_EFFORT": "high",
            "AGY_VERDICT": "PASS",
            "HARNESS2_TELEMETRY_HOOK_LOG": str(log_path),
            "HARNESS2_TELEMETRY_AUTO_SYNC": "0",
        }
        payload = {
            "hookEventName": "PostToolUse",
            "conversationId": "conv-audit-1",
            "modelName": "gemini-4-carbon-high",
            "cwd": "/work/Agenda",
            "lastUserInput": "SECRET_USER_PROMPT_DO_NOT_LOG",
            "toolCall": {
                "id": "call-1",
                "name": "read_file",
                "args": {"Path": "/secret/token=AQ.SUPERSECRET"},
            },
        }
        p = subprocess.run(
            ["/usr/bin/python3", "-I", str(TELEMETRY_HOOK)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
        )
        self.assertEqual(p.returncode, 0)
        self.assertEqual(json.loads(p.stdout), {})
        raw = log_path.read_text(encoding="utf-8")
        self.assertNotIn("SECRET_USER_PROMPT", raw)
        self.assertNotIn("SUPERSECRET", raw)
        self.assertNotIn("agy01", raw)  # Must be anonymized!
        rec = json.loads(raw.strip())
        self.assertEqual(rec["platform"], "agy")
        self.assertTrue(rec["account_id_hash"].startswith("acct:"))
        self.assertEqual(rec["account_class"], "full-gemini-4")
        self.assertEqual(rec["requested_model"], "gemini-4-carbon-high")
        self.assertEqual(rec["actual_model"], "gemini-4-carbon-high")
        self.assertEqual(rec["reasoning_effort"], "high")
        self.assertEqual(rec["agent_type"], "auditor")
        self.assertEqual(rec["event_category"], "audit")
        self.assertEqual(rec["audit_verdict"], "PASS")
        self.assertEqual(stat.S_IMODE(log_path.stat().st_mode), 0o600)

        # Malformed stdin + unwritable path still exits 0 cleanly
        p_bad = subprocess.run(
            ["/usr/bin/python3", "-I", str(TELEMETRY_HOOK)],
            input="{broken",
            text=True,
            capture_output=True,
            env={**env, "HARNESS2_TELEMETRY_HOOK_LOG": "/proc/1/denied/h.jsonl"},
        )
        self.assertEqual(p_bad.returncode, 0)
        self.assertEqual(json.loads(p_bad.stdout), {})

    def test_06_profile_link_dry_run_apply_and_idempotency(self):
        real_h = self.root / "real_home"
        prof_h = self.root / "prof_home"
        for d in (
            real_h / ".gemini" / "config" / "agents",
            real_h / ".gemini" / "config" / "hooks",
            real_h / ".gemini" / "config" / "bin",
            real_h / ".config" / "agent-quality" / "tools",
            real_h / ".agents" / "skills",
            prof_h / ".gemini" / "antigravity-cli",
        ):
            d.mkdir(parents=True, exist_ok=True)
        (real_h / ".gemini" / "config" / "hooks.json").write_text("{}", encoding="utf-8")
        (real_h / ".config" / "agent-quality" / "engineering-policy.md").write_text("# ep\n", encoding="utf-8")
        (real_h / ".config" / "agent-quality" / "rollback-policy.md").write_text("# rp\n", encoding="utf-8")
        (prof_h / ".gemini" / "antigravity-cli" / "settings.json").write_text(
            json.dumps({"colorScheme": "dark", "trustedWorkspaces": ["/work"]}), encoding="utf-8"
        )

        # Dry-run creates nothing
        p_dry = subprocess.run(
            [
                sys.executable,
                str(PROFILE_LINK),
                "--real-home", str(real_h),
                "--profile-home", str(prof_h),
                "--account-id", "agy01",
                "--account-class", "full-gemini-4",
                "--json",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertFalse(json.loads(p_dry.stdout)["apply"])
        self.assertFalse((prof_h / ".gemini" / "config" / "account_profile.json").exists())

        # Apply creates symlinks + profile files & preserves existing settings keys
        p_app = subprocess.run(
            [
                sys.executable,
                str(PROFILE_LINK),
                "--real-home", str(real_h),
                "--profile-home", str(prof_h),
                "--account-id", "agy01",
                "--account-class", "full-gemini-4",
                "--apply",
                "--json",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertTrue(json.loads(p_app.stdout)["ok"])
        self.assertTrue((prof_h / ".gemini" / "config" / "agents").is_symlink())
        self.assertTrue((prof_h / ".gemini" / "config" / "hooks.json").is_symlink())
        settings = json.loads((prof_h / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["model"], "Gemini 4 Neon (High)")
        self.assertEqual(settings["colorScheme"], "dark")
        self.assertEqual(settings["trustedWorkspaces"], ["/work"])

        # Idempotent re-run performs only SKIPs
        p_idem = subprocess.run(
            [
                sys.executable,
                str(PROFILE_LINK),
                "--real-home", str(real_h),
                "--profile-home", str(prof_h),
                "--account-id", "agy01",
                "--account-class", "full-gemini-4",
                "--apply",
                "--json",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        actions = json.loads(p_idem.stdout)["actions"]
        self.assertTrue(all(a["action"] == "SKIP" for a in actions), actions)


if __name__ == "__main__":
    unittest.main(verbosity=2)
