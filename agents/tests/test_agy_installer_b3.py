#!/usr/bin/env python3
"""Regression test suite for B3 AGY Installation Reproducibility (F-08, F-10)."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
AGENTS_ROOT = os.path.join(REPO_ROOT, "agents")
INSTALLER_SH = os.path.join(AGENTS_ROOT, "install_agents.sh")
INSTALLER_PY = os.path.join(AGENTS_ROOT, "tools", "safe_installer.py")

sys.path.insert(0, os.path.join(AGENTS_ROOT, "tools"))
import safe_installer  # noqa: E402


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


class TestAgyInstallerB3(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="b3_test_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_installer(self, args, use_shell=False, env_extra=None):
        cmd = [INSTALLER_SH] if use_shell else [sys.executable, INSTALLER_PY]
        cmd += ["--target-dir", self.tmp] + args
        env = dict(os.environ)
        env["HOME"] = self.tmp
        if env_extra:
            env.update(env_extra)
        return subprocess.run(cmd, text=True, capture_output=True, env=env)

    def load_manifest(self):
        path = os.path.join(self.tmp, ".config", "agent-quality", "dotfiles_manifest.json")
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def copy_source(self):
        """Disposable agents source copy plus a runner bound to it."""
        src_tmp = tempfile.mkdtemp(prefix="b3_src_")
        self.addCleanup(shutil.rmtree, src_tmp, True)
        src_root = os.path.join(src_tmp, "agents")
        shutil.copytree(AGENTS_ROOT, src_root, ignore=shutil.ignore_patterns("__pycache__"))

        def run(mode="apply", scope="agy"):
            return safe_installer.SafeInstaller(src_root, self.tmp, mode=mode, scope=scope).run()

        return src_root, run

    # 1. Completely fresh AGY installation + real AGY CLI discovery
    def test_01_fresh_agy_scoped_install_and_cli_discovery(self):
        p = self.run_installer(["--scope", "agy", "--apply", "--json"], use_shell=True)
        self.assertEqual(p.returncode, 0, f"Fresh --scope agy failed:\n{p.stdout}\n{p.stderr}")
        res = json.loads(p.stdout)
        self.assertTrue(res["success"])
        self.assertEqual(res["scope"], "agy")

        # Required AGY files and shared dependencies present; Claude/Codex absent
        for rel in (
            "GEMINI.md",
            "AGENTS.md",
            ".config/agent-quality/rollback-policy.md",
            ".config/agent-quality/engineering-policy.md",
            ".config/agent-quality/tools/guarded_rollback.py",
            ".config/agent-quality/skills_registry.json",
            ".agents/skills/solution_to_skill/SKILL.md",
            ".gemini/config/bin/agy-role",
            ".gemini/config/hooks/readonly_guard.py",
            ".gemini/config/hooks.json",
            ".gemini/config/mcp_config.json.template",
            ".gemini/config/mcp_config.json",
            ".gemini/antigravity-cli/settings.json",
        ):
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, rel)), f"Missing {rel}")

        self.assertFalse(os.path.exists(os.path.join(self.tmp, ".claude")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, ".codex")))

        # Executable modes preserved
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.tmp, ".gemini/config/bin/agy-role")).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.tmp, ".gemini/config/hooks/readonly_guard.py")).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.tmp, ".gemini/antigravity-cli/settings.json")).st_mode), 0o600)

        # Initial Hydrogen High model in settings.json
        with open(os.path.join(self.tmp, ".gemini/antigravity-cli/settings.json"), "r", encoding="utf-8") as f:
            settings = json.load(f)
        self.assertEqual(settings.get("model"), "Gemini 4 Hydrogen (High)")

        # Active Serena MCP config with no hardcoded user/home paths
        mcp_path = os.path.join(self.tmp, ".gemini/config/mcp_config.json")
        with open(mcp_path, "r", encoding="utf-8") as f:
            mcp_raw = f.read()
        self.assertNotIn("/home/", mcp_raw)
        self.assertNotIn("{{HOME}}", mcp_raw)
        mcp = json.loads(mcp_raw)
        self.assertEqual(
            mcp["mcpServers"]["serena"],
            {"command": "serena", "args": ["start-mcp-server", "--context=agent", "--project-from-cwd"]},
        )

        # Real AGY CLI discovery in isolated HOME
        agy_bin = shutil.which("agy")
        self.assertIsNotNone(agy_bin, "agy binary must be in PATH for discovery verification")
        iso_env = dict(os.environ, HOME=self.tmp)

        p_agents = subprocess.run([agy_bin, "agents"], env=iso_env, text=True, capture_output=True)
        self.assertEqual(p_agents.returncode, 0, p_agents.stderr)
        for role in ("researcher", "implementer-lite", "implementer", "planner", "reviewer"):
            self.assertIn(role, p_agents.stdout)

        p_mcp = subprocess.run([agy_bin, "mcp", "list"], env=iso_env, text=True, capture_output=True)
        self.assertEqual(p_mcp.returncode, 0, p_mcp.stderr)
        self.assertIn("serena", p_mcp.stdout)
        self.assertIn("enabled", p_mcp.stdout)

        # Installed agy-role launcher runs cleanly with pinned Hydrogen High
        mock_agy = os.path.join(self.tmp, "mock-agy")
        with open(mock_agy, "w", encoding="utf-8") as f:
            f.write("#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
        os.chmod(mock_agy, 0o755)
        p_role = subprocess.run(
            [os.path.join(self.tmp, ".gemini/config/bin/agy-role"), "implementer", "-p", "hi"],
            env=dict(iso_env, AGY_BIN=mock_agy),
            text=True,
            capture_output=True,
        )
        self.assertEqual(p_role.returncode, 0, p_role.stderr)
        argv = json.loads(p_role.stdout)
        self.assertEqual(argv[:6], ["--agent", "implementer", "--model", "gemini-4-hydrogen-high", "--effort", "high"])

    # 2. AGY-scoped installation with an unrelated Codex conflict
    def test_02_agy_scope_ignores_unrelated_codex_and_claude_conflicts(self):
        codex_agents = os.path.join(self.tmp, ".codex", "AGENTS.md")
        claude_md = os.path.join(self.tmp, ".claude", "CLAUDE.md")
        os.makedirs(os.path.dirname(codex_agents), exist_ok=True)
        os.makedirs(os.path.dirname(claude_md), exist_ok=True)
        with open(codex_agents, "w", encoding="utf-8") as f:
            f.write("LOCAL_UNRECONCILED_CODEX_EDIT\n")
        with open(claude_md, "w", encoding="utf-8") as f:
            f.write("LOCAL_CLAUDE_EDIT\n")

        p = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertEqual(p.returncode, 0, f"Codex conflict blocked --scope agy: {p.stdout}")
        res = json.loads(p.stdout)
        self.assertTrue(res["success"])

        with open(codex_agents, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "LOCAL_UNRECONCILED_CODEX_EDIT\n")
        with open(claude_md, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "LOCAL_CLAUDE_EDIT\n")

        # Full global scope STILL blocks on the Codex/Claude conflicts
        p_global = self.run_installer(["--scope", "global", "--dry-run", "--json"])
        self.assertNotEqual(p_global.returncode, 0)
        res_g = json.loads(p_global.stdout)
        self.assertFalse(res_g["success"])
        self.assertTrue(any(".codex/AGENTS.md" in c for c in res_g["conflicts"]))

    # 3. Conflict inside the AGY installation scope
    def test_03_conflict_inside_agy_scope_halts_closed(self):
        target_role = os.path.join(self.tmp, ".gemini", "config", "bin", "agy-role")
        os.makedirs(os.path.dirname(target_role), exist_ok=True)
        with open(target_role, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho custom\n")

        p = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertNotEqual(p.returncode, 0)
        res = json.loads(p.stdout)
        self.assertFalse(res["success"])
        self.assertTrue(any("agy-role" in c for c in res["conflicts"]))
        with open(target_role, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "#!/bin/sh\necho custom\n")
        # Nothing else written on preflight failure
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "GEMINI.md")))

    # 4. Dry-run with zero mutations
    def test_04_dry_run_makes_zero_mutations(self):
        p = self.run_installer(["--scope", "agy", "--dry-run", "--json"])
        self.assertEqual(p.returncode, 0, p.stdout)
        res = json.loads(p.stdout)
        self.assertTrue(res["success"])
        self.assertEqual(res["mode"], "dry-run")
        self.assertEqual(os.listdir(self.tmp), [])

    # 5. Repeated installation and idempotency
    def test_05_repeated_agy_install_is_idempotent(self):
        self.assertEqual(self.run_installer(["--scope", "agy", "--apply"]).returncode, 0)
        p2 = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertEqual(p2.returncode, 0, p2.stdout)
        res2 = json.loads(p2.stdout)
        self.assertTrue(res2["success"])
        self.assertEqual(res2["executed"], [])
        self.assertIsNone(res2["backup_dir"])
        self.assertEqual(res2["summary"]["CREATE"], 0)
        self.assertEqual(res2["summary"]["UPDATE"], 0)
        self.assertEqual(res2["summary"]["CONFLICT"], 0)
        self.assertGreater(res2["summary"]["SKIP"], 0)

    # 6. Existing MCP configuration containing unrelated servers & credentials
    def test_06_existing_mcp_preserves_unrelated_servers_and_fields(self):
        mcp_path = os.path.join(self.tmp, ".gemini", "config", "mcp_config.json")
        os.makedirs(os.path.dirname(mcp_path), exist_ok=True)
        existing_mcp = {
            "customTopLevel": "keep-me",
            "mcpServers": {
                "github": {
                    "command": "github-mcp",
                    "args": ["--stdio"],
                    "env": {"GITHUB_TOKEN": "ghp_preserve_token"},
                }
            },
        }
        with open(mcp_path, "w", encoding="utf-8") as f:
            json.dump(existing_mcp, f, indent=2)

        p = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertEqual(p.returncode, 0, p.stdout)
        with open(mcp_path, "r", encoding="utf-8") as f:
            merged = json.load(f)
        self.assertEqual(merged["customTopLevel"], "keep-me")
        self.assertEqual(merged["mcpServers"]["github"], existing_mcp["mcpServers"]["github"])
        self.assertIn("serena", merged["mcpServers"])

        # Subsequent edit to unrelated server must NOT cause drift conflict on repeat install
        merged["mcpServers"]["postgres"] = {"command": "pg-mcp", "args": []}
        with open(mcp_path, "w", encoding="utf-8") as f:
            json.dump(merged, f, indent=2)

        p2 = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertEqual(p2.returncode, 0, p2.stdout)
        res2 = json.loads(p2.stdout)
        self.assertEqual(res2["executed"], [])
        with open(mcp_path, "r", encoding="utf-8") as f:
            after2 = json.load(f)
        self.assertIn("postgres", after2["mcpServers"])

    # 7. Conflicting Serena configuration detected and reported without overwriting
    def test_07_conflicting_serena_config_detected_and_blocked(self):
        mcp_path = os.path.join(self.tmp, ".gemini", "config", "mcp_config.json")
        os.makedirs(os.path.dirname(mcp_path), exist_ok=True)
        conflicting = {
            "mcpServers": {
                "serena": {"command": "/custom/bin/serena", "args": ["--port=9999"], "disabled": True},
                "other": {"command": "other-mcp", "args": []},
            }
        }
        with open(mcp_path, "w", encoding="utf-8") as f:
            json.dump(conflicting, f, indent=2)
        before = sha256_file(mcp_path)

        p = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertNotEqual(p.returncode, 0)
        res = json.loads(p.stdout)
        self.assertFalse(res["success"])
        self.assertTrue(any("serena" in c.lower() for c in res["conflicts"]))
        self.assertEqual(sha256_file(mcp_path), before)

    # 8. Malformed MCP and settings JSON fail closed without overwriting
    def test_08_malformed_mcp_and_settings_json_fail_closed(self):
        mcp_path = os.path.join(self.tmp, ".gemini", "config", "mcp_config.json")
        settings_path = os.path.join(self.tmp, ".gemini", "antigravity-cli", "settings.json")
        os.makedirs(os.path.dirname(mcp_path), exist_ok=True)
        os.makedirs(os.path.dirname(settings_path), exist_ok=True)

        with open(mcp_path, "w", encoding="utf-8") as f:
            f.write("{broken mcp json")
        with open(settings_path, "w", encoding="utf-8") as f:
            f.write("[\"not-an-object\"]")

        p = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertNotEqual(p.returncode, 0)
        res = json.loads(p.stdout)
        self.assertFalse(res["success"])
        self.assertGreaterEqual(len(res["conflicts"]), 2)
        with open(mcp_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "{broken mcp json")
        with open(settings_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "[\"not-an-object\"]")

    # 9. Preservation of existing runtime-selected Hydrogen models and unrelated settings
    def test_09_runtime_hydrogen_model_and_preferences_preserved(self):
        self.assertEqual(self.run_installer(["--scope", "agy", "--apply"]).returncode, 0)

        settings_path = os.path.join(self.tmp, ".gemini", "antigravity-cli", "settings.json")
        runtime_settings = {
            "colorScheme": "dark",
            "model": "Gemini 4 Hydrogen (XHigh)",
            "trustedWorkspaces": [self.tmp],
            "auth": {"method": "oauth"},
            "showThinking": True,
        }
        with open(settings_path, "w", encoding="utf-8") as f:
            json.dump(runtime_settings, f, indent=2)

        p2 = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertEqual(p2.returncode, 0, p2.stdout)
        res2 = json.loads(p2.stdout)
        self.assertTrue(res2["success"])
        self.assertEqual(res2["executed"], [])

        with open(settings_path, "r", encoding="utf-8") as f:
            after = json.load(f)
        self.assertEqual(after, runtime_settings)

        # Verify manifest distinguishes runtime_preserved from synchronized immutable files
        manifest = self.load_manifest()
        s_entry = manifest["artifacts"][".gemini/antigravity-cli/settings.json"]
        self.assertEqual(s_entry["ownership"], "runtime_mutable_initialized_field")
        self.assertFalse(s_entry["file_hash_pinned"])
        self.assertNotEqual(s_entry["sync_state"], "synchronized")

    # 10. Existing non-Hydrogen defaults reported, preserved, and NOT marked synchronized
    def test_10_non_hydrogen_default_reported_preserved_not_synchronized(self):
        settings_path = os.path.join(self.tmp, ".gemini", "antigravity-cli", "settings.json")
        os.makedirs(os.path.dirname(settings_path), exist_ok=True)
        user_settings = {
            "colorScheme": "light",
            "model": "Gemini 4 Carbon (High)",
            "trustedWorkspaces": ["/tmp/work"],
        }
        with open(settings_path, "w", encoding="utf-8") as f:
            json.dump(user_settings, f, indent=2)

        p = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertEqual(p.returncode, 0, p.stdout)
        res = json.loads(p.stdout)
        self.assertTrue(res["success"])
        self.assertTrue(any("Gemini 4 Carbon (High)" in w for w in res.get("warnings", [])))
        self.assertGreaterEqual(res["summary"]["SKIP_REPORTED"], 1)

        with open(settings_path, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f), user_settings)

        manifest = self.load_manifest()
        s_entry = manifest["artifacts"][".gemini/antigravity-cli/settings.json"]
        self.assertEqual(s_entry["sync_state"], "skipped")

        # Explicit --adopt migrates only "model" while preserving preferences
        p_adopt = self.run_installer(["--scope", "agy", "--adopt", "--apply", "--json"])
        self.assertEqual(p_adopt.returncode, 0, p_adopt.stdout)
        with open(settings_path, "r", encoding="utf-8") as f:
            migrated = json.load(f)
        self.assertEqual(migrated["model"], "Gemini 4 Hydrogen (High)")
        self.assertEqual(migrated["colorScheme"], "light")
        self.assertEqual(migrated["trustedWorkspaces"], ["/tmp/work"])

    # 11. Manifest preservation during scoped installation
    def test_11_manifest_preserves_unrelated_entries_during_agy_scope(self):
        self.assertEqual(self.run_installer(["--scope", "global", "--apply"]).returncode, 0)
        full_manifest = self.load_manifest()
        self.assertIn(".codex/AGENTS.md", full_manifest["artifacts"])
        self.assertIn(".claude/CLAUDE.md", full_manifest["artifacts"])
        codex_entry_before = full_manifest["artifacts"][".codex/AGENTS.md"]
        claude_entry_before = full_manifest["artifacts"][".claude/CLAUDE.md"]

        # Modify ~/.codex/AGENTS.md locally, then run --scope agy --apply
        with open(os.path.join(self.tmp, ".codex", "AGENTS.md"), "a", encoding="utf-8") as f:
            f.write("\n# local user tweak\n")

        p_agy = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertEqual(p_agy.returncode, 0, p_agy.stdout)

        after_manifest = self.load_manifest()
        self.assertEqual(after_manifest["artifacts"][".codex/AGENTS.md"], codex_entry_before)
        self.assertEqual(after_manifest["artifacts"][".claude/CLAUDE.md"], claude_entry_before)

    # 12. Shared dependency conflicts detected in AGY scope
    def test_12_shared_dependency_conflicts_detected_and_stale_reported(self):
        # Unmanaged/stale shared script (guarded_rollback.py) in target
        rb_path = os.path.join(self.tmp, ".config", "agent-quality", "tools", "guarded_rollback.py")
        os.makedirs(os.path.dirname(rb_path), exist_ok=True)
        with open(rb_path, "w", encoding="utf-8") as f:
            f.write("#!/usr/bin/env python3\n# stale local rollback script\n")

        p = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertNotEqual(p.returncode, 0)
        res = json.loads(p.stdout)
        self.assertFalse(res["success"])
        self.assertTrue(any("guarded_rollback.py" in c for c in res["conflicts"]))

        # Shared policy/AGENTS.md conflict also blocks AGY scope
        os.remove(rb_path)
        agents_md = os.path.join(self.tmp, "AGENTS.md")
        with open(agents_md, "w", encoding="utf-8") as f:
            f.write("custom unmanaged AGENTS.md\n")
        p2 = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertNotEqual(p2.returncode, 0)
        self.assertTrue(any("AGENTS.md" in c for c in json.loads(p2.stdout)["conflicts"]))

    # 13. Interrupted or partially failed installation safety & recovery
    def test_13_interrupted_or_partial_install_recovery(self):
        # Simulate failure mid-apply on a later item via TOCTOU race
        installer = safe_installer.SafeInstaller(AGENTS_ROOT, self.tmp, mode="apply", scope="agy")
        preflight = installer.preflight_scan()
        self.assertTrue(preflight["ok"])

        # Corrupt desired_hash of the last immutable CREATE item to force SOURCE_MUTATED_HALT mid-apply
        last_item = None
        for it in reversed(preflight["items"]):
            if it["action"] == "CREATE" and it["ownership"] == safe_installer.OWNERSHIP_IMMUTABLE:
                last_item = it
                it["desired_hash"] = "0" * 64
                break
        self.assertIsNotNone(last_item)

        installer.preflight_scan = lambda: preflight
        with self.assertRaises(RuntimeError):
            installer.run()

        # Failed item must NOT be marked synchronized in manifest
        manifest_mid = self.load_manifest()
        self.assertNotIn(last_item["dest_rel"], manifest_mid["artifacts"])

        # Clean resume succeeds idempotently
        p_resume = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertEqual(p_resume.returncode, 0, p_resume.stdout)
        self.assertTrue(json.loads(p_resume.stdout)["success"])

    # 14. Existing full-install behavior preserved (global & projects)
    def test_14_full_global_install_behavior_preserved(self):
        p = self.run_installer(["--scope", "global", "--apply", "--json"])
        self.assertEqual(p.returncode, 0, p.stdout)
        res = json.loads(p.stdout)
        self.assertTrue(res["success"])
        for rel in (
            ".claude/CLAUDE.md",
            ".codex/AGENTS.md",
            ".gemini/config/bin/agy-role",
            ".gemini/config/mcp_config.json",
            ".gemini/antigravity-cli/settings.json",
            ".agents/skills/solution_to_skill/SKILL.md",
        ):
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, rel)), f"Missing {rel}")

    # 15. UP_TO_DATE rows with a stale manifest pin are rebaselined on apply
    def test_15_stale_pins_rebaselined_without_touching_targets(self):
        src_root, run = self.copy_source()

        def write(path, text):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)

        rel = ".config/agent-quality/rollback-policy.md"
        source_rel = next(a[0] for a in safe_installer.BASE_ARTIFACTS if a[1] == rel)
        source, target = os.path.join(src_root, source_rel), os.path.join(self.tmp, rel)
        # Pre-existing target, so its row records created_by_installer=False
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(source, target)
        # Global install first, so claude/codex rows exist with targets on disk
        self.assertTrue(run(scope="global")["success"])
        self.assertFalse(self.load_manifest()["artifacts"][rel]["created_by_installer"])
        other_scope = (".claude/CLAUDE.md", ".codex/AGENTS.md")
        manifest_path = os.path.join(self.tmp, safe_installer.MANIFEST_REL_PATH)
        mcp_rel = safe_installer.AGY_MCP_CONFIG_REL

        # Matching rows are not rewritten
        rows_before = self.load_manifest()["artifacts"]
        self.assertTrue(run()["success"])
        self.assertEqual(self.load_manifest()["artifacts"], rows_before)

        # Target edited locally, then source updated to match; serena pin also stale
        write(target, "X\n")
        write(source, "X\n")
        manifest = self.load_manifest()
        manifest["artifacts"][mcp_rel]["managed_entries"]["mcpServers.serena"]["installed_sha256"] = "0" * 64
        for r in other_scope:
            manifest["artifacts"][r]["installed_sha256"] = "0" * 64
        write(manifest_path, json.dumps(manifest))
        stale = manifest["artifacts"]
        self.assertFalse(stale[mcp_rel]["managed_entries"]["mcpServers.serena"]["pre_change_present"])

        def fingerprint(path):
            st = os.stat(path)
            return (sha256_file(path), st.st_ino, st.st_mtime_ns, st.st_mode)

        targets = [target, os.path.join(self.tmp, mcp_rel)]
        fingerprints = [fingerprint(t) for t in targets]

        before = sha256_file(manifest_path)
        self.assertTrue(run("dry-run")["success"])
        self.assertEqual(sha256_file(manifest_path), before)

        res = run()
        self.assertTrue(res["success"])
        self.assertEqual(res["executed"], [])
        self.assertIsNone(res["backup_dir"])
        self.assertEqual([fingerprint(t) for t in targets], fingerprints)
        rows = self.load_manifest()["artifacts"]
        self.assertEqual(rows[rel]["installed_sha256"], sha256_file(source))
        self.assertEqual(
            rows[mcp_rel]["managed_entries"]["mcpServers.serena"]["installed_sha256"],
            rows_before[mcp_rel]["managed_entries"]["mcpServers.serena"]["installed_sha256"],
        )
        # Only the pin and last_updated change on a rebaselined row
        for r in (rel, mcp_rel):
            expected = json.loads(json.dumps(stale[r]))
            expected["last_updated"] = rows[r]["last_updated"]
            if r == rel:
                expected["installed_sha256"] = sha256_file(source)
            else:
                expected["managed_entries"]["mcpServers.serena"] = rows_before[r]["managed_entries"]["mcpServers.serena"]
            self.assertEqual(rows[r], expected)
        for r in rows:
            if r not in (rel, mcp_rel):
                self.assertEqual(rows[r], stale[r])

        # A subsequent source change is a clean UPDATE
        write(source, "Y\n")
        res = run()
        self.assertTrue(res["success"], res.get("conflicts"))
        self.assertEqual(res["executed"], [rel])

        # Target differing from both baseline and desired still halts, manifest unchanged
        write(target, "LOCAL\n")
        write(source, "Z\n")
        manifest = self.load_manifest()
        manifest["artifacts"][mcp_rel]["managed_entries"]["mcpServers.serena"]["installed_sha256"] = "0" * 64
        manifest["artifacts"]["GEMINI.md"]["installed_sha256"] = "0" * 64  # stale but up to date
        write(manifest_path, json.dumps(manifest))
        before = sha256_file(manifest_path)
        res = run()
        self.assertFalse(res["success"])
        self.assertTrue(any("LOCALLY_MODIFIED_CONFLICT" in c for c in res["conflicts"]))
        self.assertEqual(sha256_file(manifest_path), before)

    # 16. A literal disabled=false is neutral for both UP_TO_DATE and the clean-update baseline
    def test_16_serena_disabled_false_is_clean_update_real_divergence_conflicts(self):
        src_root, run = self.copy_source()
        template = os.path.join(src_root, safe_installer.AGY_MCP_TEMPLATE_REL)
        mcp_path = os.path.join(self.tmp, safe_installer.AGY_MCP_CONFIG_REL)

        def read(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)

        def edit_serena(path, **changes):
            data = read(path)
            data["mcpServers"]["serena"].update(changes)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)

        def pin():
            row = self.load_manifest()["artifacts"][safe_installer.AGY_MCP_CONFIG_REL]
            return row["managed_entries"]["mcpServers.serena"]["installed_sha256"]

        def assert_clean_update(args):
            edit_serena(template, args=args)
            res = run()
            self.assertTrue(res["success"], res.get("conflicts"))
            # The template is also deployed as its own immutable artifact
            self.assertEqual(
                res["executed"], [".gemini/config/mcp_config.json.template", safe_installer.AGY_MCP_CONFIG_REL]
            )
            self.assertEqual(read(mcp_path)["mcpServers"]["serena"]["args"], args)

        self.assertTrue(run()["success"])
        # Pins recorded before normalization (raw template hash) stay valid
        self.assertEqual(pin(), safe_installer.canonical_json_sha256(read(template)["mcpServers"]["serena"]))

        # Plain SKIP, then template change
        edit_serena(mcp_path, disabled=False)
        self.assertEqual(run()["executed"], [])
        assert_clean_update(["v2"])

        # Rebaseline of a stale pin, then template change
        edit_serena(mcp_path, disabled=False)
        manifest = self.load_manifest()
        manifest["artifacts"][safe_installer.AGY_MCP_CONFIG_REL]["managed_entries"]["mcpServers.serena"][
            "installed_sha256"
        ] = "0" * 64
        with open(os.path.join(self.tmp, safe_installer.MANIFEST_REL_PATH), "w", encoding="utf-8") as f:
            json.dump(manifest, f)
        self.assertEqual(run()["executed"], [])
        assert_clean_update(["v3"])

        # A template that spells out the default must not strand its own pin
        edit_serena(template, disabled=False)
        self.assertTrue(run()["success"])
        assert_clean_update(["v4"])

        # Real divergence still conflicts
        clean = read(mcp_path)
        edit_serena(template, args=["v5"])
        for divergence in ({"disabled": True}, {"disabled": False, "args": ["local"]}, {"disabled": 0}):
            with open(mcp_path, "w", encoding="utf-8") as f:
                json.dump(clean, f)
            edit_serena(mcp_path, **divergence)
            before = sha256_file(mcp_path)
            res = run()
            self.assertFalse(res["success"], divergence)
            self.assertTrue(any("CONFLICTING_SERENA_CONFIG" in c for c in res["conflicts"]), divergence)
            self.assertEqual(sha256_file(mcp_path), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
