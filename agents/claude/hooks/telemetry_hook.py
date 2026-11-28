#!/usr/bin/python3 -I
"""Claude Code passive telemetry lifecycle hook (zero LLM calls, zero stdout, fail-open).

Records allowlisted metadata only for:
SessionStart, UserPromptSubmit, SubagentStart, SubagentStop, PostToolUse, Stop, SessionEnd.

Invariants:
- Never modifies tool inputs or returns additional model context (stdout always empty).
- Always exits 0, even on malformed stdin, missing directories, or permission errors.
- Never persists prompts, assistant responses, tool_input, tool_response, or secrets.
- On SessionEnd, triggers a detached incremental `harness2 telemetry sync` without blocking.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

MAX_LOG_BYTES = 10 * 1024 * 1024
NESTED_PREFIXES = ("toolu_cc_", "repl_")


def _state_dir() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
    return base / "harness2"


def _log_path() -> Path:
    override = os.environ.get("HARNESS2_TELEMETRY_HOOK_LOG", "").strip()
    if override:
        return Path(override).expanduser()
    return _state_dir() / "hook_events.jsonl"


def _hash16(val: str | None) -> str | None:
    if not val:
        return None
    return hashlib.sha256(val.encode("utf-8", errors="replace")).hexdigest()[:16]


def _project_id(cwd: str | None) -> str | None:
    if not cwd or not isinstance(cwd, str):
        return None
    name = Path(cwd.rstrip("/")).name
    return name[:80] if name else "root"


def _rotate_if_needed(path: Path) -> None:
    try:
        if path.is_file() and path.stat().st_size >= MAX_LOG_BYTES:
            rotated = path.with_name(path.name + ".1")
            os.replace(path, rotated)
    except OSError:
        pass


def _find_harness2_bin() -> str | None:
    candidates = [
        os.environ.get("HARNESS2_BIN", "").strip(),
        shutil.which("harness2"),
        os.path.expanduser("~/.local/bin/harness2"),
        os.path.expanduser("~/harness2-cli/.venv/bin/harness2"),
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _spawn_async_sync(session_id: str | None) -> None:
    if os.environ.get("HARNESS2_TELEMETRY_AUTO_SYNC") == "0":
        return
    h2 = _find_harness2_bin()
    if not h2:
        return
    cmd = [h2, "--quiet", "telemetry", "sync", "--platform", "claude"]
    if session_id:
        cmd.extend(["--session-id", session_id])
    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        pass


def main() -> int:
    if os.environ.get("HARNESS2_TELEMETRY_ENABLED") == "0":
        return 0
    t0 = time.monotonic()
    try:
        raw = sys.stdin.read()
        if not raw or not raw.strip():
            return 0
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return 0

        event_name = payload.get("hook_event_name")
        if not isinstance(event_name, str) or not event_name.strip():
            return 0

        session_id = payload.get("session_id")
        if not isinstance(session_id, str):
            session_id = None
        agent_id = payload.get("agent_id")
        if not isinstance(agent_id, str):
            agent_id = None
        agent_type = payload.get("agent_type")
        if not isinstance(agent_type, str):
            agent_type = None
        tool_name = payload.get("tool_name")
        if not isinstance(tool_name, str):
            tool_name = None
        tool_use_id = payload.get("tool_use_id")
        if not isinstance(tool_use_id, str):
            tool_use_id = None
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
        perm = payload.get("permission_mode") if isinstance(payload.get("permission_mode"), str) else None
        reason = payload.get("reason") if isinstance(payload.get("reason"), str) else None
        stop_active = payload.get("stop_hook_active")
        if not isinstance(stop_active, bool):
            stop_active = None

        ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        latency_ms = round((time.monotonic() - t0) * 1000.0, 3)

        uid_seed = f"{ts}|{event_name}|{session_id or ''}|{agent_id or ''}|{tool_use_id or ''}|{os.getpid()}"
        event_uid = hashlib.sha256(uid_seed.encode("utf-8")).hexdigest()[:32]

        record = {
            "event_uid": event_uid,
            "ts": ts,
            "platform": "claude",
            "hook_event_name": event_name[:64],
            "session_id": session_id[:128] if session_id else None,
            "parent_session_id": session_id[:128] if (session_id and agent_id) else None,
            "agent_id": agent_id[:128] if agent_id else None,
            "agent_type": agent_type[:64] if agent_type else None,
            "tool_name": tool_name[:80] if tool_name else None,
            "tool_use_id": tool_use_id[:128] if tool_use_id else None,
            "is_nested": bool(tool_use_id and tool_use_id.startswith(NESTED_PREFIXES)),
            "permission_mode": perm[:32] if perm else None,
            "project_id": _project_id(cwd),
            "cwd_hash": _hash16(cwd),
            "decision": None,
            "outcome": "observed",
            "reason_code": reason[:64] if reason else None,
            "stop_hook_active": stop_active,
            "latency_ms": latency_ms,
        }

        log_path = _log_path()
        log_dir = log_path.parent
        log_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(log_dir, 0o700)
        except OSError:
            pass
        _rotate_if_needed(log_path)

        line = (json.dumps(record, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)

        if event_name == "SessionEnd":
            _spawn_async_sync(session_id)
    except Exception:
        # Telemetry must NEVER block or fail agent execution.
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
