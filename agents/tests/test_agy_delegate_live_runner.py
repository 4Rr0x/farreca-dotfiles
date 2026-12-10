from __future__ import annotations

import json
import os
import runpy
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_delegate_test_guard as guard  # noqa: E402


AGENTS = Path(__file__).resolve().parents[1]
RUNNER = AGENTS / "agy/delegate/agy-delegate"
RUNNER_MODULE = runpy.run_path(str(RUNNER))
RUNNER_GLOBALS = RUNNER_MODULE["live_profile_ready"].__globals__


_REAL_LOG_BEFORE = guard.state()


def tearDownModule():
    guard.assert_untouched(_REAL_LOG_BEFORE)


class LiveRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="m3a2-live-runner-")
        self.root = Path(self.temp.name)
        env = mock.patch.dict(os.environ, {"AGY_DELEGATE_EVENT_LOG": str(self.root / "events.jsonl")})
        env.start()
        self.addCleanup(env.stop)
        self.tokens = {}
        for profile, account_class in (("agy00", "hydrogen-only"), ("agy01", "full-gemini-4")):
            home = self.root / ("home" if profile == "agy00" else f"{profile}-profile/home")
            token_dir = home / ".gemini/antigravity-cli"
            token_dir.mkdir(parents=True)
            token = token_dir / "antigravity-oauth-token"
            token.write_text(json.dumps({"auth_method": "consumer", "id_token_email": "test@example.invalid",
                                         "token": {"access_token": "synthetic", "refresh_token": "synthetic"}}))
            token.chmod(0o600)
            self.tokens[profile] = token
            if profile != "agy00":
                config = home / ".gemini/config/account_profile.json"
                config.parent.mkdir(parents=True)
                config.write_text(json.dumps({"account_id": profile, "account_class": account_class,
                                              "allowed_models": ["gemini-4-hydrogen-low", "gemini-4-carbon-high"]}))
        RUNNER_GLOBALS["PROFILE_TOKENS"] = self.tokens

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_profiles_require_the_selected_consumer_oauth_and_pinned_model(self) -> None:
        for profile, role, model in (("agy00", "researcher", "gemini-4-hydrogen-low"),
                                     ("agy01", "architect", "gemini-4-carbon-high")):
            with self.subTest(profile=profile):
                path, error = RUNNER_GLOBALS["live_profile_ready"](profile, role, model)
                self.assertEqual(path, self.tokens[profile])
                self.assertIsNone(error)
        self.assertEqual(RUNNER_GLOBALS["live_profile_ready"]("agy01", "architect", "gemini-4-neon-high")[1],
                         "model_not_authorized")

    def test_profile_rejects_publicly_readable_token_and_symlink(self) -> None:
        token = self.tokens["agy01"]
        token.chmod(0o644)
        self.assertEqual(RUNNER_GLOBALS["live_profile_ready"]("agy01", "architect", "gemini-4-carbon-high")[1],
                         "authentication")
        token.chmod(0o600)
        link = token.with_name("linked-token")
        link.symlink_to(token)
        RUNNER_GLOBALS["PROFILE_TOKENS"]["agy01"] = link
        self.assertEqual(RUNNER_GLOBALS["live_profile_ready"]("agy01", "architect", "gemini-4-carbon-high")[1],
                         "authentication")

    def test_live_workspace_rejects_broad_roots_and_project_agent_config(self) -> None:
        workspace = self.root / "task"
        workspace.mkdir()
        self.assertTrue(RUNNER_MODULE["valid_workspace"](str(workspace), live=True))
        (workspace / ".gemini").mkdir()
        self.assertFalse(RUNNER_MODULE["valid_workspace"](str(workspace), live=True))
        for broad in ("/", "/home", "/mnt", "/tmp"):
            self.assertFalse(RUNNER_MODULE["valid_workspace"](broad, live=True))

    def test_command_is_profile_scoped_read_only_and_paid_credits_disabled(self) -> None:
        workspace = self.root / "workspace"
        workspace.mkdir()
        command = RUNNER_GLOBALS["live_command"](self.tokens["agy01"], workspace, "gemini-4-carbon-high", "research", 7, 8)
        self.assertEqual(command[:4], ["/usr/bin/python3", "-I", str(RUNNER.with_name("live-network.py")), "{info_fd}"])
        self.assertIn("--unshare-user", command)
        self.assertIn("--disable-userns", command)
        self.assertIn("--assert-userns-disabled", command)
        self.assertIn("--share-net", command)
        self.assertIn("--clearenv", command)
        self.assertIn("--ro-bind", command)
        settings = json.loads(command[command.index("--settings") + 1])
        self.assertIs(settings["useG1Credits"], False)
        self.assertIn("command(*)", settings["permissions"]["deny"])
        self.assertIn("write_file(*)", settings["permissions"]["deny"])
        self.assertIn("mcp(*)", settings["permissions"]["deny"])
        self.assertIn("read_url(*)", settings["permissions"]["deny"])
        self.assertNotIn("--dangerously-skip-permissions", command)
        # D6: `--mode plan` is a no-op in AGY and is gone; the pinned agent and verified fds are bound instead
        agy_argv = command[command.index("/agy", command.index("--chdir")):]
        self.assertNotIn("--mode", agy_argv)
        self.assertNotIn("plan", agy_argv)
        self.assertEqual(agy_argv[agy_argv.index("--agent") + 1], "research")
        self.assertIn(["--ro-bind-fd", "7", "/agy"], [command[i:i + 3] for i in range(len(command))])
        self.assertIn(["--ro-bind-data", "8", "/tmp/home/.gemini/config/agents/research/agent.md"],
                      [command[i:i + 3] for i in range(len(command))])
        self.assertNotIn(str(RUNNER_GLOBALS["AGY"]), command)  # never bound by path
        self.assertNotIn("synthetic", " ".join(command))

    def test_public_live_gate_keeps_agy02_and_unknown_callers_denied(self) -> None:
        workspace = self.root / "workspace"
        workspace.mkdir()
        prompt = self.root / "prompt.txt"
        prompt.write_text("bounded synthetic task")
        runner = str(RUNNER)

        def invoke(caller: str, worker: str, role: str, model: str) -> dict:
            completed = subprocess.run(
                [runner, "--live", "--caller", caller, "--worker", worker, "--role", role,
                 "--model", model, "--workspace", str(workspace), "--prompt-file", str(prompt)],
                text=True, capture_output=True, timeout=10,
                env={**os.environ, "AGY_DELEGATE_EVENT_LOG": str(self.root / "events.jsonl")})
            return json.loads(completed.stdout)["event"]

        event = invoke("codex", "agy02", "researcher", "gemini-4-hydrogen-low")
        self.assertEqual(event["failure_class"], "worker_not_authorized")
        self.assertEqual(event["outcome"], "denied")
        event = invoke("unknown", "agy00", "researcher", "gemini-4-hydrogen-low")
        self.assertEqual(event["failure_class"], "caller_not_authorized")
        self.assertEqual(event["outcome"], "denied")

    def test_result_parser_preserves_runtime_tokens_and_nulls_missing_metrics(self) -> None:
        parse = RUNNER_MODULE["parse_live_output"]
        response = b'{"event":"result","result":{"status":"SUCCESS","response":"ok","usage":{"input_tokens":4,"output_tokens":2,"total_tokens":6}}}\n'
        parsed, tokens, error = parse(response, 100)
        self.assertEqual((parsed, error), ("ok", None))
        self.assertEqual(tokens, {"input": 4, "output": 2, "total": 6, "source": "worker_runtime"})
        missing, tokens, error = parse(b'{"event":"result","result":{"status":"SUCCESS","response":"ok"}}\n', 100)
        self.assertEqual((missing, error), ("ok", None))
        self.assertEqual(tokens, {"input": None, "output": None, "total": None, "source": None})
        self.assertEqual(parse(response, 1)[2], "output_limit")
        bad_usage = b'{"event":"result","result":{"status":"SUCCESS","response":"ok","usage":{"input_tokens":-1}}}\n'
        self.assertEqual(parse(bad_usage, 100)[2], "invalid_response")


if __name__ == "__main__":
    unittest.main()
