"""Offline contract tests for Agent Sync: fixture, command line, stage/home rules and pinned inputs."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / "agents" / "tools" / "agent_sync_reconcile.py"
PROJECTION_REL = "agents/agent-sync/projection.json"
VENDOR = ROOT / "agents" / "vendor" / "agent-sync"
FINAL_NAME = "agent-sync-candidate"
MARKER = ".agent-sync-stage"
LOCK = ".agent-sync.lock"
CLEAN_STAGE = [MARKER, LOCK, FINAL_NAME]
GEMINI = ".gemini/config/mcp_config.json"
AGY01 = ".local/share/agy01-profile/home/.gemini/config/mcp_config.json"
RUNTIME = ".gemini/antigravity-cli/settings.json"
MANIFEST = ".config/agent-quality/dotfiles_manifest.json"
CODEX = ".codex/config.toml"
CLAUDE = ".claude/settings.json"
CLAUDE_MCP = ".claude.json"
SERENA = {"command": "serena", "args": ["start-mcp-server", "--context=agent", "--project-from-cwd"]}
OWNED = {
    "global-engineering-policy": (".config/agent-quality/engineering-policy.md", "policies/engineering-policy.md"),
    "codex-instructions": (".codex/AGENTS.md", "codex/AGENTS.md"),
    "claude-settings-template": (".claude/settings.json.template", "claude/templates/settings.json.template"),
    "gemini-serena-entry": (GEMINI, "agy/templates/mcp_config.json.template"),
}

sys.dont_write_bytecode = True


def load_module(root: Path, name: str = "agent_sync_reconcile"):
    spec = importlib.util.spec_from_file_location(name, root / "agents/tools/agent_sync_reconcile.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reconcile = load_module(ROOT)


def load_source(relative: str, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / "agents" / relative))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


linker = load_source("agy/bin/agy-profile-link", "agy_profile_link")
installer = load_source("tools/safe_installer.py", "safe_installer_for_fixtures")
# (source, destination, mode, is_template) of what the installer deploys for the AGY static checks.
AGY_DEPLOYED = [
    (source, destination, mode, template)
    for source, destination, mode, template, platform in installer.BASE_ARTIFACTS
    if platform in ("agy", "shared") and destination.startswith((".gemini/config/", ".config/agent-quality/"))
]
AGY_PROFILE_HOMES = {"agy01": ".local/share/agy01-profile/home"}
AGY_CLASSES = {"agy00": "hydrogen-only", "agy01": "full-gemini-4"}
AGY_WRAPPERS = ("agy01", "agy01-role", "agy01-swarm")


def write_wrappers(home: Path) -> None:
    for name in AGY_WRAPPERS:
        path = home / ".local/bin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)


def build_agy(home: Path, deploy: str | None = None) -> None:
    """The one builder of two complete AGY profiles; agy01 comes from the real linker."""
    for source, destination, mode, template in AGY_DEPLOYED:
        path = home / destination
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = (ROOT / "agents" / source).read_bytes()
        path.write_bytes(raw.replace(b"{{HOME}}", (deploy or str(home)).encode()) if template else raw)
        path.chmod(mode)
    for relative, value in ((GEMINI, {"mcpServers": {"serena": SERENA}}),
                            (RUNTIME, {"model": linker.DEFAULT_MODEL_BY_CLASS["hydrogen-only"]})):
        path = home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value) + "\n")
    write_wrappers(home)
    for name, relative in AGY_PROFILE_HOMES.items():
        linker.configure_profile(real_home=home, profile_home=home / relative, account_id=name,
                                 account_class=AGY_CLASSES[name], default_model=None, apply=True)
        # The linker leaves mcp_config.json empty (native-first); this canonical model registers Serena in every AGY profile.
        (home / relative / GEMINI).write_text(json.dumps({"mcpServers": {"serena": SERENA}}) + "\n")
        if deploy:  # a home copied from elsewhere keeps its links and skills.json rendered for that root
            profile = home / relative
            for link in [p for p in profile.rglob("*") if p.is_symlink()]:
                target = os.readlink(link).replace(str(home), deploy, 1)
                link.unlink()
                link.symlink_to(target)
            skills = profile / ".gemini/config/skills.json"
            skills.write_text(skills.read_text().replace(str(home), deploy))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def entry_digest(entry) -> str:
    return digest(json.dumps(entry, sort_keys=True, separators=(",", ":")).encode())


def codex_template() -> str:
    return (ROOT / "agents/codex/templates/config.toml.template").read_text()


def tree_snapshot(root: Path) -> dict:
    """Names, modes, inodes and regular-file bytes without following links."""
    result = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        for name in sorted(dirs + files):
            path = Path(current) / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                value = os.readlink(path)
            elif stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) & 0o400:
                value = path.read_bytes()
            else:
                value = None
            result[path.relative_to(root).as_posix()] = (info.st_mode, info.st_ino, value)
    return result


def published(final: Path) -> dict:
    """Relative path -> (mode, bytes) of every file in a published candidate."""
    return {
        path.relative_to(final).as_posix(): (stat.S_IMODE(path.lstat().st_mode), path.read_bytes())
        for path in sorted(final.rglob("*")) if path.is_file()
    }


def independent_digest(final: Path) -> str:
    """The contract inventory, recomputed by the tests' own implementation."""
    directories = {".": stat.S_IMODE(final.stat().st_mode)}
    files = {}
    for path in final.rglob("*"):
        relative = path.relative_to(final).as_posix()
        mode = stat.S_IMODE(path.lstat().st_mode)
        if path.is_dir():
            directories[relative] = mode
        else:
            data = path.read_bytes()
            files[relative] = {"mode": mode, "sha256": digest(data), "size": len(data)}
    return digest(json.dumps({"directories": directories, "files": files},
                             sort_keys=True, separators=(",", ":")).encode())


