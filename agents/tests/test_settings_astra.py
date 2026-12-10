#!/usr/bin/env python3
"""Claude settings template permissions and the Codex astra_auditor definition (synthetic HOME only)."""

import json
import os
import sys
import tempfile
import tomllib
import unittest

AGENTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(AGENTS, "tools"))
sys.dont_write_bytecode = True

from safe_installer import SafeInstaller  # noqa: E402

SOURCE = "codex/agents/astra_auditor.toml"
DEST = ".codex/agents/astra_auditor.toml"
PROFILES = {"cao_developer": "workspace-write", "cao_supervisor": "read-only"}

# Pinned: removing a deny/ask entry, or widening allow, must be a deliberate change here too.
# Native-first (2026-12): launching another agent CLI is not a rule here. Option B leaves it to the auto mode classifier
# (`autoMode.soft_deny` below) and the task instruction; git recovery commands keep their ask rules.

DENY = [
    "Read(~/.ssh/**)",
    "Read(~/.gnupg/**)",
    "Read(~/.claude/.credentials.json)",
    "Read(~/.codex/auth.json)",
    "Read(~/.gemini/antigravity-cli/antigravity-oauth-token)",
    "Read(~/.config/gh/hosts.yml)",
    "Read(~/.docker/config.json)",
    "Read(~/.aws/**)",
    "Read(~/.bashrc)",
    "Edit(~/.config/agy-delegate/**)",
    "Edit(~/.local/share/agy-delegate-kit/**)",
    "mcp__serena__execute_shell_command",
    "mcp__serena__serena_repl",
    "mcp__serena__rename_symbol",
    "mcp__serena__replace_in_files",
    "mcp__serena__safe_delete_symbol",
    "mcp__serena__delete_memory",
    "mcp__serena__rename_memory",
    "mcp__serena__replace_symbol_body",
    "mcp__serena__insert_after_symbol",
    "mcp__serena__insert_before_symbol",
    "mcp__serena__replace_content",
    "Bash(git commit * --no-verify*)",
    "Bash(git -C * commit * --no-verify*)",
    "Bash(git -c core.hooksPath*)",
]

ASK = [
    "Bash(git reset --hard*)",
    "Bash(git -C * reset --hard*)",
    "Bash(git clean *)",
    "Bash(git -C * clean *)",
    "Bash(git checkout -- *)",
    "Bash(git checkout .)",
    "Bash(git restore .)",
    "Bash(git push --force*)",
    "Bash(git push -f*)",
    "Bash(git push * --force*)",
    "Bash(git push * -f)",
    "Bash(git -C * push * --force*)",
    "Bash(git branch -D *)",
    "Bash(git stash drop*)",
    "Bash(git stash clear*)",
    "Bash(node *astra-review.js*)",
    "mcp__claude_ai_Gmail__send_message",
    "mcp__claude_ai_Gmail__reply",
    "mcp__claude_ai_Gmail__forward",
    "mcp__claude_ai_Gmail__trash_message",
    "mcp__claude_ai_Gmail__trash_thread",
    "mcp__claude_ai_Gmail__delete_draft",
    "mcp__claude_ai_Gmail__delete_label",
    "mcp__claude_ai_Google_Calendar__create_event",
    "mcp__claude_ai_Google_Calendar__update_event",
    "mcp__claude_ai_Google_Calendar__delete_event",
    "mcp__claude_ai_Google_Calendar__respond_to_event",
    "mcp__claude_ai_Google_Drive__share_file",
    "mcp__claude_ai_Google_Drive__trash_file",
    "mcp__claude_ai_Google_Drive__update_file",
    "mcp__claude_ai_Google_Drive__request_access",
    "mcp__claude_ai_Google_Docs__update_doc",
    "mcp__claude_ai_Google_Sheets__batch_clear_values",
    "mcp__claude_ai_Google_Sheets__update_values",
    "mcp__claude_ai_Google_Sheets__update_formulas",
    "mcp__claude_ai_Google_Sheets__update_spreadsheet",
    "mcp__claude_ai_Google_Slides__update_presentation",
    "mcp__claude_ai_Claude_Docs__delete",
]

