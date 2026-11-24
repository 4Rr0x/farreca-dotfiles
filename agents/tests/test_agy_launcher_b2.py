#!/usr/bin/env python3
"""Adversarial regression test suite for B2 AGY launcher & delegation remediation (F-05..F-07)."""
import json
import os
import re
import subprocess
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
LAUNCHER = os.path.join(REPO_ROOT, "agents", "agy", "bin", "agy-role")
GUARD = os.path.join(REPO_ROOT, "agents", "agy", "hooks", "readonly_guard.py")
AGENTS_DIR = os.path.join(REPO_ROOT, "agents", "agy", "agents")
GEMINI_MD = os.path.join(REPO_ROOT, "agents", "shared", "GEMINI.md")

ROLE_SPECS = {
    "researcher": ("gemini-4-hydrogen-low", "low", True),
    "implementer-lite": ("gemini-4-hydrogen-medium", "medium", False),
    "implementer": ("gemini-4-hydrogen-high", "high", False),
    "planner": ("gemini-4-hydrogen-xhigh", "xhigh", True),
    "reviewer": ("gemini-4-hydrogen-xhigh", "xhigh", True),
}

EXPECTED_AGENT_TOOLS = {
    "researcher": ["read_file", "run_command", "search_web"],
    "implementer-lite": ["read_file", "write_file", "edit_file", "run_command"],
    "implementer": ["read_file", "write_file", "edit_file", "run_command"],
    "planner": ["read_file", "run_command", "update_steps", "ask_question"],
    "reviewer": ["read_file", "run_command"],
}

DELEGATION_DENY_RULES = (
    "invoke_subagent(*)",
    "define_subagent(*)",
    "manage_subagents(*)",
    "run_workflow(*)",
    "swarm(*)",
)

B1_READONLY_DENY_RULES = (
    "write_file(*)",
    "edit_file(*)",
    "mcp(serena/create_text_file)",
    "mcp(serena/replace_content)",
    "mcp(serena/execute_shell_command)",
    "mcp(serena/activate_project)",
    "mcp(serena/serena_repl)",
)