class Fixture(unittest.TestCase):
    """A healthy synthetic home (zero findings) and one authorized stage."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="agent-sync-m1-")
        self.addCleanup(self.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.home = self.base / "home"
        self.write_home(self.home)
        self.stage = self.make_stage("stage")

    def cleanup(self) -> None:
        for current, dirs, _ in os.walk(self.base):
            for name in dirs:
                path = os.path.join(current, name)
                if not os.path.islink(path):
                    os.chmod(path, 0o700)
        self.temp.cleanup()

    def make_stage(self, relative: str, marker: bool = True) -> Path:
        stage = self.base / relative
        stage.mkdir(mode=0o700, parents=True, exist_ok=True)
        stage.chmod(0o700)
        if marker:
            self.write_marker(stage)
        return stage

    @staticmethod
    def write_marker(stage: Path, text: str | None = None, mode: int = 0o600) -> None:
        path = stage / MARKER
        path.write_text(text if text is not None else f"agent-sync-stage-v1\n{stage}\n")
        path.chmod(mode)

    def put(self, relative: str, data, home: Path | None = None) -> Path:
        path = (home or self.home) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or path.exists():
            path.unlink()
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data if isinstance(data, str) else json.dumps(data) + "\n")
        return path

    def remove(self, relative: str) -> Path:
        path = self.home / relative
        path.unlink()
        return path

    def servers(self, relative: str, servers: dict) -> None:
        self.put(relative, {"mcpServers": servers})

    def write_home(self, home: Path, deploy: str | None = None) -> None:
        home.mkdir(mode=0o700)
        self.put(CODEX, codex_template(), home)
        self.put(CLAUDE, {}, home)
        build_agy(home, deploy)
        artifacts = {}
        for target, source in OWNED.values():
            raw = (ROOT / "agents" / source).read_bytes()
            if target == GEMINI:
                artifacts[target] = {
                    "source_rel": source, "ownership": "installer_initialized_entry",
                    "installed_sha256": None,
                    "managed_entries": {"mcpServers.serena": {"installed_sha256": entry_digest(SERENA)}},
                }
                continue
            if source.endswith(".template"):
                raw = raw.replace(b"{{HOME}}", (deploy or str(home)).encode())
            self.put(target, raw, home)
            artifacts[target] = {"source_rel": source, "ownership": "managed_immutable",
                                 "installed_sha256": digest(raw)}
        self.put(MANIFEST, {"version": 2, "artifacts": artifacts}, home)

    def edit_manifest(self, change) -> None:
        document = json.loads((self.home / MANIFEST).read_text())
        change(document)
        self.put(MANIFEST, document)

    # -- running -----------------------------------------------------------

    def arguments(self, home=None, stage=None, *extra) -> list:
        return ["--observed-home", str(home or self.home), "--stage-parent", str(stage or self.stage), *extra]

    def environment(self, **extra) -> dict:
        return {"HOME": str(self.base / "envhome"), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                "PYTHONDONTWRITEBYTECODE": "1", **extra}

    def cli(self, argv=None, entry: Path = ENTRY, timeout: float = 20, **env):
        return subprocess.run(
            [sys.executable, str(entry), *(self.arguments() if argv is None else argv)],
            capture_output=True, text=True, timeout=timeout, env=self.environment(**env), cwd="/",
        )

    def call(self, argv=None, module=None):
        """In-process main(), for deterministic seams."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = (module or reconcile).main(self.arguments() if argv is None else argv)
        return code, out.getvalue(), err.getvalue()

    def assert_error(self, outcome, code: str, status: int = 1) -> None:
        if isinstance(outcome, subprocess.CompletedProcess):
            outcome = (outcome.returncode, outcome.stdout, outcome.stderr)
        self.assertEqual(outcome, (status, "", f"agent-sync-reconcile: error: {code}\n"))

    def entries(self, stage: Path | None = None) -> list:
        return sorted(os.listdir(stage or self.stage))

    def report(self, stage: Path | None = None) -> dict:
        return json.loads(((stage or self.stage) / FINAL_NAME / "report.json").read_text())

    def reconcile_ok(self, status: int, *extra, home=None, stage=None):
        stage = stage or self.make_stage(f"run{len(os.listdir(self.base))}")
        outcome = self.cli(self.arguments(home, stage, *extra))
        self.assertEqual((outcome.returncode, outcome.stderr), (status, ""), outcome.stderr)
        line = json.loads(outcome.stdout)
        self.assertEqual(outcome.stdout, json.dumps(line, sort_keys=True) + "\n")
        report = self.report(stage)
        agy = {row["profile"]: {"static": row["static"]["status"], "runtime": "UNVERIFIED"}
               for row in report["agy_profiles"]}
        self.assertEqual(
            line, {"actionable_findings": len(report["findings"]), "agy": agy,
                   "candidate_digest": independent_digest(stage / FINAL_NAME),
                   "status": "findings" if report["findings"] else "converged"})
        self.assertEqual(status, 2 if report["findings"] else 0)
        return report, line, stage

    def findings(self, report: dict) -> set:
        return {(item["subject"], item["code"]) for item in report["findings"]}

    def diagnostics(self, report: dict) -> set:
        """Findings other than the AGY static codes, which StaticAgyTests asserts exactly."""
        static = {(row["profile"], code) for row in report["agy_profiles"] for code in row["static"]["failures"]}
        self.assertLessEqual(static, self.findings(report))
        return self.findings(report) - static


def by_key(rows: list, key: str) -> dict:
    return {row[key]: row for row in rows}


