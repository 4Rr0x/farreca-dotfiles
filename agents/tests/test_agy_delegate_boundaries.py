#!/usr/bin/env python3
"""Data boundaries of a live research call: what may reach AGY (workspace, prompt file) and what may come back (answer).

AGY is a scripted stand-in process behind the real run_bounded/parser path; no AGY, sandbox or network is used.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import runpy
import shutil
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
GIT_ENV = {"PATH": "/usr/bin", "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
ACCESS = "synthetic-access-token-" + "a" * 32
REFRESH = "synthetic-refresh-token-" + "r" * 32
ROTATED = "synthetic-rotated-token-" + "n" * 32
EMAIL = "owner-account@example.invalid"

# argv: info fd, scenario file, file that receives the prompt, token path
STAND_IN = r"""
import json, os, sys
os.write(int(sys.argv[1]), b"{}")
scenario = json.load(open(sys.argv[2]))
open(sys.argv[3], "w").write(sys.stdin.read())
if scenario["rotate"]:
    open(sys.argv[4], "w").write(json.dumps({"token": {"access_token": scenario["rotate"]}}))
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": scenario["response"]}}))
"""

_REAL_LOG_BEFORE = guard.state()
_REAL_RUNS_BEFORE = guard.runs_state()


def tearDownModule():
    guard.assert_untouched(_REAL_LOG_BEFORE)
    if guard.runs_state() != _REAL_RUNS_BEFORE:
        raise AssertionError("test suite wrote a run record to the real runs directory")


def git(cwd, *argv):
    subprocess.run(["/usr/bin/git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "-c", "protocol.file.allow=always", *argv], cwd=cwd, env=GIT_ENV, check=True, capture_output=True)


def snapshot_dirs() -> set[str]:
    return {p.name for p in Path("/tmp").glob("agy-snapshot-*")}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agy-boundary-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {"AGY_DELEGATE_EVENT_LOG": str(self.tmp / "state/events.jsonl")})
        p.start()
        self.addCleanup(p.stop)
        for var in ("AGY_DELEGATE_ACTIVE", "CODEX_DELEGATE_ACTIVE", "AGY_DELEGATE_DEPTH",
                    "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"):
            os.environ.pop(var, None)  # restored by the patch.dict above
        self.token = self.tmp / "token"
        self.write_token({"access_token": ACCESS, "refresh_token": REFRESH})
        agy = self.tmp / "fake-agy"
        agy.write_bytes(b"synthetic agy\n")
        agy.chmod(0o700)
        self.mod = runpy.run_path(str(RUNNER))["main"].__globals__
        self.allow = self.tmp / "cfg/workspaces.json"
        self.allow.parent.mkdir(mode=0o700)
        self.seen = self.tmp / "seen"
        self.scenario = self.tmp / "scenario.json"
        self.answer("the answer")

        def live_command(token, workspace, model, agent, agy_fd, agent_fd):
            return ["/usr/bin/python3", "-c", STAND_IN, "{info_fd}", str(self.scenario), str(self.seen), str(token)]
        self.mod.update(WORKSPACES_FILE=self.allow, BWRAP="/usr/bin/true", AGY=str(agy), live_command=live_command,
                        AGY_PIN={"sha256": hashlib.sha256(agy.read_bytes()).hexdigest(), "version": "test"},
                        live_profile_ready=lambda w, r, m: (self.token, None))
        self.snaps_before = snapshot_dirs()

    def write_token(self, values):
        self.token.write_text(json.dumps({"auth_method": "consumer", "id_token_email": EMAIL, "token": values}))
        self.token.chmod(0o600)

    def answer(self, response, rotate=None):
        self.scenario.write_text(json.dumps({"response": response, "rotate": rotate}))

    def run_main(self, workspace, prompt=None):
        """Every call authorizes `workspace` itself, so a refusal is never just a missing allowlist entry."""
        self.allow.unlink(missing_ok=True)
        self.allow.write_text(json.dumps({"version": 1, "workspaces": [
            {"path": os.path.realpath(workspace), "modes": ["research"]}]}))
        self.allow.chmod(0o600)
        self.seen.unlink(missing_ok=True)
        if prompt is None:
            prompt = self.tmp / "prompt.txt"
            prompt.write_text("PROMPT-SENTINEL explore the code")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.mod["main"](["--live", "--caller", "claude-code", "--worker", "agy01", "--role", "researcher",
                                   "--model", "gemini-4-hydrogen-low", "--workspace", str(workspace),
                                   "--prompt-file", str(prompt)])
        self.output = out.getvalue() + err.getvalue()
        return rc, json.loads(out.getvalue())

    def prompt_sent(self):
        return json.loads(self.seen.read_text())["message"]["content"]

    def plain(self, name="plain"):
        d = self.tmp / name
        d.mkdir(parents=True)
        (d / "a.txt").write_text("a\n")
        return d

    def clean_repo(self, name="clean"):
        d = self.repo(name)
        (d / "uncommitted.txt").unlink()
        return d

    def repo(self, name="repo", commit=True):
        d = self.tmp / name
        d.mkdir(parents=True)
        git(d, "init", "-q")
        (d / "committed.txt").write_text("committed\n")
        git(d, "add", "-A")
        if commit:
            git(d, "commit", "-q", "-m", "init")
        (d / "uncommitted.txt").write_text("not committed\n")
        return d


class Workspace(Base):
    def assert_refused(self, workspace):
        rc, env = self.run_main(workspace)
        self.assertEqual((rc, env["event"]["failure_class"]), (2, "invalid_workspace"), env)
        self.assertFalse(self.seen.exists(), "the worker was launched")
        self.assertEqual(snapshot_dirs(), self.snaps_before)

    def assert_sent(self, workspace, files):
        rc, env = self.run_main(workspace)
        self.assertEqual(rc, 0, env)
        self.assertEqual(env["result"]["workspace"]["files"], files)
        self.assertTrue(env["result"]["workspace"]["uncommitted_changes_excluded"])
        self.assertNotIn("uncommitted.txt", self.prompt_sent())

    def test_repository_without_commits_is_refused(self):
        self.assert_refused(self.repo("staged", commit=False))
        empty = self.tmp / "empty"
        empty.mkdir()
        git(empty, "init", "-q")
        (empty / "secret.env").write_text("x\n")
        self.assert_refused(empty)

    def test_partial_clone_is_refused(self):
        source = self.repo("source")
        git(source, "config", "uploadpack.allowFilter", "true")
        git(self.tmp, "clone", "-q", "--filter=blob:none", f"file://{source}", "partial")
        (self.tmp / "partial/uncommitted.txt").write_text("not committed\n")
        self.assert_refused(self.tmp / "partial")

    def test_repository_using_alternates_is_refused(self):
        self.repo("source")
        git(self.tmp, "clone", "-q", "--shared", "source", "shared")
        (self.tmp / "shared/uncommitted.txt").write_text("not committed\n")
        self.assert_refused(self.tmp / "shared")

    def test_other_unsupported_layouts_are_refused(self):
        source = self.repo("source")
        git(self.tmp, "clone", "-q", "--separate-git-dir", str(self.tmp / "elsewhere"), "source", "separate")
        parent = self.repo("parent")
        git(parent, "submodule", "add", "-q", str(source), "sub")
        git(self.tmp, "clone", "-q", "--bare", "source", "bare.git")
        for name, workspace in (("separate git dir", self.tmp / "separate"), ("submodule", parent / "sub"),
                                ("bare", self.tmp / "bare.git"), ("inside .git", source / ".git"),
                                ("inside bare", self.tmp / "bare.git/refs")):
            with self.subTest(name):
                self.assert_refused(workspace)

    def test_git_failure_on_a_repository_is_refused(self):
        repo = self.repo()
        self.mod["GIT_FLAGS"] = ["/usr/bin/false"]
        self.assert_refused(repo)

    def test_directory_outside_a_git_work_tree_is_refused(self):
        outer = self.plain("outer")
        self.repo("outer/nested")  # a repository below does not make the directory one
        external = self.plain("external")  # work tree whose repository lives elsewhere: no trace in the directory
        git(self.tmp, "init", "-q", "--bare", "elsewhere.git")
        git(external, f"--git-dir={self.tmp / 'elsewhere.git'}", f"--work-tree={external}", "add", "-A")
        for name, workspace in (("plain", self.plain()), ("holds a repository", outer), ("external work tree", external)):
            with self.subTest(name):
                self.assert_refused(workspace)
                record = max((self.tmp / "state/runs").iterdir(), key=lambda p: p.stat().st_mtime_ns)
                self.assertEqual(json.loads(record.read_text())["workspace_authorization"]["result"], "not_evaluated")

    def test_failed_first_path_check_cannot_fall_through_to_the_live_directory(self):
        real = self.mod["valid_workspace"]
        self.mod["valid_workspace"] = lambda v, **kw: False if kw.get("content") is False else real(v, **kw)
        self.assert_refused(self.plain())

    def test_committed_bare_repository_fixture_is_still_exported(self):
        repo = self.repo()
        for rel in ("fixture/HEAD", "fixture/objects/keep", "fixture/refs/keep"):
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text("x\n")
        git(repo, "add", "fixture")
        git(repo, "commit", "-q", "-m", "fixture")
        self.assert_sent(repo, files=4)

    def test_supported_states_still_work(self):
        repo = self.repo()
        git(repo, "worktree", "add", "-q", "-b", "w", str(self.tmp / "linked"))
        (self.tmp / "linked/uncommitted.txt").write_text("not committed\n")
        self.assert_sent(repo, files=1)
        self.assert_sent(self.tmp / "linked", files=1)


class PromptFile(Base):
    def setUp(self):
        super().setUp()
        self.outside = Path(tempfile.mkdtemp(prefix="agy-boundary-", dir="/dev/shm")).resolve()
        self.addCleanup(shutil.rmtree, self.outside, True)
        (self.outside / "private.key").write_text("PRIVATE-SENTINEL\n")
        self.ws = self.clean_repo("ws")

    def assert_refused(self, prompt):
        rc, env = self.run_main(self.ws, prompt)
        self.assertEqual((rc, env["event"]["failure_class"]), (2, "invalid_request"), env)
        self.assertFalse(self.seen.exists(), "the file was sent to the worker")

    def test_files_outside_tmp_are_refused(self):
        private = self.outside / "private.key"
        link = self.tmp / "link.txt"
        link.symlink_to(private)
        linked_dir = self.tmp / "linked-dir"
        linked_dir.symlink_to(self.outside)
        for name, prompt in (("direct", private), ("final symlink", link), ("symlinked parent", linked_dir / "private.key"),
                             ("dot-dot", f"/tmp/..{private}"), ("proc", "/proc/self/cmdline")):
            with self.subTest(name):
                self.assert_refused(prompt)

    def test_hardlinked_file_is_refused(self):
        first = self.tmp / "original"
        first.write_text("PRIVATE-SENTINEL\n")
        os.link(first, self.tmp / "hardlink.txt")
        self.assert_refused(self.tmp / "hardlink.txt")

    def test_file_inside_a_repository_is_refused(self):
        repo = self.repo()
        self.assert_refused(repo / "uncommitted.txt")

    def test_scratch_files_under_tmp_are_still_accepted(self):
        nested = self.tmp / "claude/session/scratchpad"
        nested.mkdir(parents=True)
        (nested / "prompt.txt").write_text("NESTED-SENTINEL question")
        (self.tmp / "via").symlink_to(nested)
        for prompt in (nested / "prompt.txt", self.tmp / "via/prompt.txt"):
            rc, env = self.run_main(self.ws, prompt)
            self.assertEqual(rc, 0, env)
            self.assertTrue(self.prompt_sent().startswith("NESTED-SENTINEL"))


class Answer(Base):
    def assert_withheld(self, secret):
        rc, env = self.run_main(self.clean_repo(f"ws{len(list(self.tmp.iterdir()))}"))
        self.assertEqual((rc, env["event"]["failure_class"]), (1, "invalid_response"), env)
        self.assertEqual(env["result"]["reject"], "secret_in_output")
        self.assertNotIn("response", env["result"])
        self.assertNotIn(secret, self.output)
        for path in (self.tmp / "state").rglob("*"):
            if path.is_file():
                self.assertNotIn(secret, path.read_text())

    def test_answer_containing_a_token_is_withheld(self):
        for secret in (ACCESS, REFRESH):
            with self.subTest(secret[:20]):
                self.answer(f"the file says {secret} here")
                self.assert_withheld(secret)

    def test_credential_outside_the_token_object_is_withheld(self):
        secret = "synthetic-top-level-credential-" + "c" * 32
        self.token.write_text(json.dumps({"id_token": secret, "id_token_email": EMAIL,
                                          "token": {"access_token": ACCESS, "refresh_token": REFRESH}}))
        self.answer(secret)
        self.assert_withheld(secret)

    def test_token_rotated_during_the_run_is_withheld_before_and_after(self):
        for leaked in (ACCESS, ROTATED):
            with self.subTest(leaked[:20]):
                self.write_token({"access_token": ACCESS, "refresh_token": REFRESH})
                self.answer(leaked, rotate=ROTATED)
                self.assert_withheld(leaked)

    def test_ordinary_answer_with_the_account_email_is_returned(self):
        self.answer(f"maintainer: {EMAIL}; token handling is in auth.py")
        rc, env = self.run_main(self.clean_repo())
        self.assertEqual(rc, 0, env)
        self.assertIn(EMAIL, env["result"]["response"])

    def test_no_comparable_token_value_launches_nothing(self):
        self.write_token({"access_token": "short"})
        rc, env = self.run_main(self.clean_repo())
        self.assertEqual((rc, env["event"]["failure_class"]), (2, "containment_error"), env)
        self.assertFalse(self.seen.exists())


if __name__ == "__main__":
    unittest.main()
