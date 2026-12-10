#!/usr/bin/env python3
"""A6 exec-deny launcher (adversarial, real seccomp) and A7 config exclusion. Offline; no AGY, no network, no bwrap."""
from __future__ import annotations

import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_delegate_test_guard as guard  # noqa: E402

AGENTS = Path(__file__).resolve().parents[1]
RUNNER = AGENTS / "agy/delegate/agy-delegate"
MOD = runpy.run_path(str(RUNNER))["main"].__globals__
LAUNCHER = MOD["EXEC_DENY_LAUNCHER"]
GIT_ENV = {"PATH": "/usr/bin", "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
_REAL_LOG_BEFORE = guard.state()


def tearDownModule():
    guard.assert_untouched(_REAL_LOG_BEFORE)


# Runs AFTER the launcher exec'd it (so under the filter). Reports the errno of every exec attempt.
PROBE = r"""
import ctypes, json, os
libc = ctypes.CDLL(None, use_errno=True)
A = lambda xs: (ctypes.c_char_p * (len(xs) + 1))(*[x.encode() for x in xs], None)
argv, envp = A(["true"]), A([])
def sc(*a):
    r = libc.syscall(*a); return [r, ctypes.get_errno()]
out = {}
out["execve_sh"] = sc(59, b"/bin/sh", A(["sh", "-c", "echo EXECUTED"]), envp)
out["execve_agy_standin"] = sc(59, b"/usr/bin/true", argv, envp)
other = os.open("/usr/bin/true", os.O_RDONLY)
out["execveat_other_fd"] = sc(322, other, b"", argv, envp, 0x1000)
out["execveat_path"] = sc(322, -100, b"/usr/bin/true", argv, envp, 0)
out["execveat_fd_N_after_exec"] = sc(322, 900, b"", argv, envp, 0x1000)
out["execveat_wrong_flags"] = sc(322, other, b"", argv, envp, 0)
out["x32_execve"] = sc(0x40000000 | 59, b"/usr/bin/true", argv, envp)
pid = os.fork()
if pid == 0:
    os._exit(sc(59, b"/usr/bin/true", argv, envp)[1] & 0xFF)
out["fork_execve_child_errno"] = os.waitpid(pid, 0)[1] >> 8
try:
    import subprocess; subprocess.run(["/usr/bin/true"]); out["subprocess"] = "RAN"
except PermissionError:
    out["subprocess"] = "EPERM"
out["fd900_open"] = os.path.exists("/proc/self/fd/900")
print(json.dumps(out))
"""
EPERM, EBADF = 1, 9


def launch(code: str = LAUNCHER, target: str = "/usr/bin/python3", argv: tuple[str, ...] = ("python3", "-I", "-c", PROBE)):
    return subprocess.run(["/usr/bin/python3", "-I", "-c", code, target, *argv], capture_output=True, timeout=30,
                          env={"PATH": "/usr/bin"})


class ExecDeny(unittest.TestCase):
    def results(self, code: str = LAUNCHER) -> dict:
        done = launch(code)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_positive_control_launcher_execs_the_target_through_the_fd(self):
        done = launch(target="/usr/bin/true", argv=("true",))
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        # the probe itself only runs because the launcher's own execveat(N, "", AT_EMPTY_PATH) passed the filter
        self.assertIn("execve_sh", self.results())

    def test_every_other_exec_path_fails_after_exec(self):
        r = self.results()
        for name in ("execve_sh", "execve_agy_standin", "execveat_other_fd", "execveat_path", "execveat_wrong_flags", "x32_execve"):
            self.assertEqual(r[name], [-1, EPERM], name)
        self.assertEqual(r["fork_execve_child_errno"], EPERM)
        self.assertEqual(r["subprocess"], "EPERM")

    def test_the_launcher_fd_is_closed_by_exec_so_no_later_execveat_can_match(self):
        # Only the empty-path form is closed by this: the absolute-path form is the accepted residual below.
        r = self.results()
        self.assertFalse(r["fd900_open"])
        self.assertEqual(r["execveat_fd_N_after_exec"], [-1, EBADF])  # passes the filter, kernel finds no fd

    def test_documented_residual_absolute_path_execveat_executes_but_ordinary_exec_stays_denied(self):
        """F2 (accepted): execveat(900, "/abs", AT_EMPTY_PATH) runs any file (dirfd/flags are ignored for absolute paths); it needs
        native code inside AGY, which already has token and network. Hooks/MCP/shell use plain execve, asserted denied here."""
        probe = r"""
import ctypes, json, os, subprocess
libc = ctypes.CDLL(None, use_errno=True)
A = lambda xs: (ctypes.c_char_p * (len(xs) + 1))(*[x.encode() for x in xs], None)
def child(fn):
    pid = os.fork()
    if pid == 0:
        fn(); os._exit(77)  # only reached when the exec was refused
    return os.waitpid(pid, 0)[1] >> 8
def denied(fn):
    try:
        fn(); return False
    except PermissionError:
        return True
print(json.dumps({"absolute_execveat_status": child(lambda: libc.syscall(322, 900, b"/usr/bin/true", A(["true"]), A([]), 0x1000)),
                  "subprocess_denied": denied(lambda: subprocess.run(["/usr/bin/true"])),
                  "execv_denied": denied(lambda: os.execv("/usr/bin/true", ["true"])),
                  "posix_spawn_denied": denied(lambda: os.posix_spawn("/usr/bin/true", ["true"], {}))}))
"""
        done = launch(target="/usr/bin/python3", argv=("python3", "-I", "-c", probe))
        self.assertEqual(done.returncode, 0, done.stderr)
        r = json.loads(done.stdout)
        self.assertEqual(r["absolute_execveat_status"], 0)  # documents the residual: /usr/bin/true ran (77 would mean refused)
        self.assertEqual([r["subprocess_denied"], r["execv_denied"], r["posix_spawn_denied"]], [True, True, True])

    @unittest.skipUnless(shutil.which("gcc"), "gcc not installed")
    def test_foreign_abi_is_killed_not_executed(self):
        src = r'''#include <unistd.h>
int main(void){ long r; __asm__ volatile("int $0x80":"=a"(r):"a"(11),"b"("/usr/bin/true"),"c"(0),"d"(0):"memory"); write(1,"EXECUTED",8); return 0; }'''
        with tempfile.TemporaryDirectory(prefix="agy-probe-c-test-") as tmp:
            Path(tmp, "t.c").write_text(src)
            subprocess.run(["gcc", "-O0", "-o", f"{tmp}/t", f"{tmp}/t.c"], check=True, capture_output=True)
            done = launch(target=f"{tmp}/t", argv=("t",))
        self.assertEqual((done.returncode, done.stdout), (-31, b""))  # SIGSYS from the arch check; unfiltered it prints EXECUTED

    def test_install_failures_stop_before_anything_runs(self):
        self.assertEqual(launch(target="/nonexistent/agy", argv=("agy",)).returncode, MOD["LAUNCHER_FAIL"])
        broken = LAUNCHER.replace("libc.prctl(22, 2,", "libc.prctl(9999, 2,")  # filter install syscall fails
        done = launch(broken, "/usr/bin/true", ("true",))
        self.assertEqual((done.returncode, b"filter install failed" in done.stderr), (MOD["LAUNCHER_FAIL"], True))
        self.assertNotEqual(MOD["LAUNCHER_FAIL"], 0)

    def test_mutations_are_detected_by_the_probe(self):
        # controlled mutations of the filter: each lets an exec through (probe replaced or a non-EPERM result)
        def clean(done):
            try:
                r = json.loads(done.stdout)
            except ValueError:
                return False
            return done.returncode == 0 and all(r[k] == [-1, EPERM] for k in (
                "execve_sh", "execve_agy_standin", "execveat_other_fd", "execveat_path", "x32_execve"))
        self.assertTrue(clean(launch()))
        for old, new in (("i(0x15, 6, 0, 59)", "i(0x15, 6, 0, 60)"), ("i(0x35, 7, 0, 0x40000000)", "i(0x35, 7, 0, 0x7FFFFFFF)"),
                         ("i(0x15, 0, 3, N)", "i(0x15, 0, 0, N)")):
            self.assertIn(old, LAUNCHER)
            self.assertFalse(clean(launch(LAUNCHER.replace(old, new))), old)

    def test_wrapper_maps_launcher_failure_to_containment_error_only_when_live(self):
        code = "import os,sys;os.write(int(sys.argv[1]),b'x');sys.exit(%d)"
        for rc, live, expect in ((97, True, "containment_error"), (1, True, "worker_error")):
            _, err, _, _ = MOD["run_bounded"](["/usr/bin/python3", "-c", code % rc, "{info_fd}"], b"{}", 10, 100,
                                              live=live, workspace=Path("/tmp"))
            self.assertEqual(err, expect)

    def test_live_command_runs_agy_only_through_the_launcher(self):
        cmd = MOD["live_command"](Path("/tmp/token"), Path("/tmp"), "gemini-4-hydrogen-low", "research", 7, 8)
        i = cmd.index("--chdir")
        self.assertEqual(cmd[i + 2:i + 7], ["/usr/bin/python3", "-I", "-c", LAUNCHER, "/agy"])
        self.assertEqual(cmd[i + 7], "/agy")  # argv[0] of AGY
        self.assertEqual(cmd[i + 8:i + 12], ["--model", "gemini-4-hydrogen-low", "--agent", "research"])
        self.assertEqual(cmd.count("/agy"), 3)  # bind dest, launcher target, argv0
        self.assertIn(["--ro-bind-fd", "7", "/agy"], [cmd[j:j + 3] for j in range(len(cmd))])


POSITIVE = [".agents/hooks.json", ".agents/rules/r.md", "a/.agent/rules/r.md", "a/b/.agents/hooks.json", "a/b/.agent/hooks.json", "_agents/x.md", "x/_agents/hooks.json",
            "x/mcp_config.json", "mcp_config.json", "p/.mcp.json", "p/mcp.json", "d/skills.json", ".gemini/settings.json",
            "d/.claude/skills/a/SKILL.md", ".cursor/rules/r.md", ".codex/c.toml", ".antigravity-cli/x", "d/.jetski/y",
            "AGENTS.md", "sub/GEMINI.md", "sub/CLAUDE.md", "A/.AGENTS/Hooks.JSON", "X/_Agents/y", "deep/er/hooks.json",
            # F5 (binary strings, audit/F5-strings.txt): _agent loader root, agent.md, plugins.json, Windsurf/Continue/Codeium/Cline lineage
            "_agent/workflows.json", "docs/agent.md", "p/plugins.json", "w/.windsurf/skills/s/SKILL.md", "x/.continue/skills/s", "x/.codeium/c",
            ".windsurfrules", "a/.cursorrules", "a/.clinerules", ".claude-plugin/plugin.json", ".gemini-plugin/plugin.json",
            # 1.5.27 binary strings: other tools' skills directories
            "x/.aider/skills/s/SKILL.md", "x/.copilot/skills/s/SKILL.md"]
NEGATIVE = ["src/agents/foo.py", "skills/a/SKILL.md", ".vscode/settings.json", "settings.json", "README.md", "hooks.py", "src/hooks.jsonl", "agents.txt", "my_agents/x",
            "a/.agentsx/f", "pkg/mcp_config.py", "gemini.mdx"]


class Exclusion(unittest.TestCase):
    def test_table(self):
        is_cfg = MOD["is_agy_config"]
        self.assertEqual([p for p in POSITIVE if not is_cfg(p)], [])
        self.assertEqual([p for p in NEGATIVE if is_cfg(p)], [])

    def test_every_listed_name_is_covered_by_the_table_so_dropping_one_is_caught(self):
        names = [("CONFIG_DIRS", n) for n in MOD["CONFIG_DIRS"]] + [("CONFIG_FILES", n) for n in MOD["CONFIG_FILES"]]
        for const, name in names:
            original = MOD[const]
            MOD[const] = original - {name}
            try:
                missed = [p for p in POSITIVE if not MOD["is_agy_config"](p)]
            finally:
                MOD[const] = original
            self.assertTrue(missed, f"removing {name!r} from {const} is not caught by any table case")
        prefixes = MOD["CONFIG_DIR_PREFIXES"]
        for prefix in prefixes:
            MOD["CONFIG_DIR_PREFIXES"] = tuple(x for x in prefixes if x != prefix)
            try:
                self.assertTrue([p for p in POSITIVE if not MOD["is_agy_config"](p)], prefix)
            finally:
                MOD["CONFIG_DIR_PREFIXES"] = prefixes

    def make_repo(self, files):
        tmp = Path(tempfile.mkdtemp(prefix="agy-probe-c-test-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        for rel in files:
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp / rel).write_text("x\n")
        return tmp

    def test_snapshot_omits_config_at_any_depth_counts_them_and_keeps_the_rest(self):
        keep = ["src/main.py", "README.md", "src/agents/ok.py"]
        repo = self.make_repo(keep + POSITIVE)
        for argv in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@e.invalid", "commit", "-qm", "i"]):
            subprocess.run(["/usr/bin/git", *argv], cwd=repo, env=GIT_ENV, check=True, capture_output=True)
        cleanup: list = []
        self.addCleanup(lambda: [f() for f in cleanup])
        MOD["RUN"].clear()
        dest, _, _ = MOD["git_snapshot"](repo, time.monotonic() + 30, cleanup)
        found = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
        self.assertEqual(found, sorted(keep))
        self.assertEqual(MOD["RUN"]["config_excluded"], len(POSITIVE))
        note, info = MOD["workspace_inventory"](dest, "a" * 40, True, MOD["RUN"]["config_excluded"])
        self.assertIn(f"{len(POSITIVE)} AGY config/context path(s) were excluded", note)
        self.assertEqual(info["config_excluded"], len(POSITIVE))
        for rel in POSITIVE:
            self.assertNotIn(rel + "\n", note)

    def test_non_git_live_workspace_with_config_is_refused_because_it_cannot_be_filtered(self):
        clean = self.make_repo(["a.txt"])
        self.assertTrue(MOD["valid_workspace"](str(clean), live=True))
        for rel in (".agents/hooks.json", "x/_agents/y", "deep/er/mcp_config.json", "AGENTS.md"):
            ws = self.make_repo(["a.txt", rel])
            self.assertFalse(MOD["valid_workspace"](str(ws), live=True), rel)


if __name__ == "__main__":
    unittest.main()