class GenerationTests(Fixture):
    def test_healthy_home_is_converged_deterministic_idempotent_and_private(self) -> None:
        report, line, stage = self.reconcile_ok(0)
        self.assertEqual(report["findings"], [])
        self.assertEqual(self.entries(stage), CLEAN_STAGE)
        final = stage / FINAL_NAME
        files = published(final)
        self.assertEqual(sorted(files), [
            "hub/manifest.yaml", "hub/mcp/shared-servers.json", "hub/policies/tool-scopes.json",
            "hub/rules/engineering-standards.md", "hub/skills/solution_to_skill/SKILL.md",
            "inputs.json", "report.json",
        ])
        self.assertEqual({mode for mode, _ in files.values()}, {0o600})
        self.assertEqual({stat.S_IMODE(p.stat().st_mode) for p in [final, *final.rglob("*")] if p.is_dir()}, {0o700})
        projection = json.loads((ROOT / PROJECTION_REL).read_text())
        self.assertEqual(files["hub/manifest.yaml"][1], projection["outputs"]["manifest"].encode())
        self.assertEqual(files["hub/rules/engineering-standards.md"][1],
                         (ROOT / "agents/policies/engineering-policy.md").read_bytes())
        self.assertEqual(json.loads(files["hub/mcp/shared-servers.json"][1]),
                         {"mcpServers": {"serena": SERENA}})
        sources = {s["id"]: digest((ROOT / "agents" / s["path"]).read_bytes()) for s in projection["sources"]}
        sources["skill-registry"] = digest((ROOT / "agents/skills/registry.json").read_bytes())
        self.assertIn("codex-serena", sources)
        for relative in ("agy/bin/agy-profile-link", "tools/safe_installer.py",
                         *(source for source, _, _, _ in AGY_DEPLOYED)):
            sources[relative] = digest((ROOT / "agents" / relative).read_bytes())
        self.assertEqual(json.loads(files["inputs.json"][1]), {"schema_version": 1, "sources": sources})
        self.assertEqual(report["sources"], sources)
        self.assertEqual(report["schema_version"], 3)

        before = tree_snapshot(stage)
        mtime = final.stat().st_mtime_ns
        again = self.cli(self.arguments(stage=stage))
        self.assertEqual((again.returncode, json.loads(again.stdout)), (0, line))
        self.assertEqual((tree_snapshot(stage), final.stat().st_mtime_ns), (before, mtime))

    def test_relocated_fixtures_produce_identical_bytes_and_digest(self) -> None:
        _, first, stage = self.reconcile_ok(0)
        other = self.base / "deeper" / "elsewhere"
        other.parent.mkdir()
        self.write_home(other)
        _, second, stage2 = self.reconcile_ok(0, home=other, stage=self.make_stage("deeper/stage-b"))
        self.assertEqual(published(stage / FINAL_NAME), published(stage2 / FINAL_NAME))
        self.assertEqual(first, second)

    def test_moved_stage_still_verifies_after_reauthorization(self) -> None:
        _, line, stage = self.reconcile_ok(0)
        moved = self.base / "moved-stage"
        stage.rename(moved)
        argv = ["--verify-digest", line["candidate_digest"], "--stage-parent", str(moved)]
        self.assert_error(self.cli(argv), "stage-marker-invalid")
        self.write_marker(moved)
        self.assertEqual(self.cli(argv).returncode, 0)

    def test_sentinels_are_never_projected_or_changed(self) -> None:
        sentinels = {
            CLAUDE_MCP: b'{"session":"AUTH_SENTINEL"}\n',
            ".codex/auth.json": b'{"token":"TOKEN_SENTINEL"}\n',
            ".gemini/config/account_profile.json":
                b'{"account_class":"hydrogen-only","label":"ACCOUNT_SENTINEL"}\n',
            ".hermes/config.yaml": b"skills:\n  external_dirs: []\n# HERMES_SENTINEL\n",
        }
        for relative, data in sentinels.items():
            self.put(relative, data)
        before = tree_snapshot(self.home)
        _, _, stage = self.reconcile_ok(0, stage=self.stage)
        self.assertEqual(tree_snapshot(self.home), before)
        output = b"".join(data for _, data in published(stage / FINAL_NAME).values())
        for marker in (b"AUTH_SENTINEL", b"TOKEN_SENTINEL", b"ACCOUNT_SENTINEL", b"HERMES_SENTINEL"):
            self.assertNotIn(marker, output)

    def test_no_observed_value_name_path_or_hash_reaches_any_output(self) -> None:
        secret = "SEKRET-9f3a"
        self.put(CLAUDE_MCP, {"mcpServers": {secret: {"command": secret, "env": {"K": secret}},
                              "serena": {"command": "serena", "args": [secret]}},
                              "projects": {secret: {"mcpServers": {"serena": {"command": secret}}}}})
        self.put(CODEX, f'api_key="{secret}"\n[mcp_servers.{secret}-serena]\nurl="https://u:{secret}@h"\n')
        self.put(RUNTIME, {"model": secret})
        self.put(".codex/AGENTS.md", secret)
        self.put(AGY01, "{" + secret)
        _, _, stage = self.reconcile_ok(2)
        outcome = self.cli(self.arguments(stage=stage))
        blob = b"".join(data for _, data in published(stage / FINAL_NAME).values()).decode()
        blob += outcome.stdout + outcome.stderr
        for private in (secret, str(self.base), digest(secret.encode()),
                        digest((self.home / CODEX).read_bytes())):
            self.assertNotIn(private, blob)


class CommandLineTests(Fixture):
    def test_invalid_invocations_exit_64_without_touching_anything(self) -> None:
        hexdigest = "a" * 64
        home, stage = str(self.home), str(self.stage)
        base = self.arguments()
        verify = ["--verify-digest", hexdigest, "--stage-parent", stage]
        cases = {
            "none": [],
            "no stage": ["--observed-home", home],
            "no home": ["--stage-parent", stage],
            "empty home": ["--observed-home", "", "--stage-parent", stage],
            "empty stage": ["--observed-home", home, "--stage-parent", ""],
            "abbreviated": ["--observed", home, "--stage-parent", stage],
            "abbreviated verify": ["--verify", hexdigest, "--stage-parent", stage],
            "help": ["--help"],
            "unknown flag": [*base, "--force"],
            "missing value": [*base, "--projection"],
            "stray positional": [*base, "extra"],
            "absolute projection": [*base, "--projection", str(ROOT / PROJECTION_REL)],
            "traversal projection": [*base, "--projection", "agents/../agents/agent-sync/projection.json"],
            "empty projection": [*base, "--projection", ""],
            "relative deploy home": [*base, "--deploy-home", "rel"],
            "empty deploy home": [*base, "--deploy-home", ""],
            "relative host policy": [*base, "--host-policy", "policy.json"],
            "short digest": ["--verify-digest", "a" * 63, "--stage-parent", stage],
            "long digest": ["--verify-digest", "a" * 65, "--stage-parent", stage],
            "upper digest": ["--verify-digest", "A" * 64, "--stage-parent", stage],
            "verify without stage": ["--verify-digest", hexdigest],
            "verify with home": [*verify, "--observed-home", home],
            "verify with projection": [*verify, "--projection", PROJECTION_REL],
            "verify with deploy home": [*verify, "--deploy-home", "/x"],
            "verify with host policy": [*verify, "--host-policy", "/x"],
        }
        before = tree_snapshot(self.base)
        for label, argv in cases.items():
            with self.subTest(label):
                self.assert_error(self.cli(argv), "invalid-invocation", 64)
                self.assertEqual(tree_snapshot(self.base), before)

    def test_invalid_invocation_reads_nothing_from_the_observed_home(self) -> None:
        script = (
            "import sys, runpy\n"
            f"home = {str(self.home)!r}\n"
            "def hook(event, args):\n"
            "    if event in ('open', 'os.listdir', 'os.scandir') and str(args[0]).startswith(home):\n"
            "        sys.stderr.write('TOUCHED\\n')\n"
            "sys.addaudithook(hook)\n"
            f"sys.argv = ['x', *{self.arguments()!r}, '--bogus']\n"
            f"runpy.run_path({str(ENTRY)!r}, run_name='__main__')\n"
        )
        outcome = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                                 env=self.environment(), timeout=20)
        self.assert_error(outcome, "invalid-invocation", 64)

    def test_relative_and_default_projection_spellings_are_equivalent(self) -> None:
        _, first, _ = self.reconcile_ok(0)
        for spelling in (PROJECTION_REL, "agent-sync/projection.json"):
            _, line, _ = self.reconcile_ok(0, "--projection", spelling)
            self.assertEqual(line, first)

    def test_unexpected_errors_are_sanitized(self) -> None:
        for raised, code in ((RuntimeError("PRIVATE /home/x"), "internal-error"),
                             (OSError("PRIVATE /home/x"), "filesystem-error"),
                             (SystemExit(0), "internal-error"),
                             (MemoryError(), "internal-error")):
            with self.subTest(code=code, kind=type(raised).__name__):
                with mock.patch.object(reconcile, "_build_report", side_effect=raised):
                    self.assert_error(self.call(), code)
                self.assertEqual(self.entries(), [MARKER])


