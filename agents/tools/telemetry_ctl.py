#!/usr/bin/env python3
"""Manage Harness2 passive telemetry hooks, health checks, and optional systemd user timer.

Dry-run by default for mutations (--apply required to modify settings or systemd units).
Preserves all existing enforcement hooks, permissions, plugins, and settings.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

TELEMETRY_HOOK_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "SubagentStart",
    "SubagentStop",
    "PostToolUse",
    "Stop",
    "SessionEnd",
)

SYSTEMD_SERVICE_NAME = "harness2-telemetry-sync.service"
SYSTEMD_TIMER_NAME = "harness2-telemetry-sync.timer"


def _claude_settings_path(home: Path) -> Path:
    return home / ".claude" / "settings.json"


def _telemetry_hook_cmd(home: Path) -> str:
    return f"/usr/bin/python3 -I {home}/.claude/hooks/telemetry_hook.py"


def _is_telemetry_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    hooks = entry.get("hooks")
    if not isinstance(hooks, list):
        return False
    return any(
        isinstance(h, dict) and "telemetry_hook.py" in str(h.get("command") or "")
        for h in hooks
    )


def _atomic_write_json(path: Path, data: dict[str, Any], mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as tf:
            tmp_name = tf.name
            tf.write(payload)
            tf.flush()
            os.fsync(tf.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _backup_file(path: Path, home: Path) -> str | None:
    if not path.is_file():
        return None
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    rel = os.path.relpath(path, home)
    bpath = home / ".dotfiles-backup" / ts / "telemetry" / rel
    bpath.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, bpath)
    return str(bpath)


def _update_claude_hooks(
    settings_path: Path, home: Path, *, enable: bool, apply: bool
) -> dict[str, Any]:
    if not settings_path.is_file():
        return {"ok": False, "error": f"{settings_path} does not exist"}
    before_bytes = settings_path.read_bytes()
    before_sha = hashlib.sha256(before_bytes).hexdigest()
    data = json.loads(before_bytes.decode("utf-8"))
    if not isinstance(data, dict):
        return {"ok": False, "error": f"{settings_path} is not a JSON object"}

    updated = copy.deepcopy(data)
    hooks_cfg = updated.setdefault("hooks", {})
    cmd = _telemetry_hook_cmd(home)

    for ev in TELEMETRY_HOOK_EVENTS:
        entries = list(hooks_cfg.get(ev) or [])
        cleaned = [e for e in entries if not _is_telemetry_entry(e)]
        if enable:
            cleaned.append(
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": cmd,
                            "timeout": 5,
                        }
                    ]
                }
            )
        if cleaned:
            hooks_cfg[ev] = cleaned
        else:
            hooks_cfg.pop(ev, None)

    changed = updated != data
    result: dict[str, Any] = {
        "ok": True,
        "action": "enable" if enable else "disable",
        "apply": apply,
        "changed": changed,
        "settings_path": str(settings_path),
        "before_sha256": before_sha,
        "backup_path": None,
        "after_sha256": before_sha,
    }
    if changed and apply:
        result["backup_path"] = _backup_file(settings_path, home)
        _atomic_write_json(settings_path, updated, mode=0o600)
        result["after_sha256"] = hashlib.sha256(settings_path.read_bytes()).hexdigest()
    return result


def _status(home: Path) -> dict[str, Any]:
    settings_path = _claude_settings_path(home)
    hook_script = home / ".claude" / "hooks" / "telemetry_hook.py"
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or (home / ".local" / "state")) / "harness2"
    db_path = state_dir / "telemetry.db"
    hook_log = state_dir / "hook_events.jsonl"

    wired_events: list[str] = []
    if settings_path.is_file():
        try:
            cfg = json.loads(settings_path.read_text(encoding="utf-8"))
            hooks_cfg = cfg.get("hooks") or {}
            for ev in TELEMETRY_HOOK_EVENTS:
                if any(_is_telemetry_entry(e) for e in hooks_cfg.get(ev) or []):
                    wired_events.append(ev)
        except (OSError, ValueError):
            pass

    timer_path = home / ".config" / "systemd" / "user" / SYSTEMD_TIMER_NAME
    return {
        "hook_script_installed": hook_script.is_file(),
        "hook_script_executable": hook_script.is_file() and os.access(hook_script, os.X_OK),
        "claude_wired_events": wired_events,
        "claude_all_events_wired": set(wired_events) == set(TELEMETRY_HOOK_EVENTS),
        "db_exists": db_path.is_file(),
        "db_size_bytes": db_path.stat().st_size if db_path.is_file() else 0,
        "hook_log_exists": hook_log.is_file(),
        "hook_log_bytes": hook_log.stat().st_size if hook_log.is_file() else 0,
        "systemd_timer_installed": timer_path.is_file(),
        "wsl2_systemd": Path("/etc/wsl.conf").is_file()
        and "systemd=true" in Path("/etc/wsl.conf").read_text(encoding="utf-8", errors="ignore"),
    }


def _delegation_log_path(home: Path) -> Path:
    return home / ".local" / "state" / "agy-delegate" / "events.jsonl"


def _ensure_delegation_log(path: Path) -> None:
    """Create the private delegate event log if missing; never truncate, never follow symlinks."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(dfd, 0o700)
        # O_NONBLOCK: a FIFO at the log path must fail fast, not hang the installer
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dfd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1:
                raise OSError("event log is not a private regular file")
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def _install_timer(home: Path, *, apply: bool) -> dict[str, Any]:
    unit_dir = home / ".config" / "systemd" / "user"
    svc_path = unit_dir / SYSTEMD_SERVICE_NAME
    tmr_path = unit_dir / SYSTEMD_TIMER_NAME
    h2_bin = shutil.which("harness2") or str(home / ".local" / "bin" / "harness2")
    svc_content = (
        "[Unit]\n"
        "Description=Harness2 passive local telemetry incremental sync\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={h2_bin} --quiet telemetry sync --delegation-events {_delegation_log_path(home)}\n"
        "Nice=15\n"
    )
    tmr_content = (
        "[Unit]\n"
        "Description=Periodic Harness2 passive telemetry sync (Codex/AGY/Claude)\n\n"
        "[Timer]\n"
        "OnBootSec=2min\n"
        "OnUnitActiveSec=15min\n"
        "Persistent=true\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    if not apply:
        return {"ok": True, "apply": False, "service_path": str(svc_path), "timer_path": str(tmr_path)}
    try:
        _ensure_delegation_log(_delegation_log_path(home))
    except OSError as exc:
        return {"ok": False, "error": f"delegation event log not usable: {exc}"}
    unit_dir.mkdir(parents=True, exist_ok=True)
    svc_path.write_text(svc_content, encoding="utf-8")
    tmr_path.write_text(tmr_content, encoding="utf-8")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False, capture_output=True)
    subprocess.run(
        ["systemctl", "--user", "enable", "--now", SYSTEMD_TIMER_NAME],
        check=False,
        capture_output=True,
    )
    return {"ok": True, "apply": True, "service_path": str(svc_path), "timer_path": str(tmr_path)}