ALLOW = [
    "mcp__serena__find_symbol",
    "mcp__serena__get_symbols_overview",
    "mcp__serena__find_referencing_symbols",
    "mcp__serena__find_implementations",
    "mcp__serena__find_declaration",
    "mcp__serena__get_diagnostics_for_file",
    "mcp__serena__list_memories",
    "mcp__serena__read_memory",
    "mcp__serena__initial_instructions",
    "mcp__serena__check_onboarding_performed",
]

def read(relative: str) -> bytes:
    with open(os.path.join(AGENTS, relative), "rb") as f:
        return f.read()


class ClaudeSettingsTemplate(unittest.TestCase):
    def test_permissions_and_attribution(self):
        settings = json.loads(read("claude/templates/settings.json.template"))
        permissions = settings["permissions"]
        self.assertEqual(set(permissions), {"allow", "ask", "deny", "disableBypassPermissionsMode"})
        self.assertEqual(permissions["disableBypassPermissionsMode"], "disable")
        self.assertEqual(permissions["deny"], DENY)
        self.assertEqual(permissions["ask"], ASK)
        self.assertEqual(permissions["allow"], ALLOW)
        self.assertEqual(settings["attribution"], {"commit": "", "pr": ""})
        self.assertIs(settings["includeCoAuthoredBy"], False)

    def test_portable_capabilities_match_approved_install(self):
        settings = json.loads(read("claude/templates/settings.json.template"))
        self.assertEqual(settings["modelSettings"], {"claude-sonnet-5-5": {"effortLevel": "high"},
                                                     "claude-opus-5-5": {"effortLevel": "high"}})
        self.assertEqual(settings["env"], {
            "DO_NOT_TRACK": "1", "DISABLE_ERROR_REPORTING": "1", "CLAUDE_CODE_ENABLE_EXPERIMENTAL_ADVISOR_TOOL": "1",
            "GEMINI_API_KEY": "", "ENABLE_CLAUDEAI_MCP_SERVERS": "false", "CLAUDE_CODE_ENABLE_FUNCTION_HOOKS": "1",
            "GRAPHIFY_BACKEND": "none"})
        self.assertEqual(settings["forceLoginMethod"], "claudeai")
        self.assertEqual(settings["model"], "sonnet")
        self.assertEqual(settings["advisorModel"], "opus")
        self.assertEqual(settings["deniedMcpServers"], [{"serverName": "serena"}])
        # claude.ai plugins (and the MCP servers they bring) stay off this machine; synced skills and Artifacts have
        # their own switches, which stay unset.
        self.assertIs(settings["syncClaudeAiPlugins"], False)
        self.assertNotIn("syncClaudeAiSkills", settings)
        self.assertNotIn("enableArtifact", settings)
        # Only the passive telemetry hook is registered: the Opus gate, Serena guard, evidence hook and AGY reminder are retired.
        commands = [h["command"] for groups in settings["hooks"].values() for g in groups for h in g["hooks"]]
        self.assertTrue(commands and all(c.endswith("/.claude/hooks/telemetry_hook.py") for c in commands), commands)
        self.assertNotIn("PreToolUse", settings["hooks"])
        # Another agent CLI is started only on the owner's request: a classifier rule, not a launcher ask rule.
        self.assertEqual(settings["autoMode"]["soft_deny"][0], "$defaults")
        self.assertIn("Launch Another Agent CLI", settings["autoMode"]["soft_deny"][1])
        self.assertEqual(settings["autoMode"]["environment"], ["$defaults"])  # machine-specific context stays local
        self.assertEqual(settings["enabledPlugins"], {
            "ponytail@ponytail": False, "ecc@ecc": False, "savvy-progress@claude-kit": False,
            "cc-plugin-you-should-know@builtin": True, "terminal-browser@terminal-browser": False})
        marketplaces = settings["extraKnownMarketplaces"]
        self.assertEqual({k: v["source"] for k, v in marketplaces.items()}, {
            name: {"source": "github", "repo": repo} for name, repo in (
                ("ponytail", "DietrichGebert/ponytail"), ("ecc", "affaan-m/everything-claude-code"),
                ("claude-kit", "JohnnyVizz/claude-kit"),
                ("terminal-browser", "zenbu-labs/terminal-browser"))})
        # No enabled plugin may depend on a marketplace the template does not declare.
        for plugin in settings["enabledPlugins"]:
            self.assertIn(plugin.rsplit("@", 1)[1], {*marketplaces, "builtin"}, plugin)

    def test_codex_effort_and_profiles(self):
        config = tomllib.loads(read("codex/templates/config.toml.template").decode())
        self.assertEqual(config["model_reasoning_effort"], "high")
        # codex rejects `--profile X` while config.toml still holds [profiles.X].
        self.assertNotIn("profiles", config)
        self.assertNotIn("profile", config)
        for name, sandbox in PROFILES.items():
            self.assertEqual(tomllib.loads(read(f"codex/profiles/{name}.config.toml").decode()),
                             {"approval_policy": "never", "sandbox_mode": sandbox})

    def test_codex_native_first_template(self):
        config = tomllib.loads(read("codex/templates/config.toml.template").decode())
        self.assertEqual(config["approvals_reviewer"], "user")  # the owner answers escalations, no reviewer model
        self.assertIs(config["mcp_servers"]["serena"]["enabled"], False)  # opt-in per session: -c mcp_servers.serena.enabled=true
        self.assertIs(config["plugins"]["ponytail@ponytail"]["enabled"], False)
        self.assertIs(config["features"]["multi_agent_v2"]["expose_spawn_agent_model_overrides"], True)
        hooks = json.loads(read("codex/templates/hooks.json.template"))["hooks"]
        self.assertEqual(list(hooks), ["PreToolUse"])
        self.assertEqual([h["command"] for g in hooks["PreToolUse"] for h in g["hooks"]],
                         ["{{HOME}}/.local/bin/graphify hook-check"])
        rules = read("codex/rules/default.rules.template").decode()
        for launcher in ("codex", "claude", "agy", "opencode", "cao"):
            self.assertIn(f'prefix_rule(pattern=["{launcher}"], decision="prompt"', rules)
        self.assertIn('decision="forbidden"', rules)
        self.assertNotIn("/home/", rules)


class CodexProfiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="profile-home-")
        self.addCleanup(temp.cleanup)
        self.home = temp.name
        self.files = {f".codex/{name}.config.toml":
                      f'approval_policy = "never"\nsandbox_mode = "{sandbox}"\n'.encode()
                      for name, sandbox in PROFILES.items()}

    def apply(self) -> dict:
        return SafeInstaller(agents_root=AGENTS, target_root=self.home, mode="apply").run()

    def state(self, relative):
        path = os.path.join(self.home, relative)
        info = os.stat(path)
        with open(path, "rb") as f:
            return f.read(), info.st_mode & 0o777, info.st_ino, info.st_mtime_ns

    def write(self, relative, payload):
        path = os.path.join(self.home, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(payload)
        os.chmod(path, 0o600)

    def statuses(self, result):
        return {i["dest_rel"]: i["status"] for i in result["preflight"]["items"] if i["dest_rel"] in self.files}

    def test_fresh_install_creates_both(self):
        result = self.apply()
        self.assertTrue(result["success"], result.get("conflicts"))
        for relative, payload in self.files.items():
            self.assertEqual(self.state(relative)[:2], (payload, 0o600))

    def test_identical_unmanaged_files_are_left_alone(self):
        for relative, payload in self.files.items():
            self.write(relative, payload)
        before = {r: self.state(r) for r in self.files}
        for _ in range(2):  # adoption into the manifest, then a repeat run
            result = self.apply()
            self.assertTrue(result["success"], result.get("conflicts"))
            self.assertEqual(self.statuses(result), dict.fromkeys(self.files, "UP_TO_DATE"))
            self.assertEqual({r: self.state(r) for r in self.files}, before)
            with open(os.path.join(self.home, ".config/agent-quality/dotfiles_manifest.json")) as f:
                artifacts = json.load(f)["artifacts"]
            for relative in self.files:
                self.assertFalse(artifacts[relative]["created_by_installer"])

    def test_modified_unmanaged_file_is_not_overwritten(self):
        relative = ".codex/cao_supervisor.config.toml"
        self.write(relative, self.files[relative] + b'model = "local"\n')
        before = self.state(relative)
        result = self.apply()
        self.assertFalse(result["success"])
        self.assertEqual(self.statuses(result)[relative], "UNMANAGED_CONFLICT")
        self.assertEqual(self.state(relative), before)

    def test_modified_managed_file_is_not_overwritten(self):
        self.assertTrue(self.apply()["success"])
        relative = ".codex/cao_developer.config.toml"
        self.write(relative, self.files[relative] + b'model = "local"\n')
        before = self.state(relative)
        result = self.apply()
        self.assertFalse(result["success"])
        self.assertEqual(self.statuses(result)[relative], "LOCALLY_MODIFIED_CONFLICT")
        self.assertEqual(self.state(relative), before)


class AstraAuditor(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="astra-home-")
        self.addCleanup(temp.cleanup)
        self.home = temp.name
        self.dest = os.path.join(self.home, DEST)

    def apply(self) -> dict:
        return SafeInstaller(agents_root=AGENTS, target_root=self.home, mode="apply").run()

    def item(self, result: dict) -> dict:
        return next(i for i in result["preflight"]["items"] if i["dest_rel"] == DEST)

    def manifest(self) -> dict:
        with open(os.path.join(self.home, ".config/agent-quality/dotfiles_manifest.json")) as f:
            return json.load(f)["artifacts"]

    def place(self, payload: bytes):
        os.makedirs(os.path.dirname(self.dest))
        with open(self.dest, "wb") as f:
            f.write(payload)
        os.chmod(self.dest, 0o644)

    def test_fresh_install_creates_file(self):
        result = self.apply()
        self.assertTrue(result["success"], result.get("conflicts"))
        with open(self.dest, "rb") as f:
            self.assertEqual(f.read(), read(SOURCE))
        self.assertEqual(os.stat(self.dest).st_mode & 0o777, 0o644)
        entry = self.manifest()[DEST]
        self.assertEqual((entry["platform"], entry["ownership"]), ("codex", "managed_immutable"))
        self.assertTrue(entry["created_by_installer"])

    def test_identical_unmanaged_file_does_not_halt(self):
        self.place(read(SOURCE))
        inode = os.stat(self.dest).st_ino
        result = self.apply()
        self.assertTrue(result["success"], result.get("conflicts"))
        self.assertEqual(self.item(result)["status"], "UP_TO_DATE")
        self.assertEqual(os.stat(self.dest).st_ino, inode)
        self.assertFalse(self.manifest()[DEST]["created_by_installer"])

    def test_different_unmanaged_file_is_not_overwritten(self):
        local = read(SOURCE) + b"# local edit\n"  # boundary: one extra line is enough to differ
        self.place(local)
        result = self.apply()
        self.assertFalse(result["success"])
        self.assertEqual(self.item(result)["status"], "UNMANAGED_CONFLICT")
        with open(self.dest, "rb") as f:
            self.assertEqual(f.read(), local)

    def test_config_template_registers_the_deployed_file(self):
        config = tomllib.loads(read("codex/templates/config.toml.template").decode())
        entry = config["agents"]["astra_auditor"]
        self.assertEqual(entry, {
            "description": "Independent architecture, security, and correctness auditor. "
                           "Use only for an audit explicitly requested by the user.",
            "config_file": "agents/astra_auditor.toml",
        })
        self.assertEqual(os.path.join(".codex", entry["config_file"]), DEST)
        self.assertEqual(config["agents"]["default_subagent_model"], "gpt-6-luna")
        agent = tomllib.loads(read(SOURCE).decode())
        self.assertEqual(agent["name"], "astra_auditor")
        self.assertEqual(agent["description"], entry["description"])


if __name__ == "__main__":
    unittest.main()