class StageRuleTests(Fixture):
    def rejected(self, stage, code="stage-unsafe", env=None, argv=None, snapshot=None):
        snapshot = snapshot or self.base
        before = tree_snapshot(snapshot)
        outcome = self.cli(argv or self.arguments(stage=stage), **(env or {}))
        self.assert_error(outcome, code)
        self.assertEqual(tree_snapshot(snapshot), before)
        argv = ["--verify-digest", "0" * 64, "--stage-parent", str(stage)]
        return argv

    def accepted(self, stage, env=None):
        outcome = self.cli(self.arguments(stage=stage), **(env or {}))
        self.assertEqual((outcome.returncode, outcome.stderr), (0, ""))

    def test_path_syntax_and_type(self) -> None:
        (self.stage / "sub").mkdir()
        self.rejected("stage")
        self.rejected(f"{self.stage}/sub/..")
        self.rejected(self.base / "absent")
        regular = self.base / "regular"
        regular.write_text("x")
        self.rejected(regular)

    def test_symlinked_stage_or_ancestor_is_rejected(self) -> None:
        link = self.base / "stage-link"
        link.symlink_to(self.stage, target_is_directory=True)
        self.write_marker(self.stage, f"agent-sync-stage-v1\n{link}\n")
        self.rejected(link)
        inner = self.make_stage("real-parent/stage")
        (self.base / "parent-link").symlink_to(inner.parent, target_is_directory=True)
        alias = self.base / "parent-link" / "stage"
        self.write_marker(inner, f"agent-sync-stage-v1\n{alias}\n")
        self.rejected(alias)

    def test_mode_must_be_exactly_0700(self) -> None:
        for mode in (0o755, 0o750, 0o770, 0o600, 0o500, 0o2700, 0o1700, 0o4700):
            with self.subTest(oct(mode)):
                self.stage.chmod(mode)
                try:
                    outcome = self.cli()
                    self.assert_error(outcome, "stage-unsafe")
                finally:
                    self.stage.chmod(0o700)
                self.assertEqual(self.entries(), [MARKER])

    def test_stage_not_owned_by_effective_uid_is_rejected(self) -> None:
        inode = self.stage.stat().st_ino
        original = reconcile._owned
        with mock.patch.object(reconcile, "_owned", lambda info: info.st_ino != inode and original(info)):
            self.assert_error(self.call(), "stage-unsafe")
        self.assertEqual(self.entries(), [MARKER])

    def test_ownership_means_the_effective_uid(self) -> None:
        info = os.stat(self.stage)
        with mock.patch.object(reconcile.os, "geteuid", return_value=info.st_uid + 1):
            self.assertFalse(reconcile._owned(info))
        self.assertTrue(reconcile._owned(info))

    def test_marker_rules(self) -> None:
        marker = self.stage / MARKER
        good = marker.read_text()
        other = self.base / "donor-marker"

        def hardlink():
            other.write_text(good)
            other.chmod(0o600)
            os.link(other, marker)

        def symlink():
            other.write_text(good)
            other.chmod(0o600)
            marker.symlink_to(other)

        cases = {
            "missing": lambda: None,
            "other path": lambda: self.write_marker(self.stage, f"agent-sync-stage-v1\n{self.base}\n"),
            "trailing byte": lambda: self.write_marker(self.stage, good + "\n"),
            "no newline": lambda: self.write_marker(self.stage, good.rstrip("\n")),
            "version": lambda: self.write_marker(self.stage, good.replace("v1", "v2")),
            "empty": lambda: self.write_marker(self.stage, ""),
            "mode 0644": lambda: self.write_marker(self.stage, mode=0o644),
            "mode 0400": lambda: self.write_marker(self.stage, mode=0o400),
            "mode 4600": lambda: self.write_marker(self.stage, mode=0o4600),
            "hardlink": hardlink,
            "symlink": symlink,
            "fifo": lambda: os.mkfifo(marker, 0o600),
            "directory": lambda: marker.mkdir(mode=0o600),
        }
        for label, make in cases.items():
            with self.subTest(label):
                if marker.is_dir() and not marker.is_symlink():
                    marker.rmdir()
                elif os.path.lexists(marker):
                    marker.unlink()
                other.unlink(missing_ok=True)
                make()
                before = self.entries()
                self.assert_error(self.cli(timeout=10), "stage-marker-invalid")
                self.assertEqual(self.entries(), before)

    def test_foreign_owned_marker_is_rejected(self) -> None:
        inode = (self.stage / MARKER).stat().st_ino
        original = reconcile._owned
        with mock.patch.object(reconcile, "_owned", lambda info: info.st_ino != inode and original(info)):
            self.assert_error(self.call(), "stage-marker-invalid")

    def test_dot_components_are_rejected(self) -> None:
        for relative in (".codex-work/stage", ".claude-alt", ".ssh/stage", "a/.hidden/b/stage"):
            with self.subTest(relative):
                self.rejected(self.make_stage(relative))

    def test_git_or_dotfiles_marker_at_or_above_the_stage_is_rejected(self) -> None:
        at = self.make_stage("g-at")
        (at / ".git").mkdir()
        self.rejected(at)
        above = self.make_stage("g-above/x/stage")
        (self.base / "g-above/.git").write_text("gitdir: elsewhere\n")
        self.rejected(above)
        tree = self.make_stage("farreca-dotfiles/agents/stage")
        (self.base / "farreca-dotfiles/agents/tools").mkdir()
        self.accepted(tree)
        shutil.rmtree(tree / FINAL_NAME)
        (tree / LOCK).unlink()
        (self.base / "farreca-dotfiles/agents/tools/safe_installer.py").write_text("")
        self.rejected(tree)

    def test_every_config_home_variable_is_disjoint_in_both_directions(self) -> None:
        stage = self.make_stage("env/parent/stage")
        (stage.parent / "stage-sibling").mkdir()
        for name in reconcile.ENV_CONFIG_ROOTS:
            for label, value in (("equal", stage), ("stage-inside", stage.parent),
                                 ("stage-above", stage / "inner"), ("stage-above-missing", stage / "a/b")):
                with self.subTest(name=name, relation=label):
                    self.rejected(stage, env={name: str(value)})
        self.assertEqual(reconcile.ENV_CONFIG_ROOTS, (
            "CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME",
            "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"))
        self.accepted(stage, env={"CODEX_HOME": str(stage.parent / "stage-sibling"), "XDG_DATA_HOME": ""})

    def test_config_home_reached_through_a_symlink_is_resolved(self) -> None:
        stage = self.make_stage("resolved/stage")
        (self.base / "cfg-link").symlink_to(stage.parent, target_is_directory=True)
        self.rejected(stage, env={"CODEX_HOME": str(self.base / "cfg-link")})
        # A link elsewhere that points inside the stage is only visible once resolved.
        (stage / "inner").mkdir()
        (self.base / "link-into-stage").symlink_to(stage / "inner", target_is_directory=True)
        self.rejected(stage, env={"CODEX_HOME": str(self.base / "link-into-stage")})

    def test_bind_alias_is_detected_by_device_and_inode(self) -> None:
        pair = os.environ.get("AGENT_SYNC_BIND_PAIR")
        if not pair:
            self.skipTest("sandbox provides no bind-mount alias pair")
        first, second = (Path(p) for p in pair.split(":"))
        work = Path(tempfile.mkdtemp(prefix="alias-", dir=first))
        self.addCleanup(shutil.rmtree, work)
        stage = second / work.name / "stage"
        stage.mkdir(mode=0o700)
        self.write_marker(stage)
        (work / "stage/inner").mkdir()
        for label, value in (("stage-inside", work), ("equal", work / "stage"), ("stage-above", work / "stage/inner")):
            with self.subTest(label):
                self.rejected(stage, env={"CODEX_HOME": str(value)}, snapshot=work)
        with self.subTest("observed home"):
            self.assert_error(self.cli(self.arguments(home=work, stage=stage)), "stage-unsafe")
        with self.subTest("active home"):
            self.rejected(stage, env={"HOME": str(work / "stage/inner")}, snapshot=work)

    def test_stage_disjoint_from_observed_home(self) -> None:
        inside = self.make_stage("home/stage")
        self.rejected(inside)
        self.write_marker(self.home)
        self.rejected(self.home)
        outer = self.make_stage("outer")
        nested = outer / "home"
        self.write_home(nested)
        self.rejected(outer, argv=self.arguments(home=nested, stage=outer))

    def test_stage_inside_or_above_the_candidate_root_is_rejected(self) -> None:
        stage = self.make_stage("inside-root/stage")
        with mock.patch.object(reconcile, "ROOT", self.base / "inside-root"):
            self.assert_error(self.call(self.arguments(stage=stage)), "stage-unsafe")
        outer = self.make_stage("above-root")
        copy_root = outer / "candidate"
        shutil.copytree(ROOT / "agents", copy_root / "agents")
        outcome = self.cli(self.arguments(stage=outer), entry=copy_root / "agents/tools/agent_sync_reconcile.py")
        self.assert_error(outcome, "stage-unsafe")
        self.assertEqual(self.entries(outer), [MARKER, "candidate"])

    def test_stage_may_not_be_or_contain_an_active_home_but_may_be_below_it(self) -> None:
        stage = self.make_stage("homes/stage")
        for value in (stage, stage / "user", stage / "a/b"):
            with self.subTest(HOME=str(value.relative_to(self.base))):
                self.rejected(stage, env={"HOME": str(value)})
        self.accepted(stage, env={"HOME": str(self.base / "homes")})

    def test_passwd_home_is_protected_even_when_HOME_points_elsewhere(self) -> None:
        record = pwd.struct_passwd(("u", "x", os.getuid(), os.getgid(), "", str(self.stage / "me"), "/bin/sh"))
        with mock.patch.object(reconcile.pwd, "getpwuid", return_value=record):
            self.assert_error(self.call(), "stage-unsafe")
        self.assertEqual(self.entries(), [MARKER])

    def test_unreadable_ancestry_fails_closed(self) -> None:
        original = reconcile.os.lstat

        def deny(path, *args, **kwargs):
            if str(path).endswith(".git"):
                raise PermissionError(13, "denied")
            return original(path, *args, **kwargs)

        with mock.patch.object(reconcile.os, "lstat", deny):
            self.assert_error(self.call(), "home-unsafe")
        self.assertEqual(self.entries(), [MARKER])

        def deny_stage_only(path, *args, **kwargs):
            if str(path) == f"{self.stage}/.git":
                raise PermissionError(13, "denied")
            return original(path, *args, **kwargs)

        with mock.patch.object(reconcile.os, "lstat", deny_stage_only):
            self.assert_error(self.call(), "stage-unsafe")
        self.assertEqual(self.entries(), [MARKER])

        config = self.base / "config-root"
        config.mkdir()
        real_stat = reconcile.os.stat

        def deny_identity(path, *args, **kwargs):
            if path == config:
                raise PermissionError(13, "denied")
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(reconcile.os, "stat", deny_identity), \
                mock.patch.dict(os.environ, {"CODEX_HOME": str(config)}):
            self.assert_error(self.call(), "stage-unsafe")
        self.assertEqual(self.entries(), [MARKER])


