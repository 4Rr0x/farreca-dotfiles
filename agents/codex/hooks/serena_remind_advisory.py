#!/usr/bin/env python3
"""Codex PreToolUse wrapper: turns serena-hooks remind 'deny' into advisory context.

Never blocks: any failure -> exit 0, no output. Logs only an outcome counter.
"""
import json, os, subprocess, sys, time

BIN = os.environ.get("SERENA_HOOKS_BIN", os.path.expanduser("~/.local/bin/serena-hooks"))
LOG = os.environ.get("SERENA_REMIND_LOG", os.path.expanduser("~/.codex/log/codex-remind.log"))


def log(outcome):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} outcome={outcome}\n")
    except OSError:
        pass


def main():
    data = sys.stdin.buffer.read()
    try:
        p = subprocess.run([BIN, "remind", "--client=codex"], input=data,
                           capture_output=True, timeout=10)
    except (subprocess.TimeoutExpired, OSError):
        log("error_or_timeout")
        return 0
    if p.returncode != 0:
        log("nonzero_exit")
        return 0
    out = p.stdout.strip()
    if not out:
        log("empty")
        return 0
    try:
        obj = json.loads(out)
        hso = obj["hookSpecificOutput"]
        deny = hso.get("permissionDecision") == "deny"
    except (ValueError, KeyError, TypeError, AttributeError):
        # non-JSON or unexpected shape: pass through only if valid JSON, else stay silent
        try:
            json.loads(out)
        except ValueError:
            log("invalid_json")
            return 0
        sys.stdout.buffer.write(p.stdout)
        log("passthrough")
        return 0
    if deny and "Too many consecutive" in str(hso.get("permissionDecisionReason", "")):
        reason = str(hso["permissionDecisionReason"])
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "additionalContext": "Advisory: " + reason}}))
        log("deny_to_advisory")
        return 0
    sys.stdout.buffer.write(p.stdout)
    log("passthrough")
    return 0


if __name__ == "__main__":
    sys.exit(main())
