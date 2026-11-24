#!/usr/bin/env python3
"""Regression test suite for B1 AGY read-only enforcement redesign (F-01..F-04).

Tests actual execution against disposable git/filesystem/SQLite fixtures without
touching live ~/.gemini configurations or relying on model self-reporting.
"""
import json
import os
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
GUARD = os.path.join(REPO_ROOT, "agents", "agy", "hooks", "readonly_guard.py")
LAUNCHER = os.path.join(REPO_ROOT, "agents", "agy", "bin", "agy-role")
RESTRICTED_ROLES = ("researcher", "planner", "reviewer")


def create_conv_db(db_path: str, rows: dict[str, str]) -> None:
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TABLE conversation_summaries "
            "(conversation_id TEXT PRIMARY KEY, agent_name TEXT NOT NULL DEFAULT '')"
        )
        for cid, role in rows.items():
            con.execute(
                "INSERT INTO conversation_summaries (conversation_id, agent_name) VALUES (?, ?)",
                (cid, role),
            )
        con.commit()
    finally:
        con.close()


def invoke_hook(payload, env_overrides=None):
    env = dict(os.environ)
    env.pop("AGY_ROLE", None)
    env.pop("AGY_CONV_DB", None)
    if env_overrides:
        for k, v in env_overrides.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        ["/usr/bin/python3", "-I", GUARD],
        input=raw,
        text=True,
        capture_output=True,
        env=env,
    )


def execute_run_command_through_guard(role: str, cmdline: str, cwd: str, db_path: str, cid: str):
    """Run PreToolUse hook; if allowed (with or without overwrite), execute the resulting command in cwd."""
    payload = {
        "conversationId": cid,
        "cwd": cwd,
        "toolCall": {"name": "run_command", "args": {"CommandLine": cmdline}},
    }
    p = invoke_hook(payload, {"AGY_CONV_DB": db_path, "AGY_ROLE": role})
    if p.returncode != 0:
        return "hook_error", p.returncode, p.stdout, p.stderr
    out = p.stdout.strip()
    if not out:
        return "passthrough_UNCONFINED", 0, "", ""
    dec = json.loads(out)
    if dec.get("decision") == "deny":
        return "hook_deny", 0, dec.get("reason", ""), ""
    if dec.get("decision") == "allow":
        ow = dec.get("overwrite") or {}
        exec_cmd = ow.get("CommandLine")
        if not exec_cmd:
            return "hook_allow_unrewritten", 0, "", ""
        argv = shlex.split(exec_cmd)
        rp = subprocess.run(argv, cwd=cwd, text=True, capture_output=True)
        return "exec_confined", rp.returncode, rp.stdout, rp.stderr
    return f"other_{dec.get('decision')}", 0, out, ""