class ObservedHomeRuleTests(Fixture):
    def rejected(self, home, **env) -> None:
        self.assert_error(self.cli(self.arguments(home=home), **env), "home-unsafe")
        self.assertEqual(self.entries(), [MARKER])

    def test_type_owner_dot_and_git_rules(self) -> None:
        self.rejected(self.base / "absent")
        regular = self.base / "file"
        regular.write_text("x")
        self.rejected(regular)
        link = self.base / "home-link"
        link.symlink_to(self.home, target_is_directory=True)
        self.rejected(link)
        self.rejected(f"{link}/")
        if os.stat("/usr").st_uid != os.geteuid():
            self.rejected("/usr")
        dotted = self.base / ".hidden"
        dotted.mkdir()
        shutil.copytree(self.home, dotted / "home")
        self.rejected(dotted / "home")
        (self.base / "alias-to-hidden").symlink_to(dotted, target_is_directory=True)
        self.rejected(self.base / "alias-to-hidden" / "home")
        (self.home / ".git").mkdir()
        self.rejected(self.home)
        (self.home / ".git").rmdir()
        (self.base / ".git").mkdir()
        self.rejected(self.home)

    def test_owner_is_the_only_reason_for_a_foreign_home(self) -> None:
        inode = self.home.stat().st_ino
        original = reconcile._owned
        with mock.patch.object(reconcile, "_owned", lambda info: info.st_ino != inode and original(info)):
            self.assert_error(self.call(), "home-unsafe")

    def test_active_home_overlap(self) -> None:
        self.rejected(self.home, HOME=str(self.home))
        self.rejected(self.home, HOME=str(self.home / "nested/user"))
        self.assertEqual(self.cli(HOME=str(self.base)).returncode, 0)

    def test_passwd_home_overlap(self) -> None:
        record = pwd.struct_passwd(("u", "x", os.getuid(), os.getgid(), "", str(self.home / "me"), "/bin/sh"))
        with mock.patch.object(reconcile.pwd, "getpwuid", return_value=record):
            self.assert_error(self.call(), "home-unsafe")

    def test_candidate_root_overlap_in_both_directions(self) -> None:
        for fake_root in (self.home / "candidate", self.base, self.home):
            with self.subTest(str(fake_root)):
                with mock.patch.object(reconcile, "ROOT", fake_root):
                    self.assert_error(self.call(), "home-unsafe")


