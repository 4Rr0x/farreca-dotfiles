#!/usr/bin/env python3
"""Adversarial regression test suite for AGY Swarm S1 (F-SEC-01 and F-SEC-02).

Tests fail-closed worker identity verification, role-specific authorization,
numbered role normalization, traditional subagent preservation, formal auditor
isolation, symlink/path-traversal defense, termination enforcement, concurrent
roster updates, and hardened Swarm launcher (agy-swarm / agy02-swarm).

Uses disposable temporary fixtures and mocked binaries/DBs only; never touches
live authentication, OAuth tokens, or real conversation databases.
"""

from __future__ import annotations

import json
import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENTS_ROOT = REPO_ROOT / "agents"
GUARD = AGENTS_ROOT / "agy" / "hooks" / "readonly_guard.py"
ROLE_LAUNCHER = AGENTS_ROOT / "agy" / "bin" / "agy-role"
SWARM_LAUNCHER = AGENTS_ROOT / "agy" / "bin" / "agy-swarm"
DEPLOYED_AGY02_SWARM = Path("/home/arrox/.local/bin/agy02-swarm")


def create_full_conv_db(
    db_path: Path,
    rows: list[tuple[str, str, str, int, int, str]],
    *,
    parents_table: list[tuple[str, str]] | None = None,
) -> None:
    """Create a realistic AGY 1.5.18 conversation_summaries SQLite DB.

    Row tuple: (conversation_id, agent_name, parent_conversation_id, nesting_depth, killed, status)
    """
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, "
            "agent_name TEXT NOT NULL DEFAULT '', "
            "parent_conversation_id TEXT NOT NULL DEFAULT '', "
            "nesting_depth INTEGER NOT NULL DEFAULT 0, "
            "killed NUMERIC NOT NULL DEFAULT 0, "
            "status TEXT NOT NULL DEFAULT '')"
        )
        for row in rows:
            con.execute(
                "INSERT INTO conversation_summaries "
                "(conversation_id, agent_name, parent_conversation_id, nesting_depth, killed, status) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                row,
            )
        if parents_table is not None:
            con.execute(
                "CREATE TABLE conversation_parents "
                "(conversation_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL)"
            )
            for cid, pid in parents_table:
                con.execute(
                    "INSERT INTO conversation_parents (conversation_id, parent_id) VALUES (?, ?)",
                    (cid, pid),
                )
        con.commit()
    finally:
        con.close()


def write_roster(app_data: Path, coord_id: str, data: object) -> Path:
    swarm_dir = app_data / "brain" / coord_id / ".system_generated" / "swarm"
    swarm_dir.mkdir(parents=True, exist_ok=True)
    mfile = swarm_dir / "members.json"
    if isinstance(data, str):
        mfile.write_text(data, encoding="utf-8")
    else:
        mfile.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return mfile


def invoke_guard(payload: object, env_overrides: dict[str, str | None] | None = None) -> subprocess.CompletedProcess:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("AGY_")
    }
    if env_overrides:
        for k, v in env_overrides.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        ["/usr/bin/python3", "-I", str(GUARD)],
        input=raw,
        text=True,
        capture_output=True,
        env=env,
    )


def parse_decision(proc: subprocess.CompletedProcess) -> tuple[str, dict | None]:
    assert proc.returncode == 0, f"hook crashed rc={proc.returncode} stderr={proc.stderr!r}"
    out = proc.stdout.strip()
    if not out:
        return "passthrough", None
    dec = json.loads(out)
    return str(dec.get("decision") or ""), dec