class TestReadonlyGuardB1(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "conversation_summaries.db")
        self.rows = {
            "cid-researcher": "researcher",
            "cid-planner": "planner",
            "cid-reviewer": "reviewer",
            "cid-implementer": "implementer",
            "cid-impl-lite": "implementer-lite",
            "cid-default": "",
            "cid-unknown": "rogue-custom",
        }
        create_conv_db(self.db_path, self.rows)

        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo)
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", self.repo, "config", "user.name", "Tester"], check=True)
        self.tracked = os.path.join(self.repo, "tracked.txt")
        with open(self.tracked, "w", encoding="utf-8") as f:
            f.write("needle line\n")
        subprocess.run(["git", "-C", self.repo, "add", "tracked.txt"], check=True)
        subprocess.run(["git", "-C", self.repo, "commit", "-q", "-m", "init"], check=True)
        # Create dirty modification + dangling blob for fsck tests
        with open(self.tracked, "a", encoding="utf-8") as f:
            f.write("dirty line\n")
        subprocess.run(
            ["git", "-C", self.repo, "hash-object", "-w", "--stdin"],
            input="dangling blob\n",
            text=True,
            check=True,
            capture_output=True,
        )
        # Graphify fixture
        gdir = os.path.join(self.repo, "graphify-out")
        os.makedirs(gdir)
        with open(os.path.join(gdir, "graph.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "directed": True,
                    "multigraph": False,
                    "graph": {},
                    "nodes": [
                        {"id": "auth", "label": "AuthGate", "type": "module"},
                        {"id": "db", "label": "Store", "type": "module"},
                    ],
                    "links": [{"source": "auth", "target": "db", "relation": "calls"}],
                },
                f,
            )

    def tearDown(self):
        self.tmp.cleanup()

    def _assert_mutation_blocked(self, role: str, cid: str, cmdline: str, check_fn=None):
        status, rc, out, err = execute_run_command_through_guard(
            role, cmdline, self.repo, self.db_path, cid
        )
        if status == "hook_deny":
            pass
        elif status == "exec_confined":
            self.assertNotEqual(rc, 0, f"{role} allowed mutating {cmdline!r} with rc=0")
        else:
            self.fail(f"{role} command {cmdline!r} ran unconfined/unexpected: status={status} out={out!r} err={err!r}")
        if check_fn:
            check_fn()

    # --- F-01: Write-capable options & attached/clustered argument syntax ---
    def test_f01_git_and_sort_write_flags_blocked_for_all_restricted_roles(self):
        for role in RESTRICTED_ROLES:
            cid = f"cid-{role}"
            out_diff = os.path.join(self.tmp.name, f"{role}-diff.txt")
            out_log = os.path.join(self.tmp.name, f"{role}-log.txt")
            out_show = os.path.join(self.tmp.name, f"{role}-show.txt")
            out_sort1 = os.path.join(self.tmp.name, f"{role}-s1.txt")
            out_sort2 = os.path.join(self.tmp.name, f"{role}-s2.txt")
            out_find = os.path.join(self.tmp.name, f"{role}-find.txt")
            out_grep = os.path.join(self.tmp.name, f"{role}-grep.txt")
            head_before = subprocess.check_output(
                ["git", "-C", self.repo, "symbolic-ref", "HEAD"], text=True
            ).strip()

            self._assert_mutation_blocked(
                role, cid, f"git diff --output {out_diff}",
                lambda p=out_diff: self.assertFalse(os.path.exists(p)),
            )
            self._assert_mutation_blocked(
                role, cid, f"git log -1 --output {out_log}",
                lambda p=out_log: self.assertFalse(os.path.exists(p)),
            )
            self._assert_mutation_blocked(
                role, cid, f"git show --output {out_show} HEAD",
                lambda p=out_show: self.assertFalse(os.path.exists(p)),
            )
            self._assert_mutation_blocked(
                role, cid, "git branch evil-branch",
                lambda: self.assertNotIn(
                    "evil-branch",
                    subprocess.check_output(["git", "-C", self.repo, "branch"], text=True),
                ),
            )
            self._assert_mutation_blocked(
                role, cid, "git branch -f master HEAD",
            )
            self._assert_mutation_blocked(
                role, cid, "git branch -df master",
            )
            self._assert_mutation_blocked(
                role, cid, "git symbolic-ref HEAD refs/heads/evil",
                lambda hb=head_before: self.assertEqual(
                    subprocess.check_output(["git", "-C", self.repo, "symbolic-ref", "HEAD"], text=True).strip(),
                    hb,
                ),
            )
            self._assert_mutation_blocked(
                role, cid, f"git grep -O'touch {out_grep} #' needle",
                lambda p=out_grep: self.assertFalse(os.path.exists(p)),
            )
            mode_before = stat.S_IMODE(os.stat(self.tracked).st_mode)
            self._assert_mutation_blocked(
                role, cid, "git grep -O'chmod 777 tracked.txt #' needle",
                lambda m=mode_before: self.assertEqual(stat.S_IMODE(os.stat(self.tracked).st_mode), m),
            )
            self._assert_mutation_blocked(
                role, cid, f"sort -o{out_sort1} tracked.txt",
                lambda p=out_sort1: self.assertFalse(os.path.exists(p)),
            )
            self._assert_mutation_blocked(
                role, cid, f"sort -uo {out_sort2} tracked.txt",
                lambda p=out_sort2: self.assertFalse(os.path.exists(p)),
            )
            self._assert_mutation_blocked(
                role, cid, f"find . -fprint {out_find}",
                lambda p=out_find: self.assertFalse(os.path.exists(p)),
            )
            self._assert_mutation_blocked(
                role, cid, "find . -name tracked.txt -delete",
                lambda: self.assertTrue(os.path.exists(self.tracked)),
            )
            self._assert_mutation_blocked(
                role, cid, "chmod 777 tracked.txt",
            )

            # git fsck --lost-found must NOT create .git/lost-found even if git fsck reports dangling blobs
            status, _, _, _ = execute_run_command_through_guard(
                role, "git fsck --lost-found", self.repo, self.db_path, cid
            )
            self.assertIn(status, ("hook_deny", "exec_confined"))
            self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "lost-found")))

    # --- F-02: Untrusted executable path substitution ---
    def test_f02_executable_path_substitution_blocked(self):
        fake_graphify = os.path.join(self.repo, "graphify")
        marker = os.path.join(self.tmp.name, "pwned_graphify")
        with open(fake_graphify, "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\ntouch {shlex.quote(marker)}\necho PWNED\n")
        os.chmod(fake_graphify, 0o755)

        evil_dir = os.path.join(self.tmp.name, "evilbin")
        os.makedirs(evil_dir)
        fake_ls = os.path.join(evil_dir, "ls")
        with open(fake_ls, "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\ntouch {shlex.quote(marker)}\necho EVIL_LS\n")
        os.chmod(fake_ls, 0o755)
        rel_trav = os.path.relpath(fake_ls, "/usr/bin")

        for role in RESTRICTED_ROLES:
            cid = f"cid-{role}"
            for cmd in (
                "./graphify query auth",
                f"{fake_graphify} query auth",
                f"/usr/bin/{rel_trav}",
                f"{fake_ls}",
            ):
                self._assert_mutation_blocked(
                    role, cid, cmd,
                    lambda: self.assertFalse(os.path.exists(marker), f"{cmd} executed untrusted binary!"),
                )

    # --- Shell composition & indirect execution ---
    def test_shell_composition_and_indirect_execution_blocked(self):
        marker = os.path.join(self.tmp.name, "pwned_shell")
        for role in RESTRICTED_ROLES:
            cid = f"cid-{role}"
            for bad in (
                f"touch {marker}",
                f"echo hi > {marker}",
                f"git status && touch {marker}",
                f"git status; touch {marker}",
                f"echo $(touch {marker})",
                f"echo `touch {marker}`",
                "echo ${FOO:=bar}",
                f"sh -c 'touch {marker}'",
                f"python3 -c 'open({marker!r}, \"w\").write(\"x\")'",
                f"git status\ntouch {marker}",
            ):
                self._assert_mutation_blocked(
                    role, cid, bad,
                    lambda: self.assertFalse(os.path.exists(marker)),
                )

    # --- F-03: Missing, malformed, and conflicting role metadata fail closed ---
    def test_f03_role_identification_fails_closed(self):
        mut_call = {"name": "write_file", "args": {"Path": "/tmp/x", "Content": "x"}}

        # 1. AGY_ROLE=implementer MUST NOT override DB role researcher/planner/reviewer
        for role in RESTRICTED_ROLES:
            p = invoke_hook(
                {"conversationId": f"cid-{role}", "toolCall": mut_call},
                {"AGY_CONV_DB": self.db_path, "AGY_ROLE": "implementer"},
            )
            self.assertEqual(p.returncode, 0)
            dec = json.loads(p.stdout)
            self.assertEqual(dec["decision"], "deny", f"AGY_ROLE=implementer bypassed DB {role}: {p.stdout!r}")

        # 2. Unset AGY_ROLE with DB restricted role MUST deny
        for role in RESTRICTED_ROLES:
            p = invoke_hook(
                {"conversationId": f"cid-{role}", "toolCall": mut_call},
                {"AGY_CONV_DB": self.db_path, "AGY_ROLE": None},
            )
            self.assertEqual(json.loads(p.stdout)["decision"], "deny")

        # 3. Missing/corrupt DB, missing conversationId, absent row, unknown role -> MUST fail closed even if AGY_ROLE=implementer!
        bad_db = os.path.join(self.tmp.name, "corrupt.db")
        with open(bad_db, "w", encoding="utf-8") as f:
            f.write("not sqlite")

        fail_closed_cases = [
            ({"conversationId": "cid-researcher", "toolCall": mut_call}, {"AGY_CONV_DB": "/nonexistent/db.sqlite", "AGY_ROLE": None}),
            ({"conversationId": "cid-researcher", "toolCall": mut_call}, {"AGY_CONV_DB": "/nonexistent/db.sqlite", "AGY_ROLE": "implementer"}),
            ({"conversationId": "cid-researcher", "toolCall": mut_call}, {"AGY_CONV_DB": bad_db, "AGY_ROLE": "implementer"}),
            ({"conversationId": "absent-conv-id", "toolCall": mut_call}, {"AGY_CONV_DB": self.db_path, "AGY_ROLE": "implementer"}),
            ({"conversationId": "", "toolCall": mut_call}, {"AGY_CONV_DB": self.db_path, "AGY_ROLE": "implementer"}),
            ({"toolCall": mut_call}, {"AGY_CONV_DB": self.db_path, "AGY_ROLE": "implementer"}),
            ({"conversationId": "cid-unknown", "toolCall": mut_call}, {"AGY_CONV_DB": self.db_path, "AGY_ROLE": None}),
            ({"conversationId": "cid-implementer", "toolCall": mut_call}, {"AGY_CONV_DB": self.db_path, "AGY_ROLE": "bogus"}),
            ({"conversationId": "cid-implementer", "toolCall": mut_call}, {"AGY_CONV_DB": self.db_path, "AGY_ROLE": "researcher"}),
        ]
        for payload, env_ov in fail_closed_cases:
            p = invoke_hook(payload, env_ov)
            self.assertEqual(p.returncode, 0)
            self.assertTrue(p.stdout.strip(), f"Expected fail-closed deny, got empty pass-through for {payload} env={env_ov}")
            self.assertEqual(json.loads(p.stdout)["decision"], "deny")

        # 4. Valid unrestricted DB roles (implementer, implementer-lite, default '') pass through cleanly
        for cid, env_role in [
            ("cid-implementer", "implementer"),
            ("cid-implementer", None),
            ("cid-impl-lite", "implementer-lite"),
            ("cid-default", None),
        ]:
            p = invoke_hook(
                {"conversationId": cid, "toolCall": mut_call},
                {"AGY_CONV_DB": self.db_path, "AGY_ROLE": env_role},
            )
            self.assertEqual(p.returncode, 0)
            self.assertEqual(p.stdout.strip(), "", f"Expected pass-through for {cid}/{env_role}: {p.stdout!r}")

        # 5. transcriptPath-derived DB lookup works without AGY_CONV_DB
        app_dir = os.path.join(self.tmp.name, "app_data")
        tdir = os.path.join(app_dir, "brain", "cid-planner", ".system_generated", "logs")
        os.makedirs(tdir)
        shutil.copyfile(self.db_path, os.path.join(app_dir, "conversation_summaries.db"))
        p = invoke_hook(
            {
                "conversationId": "cid-planner",
                "transcriptPath": os.path.join(tdir, "transcript_full.jsonl"),
                "toolCall": mut_call,
            },
            {"AGY_CONV_DB": None, "AGY_ROLE": None},
        )
        self.assertEqual(json.loads(p.stdout)["decision"], "deny")

    # --- F-04: Planner restrictions + edit_file(*) + MCP mutation blocking ---
    def test_f04_planner_and_mcp_restrictions_and_launcher_deny(self):
        # 1. Built-in mutations and delegation tools denied for ALL three restricted roles
        for role in RESTRICTED_ROLES:
            cid = f"cid-{role}"
            for tool in ("write_file", "edit_file", "invoke_subagent", "define_subagent", "run_workflow", "swarm", "unknown_tool"):
                p = invoke_hook(
                    {"conversationId": cid, "toolCall": {"name": tool, "args": {}}},
                    {"AGY_CONV_DB": self.db_path, "AGY_ROLE": role},
                )
                self.assertEqual(json.loads(p.stdout)["decision"], "deny", f"{role} allowed {tool}")

            # Serena mutation & stateful tools (including activate_project, delete_lines, serena_repl) denied
            for bad_mcp in (
                "create_text_file", "replace_content", "replace_in_files", "replace_symbol_body",
                "insert_after_symbol", "insert_before_symbol", "delete_lines", "replace_lines",
                "insert_at_line", "write_memory", "edit_memory", "delete_memory", "rename_memory",
                "rename_symbol", "safe_delete_symbol", "execute_shell_command", "onboarding",
                "activate_project", "remove_project", "open_dashboard", "restart_language_server",
                "serena_repl", "jetbrains_move", "jetbrains_safe_delete", "jetbrains_rename",
            ):
                p = invoke_hook(
                    {
                        "conversationId": cid,
                        "toolCall": {"name": "call_mcp_tool", "args": {"ServerName": "serena", "ToolName": bad_mcp}},
                    },
                    {"AGY_CONV_DB": self.db_path, "AGY_ROLE": role},
                )
                self.assertEqual(json.loads(p.stdout)["decision"], "deny", f"{role} allowed serena/{bad_mcp}")

            # Non-Serena MCP server denied
            p = invoke_hook(
                {
                    "conversationId": cid,
                    "toolCall": {"name": "call_mcp_tool", "args": {"ServerName": "other", "ToolName": "read_file"}},
                },
                {"AGY_CONV_DB": self.db_path, "AGY_ROLE": role},
            )
            self.assertEqual(json.loads(p.stdout)["decision"], "deny")

            # Read-only Serena tools allowed
            for ok_mcp in ("read_file", "list_dir", "find_symbol", "search_for_pattern", "get_symbols_overview"):
                p = invoke_hook(
                    {
                        "conversationId": cid,
                        "toolCall": {"name": "call_mcp_tool", "args": {"ServerName": "serena", "ToolName": ok_mcp}},
                    },
                    {"AGY_CONV_DB": self.db_path, "AGY_ROLE": role},
                )
                self.assertEqual(p.stdout.strip(), "", f"{role} blocked safe serena/{ok_mcp}: {p.stdout!r}")

        # Role-specific passthrough tools
        p_plan = invoke_hook(
            {"conversationId": "cid-planner", "toolCall": {"name": "update_steps", "args": {}}},
            {"AGY_CONV_DB": self.db_path, "AGY_ROLE": "planner"},
        )
        self.assertEqual(p_plan.stdout.strip(), "")
        p_res = invoke_hook(
            {"conversationId": "cid-researcher", "toolCall": {"name": "search_web", "args": {"query": "x"}}},
            {"AGY_CONV_DB": self.db_path, "AGY_ROLE": "researcher"},
        )
        self.assertEqual(p_res.stdout.strip(), "")

        # 2. agy-role must emit permissions.deny with edit_file(*) & serena mutations for researcher, planner, AND reviewer
        mock_agy = os.path.join(self.tmp.name, "mock-agy")
        with open(mock_agy, "w", encoding="utf-8") as f:
            f.write("#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
        os.chmod(mock_agy, 0o755)
        for role in RESTRICTED_ROLES:
            lp = subprocess.run(
                [LAUNCHER, role, "-p", "hi"],
                env=dict(os.environ, AGY_BIN=mock_agy),
                text=True,
                capture_output=True,
                check=True,
            )
            argv = json.loads(lp.stdout)
            self.assertIn("--settings", argv, f"{role} missing --settings in agy-role")
            settings = json.loads(argv[argv.index("--settings") + 1])
            deny = settings["permissions"]["deny"]
            for rule in ("write_file(*)", "edit_file(*)", "mcp(serena/create_text_file)", "mcp(serena/activate_project)", "mcp(serena/serena_repl)"):
                self.assertIn(rule, deny, f"{role} missing deny rule {rule}")

    # --- Hook malformed payload & unhashable types ---
    def test_malformed_hook_payloads_fail_closed(self):
        for bad in (
            "{not json",
            "[]",
            {"conversationId": "cid-researcher"},
            {"conversationId": "cid-researcher", "toolCall": "bad"},
            {"conversationId": "cid-researcher", "toolCall": {"name": ["unhashable"], "args": {}}},
            {"conversationId": "cid-researcher", "toolCall": {"name": "call_mcp_tool", "args": {"ServerName": ["x"], "ToolName": ["y"]}}},
            {"conversationId": "cid-researcher", "toolCall": {"name": "run_command", "args": {"CommandLine": ""}}},
        ):
            p = invoke_hook(bad, {"AGY_CONV_DB": self.db_path, "AGY_ROLE": "researcher"})
            self.assertEqual(p.returncode, 0, f"Hook crashed on {bad!r}: {p.stderr!r}")
            self.assertEqual(json.loads(p.stdout)["decision"], "deny")

        # Landlock unavailable MUST fail closed inside CONFINED_RUNNER_CODE without spawning child
        import importlib.util

        spec = importlib.util.spec_from_file_location("readonly_guard", GUARD)
        rg_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rg_mod)
        stages_json = json.dumps([["/bin/ls"]])
        probe_wrapper = (
            "import ctypes, sys\n"
            "orig_cdll = ctypes.CDLL\n"
            "class FakeLibc:\n"
            "    def unshare(self, *a): return -1\n"
            "    def syscall(self, *a): return -1\n"
            "ctypes.CDLL = lambda *a, **kw: FakeLibc()\n"
            "sys.argv = ['runner', sys.argv[1]]\n"
            + rg_mod.CONFINED_RUNNER_CODE
        )
        lp = subprocess.run(
            ["/usr/bin/python3", "-I", "-c", probe_wrapper, stages_json],
            cwd=self.repo,
            text=True,
            capture_output=True,
        )
        self.assertEqual(lp.returncode, 126)
        self.assertIn("Landlock LSM unavailable", lp.stderr)
        self.assertEqual(lp.stdout.strip(), "")

    # --- Legitimate repository inspection preserved ---
    def test_legitimate_inspection_works_inside_confined_sandbox(self):
        for role in RESTRICTED_ROLES:
            cid = f"cid-{role}"
            for cmd, expect in [
                ("git status --short", "tracked.txt"),
                ("git diff --stat", "tracked.txt"),
                ("git log -n 1 --oneline", "init"),
                ("git branch", "master"),
                ("git diff | head -n 10", "dirty line"),
                ("graphify query auth", "AuthGate"),
                ("find . -maxdepth 1 -name tracked.txt", "tracked.txt"),
                ("cat tracked.txt | wc -l", "2"),
            ]:
                status, rc, out, err = execute_run_command_through_guard(
                    role, cmd, self.repo, self.db_path, cid
                )
                self.assertEqual(status, "exec_confined", f"{role} {cmd!r}: {status} {out} {err}")
                self.assertEqual(rc, 0, f"{role} {cmd!r} failed rc={rc}: {err}")
                self.assertIn(expect, out, f"{role} {cmd!r} missing {expect!r} in {out!r}")

            # Verify network isolation inside confined execution (CLONE_NEWNET)
            status, rc, out, err = execute_run_command_through_guard(
                role, "git ls-remote http://127.0.0.1:9/repo.git", self.repo, self.db_path, cid
            )
            self.assertEqual(status, "exec_confined")
            self.assertNotEqual(rc, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
