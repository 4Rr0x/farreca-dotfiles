import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_delegate_test_guard as guard  # noqa: E402

AGENTS = Path(__file__).resolve().parents[1]
DELEGATE = AGENTS / "agy/delegate"
FIXTURES = AGENTS / "tests/fixtures/agy-delegate"


_REAL_LOG_BEFORE = guard.state()


def tearDownModule():
    guard.assert_untouched(_REAL_LOG_BEFORE)


class OfflineDelegateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="m3-delegate-test-")
        # --live invocations persist events: keep them out of the real telemetry log
        env = mock.patch.dict(os.environ, {"AGY_DELEGATE_EVENT_LOG": str(Path(self.temp.name) / "events/events.jsonl")})
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(self.temp.name) / "candidate"
        # Rebuild the installed kit layout (ROOT/tools/agy-delegate, ROOT/fixtures) from tracked sources.
        shutil.copytree(DELEGATE, self.root / "tools/agy-delegate", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(FIXTURES, self.root / "fixtures")
        self.runner = self.root / "tools/agy-delegate/agy-delegate"
        self.workspace = self.root / "fixtures/workspace"
        self.prompt = Path(self.temp.name) / "prompt.txt"
        self.prompt.write_text("independent bounded task", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, *, caller="codex", worker="agy00", role="researcher",
               model="gemini-4-hydrogen-low", workspace=None, prompt=None,
               timeout=10, extra=(), env=None, pass_fds=()):
        args = [str(self.runner), "--offline-fixture", "--caller", caller,
                "--worker", worker, "--role", role, "--model", model,
                "--workspace", str(workspace or self.workspace),
                "--prompt-file", str(prompt or self.prompt), "--timeout", str(timeout), *extra]
        return subprocess.run(args, text=True, capture_output=True, env=env, timeout=20, pass_fds=pass_fds)

    def result(self, completed):
        data = json.loads(completed.stdout)
        self.assertEqual(set(data), {"event", "result"})
        return data["event"], data["result"]

    def test_codex_and_claude_fixture_success_and_boundary(self):
        for caller in ("codex", "claude-code"):
            self.prompt.write_text("fixture:boundary", encoding="utf-8")
            inherited_fd = os.open(self.prompt, os.O_RDONLY)
            os.set_inheritable(inherited_fd, True)
            hostile = dict(os.environ, GEMINI_API_KEY="m3-secret-sentinel",
                           DBUS_SESSION_BUS_ADDRESS="unix:path=/tmp/m3-socket-sentinel")
            completed = self.invoke(caller=caller, env=hostile, pass_fds=(inherited_fd,))
            os.close(inherited_fd)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            event, result = self.result(completed)
            self.assertEqual((event["outcome"], event["failure_class"]), ("success", None))
            self.assertEqual(event["observed_model"], None)
            self.assertEqual(event["tokens"]["total"], None)
            boundary = json.loads(result["response"])
            self.assertIsNone(boundary["environment"]["GEMINI_API_KEY"])
            self.assertIsNone(boundary["environment"]["DBUS_SESSION_BUS_ADDRESS"])
            self.assertEqual(boundary["environment"]["HOME"], "/tmp/home")
            self.assertEqual(boundary["environment"]["AGY_DELEGATE_ACTIVE"], "1")
            self.assertTrue(boundary["write_denied"])
            self.assertTrue(boundary["network_blocked"])
            self.assertFalse(boundary["runner_visible"])
            self.assertFalse(boundary["host_home_visible"])
            self.assertLessEqual(boundary["open_fd_count"], 4)

    def test_restricted_profile_model_and_role_matrix(self):
        cases = [
            {"caller": "other"},
            {"worker": "agy02"},
            {"worker": "agy01", "role": "auditor", "model": "gemini-4-carbon-high"},
            {"worker": "agy00", "role": "implementer", "model": "gemini-4-hydrogen-high"},
            {"worker": "agy01", "role": "researcher", "model": "gemini-4-carbon-high"},
        ]
        expected = ["caller_not_authorized", "worker_not_authorized", "model_not_authorized",
                    "model_not_authorized", "model_not_authorized"]
        for kwargs, failure in zip(cases, expected):
            with self.subTest(kwargs=kwargs):
                event, _ = self.result(self.invoke(**kwargs))
                self.assertEqual(event["failure_class"], failure)
                self.assertEqual(event["outcome"], "denied")

    def test_all_explicit_approved_roles_are_selectable_with_pinned_models(self):
        approvals = {
            ("agy00", "researcher", "gemini-4-hydrogen-low"),
            ("agy00", "planner", "gemini-4-hydrogen-xhigh"),
            ("agy00", "reviewer", "gemini-4-hydrogen-xhigh"),
            ("agy01", "researcher", "gemini-4-hydrogen-low"),
            ("agy01", "architect", "gemini-4-carbon-high"),
            ("agy01", "reviewer", "gemini-4-carbon-high"),
            ("agy01", "planner", "gemini-4-neon-high"),
        }
        for worker, role, model in approvals:
            with self.subTest(worker=worker, role=role):
                completed = self.invoke(worker=worker, role=role, model=model)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                event, _ = self.result(completed)
                self.assertEqual(event["requested_model"], model)
                self.assertIsNone(event["observed_model"])

    def test_wrong_workspace_symlink_and_write_or_live_denied(self):
        other = Path(self.temp.name) / "other"
        other.mkdir()
        link = Path(self.temp.name) / "alias"
        link.symlink_to(self.workspace, target_is_directory=True)
        (self.workspace / "unsafe-link").symlink_to(self.prompt)
        for kwargs, failure in [
            ({"workspace": other}, "invalid_workspace"),
            ({"workspace": link}, "invalid_workspace"),
            ({}, "invalid_workspace"),
            ({"extra": ("--live",)}, "invalid_request"),
            ({"extra": ("--mode", "write")}, "write_disabled"),
        ]:
            event, _ = self.result(self.invoke(**kwargs))
            self.assertEqual(event["failure_class"], failure)

    def test_bad_subscription_and_account_class_fail_closed(self):
        policy = self.root / "fixtures/policy.json"
        original = json.loads(policy.read_text())
        for mutate in (
            lambda data: data["profiles"]["agy00"].update(subscription_verified=False),
            lambda data: data["profiles"]["agy00"].update(account_class="full-gemini-4"),
            lambda data: data["profiles"]["agy00"].update(fixture_identity="real-account-claim"),
        ):
            data = json.loads(json.dumps(original))
            mutate(data)
            policy.write_text(json.dumps(data), encoding="utf-8")
            event, _ = self.result(self.invoke())
            self.assertEqual(event["failure_class"], "worker_not_authorized")
        policy.write_text('{"version":1,"version":1}', encoding="utf-8")
        event, _ = self.result(self.invoke())
        self.assertEqual(event["failure_class"], "worker_not_authorized")
        policy.unlink()
        os.mkfifo(policy)
        started = time.monotonic()
        event, _ = self.result(self.invoke())
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(event["failure_class"], "worker_not_authorized")

    def test_prompt_file_rejects_symlink_and_oversize(self):
        link = Path(self.temp.name) / "prompt-link"
        link.symlink_to(self.prompt)
        event, _ = self.result(self.invoke(prompt=link))
        self.assertEqual(event["failure_class"], "invalid_request")
        self.prompt.write_bytes(b"x" * 32_001)
        event, _ = self.result(self.invoke())
        self.assertEqual(event["failure_class"], "invalid_request")

    def test_timeout_output_limit_worker_error_and_invalid_response(self):
        cases = [("fixture:sleep", 124, "timeout"), ("fixture:overflow", 122, "output_limit"),
                 ("fixture:stderr-overflow", 122, "output_limit"),
                 ("fixture:worker-error", 1, "worker_error"), ("fixture:bad-json", 1, "invalid_response"),
                 ("fixture:bad-status", 1, "invalid_response"), ("fixture:deep-json", 1, "invalid_response")]
        for text, code, failure in cases:
            with self.subTest(text=text):
                self.prompt.write_text(text, encoding="utf-8")
                completed = self.invoke(timeout=1 if text.endswith("sleep") else 10)
                self.assertEqual(completed.returncode, code)
                event, _ = self.result(completed)
                self.assertEqual(event["failure_class"], failure)
                self.assertEqual(event["timed_out"], failure == "timeout")

    def test_auth_and_quota_failure_classes_do_not_leak_diagnostics(self):
        for prompt, expected in (("fixture:auth-error", "authentication"),
                                 ("fixture:quota-error", "quota")):
            self.prompt.write_text(prompt, encoding="utf-8")
            completed = self.invoke()
            self.assertNotIn("fixture-secret", completed.stdout)
            event, result = self.result(completed)
            self.assertEqual(event["failure_class"], expected)
            self.assertNotIn("private diagnostic", json.dumps(result))

    def test_prompt_and_diagnostics_are_not_copied_into_result(self):
        self.prompt.write_text("fixture:worker-error secret-value", encoding="utf-8")
        event, result = self.result(self.invoke())
        self.assertEqual(event["outcome"], "success")
        self.assertNotIn("secret-value", json.dumps(result))

    def test_timeout_kills_detached_namespace_child_and_signal_is_reported(self):
        marker = "m3-detached-child-unique"
        self.prompt.write_text("fixture:detach-sleep", encoding="utf-8")
        args = [str(self.runner), "--offline-fixture", "--caller", "codex", "--worker", "agy00",
                "--role", "researcher", "--model", "gemini-4-hydrogen-low", "--workspace",
                str(self.workspace), "--prompt-file", str(self.prompt), "--timeout", "1"]
        child = subprocess.Popen(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        observed = False
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and child.poll() is None:
            for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
                try:
                    if marker.encode() in cmdline.read_bytes():
                        observed = True
                        break
                except OSError:
                    pass
            if observed:
                break
            time.sleep(0.03)
        stdout, _ = child.communicate(timeout=5)
        self.assertTrue(observed, "detached child never appeared outside the PID namespace")
        self.assertEqual(child.returncode, 124)
        self.assertEqual(json.loads(stdout)["event"]["failure_class"], "timeout")
        time.sleep(0.1)
        self.assertFalse(any(marker.encode() in p.read_bytes() for p in Path("/proc").glob("[0-9]*/cmdline")
                             if p.exists()), "detached child survived namespace teardown")

        self.prompt.write_text("fixture:sleep", encoding="utf-8")
        child = subprocess.Popen(args[:-2] + ["--timeout", "10"], text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(0.2)
        child.send_signal(signal.SIGTERM)
        stdout, _ = child.communicate(timeout=5)
        self.assertEqual(child.returncode, 1)
        self.assertEqual(json.loads(stdout)["event"]["failure_class"], "interrupted")

    def test_recursion_guard_and_abbreviations_are_rejected(self):
        hostile = dict(os.environ, AGY_DELEGATE_ACTIVE="1", GEMINI_API_KEY="fixture-secret",
                       DBUS_SESSION_BUS_ADDRESS="unix:path=/tmp/fake")
        event, _ = self.result(self.invoke(env=hostile))
        self.assertEqual(event["failure_class"], "recursion_blocked")
        completed = subprocess.run([str(self.runner), "--off", "--caller", "codex"],
                                   text=True, capture_output=True)
        event, _ = self.result(completed)
        self.assertEqual(event["failure_class"], "invalid_request")
        event, _ = self.result(subprocess.run([str(self.runner), "--live"], text=True, capture_output=True))
        self.assertEqual(event["failure_class"], "invalid_request")
        self.assertIsNone(event["parent_session_id"])
        event, _ = self.result(self.invoke(extra=("--parent-session-id", "bad-parent")))
        self.assertEqual(event["failure_class"], "invalid_request")
        self.assertIsNone(event["parent_session_id"])

    def test_prompt_fifo_does_not_block_and_bad_parent_is_sanitized(self):
        fifo = Path(self.temp.name) / "prompt-fifo"
        os.mkfifo(fifo)
        started = time.monotonic()
        event, _ = self.result(self.invoke(prompt=fifo))
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(event["failure_class"], "invalid_request")
        completed = self.invoke(extra=("--parent-session-id", "not-a-uuid", "--live"))
        event, _ = self.result(completed)
        self.assertEqual(event["failure_class"], "invalid_request")
        self.assertIsNone(event["parent_session_id"])


if __name__ == "__main__":
    unittest.main()