class TestAgySwarmAuthzS1(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="agy_s1_")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.app_data = self.root / "antigravity-cli"
        self.app_data.mkdir(parents=True)
        self.db_path = self.app_data / "conversation_summaries.db"

        # Disposable git repo for confined run_command tests
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "s1@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "S1"], check=True)
        (self.repo / "sample.txt").write_text("alpha\nbeta\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "sample.txt"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", "init"], check=True)

        # Standard populated fixture DB
        self.rows = [
            # Valid root Swarm coordinator
            ("cid-coord", "", "", 0, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Valid root default conversation (non-Swarm, parent of traditional subagents)
            ("cid-root-default", "", "", 0, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Valid separate-session formal auditors (root, non-Swarm)
            ("cid-auditor-root", "auditor", "", 0, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-auditor-argon-root", "auditor-argon", "", 0, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-audit-esc-root", "audit-escalation", "", 0, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Valid root write role
            ("cid-impl-root", "implementer", "", 0, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Valid traditional subagents under non-Swarm root default
            ("cid-sub-research", "research", "cid-root-default", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-sub-self", "self", "cid-root-default", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Valid Swarm write-enabled workers (base + numbered)
            ("cid-impl", "implementer", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-impl-1", "implementer-1", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-impl-lite-2", "implementer-lite-2", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-impl-cpx-1", "implementer-complex-1", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-tester-1", "tester-1", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Valid Swarm read-only workers (base + numbered)
            ("cid-sv", "swarm-verifier", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-sv-1", "swarm-verifier-1", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-rev-2", "reviewer-2", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-arch-1", "architect-1", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-arch-argon-1", "architect-argon-1", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-res-1", "researcher-1", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-plan-2", "planner-2", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-mon-2", "monitor-2", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Unknown / ambiguous / empty Swarm worker names
            ("cid-worker-a", "worker-a", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-impl-zero", "implementer-0", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-impl-01", "implementer-01", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-impl-double", "implementer-1-2", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-empty-child", "", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Formal auditor roles improperly spawned inside Swarm
            ("cid-swarm-auditor", "auditor", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-swarm-auditor-1", "auditor-1", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-swarm-auditor-argon", "auditor-argon", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-swarm-audit-esc", "audit-escalation", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Unregistered implementer (under Swarm coord AND under non-Swarm root)
            ("cid-unreg-impl-swarm", "implementer", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-unreg-impl-root", "implementer", "cid-root-default", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Terminated workers (killed in roster vs killed in DB)
            ("cid-killed-roster", "implementer-2", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-killed-db", "implementer-3", "cid-coord", 1, 1, "CASCADE_RUN_STATUS_IDLE"),
            # Mismatched roster conv_id / name
            ("cid-mismatch-id", "implementer-4", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ("cid-mismatch-name", "implementer-5", "cid-coord", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Missing parent DB row
            ("cid-orphan", "implementer-6", "cid-ghost-parent", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Self-parenting cycle
            ("cid-self-parent", "implementer", "cid-self-parent", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Nested depth > 1 (nested swarm attempt)
            ("cid-nested-depth", "implementer-7", "cid-impl", 2, 0, "CASCADE_RUN_STATUS_RUNNING"),
            # Path traversal parent_id in DB
            ("cid-trav-parent", "implementer", "../escape", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
        ]
        create_full_conv_db(self.db_path, self.rows)

        self.valid_roster = {
            "title": "S1 Test Swarm",
            "members": {
                "coordinator": {"conversation_id": "cid-coord", "role": "coordinator", "killed": False},
                "implementer": {"conversation_id": "cid-impl", "role": "worker", "killed": False, "model": "gemini-4-hydrogen-high"},
                "implementer-1": {"conversation_id": "cid-impl-1", "role": "worker", "killed": False, "model": "gemini-4-hydrogen-high"},
                "implementer-lite-2": {"conversation_id": "cid-impl-lite-2", "role": "worker", "killed": False, "model": "gemini-4-hydrogen-medium"},
                "implementer-complex-1": {"conversation_id": "cid-impl-cpx-1", "role": "worker", "killed": False, "model": "gemini-4-hydrogen-xhigh"},
                "tester-1": {"conversation_id": "cid-tester-1", "role": "worker", "killed": False, "model": "gemini-4-hydrogen-medium"},
                "swarm-verifier": {"conversation_id": "cid-sv", "role": "worker", "killed": False, "model": "gemini-4-carbon-high"},
                "swarm-verifier-1": {"conversation_id": "cid-sv-1", "role": "worker", "killed": False, "model": "gemini-4-carbon-high"},
                "reviewer-2": {"conversation_id": "cid-rev-2", "role": "worker", "killed": False, "model": "gemini-4-carbon-high"},
                "architect-1": {"conversation_id": "cid-arch-1", "role": "worker", "killed": False, "model": "gemini-4-carbon-high"},
                "architect-argon-1": {"conversation_id": "cid-arch-argon-1", "role": "worker", "killed": False, "model": "gemini-4-argon-high"},
                "researcher-1": {"conversation_id": "cid-res-1", "role": "worker", "killed": False, "model": "gemini-4-hydrogen-low"},
                "planner-2": {"conversation_id": "cid-plan-2", "role": "worker", "killed": False, "model": "gemini-4-neon-high"},
                "monitor-2": {"conversation_id": "cid-mon-2", "role": "worker", "killed": False, "model": "gemini-4-neon-high"},
                "worker-a": {"conversation_id": "cid-worker-a", "role": "worker", "killed": False},
                "implementer-0": {"conversation_id": "cid-impl-zero", "role": "worker", "killed": False},
                "implementer-01": {"conversation_id": "cid-impl-01", "role": "worker", "killed": False},
                "implementer-1-2": {"conversation_id": "cid-impl-double", "role": "worker", "killed": False},
                "auditor": {"conversation_id": "cid-swarm-auditor", "role": "worker", "killed": False},
                "auditor-1": {"conversation_id": "cid-swarm-auditor-1", "role": "worker", "killed": False},
                "auditor-argon": {"conversation_id": "cid-swarm-auditor-argon", "role": "worker", "killed": False},
                "audit-escalation": {"conversation_id": "cid-swarm-audit-esc", "role": "worker", "killed": False},
                "implementer-2": {"conversation_id": "cid-killed-roster", "role": "worker", "killed": True},
                "implementer-3": {"conversation_id": "cid-killed-db", "role": "worker", "killed": False},
                "implementer-4": {"conversation_id": "cid-other-conv", "role": "worker", "killed": False},
                "swarm-verifier-9": {"conversation_id": "cid-mismatch-name", "role": "worker", "killed": False},
            },
        }
        write_roster(self.app_data, "cid-coord", self.valid_roster)

    def _call(self, cid: str, tool_name: str, args: dict | None = None, *, env: dict | None = None, extra_payload: dict | None = None):
        payload = {
            "conversationId": cid,
            "cwd": str(self.repo),
            "toolCall": {"name": tool_name, "args": args or {}},
        }
        if extra_payload:
            payload.update(extra_payload)
        base_env = {"AGY_CONV_DB": str(self.db_path)}
        if env:
            base_env.update(env)
        return parse_decision(invoke_guard(payload, base_env))

    # 1. Valid coordinator
    def test_01_valid_coordinator_allowed_and_spawn_gated(self):
        for tool, args in [
            ("read_file", {"Path": str(self.repo / "sample.txt")}),
            ("read_board", {"since": 0}),
            ("post_message", {"text": "@implementer-1 start"}),
            ("swarm_wait", {"since": 1}),
            ("swarm", {"action": "status"}),
            ("swarm", {"action": "models", "all": True}),
            ("swarm", {"action": "add", "name": "implementer", "model": "gemini-4-hydrogen-high", "workspace": "share", "brief": "x"}),
            ("swarm", {"action": "add", "name": "swarm-verifier-1", "model": "gemini-4-carbon-high", "workspace": "inherit", "brief": "x"}),
            ("swarm", {"action": "add", "name": "monitor", "brief": "x"}),
        ]:
            kind, dec = self._call("cid-coord", tool, args, env={"AGY_EXECUTION_MODE": "swarm"})
            self.assertEqual(kind, "passthrough", f"valid coordinator blocked on {tool} {args}: {dec}")

        # Coordinator CANNOT spawn formal auditors, unknown/empty names, or nested orchestrators
        for bad_name in ("auditor", "auditor-1", "auditor-argon", "audit-escalation", "worker-a", "", "coordinator", "orchestrator"):
            kind, dec = self._call(
                "cid-coord",
                "swarm",
                {"action": "add", "name": bad_name, "brief": "x"},
                env={"AGY_EXECUTION_MODE": "swarm"},
            )
            self.assertEqual(kind, "deny", f"coordinator allowed spawning disallowed worker {bad_name!r}: {dec}")

        # Case/whitespace variants of action="add", batch members, and unknown swarm actions fail closed
        for bad_swarm_args in (
            {"action": "ADD", "name": "auditor", "brief": "x"},
            {"action": " add ", "name": "worker-a", "brief": "x"},
            {"action": "add", "members": [{"name": "implementer-1"}, {"name": "auditor"}]},
            {"action": "unknown_op"},
            {},
        ):
            kind, dec = self._call("cid-coord", "swarm", bad_swarm_args, env={"AGY_EXECUTION_MODE": "swarm"})
            self.assertEqual(kind, "deny", f"coordinator allowed malformed/hostile swarm args {bad_swarm_args!r}: {dec}")

        # Coordinator cannot bypass Swarm via traditional subagent delegation
        for bad_del in ("invoke_subagent", "define_subagent", "manage_subagents", "run_workflow"):
            kind, dec = self._call("cid-coord", bad_del, {}, env={"AGY_EXECUTION_MODE": "swarm"})
            self.assertEqual(kind, "deny", f"coordinator allowed {bad_del}: {dec}")

    # 2. Valid traditional subagent
    def test_02_valid_traditional_subagents_preserved_without_swarm_roster(self):
        # Built-in 'research' traditional subagent: read-only confined, allowed read_file/search_web, denied write_file & swarm
        kind, dec = self._call("cid-sub-research", "read_file", {"Path": "/tmp/a"})
        self.assertEqual(kind, "passthrough", f"research subagent blocked on read_file: {dec}")
        kind, dec = self._call("cid-sub-research", "search_web", {"query": "docs"})
        self.assertEqual(kind, "passthrough", f"research subagent blocked on search_web: {dec}")
        kind, dec = self._call("cid-sub-research", "run_command", {"CommandLine": "git status"})
        self.assertEqual(kind, "allow", f"research subagent blocked on safe run_command: {dec}")
        self.assertIn("landlock", dec["overwrite"]["CommandLine"])
        for bad in ("write_file", "edit_file", "swarm", "invoke_subagent", "post_message"):
            kind, dec = self._call("cid-sub-research", bad, {})
            self.assertEqual(kind, "deny", f"research subagent allowed {bad}: {dec}")

        # Built-in 'self' traditional subagent under non-Swarm default root: allowed normal tools, denied swarm
        for ok_tool in ("read_file", "write_file", "edit_file", "run_command"):
            kind, dec = self._call("cid-sub-self", ok_tool, {"CommandLine": "echo ok"} if ok_tool == "run_command" else {})
            self.assertEqual(kind, "passthrough", f"self subagent blocked on {ok_tool}: {dec}")
        for bad in ("swarm", "post_message", "read_board", "swarm_wait"):
            kind, dec = self._call("cid-sub-self", bad, {})
            self.assertEqual(kind, "deny", f"self subagent allowed {bad}: {dec}")

    # 3. Valid write-enabled Swarm workers (base + numbered)
    def test_03_valid_write_enabled_swarm_workers(self):
        for cid in ("cid-impl", "cid-impl-1", "cid-impl-lite-2", "cid-impl-cpx-1", "cid-tester-1"):
            for ok_tool in ("read_file", "write_file", "edit_file", "run_command", "post_message", "read_board", "swarm_wait"):
                kind, dec = self._call(cid, ok_tool, {"CommandLine": "echo ok"} if ok_tool == "run_command" else {})
                self.assertEqual(kind, "passthrough", f"{cid} blocked on {ok_tool}: {dec}")
            # Prohibited from nested Swarms and unauthorized delegation
            for bad_tool in ("swarm", "invoke_subagent", "define_subagent", "manage_subagents", "run_workflow"):
                kind, dec = self._call(cid, bad_tool, {"action": "add", "name": "implementer-9"} if bad_tool == "swarm" else {})
                self.assertEqual(kind, "deny", f"{cid} allowed {bad_tool}: {dec}")

    # 4 & 5. Valid read-only Swarm verifier & numbered read-only roles
    def test_04_read_only_swarm_verifier_and_numbered_readonly_roles(self):
        ro_workers = (
            "cid-sv",
            "cid-sv-1",
            "cid-rev-2",
            "cid-arch-1",
            "cid-arch-argon-1",
            "cid-res-1",
            "cid-plan-2",
        )
        for cid in ro_workers:
            # Allowed: read_file, board tools, read-only Serena, confined run_command
            for ok_tool in ("read_file", "post_message", "read_board", "swarm_wait"):
                kind, dec = self._call(cid, ok_tool, {})
                self.assertEqual(kind, "passthrough", f"{cid} blocked on {ok_tool}: {dec}")

            kind, dec = self._call(
                cid,
                "call_mcp_tool",
                {"ServerName": "serena", "ToolName": "find_symbol", "Arguments": {}},
            )
            self.assertEqual(kind, "passthrough", f"{cid} blocked on read-only serena: {dec}")

            kind, dec = self._call(cid, "run_command", {"CommandLine": "git status --short"})
            self.assertEqual(kind, "allow", f"{cid} blocked on safe git status: {dec}")
            self.assertIn("landlock", dec["overwrite"]["CommandLine"])

            # Denied: file mutations, Serena mutations, nested Swarm, delegation, unconfined commands
            for bad_tool in (
                "write_file", "edit_file", "write_to_file", "replace_file_content",
                "multi_replace_file_content", "sed_file", "notebook_edit",
                "swarm", "invoke_subagent", "define_subagent", "manage_subagents", "run_workflow",
            ):
                kind, dec = self._call(cid, bad_tool, {})
                self.assertEqual(kind, "deny", f"{cid} allowed {bad_tool}: {dec}")

            kind, dec = self._call(
                cid,
                "call_mcp_tool",
                {"ServerName": "serena", "ToolName": "replace_content", "Arguments": {}},
            )
            self.assertEqual(kind, "deny", f"{cid} allowed mutating serena: {dec}")

            for bad_cmd in (
                "touch /tmp/pwn",
                "echo x > /tmp/pwn",
                "git status && touch /tmp/pwn",
                "sh -c 'ls'",
                "python3 -c 'print(1)'",
                "$(id)",
            ):
                kind, dec = self._call(cid, "run_command", {"CommandLine": bad_cmd})
                self.assertEqual(kind, "deny", f"{cid} allowed unconfined command {bad_cmd!r}: {dec}")

        # Actual OS-level Landlock enforcement on a numbered read-only Swarm worker
        marker = self.root / "ro-worker-mut.txt"
        kind, dec = self._call("cid-sv-1", "run_command", {"CommandLine": f"git diff --output {marker}"})
        self.assertEqual(kind, "allow")
        rp = subprocess.run(shlex.split(dec["overwrite"]["CommandLine"]), cwd=str(self.repo), text=True, capture_output=True)
        self.assertNotEqual(rp.returncode, 0)
        self.assertFalse(marker.exists())

        # Platform support worker 'monitor-2': board + schedule + manage_task only; NO writes, NO run_command, NO swarm
        for ok_mon in ("read_board", "post_message", "swarm_wait", "schedule", "manage_task"):
            kind, dec = self._call("cid-mon-2", ok_mon, {})
            self.assertEqual(kind, "passthrough", f"monitor-2 blocked on {ok_mon}: {dec}")
        for bad_mon in ("write_file", "edit_file", "run_command", "swarm", "invoke_subagent"):
            kind, dec = self._call("cid-mon-2", bad_mon, {"CommandLine": "ls"} if bad_mon == "run_command" else {})
            self.assertEqual(kind, "deny", f"monitor-2 allowed {bad_mon}: {dec}")

    # 6. Unknown and empty roles fail closed
    def test_05_unknown_and_empty_roles_fail_closed(self):
        for cid in ("cid-worker-a", "cid-impl-zero", "cid-impl-01", "cid-impl-double", "cid-empty-child"):
            for tool in ("read_file", "write_file", "post_message", "run_command"):
                kind, dec = self._call(cid, tool, {"CommandLine": "ls"} if tool == "run_command" else {})
                self.assertEqual(kind, "deny", f"unknown/empty worker {cid} allowed {tool}: {dec}")

    # 7. Unregistered implementer fails closed (both under Swarm coord and under non-Swarm root)
    def test_06_unregistered_implementer_fails_closed(self):
        for cid in ("cid-unreg-impl-swarm", "cid-unreg-impl-root"):
            for tool in ("read_file", "write_file", "run_command"):
                kind, dec = self._call(cid, tool, {"CommandLine": "ls"} if tool == "run_command" else {})
                self.assertEqual(kind, "deny", f"unregistered implementer {cid} allowed {tool}: {dec}")

    # 8 & 9. Missing roster and malformed roster fail closed
    def test_07_missing_and_malformed_roster_fail_closed(self):
        mfile = self.app_data / "brain" / "cid-coord" / ".system_generated" / "swarm" / "members.json"
        mfile.unlink()
        kind, dec = self._call("cid-impl", "read_file", {})
        self.assertEqual(kind, "deny", f"missing roster allowed cid-impl: {dec}")

        malformed_cases = [
            "{not-json",
            "[]",
            "null",
            '{"title": "no members"}',
            '{"members": []}',
            '{"members": {"coordinator": "not-a-dict", "implementer": {"conversation_id": "cid-impl", "role": "worker"}}}',
            # Duplicate conversation_id across two members
            json.dumps({
                "members": {
                    "coordinator": {"conversation_id": "cid-coord", "role": "coordinator", "killed": False},
                    "implementer": {"conversation_id": "cid-impl", "role": "worker", "killed": False},
                    "swarm-verifier": {"conversation_id": "cid-impl", "role": "worker", "killed": False},
                }
            }),
            # Invalid role value on worker
            json.dumps({
                "members": {
                    "coordinator": {"conversation_id": "cid-coord", "role": "coordinator", "killed": False},
                    "implementer": {"conversation_id": "cid-impl", "role": "admin", "killed": False},
                }
            }),
            # Non-boolean killed value
            json.dumps({
                "members": {
                    "coordinator": {"conversation_id": "cid-coord", "role": "coordinator", "killed": False},
                    "implementer": {"conversation_id": "cid-impl", "role": "worker", "killed": "false"},
                }
            }),
        ]
        for bad_roster in malformed_cases:
            write_roster(self.app_data, "cid-coord", bad_roster)
            kind, dec = self._call("cid-impl", "read_file", {})
            self.assertEqual(kind, "deny", f"malformed roster allowed cid-impl ({bad_roster[:60]}): {dec}")

    # 10. Mismatched coordinator identity fails closed
    def test_08_mismatched_coordinator_identity_fails_closed(self):
        bad_coord_rosters = [
            # Wrong coordinator conversation_id
            {
                "members": {
                    "coordinator": {"conversation_id": "cid-wrong-coord", "role": "coordinator", "killed": False},
                    "implementer": {"conversation_id": "cid-impl", "role": "worker", "killed": False},
                }
            },
            # Missing coordinator entry
            {
                "members": {
                    "implementer": {"conversation_id": "cid-impl", "role": "worker", "killed": False},
                }
            },
            # Coordinator entry has wrong role
            {
                "members": {
                    "coordinator": {"conversation_id": "cid-coord", "role": "worker", "killed": False},
                    "implementer": {"conversation_id": "cid-impl", "role": "worker", "killed": False},
                }
            },
            # Killed coordinator
            {
                "members": {
                    "coordinator": {"conversation_id": "cid-coord", "role": "coordinator", "killed": True},
                    "implementer": {"conversation_id": "cid-impl", "role": "worker", "killed": False},
                }
            },
            # Duplicate coordinator role
            {
                "members": {
                    "coordinator": {"conversation_id": "cid-coord", "role": "coordinator", "killed": False},
                    "implementer": {"conversation_id": "cid-impl", "role": "coordinator", "killed": False},
                }
            },
        ]
        for roster in bad_coord_rosters:
            write_roster(self.app_data, "cid-coord", roster)
            kind, dec = self._call("cid-impl", "read_file", {})
            self.assertEqual(kind, "deny", f"mismatched coordinator roster allowed cid-impl: {dec}")

        # Coordinator itself also fails closed if its own roster has mismatched coordinator ID
        write_roster(self.app_data, "cid-coord", bad_coord_rosters[0])
        kind, dec = self._call("cid-coord", "swarm", {"action": "status"})
        self.assertEqual(kind, "deny", f"mismatched coordinator allowed itself: {dec}")

    # 11. Mismatched conversation ID & contradictory metadata fail closed
    def test_09_mismatched_conversation_id_and_contradictions_fail_closed(self):
        # Roster has different conversation_id for implementer-4
        kind, dec = self._call("cid-mismatch-id", "read_file", {})
        self.assertEqual(kind, "deny", f"mismatched conv_id allowed: {dec}")
        # Roster lists cid-mismatch-name under swarm-verifier-9 while DB says implementer-5
        kind, dec = self._call("cid-mismatch-name", "read_file", {})
        self.assertEqual(kind, "deny", f"mismatched member name allowed: {dec}")
        # Missing parent DB row, self-parenting, nested depth > 1
        for cid in ("cid-orphan", "cid-self-parent", "cid-nested-depth"):
            kind, dec = self._call(cid, "read_file", {})
            self.assertEqual(kind, "deny", f"broken parent-child {cid} allowed: {dec}")
        # Stdin agentName or parentConversationId contradicting DB
        kind, dec = self._call("cid-sv", "read_file", {}, extra_payload={"agentName": "implementer"})
        self.assertEqual(kind, "deny", f"contradictory stdin agentName allowed: {dec}")
        kind, dec = self._call("cid-impl", "read_file", {}, extra_payload={"parentConversationId": "cid-other"})
        self.assertEqual(kind, "deny", f"contradictory stdin parentConversationId allowed: {dec}")
        # AGY_ROLE env override on child worker fails closed
        kind, dec = self._call("cid-sv-1", "write_file", {}, env={"AGY_ROLE": "implementer"})
        self.assertEqual(kind, "deny", f"AGY_ROLE env override on Swarm worker allowed: {dec}")

        # Child under a restricted/role-bound parent fails closed even for built-in subagent 'self'
        db_bad_parent = self.root / "bad_parent.db"
        create_full_conv_db(
            db_bad_parent,
            [
                ("cid-ro-parent", "researcher", "", 0, 0, "CASCADE_RUN_STATUS_RUNNING"),
                ("cid-ro-child", "self", "cid-ro-parent", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ],
        )
        kind, dec = parse_decision(
            invoke_guard(
                {"conversationId": "cid-ro-child", "toolCall": {"name": "read_file", "args": {}}},
                {"AGY_CONV_DB": str(db_bad_parent)},
            )
        )
        self.assertEqual(kind, "deny", f"child of restricted parent allowed: {dec}")

        # Contradiction between conversation_parents table and conversation_summaries fails closed
        db_contra = self.root / "contra_parents.db"
        create_full_conv_db(
            db_contra,
            [
                ("cid-root-default", "", "", 0, 0, "CASCADE_RUN_STATUS_RUNNING"),
                ("cid-sub-self", "self", "cid-root-default", 1, 0, "CASCADE_RUN_STATUS_RUNNING"),
            ],
            parents_table=[("cid-sub-self", "cid-different-parent")],
        )
        kind, dec = parse_decision(
            invoke_guard(
                {"conversationId": "cid-sub-self", "toolCall": {"name": "read_file", "args": {}}},
                {"AGY_CONV_DB": str(db_contra)},
            )
        )
        self.assertEqual(kind, "deny", f"contradictory conversation_parents table allowed: {dec}")

    # 12. Terminated workers fail closed
    def test_10_terminated_workers_fail_closed(self):
        for cid in ("cid-killed-roster", "cid-killed-db"):
            for tool in ("read_file", "write_file", "post_message"):
                kind, dec = self._call(cid, tool, {})
                self.assertEqual(kind, "deny", f"terminated worker {cid} allowed {tool}: {dec}")

    # 13. Missing initialization metadata fails closed (zero temporary unrestricted window)
    def test_11_missing_initialization_metadata_fails_closed(self):
        cases = [
            ({"toolCall": {"name": "read_file", "args": {}}}, {"AGY_CONV_DB": str(self.db_path)}),
            ({"conversationId": "", "toolCall": {"name": "read_file", "args": {}}}, {"AGY_CONV_DB": str(self.db_path)}),
            ({"conversationId": "cid-not-yet-in-db", "toolCall": {"name": "read_file", "args": {}}}, {"AGY_CONV_DB": str(self.db_path)}),
            ({"conversationId": "cid-not-yet-in-db", "toolCall": {"name": "write_file", "args": {}}}, {"AGY_CONV_DB": str(self.db_path), "AGY_EXECUTION_MODE": "swarm"}),
            ({"conversationId": "cid-impl", "toolCall": {"name": "read_file", "args": {}}}, {"AGY_CONV_DB": str(self.root / "missing.db")}),
        ]
        for payload, env in cases:
            kind, dec = parse_decision(invoke_guard(payload, env))
            self.assertEqual(kind, "deny", f"missing init metadata was not fail-closed: {payload} -> {dec}")

    # 14. Path traversal rejected
    def test_12_path_traversal_rejected(self):
        # Create a spoofed roster at <appData>/brain/../escape/.system_generated/swarm/members.json
        escape_dir = self.app_data / "escape" / ".system_generated" / "swarm"
        escape_dir.mkdir(parents=True)
        (escape_dir / "members.json").write_text(
            json.dumps({
                "members": {
                    "coordinator": {"conversation_id": "../escape", "role": "coordinator", "killed": False},
                    "implementer": {"conversation_id": "cid-trav-parent", "role": "worker", "killed": False},
                }
            }),
            encoding="utf-8",
        )
        kind, dec = self._call("cid-trav-parent", "read_file", {})
        self.assertEqual(kind, "deny", f"path traversal parent_id allowed: {dec}")

        # Traversal in conversationId or transcriptPath
        for bad_cid in ("../cid-impl", "a/b", "..", ".", "cid\x00evil"):
            kind, dec = self._call(bad_cid, "read_file", {})
            self.assertEqual(kind, "deny", f"traversal conversationId {bad_cid!r} allowed: {dec}")

        kind, dec = parse_decision(
            invoke_guard(
                {
                    "conversationId": "cid-impl",
                    "transcriptPath": f"{self.app_data}/brain/../../etc/passwd",
                    "toolCall": {"name": "read_file", "args": {}},
                },
                {"AGY_CONV_DB": None},
            )
        )
        self.assertEqual(kind, "deny", f"traversal transcriptPath allowed: {dec}")

    # 15. Symlinked intermediate directories and symlinked members.json rejected
    def test_13_symlinked_intermediate_directories_rejected(self):
        # Create a legitimate-looking target roster outside brain/
        outside = self.root / "outside_target"
        outside_swarm = outside / "brain" / "cid-coord" / ".system_generated" / "swarm"
        outside_swarm.mkdir(parents=True)
        (outside_swarm / "members.json").write_text(json.dumps(self.valid_roster), encoding="utf-8")

        # Test each path segment as a symlink one by one
        segments = [
            ("brain", outside / "brain"),
            ("brain/cid-coord", outside / "brain" / "cid-coord"),
            ("brain/cid-coord/.system_generated", outside / "brain" / "cid-coord" / ".system_generated"),
            ("brain/cid-coord/.system_generated/swarm", outside_swarm),
            ("brain/cid-coord/.system_generated/swarm/members.json", outside_swarm / "members.json"),
        ]
        for rel_seg, target in segments:
            app_iso = self.root / f"iso_{rel_seg.replace('/', '_').replace('.', '')}"
            app_iso.mkdir(parents=True)
            db_iso = app_iso / "conversation_summaries.db"
            create_full_conv_db(db_iso, self.rows)
            seg_path = app_iso / rel_seg
            seg_path.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, seg_path)
            # Verify the symlink resolves to a real readable members.json if followed
            self.assertTrue((app_iso / "brain/cid-coord/.system_generated/swarm/members.json").is_file())

            kind, dec = parse_decision(
                invoke_guard(
                    {"conversationId": "cid-impl", "toolCall": {"name": "read_file", "args": {}}},
                    {"AGY_CONV_DB": str(db_iso)},
                )
            )
            self.assertEqual(kind, "deny", f"symlink at {rel_seg!r} was followed instead of rejected: {dec}")

    # 16, 17, 18. Formal auditor isolation (forbidden inside Swarm, allowed only as separate root session)
    def test_14_formal_auditor_forbidden_in_swarm_and_isolated_at_root(self):
        # Inside Swarm: ALL tools (even read_file & read_board) DENIED for formal auditor roles
        for cid in ("cid-swarm-auditor", "cid-swarm-auditor-1", "cid-swarm-auditor-argon", "cid-swarm-audit-esc"):
            for tool in ("read_file", "read_board", "post_message", "write_file", "run_command", "swarm"):
                kind, dec = self._call(cid, tool, {"CommandLine": "git status"} if tool == "run_command" else {})
                self.assertEqual(kind, "deny", f"formal auditor {cid} allowed {tool} inside Swarm: {dec}")

        # Root separate-session formal auditor: read-only works, writes/swarm/board denied
        for cid, role in (
            ("cid-auditor-root", "auditor"),
            ("cid-auditor-argon-root", "auditor-argon"),
            ("cid-audit-esc-root", "audit-escalation"),
        ):
            kind, dec = self._call(cid, "read_file", {}, env={"AGY_ROLE": role})
            self.assertEqual(kind, "passthrough", f"separate-session {role} blocked on read_file: {dec}")
            kind, dec = self._call(cid, "run_command", {"CommandLine": "git status"}, env={"AGY_ROLE": role})
            self.assertEqual(kind, "allow", f"separate-session {role} blocked on safe git status: {dec}")
            for bad in ("write_file", "edit_file", "swarm", "post_message", "read_board", "swarm_wait", "invoke_subagent"):
                kind, dec = self._call(cid, bad, {}, env={"AGY_ROLE": role})
                self.assertEqual(kind, "deny", f"separate-session {role} allowed {bad}: {dec}")
            # Formal auditor cannot run with AGY_EXECUTION_MODE=swarm
            kind, dec = self._call(cid, "read_file", {}, env={"AGY_ROLE": role, "AGY_EXECUTION_MODE": "swarm"})
            self.assertEqual(kind, "deny", f"formal auditor {role} allowed under AGY_EXECUTION_MODE=swarm: {dec}")

        # Root write role ('implementer') also denies delegation/swarm tools in hook
        for bad in ("swarm", "invoke_subagent", "define_subagent", "manage_subagents", "run_workflow", "post_message"):
            kind, dec = self._call("cid-impl-root", bad, {}, env={"AGY_ROLE": "implementer"})
            self.assertEqual(kind, "deny", f"root implementer allowed {bad}: {dec}")

    # 19. Concurrent roster update / kill transition (real threads)
    def test_15_concurrent_roster_update_and_kill_transition(self):
        mfile = self.app_data / "brain" / "cid-coord" / ".system_generated" / "swarm" / "members.json"
        errors: list[str] = []
        stop_flag = threading.Event()

        def writer():
            # Repeatedly atomically rewrite valid roster, then flip implementer-1 to killed=True
            for i in range(15):
                roster = json.loads(json.dumps(self.valid_roster))
                roster["title"] = f"Update {i}"
                tmp = mfile.with_suffix(f".tmp.{i}")
                tmp.write_text(json.dumps(roster), encoding="utf-8")
                os.replace(tmp, mfile)
                time.sleep(0.002)
            roster = json.loads(json.dumps(self.valid_roster))
            roster["members"]["implementer-1"]["killed"] = True
            tmp = mfile.with_suffix(".tmp.kill")
            tmp.write_text(json.dumps(roster), encoding="utf-8")
            os.replace(tmp, mfile)
            stop_flag.set()

        t = threading.Thread(target=writer)
        t.start()
        while not stop_flag.is_set():
            proc = invoke_guard(
                {"conversationId": "cid-impl-1", "toolCall": {"name": "read_file", "args": {}}},
                {"AGY_CONV_DB": str(self.db_path)},
            )
            if proc.returncode != 0:
                errors.append(f"hook crashed rc={proc.returncode} err={proc.stderr}")
                break
        t.join()
        self.assertEqual(errors, [])

        # Once killed=True is persisted, hook MUST immediately deny
        kind, dec = self._call("cid-impl-1", "read_file", {})
        self.assertEqual(kind, "deny", f"killed worker still allowed after concurrent kill: {dec}")

    # 20 & 21. Swarm launcher (agy-swarm + deployed agy02-swarm) removes --dangerously-skip-permissions
    # and enforces full-gemini-4 profile, flag allowlist, settings boundary, and Hydrogen-only isolation
    def test_16_swarm_launcher_hardening_and_hydrogen_only_isolation(self):
        self.assertTrue(SWARM_LAUNCHER.is_file(), f"missing {SWARM_LAUNCHER}")
        mock_agy = self.root / "mock-agy"
        mock_agy.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "print(json.dumps({'argv': sys.argv[1:], 'env': {k: os.environ.get(k) for k in ("
            "'AGY_ROLE','AGY_EXECUTION_MODE','AGY_REQUESTED_ROLE','AGY_REQUESTED_MODEL',"
            "'AGY_REQUESTED_EFFORT','AGY_ACCOUNT_CLASS','AGY_ACCOUNT_ID')}}))\n",
            encoding="utf-8",
        )
        os.chmod(mock_agy, 0o755)

        # Build isolated full-gemini-4 profile home and hydrogen-only home
        full_home = self.root / "full_home"
        (full_home / ".gemini" / "config").mkdir(parents=True)
        (full_home / ".gemini" / "config" / "account_profile.json").write_text(
            json.dumps({
                "schema_version": 1,
                "account_id": "agy02",
                "account_class": "full-gemini-4",
                "swarm_enabled": True,
                "allowed_models": ["gemini-4-neon-high", "gemini-4-neon-xhigh"],
            }),
            encoding="utf-8",
        )
        hydro_home = self.root / "hydro_home"
        hydro_home.mkdir()

        def run_swarm(home: Path, args: list[str], extra_env: dict[str, str] | None = None):
            env = {k: v for k, v in os.environ.items() if not k.startswith("AGY_")}
            env["HOME"] = str(home)
            env["AGY_BIN"] = str(mock_agy)
            if extra_env:
                env.update(extra_env)
            return subprocess.run([str(SWARM_LAUNCHER)] + args, env=env, text=True, capture_output=True)

        # Default launch: pinned Neon High, --sandbox, verified --settings, ZERO --dangerously-skip-permissions, AGY_ROLE unset
        p_ok = run_swarm(full_home, ["-p", "/swarm test"], extra_env={"AGY_ROLE": "implementer"})
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
        data = json.loads(p_ok.stdout)
        argv = data["argv"]
        self.assertNotIn("--dangerously-skip-permissions", argv)
        self.assertIn("--sandbox", argv)
        self.assertEqual(argv[:4], ["--model", "gemini-4-neon-high", "--effort", "high"])
        self.assertIsNone(data["env"]["AGY_ROLE"])
        self.assertEqual(data["env"]["AGY_EXECUTION_MODE"], "swarm")
        self.assertEqual(data["env"]["AGY_REQUESTED_ROLE"], "swarm-coordinator")
        settings = json.loads(argv[argv.index("--settings") + 1])
        deny = settings["permissions"]["deny"]
        for rule in ("invoke_subagent(*)", "define_subagent(*)", "manage_subagents(*)", "run_workflow(*)"):
            self.assertIn(rule, deny)
        self.assertNotIn("swarm(*)", deny)

        # Escalation launch: pinned Neon XHigh
        p_esc = run_swarm(full_home, ["--escalation", "-p", "/swarm esc"])
        self.assertEqual(p_esc.returncode, 0, p_esc.stderr)
        data_esc = json.loads(p_esc.stdout)
        self.assertEqual(data_esc["argv"][:4], ["--model", "gemini-4-neon-xhigh", "--effort", "xhigh"])
        self.assertEqual(data_esc["env"]["AGY_REQUESTED_ROLE"], "swarm-coordinator-escalation")

        # Reject blanket permission bypass, override flags, sandbox disable, hostile settings
        for bad_args in (
            ["--dangerously-skip-permissions", "-p", "hi"],
            ["-dangerously-skip-permissions=true", "-p", "hi"],
            ["--model", "gemini-4-hydrogen-high"],
            ["--effort", "low"],
            ["--agent", "auditor"],
            ["--mode", "auto"],
            ["--sandbox=false"],
            ["-sandbox=0"],
            ["--settings", '{"disableAllHooks":true}'],
            ["--settings", '{"permissions":{"allow":["write_file(*)"]}}'],
            ["--settings", '{"permissions":{"defaultMode":"bypassPermissions"}}'],
            ["--settings", '{"toolPermission":"always-proceed"}'],
        ):
            p_bad = run_swarm(full_home, bad_args)
            self.assertNotEqual(p_bad.returncode, 0, f"agy-swarm unexpectedly accepted {bad_args!r}: {p_bad.stdout}")

        # Hydrogen-only account MUST fail closed on agy-swarm (no silent substitution)
        p_hydro = run_swarm(hydro_home, ["-p", "/swarm test"])
        self.assertNotEqual(p_hydro.returncode, 0, f"hydrogen-only allowed agy-swarm: {p_hydro.stdout}")

        # Symlinked --settings file rejected by agy-swarm
        real_cfg = self.root / "real_settings.json"
        real_cfg.write_text('{"colorScheme":"dark"}', encoding="utf-8")
        sym_cfg = self.root / "sym_settings.json"
        os.symlink(real_cfg, sym_cfg)
        p_sym = run_swarm(full_home, ["--settings", str(sym_cfg), "-p", "/swarm hi"])
        self.assertNotEqual(p_sym.returncode, 0, f"agy-swarm accepted symlinked --settings: {p_sym.stdout}")

        # Existing Hydrogen-only agy-role behavior remains intact
        env_h = {k: v for k, v in os.environ.items() if not k.startswith("AGY_")}
        env_h["HOME"] = str(hydro_home)
        env_h["AGY_BIN"] = str(mock_agy)
        p_h_role = subprocess.run([str(ROLE_LAUNCHER), "implementer", "-p", "hi"], env=env_h, text=True, capture_output=True)
        self.assertEqual(p_h_role.returncode, 0, p_h_role.stderr)
        h_argv = json.loads(p_h_role.stdout)["argv"]
        self.assertEqual(h_argv[:6], ["--agent", "implementer", "--model", "gemini-4-hydrogen-high", "--effort", "high"])

        # Deployed agy02-swarm must NOT invoke agy02 or pass --dangerously-skip-permissions
        if DEPLOYED_AGY02_SWARM.is_file():
            fake_home = self.root / "fake_real_home"
            (fake_home / ".local" / "bin").mkdir(parents=True)
            (fake_home / ".local" / "state" / "agy02").mkdir(parents=True)
            dev_home = fake_home / ".local" / "share" / "agy02-profile" / "home"
            (dev_home / ".gemini" / "config" / "bin").mkdir(parents=True)
            (dev_home / ".gemini" / "config" / "account_profile.json").write_text(
                (full_home / ".gemini" / "config" / "account_profile.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            os.symlink(SWARM_LAUNCHER, dev_home / ".gemini" / "config" / "bin" / "agy-swarm")
            # Mock agy02-profile-start as harmless no-op
            pstart = fake_home / ".local" / "bin" / "agy02-profile-start"
            pstart.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            os.chmod(pstart, 0o755)
            # Trap script if agy02 is ever called
            trap_agy02 = fake_home / ".local" / "bin" / "agy02"
            trap_agy02.write_text("#!/usr/bin/env bash\necho CALLED_AGY02 >&2\nexit 99\n", encoding="utf-8")
            os.chmod(trap_agy02, 0o755)

            env_dep = {k: v for k, v in os.environ.items() if not k.startswith("AGY_")}
            env_dep["MAESTRUM_REAL_HOME"] = str(fake_home)
            env_dep["MAESTRUM_REAL_AGY"] = str(mock_agy)
            p_dep = subprocess.run([str(DEPLOYED_AGY02_SWARM), "-p", "/swarm hi"], env=env_dep, text=True, capture_output=True)
            self.assertEqual(p_dep.returncode, 0, f"deployed agy02-swarm failed: {p_dep.stderr}")
            dep_data = json.loads(p_dep.stdout)
            self.assertNotIn("--dangerously-skip-permissions", dep_data["argv"])
            self.assertIn("--sandbox", dep_data["argv"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
