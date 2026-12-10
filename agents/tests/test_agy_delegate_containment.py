#!/usr/bin/env python3
"""Containment tests for the AGY delegate research mode: pins, agent, allowlist, tripwire, run record. Offline only."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_delegate_test_guard as guard  # noqa: E402

AGENTS = Path(__file__).resolve().parents[1]
RUNNER = AGENTS / "agy/delegate/agy-delegate"
TRACKED_AGENT = AGENTS / "agy/delegate/agents/research/agent.md"
HARNESS2 = Path.home() / "harness2-cli"
PROMPT_TEXT = "UNIQUE-PROMPT-SENTINEL-4471 explore the code"
GOOD = TRACKED_AGENT.read_text()

_REAL_LOG_BEFORE = guard.state()
_REAL_RUNS_BEFORE = guard.runs_state()


def tearDownModule():
    guard.assert_untouched(_REAL_LOG_BEFORE)
    if guard.runs_state() != _REAL_RUNS_BEFORE:
        raise AssertionError("test suite wrote a run record to the real runs directory")


def stream(*steps, response="the answer"):
    lines = [{"event": "init", "init": {"agent": "research", "tools": ["read_file", "search_web", "invoke_subagent"]}}]
    lines += [{"event": "step_update", "step_update": s} for s in steps]
    lines.append({"event": "result", "result": {"status": "SUCCESS", "response": response}})
    return "".join(json.dumps(x) + "\n" for x in lines)


def read_step(name="read_file"):
    return {"state": "DONE", "step_type": "tool", "tool_name": name, "tool_info": {"name": name, "parameters": {"Path": "/workspace/a"}}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agy-contain-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.log = self.tmp / "state" / "events.jsonl"
        p = mock.patch.dict(os.environ, {"AGY_DELEGATE_EVENT_LOG": str(self.log)})
        p.start()
        self.addCleanup(p.stop)
        for var in ("AGY_DELEGATE_ACTIVE", "CODEX_DELEGATE_ACTIVE", "AGY_DELEGATE_DEPTH"):
            q = mock.patch.dict(os.environ)
            q.start()
            self.addCleanup(q.stop)
            os.environ.pop(var, None)
        self.mod = runpy.run_path(str(RUNNER))["main"].__globals__
        # synthetic AGY binary and agent tree, pinned to themselves
        self.agy = self.tmp / "fake-agy"
        self.agy.write_bytes(b"synthetic agy\n")
        self.agy.chmod(0o700)
        self.agents = self.tmp / "agents"
        (self.agents / "research").mkdir(parents=True)
        self.agent = self.agents / "research/agent.md"
        self.agent.write_text(GOOD)
        self.agent.chmod(0o644)
        self.cfg = self.tmp / "cfg"
        self.cfg.mkdir(mode=0o700)
        self.allow = self.cfg / "workspaces.json"
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        (self.ws / "a.txt").write_text("hello\n")
        self.commit(self.ws)
        self.repin()
        (self.tmp / "token").write_text(json.dumps({"token": {"access_token": "synthetic-access-" + "a" * 32}}))
        self.mod.update(WORKSPACES_FILE=self.allow, BWRAP="/usr/bin/true",
                        live_profile_ready=lambda w, r, m: (self.tmp / "token", None))
        self.write_allow([{"path": str(self.ws), "modes": ["research"]}])

    def commit(self, repo):
        env = {"PATH": "/usr/bin", "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        for argv in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@e.invalid", "commit", "-qm", "i"]):
            subprocess.run(["/usr/bin/git", *argv], cwd=repo, env=env, check=True, capture_output=True)

    def repin(self):
        self.mod["AGY"] = str(self.agy)
        self.mod["AGY_PIN"] = {"sha256": hashlib.sha256(self.agy.read_bytes()).hexdigest(), "version": "test"}
        self.mod["AGENTS_DIR"] = self.agents
        self.mod["AGENT_PINS"] = {"research": {"sha256": hashlib.sha256(self.agent.read_bytes()).hexdigest(),
                                               "tools": ("read_file",)}}

    def write_allow(self, workspaces, version=1, raw=None):
        self.allow.unlink(missing_ok=True)
        self.allow.write_text(raw if raw is not None else json.dumps({"version": version, "workspaces": workspaces}))
        self.allow.chmod(0o600)

    def with_agent(self, text):
        self.agent.write_text(text)
        self.repin()


class AgentAdmission(Base):
    def admit(self):
        return self.mod["admit_agent"]("research")

    def test_tracked_agent_matches_the_source_pin_and_is_bound_as_verified_bytes(self):
        real = runpy.run_path(str(RUNNER))
        fd = real["admit_agent"]("research")  # real constants, real tracked file
        self.assertEqual(os.pread(fd, 9999, 0), TRACKED_AGENT.read_bytes())
        os.close(fd)
        self.assertEqual(hashlib.sha256(TRACKED_AGENT.read_bytes()).hexdigest(), real["AGENT_PINS"]["research"]["sha256"])

    def test_good_agent_is_admitted_from_a_sealed_memfd(self):
        fd = self.admit()
        with self.assertRaises(OSError):
            os.pwrite(fd, b"x", 0)
        os.close(fd)

    def test_missing_agent_file(self):
        self.agent.unlink()
        with self.assertRaises(self.mod["ContainmentError"]):
            self.admit()

    def test_hash_mismatch_after_edit(self):
        self.agent.write_text(GOOD + "\n# tampered\n")
        with self.assertRaisesRegex(self.mod["ContainmentError"], "pin"):
            self.admit()

    def test_structurally_bad_agents_fail_even_when_the_pin_matches(self):
        bad = {
            "no tools key": GOOD.replace("tools:\n  - read_file\n", ""),
            "extra tool": GOOD.replace("  - read_file\n", "  - read_file\n  - search_web\n"),
            "wrong tool": GOOD.replace("read_file", "search_web"),
            "empty tools": GOOD.replace("tools:\n  - read_file\n", "tools:\n"),
            "flow style tools": GOOD.replace("tools:\n  - read_file\n", "tools: [read_file]\n"),
            "duplicate key": GOOD.replace("mainAgent: true\n", "mainAgent: true\nmainAgent: false\n"),
            "duplicate tools key": GOOD.replace("model: inherit\n", "model: inherit\ntools:\n  - read_file\n"),
            "unknown key": GOOD.replace("model: inherit\n", "model: inherit\nmcpServers: x\n"),
            "name mismatch": GOOD.replace("name: research", "name: other"),
            "no front matter": GOOD.split("---\n", 2)[2],
            "unterminated": GOOD.replace("model: inherit\n---\n", "model: inherit\n"),
            "crlf": GOOD.replace("\n", "\r\n"),
            "blank line in front matter": GOOD.replace("model: inherit\n", "model: inherit\n\n"),
        }
        for label, text in bad.items():
            with self.subTest(label):
                self.with_agent(text)
                with self.assertRaises(self.mod["ContainmentError"]):
                    self.admit()

    def test_symlinked_or_group_writable_agent_file(self):
        real = self.tmp / "real-agent.md"
        real.write_text(GOOD)
        self.agent.unlink()
        self.agent.symlink_to(real)
        with self.assertRaises(self.mod["ContainmentError"]):
            self.admit()
        self.agent.unlink()
        self.agent.write_text(GOOD)
        self.agent.chmod(0o664)
        with self.assertRaises(self.mod["ContainmentError"]):
            self.admit()

    def test_symlinked_agent_directory(self):
        shutil.move(self.agents / "research", self.tmp / "elsewhere")
        (self.agents / "research").symlink_to(self.tmp / "elsewhere")
        with self.assertRaises(self.mod["ContainmentError"]):
            self.admit()


class AgyAdmission(Base):
    def test_pinned_binary_is_admitted_and_fd_is_the_hashed_object(self):
        fd = self.mod["admit_agy"]()
        self.assertEqual(os.pread(fd, 100, 0), b"synthetic agy\n")
        os.close(fd)

    def test_mismatch_missing_symlink_group_writable_and_non_executable(self):
        link = self.tmp / "link-agy"
        link.symlink_to(self.agy)
        for label, path, content, mode in (
                ("mismatch", self.agy, b"swapped\n", 0o700), ("symlink", link, b"synthetic agy\n", 0o700),
                ("group-writable", self.agy, b"synthetic agy\n", 0o770), ("world-writable", self.agy, b"synthetic agy\n", 0o702),
                ("not executable", self.agy, b"synthetic agy\n", 0o600), ("missing", self.tmp / "nope", b"", 0o700)):
            with self.subTest(label):
                self.agy.write_bytes(content or b"x")
                self.agy.chmod(mode)
                self.mod["AGY"] = str(path)
                with self.assertRaises(self.mod["ContainmentError"]):
                    self.mod["admit_agy"]()

    def test_real_pin_constant_and_version_metadata(self):
        pin = runpy.run_path(str(RUNNER))["AGY_PIN"]
        self.assertEqual(pin, {"sha256": "f3eb9b40b736feb411c086e41f2bb314af91470c60d4fe1973125482f983e449",
                               "version": "1.5.25"})


class Allowlist(Base):
    def load(self):
        return self.mod["load_allowlist"]()

    def test_valid_file(self):
        self.assertEqual(self.load(), {str(self.ws): {"research"}})

    def test_missing_file_and_missing_directory_mean_default_deny(self):
        self.allow.unlink()
        with self.assertRaises(self.mod["AllowlistMissing"]):
            self.load()
        self.mod["WORKSPACES_FILE"] = self.tmp / "nodir/workspaces.json"
        with self.assertRaises(self.mod["AllowlistMissing"]):
            self.load()

    def test_invalid_contents_are_containment_errors(self):
        ws = str(self.ws)
        link = self.tmp / "wslink"
        link.symlink_to(self.ws)
        entry = {"path": ws, "modes": ["research"]}
        raws = {
            "malformed": "{not json",
            "duplicate key": '{"version":1,"version":1,"workspaces":[]}',
            "duplicate entry key": '{"version":1,"workspaces":[{"path":"%s","path":"%s","modes":["research"]}]}' % (ws, ws),
            "unknown top key": json.dumps({"version": 1, "workspaces": [], "extra": 1}),
            "unknown entry key": json.dumps({"version": 1, "workspaces": [{**entry, "glob": "*"}]}),
            "version 2": json.dumps({"version": 2, "workspaces": []}),
            "version true": json.dumps({"version": True, "workspaces": []}),
            "relative path": json.dumps({"version": 1, "workspaces": [{"path": "ws", "modes": ["research"]}]}),
            "trailing slash": json.dumps({"version": 1, "workspaces": [{"path": ws + "/", "modes": ["research"]}]}),
            "dotdot": json.dumps({"version": 1, "workspaces": [{"path": ws + "/../ws", "modes": ["research"]}]}),
            "symlink path": json.dumps({"version": 1, "workspaces": [{"path": str(link), "modes": ["research"]}]}),
            "root": json.dumps({"version": 1, "workspaces": [{"path": "/", "modes": ["research"]}]}),
            "unknown mode": json.dumps({"version": 1, "workspaces": [{"path": ws, "modes": ["root"]}]}),
            "empty modes": json.dumps({"version": 1, "workspaces": [{"path": ws, "modes": []}]}),
            "duplicate modes": json.dumps({"version": 1, "workspaces": [{"path": ws, "modes": ["research", "research"]}]}),
            "duplicate paths": json.dumps({"version": 1, "workspaces": [entry, entry]}),
            "oversize": json.dumps({"version": 1, "workspaces": [], "pad": "x" * 20000}),
        }
        for label, raw in raws.items():
            with self.subTest(label):
                self.write_allow(None, raw=raw)
                with self.assertRaises(self.mod["ContainmentError"]):
                    self.load()

    def test_symlinked_or_group_writable_file_or_directory(self):
        real = self.tmp / "real.json"
        real.write_text('{"version":1,"workspaces":[]}')
        real.chmod(0o600)
        self.allow.unlink()
        self.allow.symlink_to(real)
        with self.assertRaises(self.mod["ContainmentError"]):
            self.load()
        self.allow.unlink()
        self.write_allow([])
        self.allow.chmod(0o660)
        with self.assertRaises(self.mod["ContainmentError"]):
            self.load()
        self.allow.chmod(0o600)
        self.cfg.chmod(0o770)
        with self.assertRaises(self.mod["ContainmentError"]):
            self.load()
        self.cfg.chmod(0o700)
        moved = self.tmp / "cfg-real"
        self.cfg.rename(moved)
        self.cfg.symlink_to(moved)
        with self.assertRaises(self.mod["ContainmentError"]):
            self.load()

    def test_installer_never_writes_the_allowlist(self):
        src = (AGENTS / "tools/safe_installer.py").read_text()
        self.assertNotIn("workspaces.json", src)
        self.assertNotIn("agy-delegate/workspaces", src)


class EndToEnd(Base):
    """main() with the real admission and tripwire code and a scripted fake sandbox process."""

    def fake_sandbox(self, output: str):
        script = self.tmp / "stream.out"
        script.write_text(output)
        code = ("import os,sys;os.write(int(sys.argv[1]),b'{}');sys.stdin.read();"
                f"sys.stdout.write(open({str(script)!r}).read())")
        self.cmds = []

        def live_command(token, workspace, model, agent, agy_fd, agent_fd):
            self.cmds.append((agent, agy_fd, agent_fd, os.pread(agy_fd, 100, 0), os.pread(agent_fd, 9999, 0)))
            return ["/usr/bin/python3", "-c", code, "{info_fd}"]
        self.mod["live_command"] = live_command

    def run_main(self, workspace=None, mode="read-only"):
        prompt = self.tmp / "prompt.txt"
        prompt.write_text(PROMPT_TEXT)
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.mod["main"](["--live", "--caller", "codex", "--worker", "agy00", "--role", "researcher",
                                   "--model", "gemini-4-hydrogen-low", "--workspace", str(workspace or self.ws),
                                   "--prompt-file", str(prompt), "--mode", mode])
        self.err = err.getvalue()
        return rc, json.loads(out.getvalue())

    def records(self):
        return [json.loads(p.read_text()) for p in sorted((self.log.parent / "runs").glob("*.json"))]

    def test_benign_read_only_stream_succeeds_and_uses_pinned_agent_and_binary(self):
        self.fake_sandbox(stream(read_step()))
        rc, env = self.run_main()
        self.assertEqual((rc, env["event"]["outcome"], env["result"]["response"]), (0, "success", "the answer"))
        agent, _, _, agy_bytes, agent_bytes = self.cmds[0]
        self.assertEqual((agent, agy_bytes, agent_bytes), ("research", b"synthetic agy\n", GOOD.encode()))

    def test_tripwire_discards_the_answer_for_any_foreign_tool(self):
        cases = {
            "search_web": [read_step(), read_step("search_web")],
            "invoke_subagent nested": [{"state": "ACTIVE", "step_type": "tool", "tool_name": "read_file",
                                        "children": [[{"deep": {"tool_name": "invoke_subagent"}}]]}],
            "unknown": [read_step("zz_new_tool")],
            "tool_info only": [{"step_type": "tool", "tool_name": "read_file", "tool_info": {"name": "run_command"}}],
            "tool step without name": [{"step_type": "tool", "state": "DONE"}],
            "non-string name": [{"step_type": "tool", "tool_name": ["read_file"]}],
            "name with case change": [read_step("Read_File")],
        }
        for label, steps in cases.items():
            with self.subTest(label):
                self.fake_sandbox(stream(*steps, response="SECRET-ANSWER"))
                rc, env = self.run_main()
                self.assertEqual((rc, env["event"]["outcome"], env["event"]["failure_class"]), (1, "failure", "containment_error"))
                self.assertNotIn("SECRET-ANSWER", json.dumps(env))
                self.assertEqual(self.records()[-1]["tripwire"], "violation")

    def test_tripwire_beats_auth_or_quota_text_in_the_stream(self):
        self.fake_sandbox(stream(read_step("search_web"), response="401 please sign in"))
        self.assertEqual(self.run_main()[1]["event"]["failure_class"], "containment_error")

    def test_run_record_contents_and_permissions(self):
        self.fake_sandbox(stream(read_step(), read_step()))
        _, env = self.run_main()
        (rec,) = self.records()
        self.assertEqual(set(rec), {"schema_version", "execution_id", "mode", "started_at", "agy", "agent",
                                    "workspace_authorization", "snapshot_revision", "config_excluded", "exec_deny", "tool_counts", "tripwire",
                                    "skipped_lines", "outcome", "failure_class"})
        self.assertEqual(rec["execution_id"], env["event"]["execution_id"])
        self.assertEqual((rec["mode"], rec["tool_counts"], rec["tripwire"], rec["outcome"]),
                         ("research", {"read_file": 2}, "clean", "success"))
        self.assertEqual(rec["workspace_authorization"], {"result": "authorized", "key": str(self.ws)})
        self.assertEqual(rec["agent"]["name"], "research")
        self.assertEqual(rec["agy"]["sha256"], self.mod["AGY_PIN"]["sha256"])
        path = self.log.parent / "runs" / f"{rec['execution_id']}.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertNotIn("UNIQUE-PROMPT-SENTINEL", path.read_text())
        self.assertNotIn("hello", path.read_text())  # no file contents
        self.assertNotIn("synthetic", path.read_text().replace(rec["agy"]["sha256"], ""))  # no token text

    def test_denials_also_get_a_run_record(self):
        self.write_allow([])
        _, env = self.run_main()
        self.assertEqual(env["event"]["failure_class"], "invalid_workspace")
        (rec,) = self.records()
        self.assertEqual((rec["failure_class"], rec["workspace_authorization"]["result"]), ("invalid_workspace", "denied"))

    def test_run_record_failure_never_breaks_the_call(self):
        self.fake_sandbox(stream(read_step()))
        runs = self.log.parent / "runs"
        runs.parent.mkdir(parents=True, mode=0o700)
        victim = self.tmp / "victim"
        victim.mkdir()
        runs.symlink_to(victim)  # symlinked runs dir must be refused
        rc, env = self.run_main()
        self.assertEqual((rc, env["event"]["outcome"]), (0, "success"))
        self.assertIn("run record not persisted", self.err)
        self.assertEqual(list(victim.iterdir()), [])

    def test_write_mode_stays_disabled_without_launch(self):
        self.fake_sandbox(stream(read_step()))
        _, env = self.run_main(mode="write")
        self.assertEqual(env["event"]["failure_class"], "write_disabled")
        self.assertEqual(self.cmds, [])

    def test_pin_failures_stop_before_launch_as_containment_error(self):
        self.fake_sandbox(stream(read_step()))
        self.agy.write_bytes(b"updated agy\n")  # an AGY update shows up as a pin mismatch
        self.agy.chmod(0o700)
        _, env = self.run_main()
        self.assertEqual((env["event"]["outcome"], env["event"]["failure_class"]), ("failure", "containment_error"))
        self.assertEqual(self.cmds, [])
        self.assertEqual(self.records()[-1]["agy"]["sha256"], hashlib.sha256(b"updated agy\n").hexdigest())
        self.repin()
        self.agent.write_text(GOOD.replace("  - read_file\n", ""))  # pin updated to match but no `tools`
        self.repin()
        _, env = self.run_main()
        self.assertEqual(env["event"]["failure_class"], "containment_error")
        self.assertEqual(self.cmds, [])

    def test_allowlist_decisions(self):
        self.fake_sandbox(stream(read_step()))
        other = self.tmp / "ws-other"      # shares a string prefix with the authorized entry
        other.mkdir()
        (other / "c.txt").write_text("x")
        self.commit(other)
        nested = self.ws / "nested"        # its own repository below an authorized entry: no parent matching
        nested.mkdir()
        (nested / "b.txt").write_text("x")
        self.commit(nested)
        link = self.tmp / "ws-link"
        link.symlink_to(self.ws)
        for label, ws, expect in (("prefix-only", other, "invalid_workspace"), ("child dir", nested, "invalid_workspace"),
                                  ("symlinked workspace", link, "invalid_workspace"), ("exact", self.ws, None)):
            with self.subTest(label):
                _, env = self.run_main(ws)
                self.assertEqual(env["event"]["failure_class"], expect)
        self.write_allow([{"path": str(self.ws), "modes": ["implement"]}])  # mode not listed
        self.assertEqual(self.run_main()[1]["event"]["failure_class"], "invalid_workspace")
        self.write_allow(None, raw="{broken")
        self.assertEqual(self.run_main()[1]["event"]["failure_class"], "containment_error")
        self.allow.unlink()
        self.assertEqual(self.run_main()[1]["event"]["failure_class"], "invalid_workspace")

    def test_git_toplevel_is_the_allowlist_key(self):
        self.fake_sandbox(stream(read_step()))
        repo = self.tmp / "repo"
        (repo / "sub").mkdir(parents=True)
        (repo / "sub/f.txt").write_text("x\n")
        self.commit(repo)
        self.write_allow([{"path": str(repo), "modes": ["research"]}])
        self.assertIsNone(self.run_main(repo / "sub")[1]["event"]["failure_class"])  # subdir of an authorized top-level
        self.assertEqual(self.records()[-1]["workspace_authorization"]["key"], str(repo))
        self.write_allow([{"path": str(repo / "sub"), "modes": ["research"]}])  # the subdir alone is not the key
        self.assertEqual(self.run_main(repo / "sub")[1]["event"]["failure_class"], "invalid_workspace")

    def test_events_jsonl_lines_remain_harness2_v1(self):
        self.fake_sandbox(stream(read_step()))
        self.run_main()
        self.fake_sandbox(stream(read_step("search_web")))
        self.run_main()
        self.write_allow([])
        self.run_main()
        lines = [json.loads(x) for x in self.log.read_text().splitlines()]
        self.assertEqual([e["failure_class"] for e in lines], [None, "containment_error", "invalid_workspace"])
        schema_path = HARNESS2 / "tests/fixtures/agy-delegation-event-v1.schema.json"
        if schema_path.is_file():
            try:
                import jsonschema
            except ImportError:
                jsonschema = None
            if jsonschema:
                for e in lines:
                    jsonschema.validate(e, json.loads(schema_path.read_text()))
        if (HARNESS2 / "harness2/telemetry/collectors.py").is_file():
            sys.path.insert(0, str(HARNESS2))
            try:
                from harness2.telemetry.collectors import parse_delegation_events_file
            finally:
                sys.path.remove(str(HARNESS2))
            records, malformed, unsupported = parse_delegation_events_file(self.log)
            self.assertEqual((len(records), malformed, unsupported), (3, 0, 0))
        else:
            self.skipTest("harness2-cli not available")


class NoOverrides(Base):
    def test_env_cannot_move_pins_agent_or_allowlist(self):
        src = RUNNER.read_text()
        names = set(re.findall(r'os\.environ(?:\.get\(|\[)\s*"([A-Z_0-9a-z]+)"', src))
        self.assertEqual(names, {"AGY_DELEGATE_EVENT_LOG", "AGY_DELEGATE_ACTIVE", "CODEX_DELEGATE_ACTIVE",
                                 "AGY_DELEGATE_DEPTH"})
        self.assertNotIn("getenv", src)
        self.assertNotIn("sys.argv[", src.replace("sys.argv[1:]", ""))

    def test_override_attempts_leave_admission_unchanged(self):
        hostile = self.tmp / "evil-agy"
        hostile.write_bytes(b"evil\n")
        hostile.chmod(0o700)
        with mock.patch.dict(os.environ, {"AGY": str(hostile), "AGY_PATH": str(hostile), "AGY_DELEGATE_AGY": str(hostile),
                                          "AGY_DELEGATE_WORKSPACES": str(self.tmp / "none"),
                                          "AGY_DELEGATE_AGENT_DIR": str(self.tmp), "HOME": str(self.tmp)}):
            fd = self.mod["admit_agy"]()
            self.assertEqual(os.pread(fd, 100, 0), b"synthetic agy\n")
            os.close(fd)
            self.assertEqual(self.mod["load_allowlist"](), {str(self.ws): {"research"}})
            os.close(self.mod["admit_agent"]("research"))

    def test_unrecognized_cli_flags_cannot_select_agent_or_agy(self):
        done = subprocess.run([str(RUNNER), "--live", "--agent", "x", "--agy", "/bin/true"], text=True,
                              capture_output=True, env={**os.environ, "AGY_DELEGATE_EVENT_LOG": str(self.log)})
        self.assertEqual(json.loads(done.stdout)["event"]["failure_class"], "invalid_request")


class SelfCheck(Base):
    def run_check(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.mod["main"](["--self-check"])
        return rc, json.loads(out.getvalue())

    def test_passes_and_fails_closed_and_launches_nothing(self):
        rc, report = self.run_check()
        self.assertEqual((rc, report["ok"], report["agents"]["research"]["ok"]), (0, True, True))
        self.assertFalse(self.log.exists())  # not a delegation: no event, no run record
        self.agy.write_bytes(b"newer agy\n")
        self.agy.chmod(0o700)
        rc, report = self.run_check()
        self.assertEqual((rc, report["ok"], report["agy"]["ok"]), (1, False, False))
        self.assertEqual(report["agy"]["sha256"], hashlib.sha256(b"newer agy\n").hexdigest())


class Tripwire(Base):
    def test_walk_is_structural_not_textual(self):
        scan = self.mod["scan_tools"]
        allowed = frozenset({"read_file"})
        # a model answer that merely mentions tool names is data, not a tool call
        talk = [{"event": "result", "result": {"response": 'I could call "tool_name": "search_web"'}}]
        self.assertEqual(scan(talk, allowed), ({}, False))
        self.assertEqual(scan([{"a": [{"b": {"tool_name": "read_file"}}]}], allowed), ({"read_file": 1}, False))
        self.assertTrue(scan([{"a": [{"b": {"tool_name": "write_file"}}]}], allowed)[1])
        counts, bad = scan([{"tool_name": "x" * 500}], allowed)
        self.assertTrue(bad)
        self.assertEqual(counts, {"<invalid>": 1})

    def test_each_tool_step_is_counted_once_even_though_it_names_itself_twice(self):
        step = {"step_type": "tool", "tool_name": "read_file", "tool_info": {"name": "read_file"}}
        self.assertEqual(self.mod["scan_tools"]([step, {"step_update": step}], frozenset({"read_file"})), ({"read_file": 2}, False))
        mismatch = {"step_type": "tool", "tool_name": "read_file", "tool_info": {"name": "command"}}
        self.assertEqual(self.mod["scan_tools"]([mismatch], frozenset({"read_file"})), ({"read_file": 1, "command": 1}, True))

    def test_tripwire_and_counts_are_recorded_on_every_error_path_and_a_violation_outranks_the_class(self):
        """F3. Precedence: tripwire violation (containment_error) > interrupted/timeout/output_limit > worker_error."""
        import threading, signal
        run_bounded, RUN = self.mod["run_bounded"], self.mod["RUN"]
        step = lambda name: json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": name,
                                                                                "tool_info": {"name": name}}})
        tails = {"nonzero_exit": ("sys.exit(3)", "worker_error", {}),
                 "timeout": ("time.sleep(30)", "timeout", {}),
                 "output_limit": ("sys.stdout.write('x' * 100000)", "output_limit", {"capture_limit": 4096}),
                 "interrupt": ("time.sleep(30)", "interrupted", {})}
        for path, (tail, clean_class, extra) in tails.items():
            for tool, expect_class, expect_trip in (("run_command", "containment_error", "violation"), ("read_file", clean_class, "partial")):
                code = ("import os, sys, time\nos.write(int(sys.argv[1]), b'x')\n"
                        f"print({step(tool)!r}, flush=True)\nsys.stdout.write('{{\"truncated\": ')\nsys.stdout.flush()\n{tail}\n")
                RUN.clear()
                RUN["mode"] = "research"
                timer = threading.Timer(0.8, os.kill, (os.getpid(), signal.SIGTERM)) if path == "interrupt" else None
                if timer:
                    timer.start()
                try:
                    _, err, _, _ = run_bounded(["/usr/bin/python3", "-c", code, "{info_fd}"], b"{}", 1 if path == "timeout" else 10,
                                               100, live=True, workspace=Path("/tmp"), **extra)
                finally:
                    if timer:
                        timer.cancel()
                self.assertEqual((err, RUN.get("tripwire"), RUN.get("tool_counts")), (expect_class, expect_trip, {tool: 1}), (path, tool))

    def test_unparsable_lines_record_partial_with_a_count_and_a_violation_still_wins(self):
        """N2: a truncated tail or a duplicate-key line must not read as clean."""
        record, RUN = self.mod["record_tripwire"], self.mod["RUN"]
        ok = lambda n: json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": n, "tool_info": {"name": n}}})
        allowed = frozenset({"read_file"})
        dup = b'{"event": "x", "event": "y", "tool_name": "run_command"}'
        for raw, trip, skipped, violated in ((ok("read_file").encode(), "clean", 0, False),
                                             (ok("read_file").encode() + b'\n{"truncated": ', "partial", 1, False),
                                             (ok("read_file").encode() + b"\n" + dup, "partial", 1, False),
                                             (ok("run_command").encode() + b"\n" + dup + b"\n{bad", "violation", 2, True)):
            RUN.clear()
            self.assertEqual(record(raw, allowed), violated, raw)
            self.assertEqual((RUN["tripwire"], RUN["skipped_lines"]), (trip, skipped), raw)

    def test_blank_lines_are_not_skipped_lines(self):
        """C3-F1: blank/whitespace-only separators stay clean; garbage still partial; a violation still wins."""
        record, RUN = self.mod["record_tripwire"], self.mod["RUN"]
        ok = lambda n: json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": n, "tool_info": {"name": n}}}).encode()
        allowed = frozenset({"read_file"})
        for raw, trip, skipped, violated in ((b"\n" + ok("read_file") + b"\n\n  \t\n" + ok("read_file") + b"\n\n", "clean", 0, False),
                                             (ok("read_file") + b"\n \n{bad\n\n", "partial", 1, False),
                                             (b"\n" + ok("run_command") + b"\n   \n\n{bad", "violation", 1, True)):
            RUN.clear()
            self.assertEqual(record(raw, allowed), violated, raw)
            self.assertEqual((RUN["tripwire"], RUN["skipped_lines"]), (trip, skipped), raw)


if __name__ == "__main__":
    unittest.main()