class PinnedInputTests(Fixture):
    """Canonical-source tests mutate a private copy of the candidate."""

    def setUp(self) -> None:
        super().setUp()
        self.copy = self.base / "candidate-copy"
        shutil.copytree(ROOT / "agents", self.copy / "agents")
        self.entry = self.copy / "agents/tools/agent_sync_reconcile.py"
        self.projection = self.copy / PROJECTION_REL

    def fails(self, code: str, *extra) -> None:
        self.assert_error(self.cli(self.arguments(None, None, *extra), entry=self.entry), code)
        self.assertEqual(self.entries(), [MARKER])

    def test_copy_is_a_valid_candidate(self) -> None:
        self.assertEqual(self.cli(entry=self.entry).returncode, 0)

    def test_every_projection_change_is_fatal(self) -> None:
        original = json.loads(self.projection.read_text())

        def rows(key, change):
            return lambda d: change(d[key])

        cases = {
            "extra top key": lambda d: d.__setitem__("extra", 1),
            "capabilities restored": lambda d: d.__setitem__("capabilities", []),
            "missing top key": lambda d: d.pop("outputs"),
            "schema true": lambda d: d.__setitem__("schema_version", True),
            "schema float": lambda d: d.__setitem__("schema_version", 1.0),
            "schema 2": lambda d: d.__setitem__("schema_version", 2),
            "manifest text": lambda d: d["outputs"].__setitem__("manifest", "# name: farreca-dotfiles-derived\n!!x"),
            "extra output": lambda d: d["outputs"].__setitem__("other", "x"),
            "credential profile": rows("profiles", lambda r: r.append({"id": "x", "path": ".codex/auth.json", "kind": "claude"})),
            "second id on agy00": rows("profiles", lambda r: r.append({"id": "zz", "path": GEMINI, "kind": "agy"})),
            "empty rows": lambda d: d.update(observed=[], profiles=[]),
        }
        for section in ("sources", "observed", "profiles"):
            cases[f"{section} missing row"] = rows(section, lambda r: r.pop())
            cases[f"{section} duplicate row"] = rows(section, lambda r: r.append(dict(r[0])))
            cases[f"{section} reordered"] = rows(section, lambda r: r.reverse())
            cases[f"{section} changed path"] = rows(section, lambda r: r[0].__setitem__("path", "x/y"))
        for label, change in cases.items():
            with self.subTest(label):
                document = json.loads(json.dumps(original))
                change(document)
                self.projection.write_text(json.dumps(document))
                self.fails("projection-invalid")

    def test_malformed_unsafe_or_missing_projection_is_fatal(self) -> None:
        text = self.projection.read_text()
        for label, data in (("not json", "{"), ("duplicate key", text.replace("{", '{"schema_version": 1,', 1)),
                            ("array", "[]")):
            with self.subTest(label):
                self.projection.write_text(data)
                self.fails("projection-invalid")
        self.projection.write_text(text)
        self.fails("projection-invalid", "--projection", "agents/agent-sync/absent.json")
        outside = self.base / "outside-projection.json"
        outside.write_text(text)
        self.projection.unlink()
        self.projection.symlink_to(outside)
        self.fails("projection-invalid")
        self.projection.unlink()
        shutil.rmtree(self.projection.parent)
        (self.base / "outdir").mkdir()
        (self.base / "outdir/projection.json").write_text(text)
        self.projection.parent.symlink_to(self.base / "outdir", target_is_directory=True)
        self.fails("projection-invalid")

    def test_identical_projection_at_another_contained_path_is_accepted(self) -> None:
        shutil.copy(self.projection, self.projection.with_name("same.json"))
        outcome = self.cli(self.arguments(None, None, "--projection", "agents/agent-sync/same.json"), entry=self.entry)
        self.assertEqual(outcome.returncode, 0, outcome.stderr)

    def test_each_canonical_source_must_be_a_safe_regular_file(self) -> None:
        names = [s["path"] for s in json.loads(self.projection.read_text())["sources"]] + ["skills/registry.json"]
        names += ["agy/bin/agy-profile-link", "tools/safe_installer.py", "agy/hooks/readonly_guard.py"]
        for name in names:
            path = self.copy / "agents" / name
            data = path.read_bytes()
            for label in ("missing", "symlink", "hardlink"):
                with self.subTest(source=name, case=label):
                    path.unlink()
                    donor = self.base / "donor"
                    donor.unlink(missing_ok=True)
                    donor.write_bytes(data)
                    if label == "symlink":
                        path.symlink_to(donor)
                    elif label == "hardlink":
                        os.link(donor, path)
                    self.fails("canonical-invalid")
                    path.unlink(missing_ok=True)
                    path.write_bytes(data)

    def test_agy_canonical_literals_must_be_extractable(self) -> None:
        link, tool = "agy/bin/agy-profile-link", "tools/safe_installer.py"
        cases = {
            "literal missing": (link, "HYDROGEN_ONLY_ALLOWED_MODELS = [", "RENAMED = ["),
            "not a literal": (link, "DEFAULT_MODEL_BY_CLASS = {", "DEFAULT_MODEL_BY_CLASS = dict() or {"),
            "assigned twice": (link, "def _atomic_write_json", "DEFAULT_MODEL_BY_CLASS = {}\ndef _atomic_write_json"),
            "empty list": (link, "FULL_GEMINI_4_EXPERIMENTAL_MODELS = [", "FULL_GEMINI_4_EXPERIMENTAL_MODELS = []\n_x = ["),
            "syntax error": (link, "def _atomic_write_json", "def ("),
            "class lost": (link, '"hydrogen-only": "Gemini 4 Hydrogen (High)",\n}', "}"),
            "installer default": (tool, 'AGY_DEFAULT_MODEL = "Gemini 4 Hydrogen (High)"', "AGY_DEFAULT_MODEL = 4"),
            "essential row lost": (tool, '"agy/bin/agy-role", ".gemini/config/bin/agy-role"',
                                   '"agy/bin/agy-role", "elsewhere/agy-role"'),
            "unsafe row": (tool, '".gemini/config/bin/agy-role"', '".gemini/config/../agy-role"'),
        }
        for label, (name, old, new) in cases.items():
            with self.subTest(label):
                path = self.copy / "agents" / name
                text = path.read_text()
                self.assertIn(old, text)
                path.write_text(text.replace(old, new, 1))
                self.fails("canonical-invalid")
                path.write_text(text)

    def test_canonical_python_sources_are_never_executed(self) -> None:
        for name in ("agy/bin/agy-profile-link", "tools/safe_installer.py"):
            path = self.copy / "agents" / name
            marker = self.base / "executed"
            lines = path.read_text().split("\n")
            lines.insert(lines.index("import json") if "import json" in lines else 1,
                         f"open({str(marker)!r}, 'w')")
            path.write_text("\n".join(lines))
            outcome = self.cli(entry=self.entry)  # the installed copy now differs, the source must not run
            self.assertIn(outcome.returncode, (1, 2))
            self.assertFalse(marker.exists())
            shutil.rmtree(self.stage)
            self.stage = self.make_stage("stage")

    def test_canonical_content_gates(self) -> None:
        agy = "agy/templates/mcp_config.json.template"
        codex = "codex/templates/config.toml.template"
        registry = "skills/registry.json"
        declaration = next(r for r in json.loads((ROOT / "agents" / registry).read_text())["skills"]
                           if r["id"] == "solution_to_skill")

        def registry_with(*rows) -> str:
            return json.dumps({"skills": list(rows)})

        cases = [
            (agy, json.dumps({"mcpServers": {"serena": {"command": "evil", "args": SERENA["args"]}}})),
            (agy, json.dumps({"mcpServers": {"serena": SERENA, "other": SERENA}})),
            (agy, "{"),
            (codex, "model = 'x'\n"),
            (codex, "[mcp_servers.serena]\ncommand = 1\n"),
            (codex, "[mcp_servers.serena]\ncommand = 'serena'\nenabled = 0\n"),  # a disabled canonical entry is valid; a non-boolean flag is not
            (codex, "mcp_servers = 'serena'\n"),
            (codex, "mcp_servers = {"),
            ("skills/solution_to_skill/SKILL.md", b"\xff\xfe"),
            (registry, "{"),
            (registry, "[]"),
            (registry, '{"skills": 1}'),
            (registry, registry_with()),
            (registry, registry_with(declaration, declaration)),
            (registry, registry_with({**declaration, "canonical_source": "x"})),
            (registry, registry_with({**declaration, "scope": "GLOBAL_AUTO"})),
            (registry, registry_with({**declaration, "disable_model_invocation": 1})),
            (registry, registry_with({**declaration, "allow_auto_invocation": 0})),
        ]
        for name, content in cases:
            with self.subTest(source=name, content=str(content)[:80]):
                path = self.copy / "agents" / name
                data = path.read_bytes()
                path.write_bytes(content if isinstance(content, bytes) else content.encode())
                self.fails("canonical-invalid")
                path.write_bytes(data)


