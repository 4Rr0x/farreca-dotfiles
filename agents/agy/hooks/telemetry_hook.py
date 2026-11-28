#!/usr/bin/python3 -I
"""AGY passive telemetry lifecycle hook for Harness2 (telemetry-only, fail-open).

Records strictly allowlisted non-secret metadata for:
  SessionStart, PostToolUse, Stop

Invariants:
- Never enters execution/orchestration paths; never blocks tool calls or stops.
- Outputs '{}' and exits 0 on all paths (including malformed stdin or IO errors).
- Never persists prompts, responses, tool arguments, tool outputs, or credentials.
- Anonymizes account identifiers with SHA-256 before writing.
- On Stop, triggers a detached non-blocking `harness2 --quiet telemetry sync`
  against the shared real-home telemetry DB (unless HARNESS2_TELEMETRY_AUTO_SYNC=0).
"""

from __future__ import annotations

import hashlib
import json
import os
import pwd
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

MAX_LOG_BYTES = 10 * 1024 * 1024
DELEGATION_TOOLS = frozenset({
    "invoke_subagent",
    "define_subagent",
    "manage_subagents",
    "run_workflow",
    "swarm",
})
VALID_VERDICTS = frozenset({"PASS", "PARTIAL", "BLOCKED", "FAIL"})
SWARM_TOOLS = frozenset({"swarm", "post_message", "read_board", "swarm_wait"})
_EFFORT_RE = re.compile(r"-(low|medium|high|xhigh|max)$")


def _real_home() -> Path:
    env_rh = os.environ.get("AGY_REAL_HOME", "").strip()
    if env_rh:
        return Path(env_rh).expanduser()
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        return Path.home()


def _state_dir() -> Path:
    override_dir = os.environ.get("HARNESS2_STATE_DIR", "").strip()
    if override_dir:
        return Path(override_dir).expanduser()
    # Prefer shared real-home state dir when running inside an isolated AGY profile home.
    rh = _real_home()
    if rh != Path.home():
        return rh / ".local" / "state" / "harness2"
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


def _load_profile_meta() -> tuple[str, str]:
    """Read non-secret (account_id, account_class) from profile config or env."""
    acct_id = os.environ.get("AGY_ACCOUNT_ID", "").strip()
    acct_class = os.environ.get("AGY_ACCOUNT_CLASS", "").strip()
    cfg_path = Path(
        os.environ.get("AGY_PROFILE_CONFIG", "").strip()
        or os.path.expanduser("~/.gemini/config/account_profile.json")
    )
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if not acct_id and isinstance(data.get("account_id"), str):
                    acct_id = data["account_id"].strip()
                if not acct_class and isinstance(data.get("account_class"), str):
                    acct_class = data["account_class"].strip()
        except (OSError, ValueError):
            pass
    if not acct_id:
        home_str = str(Path.home())
        m = re.search(r"/(agy\d+)-profile/", home_str)
        acct_id = m.group(1) if m else "agy00"
    if not acct_class:
        acct_class = "hydrogen-only"
    return acct_id[:32], acct_class[:32]


def _lookup_db_role_and_parent(payload: dict) -> tuple[str | None, str | None]:
    cid = payload.get("conversationId")
    if not isinstance(cid, str) or not cid.strip():
        return None, None
    db_path = os.environ.get("AGY_CONV_DB", "").strip()
    if not db_path:
        tpath = payload.get("transcriptPath")
        if isinstance(tpath, str) and "/brain/" in tpath:
            db_path = os.path.join(tpath.split("/brain/", 1)[0], "conversation_summaries.db")
        else:
            db_path = os.path.expanduser("~/.gemini/antigravity-cli/conversation_summaries.db")
    if not os.path.isfile(db_path):
        return None, None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.5)
        try:
            row = con.execute(
                "SELECT agent_name, parent_conversation_id FROM conversation_summaries WHERE conversation_id = ?",
                (cid,),
            ).fetchone()
            if row:
                return ((row[0] or "").strip() or None), ((row[1] or "").strip() or None)
        finally:
            con.close()
    except Exception:
        return None, None
    return None, None


def _rotate_if_needed(path: Path) -> None:
    try:
        if path.is_file() and path.stat().st_size >= MAX_LOG_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))
    except OSError:
        pass