def _remove_timer(home: Path, *, apply: bool) -> dict[str, Any]:
    unit_dir = home / ".config" / "systemd" / "user"
    svc_path = unit_dir / SYSTEMD_SERVICE_NAME
    tmr_path = unit_dir / SYSTEMD_TIMER_NAME
    if not apply:
        return {"ok": True, "apply": False, "service_path": str(svc_path), "timer_path": str(tmr_path)}
    subprocess.run(
        ["systemctl", "--user", "disable", "--now", SYSTEMD_TIMER_NAME],
        check=False,
        capture_output=True,
    )
    svc_path.unlink(missing_ok=True)
    tmr_path.unlink(missing_ok=True)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False, capture_output=True)
    return {"ok": True, "apply": True, "removed": True}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--home", default=str(Path.home()), help="override $HOME for sandbox testing")
    ap.add_argument("--json", action="store_true", help="JSON output")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="check passive telemetry installation and wiring")
    en = sub.add_parser("enable", help="wire Claude passive telemetry hooks (dry-run default)")
    en.add_argument("--apply", action="store_true")
    dis = sub.add_parser("disable", help="remove Claude passive telemetry hooks (dry-run default)")
    dis.add_argument("--apply", action="store_true")
    it = sub.add_parser("install-timer", help="install optional systemd user sync timer")
    it.add_argument("--apply", action="store_true")
    rt = sub.add_parser("remove-timer", help="remove optional systemd user sync timer")
    rt.add_argument("--apply", action="store_true")

    args = ap.parse_args(argv)
    home = Path(args.home).expanduser().resolve()
    if args.cmd == "status":
        res = _status(home)
    elif args.cmd == "enable":
        res = _update_claude_hooks(_claude_settings_path(home), home, enable=True, apply=args.apply)
    elif args.cmd == "disable":
        res = _update_claude_hooks(_claude_settings_path(home), home, enable=False, apply=args.apply)
    elif args.cmd == "install-timer":
        res = _install_timer(home, apply=args.apply)
    else:
        res = _remove_timer(home, apply=args.apply)

    if args.json:
        print(json.dumps(res, indent=2))
    else:
        for k, v in res.items():
            print(f"{k}: {v}")
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
