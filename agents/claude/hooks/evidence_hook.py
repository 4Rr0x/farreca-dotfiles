#!/usr/bin/python3 -I
"""Claude Code `TaskCompleted` hook: advisory pre-audit evidence check.

NOT the authoritative gate. Agenda's `scripts/pre-audit-evidence.mjs validate` (run by the
orchestrator / CI) is. This hook only nudges, so infrastructure failures of the hook itself
(missing node, crash, timeout, unparseable output) FAIL OPEN with a one-line advisory.

Input (verified against code.claude.com/docs/en/hooks, TaskCompleted): JSON on stdin with the common
fields (`cwd`, `session_id`, ...) plus `task_id`, `task_subject`. Only `cwd` is read; any JSON object works.

Behaviour
  - NO-OP (exit 0, no output) unless an active pointer exists for the git repo containing `cwd`.
  - Pointer: $EVIDENCE_HOOK_STATE_DIR (default ~/.local/state/agent-quality/active)/<sha1 of repo toplevel>.json
        {"manifest": "/abs/path/outside/repo/audit-manifest.json", "require": "LANE_VERIFIED"}
    Create/remove with:
        evidence_hook.py --activate --manifest F --require LEVEL --repo DIR
        evidence_hook.py --deactivate --repo DIR
  - Active: `node <repo>/scripts/pre-audit-evidence.mjs validate --manifest F --json --require LEVEL --recompute`
    (no shell, 20s timeout, clean env). Note --recompute rewrites the manifest verdict/candidate (CLI behaviour).
      BLOCKED (CLI exit 1 + JSON status BLOCKED) -> exit 2, short stderr reason (task cannot complete).
      PARTIAL (CLI exit 2 + JSON status PARTIAL) -> exit 0 + {"systemMessage": ...} advisory (never blocks: no loops).
      PASS                                       -> exit 0, silent.
      anything else (crash/timeout/garbage)      -> exit 0 + one-line advisory. Note node itself exits 1 on an
                                                    uncaught exception, so exit 1 alone is NOT trusted as BLOCKED.
  - Exit 2 with a stderr that looks like a missing file is treated by Claude Code as non-blocking, so the BLOCKED
    reason is scrubbed of that phrase.
  - Logs one outcome counter line (no content) to $EVIDENCE_HOOK_LOG (default ~/claude-setup/logs/evidence-hook.log).
  - Env overrides (tests): EVIDENCE_HOOK_NODE_SCRIPT, EVIDENCE_HOOK_NODE_BIN, EVIDENCE_HOOK_TIMEOUT.
Never re-enters (no Stop-style continuation).
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
STATE = os.environ.get("EVIDENCE_HOOK_STATE_DIR") or f"{HOME}/.local/state/agent-quality/active"
LOG = os.environ.get("EVIDENCE_HOOK_LOG") or f"{HOME}/claude-setup/logs/evidence-hook.log"
LEVEL = re.compile(r"[A-Z][A-Z_]*")


def toplevel(start):
    """Nearest ancestor containing `.git` (dir for a clone, file for a worktree); None outside a repo."""
    if not isinstance(start, str) or not start or "\0" in start:
        return None
    d = os.path.realpath(start)
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


def pointer_path(repo):
    return os.path.join(STATE, hashlib.sha1(repo.encode()).hexdigest() + ".json")


def log(outcome):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} outcome={outcome}\n")
    except OSError:
        pass


def advisory(msg):
    return 0, json.dumps({"systemMessage": msg}), ""


def run(payload):
    """Returns (exit_code, stdout, stderr)."""
    repo = toplevel(payload.get("cwd") if isinstance(payload, dict) else None)
    if repo is None:
        return 0, "", ""
    try:
        with open(pointer_path(repo)) as f:
            ptr = json.load(f)
    except FileNotFoundError:
        return 0, "", ""  # the no-op path: nothing active for this repo
    except (OSError, ValueError):
        log("bad_pointer")
        return advisory("evidence-hook: active pointer unreadable; skipped (run --deactivate to clear)")
    manifest, require = (ptr.get("manifest"), ptr.get("require")) if isinstance(ptr, dict) else (None, None)
    if not (isinstance(manifest, str) and os.path.isabs(manifest)
            and isinstance(require, str) and LEVEL.fullmatch(require)):
        log("bad_pointer")
        return advisory("evidence-hook: active pointer malformed; skipped (run --deactivate to clear)")
    script = os.environ.get("EVIDENCE_HOOK_NODE_SCRIPT") or os.path.join(repo, "scripts", "pre-audit-evidence.mjs")
    if not os.path.isfile(script):
        log("no_script")
        return advisory("evidence-hook: evidence CLI not found in repo; check skipped")
    node = os.environ.get("EVIDENCE_HOOK_NODE_BIN") or "node"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": HOME, "LANG": "C.UTF-8"}
    try:
        timeout = float(os.environ.get("EVIDENCE_HOOK_TIMEOUT", "20"))
        p = subprocess.run([node, script, "validate", "--manifest", manifest, "--json", "--require", require,
                            "--recompute"], cwd=repo, env=env, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        log("timeout")
        return advisory("evidence-hook: evidence check timed out; skipped (advisory hook, fail-open)")
    except (OSError, ValueError):
        log("spawn_error")
        return advisory("evidence-hook: could not run evidence CLI; skipped (advisory hook, fail-open)")
    try:
        verdict = json.loads(p.stdout)["verdict"]
        status = verdict["status"]
        reasons = [str(r) for r in verdict.get("reasons", [])]
    except (ValueError, KeyError, TypeError, AttributeError):
        status, reasons = None, []
    if (p.returncode, status) == (0, "PASS"):
        log("pass")
        return 0, "", ""
    if (p.returncode, status) == (1, "BLOCKED"):
        log("blocked")
        text = "; ".join(reasons)[:1500].replace("No such file or directory", "missing path")
        return 2, "", f"Evidence BLOCKED (required {require}): {text}\n"
    if (p.returncode, status) == (2, "PARTIAL"):
        log("partial")
        return advisory(f"Evidence PARTIAL (required {require}); completing anyway. Missing: "
                        + "; ".join(reasons)[:1500])
    log("cli_error")
    return advisory(f"evidence-hook: evidence CLI failed (exit {p.returncode}) or gave unparseable output; "
                    "skipped (advisory hook, fail-open)")


def activate(args):
    repo = toplevel(args.get("--repo"))
    manifest, require = args.get("--manifest"), args.get("--require")
    if not repo:
        return "--repo must be inside a git repository"
    if not (manifest and os.path.isabs(manifest) and os.path.isfile(manifest)):
        return "--manifest must be an existing absolute path"
    if toplevel(os.path.dirname(manifest)):
        return "manifest must be outside every git repository"
    if not (require and LEVEL.fullmatch(require)):
        return "--require must be a ladder level such as LANE_VERIFIED"
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    with open(pointer_path(repo), "w") as f:
        json.dump({"manifest": manifest, "require": require}, f)
    return None


def cli(argv):
    args = {a: argv[i + 1] if i + 1 < len(argv) else None for i, a in enumerate(argv) if a.startswith("--")}
    if "--activate" in args:
        err = activate(args)
    elif "--deactivate" in args:
        repo = toplevel(args.get("--repo"))
        err = None if repo else "--repo must be inside a git repository"
        if repo:
            try:
                os.unlink(pointer_path(repo))
            except FileNotFoundError:
                pass
    else:
        err = "usage: --activate --manifest F --require LEVEL --repo DIR | --deactivate --repo DIR"
    if err:
        print(err, file=sys.stderr)
        return 2
    return 0


def main():
    if len(sys.argv) > 1:
        return cli(sys.argv[1:])
    try:
        payload = json.load(sys.stdin)
        code, out, err = run(payload)
    except Exception:  # advisory hook: never block on its own bug
        log("hook_error")
        code, out, err = advisory("evidence-hook: internal error; skipped (advisory hook, fail-open)")
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return code


if __name__ == "__main__":
    sys.exit(main())
