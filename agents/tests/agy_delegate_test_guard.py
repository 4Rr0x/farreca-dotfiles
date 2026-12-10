"""Module-level guard: delegate test suites must never touch the real telemetry event log."""
import os
import pwd
from pathlib import Path


def real_log() -> Path:
    # AGY_TEST_GUARD_LOG exists only so the guard itself can be mutation-tested without touching the real log.
    override = os.environ.get("AGY_TEST_GUARD_LOG")
    return Path(override) if override else Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local/state/agy-delegate/events.jsonl"


def state() -> tuple | None:
    try:
        st = real_log().lstat()
    except FileNotFoundError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def runs_state() -> frozenset[str]:
    """Run records live beside the event log; the suites must never add any there."""
    try:
        return frozenset(p.name for p in (real_log().parent / "runs").iterdir())
    except FileNotFoundError:
        return frozenset()


def assert_untouched(before: tuple | None) -> None:
    after = state()
    if after != before:
        raise AssertionError(f"test suite modified the real delegate event log {real_log()}: {before} -> {after}")