class TestAgyLauncherB2(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mock_agy = os.path.join(self.tmp.name, "mock-agy")
        with open(self.mock_agy, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "print(json.dumps({'role_env': os.environ.get('AGY_ROLE', ''), 'argv': sys.argv[1:]}))\n"
            )
        os.chmod(self.mock_agy, 0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def run_launcher(self, args):
        env = dict(os.environ, AGY_BIN=self.mock_agy)
        return subprocess.run(
            [LAUNCHER] + args,
            env=env,
            text=True,
            capture_output=True,
        )

    def assert_rejected(self, args, msg=""):
        p = self.run_launcher(args)
        self.assertNotEqual(
            p.returncode, 0, f"Expected failure for {args!r} {msg}; got stdout={p.stdout!r}"
        )
        return p

    def test_role_mapping_and_interactive_non_interactive(self):
        for role, (model, effort, restricted) in ROLE_SPECS.items():
            # Interactive invocation with no extra flags
            p_int = self.run_launcher([role])
            self.assertEqual(p_int.returncode, 0, f"{role} interactive failed: {p_int.stderr}")
            data_int = json.loads(p_int.stdout)
            self.assertEqual(data_int["role_env"], role)
            self.assertEqual(
                data_int["argv"][:6],
                ["--agent", role, "--model", model, "--effort", effort],
            )
            self.assertIn("--settings", data_int["argv"])
            s_int = json.loads(data_int["argv"][data_int["argv"].index("--settings") + 1])
            deny_int = s_int["permissions"]["deny"]
            for rule in DELEGATION_DENY_RULES:
                self.assertIn(rule, deny_int)
            if restricted:
                for rule in B1_READONLY_DENY_RULES:
                    self.assertIn(rule, deny_int)

            # Non-interactive invocation
            p_ni = self.run_launcher([role, "-p", "inspect status", "--output-format", "json"])
            self.assertEqual(p_ni.returncode, 0, f"{role} -p failed: {p_ni.stderr}")
            argv_ni = json.loads(p_ni.stdout)["argv"]
            self.assertEqual(argv_ni[-4:], ["-p", "inspect status", "--output-format", "json"])

        # Unknown / missing / flag-like roles fail closed
        for bad_role_args in ([], ["unknown"], [""], ["--model"], ["-p"]):
            self.assert_rejected(bad_role_args)

        # Help succeeds with 0
        for h in ("-h", "--help"):
            ph = self.run_launcher([h])
            self.assertEqual(ph.returncode, 0)

    def test_f05_override_flags_rejected_all_syntaxes(self):
        override_cases = [
            ["-model", "claude-sonnet-4-6"],
            ["--model", "claude-sonnet-4-6"],
            ["-model=claude-sonnet-4-6"],
            ["--model=claude-sonnet-4-6"],
            ["-model="],
            ["--model="],
            ["-effort", "max"],
            ["--effort", "low"],
            ["-effort=max"],
            ["--effort=low"],
            ["-agent", "planner"],
            ["--agent", "implementer"],
            ["-agent=planner"],
            ["--agent=implementer"],
            ["-p", "hi", "-model", "claude-opus-4-6-thinking"],
            ["--output-format", "json", "-agent", "researcher", "-p", "hi"],
        ]
        for case in override_cases:
            self.assert_rejected(["implementer"] + case, "F-05 override must fail closed")

    def test_f05_unsupported_flags_subcommands_and_positionals_rejected(self):
        bad_cases = [
            ["--dangerously-skip-permissions", "-p", "hi"],
            ["-dangerously-skip-permissions", "-p", "hi"],
            ["--dangerously-skip-permissions=true", "-p", "hi"],
            ["--mode", "auto", "-p", "hi"],
            ["-mode=accept-edits", "-p", "hi"],
            ["--remote-agent", "-p", "hi"],
            ["-remote-control"],
            ["--unknown-flag", "-p", "hi"],
            ["-x", "-p", "hi"],
            ["---model", "foo"],
            ["-"],
            ["agents"],
            ["models"],
            ["mcp", "list"],
            ["install"],
            ["update"],
            ["acp"],
            ["positional-arg"],
            ["-p"],
            ["--settings"],
            ["--add-dir"],
            ["-c=notabool"],
        ]
        for case in bad_cases:
            self.assert_rejected(["researcher"] + case)

    def test_f05_flag_names_vs_values_and_exact_arg_preservation(self):
        # Prompt strings resembling protected flags must work cleanly without shell eval
        tricky_prompts = [
            "--model",
            "--model claude-sonnet-4-6",
            "-agent=planner",
            "--effort max --settings {}",
            "line1\n$(touch /tmp/pwned)\n`id`; rm -rf /",
        ]
        for prompt in tricky_prompts:
            p = self.run_launcher(
                ["researcher", "-p", prompt, "--add-dir", "/tmp/dir with spaces", "--output-format", "json"]
            )
            self.assertEqual(p.returncode, 0, f"Prompt {prompt!r} failed: {p.stderr}")
            argv = json.loads(p.stdout)["argv"]
            idx = argv.index("-p")
            self.assertEqual(argv[idx + 1], prompt)
            didx = argv.index("--add-dir")
            self.assertEqual(argv[didx + 1], "/tmp/dir with spaces")

        # Attached prompt value containing protected flag text
        p_att = self.run_launcher(["implementer", "-p=--model", "--sandbox"])
        self.assertEqual(p_att.returncode, 0, p_att.stderr)
        argv_att = json.loads(p_att.stdout)["argv"]
        self.assertIn("-p=--model", argv_att)
        self.assertIn("--sandbox", argv_att)

        # '-p --model foo' -> -p takes '--model', leaving 'foo' as unexpected positional -> reject!
        self.assert_rejected(["researcher", "-p", "--model", "foo"])
        # '-c --model' -> -c is boolean, so '--model' is parsed as override flag -> reject!
        self.assert_rejected(["researcher", "-c", "--model", "claude-sonnet-4-6"])

    def test_f05_argument_separator_matches_agy_behavior(self):
        # AGY 1.5.16 rejects any positional args after '--'
        self.assert_rejected(["implementer", "-p", "ok", "--", "--model", "literal-arg"])
        self.assert_rejected(["implementer", "--", "-p", "hi"])
        self.assert_rejected(["researcher", "--", "hello"])
        # Standalone trailing '--' with no positional args matches AGY
        p = self.run_launcher(["implementer", "-p", "ok", "--"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["argv"][-1], "--")

    def test_f06_settings_spellings_duplicates_and_malformed(self):
        valid_json = '{"colorScheme":"light","useTerminalCursor":true,"permissions":{"deny":["command(curl)"]}}'
        settings_file = os.path.join(self.tmp.name, "caller.json")
        with open(settings_file, "w", encoding="utf-8") as f:
            f.write(valid_json)

        for role in ("researcher", "implementer"):
            for args in (
                ["--settings", valid_json],
                ["-settings", valid_json],
                [f"--settings={valid_json}"],
                [f"-settings={valid_json}"],
                ["--settings", settings_file],
                [f"-settings={settings_file}"],
            ):
                p = self.run_launcher([role] + args + ["-p", "hi"])
                self.assertEqual(p.returncode, 0, f"{role} {args} failed: {p.stderr}")
                argv = json.loads(p.stdout)["argv"]
                self.assertEqual(argv.count("--settings"), 1)
                merged = json.loads(argv[argv.index("--settings") + 1])
                self.assertEqual(merged["colorScheme"], "light")
                self.assertTrue(merged["useTerminalCursor"])
                self.assertIn("command(curl)", merged["permissions"]["deny"])
                for rule in DELEGATION_DENY_RULES:
                    self.assertIn(rule, merged["permissions"]["deny"])
                if role == "researcher":
                    for rule in B1_READONLY_DENY_RULES:
                        self.assertIn(rule, merged["permissions"]["deny"])

            # Duplicate settings rejected across all spellings for BOTH restricted and unrestricted roles
            for dup_args in (
                ["--settings", valid_json, "--settings", "{}"],
                ["-settings", valid_json, "--settings={}"],
                ["-settings={}", "--settings", valid_json],
                ["-settings={}", "-settings={}"],
            ):
                self.assert_rejected([role] + dup_args + ["-p", "hi"])

            # Malformed / empty / non-object / missing-file settings fail closed
            for bad_s in (
                "",
                "{not-json",
                "[]",
                '"string"',
                "123",
                os.path.join(self.tmp.name, "missing.json"),
                self.tmp.name,
                '{"permissions":"not-dict"}',
                '{"permissions":{"deny":"not-list"}}',
                '{"permissions":{"deny":[123]}}',
                '{"permissions":{"deny":[""]}}',
                '{"colorScheme":123}',
                '{"useTerminalCursor":"yes"}',
            ):
                self.assert_rejected([role, "--settings", bad_s, "-p", "hi"])
            self.assert_rejected([role, "--settings=", "-p", "hi"])
            self.assert_rejected([role, "-settings=", "-p", "hi"])

    def test_f06_settings_cannot_weaken_restrictions_or_hooks(self):
        hostile_payloads = [
            '{"permissions":{"allow":["write_file(*)"]}}',
            '{"permissions":{"ask":["run_command(*)"]}}',
            '{"permissions":{"defaultMode":"bypassPermissions"}}',
            '{"permissions":{"additionalDirectories":["/"]}}',
            '{"permissions":{"unknownKey":true}}',
            '{"disableAllHooks":true}',
            '{"hooks":{}}',
            '{"hooksConfig":{}}',
            '{"model":"claude-opus-4-6-thinking"}',
            '{"modelProvider":"anthropic"}',
            '{"trustedWorkspaces":["/"]}',
            '{"agent":"implementer"}',
            '{"effort":"max"}',
            '{"unknownSetting":1}',
        ]
        for role in ROLE_SPECS:
            for payload in hostile_payloads:
                self.assert_rejected([role, "--settings", payload, "-p", "hi"], f"{role} accepted {payload}")
                self.assert_rejected([role, "-settings", payload, "-p", "hi"], f"{role} accepted -settings {payload}")

    def test_f07_native_delegation_disabled_in_agents_and_instructions(self):
        for role, expected_tools in EXPECTED_AGENT_TOOLS.items():
            path = os.path.join(AGENTS_DIR, role, "agent.md")
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            m = re.match(r"^---\n(.*?)\n---\n", content, flags=re.DOTALL)
            self.assertIsNotNone(m, f"{role}/agent.md missing YAML frontmatter")
            fm = m.group(1)
            self.assertRegex(fm, r"(?m)^subagent:\s*false\s*$", f"{role} must set subagent: false")
            self.assertRegex(fm, r"(?m)^mainAgent:\s*true\s*$")
            self.assertRegex(fm, r"(?m)^model:\s*inherit\s*$")
            self.assertRegex(fm, r"(?m)^commandExecutionPolicy:\s*sandbox\s*$")

            tools_found = re.findall(r"(?m)^\s*-\s*([A-Za-z0-9_]+)\s*$", fm)
            self.assertEqual(tools_found, expected_tools, f"{role} tools drifted: {tools_found}")
            for forbidden in ("invoke_subagent", "define_subagent", "manage_subagents", "run_workflow", "swarm"):
                self.assertNotIn(forbidden, tools_found)

            desc_m = re.search(r"(?m)^description:\s*(.+)$", fm)
            self.assertIsNotNone(desc_m)
            self.assertNotRegex(
                desc_m.group(1),
                r"\(Hydrogen\s+(Low|Medium|High|Extra High)\)",
                f"{role} description implies model/reasoning enforcement in agent.md",
            )

        with open(GEMINI_MD, "r", encoding="utf-8") as f:
            gdoc = f.read()
        self.assertIn("subagent: false", gdoc)
        self.assertIn("agy-role", gdoc)

    def test_b1_readonly_guard_preserved_against_delegation_and_writes(self):
        import sqlite3

        db = os.path.join(self.tmp.name, "conv.db")
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, agent_name TEXT NOT NULL DEFAULT '')")
        for r in ("researcher", "planner", "reviewer"):
            con.execute("INSERT INTO conversation_summaries VALUES (?, ?)", (f"cid-{r}", r))
        con.commit()
        con.close()

        for role in ("researcher", "planner", "reviewer"):
            for tool in ("write_file", "edit_file", "invoke_subagent", "define_subagent", "run_workflow", "swarm", "manage_subagents"):
                payload = {"conversationId": f"cid-{role}", "toolCall": {"name": tool, "args": {}}}
                p = subprocess.run(
                    ["/usr/bin/python3", "-I", GUARD],
                    input=json.dumps(payload),
                    text=True,
                    capture_output=True,
                    env=dict(os.environ, AGY_ROLE=role, AGY_CONV_DB=db),
                    check=True,
                )
                self.assertEqual(json.loads(p.stdout)["decision"], "deny", f"{role} allowed {tool}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
