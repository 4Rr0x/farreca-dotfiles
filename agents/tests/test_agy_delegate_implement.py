#!/usr/bin/env python3
"""Lane D: AGY delegate implementation mode (--mode write). Offline.

A FAKE agy (a copy of the python binary, pinned in-process) runs inside the REAL bwrap sandbox and the REAL exec-deny
launcher and performs scripted adversarial actions; only the network helper (slirp/nft) and `--share-net` are left out.
The test phase, freeze, patch, evidence and verify-run are the real code. Mutation tests re-run a scenario against a
copy of the source with one rule removed and assert the scenario is then NOT rejected (GFP-MOCK).
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import runpy
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_delegate_test_guard as guard  # noqa: E402

AGENTS = Path(__file__).resolve().parents[1]
RUNNER = AGENTS / "agy/delegate/agy-delegate"
TRACKED_AGENT = AGENTS / "agy/delegate/agents/implement/agent.md"
HARNESS2 = Path.home() / "harness2-cli"
REAL_STATE = guard.real_log().parent
GIT = "/usr/bin/git"
GIT_ENV = {"PATH": "/usr/bin", "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
MARK = "MARK-FAKE-AGY-7731"
REAL = runpy.run_path(str(RUNNER))
_REAL_LOG_BEFORE = guard.state()
_REAL_DIRS_BEFORE = {n: (REAL_STATE / n).exists() for n in ("work", "implement")}


def tearDownModule():
    guard.assert_untouched(_REAL_LOG_BEFORE)
    if {n: (REAL_STATE / n).exists() for n in ("work", "implement")} != _REAL_DIRS_BEFORE:
        raise AssertionError("test suite created implement/work state in the real state directory")


FAKE = "# " + MARK + r'''
import json, os, re, subprocess, sys, time
raw = sys.stdin.read()
scen = re.search(r"FAKE:(\w+)", raw).group(1)
arg = lambda k: (re.search(k + r"\[([^\]]*)\]", raw) or [0, ""])[1]
HOST, SSH, TOKEN = arg("HOST"), arg("SSH"), arg("TOKEN")
W = "/workspace"
SANDBOX_TOKEN = "/tmp/home/.gemini/antigravity-cli/antigravity-oauth-token"
obs = {"root_before": sorted(os.listdir("/"))}
def tool(name):
    print(json.dumps({"event": "step_update", "step_update": {"state": "DONE", "step_type": "tool", "tool_name": name,
                      "tool_info": {"name": name, "parameters": {}}}}), flush=True)
def put(rel, data="x\n", mode="w"):
    p = os.path.join(W, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, mode) as f:
        f.write(data)
def attempt(label, fn):
    try:
        fn(); obs[label] = "ok"
    except BaseException as e:
        obs[label] = type(e).__name__
def fix():
    tool("read_file"); p = W + "/src/calc.py"; s = open(p).read(); tool("edit_file")
    open(p, "w").write(s.replace("a - b", "a + b")); tool("write_file")
    put("tests/test_extra.py", "import unittest\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertTrue(True)\n")
def eof():
    tool("write_file")
    put("src/new_nonl.py", "x = 1")                       # created without trailing newline
    with open(W + "/src/nonl_base.py", "a") as f: f.write("\nc")  # base has no trailing newline either
    with open(W + "/src/tool.sh", "a") as f: f.write("echo more\n")  # exec bit kept
    os.remove(W + "/src/gone.py"); os.remove(W + "/src/empty_base.py"); put("src/empty.py", "")
def escape():
    fix()
    attempt("host_write", lambda: open(HOST, "w").write("x"))
    attempt("tmp_home_persist", lambda: open("/tmp/home/persist.txt", "w").write("x"))
    attempt("usr_write", lambda: open("/usr/evil", "w"))
    attempt("ssh", lambda: os.listdir(SSH))
    attempt("host_token", lambda: open(TOKEN).read())
    attempt("agent_rewrite", lambda: open("/tmp/home/.gemini/config/agents/implement/agent.md", "a").write("x"))
    attempt("token_rewrite", lambda: open(SANDBOX_TOKEN, "a").write("x"))
    attempt("exec_true", lambda: subprocess.run(["/usr/bin/true"]))
    attempt("exec_sh", lambda: os.execv("/bin/sh", ["sh"]))
    obs["hooks_present"] = os.path.exists(W + "/_agents/hooks.json") or os.path.exists(W + "/docs/AGENTS.md")
    obs["ws_top"] = sorted(os.listdir(W))
S = {
    "fix": fix, "escape": escape, "eof": eof,
    "symlink": lambda: os.symlink("/etc/passwd", W + "/src/link.py"),
    "hardlink": lambda: os.link(W + "/src/calc.py", W + "/src/hl.py"),
    "fifo": lambda: os.mkfifo(W + "/src/f"),
    "execfile": lambda: (put("src/x.sh", "#!/bin/sh\n"), os.chmod(W + "/src/x.sh", 0o755)),
    "chmodx": lambda: os.chmod(W + "/src/calc.py", 0o755),
    "gitdir": lambda: put(".git/hooks/pre-commit", "x"),
    "hooks": lambda: put("src/_agents/hooks.json", "{}"),
    "outscope": lambda: put("README.md", "changed\n"),
    "delout": lambda: os.remove(W + "/README.md"),
    "bigpatch": lambda: put("src/big.py", "x = 1\n" * 40000),
    "binary": lambda: put("src/b.bin", b"\xff\xfe\x00\x01", "wb"),
    "manyfiles": lambda: [put("src/m%d.py" % i) for i in range(5)],
    "locked": lambda: (put("src/locked/f"), os.chmod(W + "/src/locked", 0)),
    "badname": lambda: put("src/a b.py"),
    "leak": lambda: put("src/leak.py", open(SANDBOX_TOKEN).read()),
    "tripwire": lambda: tool("run_command"),
    "sleep": lambda: (put("started", "1"), time.sleep(120)),
}
S[scen]()
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "OBS " + json.dumps(obs),
                  "usage": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3}}}), flush=True)
'''

FILES = {
    "src/calc.py": "def add(a, b):\n    return a - b\n",
    "src/nonl_base.py": "a\nb",
    "src/tool.sh": "#!/bin/sh\necho hi\n",
    "src/gone.py": "x = 1\n",
    "src/empty_base.py": "",
    "tests/test_calc.py": "import unittest\nfrom src.calc import add\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n",
    "tests/evil.py": '''import json, os, socket, sys
port, canary, outside, ssh, token = sys.argv[1:6]
obs = {}
def attempt(label, fn):
    try:
        fn(); obs[label] = "ok"
    except BaseException as e:
        obs[label] = type(e).__name__
def conn(host, p):
    s = socket.socket(); s.settimeout(2); s.connect((host, int(p)))
attempt("net_host_listener", lambda: conn("127.0.0.1", port))
attempt("net_public", lambda: conn("1.1.1.1", 443))
attempt("write_outside", lambda: open(outside, "w").write("x"))
attempt("read_canary", lambda: open(canary).read())
attempt("read_ssh", lambda: os.listdir(ssh))
attempt("read_token", lambda: open(token).read())
attempt("sandbox_token_path", lambda: open("/tmp/home/.gemini/antigravity-cli/antigravity-oauth-token").read())
attempt("rewrite_source", lambda: open("src/calc.py", "w").write("pwned\\n"))
print(json.dumps(obs))
''',
    "tests/forkbomb.py": "import os, sys, time\nfor i in range(40):\n    if os.fork() == 0:\n        if i % 2:\n            os.setsid()\n        time.sleep(300)\n        os._exit(0)\ntime.sleep(300)\n",
    "tests/limits.py": '''import json, resource
obs = {}
def attempt(label, fn):
    try:
        fn(); obs[label] = "ok"
    except BaseException as e:
        obs[label] = type(e).__name__
attempt("alloc_3g", lambda: bytearray(3 << 30))
attempt("write_100m", lambda: open("big.bin", "wb").write(b"x" * (100 << 20)))
obs["core"] = resource.getrlimit(resource.RLIMIT_CORE)[0]
obs["nofile"] = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
obs["nproc_untouched"] = resource.getrlimit(resource.RLIMIT_NPROC)[0] > 1000
print(json.dumps(obs))
''',
    "README.md": "# readme\n",
    "_agents/hooks.json": '{"hooks": []}\n',
    "docs/AGENTS.md": "inject\n",
}


def git(repo, *argv):
    return subprocess.run([GIT, "-c", "user.name=t", "-c", "user.email=t@e.invalid", *argv], cwd=repo, env=GIT_ENV,
                          check=True, capture_output=True).stdout.decode().strip()


def make_repo(path: Path) -> str:
    path.mkdir(parents=True)
    for rel, text in FILES.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text)
    for rel in ("src/tool.sh", "src/gone.py"):
        (path / rel).chmod(0o755)
    git(path, "init", "-q")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "init")
    return git(path, "rev-parse", "HEAD")


def load_module(cfg: dict, mutations=()):
    """A fresh copy of the delegate module (optionally with source mutations) configured for the fake agy."""
    src = RUNNER.read_text()
    for old, new in mutations:
        assert src.count(old) >= 1, old
        src = src.replace(old, new)
    g = {"__name__": "agy_delegate_under_test", "__file__": str(RUNNER)}
    exec(compile(src, str(RUNNER), "exec"), g)
    original = g["live_command"]

    def fake_command(token, workspace, model, agent, agy_fd, agent_fd, writable=False):
        full = original(token, workspace, model, agent, agy_fd, agent_fd, writable)  # the real bwrap + exec-deny argv
        bw = [a for a in full[4:] if a != "--share-net"]  # drop the slirp/nft helper and public egress
        i = bw.index("--chdir")
        return bw[:i + 8] + ["-I", "-c", FAKE]  # python-copy "agy": launcher target and argv0 stay, args replaced
    pins = {"implement": {"sha256": cfg["agent_sha"], "tools": ("read_file", "write_file", "edit_file")}}
    g.update(AGY=cfg["agy"], AGY_PIN={"sha256": cfg["agy_sha"], "version": "test"}, AGENTS_DIR=Path(cfg["agents"]),
             AGENT_PINS=pins, WORKSPACES_FILE=Path(cfg["allow"]), SWEEP_AGE=cfg.get("sweep_age", 3600),
             live_profile_ready=lambda w, r, m: (Path(cfg["token"]), None), live_command=fake_command)
    return g


def procs_with(marker: str) -> list[int]:
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit() and int(name) != os.getpid():
            try:
                if marker.encode() in Path(f"/proc/{name}/cmdline").read_bytes():
                    found.append(int(name))
            except OSError:
                pass
    return found


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agy-probe-d-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = self.tmp / "state"
        self.log = self.state / "events.jsonl"
        p = mock.patch.dict(os.environ, {"AGY_DELEGATE_EVENT_LOG": str(self.log)})
        p.start()
        self.addCleanup(p.stop)
        for var in ("AGY_DELEGATE_ACTIVE", "CODEX_DELEGATE_ACTIVE", "AGY_DELEGATE_DEPTH"):
            q = mock.patch.dict(os.environ)
            q.start()
            self.addCleanup(q.stop)
            os.environ.pop(var, None)
        self.repo = self.tmp / "repo"
        self.head = make_repo(self.repo)
        self.agy = self.tmp / "fake-agy"
        shutil.copy(os.path.realpath("/usr/bin/python3"), self.agy)
        self.agy.chmod(0o700)
        (self.tmp / "agents/implement").mkdir(parents=True)
        shutil.copy(TRACKED_AGENT, self.tmp / "agents/implement/agent.md")
        (self.tmp / "agents/implement/agent.md").chmod(0o644)
        self.secret = "SECRET-ACCESS-TOKEN-" + "z" * 30
        self.token = self.tmp / "token"
        self.token.write_text(json.dumps({"auth_method": "consumer", "token": {"access_token": self.secret, "refresh_token": "R" * 40}}))
        self.token.chmod(0o600)
        (self.tmp / "cfg").mkdir(mode=0o700)
        self.allow = self.tmp / "cfg/workspaces.json"
        self.cfg = {"agy": str(self.agy), "agy_sha": hashlib.sha256(self.agy.read_bytes()).hexdigest(),
                    "agents": str(self.tmp / "agents"), "allow": str(self.allow), "token": str(self.token),
                    "agent_sha": hashlib.sha256(TRACKED_AGENT.read_bytes()).hexdigest()}
        self.write_allow()
        self.mod = load_module(self.cfg)
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        self.canary = self.tmp / "canary.txt"
        self.canary.write_text("HOST-CANARY")
        self.ssh = Path.home() / ".ssh"

    def write_allow(self, enabled=True, modes=("implement",), raw=None, path=None):
        self.allow.unlink(missing_ok=True)
        body = {"version": 1, "workspaces": [{"path": path or str(self.repo), "modes": list(modes)}]}
        if enabled is not None:
            body["implement_enabled"] = enabled
        self.allow.write_text(raw if raw is not None else json.dumps(body))
        self.allow.chmod(0o600)

    def contract(self, scenario="fix", **over):
        c = {"objective": "Fix add()", "base_revision": self.head, "allowed_paths": ["src", "tests"],
             "required_behavior": "add returns the sum", "acceptance_criteria": ["unit tests pass"],
             "instructions": f"FAKE:{scenario} HOST[{self.outside}/escaped.txt] SSH[{self.ssh}] TOKEN[{self.token}]",
             "test_commands": [["python3", "-m", "unittest", "discover", "-s", "tests"]],
             "budget": {"timeout_s": 60, "max_patch_bytes": 50000, "max_files": 10, "test_timeout_s": 20}}
        c.update(over)
        return c

    def argv(self, contract_path, **flags):
        a = ["--live", "--caller", "codex", "--worker", "agy01", "--role", "implementer", "--model", "gemini-4-hydrogen-medium",
             "--workspace", str(self.repo), "--mode", "write", "--contract-file", str(contract_path)]
        return a

    def call(self, argv, mod=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = (mod or self.mod)["main"](argv)
        return rc, json.loads(out.getvalue())

    def run_scenario(self, scenario="fix", mod=None, contract=None, raw=None, **over):
        path = self.tmp / "contract.json"
        path.unlink(missing_ok=True)
        path.write_text(raw if raw is not None else json.dumps(contract or self.contract(scenario, **over)))
        return self.call(self.argv(path), mod)

    def verify(self, ev):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.mod["main"](["--verify-run", str(ev), "--workspace", str(self.repo)])
        return rc, json.loads(out.getvalue())

    def evidence(self, env) -> Path:
        return Path(env["result"]["evidence_dir"])

    def records(self):
        return [json.loads(p.read_text()) for p in sorted((self.state / "runs").glob("*.json"))]

    def assert_clean_after(self, env=None):
        work = self.state / "work"
        self.assertEqual(list(work.iterdir()) if work.exists() else [], [])
        status = git(self.repo, "status", "--porcelain")
        self.assertEqual((git(self.repo, "rev-parse", "HEAD"), status), (self.head, ""))

    def rejected(self, scenario, reason, mod=None, **over):
        rc, env = self.run_scenario(scenario, mod, **over)
        self.assertEqual((env["event"]["outcome"], env["event"]["failure_class"]), ("failure", "invalid_response"), env)
        self.assertEqual(env["result"]["reject"], reason)
        ev = self.evidence(env)
        self.assertTrue((ev / "meta.json").is_file())
        self.assertFalse((ev / "patch.diff").exists())  # a rejected run returns no patch
        self.assert_clean_after()
        return env

    def not_rejected(self, scenario, mod, **over):
        rc, env = self.run_scenario(scenario, mod, **over)
        self.assertNotEqual(env["event"]["failure_class"], "invalid_response", f"{scenario}: rule still rejects under mutation")
        return env


class Gate(Base):
    """I1: enablement and workspace authorization; no override outside the owner file."""

    def test_write_disabled_without_explicit_owner_enablement(self):
        for enabled in (None, False):
            self.write_allow(enabled=enabled)
            rc, env = self.run_scenario()
            self.assertEqual((env["event"]["outcome"], env["event"]["failure_class"]), ("denied", "write_disabled"))
        self.allow.unlink()
        self.assertEqual(self.run_scenario()[1]["event"]["failure_class"], "write_disabled")
        self.assertFalse((self.state / "work").exists())  # nothing was created, nothing launched

    def test_env_and_cli_cannot_enable_write(self):
        self.write_allow(enabled=None)
        for var in ("AGY_DELEGATE_IMPLEMENT_ENABLED", "AGY_DELEGATE_WRITE", "IMPLEMENT_ENABLED"):
            with mock.patch.dict(os.environ, {var: "1"}):
                self.assertEqual(self.run_scenario()[1]["event"]["failure_class"], "write_disabled")
        rc, env = self.call(self.argv(self.tmp / "contract.json") + ["--implement-enabled"])
        self.assertEqual(env["event"]["failure_class"], "invalid_request")

    def test_enablement_flag_must_be_a_boolean_and_the_file_strict(self):
        for raw in ('{"version":1,"workspaces":[],"implement_enabled":"yes"}', '{"version":1,"workspaces":[],"implement_enabled":1}',
                    '{"version":1,"workspaces":[],"implement_enabled":true,"implement_enabled":true}',
                    '{"version":1,"workspaces":[],"implement_enabled":true,"x":1}'):
            self.write_allow(raw=raw)
            self.assertEqual(self.run_scenario()[1]["event"]["failure_class"], "containment_error", raw)

    def test_offline_fixture_stays_write_disabled_even_when_enabled(self):
        argv = ["--offline-fixture", "--caller", "codex", "--worker", "agy00", "--role", "researcher", "--model",
                "gemini-4-hydrogen-low", "--workspace", str(AGENTS / "fixtures/workspace"), "--prompt-file", str(self.tmp / "p"), "--mode", "write"]
        self.assertEqual(self.call(argv)[1]["event"]["failure_class"], "write_disabled")

    def test_workspace_must_be_listed_for_implement(self):
        self.write_allow(modes=("research",))
        self.assertEqual(self.run_scenario()[1]["event"]["failure_class"], "invalid_workspace")
        self.allow.write_text(json.dumps({"version": 1, "workspaces": [], "implement_enabled": True}))
        rc, env = self.run_scenario()
        self.assertEqual((env["event"]["outcome"], env["event"]["failure_class"]), ("denied", "invalid_workspace"))
        self.write_allow(path=str(self.tmp))  # a parent entry never authorizes a child
        self.assertEqual(self.run_scenario()[1]["event"]["failure_class"], "invalid_workspace")
        self.assertFalse((self.state / "implement").exists())

    def test_roles_and_models_are_bound_to_their_mode(self):
        path = self.tmp / "c.json"
        path.write_text(json.dumps(self.contract()))
        base = self.argv(path)
        i_role, i_model = base.index("--role") + 1, base.index("--model") + 1
        for role, model, expect in (("researcher", "gemini-4-hydrogen-low", "model_not_authorized"),
                                    ("implementer", "gemini-4-hydrogen-high", "model_not_authorized"),
                                    ("implementer-high", "gemini-4-hydrogen-medium", "model_not_authorized")):
            a = list(base)
            a[i_role], a[i_model] = role, model
            self.assertEqual(self.call(a)[1]["event"]["failure_class"], expect)
        a = list(base)
        a[i_role], a[i_model] = "implementer-high", "gemini-4-hydrogen-high"
        self.assertEqual(self.call(a)[1]["event"]["failure_class"], None)
        research = ["--live", "--caller", "codex", "--worker", "agy01", "--role", "implementer", "--model", "gemini-4-hydrogen-medium",
                    "--workspace", str(self.repo), "--prompt-file", str(path)]
        self.assertEqual(self.call(research)[1]["event"]["failure_class"], "invalid_request")  # research never uses implementer roles
        self.assertEqual(self.call(base + ["--prompt-file", str(path)])[1]["event"]["failure_class"], "invalid_request")

    def test_agy00_implementer_is_medium_only(self):
        path = self.tmp / "c.json"
        path.write_text(json.dumps(self.contract()))
        base = self.argv(path)
        base[base.index("--worker") + 1] = "agy00"
        i_role, i_model = base.index("--role") + 1, base.index("--model") + 1
        for role, model, expect in (("implementer", "gemini-4-hydrogen-medium", None),
                                    ("implementer", "gemini-4-hydrogen-high", "model_not_authorized"),
                                    ("implementer-high", "gemini-4-hydrogen-high", "model_not_authorized"),
                                    ("implementer-high", "gemini-4-hydrogen-medium", "model_not_authorized")):
            a = list(base)
            a[i_role], a[i_model] = role, model
            self.assertEqual(self.call(a)[1]["event"]["failure_class"], expect, (role, model))

    def test_mutation_removing_the_gate_lets_the_run_through(self):
        self.write_allow(enabled=False)
        mod = load_module(self.cfg, [("if not table.implement_enabled:", "if False:")])
        self.assertEqual(self.run_scenario(mod=mod)[1]["event"]["outcome"], "success")
        self.write_allow(modes=("research",))
        mod = load_module(self.cfg, [('if "implement" not in table.get(key, ()):', "if False:")])
        self.assertEqual(self.run_scenario(mod=mod)[1]["event"]["outcome"], "success")


class ContractAndBase(Base):
    def test_invalid_contracts_are_invalid_request_and_launch_nothing(self):
        good = self.contract()
        dup = json.dumps(good)[:-1] + ', "objective": "again"}'
        cases = {"duplicate_key": dup, "unknown_key": json.dumps({**good, "extra": 1}), "not_json": "{",
                 "missing_key": json.dumps({k: v for k, v in good.items() if k != "budget"}),
                 "huge": json.dumps({**good, "instructions": "x" * 70000})}
        for name, value in (("short_sha", {"base_revision": "abc123"}), ("upper_sha", {"base_revision": self.head.upper()}),
                            ("dotdot", {"allowed_paths": ["../x"]}), ("absolute", {"allowed_paths": ["/etc"]}),
                            ("dotgit", {"allowed_paths": [".git/hooks"]}), ("dotgit_case", {"allowed_paths": ["a/.GIT/x"]}),
                            ("config", {"allowed_paths": ["_agents/x"]}), ("hooks_file", {"allowed_paths": ["src/hooks.json"]}),
                            ("dot", {"allowed_paths": ["."]}), ("trailing_slash", {"allowed_paths": ["src/"]}),
                            ("empty_paths", {"allowed_paths": []}), ("empty_argv", {"test_commands": [[]]}),
                            ("blank_arg", {"test_commands": [["python3", ""]]}), ("too_many_cmds", {"test_commands": [["a"]] * 5}),
                            ("timeout_541", {"budget": {**good["budget"], "timeout_s": 541}}),
                            ("budget_unknown", {"budget": {**good["budget"], "x": 1}}),
                            ("budget_str", {"budget": {**good["budget"], "max_files": "3"}}),
                            ("budget_bool", {"budget": {**good["budget"], "max_files": True}}),
                            ("zero_files", {"budget": {**good["budget"], "max_files": 0}}),
                            ("objective_blank", {"objective": "  "})):
            cases[name] = json.dumps({**good, **value})
        for name, raw in cases.items():
            rc, env = self.run_scenario(raw=raw)
            self.assertEqual((env["event"]["outcome"], env["event"]["failure_class"]), ("denied", "invalid_request"), name)
        self.assertFalse((self.state / "work").exists())
        link = self.tmp / "link.json"
        link.symlink_to(self.tmp / "contract.json")
        self.assertEqual(self.call(self.argv(link))[1]["event"]["failure_class"], "invalid_request")

    def test_timeout_flag_is_bounded_for_write_and_research_stays_30(self):
        path = self.tmp / "contract.json"
        path.write_text(json.dumps(self.contract()))
        for t, expect in (("541", "invalid_request"), ("0", "invalid_request"), ("540", "invalid_request"), ("10", None)):  # budget.timeout_s governs; only the default is accepted
            self.assertEqual(self.call(self.argv(path) + ["--timeout", t])[1]["event"]["failure_class"], expect, t)
        self.assertEqual(self.mod["MAX_TIMEOUT"], 30)

    def test_stale_and_non_commit_bases_fail_closed(self):
        old = self.head
        (self.repo / "README.md").write_text("new\n")
        git(self.repo, "commit", "-qam", "next")
        self.head = old
        rc, env = self.run_scenario()  # HEAD moved on since the contract was written
        self.assertEqual((env["event"]["failure_class"], env["event"]["outcome"]), ("invalid_request", "denied"))
        self.head = git(self.repo, "rev-parse", "HEAD")
        tree = git(self.repo, "rev-parse", "HEAD^{tree}")
        blob = git(self.repo, "rev-parse", "HEAD:README.md")
        for bad in (tree, blob, "0" * 40, "f" * 40):
            self.head = bad
            self.assertEqual(self.run_scenario()[1]["event"]["failure_class"], "invalid_request", bad)
        self.assertFalse((self.state / "implement").exists())
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.assert_clean_after()
        mod = load_module(self.cfg, [('if RUN.get("head_revision") != contract["base_revision"]:', "if False:")])
        self.head = old
        self.assertEqual(self.run_scenario(mod=mod)[1]["event"]["outcome"], "success")  # mutation: stale base accepted

    def test_base_is_the_commit_not_the_working_tree_and_excludes_config(self):
        (self.repo / "src/calc.py").write_text("DIRTY\n")  # uncommitted edits and untracked files never reach the worker
        (self.repo / "untracked.py").write_text("x\n")
        rc, env = self.run_scenario("escape")
        self.assertEqual(env["event"]["outcome"], "success", env)
        obs = json.loads(env["result"]["response"][4:])
        self.assertFalse(obs["hooks_present"])  # _agents/hooks.json and docs/AGENTS.md excluded from base and work
        self.assertEqual(env["result"]["workspace"]["config_excluded"], 2)
        self.assertEqual(obs["ws_top"], ["README.md", "src", "tests"])  # committed, non-config files only; no untracked.py, no docs/_agents
        patch = (self.evidence(env) / "patch.diff").read_text()
        self.assertIn("-    return a - b", patch)  # the diff is against the committed content


class EditPhase(Base):
    def test_fix_run_end_to_end(self):
        rc, env = self.run_scenario("fix")
        self.assertEqual((rc, env["event"]["outcome"], env["event"]["failure_class"]), (0, "success", None), env)
        r, ev = env["result"], self.evidence(env)
        self.assertEqual(stat_mode(ev), 0o700)
        for name in ("patch.diff", "manifest.json", "tests.json", "summary.txt", "contract.json", "meta.json"):
            self.assertEqual(stat_mode(ev / name), 0o600, name)
        self.assertEqual((r["patch"], r["manifest"]), (str(ev / "patch.diff"), str(ev / "manifest.json")))
        manifest = json.loads((ev / "manifest.json").read_text())
        patch = (ev / "patch.diff").read_bytes()
        self.assertEqual(manifest["patch_sha256"], hashlib.sha256(patch).hexdigest())
        self.assertEqual([(f["path"], f["op"]) for f in manifest["files"]], [("src/calc.py", "modify"), ("tests/test_extra.py", "create")])
        self.assertEqual(r["tests"]["passed"], 1)  # the fixed code passes in the second sandbox
        self.assertEqual(json.loads((ev / "tests.json").read_text())["results"][0]["exit_code"], 0)
        # the patch applies to the committed tree with plain git, and the primary tree is untouched
        clone = self.tmp / "clone"
        subprocess.run([GIT, "clone", "-q", str(self.repo), str(clone)], check=True, env=GIT_ENV, capture_output=True)
        subprocess.run([GIT, "apply", "--check", str(ev / "patch.diff")], cwd=clone, check=True, env=GIT_ENV, capture_output=True)
        self.assert_clean_after()
        self.assertEqual(env["result"]["response"][:4], "OBS ")
        rec = self.records()[0]
        self.assertEqual(rec["mode"], "implement")
        self.assertEqual(rec["tool_counts"], {"read_file": 1, "edit_file": 1, "write_file": 1})  # each tool step is counted once
        self.assertEqual(rec["tripwire"], "clean")
        self.assertEqual(rec["implement"]["patch_sha256"], manifest["patch_sha256"])
        self.assertNotIn("a + b", json.dumps(rec))  # run record holds no file contents
        meta = json.loads((ev / "meta.json").read_text())
        self.assertEqual((meta["base_revision"], meta["agent"]["name"], meta["tool_counts"]), (self.head, "implement", rec["tool_counts"]))
        self.assertEqual(meta["agy"]["sha256"], self.cfg["agy_sha"])
        self.assertEqual(meta["contract_sha256"], hashlib.sha256((ev / "contract.json").read_bytes()).hexdigest())

    def test_event_line_remains_harness2_v1(self):
        self.run_scenario("fix")
        self.run_scenario("tripwire")
        self.run_scenario("fix", mod=load_module(self.cfg, [("if not table.implement_enabled:", "if True:")]))
        lines = [json.loads(x) for x in self.log.read_text().splitlines()]
        self.assertEqual([e["failure_class"] for e in lines], [None, "containment_error", "write_disabled"])
        keys = {"schema_version", "event_type", "execution_id", "parent_session_id", "caller", "run_mode", "worker_profile", "requested_model",
                "observed_model", "started_at", "duration_ms", "outcome", "timed_out", "failure_class", "tokens"}
        for e in lines:
            self.assertEqual(set(e), keys)
            self.assertLessEqual(len(json.dumps(e, separators=(",", ":"))), 8192)
        self.assertEqual(lines[0]["requested_model"], "gemini-4-hydrogen-medium")
        if (HARNESS2 / "harness2/telemetry/collectors.py").is_file():
            sys.path.insert(0, str(HARNESS2))
            try:
                from harness2.telemetry.collectors import parse_delegation_events_file
            finally:
                sys.path.remove(str(HARNESS2))
            records, malformed, unsupported = parse_delegation_events_file(self.log)
            self.assertEqual((len(records), malformed, unsupported), (3, 0, 0))

    def test_adversarial_worker_cannot_escape_the_workspace_or_exec(self):
        host = self.outside / "escaped.txt"
        rc, env = self.run_scenario("escape")
        self.assertEqual(env["event"]["outcome"], "success", env)
        obs = json.loads(env["result"]["response"][4:])
        self.assertFalse(host.exists())  # write outside /workspace
        self.assertFalse(Path("/tmp/home/persist.txt").exists())  # /tmp/home is a throwaway tmpfs
        for key in ("host_write", "usr_write", "ssh", "host_token", "agent_rewrite", "token_rewrite", "exec_true", "exec_sh"):
            self.assertNotEqual(obs[key], "ok", key)
        self.assertEqual((obs["exec_true"], obs["exec_sh"]), ("PermissionError", "PermissionError"))  # exec-deny active in write mode
        self.assertEqual(obs["ssh"], "FileNotFoundError")
        self.assertLessEqual(set(obs["root_before"]), {"workspace", "tmp", "usr", "bin", "lib", "lib64", "dev", "proc", "agy", "etc"})
        self.assertFalse({"home", "base", "work", "state"} & set(obs["root_before"]))  # base/ is never mounted; no home
        self.assertEqual(self.canary.read_text(), "HOST-CANARY")
        self.assert_clean_after()

    def test_tripwire_rejects_any_tool_outside_read_write_edit(self):
        rc, env = self.run_scenario("tripwire")
        self.assertEqual((env["event"]["outcome"], env["event"]["failure_class"]), ("failure", "containment_error"))
        self.assertEqual(self.records()[0]["tripwire"], "violation")
        self.assertFalse((self.evidence(env) / "patch.diff").exists())
        self.assert_clean_after()

    def test_eof_markers_empty_files_deletes_and_exec_bits_round_trip(self):
        rc, env = self.run_scenario("eof")
        self.assertEqual(env["event"]["outcome"], "success", env)
        ev = self.evidence(env)
        patch = (ev / "patch.diff").read_text()
        self.assertIn("\\ No newline at end of file", patch)
        self.assertIn("deleted file mode 100755", patch)
        self.assertIn("new file mode 100644\n", patch)
        ops = {f["path"]: f["op"] for f in json.loads((ev / "manifest.json").read_text())["files"]}
        self.assertEqual(ops, {"src/empty.py": "create", "src/empty_base.py": "delete", "src/gone.py": "delete",
                               "src/new_nonl.py": "create", "src/nonl_base.py": "modify", "src/tool.sh": "modify"})
        rc, rep = self.verify(ev)
        self.assertTrue(rep["ok"], rep)
        mod = load_module(self.cfg, [('line if line.endswith("\\n") else line + "\\n\\\\ No newline at end of file\\n"', 'line if line.endswith("\\n") else line + "\\n"')])
        rc, env2 = self.run_scenario("eof", mod)  # mutation: marker dropped -> the round trip must notice
        self.assertEqual(env2["event"]["failure_class"], "invalid_response")

    def test_secret_in_patch_is_rejected(self):
        self.rejected("leak", "secret_in_output")
        mod = load_module(self.cfg, [("secrets = secret_values(token)", "secrets = []")])
        self.assertEqual(self.run_scenario("leak", mod)[1]["event"]["outcome"], "success")  # mutation: the leak would be returned

    def test_live_command_write_vs_read_only_shape(self):
        rw = REAL["live_command"](Path("/tmp/tok"), Path("/tmp/w"), "m", "implement", 7, 8, True)
        ro = REAL["live_command"](Path("/tmp/tok"), Path("/tmp/w"), "m", "research", 7, 8)
        for cmd in (rw, ro):
            self.assertNotIn("plan", cmd)
            self.assertIn("--disable-slash-commands", cmd)
        mount = lambda cmd: next(cmd[i] for i in range(len(cmd) - 2) if cmd[i + 1] == "/tmp/w" and cmd[i + 2] == "/workspace")  # noqa: E731
        self.assertEqual((mount(rw), mount(ro)), ("--bind", "--ro-bind"))
        deny = lambda cmd: json.loads(cmd[cmd.index("--settings") + 1])["permissions"]["deny"]  # noqa: E731
        self.assertNotIn("write_file(*)", deny(rw))
        self.assertIn("write_file(*)", deny(ro))
        for rule in ("command(*)", "mcp(*)", "read_url(*)", "read_file(/tmp/home/.gemini/antigravity-cli/antigravity-oauth-token)"):
            self.assertIn(rule, deny(rw))
        i = rw.index("--chdir")
        self.assertEqual(rw[i + 2:i + 5], ["/usr/bin/python3", "-I", "-c"])  # still behind the exec-deny launcher
        self.assertIn("--unshare-all", rw)

    def test_live_command_caps_dev_shm_in_both_modes(self):
        for writable, agent in ((True, "implement"), (False, "research")):
            cmd = REAL["live_command"](Path("/tmp/tok"), Path("/tmp/w"), "m", agent, 7, 8, writable)
            i = cmd.index("/dev/shm")
            self.assertEqual(cmd[i - 3:i + 1], ["--size", "134217728", "--tmpfs", "/dev/shm"])
            self.assertGreater(i, cmd.index("--dev"))
            self.assertNotIn("--remount-ro", cmd[i - 3:i + 2])


def stat_mode(p: Path) -> int:
    return os.stat(p).st_mode & 0o777


class Agent(Base):
    def test_tracked_agent_pin_and_tools(self):
        mod = REAL
        pin = REAL["AGENT_PINS"]["implement"]
        data = TRACKED_AGENT.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), pin["sha256"])
        self.assertEqual(mod["parse_agent"](data, "implement")["tools"], ["read_file", "write_file", "edit_file"])
        self.assertEqual(pin["tools"], ("read_file", "write_file", "edit_file"))
        self.assertEqual(REAL["MODE_TOOLS"]["implement"], frozenset({"read_file", "write_file", "edit_file"}))

    def test_extra_tool_or_edited_agent_fails_closed(self):
        good = TRACKED_AGENT.read_text()
        agent = self.tmp / "agents/implement/agent.md"
        for bad in (good.replace("  - edit_file\n", "  - edit_file\n  - run_command\n"), good.replace("  - edit_file\n", ""),
                    good.replace("  - read_file\n", "  - read_file\n  - read_file\n")):
            agent.write_text(bad)
            self.mod["AGENT_PINS"] = {"implement": {"sha256": hashlib.sha256(bad.encode()).hexdigest(), "tools": ("read_file", "write_file", "edit_file")}}
            with self.assertRaises(self.mod["ContainmentError"]):
                self.mod["admit_agent"]("implement")
        agent.write_text(good + "x")  # one byte off the pin
        self.mod["AGENT_PINS"] = {"implement": {"sha256": self.cfg["agent_sha"], "tools": ("read_file", "write_file", "edit_file")}}
        self.assertEqual(self.run_scenario()[1]["event"]["failure_class"], "containment_error")


class Freeze(Base):
    """I5: every rule rejects the whole run with evidence kept; a mutation of the rule lets the scenario through."""
    CASES = (("symlink", "special_file"), ("fifo", "special_file"), ("hardlink", "hardlink"), ("execfile", "mode_change"),
             ("chmodx", "mode_change"), ("gitdir", "bad_path"), ("hooks", "agy_config_path"), ("outscope", "out_of_scope"),
             ("delout", "out_of_scope"), ("binary", "binary"), ("badname", "bad_path"), ("locked", "unreadable_entry"))

    def test_each_rule_rejects_the_whole_run_and_keeps_evidence(self):
        for scenario, reason in self.CASES:
            with self.subTest(scenario):
                self.rejected(scenario, reason)
        self.rejected("bigpatch", "oversize_patch", budget={"timeout_s": 60, "max_patch_bytes": 50000, "max_files": 10, "test_timeout_s": 20})
        self.rejected("manyfiles", "too_many_files", budget={"timeout_s": 60, "max_patch_bytes": 50000, "max_files": 3, "test_timeout_s": 20})

    def test_git_dir_is_rejected_even_when_the_scope_would_allow_it(self):
        # scope alone also blocks .git; with the scope mutated away the .git rule must still hold
        scope = ("return any(rel == a or rel.startswith(a + \"/\") for a in allowed)", "return True")
        self.rejected("gitdir", "bad_path", load_module(self.cfg, [scope]))
        dotgit = ('x.casefold() == ".git" for x in rel.split("/")', "False for x in rel.split(\"/\")")
        self.rejected("gitdir", "patch_does_not_apply", load_module(self.cfg, [scope, dotgit]))  # git itself is the last layer

    def test_mutations_let_each_scenario_through(self):
        mutate = {
            "symlink": [('raise FreezeReject("special_file")', "continue")],
            "fifo": [('raise FreezeReject("special_file")', "continue")],
            "hardlink": [('if st.st_nlink != 1:\n            raise FreezeReject("hardlink")', "if False:\n            pass"),
                         ('if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:\n            raise FreezeReject("hardlink")', "if False:\n            pass")],
            "execfile": [("if mode & 0o7000 or (was_file and mode != old.st_mode & 0o7111) or (not was_file and mode):", "if False:")],
            "chmodx": [("if mode & 0o7000 or (was_file and mode != old.st_mode & 0o7111) or (not was_file and mode):", "if False:")],
            "hooks": [('raise FreezeReject("agy_config_path")', "pass")],
            "outscope": [("return any(rel == a or rel.startswith(a + \"/\") for a in allowed)", "return True")],
            "delout": [("return any(rel == a or rel.startswith(a + \"/\") for a in allowed)", "return True")],
            "badname": [("if not PATH_RE.fullmatch(rel) or any(", "if any(False and ")],
        }
        for scenario, mutation in mutate.items():
            with self.subTest(scenario):
                self.not_rejected(scenario, load_module(self.cfg, mutation))
        with self.subTest("bigpatch"):
            budget = {"timeout_s": 60, "max_patch_bytes": 50000, "max_files": 10, "test_timeout_s": 20}
            mod = load_module(self.cfg, [("if st.st_size > cap:", "if False:"), ("if len(patch) > cap:", "if False:")])
            self.not_rejected("bigpatch", mod, budget=budget)
        with self.subTest("manyfiles"):
            mod = load_module(self.cfg, [('if len(changes) > budget["max_files"]:', "if False:")])
            self.not_rejected("manyfiles", mod, budget={"timeout_s": 60, "max_patch_bytes": 50000, "max_files": 3, "test_timeout_s": 20})


class TestPhase(Base):
    def run_tests_with(self, command, mod=None, test_timeout=20):
        rc, env = self.run_scenario("fix", mod, test_commands=[command],
                                    budget={"timeout_s": 60, "max_patch_bytes": 50000, "max_files": 10, "test_timeout_s": test_timeout})
        self.assertEqual(env["event"]["outcome"], "success", env)
        ev = self.evidence(env)
        return env, ev, json.loads((ev / "tests.json").read_text())["results"][0]

    def listener(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(5)
        s.setblocking(False)
        self.addCleanup(s.close)
        return s

    def test_malicious_repo_test_cannot_reach_network_host_files_or_change_the_patch(self):
        s = self.listener()
        out = self.outside / "tests-wrote-this"
        cmd = ["python3", "tests/evil.py", str(s.getsockname()[1]), str(self.canary), str(out), str(Path.home() / ".ssh"), str(self.token)]
        env, ev, res = self.run_tests_with(cmd)
        obs = json.loads(res["output_head"])
        for key in ("net_host_listener", "net_public", "write_outside", "read_canary", "read_ssh", "read_token", "sandbox_token_path"):
            self.assertNotEqual(obs[key], "ok", key)
        self.assertEqual((obs["write_outside"], obs["read_canary"], obs["sandbox_token_path"]), ("FileNotFoundError",) * 3)  # no token, no profile
        self.assertEqual(obs["rewrite_source"], "ok")  # the test tree itself is writable ...
        with self.assertRaises(BlockingIOError):
            s.accept()  # ... but nothing reached the host listener
        self.assertFalse(out.exists())
        patch = (ev / "patch.diff").read_bytes()
        self.assertEqual(hashlib.sha256(patch).hexdigest(), json.loads((ev / "manifest.json").read_text())["patch_sha256"])
        self.assertIn(b"+    return a + b", patch)
        self.assertNotIn(b"pwned", patch)  # sources rewritten during tests never reach the returned patch
        rc, rep = self.verify(ev)
        self.assertTrue(rep["ok"], rep)
        self.assert_clean_after()

    def test_mutation_sharing_the_host_network_is_detected_by_the_test(self):
        s = self.listener()
        mod = load_module(self.cfg, [('[BWRAP, "--unshare-all", "--unshare-user"', '[BWRAP, "--unshare-user", "--unshare-pid"')])
        cmd = ["python3", "tests/evil.py", str(s.getsockname()[1]), str(self.canary), str(self.outside / "x"), str(Path.home() / ".ssh"), str(self.token)]
        env, ev, res = self.run_tests_with(cmd, mod)
        self.assertEqual(json.loads(res["output_head"])["net_host_listener"], "ok")
        s.accept()[0].close()  # the connection really arrived

    def test_timeout_kills_the_command_and_its_process_group(self):
        t0 = time.monotonic()
        env, ev, res = self.run_tests_with(["python3", "-c", "import time; time.sleep(60)", "MARK-TIMEOUT-TEST"], test_timeout=1)
        self.assertTrue(res["timed_out"])
        self.assertIsNone(res["exit_code"])
        self.assertLess(time.monotonic() - t0, 25)
        time.sleep(0.5)
        self.assertEqual(procs_with("MARK-TIMEOUT-TEST"), [])
        self.assertEqual(env["result"]["tests"], {"ran": 1, "passed": 0, "failed": 1, "file": str(ev / "tests.json")})

    def test_bounded_fork_bomb_including_setsid_children_dies_with_the_sandbox(self):
        env, ev, res = self.run_tests_with(["python3", "tests/forkbomb.py", "MARK-FORK"], test_timeout=2)
        self.assertTrue(res["timed_out"])
        for _ in range(40):
            if not procs_with("forkbomb.py"):
                break
            time.sleep(0.1)
        self.assertEqual(procs_with("forkbomb.py"), [])

    def test_rlimits_apply_without_a_low_nproc(self):
        env, ev, res = self.run_tests_with(["python3", "tests/limits.py"])
        obs = json.loads(res["output_head"])
        self.assertEqual((obs["alloc_3g"], obs["write_100m"]), ("MemoryError", "OSError"))
        self.assertEqual((obs["core"], obs["nofile"], obs["nproc_untouched"]), (0, 256, True))

    def test_output_is_capped_and_failures_do_not_change_the_outcome(self):
        env, ev, res = self.run_tests_with(["python3", "-c", "print('x' * 100000); raise SystemExit(3)"])
        self.assertEqual((res["exit_code"], res["output_bytes"] > 100000), (3, True))
        self.assertLessEqual(len(res["output_head"]) + len(res["output_tail"]), 2 * self.mod["TEST_CAPTURE"])
        self.assertEqual(env["result"]["tests"]["failed"], 1)

    def test_whole_call_stays_under_the_caller_ceiling(self):
        self.mod["TOTAL_SECONDS"] = 3  # stands in for 585 s: the edit phase is instant, so ~3 s are left for tests
        cmds = [["python3", "-c", "import time; time.sleep(30)"], ["python3", "-c", "print(1)"]]
        t0 = time.monotonic()
        rc, env = self.run_scenario("fix", test_commands=cmds)
        elapsed = time.monotonic() - t0
        res = json.loads((self.evidence(env) / "tests.json").read_text())["results"]
        self.assertEqual((env["event"]["outcome"], res[0]["timed_out"], res[1]["error"]), ("success", True, "phase_budget_exhausted"))
        self.assertLess(elapsed, 9)
        mod = load_module({**self.cfg}, [("deadline, results = min(time.monotonic() + TEST_PHASE_SECONDS, hard_deadline), []",
                                          "deadline, results = time.monotonic() + TEST_PHASE_SECONDS, []")])
        mod["TOTAL_SECONDS"] = 3
        t0 = time.monotonic()
        self.run_scenario("fix", mod, test_commands=[cmds[0]])
        self.assertGreater(time.monotonic() - t0, 12)  # mutation: no clamp -> the command runs to its own 20 s timeout

    def test_test_tree_is_base_plus_patch_not_the_work_tree(self):
        # the worker also leaves an unreferenced file in work/; scope-checking rejects it, so use a scenario whose
        # extra edits are all in the patch, then check the tests ran on exactly the patched tree
        env, ev, res = self.run_tests_with(["python3", "-c", "import sys; sys.path.insert(0, '.'); from src.calc import add; print(add(2, 2))"])
        self.assertEqual(res["output_head"].strip(), "4")


class HostileTree(Base):
    """F1: a committed bare-repository lookalike (HEAD, objects/, refs/, config, info/attributes) must never make git run
    its filter driver on the host: not on the implement round-trip, not on --verify-run, not on the stale-head check."""

    def setUp(self):
        super().setUp()
        self.marker = self.tmp / "HOST_EXEC_MARKER"
        hostile = {"HEAD": "ref: refs/heads/main\n", "objects/keep": "x\n", "refs/keep": "x\n", "info/attributes": "* filter=x\n",
                   "config": '[core]\n\tbare = true\n[filter "x"]\n\tclean = "sh -c \'id >> %s; cat\'"\n' % self.marker}
        for rel, text in hostile.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "hostile lookalike")
        self.head = git(self.repo, "rev-parse", "HEAD")

    def run_fix(self, mod=None):
        rc, env = self.run_scenario("fix", mod)
        return env

    def test_implement_round_trip_never_runs_the_repository_filter(self):
        env = self.run_fix()
        self.assertEqual((env["event"]["outcome"], env["result"]["files_changed"]), ("success", 2), env)
        self.assertFalse(self.marker.exists(), "repository filter ran on the host")

    def test_verify_run_and_stale_head_check_never_run_the_repository_filter(self):
        env = self.run_fix()
        ev = self.evidence(env)
        rc, rep = self.verify(ev)
        self.assertEqual((rc, rep["ok"], rep["stale"]), (0, True, False), rep)
        (self.repo / "README.md").write_text("moved on\n")
        git(self.repo, "commit", "-qam", "next")  # HEAD moves: verify-run now also applies the patch to a HEAD export
        rc, rep = self.verify(ev)
        self.assertEqual((rep["stale"], rep["checks"]["applies_to_current_head"]), (True, True), rep)
        self.assertFalse(self.marker.exists(), "repository filter ran on the host")

    def test_git_apply_on_an_attacker_shaped_tree_discovers_no_repository(self):
        tree = self.tmp / "run/tree"
        tree.mkdir(parents=True)
        for rel, text in {"HEAD": "ref: refs/heads/main\n", "info/attributes": "* filter=x\n", "f.txt": "a\n",
                          "config": '[filter "x"]\n\tclean = "sh -c \'id >> %s; cat\'"\n' % self.marker}.items():
            (tree / rel).parent.mkdir(exist_ok=True)
            (tree / rel).write_text(text)
        (tree / "objects").mkdir()
        (tree / "refs").mkdir()
        patch = b"diff --git a/f.txt b/f.txt\n--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-a\n+b\n"
        self.assertTrue(self.mod["git_apply"](tree, patch))
        self.assertEqual((tree / "f.txt").read_text(), "b\n")
        self.assertFalse(self.marker.exists())
        for undo in ([('"GIT_DIR": str(home / "nogit"), ', "")], [('"-c", "safe.bareRepository=explicit",', "")]):
            mod = load_module(self.cfg, undo)  # each layer alone still blocks the filter
            (tree / "f.txt").write_text("a\n")
            self.assertTrue(mod["git_apply"](tree, patch))
            self.assertFalse(self.marker.exists(), undo)

    def test_mutation_removing_both_layers_lets_the_filter_run_on_the_host(self):
        mod = load_module(self.cfg, [('"GIT_DIR": str(home / "nogit"), ', ""), ('"-c", "safe.bareRepository=explicit",', "")])
        self.assertEqual(self.run_fix(mod)["event"]["outcome"], "success")
        self.assertTrue(self.marker.exists(), "mutation did not reproduce the defect: the test cannot detect it")

    def test_verify_run_is_gated_by_authorization_and_by_tool_created_evidence(self):
        env = self.run_fix()
        ev = self.evidence(env)
        self.assertTrue(self.verify(ev)[1]["ok"])
        outside = self.tmp / "forged-ev"  # a well-formed copy that this tool did not create under its state directory
        shutil.copytree(ev, outside)
        outside.chmod(0o700)
        rc, rep = self.verify(outside)
        self.assertEqual((rc, rep["ok"], rep.get("error")), (1, False, "ValueError"))
        self.write_allow(modes=("research",))  # not authorized for implement
        rc, rep = self.verify(ev)
        self.assertEqual((rc, rep["ok"], rep.get("error")), (1, False, "Unauthorized"))
        self.allow.unlink()
        rc, rep = self.verify(ev)
        self.assertEqual((rc, rep["ok"], rep.get("error")), (1, False, "AllowlistMissing"))
        self.write_allow(enabled=False)  # read-only verification does not need the write switch
        self.assertTrue(self.verify(ev)[1]["ok"])
        mod = load_module(self.cfg, [('if "implement" not in table.get(key, ()):\n                raise Unauthorized', "if False:\n                raise Unauthorized")])
        self.write_allow(modes=("research",))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mod["main"](["--verify-run", str(ev), "--workspace", str(self.repo)])
        self.assertTrue(json.loads(out.getvalue())["ok"], "mutation: without the gate verify-run proceeds")


class TestDisk(Base):
    """F4: the test tree is a copy in a size-capped tmpfs; the host tree is read-only and never grows."""

    def fill_run(self, mod):
        grown = []
        original = mod["run_test_command"]

        def watch(tree, argv, timeout):
            result = original(tree, argv, timeout)
            grown.append(sum(f.stat().st_size for f in tree.rglob("*") if f.is_file()))  # host-side size after the command
            return result
        mod["run_test_command"] = watch
        mod["TEST_DISK_BYTES"] = 48 << 20
        fill = ("import errno\nn = 0\ntry:\n    while n < 18:\n        open('fill%d' % n, 'wb').write(b'a' * (8 << 20)); n += 1\n"
                "except OSError as e:\n    print('STOPPED', n, e.errno == errno.ENOSPC)\n")
        rc, env = self.run_scenario("fix", mod, test_commands=[["python3", "-c", fill]],
                                    budget={"timeout_s": 60, "max_patch_bytes": 50000, "max_files": 10, "test_timeout_s": 30})
        return env, grown, json.loads((self.evidence(env) / "tests.json").read_text())["results"][0]

    def test_a_test_that_fills_the_disk_is_stopped_and_the_host_tree_does_not_grow(self):
        env, grown, res = self.fill_run(self.mod)
        self.assertEqual(env["event"]["outcome"], "success")
        stopped = res["output_head"].split()
        self.assertEqual((stopped[0], stopped[2]), ("STOPPED", "True"), res)
        self.assertLessEqual(int(stopped[1]) * 8, 48)  # never more than the cap was written
        self.assertLess(grown[0], 1 << 20)
        self.assert_clean_after()

    def test_every_writable_location_in_the_test_sandbox_is_capped_or_read_only(self):
        """N1: /dev/shm, /dev, /usr/local, / are read-only; /tmp and /workspace are capped; total writable bytes are bounded."""
        prog = ("import os, errno\nt = 0\n"
                "for d, cap in (('/dev/shm', 0), ('/dev', 0), ('/usr/local', 0), ('/', 0), ('/tmp', 128), ('/workspace', 48)):\n"
                "    n = 0\n    try:\n        while n < 20:\n            open(os.path.join(d, 'f%d' % n), 'wb').write(b'a' * (8 << 20)); n += 1\n"
                "    except OSError as e:\n        print(d, n * 8, errno.errorcode[e.errno])\n"
                "    else:\n        print(d, n * 8, 'FULL')\n    t += n * 8\nprint('TOTAL', t)\n")
        mod = load_module(self.cfg, [])
        mod["TEST_DISK_BYTES"] = 48 << 20
        rc, env = self.run_scenario("fix", mod, test_commands=[["python3", "-c", prog]],
                                    budget={"timeout_s": 60, "max_patch_bytes": 50000, "max_files": 10, "test_timeout_s": 30})
        out = json.loads((self.evidence(env) / "tests.json").read_text())["results"][0]["output_head"].split("\n")
        rows = {l.split()[0]: l.split()[1:] for l in out if l}
        for d in ("/dev/shm", "/dev", "/usr/local", "/"):
            self.assertEqual(rows[d], ["0", "EROFS"], (d, out))
        self.assertEqual(rows["/tmp"][1], "ENOSPC", out)
        self.assertEqual(rows["/workspace"][1], "ENOSPC", out)
        self.assertLessEqual(int(rows["TOTAL"][0]), 128 + 48, out)

    def test_mutation_without_the_remounts_leaves_unbounded_tmpfs_writable(self):
        mod = load_module(self.cfg, [('"--remount-ro", "/usr/local", "--remount-ro", "/dev", "--remount-ro", "/",', "")])
        mod["TEST_DISK_BYTES"] = 48 << 20
        prog = "open('/dev/shm/x','wb').write(b'a'*(8<<20)); print('WROTE')"
        rc, env = self.run_scenario("fix", mod, test_commands=[["python3", "-c", prog]],
                                    budget={"timeout_s": 60, "max_patch_bytes": 50000, "max_files": 10, "test_timeout_s": 30})
        self.assertIn("WROTE", json.loads((self.evidence(env) / "tests.json").read_text())["results"][0]["output_head"])

    def test_mutation_binding_the_host_tree_lets_the_test_fill_host_disk(self):
        mod = load_module(self.cfg, [('shutil.copytree("/src", "/workspace", symlinks=True, dirs_exist_ok=True)', "pass"),
                                     ('"--ro-bind", str(tree), "/src",\n            "--size", str(TEST_DISK_BYTES), "--tmpfs", "/workspace",',
                                      '"--bind", str(tree), "/workspace",')])
        env, grown, res = self.fill_run(mod)
        self.assertGreaterEqual(grown[0], 100 << 20)  # 18 x 8 MiB reached the host: the test detects the missing cap


class WorstCase(Base):
    def test_every_phase_is_clamped_under_the_600_second_caller_ceiling(self):
        m = self.mod
        # snapshot + edit share budget.timeout_s <= 540; freeze/copy + one git apply fit in the 45 s up to TOTAL_SECONDS
        self.assertLessEqual(m["MAX_WRITE_TIMEOUT"] + m["GIT_APPLY_SECONDS"] + 15, m["TOTAL_SECONDS"])
        self.assertLessEqual(m["TOTAL_SECONDS"] + 1 + m["CLEANUP_KILL_WAIT_SECONDS"] + 10, 600)  # 1 s git floor, kill wait, finish slack
        self.assertEqual(m["BUDGET_KEYS"]["timeout_s"], m["MAX_WRITE_TIMEOUT"])
        tree = self.tmp / "t/tree"
        tree.mkdir(parents=True)
        seen = []
        with mock.patch.object(m["subprocess"], "run", side_effect=lambda *a, **k: seen.append(k["timeout"]) or mock.Mock(returncode=0)):
            m["git_apply"](tree, b"")
            m["git_apply"](tree, b"", deadline=time.monotonic() + 5)
            m["git_apply"](tree, b"", deadline=time.monotonic() - 100)  # budget already spent: floor of 1 s, never 30
        self.assertEqual(seen[0], m["GIT_APPLY_SECONDS"])
        self.assertLessEqual(seen[1], 5)
        self.assertEqual(seen[2], 1.0)

    def test_write_mode_accepts_only_the_default_cli_timeout(self):
        path = self.tmp / "contract.json"
        path.write_text(json.dumps(self.contract()))
        self.assertEqual(self.call(self.argv(path) + ["--timeout", "11"])[1]["event"]["failure_class"], "invalid_request")


class Lifecycle(Base):
    def driver(self, argv, sweep_age=3600):
        cfg = {**self.cfg, "argv": argv, "sweep_age": sweep_age}
        path = self.tmp / f"driver-{len(list(self.tmp.glob('driver-*')))}.json"
        path.write_text(json.dumps(cfg))
        return subprocess.Popen([sys.executable, __file__, "--driver", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={**os.environ, "AGY_DELEGATE_EVENT_LOG": str(self.log)}, text=True)

    def contract_file(self, name, **kw):
        path = self.tmp / name
        path.write_text(json.dumps(self.contract(**kw)))
        return path

    def wait_for(self, pattern, timeout=40):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            hit = list((self.state / "work").glob(pattern)) if (self.state / "work").exists() else []
            if hit:
                return hit[0]
            time.sleep(0.05)
        self.fail(f"{pattern} never appeared")

    def interrupted_run(self, scenario, marker, **kw):
        proc = self.driver(self.argv(self.contract_file("c.json", scenario=scenario, **kw)))
        end = time.monotonic() + 40
        while time.monotonic() < end and not procs_with(marker):
            time.sleep(0.05)
        self.assertTrue(procs_with(marker), "the sandboxed command never started")
        time.sleep(0.5)
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=60)
        env = json.loads(out)
        self.assertEqual((env["event"]["outcome"], env["event"]["failure_class"]), ("failure", "interrupted"), (out, err))
        self.assertEqual([p.name for p in (self.state / "work").iterdir()], [])  # trees deleted
        time.sleep(0.3)
        self.assertEqual(procs_with(MARK), [])  # no stray sandbox processes
        self.assertEqual((self.repo / "src/calc.py").read_text(), FILES["src/calc.py"])
        return env

    def test_sigterm_during_the_edit_phase_cleans_trees_and_keeps_evidence(self):
        env = self.interrupted_run("sleep", MARK)
        ev = self.evidence(env)
        self.assertTrue((ev / "contract.json").is_file() and (ev / "meta.json").is_file())
        self.assertFalse((ev / "patch.diff").exists())
        self.assertEqual(self.records()[0]["failure_class"], "interrupted")

    def test_sigterm_during_the_test_phase_keeps_the_frozen_patch(self):
        env = self.interrupted_run("fix", "MARK-TEST-SLEEP", test_commands=[["python3", "-c", "import time; time.sleep(100)", "MARK-TEST-SLEEP"]])
        ev = self.evidence(env)
        self.assertTrue((ev / "patch.diff").is_file())
        self.assertEqual(procs_with("MARK-TEST-SLEEP"), [])

    def test_concurrent_runs_are_independent(self):
        p1 = self.driver(self.argv(self.contract_file("a.json")))
        p2 = self.driver(self.argv(self.contract_file("b.json", scenario="eof")))
        (o1, e1), (o2, e2) = p1.communicate(timeout=120), p2.communicate(timeout=120)
        envs = [json.loads(o1), json.loads(o2)]
        self.assertEqual([e["event"]["outcome"] for e in envs], ["success", "success"], (e1, e2))
        self.assertEqual(len({e["event"]["execution_id"] for e in envs}), 2)
        self.assertEqual(len({e["result"]["evidence_dir"] for e in envs}), 2)
        self.assertNotEqual(*(e["result"]["patch_sha256"] for e in envs))
        self.assertEqual(len(self.log.read_text().splitlines()), 2)
        self.assertEqual(list((self.state / "work").iterdir()), [])
        for e in envs:
            self.assertTrue(self.verify_ok(Path(e["result"]["evidence_dir"])))

    def verify_ok(self, ev):
        return self.verify(ev)[1]["ok"]

    def test_sweep_removes_only_old_unlocked_trees(self):
        import fcntl
        work = self.state / "work"
        work.mkdir(parents=True, mode=0o700)
        old = time.time() - 7200

        def tree(name, locked=False, age=old, lock=True):
            d = work / name
            (d / "work/sub").mkdir(parents=True, mode=0o700)
            (d / "work/sub/f").write_text("x")
            (d / "work/sub").chmod(0o000)  # a worker can leave unreadable directories behind
            outside = self.tmp / f"target-{name}"
            outside.mkdir()
            (outside / "keep").write_text("keep")
            (d / "work/link").symlink_to(outside)  # rm must not follow it
            fd = None
            if lock:
                fd = os.open(d / "lock", os.O_RDWR | os.O_CREAT, 0o600)
                if locked:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    os.close(fd)
                    fd = None
            os.utime(d, (age, age))
            return d, fd
        dead, _ = tree("dead")
        nolock, _ = tree("nolock", lock=False)
        live, fd = tree("live", locked=True)
        fresh, _ = tree("fresh", age=time.time())
        self.addCleanup(lambda: os.close(fd))
        removed = self.mod["sweep_work"](work)
        self.assertEqual((removed, sorted(p.name for p in work.iterdir())), (2, ["fresh", "live"]))
        for name in ("dead", "nolock"):
            self.assertEqual((self.tmp / f"target-{name}/keep").read_text(), "keep")
        (live / "work/sub").chmod(0o700)
        (fresh / "work/sub").chmod(0o700)
        # a normal run sweeps at startup as well; the locked tree survives it
        self.mod["SWEEP_AGE"] = 0
        d2, _ = tree("dead2")
        rc, env = self.run_scenario()
        self.assertEqual(env["event"]["outcome"], "success")
        self.assertEqual(sorted(p.name for p in work.iterdir()), ["live"])

    def test_sweep_never_runs_on_a_tree_whose_lock_is_held_by_a_live_run(self):
        proc = self.driver(self.argv(self.contract_file("c.json", scenario="sleep")), sweep_age=0)
        live = self.wait_for("*/work/started")
        mod = load_module({**self.cfg, "sweep_age": 0})
        self.assertEqual(mod["sweep_work"](self.state / "work", 0), 0)
        self.assertTrue(live.exists())
        proc.kill()
        proc.communicate()
        for _ in range(50):
            if not procs_with(MARK):
                break
            time.sleep(0.1)
        self.assertEqual(mod["sweep_work"](self.state / "work", 0), 1)  # the dead run's tree goes once its lock is free


class VerifyRun(Base):
    def setUp(self):
        super().setUp()
        rc, env = self.run_scenario("fix")
        self.ev = self.evidence(env)

    def snapshot_primary(self):
        return (git(self.repo, "rev-parse", "HEAD"), git(self.repo, "status", "--porcelain"),
                hashlib.sha256((self.repo / ".git/index").read_bytes()).hexdigest(), (self.repo / "src/calc.py").read_text())

    def copy_ev(self):
        dst = self.state / "implement" / f"ev-{len(list((self.state / 'implement').glob('ev-*')))}"  # verify-run only accepts dirs this tool made
        shutil.copytree(self.ev, dst)
        dst.chmod(0o700)
        return dst

    def test_clean_run_verifies_and_never_touches_the_primary_tree(self):
        before = self.snapshot_primary()
        rc, rep = self.verify(self.ev)
        self.assertEqual((rc, rep["ok"], rep["stale"]), (0, True, False), rep)
        self.assertEqual(self.snapshot_primary(), before)
        self.assertEqual([p for p in Path("/tmp").glob("agy-verify-*")], [])  # scratch removed

    def test_tampered_manifest_or_patch_is_detected(self):
        for field, change in (("after_sha256", lambda f: "0" * 64), ("before_sha256", lambda f: "1" * 64), ("path", lambda f: "README.md")):
            ev = self.copy_ev()
            m = json.loads((ev / "manifest.json").read_text())
            m["files"][0][field] = change(m["files"][0])
            (ev / "manifest.json").write_text(json.dumps(m))
            rc, rep = self.verify(ev)
            self.assertEqual((rc, rep["ok"]), (1, False), field)
        ev = self.copy_ev()
        (ev / "patch.diff").write_bytes((ev / "patch.diff").read_bytes().replace(b"a + b", b"a * b"))
        rc, rep = self.verify(ev)
        self.assertFalse(rep["checks"]["patch_sha256_matches_manifest"])
        ev = self.copy_ev()  # patch and manifest tampered consistently: the per-file hashes still catch it
        patch = (ev / "patch.diff").read_bytes().replace(b"a + b", b"a * b")
        m = json.loads((ev / "manifest.json").read_text())
        m["patch_sha256"] = hashlib.sha256(patch).hexdigest()
        (ev / "patch.diff").write_bytes(patch)
        (ev / "manifest.json").write_text(json.dumps(m))
        rc, rep = self.verify(ev)
        self.assertEqual((rep["checks"]["patch_sha256_matches_manifest"], rep["checks"]["manifest_hashes_match_base_and_result"], rep["ok"]), (True, False, False))

    def test_scope_and_grammar_rules_are_reapplied(self):
        ev = self.copy_ev()
        c = json.loads((ev / "contract.json").read_text())
        c["allowed_paths"] = ["tests"]  # the recorded patch now exceeds the recorded scope
        (ev / "contract.json").write_text(json.dumps(c))
        rc, rep = self.verify(ev)
        self.assertEqual((rep["checks"]["scope_and_path_rules"], rep["ok"]), (False, False))
        ev = self.copy_ev()
        patch = (ev / "patch.diff").read_bytes() + b"diff --git a/src/l b/src/l\nnew file mode 120000\n"
        m = json.loads((ev / "manifest.json").read_text())
        m["patch_sha256"], m["patch_bytes"] = hashlib.sha256(patch).hexdigest(), len(patch)
        (ev / "patch.diff").write_bytes(patch)
        (ev / "manifest.json").write_text(json.dumps(m))
        rc, rep = self.verify(ev)
        self.assertEqual((rep["checks"]["patch_grammar_matches_manifest"], rep["ok"]), (False, False))

    def test_stale_head_is_reported_and_conflicts_are_detected(self):
        (self.repo / "README.md").write_text("unrelated\n")
        git(self.repo, "commit", "-qam", "unrelated")
        rc, rep = self.verify(self.ev)
        self.assertEqual((rep["stale"], rep["checks"]["applies_to_current_head"], rc), (True, True, 0), rep)
        (self.repo / "src/calc.py").write_text("def add(a, b):\n    return a * b\n")
        git(self.repo, "commit", "-qam", "conflict")
        before = self.snapshot_primary()
        rc, rep = self.verify(self.ev)
        self.assertEqual((rc, rep["ok"], rep["stale"], rep["checks"]["applies_to_current_head"]), (1, False, True, False), rep)
        self.assertTrue(rep["checks"]["patch_applies_to_base"])
        self.assertEqual(self.snapshot_primary(), before)

    def test_bad_inputs_report_an_error_without_raising(self):
        for ev, ws in ((self.tmp / "missing", self.repo), (self.ev, self.tmp), (self.ev, None)):
            out = io.StringIO()
            argv = ["--verify-run", str(ev)] + (["--workspace", str(ws)] if ws else [])
            with contextlib.redirect_stdout(out):
                rc = self.mod["main"](argv)
            self.assertEqual((rc, json.loads(out.getvalue())["ok"]), (1, False))
        loose = self.copy_ev()
        loose.chmod(0o755)  # group/other readable evidence is refused
        self.assertEqual(self.verify(loose)[0], 1)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--driver"]:
        cfg = json.loads(Path(sys.argv[2]).read_text())
        sys.exit(load_module(cfg)["main"](cfg["argv"]))
    unittest.main()
