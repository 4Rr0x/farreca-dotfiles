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
            ".gemini/antigravity-cli/settings.json",
        ):
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, rel)), f"Missing {rel}")

        # Native-first AGY runs without MCP servers: a fresh install must not seed Serena or create mcp_config.json
        self.assertFalse(os.path.exists(os.path.join(self.tmp, ".gemini/config/mcp_config.json")))
        self.assertNotIn(".gemini/config/mcp_config.json", self.load_manifest()["artifacts"])
        # The retired Argon roles are not deployed
        for gone in ("architect-argon", "auditor-argon"):
            self.assertFalse(os.path.exists(os.path.join(self.tmp, ".gemini/config/agents", gone)))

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
        self.assertNotIn("serena", p_mcp.stdout)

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

    # 6. An existing mcp_config.json is not the installer's: it is never read, merged or rewritten
    def test_06_existing_mcp_config_is_never_touched(self):
        mcp_path = os.path.join(self.tmp, ".gemini", "config", "mcp_config.json")
        os.makedirs(os.path.dirname(mcp_path), exist_ok=True)
        for content in (
            json.dumps({
                "customTopLevel": "keep-me",
                "mcpServers": {"github": {"command": "github-mcp", "args": ["--stdio"], "env": {"GITHUB_TOKEN": "ghp_keep"}},
                               "serena": {"command": "/custom/bin/serena", "args": ["--port=9999"], "disabled": True}},
            }, indent=2),
            "{broken mcp json",
        ):
            with open(mcp_path, "w", encoding="utf-8") as f:
                f.write(content)
            before = sha256_file(mcp_path)
            for _ in range(2):
                p = self.run_installer(["--scope", "agy", "--apply", "--json"])
                self.assertEqual(p.returncode, 0, p.stdout)
                self.assertEqual(sha256_file(mcp_path), before)
            self.assertNotIn(".gemini/config/mcp_config.json", self.load_manifest()["artifacts"])

    # 8. Malformed runtime settings JSON fails closed without overwriting
    def test_08_malformed_settings_json_fails_closed(self):
        settings_path = os.path.join(self.tmp, ".gemini", "antigravity-cli", "settings.json")
        os.makedirs(os.path.dirname(settings_path), exist_ok=True)
        with open(settings_path, "w", encoding="utf-8") as f:
            f.write("[\"not-an-object\"]")

        p = self.run_installer(["--scope", "agy", "--apply", "--json"])
        self.assertNotEqual(p.returncode, 0)
        res = json.loads(p.stdout)
        self.assertFalse(res["success"])
        self.assertGreaterEqual(len(res["conflicts"]), 1)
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
            ".claude/agents/researcher.md",
            ".claude/agents/reviewer.md",
            ".claude/skills/agy-delegation/SKILL.md",
            ".codex/skills/agy-delegation/SKILL.md",
            ".gemini/config/bin/agy-role",
            ".gemini/antigravity-cli/settings.json",
            ".agents/skills/solution_to_skill/SKILL.md",
        ):
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, rel)), f"Missing {rel}")
        # Retired workflow pieces are not restored by a fresh install
        for gone in (
            ".claude/agents/auditor.md", ".claude/agents/implementer.md", ".claude/agents/orchestrator.md",
            ".claude/hooks/opus_gate.py", ".claude/hooks/serena_guard.py", ".claude/hooks/evidence_hook.py",
            ".claude/hooks/agy_routing_reminder.py", ".codex/hooks", ".gemini/config/mcp_config.json",
        ):
            self.assertFalse(os.path.exists(os.path.join(self.tmp, gone)), f"Retired artifact deployed: {gone}")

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

        # Matching rows are not rewritten
        rows_before = self.load_manifest()["artifacts"]
        self.assertTrue(run()["success"])
        self.assertEqual(self.load_manifest()["artifacts"], rows_before)

        # Target edited locally, then source updated to match; the other pins are stale too
        write(target, "X\n")
        write(source, "X\n")
        manifest = self.load_manifest()
        for r in other_scope:
            manifest["artifacts"][r]["installed_sha256"] = "0" * 64
        write(manifest_path, json.dumps(manifest))
        stale = manifest["artifacts"]

        def fingerprint(path):
            st = os.stat(path)
            return (sha256_file(path), st.st_ino, st.st_mtime_ns, st.st_mode)

        targets = [target]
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
        # Only the pin and last_updated change on a rebaselined row
        expected = json.loads(json.dumps(stale[rel]))
        expected["last_updated"] = rows[rel]["last_updated"]
        expected["installed_sha256"] = sha256_file(source)
        self.assertEqual(rows[rel], expected)
        for r in rows:
            if r != rel:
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
        manifest["artifacts"]["GEMINI.md"]["installed_sha256"] = "0" * 64  # stale but up to date
        write(manifest_path, json.dumps(manifest))
        before = sha256_file(manifest_path)
        res = run()
        self.assertFalse(res["success"])
        self.assertTrue(any("LOCALLY_MODIFIED_CONFLICT" in c for c in res["conflicts"]))
        self.assertEqual(sha256_file(manifest_path), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