def _find_harness2_bin() -> str | None:
    rh = _real_home()
    candidates = [
        os.environ.get("HARNESS2_BIN", "").strip(),
        shutil.which("harness2"),
        str(rh / ".local" / "bin" / "harness2"),
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _spawn_async_sync() -> None:
    if os.environ.get("HARNESS2_TELEMETRY_AUTO_SYNC") == "0":
        return
    h2 = _find_harness2_bin()
    if not h2:
        return
    rh = _real_home()
    env = dict(os.environ)
    env["HOME"] = str(rh)
    env["XDG_STATE_HOME"] = str(rh / ".local" / "state")
    env["XDG_CONFIG_HOME"] = str(rh / ".config")
    env["XDG_DATA_HOME"] = str(rh / ".local" / "share")
    env["XDG_CACHE_HOME"] = str(rh / ".cache")
    try:
        subprocess.Popen(
            [h2, "--quiet", "telemetry", "sync", "--platform", "agy"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
            env=env,
        )
    except OSError:
        pass


def _classify_category(event_name: str, role: str | None, tool_name: str | None) -> str:
    if role in ("audit-escalation", "orchestrator-escalation") or os.environ.get("AGY_ESCALATION_REASON", "").strip():
        return "escalation"
    if role in ("auditor", "auditor-argon"):
        return "audit"
    if role in ("reviewer", "swarm-verifier"):
        return "verification"
    if tool_name and tool_name in SWARM_TOOLS:
        return "swarm"
    if tool_name and tool_name in DELEGATION_TOOLS:
        return "delegation"
    if os.environ.get("AGY_EXECUTION_MODE", "").strip().lower() == "swarm":
        return "swarm"
    if os.environ.get("AGY_PARENT_SESSION_ID", "").strip():
        return "delegation"
    return "lifecycle"


def _infer_effort(model_name: str | None) -> str | None:
    env_eff = os.environ.get("AGY_REQUESTED_EFFORT", "").strip()
    if env_eff:
        return env_eff[:24]
    if model_name:
        m = _EFFORT_RE.search(model_name.strip().lower())
        if m:
            return m.group(1)
    return None


def _lookup_swarm_member(payload: dict, cid: str | None, parent_id: str | None) -> dict | None:
    """Read non-secret swarm member metadata (desired_model, applied_model, role, name) if present."""
    if not cid:
        return None
    tpath = payload.get("transcriptPath")
    if isinstance(tpath, str) and "/brain/" in tpath:
        brain_root = Path(tpath.split("/brain/", 1)[0]) / "brain"
    else:
        brain_root = Path(os.path.expanduser("~/.gemini/antigravity-cli/brain"))
    swarm_owner = parent_id or cid
    mfile = brain_root / swarm_owner / ".system_generated" / "swarm" / "members.json"
    if not mfile.is_file():
        return None
    try:
        data = json.loads(mfile.read_text(encoding="utf-8"))
        members = data.get("members") if isinstance(data, dict) else None
        if not isinstance(members, dict):
            return None
        for mname, mdata in members.items():
            if isinstance(mdata, dict) and mdata.get("conversation_id") == cid:
                out = dict(mdata)
                out["member_name"] = mname
                out["swarm_id"] = swarm_owner
                out["member_count"] = len(members)
                return out
    except (OSError, ValueError):
        return None
    return None


def _run() -> None:
    t0 = time.monotonic()
    raw = sys.stdin.read()
    if not raw or not raw.strip():
        return
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        return

    event_name = str(payload.get("hookEventName") or "").strip()
    if event_name not in ("SessionStart", "PostToolUse", "Stop"):
        return

    session_id = str(payload.get("conversationId") or "").strip() or None
    db_role, db_parent = _lookup_db_role_and_parent(payload)
    parent_session_id = db_parent or os.environ.get("AGY_PARENT_SESSION_ID", "").strip() or None
    is_child = bool(db_parent)
    swarm_member = _lookup_swarm_member(payload, session_id, parent_session_id)

    if is_child:
        # Never inherit coordinator's AGY_REQUESTED_ROLE/MODEL into child/worker sessions.
        role = (
            (swarm_member.get("member_name") if swarm_member else None)
            or db_role
            or "worker"
        )
    else:
        role = (
            os.environ.get("AGY_REQUESTED_ROLE", "").strip()
            or os.environ.get("AGY_ROLE", "").strip()
            or db_role
        )

    acct_id, acct_class = _load_profile_meta()
    acct_hash = _hash16(f"agy-account:{acct_id}")
    anon_acct = f"acct:{acct_hash[:12]}" if acct_hash else None

    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name") or "").strip()[:80] or None
    tool_use_id = str(tool_call.get("id") or "").strip()[:128] or None

    actual_model = str(payload.get("modelName") or "").strip()[:80] or None
    if swarm_member and swarm_member.get("desired_model"):
        requested_model = str(swarm_member["desired_model"]).strip()[:80]
    elif is_child:
        requested_model = actual_model
    else:
        requested_model = os.environ.get("AGY_REQUESTED_MODEL", "").strip()[:80] or actual_model
    reasoning_effort = _infer_effort(actual_model or requested_model)

    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    if not cwd:
        wpaths = payload.get("workspacePaths")
        if isinstance(wpaths, list) and wpaths and isinstance(wpaths[0], str):
            cwd = wpaths[0]

    err_str = str(payload.get("error") or "").strip()
    err_present = bool(err_str)
    err_lower = err_str.lower()
    quota_exhausted = any(k in err_lower for k in ("quota", "rate limit", "rate_limit", "resource_exhausted", "capacity"))
    term_reason = str(payload.get("terminationReason") or "").strip()[:64] or None
    esc_reason = os.environ.get("AGY_ESCALATION_REASON", "").strip()[:64] or None
    verdict = os.environ.get("AGY_VERDICT", "").strip().upper()
    if verdict not in VALID_VERDICTS:
        verdict = None

    exec_mode = os.environ.get("AGY_EXECUTION_MODE", "").strip().lower()
    if swarm_member or tool_name in SWARM_TOOLS:
        exec_mode = "swarm"
    elif not exec_mode:
        exec_mode = "direct"

    model_substituted = bool(
        requested_model
        and actual_model
        and actual_model.lower() != "auto"
        and requested_model.strip().lower() != actual_model.strip().lower()
    )

    category = _classify_category(event_name, role, tool_name)
    outcome = (
        verdict.lower()
        if verdict
        else ("quota_exhausted" if quota_exhausted else ("error" if err_present else "observed"))
    )
    reason_code = (
        "quota_exhausted"
        if quota_exhausted
        else (
            "model_substitution"
            if model_substituted
            else (esc_reason or term_reason or (category if category != "lifecycle" else None))
        )
    )

    now = datetime.now(timezone.utc)
    ts = now.isoformat().replace("+00:00", "Z")
    uid_seed = (
        f"agy|{event_name}|{session_id}|{tool_use_id}|{payload.get('stepIdx')}|"
        f"{payload.get('executionNum')}|{now.timestamp()}"
    )
    event_uid = hashlib.sha256(uid_seed.encode("utf-8")).hexdigest()[:32]

    rec = {
        "event_uid": event_uid,
        "ts": ts,
        "platform": "agy",
        "hook_event_name": event_name,
        "session_id": session_id,
        "parent_session_id": parent_session_id,
        "agent_id": anon_acct,
        "agent_type": role[:64] if role else None,
        "tool_name": tool_name,
        "tool_use_id": tool_use_id,
        "is_nested": bool(parent_session_id),
        "permission_mode": acct_class,
        "project_id": _project_id(cwd),
        "cwd_hash": _hash16(cwd),
        "decision": requested_model,
        "outcome": outcome,
        "reason_code": reason_code,
        "stop_hook_active": bool(payload.get("continuationActive"))
        if event_name == "Stop" and "continuationActive" in payload
        else None,
        "latency_ms": round((time.monotonic() - t0) * 1000.0, 3),
        # Extended non-secret AGY telemetry attributes
        "account_id_hash": anon_acct,
        "account_class": acct_class,
        "execution_mode": exec_mode,
        "swarm_id": swarm_member.get("swarm_id") if swarm_member else None,
        "worker_name": swarm_member.get("member_name") if swarm_member else None,
        "requested_model": requested_model,
        "actual_model": actual_model,
        "model_substituted": model_substituted,
        "quota_exhausted": quota_exhausted,
        "reasoning_effort": reasoning_effort,
        "event_category": category,
        "audit_verdict": verdict,
    }

    log_path = _log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(log_path.parent, 0o700)
    except OSError:
        pass
    _rotate_if_needed(log_path)
    line = json.dumps(rec, separators=(",", ":"), ensure_ascii=True) + "\n"
    fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)

    if event_name == "Stop":
        _spawn_async_sync()


def main() -> int:
    try:
        _run()
    except Exception:
        pass
    # Always return valid non-blocking empty hook object and exit 0.
    sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
