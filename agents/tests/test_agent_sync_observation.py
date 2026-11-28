"""Observation model (report schema 3): input states, registrations, ownership and the real installer."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_agent_sync_reconcile as base
from test_agent_sync_reconcile import (
    AGY01, AGY02, CLAUDE, CLAUDE_MCP, CODEX, FINAL_NAME, GEMINI, MANIFEST, OWNED, ROOT, RUNTIME, SERENA,
    by_key, codex_template, digest, entry_digest, reconcile, tree_snapshot,
)

AGY01_RUNTIME = ".local/share/agy01-profile/home/.gemini/antigravity-cli/settings.json"
CLAUDE_TEMPLATE = ".claude/settings.json.template"


class ObservationCase(base.Fixture):
    def observe(self, status: int, *extra, home=None):
        report, _, stage = self.reconcile_ok(status, *extra, home=home)
        self.assertEqual(report["findings"], sorted(report["findings"], key=lambda f: (f["subject"], f["code"])))
        return report

    def profile(self, report: dict, name: str) -> dict:
        return by_key(report["profiles"], "profile")[name]

    def owned(self, report: dict, name: str) -> str:
        return by_key(report["owned_targets"], "target")[name]["state"]

    def fresh(self) -> None:
        shutil.rmtree(self.home)
        self.write_home(self.home)


class InputStateTests(ObservationCase):
    SURFACES = {
        "codex": CODEX,
        "agy00": GEMINI,
        "agy02": AGY02,
        "claude": CLAUDE,
        "agy00-runtime": RUNTIME,
        "manifest": MANIFEST,
        "owned": CLAUDE_TEMPLATE,
    }

    def make(self, path: Path, state: str):
        data = path.read_bytes() if path.exists() else b"{}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        donor = self.base / "donor"
        donor.unlink(missing_ok=True)
        donor.write_bytes(data)
        if state == "symlink":
            path.symlink_to(donor)
        elif state == "dangling":
            path.symlink_to(self.base / "nowhere")
        elif state == "directory":
            path.mkdir()
        elif state == "fifo":
            os.mkfifo(path)
        elif state == "socket":
            sock = socket.socket(socket.AF_UNIX)
            self.addCleanup(sock.close)
            previous = os.getcwd()
            os.chdir(path.parent)
            try:
                sock.bind(path.name)
            finally:
                os.chdir(previous)
        elif state == "hardlinked":
            os.link(donor, path)
        elif state == "unreadable":
            path.write_bytes(data)
            path.chmod(0)
        elif state == "oversize":
            path.write_bytes(b" " * (4 * 1024 * 1024 + 1))

    def state_of(self, report: dict, surface: str) -> str:
        if surface == "manifest":
            return report["manifest"]["input"]
        if surface == "owned":
            return by_key(report["owned_targets"], "target")["claude-settings-template"]["input"]
        return self.profile(report, surface)["input"]

    def expected_findings(self, surface: str, state: str) -> set:
        if surface == "manifest":
            return {("manifest", "manifest-" + state)} | {(name, "not-evaluated") for name in OWNED}
        if surface == "owned":
            return {("claude-settings-template", "target-" + state)}
        found = set()
        if surface == "agy00":
            found |= {("gemini-serena-entry", "target-" + state), ("agy00", "mcp-config-" + state)}
        elif surface == "agy02":
            found.add(("agy02", "mcp-config-" + state))
        elif surface == "agy00-runtime":
            found.add(("agy00", "settings-" + state))
        required = surface in ("codex", "agy00", "agy02")
        if state != "missing":
            found.add((surface, "input-" + state))
        elif required:
            found.add((surface, "required-input-missing"))
        return found

    def test_each_filesystem_state_on_every_surface(self) -> None:
        states = {"symlink": "symlink", "dangling": "symlink", "directory": "not-regular",
                  "fifo": "not-regular", "socket": "not-regular", "hardlinked": "hardlinked",
                  "unreadable": "unreadable", "oversize": "oversize", "missing": "missing"}
        for surface, relative in self.SURFACES.items():
            for kind, state in states.items():
                with self.subTest(surface=surface, kind=kind):
                    self.fresh()
                    self.make(self.home / relative, kind)
                    before = tree_snapshot(self.home) if kind != "socket" else None
                    report = self.observe(2 if self.expected_findings(surface, state) else 0)
                    self.assertEqual(self.state_of(report, surface), state)
                    self.assertEqual(self.findings(report), self.expected_findings(surface, state))
                    if before is not None:
                        self.assertEqual(tree_snapshot(self.home), before)

    def test_only_a_true_enoent_is_missing(self) -> None:
        for label, expected in (("absent parent", "missing"), ("parent is a file", "unsafe-ancestor"),
                                ("parent is a symlink", "unsafe-ancestor"), ("parent is a fifo", "unsafe-ancestor"),
                                ("parent unsearchable", "unreadable"), ("parent unlistable", "unreadable")):
            with self.subTest(label):
                self.fresh()
                parent = self.home / ".codex"
                moved = self.home / "kept"
                parent.rename(moved)
                if label == "parent is a file":
                    parent.write_text("x")
                elif label == "parent is a symlink":
                    parent.symlink_to(moved, target_is_directory=True)
                elif label == "parent is a fifo":
                    os.mkfifo(parent)
                elif label.startswith("parent un"):
                    moved.rename(parent)
                    parent.chmod(0o600 if label == "parent unsearchable" else 0o100)
                report = self.observe(2)
                self.assertEqual(self.profile(report, "codex")["input"], expected)
                if parent.is_dir() and not parent.is_symlink():
                    parent.chmod(0o700)

    def test_size_limits_are_inclusive(self) -> None:
        for relative, limit, surface in ((CODEX, reconcile.MAX_CONFIG_BYTES, "codex"),
                                         (MANIFEST, reconcile.MAX_JSON_BYTES, "manifest")):
            with self.subTest(surface):
                self.fresh()
                data = (self.home / relative).read_bytes()
                pad = b"#" if surface == "codex" else b" "
                self.put(relative, data + pad * (limit - len(data)))
                self.assertEqual(self.state_of(self.observe(0), surface), "ok")
                self.put(relative, data + pad * (limit - len(data) + 1))
                self.assertEqual(self.state_of(self.observe(2), surface), "oversize")
        self.assertEqual((reconcile.MAX_CONFIG_BYTES, reconcile.MAX_JSON_BYTES), (4 * 1024 ** 2, 2 * 1024 ** 2))

    def test_foreign_owned_surfaces(self) -> None:
        original = reconcile._owned
        for surface, relative in self.SURFACES.items():
            with self.subTest(surface):
                inode = (self.home / relative).stat().st_ino if (self.home / relative).exists() else None
                if inode is None:
                    self.put(relative, {})
                    inode = (self.home / relative).stat().st_ino
                stage = self.make_stage(f"foreign-{surface}")
                with mock.patch.object(reconcile, "_owned", lambda i: i.st_ino != inode and original(i)):
                    code, _, err = self.call(self.arguments(stage=stage))
                self.assertEqual((code, err), (2, ""))
                report = self.report(stage)
                self.assertEqual(self.state_of(report, surface), "foreign-owner")
                self.assertEqual(self.findings(report), self.expected_findings(surface, "foreign-owner"))

    def test_a_file_owned_by_another_uid_is_foreign(self) -> None:
        if os.stat("/etc/nsswitch.conf").st_uid == os.geteuid():
            self.skipTest("no foreign-owned file visible")
        self.assertEqual(reconcile._read_input(Path("/etc"), "nsswitch.conf").state, "foreign-owner")

    def during_read(self, mutate) -> str:
        path = self.home / CODEX
        inode = path.stat().st_ino
        original = reconcile._read_bounded
        done = []

        def reading(descriptor, limit):
            data = original(descriptor, limit)
            if os.fstat(descriptor).st_ino == inode and not done:
                done.append(1)
                return mutate(path, data)
            return data

        with mock.patch.object(reconcile, "_read_bounded", reading):
            return reconcile._read_input(self.home, CODEX).state

    def test_change_during_read(self) -> None:
        def append(path, data):
            with path.open("ab") as handle:
                handle.write(b"#")
            return data

        def rewrite_same_size(path, data):
            os.utime(path, ns=(1, 1))
            return data

        def short(path, data):
            return data[:-1]

        for mutate in (append, rewrite_same_size, short):
            with self.subTest(mutate.__name__):
                self.assertEqual(self.during_read(mutate), "changed-during-read")

    def swapped_before_open(self, make) -> str:
        path = self.home / CODEX
        original = os.open

        def opening(name, flags, *args, **kwargs):
            if name == "config.toml" and kwargs.get("dir_fd") is not None:
                make(path)
            return original(name, flags, *args, **kwargs)

        with mock.patch.object(reconcile.os, "open", opening):
            return reconcile._read_input(self.home, CODEX).state

    def test_swap_between_stat_and_open(self) -> None:
        data = (self.home / CODEX).read_bytes()

        def replaced(path):
            path.with_name("new").write_bytes(data)
            path.with_name("new").rename(path)

        def removed(path):
            path.unlink()

        def linked(path):
            path.unlink()
            path.symlink_to("AGENTS.md")

        def piped(path):
            path.unlink()
            os.mkfifo(path)

        for make in (replaced, removed, linked, piped):
            with self.subTest(make.__name__):
                self.put(CODEX, data)
                self.assertEqual(self.swapped_before_open(make), "changed-during-read")

    def test_link_target_is_evidence_even_if_the_link_metadata_is_identical(self) -> None:
        """Isolates the readlink evidence from the inode/mtime evidence (inode reuse)."""
        link = self.home / ".codex/config.toml"
        seen = []
        with mock.patch.object(reconcile, "_stat_evidence", return_value=("same",)):
            for target in ("first", "other"):
                link.unlink()
                link.symlink_to(target)
                seen.append(reconcile._read_input(self.home, CODEX))
        self.assertNotEqual(seen[0], seen[1])

    def test_malformed_and_wrong_shape_inputs(self) -> None:
        deep_json = '{"a":' * 200000 + "1" + "}" * 200000
        json_cases = {
            "invalid": ("{", "malformed"), "empty": ("", "malformed"),
            "duplicate key": ('{"a":1,"a":2}', "malformed"), "nan": ('{"a":NaN}', "malformed"),
            "infinity": ('{"a":-Infinity}', "malformed"), "overflow float": ('{"a":1e999}', "malformed"),
            "bad utf8": (b'{"a":"\xff"}', "malformed"), "recursion": (deep_json, "malformed"),
            "huge integer": ('{"a":' + "9" * 5000 + "}", "malformed"),
            "too deep": ('{"a":' + "[" * 64 + "]" * 64 + "}", "malformed"),
            "array": ("[]", "unsupported-schema"), "scalar": ("1", "unsupported-schema"),
        }
        toml_cases = {
            "invalid": ("a = [", "malformed"), "duplicate": ("a=1\na=2\n", "malformed"),
            "nan": ("a = nan\n", "malformed"), "inf": ("a = [inf]\n", "malformed"),
            "recursion": ("a=" + "[" * 100000 + "]" * 100000, "malformed"),
            "too deep": ("a=" + "[" * 64 + "]" * 64, "malformed"),
            "bad utf8": (b"a='\xff'", "malformed"),
            "servers string": ("mcp_servers = 'serena'\n", "unsupported-schema"),
            "servers array": ("mcp_servers = []\n", "unsupported-schema"),
        }
        shaped = {
            "claude": [({"mcpServers": ["serena"]}, "unsupported-schema"), ({"mcpServers": None}, "unsupported-schema")],
            "agy00": [({"mcpServers": []}, "unsupported-schema"), ({"mcpServers": "x"}, "unsupported-schema")],
            "agy00-runtime": [({"model": 3}, "unsupported-schema"), ({"model": ["x"]}, "unsupported-schema")],
        }
        paths = {"codex": CODEX, "claude": CLAUDE, "agy00": GEMINI, "agy00-runtime": RUNTIME}
        cases = [("codex", label, *value) for label, value in toml_cases.items()]
        for surface in ("claude", "agy00", "agy00-runtime"):
            cases += [(surface, label, *value) for label, value in json_cases.items()]
            cases += [(surface, "shape", *value) for value in shaped[surface]]
        for surface, label, content, state in cases:
            with self.subTest(surface=surface, case=label, content=str(content)[:40]):
                self.fresh()
                self.put(paths[surface], content)
                report = self.observe(2)
                self.assertEqual(self.profile(report, surface)["input"], state)
                self.assertIn((surface, "input-" + state), self.findings(report))
                if surface != "agy00-runtime":
                    self.assertEqual(self.profile(report, surface)["registration"], "not-evaluated")
                else:
                    self.assertEqual(self.profile(report, surface)["runtime_model"], "not-evaluated")

    def test_depth_limit_boundary(self) -> None:
        # The top-level object is level 1, so 63 nested arrays reach exactly MAX_DEPTH (64).
        self.assertEqual(reconcile.MAX_DEPTH, 64)
        for arrays, state in ((63, "ok"), (64, "malformed")):
            with self.subTest(arrays=arrays):
                self.put(CLAUDE, '{"a":' + "[" * arrays + "]" * arrays + "}")
                self.assertEqual(reconcile._parse((self.home / CLAUDE).read_bytes())[0], state)

    def test_manifest_content_states(self) -> None:
        for content, state in (("{", "malformed"), ('{"version":2,"version":2,"artifacts":{}}', "malformed"),
                               ("[]", "unsupported-schema"), ('{"version":0,"artifacts":{}}', "unsupported-schema"),
                               ('{"version":true,"artifacts":{}}', "unsupported-schema"),
                               ('{"version":1.0,"artifacts":{}}', "unsupported-schema"),
                               ('{"version":2.0,"artifacts":{}}', "unsupported-schema"),
                               ('{"version":"2","artifacts":{}}', "unsupported-schema"),
                               ('{"version":3,"artifacts":{}}', "unsupported-schema"),
                               ('{"version":2,"artifacts":[]}', "unsupported-schema"),
                               ('{"version":2}', "unsupported-schema")):
            with self.subTest(content):
                self.put(MANIFEST, content)
                report = self.observe(2)
                self.assertEqual(report["manifest"], {"input": state})
                self.assertEqual(self.findings(report), self.expected_findings("manifest", state))


class LinkedPerAccountTests(ObservationCase):
    def test_the_former_alias_is_a_failure_for_each_isolated_profile(self) -> None:
        for name, relative in (("agy01", AGY01), ("agy02", AGY02)):
            for label, target in (("former alias", str(self.home / GEMINI)),
                                  ("relative", os.path.relpath(self.home / GEMINI, (self.home / relative).parent))):
                with self.subTest(profile=name, link=label):
                    self.fresh()
                    path = self.remove(relative)
                    path.symlink_to(target)
                    report = self.observe(2)
                    self.assertEqual(self.profile(report, name)["input"], "symlink")
                    self.assertNotIn("alias_of", self.profile(report, name))
                    self.assertEqual(self.findings(report),
                                     {(name, "input-symlink"), (name, "mcp-config-symlink")})

    def test_symlinked_parent_is_unsafe(self) -> None:
        parent = (self.home / AGY02).parent
        real = self.home / "real-config"
        parent.rename(real)
        parent.symlink_to(real)
        self.assertEqual(self.profile(self.observe(2), "agy02")["input"], "unsafe-ancestor")


class RequirementTests(ObservationCase):
    def test_required_profiles_are_exactly_codex_and_all_three_agy(self) -> None:
        report = self.observe(0)
        self.assertEqual({row["profile"] for row in report["profiles"] if row["required"]},
                         {"codex", "agy00", "agy01", "agy02"})
        self.assertEqual({row["required"] for row in report["profiles"]}, {True, False})

    def test_missing_by_profile(self) -> None:
        cases = {CODEX: {("codex", "required-input-missing")},
                 AGY02: {("agy02", "required-input-missing")},
                 GEMINI: {("agy00", "required-input-missing"), ("gemini-serena-entry", "target-missing")},
                 AGY01: {("agy01", "required-input-missing")}, CLAUDE: set()}
        for relative, expected in cases.items():
            with self.subTest(relative):
                self.fresh()
                self.remove(relative)
                report = self.observe(2 if expected else 0)
                self.assertEqual(self.diagnostics(report), expected)

    def test_absent_registration_by_profile(self) -> None:
        for relative, content, name, actionable in (
            (CODEX, 'model = "x"\n', "codex", True), (AGY02, "{}", "agy02", True),
            (AGY02, '{"mcpServers": {}}', "agy02", True), (AGY01, "{}", "agy01", True), (CLAUDE, "{}", "claude", False),
        ):
            with self.subTest(name=name, content=content):
                self.fresh()
                self.put(relative, content)
                report = self.observe(2 if actionable else 0)
                self.assertEqual(self.profile(report, name)["registration"], "absent")
                self.assertEqual(self.diagnostics(report), {(name, "registration-absent")} if actionable else set())

    def test_disabled_registration_by_profile(self) -> None:
        for relative, name, actionable in ((AGY02, "agy02", True), (AGY01, "agy01", True), (CLAUDE, "claude", False)):
            with self.subTest(name):
                self.fresh()
                self.servers(relative, {"serena": dict(SERENA, disabled=True)})
                report = self.observe(2 if actionable else 0)
                self.assertEqual(self.profile(report, name)["registration"], "disabled")
                self.assertEqual(self.diagnostics(report),
                                 {(name, "registration-disabled")} if actionable else set())

    def test_agy01_divergence_and_invalid_input_are_actionable(self) -> None:
        self.servers(AGY01, {"serena": {"command": "alternate"}})
        self.assertEqual(self.diagnostics(self.observe(2)), {("agy01", "registration-divergent")})
        self.put(AGY01, "")
        self.assertEqual(self.diagnostics(self.observe(2)), {("agy01", "input-malformed")})

    def test_runtime_models(self) -> None:
        for content, expected, status in (({"model": "Gemini 4 Hydrogen (High)"}, "initialized", 0),
                                          ({"model": "Gemini 4 Hydrogen (Low)"}, "runtime-preserved", 0),
                                          ({"model": ""}, "uninitialized", 2),
                                          ({"model": None}, "uninitialized", 2), ({}, "uninitialized", 2)):
            with self.subTest(content):
                self.put(RUNTIME, content)
                report = self.observe(status)
                self.assertEqual(self.profile(report, "agy00-runtime")["runtime_model"], expected)
        self.put(RUNTIME, {"model": "Gemini 4 Hydrogen (High)"})
        self.assertNotIn("registration", self.profile(self.observe(0), "agy00-runtime"))


class StaticAgyTests(ObservationCase):
    """C1: one validator, three mandatory profiles. Static results only; runtime is never claimed."""

    NAMES = ("agy00", "agy01", "agy02")
    UNVERIFIED = {"status": "UNVERIFIED", "reason": "runtime-smoke-test-not-executed"}

    def prefix(self, name: str) -> str:
        return "" if name == "agy00" else base.AGY_PROFILE_HOMES[name] + "/"

    def at(self, name: str, relative: str) -> Path:
        return self.home / (self.prefix(name) + relative)

    def failures(self, status: int = 2) -> dict:
        report = self.observe(status)
        rows = by_key(report["agy_profiles"], "profile")
        self.assertEqual(tuple(rows), self.NAMES)
        for name, row in rows.items():
            self.assertEqual(row["runtime"], self.UNVERIFIED)
            self.assertEqual(row["static"]["status"], "FAIL" if row["static"]["failures"] else "PASS")
            self.assertLessEqual({(name, code) for code in row["static"]["failures"]}, self.findings(report))
        return {name: set(row["static"]["failures"]) for name, row in rows.items()}

    def only(self, name: str, *codes: str) -> dict:
        return {other: set(codes) if other == name else set() for other in self.NAMES}

    def everywhere(self, *codes: str) -> dict:
        return {name: set(codes) for name in self.NAMES}

    def edit(self, name: str, relative: str, change) -> None:
        path = self.at(name, relative)
        document = json.loads(path.read_text())
        change(document)
        path.write_text(json.dumps(document))

    def case(self, label: str, expected: dict, change) -> None:
        with self.subTest(label):
            self.fresh()
            change()
            self.assertEqual(self.failures(), expected)

    MCP = ".gemini/config/mcp_config.json"
    SETTINGS = ".gemini/antigravity-cli/settings.json"
    ACCOUNT = ".gemini/config/account_profile.json"
    SKILLS = ".gemini/config/skills.json"

    def required_files(self, name: str) -> dict:
        files = {"mcp-config": self.MCP, "settings": self.SETTINGS}
        if name != "agy00":
            files |= {"account-profile": self.ACCOUNT, "skills-config": self.SKILLS}
        return files

    def test_healthy_profiles_pass_statically_and_stay_unverified_at_runtime(self) -> None:
        report, line, _ = self.reconcile_ok(0)
        self.assertEqual(self.failures(0), self.everywhere())
        common = ["authentication", "model-availability", "subscription-routing", "account-routing"]
        self.assertEqual({r["profile"]: r["not_covered"] for r in report["agy_profiles"]},
                         {"agy00": common, "agy01": [*common, "entry-wrapper-contents"],
                          "agy02": [*common, "entry-wrapper-contents"]})
        self.assertEqual(line["agy"], {n: {"static": "PASS", "runtime": "UNVERIFIED"} for n in self.NAMES})

    def test_each_profile_independently_missing_or_invalid(self) -> None:
        for name in self.NAMES:
            for label, relative in self.required_files(name).items():
                self.case(f"{name} {label} missing", self.only(name, f"{label}-missing"),
                          lambda: self.at(name, relative).unlink())
                self.case(f"{name} {label} malformed", self.only(name, f"{label}-malformed"),
                          lambda: self.at(name, relative).write_text("{"))
                self.case(f"{name} {label} array", self.only(name, f"{label}-unsupported-schema"),
                          lambda: self.at(name, relative).write_text("[]"))

    def test_a_whole_missing_or_linked_profile_directory_fails(self) -> None:
        for name in ("agy01", "agy02"):
            for label in ("removed", "symlink"):
                with self.subTest(profile=name, case=label):
                    self.fresh()
                    directory = self.home / base.AGY_PROFILE_HOMES[name]
                    directory.rename(self.base / f"moved-{name}-{label}")
                    if label == "symlink":
                        directory.symlink_to(self.base / f"moved-{name}-{label}")
                    failures = self.failures()
                    self.assertIn("profile-directory-invalid", failures[name])
                    self.assertEqual({n for n, codes in failures.items() if codes}, {name})
        self.fresh()
        shutil.rmtree(self.home / ".gemini/config")
        failures = self.failures()
        self.assertIn("profile-directory-invalid", failures["agy00"])
        self.assertTrue(all(failures.values()), "the shared launchers live in agy00")

    def test_foreign_owned_profile_directory_fails(self) -> None:
        directory = reconcile._read_input(self.home, base.AGY_PROFILE_HOMES["agy01"], None)
        self.assertTrue(reconcile._real_directory(directory))
        with mock.patch.object(reconcile.os, "geteuid", return_value=os.geteuid() + 1):
            self.assertFalse(reconcile._real_directory(directory))

    def test_several_profiles_broken_at_once_are_all_reported(self) -> None:
        self.at("agy00", self.SETTINGS).unlink()
        self.at("agy01", self.MCP).write_text("{}")
        self.edit("agy02", self.ACCOUNT, lambda d: d.__setitem__("account_id", "agy01"))
        self.assertEqual(self.failures(), {"agy00": {"settings-missing"}, "agy01": {"mcp-serena-absent"},
                                           "agy02": {"account-profile-mismatch"}})

    def test_shared_launchers_role_restrictions_and_policies_fail_every_profile(self) -> None:
        targets = [".gemini/config/bin/agy-role", ".gemini/config/bin/agy-swarm",
                   ".gemini/config/bin/agy-profile-link", ".gemini/config/hooks/readonly_guard.py",
                   ".gemini/config/hooks.json", ".gemini/config/agents/auditor/agent.md",
                   ".gemini/config/mcp_config.json.template", ".config/agent-quality/engineering-policy.md",
                   ".config/agent-quality/rollback-policy.md",
                   ".config/agent-quality/tools/guarded_rollback.py"]
        self.assertLessEqual(set(targets), {destination for _, destination, _, _ in base.AGY_DEPLOYED})
        for destination in targets:
            path = lambda: self.home / destination

            def linked():
                data = path().read_bytes()
                path().unlink()
                donor = self.base / "donor-managed"
                donor.write_bytes(data)
                path().symlink_to(donor)

            changes = {"content": lambda: path().write_bytes(path().read_bytes() + b"\n"),
                       "missing": lambda: path().unlink(),
                       "writable": lambda: path().chmod(path().stat().st_mode | 0o020),
                       "symlink": linked}
            if path().stat().st_mode & 0o100:
                changes["not-executable"] = lambda: path().chmod(0o644)
            for problem, change in changes.items():
                with self.subTest(file=destination, problem=problem):
                    self.fresh()
                    change()
                    failures = self.failures()
                    for name in self.NAMES:
                        self.assertIn(f"managed-file-{problem}:{destination}", failures[name])

    def test_entry_wrappers_are_checked_by_metadata_only(self) -> None:
        for wrapper, name in (("agy01", "agy01"), ("agy02-role", "agy02"), ("agy02-swarm", "agy02")):
            path = lambda: self.home / ".local/bin" / wrapper

            def linked():
                path().unlink()
                path().symlink_to("/bin/true")

            for problem, change in {
                "missing": lambda: path().unlink(), "symlink": linked,
                "not-executable": lambda: path().chmod(0o644),
                "writable": lambda: path().chmod(0o757),
                "not-regular": lambda: (path().unlink(), path().mkdir()),
            }.items():
                self.case(f"{wrapper} {problem}", self.only(name, f"entry-wrapper-{problem}:{wrapper}"), change)
        self.fresh()
        for wrapper in base.AGY_WRAPPERS:  # execute-only: passing proves the contents are never opened
            (self.home / ".local/bin" / wrapper).chmod(0o100)
        self.assertEqual(self.failures(0), self.everywhere())

    def test_isolated_links_and_per_account_files(self) -> None:
        for name in ("agy01", "agy02"):
            for relative in [f".gemini/config/{n}" for n in ("agents", "hooks", "hooks.json", "bin")] + [
                    f".config/agent-quality/{n}" for n in ("engineering-policy.md", "rollback-policy.md", "tools")]:
                path = lambda: self.at(name, relative)

                def wrong():
                    path().unlink()
                    path().symlink_to(self.at("agy01" if name == "agy02" else "agy02", relative))

                def real():
                    path().unlink()
                    path().write_text("{}")

                for problem, change in (("missing", lambda: path().unlink()), ("wrong-target", wrong),
                                        ("not-a-link", real)):
                    self.case(f"{name} {relative} {problem}",
                              self.only(name, f"isolation-link-{problem}:{relative}"), change)
            for label, relative in self.required_files(name).items():
                for state in ("symlink", "hardlinked"):
                    def share():
                        path = self.at(name, relative)
                        donor = self.base / "donor-account"
                        donor.unlink(missing_ok=True)
                        donor.write_bytes(path.read_bytes())
                        path.unlink()
                        path.symlink_to(donor) if state == "symlink" else os.link(donor, path)

                    self.case(f"{name} {label} {state}", self.only(name, f"{label}-{state}"), share)

    def test_optional_links_are_required_exactly_when_agy00_has_the_source(self) -> None:
        relative = ".config/agent-quality/failure-patterns.md"
        self.put(relative, "x")
        self.assertEqual(self.failures(), {"agy00": set(), "agy01": {f"isolation-link-missing:{relative}"},
                                           "agy02": {f"isolation-link-missing:{relative}"}})
        for name in ("agy01", "agy02"):
            self.at(name, relative).symlink_to(self.home / relative)
        self.assertEqual(self.failures(0), self.everywhere())

    def test_links_and_skills_follow_the_deploy_home(self) -> None:
        shutil.rmtree(self.home)
        self.write_home(self.home, deploy="/deploy/user")
        report, _, _ = self.reconcile_ok(0, "--deploy-home", "/deploy/user")
        self.assertEqual(report["findings"], [])
        failures = self.failures()
        self.assertIn("skills-config-mismatch", failures["agy01"])
        self.assertIn("isolation-link-wrong-target:.gemini/config/hooks", failures["agy02"])

    def test_account_profile_and_skills_must_be_what_the_linker_writes(self) -> None:
        for name in ("agy01", "agy02"):
            for label, change in {
                "other id": lambda d: d.__setitem__("account_id", "agy00"),
                "other class": lambda d: d.__setitem__(
                    "account_class", "full-gemini-4" if name == "agy01" else "hydrogen-only"),
                "extra model": lambda d: d["allowed_models"].append("gemini-4-extra-high"),
                "swarm flipped": lambda d: d.__setitem__("swarm_enabled", not d["swarm_enabled"]),
                "swarm as int": lambda d: d.__setitem__("swarm_enabled", int(d["swarm_enabled"])),
                "schema float": lambda d: d.__setitem__("schema_version", 1.0),
                "extra key": lambda d: d.__setitem__("note", "x"),
                "default model": lambda d: d.__setitem__("default_model", "Gemini 4 Hydrogen (Low)"),
                "notices": lambda d: d.__setitem__("deprecation_notices", {"argon": "x"}),
            }.items():
                self.case(f"{name} {label}", self.only(name, "account-profile-mismatch"),
                          lambda: self.edit(name, self.ACCOUNT, change))
            self.case(f"{name} skills", self.only(name, "skills-config-mismatch"),
                      lambda: self.at(name, self.SKILLS).write_text('{"entries": []}'))
        self.fresh()
        path = self.at("agy02", self.ACCOUNT)
        path.write_text(json.dumps(dict(reversed(list(json.loads(path.read_text()).items())))))
        self.assertEqual(self.failures(0), self.everywhere())

    def test_roles_do_not_transfer_between_classes(self) -> None:
        for name, donor in (("agy02", "agy01"), ("agy01", "agy02")):
            self.case(f"{name} given the {donor} profile", self.only(name, "account-profile-mismatch"),
                      lambda: self.at(name, self.ACCOUNT).write_bytes(self.at(donor, self.ACCOUNT).read_bytes()))

    def test_agy00_account_profile_is_optional_but_never_widens_the_role(self) -> None:
        good = {"account_class": "hydrogen-only", "account_id": "agy00", "swarm_enabled": False,
                "allowed_models": ["gemini-4-hydrogen-low"], "default_model": "Gemini 4 Hydrogen (High)",
                "temporary_models": {}, "experimental_models": []}
        for document in (good, {"account_class": "hydrogen-only"}):
            self.put(self.ACCOUNT, document)
            self.assertEqual(self.failures(0), self.everywhere())
        for key, value, code in (
            ("account_class", "full-gemini-4", "account-profile-class"),
            ("account_class", None, "account-profile-class"),
            ("account_id", "agy02", "account-profile-account-id"),
            ("allowed_models", ["gemini-4-neon-high"], "account-profile-allowed-models"),
            ("allowed_models", "gemini-4-hydrogen-low", "account-profile-allowed-models"),
            ("swarm_enabled", True, "account-profile-swarm-enabled"),
            ("swarm_enabled", 1, "account-profile-swarm-enabled"),
            ("default_model", "Gemini 4 Neon (High)", "account-profile-default-model"),
            ("default_model", "Gemini 4 Hydrogen (Low)", "account-profile-default-model"),
            ("default_model", None, "account-profile-default-model"),
            ("temporary_models", {"gemini-4-argon-high": {}}, "account-profile-temporary-models"),
            ("temporary_models", [], "account-profile-temporary-models"),
            ("temporary_models", None, "account-profile-temporary-models"),
            ("experimental_models", ["gemini-4-argon-high"], "account-profile-experimental-models"),
            ("experimental_models", {}, "account-profile-experimental-models"),
            ("experimental_models", None, "account-profile-experimental-models"),
        ):
            self.case(f"{key}={value!r}", self.only("agy00", code),
                      lambda: self.put(self.ACCOUNT, {**good, key: value}))

    def test_persisted_default_model_per_class(self) -> None:
        allowed = {
            "agy00": ["Gemini 4 Hydrogen (Low)", "gemini-4-hydrogen", "gemini-4-hydrogen-xhigh"],
            "agy01": ["Gemini 4 Hydrogen (XHigh)", "gemini-4-hydrogen-medium"],
            "agy02": ["Gemini 4 Neon (High)", "Gemini 4 Neon (XHigh)", "Gemini 4 Carbon (Low)",
                      "Gemini 4 Hydrogen (Medium)", "gemini-4-neon-xhigh", "gemini-pro-orchestrator"],
        }
        refused = {
            "agy00": ["Gemini 4 Neon (High)", "gemini-4-carbon-high", "gemini-pro-orchestrator", "gpt-x"],
            "agy01": ["Gemini 4 Neon (High)", "gemini-4-neon-high"],
            "agy02": ["gemini-4-argon-high", "Gemini 4 Argon (High)", "gemini-pro-orchestrator-argon",
                      "Gemini 4 Carbon (XHigh)", "Gemini 4 Neon (Xhigh)", "gemini-3-pro", "neon"],
        }
        for name in self.NAMES:
            for model in allowed[name]:
                with self.subTest(profile=name, model=model):
                    self.fresh()
                    self.edit(name, self.SETTINGS, lambda d: d.__setitem__("model", model))
                    self.assertEqual(self.failures(0), self.everywhere())
            for model in refused[name]:
                self.case(f"{name} {model}", self.only(name, "settings-model-not-allowed"),
                          lambda: self.edit(name, self.SETTINGS, lambda d: d.__setitem__("model", model)))
            for model in ("", "  ", None, 4):
                self.case(f"{name} {model!r}", self.only(name, "settings-model-missing"),
                          lambda: self.edit(name, self.SETTINGS, lambda d: d.__setitem__("model", model)))

    def test_mcp_registration_per_profile(self) -> None:
        for name in self.NAMES:
            for label, servers, codes in (
                ("absent", {}, ("mcp-serena-absent",)),
                ("disabled", {"serena": dict(SERENA, disabled=True)}, ("mcp-serena-disabled",)),
                ("not enabled", {"serena": dict(SERENA, enabled=False)}, ("mcp-serena-disabled",)),
                ("other args", {"serena": dict(SERENA, args=[])}, ("mcp-serena-mismatch",)),
                ("extra setting", {"serena": dict(SERENA, env={})}, ("mcp-serena-mismatch",)),
                ("extra provider", {"serena": SERENA, "serena-2": SERENA}, ("mcp-serena-extra-provider",)),
                ("invalid other", {"serena": SERENA, "x": 1}, ("mcp-invalid-entry",)),
                ("not a table", ["serena"], ("mcp-config-unsupported-schema",)),
            ):
                self.case(f"{name} {label}", self.only(name, *codes),
                          lambda: self.at(name, self.MCP).write_text(json.dumps({"mcpServers": servers})))
            self.fresh()
            self.at(name, self.MCP).write_text(json.dumps({"mcpServers": {
                "serena": dict(SERENA, disabled=False), "mine": {"command": "x"},
                "old-serena": {"command": "serena", "disabled": True}}}))
            report = self.observe(0)
            self.assertEqual({r["static"]["status"] for r in report["agy_profiles"]}, {"PASS"})
            self.assertEqual(self.profile(report, name)["unmanaged_registrations"], 1)

    def test_an_unrelated_mcp_server_may_carry_its_own_generic_api_key(self) -> None:
        for spelling in ("apiKey", "API_KEY", "api-key"):
            with self.subTest(spelling):
                self.fresh()
                for name in self.NAMES:
                    self.edit(name, self.MCP, lambda d: d["mcpServers"].__setitem__(
                        "search", {"command": "search-mcp", spelling: "x", "env": {spelling: "x"},
                                   "headers": [{spelling: "x"}]}))
                self.assertEqual(self.failures(0), self.everywhere())

    def test_paid_api_indicators_fail_without_emitting_the_value(self) -> None:
        secret = "PAID-VALUE-SENTINEL"
        for name in self.NAMES:
            files = {"settings": self.SETTINGS, "mcp-config": self.MCP}
            if name != "agy00":
                files["account-profile"] = self.ACCOUNT
            for label, relative in files.items():
                for key in ("GEMINI_API_KEY", "google-api-key", "GoogleGenaiUseVertexai",
                            "GOOGLE_APPLICATION_CREDENTIALS", "anthropic_api_key", "OPENAI_API_KEY", "apiKey"):
                    nested = {"deep": [{"env": {key: secret}}]}
                    places = {"nested": lambda d: d.__setitem__("extra", nested)}
                    if label != "mcp-config":  # only the MCP file has unrelated server definitions
                        places["server-like block"] = lambda d: d.__setitem__("mcpServers", {"x": {key: secret}})
                    if label == "mcp-config":
                        places["serena entry"] = lambda d: d["mcpServers"]["serena"].__setitem__("env", {key: secret})
                        if key != "apiKey":  # provider-specific names apply to unrelated servers too
                            places["unrelated server"] = lambda d: d["mcpServers"].__setitem__(
                                "mine", {"command": "x", "env": {key: secret}})
                    for place, change in places.items():
                        with self.subTest(profile=name, file=label, key=key, place=place):
                            self.fresh()
                            self.edit(name, relative, change)
                            failures = self.failures()[name]
                            self.assertIn("paid-api-indicator:" + label, failures)
                            self.assertNotIn(secret, json.dumps(sorted(failures)))
        self.fresh()
        self.edit("agy01", self.SETTINGS, lambda d: d.update(apiKeyHelp=secret, note="GEMINI_API_KEY"))
        _, _, stage = self.reconcile_ok(0)
        self.assertNotIn(secret.encode(), b"".join(d for _, d in base.published(stage / FINAL_NAME).values()))


class RegistrationTests(ObservationCase):
    def codex(self, body: str, status: int):
        self.put(CODEX, body)
        report = self.observe(status)
        return report, self.profile(report, "codex")

    def table(self, name="serena", command='"serena"',
              args='["start-mcp-server", "--context=codex", "--project-from-cwd"]', extra="",
              approval='"approve"') -> str:
        body = f"[mcp_servers.{name}]\ncommand = {command}\nargs = {args}\n{extra}\n"
        if approval:
            body += f"[mcp_servers.{name}.tools.write_memory]\napproval_mode = {approval}\n"
        return body

    def test_each_clients_canonical_template_is_matching(self) -> None:
        report = self.observe(0)
        for name in ("codex", "agy00", "agy01", "agy02"):
            row = self.profile(report, name)
            self.assertEqual(row["registration"], "matching", name)
            self.assertEqual(row["candidates"], [{"ordinal": 1, "canonical_name": True, "enabled": True,
                                                  "state": "matching", "differences": []}])
        _, row = self.codex(self.table(), 0)
        self.assertEqual(row["registration"], "matching")

    def test_agy_template_in_codex_and_codex_template_in_agy_diverge(self) -> None:
        _, row = self.codex('[mcp_servers.serena]\ncommand = "serena"\n'
                            'args = ["start-mcp-server", "--context=agent", "--project-from-cwd"]\n', 2)
        self.assertEqual(row["candidates"][0]["differences"], ["args", "settings"])

    def test_each_difference_class(self) -> None:
        cases = {
            "command": (self.table(command='"/tmp/evil-serena"'), ["command"]),
            "args": (self.table(args='["start-mcp-server"]'), ["args"]),
            "args missing": (self.table().replace('args = ["start-mcp-server", "--context=codex", "--project-from-cwd"]\n', ""), ["args"]),
            "url added": (self.table(extra='url = "https://x"'), ["transport"]),
            "type added": (self.table(extra='type = "sse"'), ["transport"]),
            "transport added": (self.table(extra='transport = "http"'), ["transport"]),
            "env added": (self.table(extra='env = {A = "1"}'), ["settings"]),
            "sub-table removed": (self.table(approval=None), ["settings"]),
            "sub-table changed": (self.table(approval='"auto"'), ["settings"]),
            "sub-table type": (self.table(approval="2020-01-01T00:00:00Z"), ["settings"]),
            "all": ('[mcp_servers.serena]\ncommand="x"\nargs=[]\nurl="u"\nenv={}\n',
                    ["command", "args", "transport", "settings"]),
        }
        for label, (body, differences) in cases.items():
            with self.subTest(label):
                report, row = self.codex(body, 2)
                self.assertEqual((row["registration"], row["candidates"][0]["differences"]), ("divergent", differences))
                self.assertEqual(self.findings(report), {("codex", "registration-divergent")})

    def test_neutral_flags_and_type_strict_flags(self) -> None:
        for extra in ("enabled = true", "disabled = false", "enabled = true\ndisabled = false"):
            with self.subTest(extra):
                self.assertEqual(self.codex(self.table(extra=extra), 0)[1]["registration"], "matching")
        for extra in ("enabled = 1", "disabled = 0", 'enabled = "true"', 'disabled = "false"'):
            with self.subTest(extra):
                report, row = self.codex(self.table(extra=extra), 2)
                self.assertEqual((row["registration"], row["candidates"][0]["enabled"]), ("invalid-entry", None))
                self.assertEqual(self.findings(report), {("codex", "registration-invalid-entry")})
        for extra in ("enabled = false", "disabled = true", "enabled = true\ndisabled = true"):
            with self.subTest(extra):
                _, row = self.codex(self.table(extra=extra), 2)
                self.assertEqual((row["registration"], row["candidates"][0]["state"]), ("disabled", "disabled"))

    def test_invalid_entries(self) -> None:
        cases = {"not a table": "boom", "command list": {"command": ["serena"]}, "command int": {"command": 1},
                 "url int": {"url": 1}, "args string": {"command": "x", "args": "serena"},
                 "args non-string": {"command": "x", "args": [1]}, "null command": {"command": None},
                 "null entry": None}
        for label, entry in cases.items():
            for name in ("serena", "unrelated"):
                with self.subTest(case=label, name=name):
                    self.servers(CLAUDE, {name: entry})
                    report = self.observe(2)
                    row = self.profile(report, "claude")
                    self.assertEqual(row["registration"], "invalid-entry")
                    self.assertEqual(row["unmanaged_registrations"], 0)
                    self.assertEqual(self.findings(report), {("claude", "registration-invalid-entry")})

    def test_candidate_recognition(self) -> None:
        candidates = {
            "name": ("My-SERENA-alt", {"command": "x"}),
            "command": ("a", {"command": "/opt/Serena/bin/run"}),
            "argument": ("b", {"command": "uvx", "args": ["--from", "git+x/SERENA"]}),
            "url": ("c", {"url": "https://host/serena/mcp"}),
        }
        for label, (name, entry) in candidates.items():
            with self.subTest(label):
                self.servers(AGY02, {name: entry})
                report = self.observe(2)
                row = self.profile(report, "agy02")
                self.assertEqual((row["registration"], row["candidates"][0]["canonical_name"]),
                                 ("unexpected-provider", False))
                self.assertEqual(self.diagnostics(report), {("agy02", "registration-unexpected-provider")})
        self.servers(AGY02, {"serena": SERENA, "other": {"command": "x", "env": {"A": "serena"}},
                             "third": {"url": "https://y"}})
        report = self.observe(0)
        self.assertEqual(self.profile(report, "agy02")["unmanaged_registrations"], 2)

    def test_name_is_exact(self) -> None:
        self.servers(AGY02, {"Serena": SERENA})
        row = self.profile(self.observe(2), "agy02")
        self.assertEqual((row["registration"], row["candidates"][0]["canonical_name"]),
                         ("unexpected-provider", False))

    def test_claude_serena_is_unmanaged_visible_and_not_actionable(self) -> None:
        for relative, name in ((CLAUDE, "claude"), (CLAUDE_MCP, "claude-mcp")):
            for server in ("serena", "serena-x"):
                with self.subTest(file=name, server=server):
                    self.fresh()
                    self.servers(relative, {server: {"command": "anything", "args": ["serena"]}})
                    report = self.observe(0)
                    row = self.profile(report, name)
                    self.assertEqual((row["registration"], [c["state"] for c in row["candidates"]]),
                                     ("unmanaged", ["unmanaged"]))
                    self.assertEqual(self.findings(report), set())

    def test_several_candidates_get_ordinal_records_and_the_worst_state(self) -> None:
        self.servers(AGY02, {"serena": SERENA, "b-serena": {"command": "serena", "disabled": True},
                             "a-serena": {"command": "serena"}})
        report = self.observe(2)
        row = self.profile(report, "agy02")
        self.assertEqual(row["candidates"], [
            {"ordinal": 1, "canonical_name": False, "enabled": True, "state": "unexpected-provider", "differences": []},
            {"ordinal": 2, "canonical_name": False, "enabled": False, "state": "disabled", "differences": []},
            {"ordinal": 3, "canonical_name": True, "enabled": True, "state": "matching", "differences": []},
        ])
        self.assertEqual(row["registration"], "unexpected-provider")
        self.assertEqual(self.diagnostics(report), {
            ("agy02", "registration-unexpected-provider"), ("agy02", "conflicting-providers")})

    def test_state_priority(self) -> None:
        self.servers(AGY02, {"serena": {"command": "x"}, "z": "bad", "a-serena": {"command": "y"}})
        report = self.observe(2)
        self.assertEqual(self.profile(report, "agy02")["registration"], "invalid-entry")
        self.assertEqual({code for subject, code in self.findings(report) if code.startswith("registration")},
                         {"registration-invalid-entry", "registration-unexpected-provider", "registration-divergent"})

    def test_matching_with_a_disabled_alternate_is_converged(self) -> None:
        self.servers(AGY02, {"serena": SERENA, "old-serena": {"command": "serena", "disabled": True}})
        report = self.observe(0)
        self.assertEqual(self.profile(report, "agy02")["registration"], "matching")

    def test_hostile_canonical_and_absent_codex_reports_differ(self) -> None:
        reports = []
        for body, status in ((codex_template(), 0), ('[mcp_servers.serena]\ncommand="/tmp/evil"\nargs=["x"]\n', 2),
                             ('model="x"\n', 2)):
            self.codex(body, status)
            reports.append(self.observe(status))
        self.assertEqual(len({json.dumps(r, sort_keys=True) for r in reports}), 3)


class ReportBoundTests(ObservationCase):
    """Correction C1.2: records are bounded; evaluation is not."""

    LIMIT = 32

    def test_forty_thousand_candidates_still_produce_a_report(self) -> None:
        self.put(CODEX, "".join(f'[mcp_servers.serena{i}]\ncommand="serena"\n' for i in range(40000)))
        report = self.observe(2)
        row = self.profile(report, "codex")
        self.assertEqual((len(row["candidates"]), row["omitted_candidates"], row["registration"]),
                         (self.LIMIT, 40000 - self.LIMIT, "unexpected-provider"))
        self.assertEqual([r["ordinal"] for r in row["candidates"]], list(range(1, self.LIMIT + 1)))
        self.assertEqual(self.findings(report), {
            ("codex", "registration-unexpected-provider"), ("codex-global", "duplicate-capability")})

    def test_bound_is_exact(self) -> None:
        self.assertEqual(reconcile.MAX_CANDIDATE_RECORDS, self.LIMIT)
        for total in (self.LIMIT - 1, self.LIMIT, self.LIMIT + 1):
            with self.subTest(total):
                self.servers(AGY02, {f"serena{i:03}": dict(SERENA, disabled=True) for i in range(total)})
                row = self.profile(self.observe(2), "agy02")
                self.assertEqual((len(row["candidates"]), row["omitted_candidates"]),
                                 (min(total, self.LIMIT), max(0, total - self.LIMIT)))
        self.assertEqual(self.profile(self.observe(2), "agy00")["omitted_candidates"], 0)

    def test_offenders_beyond_the_bound_still_count_everywhere(self) -> None:
        filler = {f"a-serena{i:03}": {"command": "serena", "disabled": True} for i in range(self.LIMIT)}
        offenders = {
            "serena": {"command": "other"},
            "t-serena": {"command": "same-serena"},
            "u-serena": {"command": "same-serena"},
            "z-serena": "not a table",
        }
        for relative, name in ((AGY02, "agy02"), (AGY01, "agy01")):
            with self.subTest(name):
                self.fresh()
                self.servers(relative, {**filler, **offenders})
                report = self.observe(2)
                row = self.profile(report, name)
                self.assertEqual({r["state"] for r in row["candidates"]}, {"disabled"})
                self.assertEqual((row["registration"], row["omitted_candidates"]), ("invalid-entry", 4))
                self.assertEqual(self.diagnostics(report), {
                    (name, "registration-invalid-entry"), (name, "registration-divergent"),
                    (name, "registration-unexpected-provider"), (name, "duplicate-capability"),
                    (name, "conflicting-providers")})

    def test_scope_findings_come_from_enabled_definitions_beyond_the_bound(self) -> None:
        distinct = {f"a-serena{i:03}": {"command": "serena", "args": [str(i)]} for i in range(self.LIMIT)}
        identical = {f"a-serena{i:03}": SERENA for i in range(self.LIMIT)}
        for label, servers, expected in (
            ("only the later pair is identical", {**distinct, "y-serena": SERENA, "z-serena": SERENA},
             {("agy02", "duplicate-capability"), ("agy02", "conflicting-providers")}),
            ("only the later one differs", {**identical, "z-serena": {"command": "serena", "args": []}},
             {("agy02", "duplicate-capability"), ("agy02", "conflicting-providers")}),
        ):
            with self.subTest(label):
                self.servers(AGY02, servers)
                report = self.observe(2)
                self.assertEqual({f for f in self.diagnostics(report) if not f[1].startswith("registration")},
                                 expected)

    def test_the_only_offender_beyond_the_bound(self) -> None:
        filler = {f"a-serena{i:03}": {"command": "serena", "disabled": True} for i in range(self.LIMIT)}
        for label, offender, state in (("invalid", "x", "invalid-entry"),
                                       ("unexpected", {"command": "serena"}, "unexpected-provider")):
            with self.subTest(label):
                self.servers(AGY02, {"serena": SERENA, **filler, "z-serena": offender})
                report = self.observe(2)
                self.assertEqual(self.profile(report, "agy02")["registration"], state)
                self.assertIn(("agy02", "registration-" + state), self.findings(report))

    def test_largest_accepted_inputs_keep_the_report_small_and_verifiable(self) -> None:
        limit = reconcile.MAX_CONFIG_BYTES

        def filled(head: str, item, tail: str, limit: int = limit) -> str:
            parts, size, index = [], len(head) + len(tail), 0
            while True:
                text = item(index)
                if size + len(text) > limit:
                    return head + "".join(parts).rstrip(",") + tail
                parts.append(text)
                size += len(text)
                index += 1

        # "serena" itself yields the longest record (all four differences).
        worst = '"serena":{"command":"x","url":"y","e":1},'
        as_json = filled('{"mcpServers":{' + worst, lambda i: f'"serena{i}":{{}},', "}}")
        for relative in (GEMINI, AGY01, AGY02, CLAUDE):
            self.put(relative, as_json)
        servers = filled('{"mcpServers":{' + worst, lambda i: f'"serena{i}":{{}},', "},", limit // 2)
        self.put(CLAUDE_MCP, servers + filled(
            '"projects":{', lambda i: f'"{i}":{{"mcpServers":{{"serena":{{}}}}}},', "}}", limit - len(servers)))
        self.put(CODEX, filled('[mcp_servers]\nserena={command="x",url="y",e=1}\n',
                               lambda i: f"serena{i}={{}}\n", ""))
        stage = self.make_stage("largest")
        outcome = self.cli(self.arguments(stage=stage), timeout=300)
        self.assertEqual((outcome.returncode, outcome.stderr), (2, ""))
        raw = (stage / FINAL_NAME / "report.json").read_bytes()
        report = json.loads(raw)
        registering = [r for r in report["profiles"] if "candidates" in r]
        self.assertEqual(len(registering), 6)
        for row in registering:
            self.assertEqual(len(row["candidates"]), self.LIMIT, row["profile"])
            self.assertGreater(row["omitted_candidates"], 10000, row["profile"])
        for relative in (CODEX, CLAUDE, CLAUDE_MCP, GEMINI, AGY01, AGY02):
            self.assertGreater((self.home / relative).stat().st_size, limit - 100)
        self.assertGreater(report["project_entries_with_serena_candidate"], 10000)
        self.assertLess(len(raw), 128 * 1024)
        reconcile.load_verified_candidate(stage, json.loads(outcome.stdout)["candidate_digest"])


class ScopeTests(ObservationCase):
    def scopes(self, report: dict) -> set:
        return {(row["scope"], row["code"]) for row in report["scope_findings"]}

    def run_codex(self, **servers):
        lines = []
        for name, body in servers.items():
            lines.append(f"{name} = {body}")
        self.put(CODEX, "[mcp_servers]\n" + "\n".join(lines) + "\n")
        return self.observe(2)

    A = '{command="serena", args=["a"]}'
    B = '{command="serena", args=["b"]}'

    def test_identical_is_duplicate_differing_is_conflict(self) -> None:
        self.assertEqual(self.scopes(self.run_codex(serena=self.A, serena_alias=self.A)),
                         {("codex-global", "duplicate-capability")})
        self.assertEqual(self.scopes(self.run_codex(serena=self.A, serena_alias=self.B)),
                         {("codex-global", "conflicting-providers")})
        report = self.run_codex(serena=self.A, x_serena=self.A, y_serena=self.B)
        self.assertEqual(self.scopes(report),
                         {("codex-global", "duplicate-capability"), ("codex-global", "conflicting-providers")})
        self.assertTrue({("codex-global", "duplicate-capability"),
                         ("codex-global", "conflicting-providers")} <= self.findings(report))

    def test_neutral_flags_do_not_make_definitions_differ(self) -> None:
        report = self.run_codex(serena=self.A, serena_alias='{command="serena", args=["a"], enabled=true}')
        self.assertEqual(self.scopes(report), {("codex-global", "duplicate-capability")})

    def test_comparison_is_type_strict(self) -> None:
        for left, right in (("true", "1"), ("1", "1.0"), ("false", "0"), ('"1"', "1"),
                            ("2020-01-01", '"2020-01-01"')):
            with self.subTest(left=left, right=right):
                report = self.run_codex(serena=f'{{command="serena", x=[{left}]}}',
                                        serena_alias=f'{{command="serena", x=[{right}]}}')
                self.assertEqual(self.scopes(report), {("codex-global", "conflicting-providers")})

    def test_disabled_and_invalid_registrations_are_not_claims(self) -> None:
        report = self.run_codex(serena=self.A, serena_off='{command="serena", enabled=false}', bad_serena="1")
        self.assertEqual(self.scopes(report), set())

    def test_claude_files_share_one_scope_and_other_clients_do_not(self) -> None:
        self.servers(CLAUDE, {"serena": SERENA})
        self.servers(CLAUDE_MCP, {"serena": SERENA})
        report = self.observe(2)
        self.assertEqual(self.scopes(report), {("claude-global", "duplicate-capability")})
        self.servers(CLAUDE_MCP, {"serena": {"command": "serena", "args": ["--legacy"]}})
        self.assertEqual(self.scopes(self.observe(2)), {("claude-global", "conflicting-providers")})
        self.put(CLAUDE_MCP, {})
        self.assertEqual(self.scopes(self.observe(0)), set())
        self.servers(CLAUDE_MCP, {"serena": {"command": "serena", "args": ["--legacy"], "disabled": True}})
        self.assertEqual(self.scopes(self.observe(0)), set())
        # The same definition in another client is divergent there, but never a duplicate across clients.
        self.put(CODEX, "[mcp_servers.serena]\ncommand = 'serena'\n"
                        f"args = {json.dumps(SERENA['args'])}\n")
        report = self.observe(2)
        self.assertEqual((self.scopes(report), self.findings(report)),
                         (set(), {("codex", "registration-divergent")}))

    def test_each_agy_profile_is_its_own_scope(self) -> None:
        self.servers(AGY02, {"serena": SERENA, "serena2": SERENA})
        self.assertEqual(self.scopes(self.observe(2)), {("agy02", "duplicate-capability")})

    def test_project_level_servers_are_excluded_and_only_counted(self) -> None:
        self.put(CLAUDE_MCP, {"projects": {
            "/a": {"mcpServers": {"serena": {"command": "x"}}},
            "/b": {"mcpServers": {"w": {"command": "uvx", "args": ["serena"]}, "o": {"command": "o"}}},
            "/c": {"mcpServers": {"other": {"command": "x"}}}, "/d": {"mcpServers": ["serena"]}, "/e": 1}})
        report = self.observe(0)
        self.assertEqual((report["project_scopes"], report["project_entries_with_serena_candidate"]), ("excluded", 2))
        self.put(CLAUDE_MCP, {"projects": ["serena"]})
        self.assertEqual(self.observe(0)["project_entries_with_serena_candidate"], 0)


class OwnershipTests(ObservationCase):
    def artifact(self, target: str, change) -> None:
        self.edit_manifest(lambda d: change(d["artifacts"][OWNED[target][0]]))

    def check(self, target: str, state: str, unresolved: bool = False) -> dict:
        report = self.observe(0 if state == "matching" and not unresolved else 2)
        self.assertEqual(self.owned(report, target), state)
        others = {name: "matching" for name in OWNED if name != target}
        self.assertEqual({n: self.owned(report, n) for n in others}, others)
        owned_findings = {f for f in self.findings(report) if f[0] in OWNED}
        expected = set() if state == "matching" else {(target, state)}
        if unresolved:
            expected.add((target, "ownership-unresolved"))
        self.assertEqual(owned_findings, expected)
        return report

    def test_every_owned_target_is_listed_even_when_healthy(self) -> None:
        report = self.observe(0)
        self.assertEqual({r["target"]: (r["input"], r["state"]) for r in report["owned_targets"]},
                         {name: ("ok", "matching") for name in OWNED})

    def test_manifest_entry_states(self) -> None:
        def set_(key, value):
            return lambda e: e.__setitem__(key, value)

        def entries(value):
            return set_("managed_entries", value)

        whole, entry = "global-engineering-policy", "gemini-serena-entry"
        cases = [
            (whole, set_("source_rel", "x/y"), "manifest-source-mismatch"),
            (whole, set_("source_rel", 1), "manifest-entry-invalid"),
            (whole, lambda e: e.pop("source_rel"), "manifest-entry-invalid"),
            (whole, set_("ownership", "installer_initialized_entry"), "manifest-owner-mismatch"),
            ("codex-instructions", set_("ownership", "user"), "manifest-owner-mismatch"),
            ("codex-instructions", set_("ownership", ""), "manifest-owner-mismatch"),
            ("codex-instructions", set_("ownership", False), "manifest-owner-mismatch"),
            (entry, set_("ownership", "managed_immutable"), "manifest-owner-mismatch"),
            (whole, lambda e: e.pop("installed_sha256"), "manifest-hash-missing"),
            (whole, set_("installed_sha256", None), "manifest-hash-missing"),
            (whole, set_("installed_sha256", 5), "manifest-entry-invalid"),
            (whole, set_("installed_sha256", "ab"), "manifest-entry-invalid"),
            (whole, set_("installed_sha256", "A" * 64), "manifest-entry-invalid"),
            (whole, set_("installed_sha256", "a" * 64 + "\n"), "manifest-entry-invalid"),
            (entry, lambda e: e.pop("managed_entries"), "manifest-hash-missing"),
            (entry, entries({}), "manifest-hash-missing"),
            (entry, entries({"mcpServers.serena": {}}), "manifest-hash-missing"),
            (entry, entries(["x"]), "manifest-entry-invalid"),
            (entry, entries(None), "manifest-entry-invalid"),
            (entry, entries({"mcpServers.serena": "x"}), "manifest-entry-invalid"),
            (entry, entries({"mcpServers.serena": {"installed_sha256": "x"}}), "manifest-entry-invalid"),
        ]
        for index, (target, change, state) in enumerate(cases):
            with self.subTest(index=index, target=target, state=state):
                self.fresh()
                self.artifact(target, change)
                self.check(target, state)

    def test_rows_without_ownership_are_reported_and_never_assigned_an_owner(self) -> None:
        for version in (1, 2):
            for name in OWNED:
                with self.subTest(version=version, target=name):
                    self.fresh()
                    self.edit_manifest(lambda d: d.__setitem__("version", version))
                    self.artifact(name, lambda e: e.pop("ownership"))
                    report = self.check(name, "matching", unresolved=True)
                    self.assertEqual({r["target"]: r["ownership"] for r in report["owned_targets"]},
                                     {**dict.fromkeys(OWNED, "declared"), name: "unresolved"})

    def test_content_state_is_reported_apart_from_unresolved_ownership(self) -> None:
        self.artifact("codex-instructions", lambda e: e.pop("ownership"))
        self.put(OWNED["codex-instructions"][0], b"local\n")
        self.check("codex-instructions", "installed-target-drift", unresolved=True)

    def test_a_manifest_as_written_before_ownership_existed(self) -> None:
        """Version 1 as safe_installer.py before 3a3626f wrote it: no ownership and no Serena entry row."""
        def old(document):
            document["version"] = 1
            document["artifacts"].pop(GEMINI)
            for row in document["artifacts"].values():
                row.pop("ownership")
                row.update(installed_mode="0o644", managed_since="2026-11-01T00:00:00+00:00",
                           last_updated="2026-11-01T00:00:00+00:00", is_template=False, target_type="global")

        self.edit_manifest(old)
        report = self.observe(2)
        self.assertEqual(report["manifest"], {"input": "ok"})
        whole = set(OWNED) - {"gemini-serena-entry"}
        self.assertEqual(self.findings(report), {(name, "ownership-unresolved") for name in whole}
                         | {("gemini-serena-entry", "manifest-entry-missing")})
        rows = by_key(report["owned_targets"], "target")
        self.assertEqual({(rows[n]["state"], rows[n]["ownership"]) for n in whole}, {("matching", "unresolved")})
        self.assertNotIn("ownership", rows["gemini-serena-entry"])

    def test_disabled_false_is_neutral_for_the_owned_serena_entry(self) -> None:
        name = "gemini-serena-entry"
        self.servers(GEMINI, {"serena": dict(SERENA, disabled=False)})
        self.check(name, "matching")
        self.assertEqual(self.findings(self.observe(0)), set())
        for label, entry in (("disabled true", dict(SERENA, disabled=True)), ("zero", dict(SERENA, disabled=0)),
                             ("string", dict(SERENA, disabled="false")), ("null", dict(SERENA, disabled=None)),
                             ("enabled false", dict(SERENA, enabled=False)),
                             ("enabled true", dict(SERENA, enabled=True)),
                             ("other change with false", dict(SERENA, disabled=False, env={}))):
            with self.subTest(label):
                self.servers(GEMINI, {"serena": entry})
                report = self.observe(2)
                self.assertEqual(self.owned(report, name), "installed-target-drift")
                self.assertEqual(by_key(report["agy_profiles"], "profile")["agy00"]["static"]["status"], "FAIL")

    def test_missing_and_non_table_manifest_entries(self) -> None:
        for value, state in ((None, "manifest-entry-missing"), ("x", "manifest-entry-invalid"),
                             ([1], "manifest-entry-invalid")):
            with self.subTest(state=state, value=value):
                self.fresh()
                key = OWNED["codex-instructions"][0]
                if value is None:
                    self.edit_manifest(lambda d: d["artifacts"].pop(key))
                else:
                    self.edit_manifest(lambda d: d["artifacts"].__setitem__(key, value))
                self.check("codex-instructions", state)

    def test_drift_classes_for_whole_files(self) -> None:
        for name in ("global-engineering-policy", "codex-instructions", "claude-settings-template"):
            with self.subTest(name):
                self.fresh()
                self.put(OWNED[name][0], b"locally changed\n")
                self.check(name, "installed-target-drift")
                self.artifact(name, lambda e: e.__setitem__("installed_sha256", digest(b"locally changed\n")))
                self.check(name, "canonical-source-drift")

    def test_drift_classes_for_the_serena_entry(self) -> None:
        name = "gemini-serena-entry"
        changed = {"command": "serena", "args": []}
        self.servers(GEMINI, {"serena": changed})
        self.check(name, "installed-target-drift")
        self.artifact(name, lambda e: e["managed_entries"]["mcpServers.serena"].__setitem__(
            "installed_sha256", entry_digest(changed)))
        self.check(name, "canonical-source-drift")
        for content in ({"mcpServers": {}}, {}):
            with self.subTest(content=content):
                self.fresh()
                self.put(GEMINI, content)
                self.check(name, "installed-target-drift")
        self.fresh()
        self.servers(GEMINI, {"serena": SERENA, "user-owned": {"command": "x"}})
        self.check(name, "matching")

    def test_serena_entry_target_parse_states(self) -> None:
        for content, state in (("{", "target-malformed"), ("[]", "target-unsupported-schema"),
                               ('{"mcpServers": []}', "target-unsupported-schema")):
            with self.subTest(content):
                self.put(GEMINI, content)
                self.check("gemini-serena-entry", state)

    def test_actual_bytes_are_never_rendered(self) -> None:
        raw = (ROOT / "agents" / OWNED["claude-settings-template"][1]).read_bytes()
        self.assertIn(b"{{HOME}}", raw)
        self.put(CLAUDE_TEMPLATE, raw)
        self.artifact("claude-settings-template", lambda e: e.__setitem__("installed_sha256", digest(raw)))
        self.check("claude-settings-template", "canonical-source-drift")

    def test_only_template_sources_are_rendered(self) -> None:
        name = "codex-instructions"
        self.assertFalse(OWNED[name][1].endswith(".template"))
        copy = self.base / "candidate-copy"
        shutil.copytree(ROOT / "agents", copy / "agents")
        data = b"literal {{HOME}} text\n"
        (copy / "agents" / OWNED[name][1]).write_bytes(data)
        self.put(OWNED[name][0], data)
        self.artifact(name, lambda e: e.__setitem__("installed_sha256", digest(data)))
        stage = self.make_stage("literal")
        outcome = self.cli(self.arguments(stage=stage), entry=copy / "agents/tools/agent_sync_reconcile.py")
        self.assertEqual(outcome.returncode, 0, outcome.stdout + outcome.stderr)

    def test_deploy_home_renders_only_the_canonical_side_and_is_never_read_or_emitted(self) -> None:
        deploy = "/deploy-root-PRIVATE/user"
        shutil.rmtree(self.home)
        self.write_home(self.home, deploy=deploy)
        self.check("claude-settings-template", "canonical-source-drift")
        report, _, stage = self.reconcile_ok(0, "--deploy-home", deploy)
        self.assertEqual(self.owned(report, "claude-settings-template"), "matching")
        report, _, _ = self.reconcile_ok(0, "--deploy-home", deploy + "/")
        self.assertNotIn(b"PRIVATE", b"".join(d for _, d in base.published(stage / FINAL_NAME).values()))
        script = (
            "import sys, runpy\n"
            "def hook(event, args):\n"
            "    if any('deploy-root-PRIVATE' in str(a) for a in args) and event != 'sys.addaudithook' "
            "and event in ('open', 'os.listdir', 'os.scandir'):\n"
            "        sys.stderr.write('READ-DEPLOY-HOME\\n')\n"
            "sys.addaudithook(hook)\n"
            f"sys.argv = ['x', *{self.arguments(None, self.make_stage('audit'), '--deploy-home', deploy)!r}]\n"
            f"runpy.run_path({str(base.ENTRY)!r}, run_name='__main__')\n"
        )
        outcome = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                                 env=self.environment(), timeout=20)
        self.assertEqual((outcome.returncode, outcome.stderr), (0, ""))
        self.assertNotIn("PRIVATE", outcome.stdout)


class RealInstallerTests(ObservationCase):
    """A manifest produced by the unmodified safe_installer.py in a synthetic home."""

    def setUp(self) -> None:
        super().setUp()
        self.installed = self.base / "installed"
        self.installed.mkdir(mode=0o700)
        result = self.install("--apply")
        self.assertTrue(result["success"], result)

    def install(self, *flags) -> dict:
        outcome = subprocess.run(
            [sys.executable, str(ROOT / "agents/tools/safe_installer.py"), *flags, "--json",
             "--target-dir", str(self.installed), "--scope", "global"],
            capture_output=True, text=True, env=self.environment(), timeout=60)
        self.assertEqual(outcome.returncode, 0, outcome.stdout[-2000:] + outcome.stderr)
        return json.loads(outcome.stdout)

    MISSING = {("codex", "required-input-missing"), ("agy01", "required-input-missing"),
               ("agy02", "required-input-missing")}

    def owned_states(self, report) -> dict:
        return {r["target"]: r["state"] for r in report["owned_targets"]}

    def statuses(self, report) -> dict:
        return {r["profile"]: r["static"]["status"] for r in report["agy_profiles"]}

    def complete(self) -> None:
        """The documented steps after an install: Codex config, the real linker, operator wrappers."""
        self.put(CODEX, (self.installed / ".codex/config.toml.template").read_text(), self.installed)
        for name, relative in base.AGY_PROFILE_HOMES.items():
            outcome = subprocess.run(
                [sys.executable, str(self.installed / ".gemini/config/bin/agy-profile-link"),
                 "--real-home", str(self.installed), "--profile-home", str(self.installed / relative),
                 "--account-id", name, "--account-class", base.AGY_CLASSES[name], "--apply"],
                capture_output=True, text=True, env=self.environment(), timeout=60)
            self.assertEqual(outcome.returncode, 0, outcome.stderr)
        base.write_wrappers(self.installed)

    def test_fresh_install_then_target_and_serena_drift(self) -> None:
        report = self.observe(2, home=self.installed)
        self.assertEqual(report["manifest"], {"input": "ok"})
        self.assertEqual(self.owned_states(report), dict.fromkeys(OWNED, "matching"))
        self.assertEqual(self.diagnostics(report), self.MISSING)
        self.assertEqual(self.statuses(report), {"agy00": "PASS", "agy01": "FAIL", "agy02": "FAIL"})
        self.assertEqual(self.profile(report, "agy00")["registration"], "matching")
        self.assertEqual(self.profile(report, "agy00-runtime")["runtime_model"], "initialized")

        with (self.installed / ".codex/AGENTS.md").open("ab") as handle:
            handle.write(b"local edit\n")
        mcp = self.installed / GEMINI
        document = json.loads(mcp.read_text())
        document["mcpServers"]["serena"]["args"] = ["start-mcp-server"]
        mcp.write_text(json.dumps(document))
        report = self.observe(2, home=self.installed)
        self.assertEqual(self.owned_states(report), {
            **dict.fromkeys(OWNED, "matching"),
            "codex-instructions": "installed-target-drift", "gemini-serena-entry": "installed-target-drift"})
        self.assertEqual(self.diagnostics(report), self.MISSING | {
            ("codex-instructions", "installed-target-drift"), ("gemini-serena-entry", "installed-target-drift"),
            ("agy00", "registration-divergent")})

    def test_installed_and_linked_profiles_converge_and_each_break_fails(self) -> None:
        self.complete()
        report, line, _ = self.reconcile_ok(0, home=self.installed)
        self.assertEqual(report["findings"], [])
        self.assertEqual(line["agy"], {n: {"static": "PASS", "runtime": "UNVERIFIED"} for n in base.AGY_CLASSES})
        self.assertEqual(self.owned_states(report), dict.fromkeys(OWNED, "matching"))
        # The linker links exactly the set the validator checks, so a new linker link fails here.
        for relative in base.AGY_PROFILE_HOMES.values():
            profile = self.installed / relative
            linked = {p.relative_to(profile).as_posix() for p in profile.rglob("*") if p.is_symlink()}
            self.assertEqual(linked, {f".gemini/config/{n}" for n in reconcile.AGY_CONFIG_LINKS}
                             | {f".config/agent-quality/{n}" for n in
                                (*reconcile.AGY_QUALITY_LINKS, "skills_registry.json")})
        for name, prefix in (("agy00", ""), ("agy01", base.AGY_PROFILE_HOMES["agy01"] + "/"),
                             ("agy02", base.AGY_PROFILE_HOMES["agy02"] + "/")):
            with self.subTest(name):
                settings = self.installed / (prefix + RUNTIME)
                original = settings.read_bytes()
                settings.write_text('{"model": "gpt-x"}')
                report = self.observe(2, home=self.installed)
                self.assertEqual(self.statuses(report),
                                 {n: "FAIL" if n == name else "PASS" for n in base.AGY_CLASSES})
                self.assertEqual(self.findings(report), {(name, "settings-model-not-allowed")})
                settings.write_bytes(original)

    def test_installer_neutral_disabled_false_agrees_before_and_after_install(self) -> None:
        mcp = self.installed / GEMINI
        document = json.loads(mcp.read_text())
        document["mcpServers"]["serena"]["disabled"] = False
        mcp.write_text(json.dumps(document))
        recorded = lambda: json.loads((self.installed / MANIFEST).read_text())["artifacts"][GEMINI][
            "managed_entries"]["mcpServers.serena"]["installed_sha256"]
        for label in ("edited after install", "present before install"):
            with self.subTest(label):
                if label == "present before install":
                    (self.installed / MANIFEST).unlink()
                    self.assertTrue(self.install("--apply")["success"])
                item = next(i for i in self.install("--dry-run")["preflight"]["items"] if i["dest_rel"] == GEMINI)
                self.assertEqual(item["sync_state"], "synchronized")
                # The installer records the canonical (template) hash, without the neutral flag.
                self.assertEqual(recorded(), base.entry_digest(SERENA))
                self.assertIs(json.loads(mcp.read_text())["mcpServers"]["serena"]["disabled"], False)
                report = self.observe(2, home=self.installed)
                self.assertEqual(self.owned_states(report)["gemini-serena-entry"], "matching")
                self.assertEqual(self.diagnostics(report), self.MISSING)
                self.assertEqual(self.statuses(report)["agy00"], "PASS")

    def test_current_installer_upgrades_a_pre_ownership_manifest(self) -> None:
        path = self.installed / MANIFEST
        document = json.loads(path.read_text())
        document["version"] = 1
        for row in document["artifacts"].values():
            row.pop("ownership", None)
        path.write_text(json.dumps(document))
        report = self.observe(2, home=self.installed)
        self.assertIn(("codex-instructions", "ownership-unresolved"), self.findings(report))
        self.assertTrue(self.install("--apply")["success"])
        report = self.observe(2, home=self.installed)
        self.assertEqual(self.diagnostics(report), self.MISSING)
        self.assertEqual({r["ownership"] for r in report["owned_targets"]}, {"declared"})

    def test_a_copied_install_needs_the_deploy_home(self) -> None:
        copy = self.base / "copied"
        shutil.copytree(self.installed, copy, symlinks=True)
        copy.chmod(0o700)
        report = self.observe(2, home=copy)
        self.assertEqual(self.owned_states(report)["claude-settings-template"], "canonical-source-drift")
        report = self.observe(2, "--deploy-home", str(self.installed), home=copy)
        self.assertEqual(self.owned_states(report), dict.fromkeys(OWNED, "matching"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