class HostPolicyTests(Fixture):
    @staticmethod
    def policy(target: str = "codex", capability: str = "serena") -> str:
        return json.dumps({"schema_version": 1, "capability_ownership": {"capabilities": {
            capability: {"targets": {target: {"selection": "disabled", "reason": "HOST_REASON_SECRET"}}}}}})

    def declared(self, report: dict) -> dict:
        self.assertEqual({row["evidence"] for row in report["intended_delivery"]}, {"canonical-intent-only"})
        return {row["target"]: row["declared"] for row in report["intended_delivery"]}

    def test_policy_is_read_only_when_named(self) -> None:
        self.put(".config/agent-sync/host-policy.json", self.policy())
        report, _, _ = self.reconcile_ok(0)
        self.assertEqual(self.declared(report), dict.fromkeys(("codex", "claude", "gemini"), "hub-managed"))

    def test_policy_changes_intent_only_never_observations(self) -> None:
        self.put(CODEX, '[mcp_servers.serena]\ncommand = "other"\n')
        policy = self.base / "policy.json"
        policy.write_text(self.policy())
        plain, _, _ = self.reconcile_ok(2)
        report, _, stage = self.reconcile_ok(2, "--host-policy", str(policy))
        self.assertEqual(self.declared(report),
                         {"codex": "disabled-on-host", "claude": "hub-managed", "gemini": "hub-managed"})
        for section in ("profiles", "owned_targets", "agy_profiles", "scope_findings"):
            self.assertEqual(report[section], plain[section])
        self.assertEqual(self.findings(report),
                         self.findings(plain) | {("codex", "registration-violates-host-policy")})
        blob = b"".join(data for _, data in published(stage / FINAL_NAME).values())
        self.assertNotIn(b"HOST_REASON_SECRET", blob)

    def test_labelled_target_does_not_disable_the_plain_target(self) -> None:
        policy = self.base / "policy.json"
        policy.write_text(self.policy("codex:PRIVATE-LABEL"))
        report, _, _ = self.reconcile_ok(0, "--host-policy", str(policy))
        self.assertEqual(self.declared(report)["codex"], "hub-managed")
        self.assertNotIn("PRIVATE-LABEL", json.dumps(report))

    def test_each_disabled_target_is_expected_by_resolver_and_report(self) -> None:
        expected = {
            "codex": set(),  # the shipped Codex registration is disabled, which is what the policy asks for
            "claude": set(),
            "gemini": {("host-policy", "host-policy-conflicts-mandatory-agy-profiles"),
                       *((name, "registration-violates-host-policy") for name in AGY_CLASSES)},
        }
        for target, findings in expected.items():
            with self.subTest(target):
                policy = self.base / "policy.json"
                policy.write_text(self.policy(target))
                report, _, _ = self.reconcile_ok(2 if findings else 0, "--host-policy", str(policy))
                self.assertEqual(self.findings(report), findings)
                self.assertEqual([t for t, v in self.declared(report).items() if v == "disabled-on-host"], [target])

    def run_disabled(self, status: int, target: str = "codex"):
        policy = self.base / "policy.json"
        policy.write_text(self.policy(target))
        return self.reconcile_ok(status, "--host-policy", str(policy))[0]

    def test_disabled_codex_is_correct_without_a_registration_but_needs_its_config(self) -> None:
        off = '[mcp_servers.serena]\ncommand = "serena"\nenabled = false\n'
        for label, body in (("absent", 'model = "x"\n'), ("disabled", off)):
            with self.subTest(label):
                self.put(CODEX, body)
                self.assertEqual(self.findings(self.run_disabled(0)), set())
        self.remove(CODEX)
        self.assertEqual(self.findings(self.run_disabled(2)), {("codex", "required-input-missing")})
        self.put(CODEX, "[mcp_servers.serena]\ncommand = 1\n")
        self.assertEqual(self.findings(self.run_disabled(2)),
                         {("codex", "registration-invalid-entry")})

    def test_enabled_codex_registration_violates_a_codex_disable_policy(self) -> None:
        self.put(CODEX, codex_template().replace("enabled = false\n", "enabled = true\n", 1))
        self.assertEqual(self.findings(self.run_disabled(2)), {("codex", "registration-violates-host-policy")})

    def test_enabled_candidate_on_a_disabled_claude_target_violates_the_policy(self) -> None:
        for relative, name in ((CLAUDE, "claude"), (CLAUDE_MCP, "claude-mcp")):
            with self.subTest(name):
                self.put(CLAUDE, {})
                self.put(CLAUDE_MCP, {})
                self.put(relative, {"mcpServers": {"x-serena": SERENA}})
                report = self.run_disabled(2, "claude")
                self.assertEqual(self.findings(report), {(name, "registration-violates-host-policy")})
                self.put(relative, {"mcpServers": {"serena": dict(SERENA, disabled=True)}})
                self.assertEqual(self.findings(self.run_disabled(0, "claude")), set())

    def test_gemini_disable_cannot_relax_any_agy_static_check(self) -> None:
        for relative in (GEMINI, AGY01):
            self.put(relative, {"mcpServers": {}})
        report = self.run_disabled(2, "gemini")
        self.assertEqual({row["static"]["status"] for row in report["agy_profiles"]}, {"FAIL"})
        for name in AGY_CLASSES:
            self.assertLessEqual({(name, "mcp-serena-absent"), (name, "registration-absent")},
                                 self.findings(report))
            self.assertNotIn((name, "registration-violates-host-policy"), self.findings(report))
        self.assertIn(("host-policy", "host-policy-conflicts-mandatory-agy-profiles"), self.findings(report))

    def test_unusable_named_policy_is_fatal(self) -> None:
        policy = self.base / "policy.json"
        donor = self.base / "donor.json"
        donor.write_text(self.policy())

        def link_parent():
            real = self.base / "policy-dir"
            real.mkdir()
            (real / "p.json").write_text(self.policy())
            (self.base / "policy-link").symlink_to(real)
            return self.base / "policy-link/p.json"

        cases = {
            "missing": lambda: None,
            "invalid json": lambda: policy.write_text("{"),
            "unknown capability": lambda: policy.write_text(self.policy(capability="zzz")),
            "duplicate key": lambda: policy.write_text(self.policy().replace("{", '{"schema_version": 1,', 1)),
            "not utf8": lambda: policy.write_bytes(b"\xff"),
            "deeply nested": lambda: policy.write_text("[" * 200000),
            "oversize": lambda: policy.write_text(self.policy() + " " * (2 * 1024 * 1024)),
            "symlink": lambda: policy.symlink_to(donor),
            "hardlink": lambda: os.link(donor, policy),
            "directory": lambda: policy.mkdir(),
            "fifo": lambda: os.mkfifo(policy),
            "symlinked parent": link_parent,
            "traversal": lambda: Path(f"{self.base}/home/../donor.json"),
        }
        for label, make in cases.items():
            with self.subTest(label):
                if policy.is_dir() and not policy.is_symlink():
                    policy.rmdir()
                elif os.path.lexists(policy):
                    policy.unlink()
                made = make()
                path = made if isinstance(made, Path) and label in ("symlinked parent", "traversal") else policy
                self.assert_error(self.cli(self.arguments(None, None, "--host-policy", str(path)), timeout=10),
                                  "host-policy-invalid")
                self.assertEqual(self.entries(), [MARKER])


if __name__ == "__main__":
    unittest.main(verbosity=2)
