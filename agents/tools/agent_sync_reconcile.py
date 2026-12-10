#!/usr/bin/env python3
"""Build and verify a deterministic Agent Hub preview in an authorized staging directory."""

from __future__ import annotations

import argparse
import ast
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import json
import math
import os
import pwd
import re
import secrets
import shutil
import signal
import stat
import sys
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any, Callable, NamedTuple

ROOT = Path(__file__).resolve().parents[2]
AGENTS_ROOT = ROOT / "agents"
VENDOR_ROOT = AGENTS_ROOT / "vendor" / "agent-sync"
sys.dont_write_bytecode = True
if str(VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(VENDOR_ROOT))

FINAL_NAME = "agent-sync-candidate"
LOCK_NAME = ".agent-sync.lock"
MARKER_NAME = ".agent-sync-stage"
MARKER_HEADER = "agent-sync-stage-v1"
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_CONFIG_BYTES = 4 * 1024 * 1024
MAX_TREE_BYTES = 16 * 1024 * 1024
MAX_TREE_ENTRIES = 64
MAX_TREE_DEPTH = 8
MAX_DEPTH = 64
MAX_CANDIDATE_RECORDS = 32  # per profile in report.json; every entry is still evaluated
SHA256 = re.compile(r"[a-f0-9]{64}")
DEFAULT_PROJECTION = "agents/agent-sync/projection.json"
# SHA-256 of the canonical JSON of the whole projection; any change to a key or row is fatal.
PROJECTION_SHA256 = "b5955f085230ed804632926cab7d9dacee48c286888477996b776aaf726845e5"
MANIFEST_PATH = ".config/agent-quality/dotfiles_manifest.json"
# 1 is what safe_installer.py wrote before it recorded ownership; 2 may still carry such rows.
MANIFEST_VERSIONS = (1, 2)
ALWAYS_ACTIONABLE = ("divergent", "unexpected-provider", "invalid-entry")
STATE_PRIORITY = ("invalid-entry", "unmanaged", "unexpected-provider", "divergent", "matching", "disabled")
TARGETS = ("codex", "claude", "gemini")
TARGET_BY_KIND = {"codex": "codex", "claude": "claude", "claude-mcp": "claude", "agy": "gemini"}


class AgyProfile(NamedTuple):
    name: str
    prefix: str  # profile home relative to the observed home
    account_class: str
    isolated: bool
    wrappers: tuple[str, ...]  # under <observed home>/.local/bin; dotfiles does not manage their contents


# Both are mandatory; no host policy makes one optional.
AGY_PROFILES = (
    AgyProfile("agy00", "", "hydrogen-only", False, ()),
    AgyProfile("agy01", ".local/share/agy01-profile/home/", "full-gemini-4", True, ("agy01", "agy01-role", "agy01-swarm")),
)
# What agy-profile-link links into an isolated profile; the optional ones only when agy00 has the source.
AGY_CONFIG_LINKS = ("agents", "hooks", "hooks.json", "bin")
AGY_QUALITY_LINKS = ("engineering-policy.md", "rollback-policy.md", "tools")
AGY_OPTIONAL_LINKS = ("failure-patterns.md", "skills_registry.json")
AGY_MANAGED_ROOTS = (".gemini/config/", ".config/agent-quality/")
# A shortened installer table must not silently check less.
AGY_ESSENTIAL_FILES = frozenset({
    ".gemini/config/bin/agy-role", ".gemini/config/bin/agy-swarm", ".gemini/config/bin/agy-profile-link",
    ".gemini/config/hooks.json", ".gemini/config/hooks/readonly_guard.py",
    ".config/agent-quality/engineering-policy.md", ".config/agent-quality/rollback-policy.md",
})
# A bounded indicator check, not proof of subscription routing. Keys compare without case, "_" or "-".
PAID_API_KEYS = frozenset(name.lower().replace("_", "") for name in (
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_APPLICATION_CREDENTIALS",
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
))
# Generic, so an unrelated MCP server may carry its own: not a model paid-API fallback.
GENERIC_API_KEY = "apikey"
REQUIRED_PROFILES = ("codex", *(profile.name for profile in AGY_PROFILES))
AGY_NOT_COVERED = ("authentication", "model-availability", "subscription-routing", "account-routing")
ENV_CONFIG_ROOTS = (
    "CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
)
HANDLED_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC


class ReconcileError(Exception):
    """A failure whose only public detail is a fixed code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Interrupted(BaseException):
    pass


class _Usage(Exception):
    pass


# --- signals -----------------------------------------------------------------

_signals_installed = False


def _quiet_signals() -> None:
    """After the first handled signal, or once cleanup/commit starts, nothing may interrupt."""
    if _signals_installed:
        for number in HANDLED_SIGNALS:
            signal.signal(number, signal.SIG_IGN)


def _on_signal(_number: int, _frame: Any) -> None:
    _quiet_signals()
    raise _Interrupted


@contextlib.contextmanager
def _signal_scope():
    global _signals_installed
    previous = {number: signal.signal(number, _on_signal) for number in HANDLED_SIGNALS}
    _signals_installed = True
    try:
        yield
    finally:
        _signals_installed = False
        for number, handler in previous.items():
            signal.signal(number, handler)


@contextlib.contextmanager
def _signals_deferred():
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, HANDLED_SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


# --- filesystem primitives ---------------------------------------------------

def _ident(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _owned(info: os.stat_result) -> bool:
    return info.st_uid == os.geteuid()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _safe_rel(value: Any) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ReconcileError("invalid-path")
    if value.startswith("/") or any(part in ("", ".", "..") for part in value.split("/")):
        raise ReconcileError("invalid-path")
    return PurePosixPath(value)


def _open_absolute_dir(path: Path) -> int:
    """Open an absolute directory refusing a symlink in any component."""
    descriptor = os.open(path.anchor, DIR_FLAGS)
    try:
        for part in path.parts[1:]:
            child = os.open(part, DIR_FLAGS, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _read_bounded(descriptor: int, limit: int) -> bytes:
    chunks = []
    remaining = limit + 1
    while remaining:
        chunk = os.read(descriptor, min(65536, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class Input(NamedTuple):
    state: str
    raw: bytes | None = None
    evidence: tuple = ()


def _evidence(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink)


def _stat_evidence(info: os.stat_result) -> tuple:
    return (*_evidence(info), info.st_size, info.st_mtime_ns)


def _read_leaf(directory: int, name: str, limit: int | None) -> Input:
    try:
        listed = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return Input("missing")
    except OSError:
        return Input("unreadable")
    seen = _stat_evidence(listed)
    if stat.S_ISLNK(listed.st_mode):
        try:
            return Input("symlink", None, (*seen, os.readlink(name, dir_fd=directory)))
        except OSError:
            return Input("changed-during-read", None, seen)
    if stat.S_ISDIR(listed.st_mode):
        # Identity, type/mode and owner only: a running CLI creating files inside must not look like a change.
        return Input("not-regular", None, (listed.st_dev, listed.st_ino, listed.st_mode, listed.st_uid))
    if not stat.S_ISREG(listed.st_mode):
        return Input("not-regular", None, seen)
    if listed.st_nlink != 1:
        return Input("hardlinked", None, seen)
    if not _owned(listed):
        return Input("foreign-owner", None, seen)
    if limit is None:  # stat-only probe: the contents are never opened
        return Input("ok", None, seen)
    if listed.st_size > limit:
        return Input("oversize", None, seen)
    try:
        descriptor = os.open(name, FILE_FLAGS, dir_fd=directory)
    except OSError as exc:
        gone = exc.errno in (errno.ENOENT, errno.ELOOP)
        return Input("changed-during-read" if gone else "unreadable", None, seen)
    try:
        before = os.fstat(descriptor)
        if _ident(before) != _ident(listed) or not stat.S_ISREG(before.st_mode):
            return Input("changed-during-read", None, seen)
        raw = _read_bounded(descriptor, limit)
        after = os.fstat(descriptor)
    except OSError:
        return Input("unreadable", None, seen)
    finally:
        os.close(descriptor)
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_size, after.st_mtime_ns, after.st_ctime_ns
    ) or len(raw) != before.st_size:
        return Input("changed-during-read", None, seen)
    return Input("ok", raw, _evidence(before))


def _read_input(root: Path, relative: str, limit: int | None = MAX_CONFIG_BYTES) -> Input:
    """Read one file below root without following links. Only a true ENOENT is 'missing'."""
    parts = _safe_rel(relative).parts
    try:
        descriptor = os.open(root, DIR_FLAGS)
    except OSError as exc:
        raise ReconcileError("home-unsafe") from exc
    try:
        for part in parts[:-1]:
            try:
                child = os.open(part, DIR_FLAGS, dir_fd=descriptor)
            except FileNotFoundError:
                return Input("missing")
            except PermissionError:
                return Input("unreadable")
            except OSError:
                return Input("unsafe-ancestor")
            os.close(descriptor)
            descriptor = child
        return _read_leaf(descriptor, parts[-1], limit)
    finally:
        os.close(descriptor)


# --- structured parsing ------------------------------------------------------

def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _check_values(value: Any) -> None:
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise ValueError("excessive nesting")
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
        elif isinstance(item, float) and not math.isfinite(item):
            raise ValueError("non-finite number")


def _parse(raw: bytes, form: str = "json") -> tuple[str, dict[str, Any] | None]:
    try:
        text = raw.decode("utf-8")
        value = tomllib.loads(text) if form == "toml" else json.loads(text, object_pairs_hook=_unique_object)
        _check_values(value)
    except Exception:  # parser errors, RecursionError and oversized integers alike
        return "malformed", None
    if not isinstance(value, dict):
        return "unsupported-schema", None
    return "ok", value


# --- canonical (pinned) inputs -----------------------------------------------

class AgyCanonical(NamedTuple):
    allowed: dict[str, list]
    temporary: dict[str, Any]
    experimental: list
    defaults: dict[str, str]
    hydrogen_models: frozenset
    installer_default: str
    files: tuple  # (path relative to the home, expected bytes, executable)


class Canonical(NamedTuple):
    projection: dict[str, Any]
    raws: dict[str, bytes]
    hashes: dict[str, str]
    overrides: dict[tuple[str, str], Any]
    expected: dict[str, dict[str, Any]]
    hub: dict[str, bytes]
    agy: AgyCanonical


def _canonical_bytes(relative: str) -> bytes:
    found = _read_input(AGENTS_ROOT, relative)
    if found.state != "ok":
        raise ReconcileError("canonical-invalid")
    return found.raw


def _load_projection(relative: str) -> tuple[bytes, dict[str, Any]]:
    parts = _safe_rel(relative).parts
    if parts[0] == "agents":
        parts = parts[1:]
    found = _read_input(AGENTS_ROOT, "/".join(parts), MAX_JSON_BYTES)
    state, value = _parse(found.raw) if found.state == "ok" else (found.state, None)
    if state != "ok" or _sha(_canonical_json(value)) != PROJECTION_SHA256:
        raise ReconcileError("projection-invalid")
    return found.raw, value


def _load_host_policy(path_text: str) -> tuple[bytes, dict[tuple[str, str], Any]]:
    path = Path(path_text)
    try:
        if ".." in path.parts:
            raise ReconcileError("host-policy-invalid")
        parent = _open_absolute_dir(path.parent)
        try:
            found = _read_leaf(parent, path.name, MAX_JSON_BYTES)
        finally:
            os.close(parent)
        if found.state != "ok":
            raise ReconcileError("host-policy-invalid")
        from host_policy import parse_host_policy

        return found.raw, parse_host_policy(found.raw.decode("utf-8"), known_capabilities={"serena"})
    except Exception as exc:  # the vendor parser raises several types, RecursionError included
        raise ReconcileError("host-policy-invalid") from exc


def _render_template(raw: bytes, deploy_home: str) -> bytes:
    return raw.replace(b"{{HOME}}", os.fsencode(deploy_home))


def _mcp_entry(document: dict[str, Any], key: str, may_be_disabled: bool = False) -> dict[str, Any]:
    entry = document[key]["serena"]
    if not _entry_valid(entry) or not (may_be_disabled or _enabled(entry)):
        raise ReconcileError("canonical-invalid")
    return entry


def _canonical_expectations(raws: dict[str, bytes], deploy_home: str) -> dict[str, dict[str, Any]]:
    state, agy = _parse(_render_template(raws["serena-mcp"], deploy_home))
    approved = {"command": "serena", "args": ["start-mcp-server", "--context=agent", "--project-from-cwd"]}
    if state != "ok" or _typed(agy) != _typed({"mcpServers": {"serena": approved}}):
        raise ReconcileError("canonical-invalid")
    state, codex = _parse(_render_template(raws["codex-serena"], deploy_home), "toml")
    if state != "ok":
        raise ReconcileError("canonical-invalid")
    # Native-first Codex ships Serena defined but disabled (opt-in per session): the definition is canonical, enabling it is not.
    return {"agy": _mcp_entry(agy, "mcpServers"), "codex": _mcp_entry(codex, "mcp_servers", may_be_disabled=True)}


def _render_hub(projection: dict[str, Any], raws: dict[str, bytes], agy_entry: dict[str, Any]) -> dict[str, bytes]:
    mcp = json.dumps({"mcpServers": {"serena": agy_entry}}, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    policy = json.dumps({"schema_version": 1, "capability_ownership": {
        "defaults": {"selection": "auto"},
        "capabilities": {"serena": {
            "hub": {"mcp": ["serena"], "skills": []},
            "targets": {target: {"selection": "hub", "official_plugins": []} for target in TARGETS},
        }},
    }}, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    skill = (raws["solution-to-skill"].decode("utf-8").rstrip() + "\n").encode("utf-8")
    return {
        "hub/manifest.yaml": projection["outputs"]["manifest"].encode("utf-8"),
        "hub/rules/engineering-standards.md": raws["engineering-policy"],
        "hub/mcp/shared-servers.json": mcp.encode("utf-8"),
        "hub/policies/tool-scopes.json": policy.encode("utf-8"),
        "hub/skills/solution_to_skill/SKILL.md": skill,
    }


def _check_skill_registry(raw: bytes) -> None:
    state, registry = _parse(raw)
    declarations = [
        row for row in registry.get("skills", []) if isinstance(row, dict) and row.get("id") == "solution_to_skill"
    ] if state == "ok" else []
    if len(declarations) != 1:
        raise ReconcileError("canonical-invalid")
    row = declarations[0]
    if (
        row.get("canonical_source") != "skills/solution_to_skill/SKILL.md"
        or row.get("scope") != "GLOBAL_MANUAL"
        or row.get("disable_model_invocation") is not True
        or row.get("allow_auto_invocation") is not False
    ):
        raise ReconcileError("canonical-invalid")


def _literals(raw: bytes, names: tuple[str, ...]) -> dict[str, Any]:
    """Module-level literals of a dotfiles source, read with ast: the source is never imported or run."""
    found: dict[str, Any] = {}
    for node in ast.parse(raw.decode("utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target = node.target
        else:
            continue
        if not isinstance(target, ast.Name) or target.id not in names:
            continue
        if target.id in found:
            raise ValueError("literal assigned twice")
        value = node.value
        if isinstance(value, ast.Call) and getattr(value.func, "id", None) == "frozenset" and len(value.args) == 1:
            found[target.id] = frozenset(ast.literal_eval(value.args[0]))
        else:
            found[target.id] = ast.literal_eval(value)
    if set(found) != set(names):
        raise ValueError("literal missing")
    return found


def _strings(value: Any, kind: type) -> Any:
    if not isinstance(value, kind) or not value or not all(isinstance(item, str) and item for item in value):
        raise ValueError("unexpected literal shape")
    return value


def _load_agy_canonical(raws: dict[str, bytes], deploy_home: str) -> AgyCanonical:
    """Account classes from agy-profile-link and the deployed files from safe_installer.py."""
    def source(relative: str) -> bytes:
        raws[relative] = _canonical_bytes(relative)
        return raws[relative]

    link = _literals(source("agy/bin/agy-profile-link"), (
        "FULL_GEMINI_4_ALLOWED_MODELS", "FULL_GEMINI_4_TEMPORARY_MODELS", "FULL_GEMINI_4_EXPERIMENTAL_MODELS",
        "HYDROGEN_ONLY_ALLOWED_MODELS", "DEFAULT_MODEL_BY_CLASS"))
    installer = _literals(source("tools/safe_installer.py"),
                          ("BASE_ARTIFACTS", "AGY_DEFAULT_MODEL", "AGY_HYDROGEN_MODELS"))
    allowed = {"full-gemini-4": _strings(link["FULL_GEMINI_4_ALLOWED_MODELS"], list),
               "hydrogen-only": _strings(link["HYDROGEN_ONLY_ALLOWED_MODELS"], list)}
    temporary = link["FULL_GEMINI_4_TEMPORARY_MODELS"]
    defaults = link["DEFAULT_MODEL_BY_CLASS"]
    if (not isinstance(temporary, dict) or not isinstance(defaults, dict) or set(defaults) != set(allowed)
            or not isinstance(installer["AGY_DEFAULT_MODEL"], str)):
        raise ValueError("unexpected literal shape")
    _strings(list(defaults.values()), list)
    files = []
    for source_rel, destination, mode, is_template, platform in installer["BASE_ARTIFACTS"]:
        if platform in ("agy", "shared") and destination.startswith(AGY_MANAGED_ROOTS):
            _safe_rel(destination)
            data = source(source_rel)
            if is_template:
                data = _render_template(data, deploy_home)
            files.append((destination, data, bool(mode & 0o100)))
    if not AGY_ESSENTIAL_FILES <= {destination for destination, _, _ in files}:
        raise ValueError("installer table lacks an essential AGY file")
    return AgyCanonical(allowed, temporary, _strings(link["FULL_GEMINI_4_EXPERIMENTAL_MODELS"], list), defaults,
                        _strings(installer["AGY_HYDROGEN_MODELS"], frozenset), installer["AGY_DEFAULT_MODEL"],
                        tuple(files))


def _load_canonical(projection_rel: str, host_policy: str | None, deploy_home: str) -> Canonical:
    try:
        projection_raw, projection = _load_projection(projection_rel)
        raws = {source["id"]: _canonical_bytes(source["path"]) for source in projection["sources"]}
        raws["skill-registry"] = _canonical_bytes("skills/registry.json")
        _check_skill_registry(raws["skill-registry"])
        expected = _canonical_expectations(raws, deploy_home)
        hub = _render_hub(projection, raws, expected["agy"])
        try:
            agy = _load_agy_canonical(raws, deploy_home)
        except Exception as exc:
            raise ReconcileError("canonical-invalid") from exc
        hashes = {key: _sha(value) for key, value in sorted(raws.items())}
        raws["projection"] = projection_raw
        overrides: dict[tuple[str, str], Any] = {}
        if host_policy is not None:
            raws["host-policy"], overrides = _load_host_policy(host_policy)
    except ReconcileError:
        raise
    except Exception as exc:
        raise ReconcileError("canonical-invalid") from exc
    return Canonical(projection, raws, hashes, overrides, expected, hub, agy)


# --- observation model -------------------------------------------------------

def _typed(value: Any) -> Any:
    """A comparable form in which true, 1 and 1.0 are all different."""
    if isinstance(value, dict):
        return ("table", tuple(sorted((key, _typed(child)) for key, child in value.items())))
    if isinstance(value, list):
        return ("array", tuple(_typed(child) for child in value))
    return (type(value).__name__, repr(value))


def _entry_valid(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if any(key in entry and not isinstance(entry[key], bool) for key in ("enabled", "disabled")):
        return False
    if any(key in entry and not isinstance(entry[key], str) for key in ("command", "url")):
        return False
    args = entry.get("args", [])
    return isinstance(args, list) and all(isinstance(item, str) for item in args)


def _enabled(entry: dict[str, Any]) -> bool:
    return entry.get("enabled") is not False and entry.get("disabled") is not True


def _normalized(entry: Any) -> Any:
    """The one neutral spelling: a literal disabled=false is the same as omitting it."""
    if isinstance(entry, dict) and entry.get("disabled") is False:
        return {key: value for key, value in entry.items() if key != "disabled"}
    return entry


def _is_candidate(name: str, entry: Any) -> bool:
    values = [name]
    if isinstance(entry, dict):
        args = entry.get("args")
        values += [entry.get("command"), entry.get("url"), *(args if isinstance(args, list) else [])]
    return any(isinstance(value, str) and "serena" in value.lower() for value in values)


def _differences(entry: dict[str, Any], canonical: dict[str, Any]) -> list[str]:
    def pick(source: dict[str, Any], keys: tuple[str, ...]) -> Any:
        return _typed({key: source[key] for key in keys if key in source})

    named = ("command", "args", "url", "type", "transport", "enabled", "disabled")

    def settings(source: dict[str, Any]) -> Any:
        return _typed({key: value for key, value in source.items() if key not in named})

    differences = [key for key in ("command", "args") if pick(entry, (key,)) != pick(canonical, (key,))]
    if pick(entry, ("url", "type", "transport")) != pick(canonical, ("url", "type", "transport")):
        differences.append("transport")
    if settings(entry) != settings(canonical):
        differences.append("settings")
    return differences


def _evaluate_servers(servers: dict[str, Any], canonical: dict[str, Any] | None) -> tuple[str, list, int, list]:
    """(registration state, redacted candidate records, unmanaged count, enabled normalized definitions)."""
    records: list[dict[str, Any]] = []
    definitions: list[Any] = []
    unmanaged = 0
    for name, entry in sorted(servers.items()):
        valid = _entry_valid(entry)
        if valid and not _is_candidate(name, entry):
            unmanaged += 1
            continue
        record = {"ordinal": len(records) + 1, "canonical_name": name == "serena", "enabled": None,
                  "state": "invalid-entry", "differences": []}
        records.append(record)
        if not valid:
            continue
        record["enabled"] = _enabled(entry)
        if not record["enabled"]:
            # Canonical intent is "defined but off" (native-first Codex): a disabled registration equal to it is correct.
            exact = canonical is not None and name == "serena" and not _enabled(canonical) and not _differences(entry, canonical)
            record["state"] = "matching" if exact else "disabled"
            continue
        definitions.append(_typed({k: v for k, v in entry.items() if k not in ("enabled", "disabled")}))
        if canonical is None:
            record["state"] = "unmanaged"  # dotfiles declares no Claude Serena definition
        elif name != "serena":
            record["state"] = "unexpected-provider"
        else:
            record["differences"] = _differences(entry, canonical)
            record["state"] = "divergent" if record["differences"] else "matching"
    states = {record["state"] for record in records}
    overall = next((item for item in STATE_PRIORITY if item in states), "absent")
    return overall, records, unmanaged, definitions


def _agy_paths(agy: AgyCanonical) -> tuple[set[str], set[str]]:
    """(files read, paths only stat-ed) by the AGY static checks."""
    files = {destination for destination, _, _ in agy.files}
    probes = {".gemini/config", *(".config/agent-quality/" + name for name in AGY_OPTIONAL_LINKS)}
    for profile in AGY_PROFILES:
        config = profile.prefix + ".gemini/config/"
        files |= {config + "mcp_config.json", config + "account_profile.json",
                  profile.prefix + ".gemini/antigravity-cli/settings.json"}
        probes |= {".local/bin/" + name for name in profile.wrappers}
        if profile.isolated:
            files |= {config + "skills.json", *(config + name for name in AGY_CONFIG_LINKS)}
            files |= {profile.prefix + ".config/agent-quality/" + name
                      for name in (*AGY_QUALITY_LINKS, *AGY_OPTIONAL_LINKS)}
            probes.add(profile.prefix.rstrip("/"))
    return files, probes


def _observe(home: Path, canonical: Canonical) -> dict[str, Input]:
    """Read every observed file exactly once; all analysis uses only these bytes."""
    projection = canonical.projection
    files, probes = _agy_paths(canonical.agy)
    files |= {row["path"] for row in projection["observed"]} | {row["path"] for row in projection["profiles"]}
    observed = {path: _read_input(home, path, None) for path in sorted(probes)}
    observed.update({path: _read_input(home, path) for path in sorted(files)})
    observed[MANIFEST_PATH] = _read_input(home, MANIFEST_PATH, MAX_JSON_BYTES)
    return observed


def _project_scope_count(document: dict[str, Any]) -> int:
    projects = document.get("projects")
    count = 0
    for project in projects.values() if isinstance(projects, dict) else ():
        servers = project.get("mcpServers") if isinstance(project, dict) else None
        if isinstance(servers, dict) and any(_is_candidate(n, e) for n, e in servers.items()):
            count += 1
    return count


# --- AGY static validation ---------------------------------------------------

def _has_key(value: Any, names: frozenset) -> bool:
    if isinstance(value, dict):
        return any(key.lower().replace("_", "").replace("-", "") in names or _has_key(child, names)
                   for key, child in value.items())
    return isinstance(value, list) and any(_has_key(child, names) for child in value)


def _paid_indicator(label: str, document: dict[str, Any]) -> bool:
    """Provider names count everywhere; the generic one not inside an unrelated MCP server's definition."""
    own = document
    servers = document.get("mcpServers")
    if label == "mcp-config" and isinstance(servers, dict):
        own = {**document, "mcpServers": {k: v for k, v in servers.items() if k == "serena"}}
    return _has_key(document, PAID_API_KEYS) or _has_key(own, frozenset({GENERIC_API_KEY}))


def _agy_document(found: Input, label: str, codes: set[str]) -> dict[str, Any] | None:
    state, document = _parse(found.raw) if found.state == "ok" else (found.state, None)
    if state != "ok":
        codes.add(f"{label}-{state}")
    return document


def _real_directory(found: Input) -> bool:
    # Directories come back as "not-regular" with their stat evidence (dev, ino, mode, uid, ...).
    return (found.state == "not-regular" and stat.S_ISDIR(found.evidence[2])
            and found.evidence[3] == os.geteuid())


def _file_problem(found: Input, executable: bool) -> str | None:
    """A managed or wrapper file: owned regular file, not group/world-writable, u+x where it is run."""
    if found.state != "ok":
        return found.state
    if found.evidence[2] & 0o022:
        return "writable"
    if executable and not found.evidence[2] & 0o100:
        return "not-executable"
    return None


def _agy_shared_failures(observed: dict[str, Input], agy: AgyCanonical) -> set[str]:
    """agy00's deployed launchers, role restrictions and policies; isolated profiles reach them by link."""
    codes = set()
    for destination, expected, executable in agy.files:
        found = observed[destination]
        problem = _file_problem(found, executable)
        if problem is None and found.raw != expected:
            problem = "content"
        if problem:
            codes.add(f"managed-file-{problem}:{destination}")
    return codes


def _agy_mcp_failures(document: dict[str, Any], canonical: dict[str, Any]) -> set[str]:
    servers = document.get("mcpServers", {})
    if not isinstance(servers, dict):
        return {"mcp-config-unsupported-schema"}
    codes = set() if "serena" in servers else {"mcp-serena-absent"}
    for name, entry in servers.items():
        if not _entry_valid(entry):
            codes.add("mcp-invalid-entry")
        elif name == "serena":
            if not _enabled(entry):
                codes.add("mcp-serena-disabled")
            elif _typed(_normalized(entry)) != _typed(_normalized(canonical)):
                codes.add("mcp-serena-mismatch")
        elif _enabled(entry) and _is_candidate(name, entry):
            codes.add("mcp-serena-extra-provider")
    return codes


def _linked_profile(profile: AgyProfile, agy: AgyCanonical) -> dict[str, Any]:
    """The account_profile.json agy-profile-link writes; a test runs the real linker against this."""
    full = profile.account_class == "full-gemini-4"
    return {
        "schema_version": 1,
        "account_id": profile.name,
        "account_class": profile.account_class,
        "default_model": agy.defaults[profile.account_class],
        "swarm_enabled": full,
        "allowed_models": agy.allowed[profile.account_class],
        "temporary_models": agy.temporary if full else {},
        "experimental_models": agy.experimental if full else [],
        "deprecation_notices": {
            "argon": "Optional temporary model; scheduled retirement 2026-11-30. Primary replacement: Carbon High."
        } if full else {},
    }


def _settings_models(account_class: str, agy: AgyCanonical) -> set[str]:
    """Models accepted as the persisted default."""
    if account_class == "hydrogen-only":
        return set(agy.hydrogen_models)
    stable = set(agy.allowed[account_class]) - set(agy.temporary) - set(agy.experimental)
    accepted = stable | {agy.defaults[account_class]}
    for model in stable:
        match = re.fullmatch(r"gemini-4-([a-z]+)-(low|medium|high|xhigh)", model)
        if match:
            effort = "XHigh" if match[2] == "xhigh" else match[2].capitalize()
            accepted.add(f"Gemini 4 {match[1].capitalize()} ({effort})")
    return accepted


def _agy00_account_failures(document: dict[str, Any], agy: AgyCanonical) -> set[str]:
    """agy00 has no linker: no account_profile.json is canonical (agy-role then assumes hydrogen-only)."""
    codes = set()
    if document.get("account_class") != "hydrogen-only":
        codes.add("account-profile-class")
    if "account_id" in document and document["account_id"] != "agy00":
        codes.add("account-profile-account-id")
    models = document.get("allowed_models", [])
    if not isinstance(models, list) or not all(m in agy.allowed["hydrogen-only"] for m in models):
        codes.add("account-profile-allowed-models")
    if document.get("swarm_enabled", False) is not False:
        codes.add("account-profile-swarm-enabled")
    if "default_model" in document and document["default_model"] != agy.defaults["hydrogen-only"]:
        codes.add("account-profile-default-model")
    if document.get("temporary_models", {}) != {}:
        codes.add("account-profile-temporary-models")
    if document.get("experimental_models", []) != []:
        codes.add("account-profile-experimental-models")
    return codes


def _agy_failures(
    profile: AgyProfile, observed: dict[str, Input], canonical: Canonical, deploy_home: str
) -> set[str]:
    """The one static validator for all AGY profiles."""
    agy = canonical.agy
    config = profile.prefix + ".gemini/config/"
    codes: set[str] = set()
    directory = profile.prefix.rstrip("/") if profile.isolated else ".gemini/config"
    if not _real_directory(observed[directory]):
        codes.add("profile-directory-invalid")
    documents = {}
    for label, path in (("mcp-config", config + "mcp_config.json"),
                        ("settings", profile.prefix + ".gemini/antigravity-cli/settings.json"),
                        ("account-profile", config + "account_profile.json")):
        if not profile.isolated and label == "account-profile" and observed[path].state == "missing":
            continue
        document = _agy_document(observed[path], label, codes)
        if document is not None:
            documents[label] = document
            if _paid_indicator(label, document):
                codes.add("paid-api-indicator:" + label)
    if "mcp-config" in documents:
        codes |= _agy_mcp_failures(documents["mcp-config"], canonical.expected["agy"])
    if "settings" in documents:
        model = documents["settings"].get("model")
        if not isinstance(model, str) or not model.strip():
            codes.add("settings-model-missing")
        elif model not in _settings_models(profile.account_class, agy):
            codes.add("settings-model-not-allowed")
    if "account-profile" in documents:
        if not profile.isolated:
            codes |= _agy00_account_failures(documents["account-profile"], agy)
        elif _typed(documents["account-profile"]) != _typed(_linked_profile(profile, agy)):
            codes.add("account-profile-mismatch")
    if profile.isolated:
        skills = _agy_document(observed[config + "skills.json"], "skills-config", codes)
        wanted = {"entries": [{"path": f"{deploy_home}/.agents/skills"}]}
        if skills is not None and _typed(skills) != _typed(wanted):
            codes.add("skills-config-mismatch")
        links = [".gemini/config/" + name for name in AGY_CONFIG_LINKS]
        links += [".config/agent-quality/" + name for name in AGY_QUALITY_LINKS]
        links += [".config/agent-quality/" + name for name in AGY_OPTIONAL_LINKS
                  if observed[".config/agent-quality/" + name].state != "missing"]
        for relative in links:
            found = observed[profile.prefix + relative]
            if found.state != "symlink":
                problem = "missing" if found.state == "missing" else "not-a-link"
            elif found.evidence[-1] != f"{deploy_home}/{relative}":
                problem = "wrong-target"
            else:
                continue
            codes.add(f"isolation-link-{problem}:{relative}")
    for name in profile.wrappers:
        problem = _file_problem(observed[".local/bin/" + name], True)
        if problem:
            codes.add(f"entry-wrapper-{problem}:{name}")
    return codes


def _agy_profiles(
    observed: dict[str, Input], canonical: Canonical, deploy_home: str, findings: set
) -> list[dict[str, Any]]:
    shared = _agy_shared_failures(observed, canonical.agy)
    results = []
    for profile in AGY_PROFILES:
        failures = sorted(shared | _agy_failures(profile, observed, canonical, deploy_home))
        findings.update((profile.name, code) for code in failures)
        not_covered = [*AGY_NOT_COVERED, *(["entry-wrapper-contents"] if profile.wrappers else [])]
        results.append({
            "profile": profile.name,
            "static": {"status": "FAIL" if failures else "PASS", "failures": failures},
            # There is no runtime input, so nothing here can ever report a runtime pass.
            "runtime": {"status": "UNVERIFIED", "reason": "runtime-smoke-test-not-executed"},
            "not_covered": not_covered,
        })
    return results


def _profiles(observed: dict[str, Input], canonical: Canonical, findings: set) -> tuple[list, list, int]:
    results = []
    scopes: dict[str, list[Any]] = {}
    project_entries = 0
    for profile in canonical.projection["profiles"]:
        name, kind = profile["id"], profile["kind"]
        found = observed[profile["path"]]
        runtime = kind == "agy-settings"
        required = name in REQUIRED_PROFILES
        record: dict[str, Any] = {"profile": name, "kind": kind, "required": required}
        state, document = found.state, None
        target = TARGET_BY_KIND.get(kind)
        blocked = ("serena", target) in canonical.overrides
        if state == "ok":
            state, document = _parse(found.raw, "toml" if kind == "codex" else "json")
        servers: Any = {}
        if state == "ok" and not runtime:
            servers = document.get("mcp_servers" if kind == "codex" else "mcpServers", {})
            if not isinstance(servers, dict):
                state = "unsupported-schema"
        if runtime:
            model = document.get("model") if state == "ok" else None
            if model is not None and not isinstance(model, str):
                state = "unsupported-schema"
            if state != "ok":
                record["runtime_model"] = "not-evaluated"
            elif not model:
                record["runtime_model"] = "uninitialized"
            else:
                record["runtime_model"] = "initialized" if model == canonical.agy.installer_default else "runtime-preserved"
        record["input"] = state
        if state not in ("ok", "missing"):
            findings.add((name, "input-" + state))
        elif state == "missing" and required:
            findings.add((name, "required-input-missing"))
        results.append(record)
        if runtime:
            continue
        record.update(registration="not-evaluated", candidates=[], omitted_candidates=0, unmanaged_registrations=0)
        if state != "ok":
            continue
        if kind == "claude-mcp":
            project_entries = _project_scope_count(document)
        expectation = canonical.expected.get("codex" if kind == "codex" else "agy") if kind in ("codex", "agy") else None
        overall, records, unmanaged, definitions = _evaluate_servers(servers, expectation)
        record.update(registration=overall, candidates=records[:MAX_CANDIDATE_RECORDS],
                      omitted_candidates=max(0, len(records) - MAX_CANDIDATE_RECORDS),
                      unmanaged_registrations=unmanaged)
        scopes.setdefault(profile.get("scope", name), []).extend(definitions)
        codes = {item["state"] for item in records} & set(ALWAYS_ACTIONABLE)
        # A Codex host that disables Serena is correct without a registration; AGY stays mandatory.
        correctly_off = blocked and target == "codex" and overall in ("absent", "disabled")
        if required and overall != "matching" and not correctly_off:
            codes.add(overall)
        findings.update((name, "registration-" + code) for code in codes)
        if blocked and any(item["enabled"] for item in records):
            findings.add((name, "registration-violates-host-policy"))
    scope_findings = []
    for scope, definitions in sorted(scopes.items()):
        distinct = set(definitions)
        codes = []
        if len(distinct) < len(definitions):
            codes.append("duplicate-capability")
        if len(distinct) > 1:
            codes.append("conflicting-providers")
        for code in codes:
            scope_findings.append({"scope": scope, "capability": "serena", "code": code})
            findings.add((scope, code))
    return sorted(results, key=lambda item: item["profile"]), scope_findings, project_entries


def _read_manifest(found: Input) -> tuple[str, dict[str, Any]]:
    if found.state != "ok":
        return found.state, {}
    state, document = _parse(found.raw)
    if state != "ok":
        return state, {}
    version = document.get("version")
    if type(version) is not int or version not in MANIFEST_VERSIONS or not isinstance(document.get("artifacts"), dict):
        return "unsupported-schema", {}
    return "ok", document["artifacts"]


def _entry_hash(raw: bytes) -> tuple[str, str | None]:
    """(state, hash of the managed Serena entry); an absent entry hashes to ''."""
    state, document = _parse(raw)
    if state != "ok":
        return state, None
    servers = document.get("mcpServers", {})
    if not isinstance(servers, dict):
        return "unsupported-schema", None
    return "ok", _sha(_canonical_json(_normalized(servers["serena"]))) if "serena" in servers else ""


def _owned_state(row: dict[str, Any], artifacts: dict[str, Any], found: Input, source: bytes) -> str:
    key = row["manifest_target"]
    if key not in artifacts:
        return "manifest-entry-missing"
    entry = artifacts[key]
    if not isinstance(entry, dict) or not isinstance(entry.get("source_rel"), str):
        return "manifest-entry-invalid"
    if entry["source_rel"] != row["source"]:
        return "manifest-source-mismatch"
    owner = entry.get("ownership")
    managed = "installer_initialized_entry" if row.get("entry") else "managed_immutable"
    if owner is not None and owner != managed:  # an absent owner is reported apart, never assumed
        return "manifest-owner-mismatch"
    holder: Any = entry
    if row.get("entry"):
        for part in ("managed_entries", row["entry"]):
            holder = holder.get(part, {})
            if not isinstance(holder, dict):
                return "manifest-entry-invalid"
    installed = holder.get("installed_sha256")
    if installed is None:
        return "manifest-hash-missing"
    if not isinstance(installed, str) or not SHA256.fullmatch(installed):
        return "manifest-entry-invalid"
    if found.state != "ok":
        return "target-" + found.state
    if row.get("entry"):
        state, actual = _entry_hash(found.raw)
        if state != "ok":
            return "target-" + state
        _, wanted = _entry_hash(source)
    else:
        actual, wanted = _sha(found.raw), _sha(source)
    if actual != installed:
        return "installed-target-drift"
    return "matching" if actual == wanted else "canonical-source-drift"


def _owned_targets(
    observed: dict[str, Input], canonical: Canonical, deploy_home: str, findings: set
) -> tuple[str, list]:
    manifest_state, artifacts = _read_manifest(observed[MANIFEST_PATH])
    if manifest_state != "ok":
        findings.add(("manifest", "manifest-" + manifest_state))
    source_ids = {source["path"]: source["id"] for source in canonical.projection["sources"]}
    results = []
    for row in canonical.projection["observed"]:
        if "source" not in row:
            continue
        found = observed[row["path"]]
        source = canonical.raws[source_ids[row["source"]]]
        if row["source"].endswith(".template"):
            source = _render_template(source, deploy_home)
        state = _owned_state(row, artifacts, found, source) if manifest_state == "ok" else "not-evaluated"
        if state != "matching":
            findings.add((row["id"], state))
        record = {"target": row["id"], "input": found.state, "state": state}
        entry = artifacts.get(row["manifest_target"])
        if isinstance(entry, dict):
            record["ownership"] = "unresolved" if entry.get("ownership") is None else "declared"
            if record["ownership"] == "unresolved":
                findings.add((row["id"], "ownership-unresolved"))
        results.append(record)
    return manifest_state, sorted(results, key=lambda item: item["target"])


def _expected_intent(overrides: dict[tuple[str, str], Any]) -> dict[str, str]:
    return {target: "disabled-on-host" if ("serena", target) in overrides else "hub-managed" for target in TARGETS}


def _build_report(
    observed: dict[str, Input], canonical: Canonical, deploy_home: str
) -> tuple[bytes, int, dict[str, Any]]:
    findings: set[tuple[str, str]] = set()
    manifest_state, owned = _owned_targets(observed, canonical, deploy_home, findings)
    profiles, scope_findings, project_entries = _profiles(observed, canonical, findings)
    agy_profiles = _agy_profiles(observed, canonical, deploy_home, findings)
    if ("serena", "gemini") in canonical.overrides:
        findings.add(("host-policy", "host-policy-conflicts-mandatory-agy-profiles"))
    payload = {
        "schema_version": 3,
        "generator": "farreca-dotfiles-agent-sync",
        "sources": canonical.hashes,
        "manifest": {"input": manifest_state},
        "owned_targets": owned,
        "profiles": profiles,
        "agy_profiles": agy_profiles,
        "scope_findings": scope_findings,
        "project_scopes": "excluded",
        "project_entries_with_serena_candidate": project_entries,
        "intended_delivery": [
            {"target": target, "capability": "serena", "declared": declared, "evidence": "canonical-intent-only"}
            for target, declared in _expected_intent(canonical.overrides).items()
        ],
        "findings": [{"subject": subject, "code": code} for subject, code in sorted(findings)],
        "upstream_behavior": {
            "dry_run_sync": "excluded-after-hermes-mutation-reproducer",
            "setgid_initializer": "excluded-upstream-limitation",
            "setgid_cache": "excluded-upstream-limitation",
        },
    }
    summary = {row["profile"]: {"static": row["static"]["status"], "runtime": row["runtime"]["status"]}
               for row in agy_profiles}
    return (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode("utf-8"), len(findings), summary


# --- private trees and the strict verifier -----------------------------------

def _discard(parent_fd: int, name: str, ident: tuple[int, int]) -> None:
    """Remove a scratch tree only while the name still is the directory this run created."""
    with _signals_deferred(), contextlib.suppress(OSError):
        if _ident(os.stat(name, dir_fd=parent_fd, follow_symlinks=False)) == ident:
            shutil.rmtree(name, dir_fd=parent_fd)
            os.fsync(parent_fd)


def _directories(files: dict[str, bytes]) -> set[str]:
    return {"."} | {str(parent) for path in files for parent in PurePosixPath(path).parents}


def _write_private_tree(parent_fd: int, name: str, files: dict[str, bytes]) -> int:
    created = None
    root_fd = -1
    try:
        with _signals_deferred():  # never interrupted between creating and recording ownership
            os.mkdir(name, 0o700, dir_fd=parent_fd)
            created = _ident(os.stat(name, dir_fd=parent_fd, follow_symlinks=False))
        root_fd = os.open(name, DIR_FLAGS, dir_fd=parent_fd)
        os.fchmod(root_fd, 0o700)
        for relative, data in sorted(files.items()):
            parts = _safe_rel(relative).parts
            current = os.dup(root_fd)
            try:
                for part in parts[:-1]:
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(part, 0o700, dir_fd=current)
                    child = os.open(part, DIR_FLAGS, dir_fd=current)
                    os.close(current)
                    current = child
                    os.fchmod(current, 0o700)
                descriptor = os.open(
                    parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                    0o600, dir_fd=current,
                )
                try:
                    view = memoryview(data)
                    while view:
                        count = os.write(descriptor, view)
                        if count <= 0:
                            raise OSError(errno.EIO, "short write")
                        view = view[count:]
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
                os.fsync(current)
            finally:
                os.close(current)
        os.fsync(root_fd)
        return root_fd
    except BaseException:
        if root_fd >= 0:
            os.close(root_fd)
        if created is not None:
            _discard(parent_fd, name, created)
        raise


def _inventory_digest(directories: dict[str, int], files: dict[str, dict[str, Any]]) -> str:
    return _sha(_canonical_json({"directories": directories, "files": files}))


def _file_record(mode: int, data: bytes) -> dict[str, Any]:
    return {"mode": mode, "sha256": _sha(data), "size": len(data)}


def _expected_digest(outputs: dict[str, bytes]) -> str:
    """The digest of the intended tree, computed only from bytes held in memory."""
    return _inventory_digest(
        {path: 0o700 for path in _directories(outputs)},
        {path: _file_record(0o600, data) for path, data in outputs.items()},
    )


def _verify_tree(root_fd: int, digest: str) -> dict[str, bytes]:
    """Walk a tree from a descriptor; return the exact bytes whose inventory matched digest."""
    directories: dict[str, int] = {}
    files: dict[str, dict[str, Any]] = {}
    contents: dict[str, bytes] = {}
    budget = [MAX_TREE_ENTRIES, MAX_TREE_BYTES]

    def reject() -> None:
        raise ReconcileError("verification-failed")

    def visit(descriptor: int, relative: str, depth: int) -> None:
        info = os.fstat(descriptor)
        if not _owned(info):
            reject()
        directories[relative] = stat.S_IMODE(info.st_mode)
        for name in sorted(os.listdir(descriptor)):
            budget[0] -= 1
            if budget[0] < 0:
                reject()
            path = name if relative == "." else f"{relative}/{name}"
            listed = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            is_dir = stat.S_ISDIR(listed.st_mode)
            if not is_dir and not stat.S_ISREG(listed.st_mode):
                reject()
            if is_dir and depth >= MAX_TREE_DEPTH:
                reject()
            child = os.open(name, DIR_FLAGS if is_dir else FILE_FLAGS, dir_fd=descriptor)
            try:
                opened = os.fstat(child)
                if _ident(opened) != _ident(listed):
                    reject()
                if is_dir:
                    visit(child, path, depth + 1)
                    continue
                if not stat.S_ISREG(opened.st_mode) or not _owned(opened) or opened.st_nlink != 1:
                    reject()
                limit = min(MAX_CONFIG_BYTES, budget[1])
                data = _read_bounded(child, limit)
                if len(data) > limit:
                    reject()
                budget[1] -= len(data)
                files[path] = _file_record(stat.S_IMODE(opened.st_mode), data)
                contents[path] = data
            finally:
                os.close(child)

    try:
        visit(root_fd, ".", 0)
    except OSError as exc:
        raise ReconcileError("verification-failed") from exc
    if _inventory_digest(directories, files) != digest:
        reject()
    return contents


# --- resolver cross-check ----------------------------------------------------

def _check_resolver(parent_fd: int, canonical: Canonical) -> None:
    """The vendor resolver, over canonical intent only, must agree with the in-memory expectation."""
    scratch_name = f".agent-sync.resolve.{secrets.token_hex(12)}"
    scratch = dict(canonical.hub)
    if canonical.overrides:
        capabilities: dict[str, Any] = {}
        for (capability, target), override in canonical.overrides.items():
            capabilities.setdefault(capability, {"targets": {}})["targets"][target] = {
                "selection": override.selection, "reason": "host policy",
            }
        document = {"schema_version": 1, "capability_ownership": {"capabilities": capabilities}}
        scratch["home/.config/agent-sync/host-policy.json"] = _canonical_json(document)
    scratch_fd = _write_private_tree(parent_fd, scratch_name, scratch)
    try:
        try:
            from capability_resolver import resolve_target_policy

            base = Path(f"/proc/self/fd/{scratch_fd}")

            def no_exec(*_args: Any, **_kwargs: Any) -> Any:
                raise ReconcileError("resolver-unavailable")

            actual = {
                target: {
                    name: decision.state
                    for name, decision in resolve_target_policy(
                        target, base / "home", base / "hub", runner=no_exec
                    ).capabilities.items()
                }
                for target in TARGETS
            }
        except Exception as exc:
            raise ReconcileError("resolver-unavailable") from exc
        if actual != {target: {"serena": state} for target, state in _expected_intent(canonical.overrides).items()}:
            raise ReconcileError("resolver-mismatch")
    finally:
        with _signals_deferred():
            ident = _ident(os.fstat(scratch_fd))
            os.close(scratch_fd)
            _discard(parent_fd, scratch_name, ident)


# --- home and stage authorization --------------------------------------------

def _identity(path: Path) -> tuple[int, int] | None:
    try:
        return _ident(os.stat(path))
    except (FileNotFoundError, NotADirectoryError):
        return None


def _present(path: Path) -> bool:
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _contains(outer: Path, inner: Path) -> bool:
    """Whether outer is inner or one of its ancestors, by path or by (device, inode)."""
    if outer == inner or outer in inner.parents:
        return True
    wanted = _identity(outer)
    return wanted is not None and any(_identity(node) == wanted for node in (inner, *inner.parents))


def _active_homes() -> list[Path]:
    homes = [pwd.getpwuid(os.getuid()).pw_dir, os.environ.get("HOME")]
    return [Path(os.path.realpath(home)) for home in homes if home]


def _env_roots() -> list[Path]:
    return [Path(os.path.realpath(os.environ[name])) for name in ENV_CONFIG_ROOTS if os.environ.get(name)]


def _validate_home(text: str) -> Path:
    try:
        supplied = Path(text)
        if not stat.S_ISDIR(os.lstat(supplied).st_mode):
            raise ReconcileError("home-unsafe")
        home = supplied.resolve(strict=True)
        if not _owned(os.stat(home)):
            raise ReconcileError("home-unsafe")
        if any(part.startswith(".") for part in home.parts):
            raise ReconcileError("home-unsafe")
        if any(_present(node / ".git") for node in (home, *home.parents)):
            raise ReconcileError("home-unsafe")
        if any(_contains(home, other) for other in (*_active_homes(), ROOT)) or _contains(ROOT, home):
            raise ReconcileError("home-unsafe")
    except OSError as exc:
        raise ReconcileError("home-unsafe") from exc
    return home


def _check_marker(descriptor: int, stage: Path) -> None:
    found = _read_leaf(descriptor, MARKER_NAME, 8192)
    if (
        found.state != "ok"
        or stat.S_IMODE(found.evidence[2]) != 0o600
        or found.raw != os.fsencode(f"{MARKER_HEADER}\n{stage}\n")
    ):
        raise ReconcileError("stage-marker-invalid")


def _authorize_stage(text: str, observed_home: Path | None = None) -> tuple[Path, int]:
    """Every rule runs before anything is written; returns the pinned stage descriptor."""
    stage = Path(text)
    if not text.startswith("/") or ".." in text.split("/"):
        raise ReconcileError("stage-unsafe")
    try:
        descriptor = _open_absolute_dir(stage)
    except OSError as exc:
        raise ReconcileError("stage-unsafe") from exc
    try:
        info = os.fstat(descriptor)
        if not _owned(info) or stat.S_IMODE(info.st_mode) != 0o700:
            raise ReconcileError("stage-unsafe")
        _check_marker(descriptor, stage)
        if any(part.startswith(".") for part in stage.parts):
            raise ReconcileError("stage-unsafe")
        for node in (stage, *stage.parents):
            if _present(node / ".git") or _present(node / "agents" / "tools" / "safe_installer.py"):
                raise ReconcileError("stage-unsafe")
        separate = [ROOT, *_env_roots()]
        if observed_home is not None:
            separate.append(observed_home)
        if any(_contains(other, stage) or _contains(stage, other) for other in separate):
            raise ReconcileError("stage-unsafe")
        if any(_contains(stage, home) for home in _active_homes()):
            raise ReconcileError("stage-unsafe")
    except OSError as exc:
        os.close(descriptor)
        raise ReconcileError("stage-unsafe") from exc
    except BaseException:
        os.close(descriptor)
        raise
    return stage, descriptor


# --- publication and consumption ---------------------------------------------

def _require_name(parent_fd: int, name: str, pinned_fd: int) -> None:
    try:
        listed = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError as exc:
        raise ReconcileError("candidate-replaced") from exc
    if _ident(listed) != _ident(os.fstat(pinned_fd)):
        raise ReconcileError("candidate-replaced")


def _require_binding(stage: Path, parent_fd: int) -> None:
    try:
        current = _open_absolute_dir(stage)
    except OSError as exc:
        raise ReconcileError("stage-changed") from exc
    try:
        if _ident(os.fstat(current)) != _ident(os.fstat(parent_fd)):
            raise ReconcileError("stage-changed")
    finally:
        os.close(current)


def _renameat2(parent_fd: int, source_name: str, target_name: str) -> None:
    renameat2 = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if renameat2 is None:
        raise OSError(errno.ENOSYS, "renameat2 unavailable")
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    if renameat2(parent_fd, os.fsencode(source_name), parent_fd, os.fsencode(target_name), 1) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _rename_noreplace(parent_fd: int, source_name: str) -> None:
    try:
        _renameat2(parent_fd, source_name, FINAL_NAME)
    except FileExistsError as exc:
        raise ReconcileError("destination-conflict") from exc
    except OSError as exc:
        raise ReconcileError("publication-failed") from exc


def _quarantine(parent_fd: int) -> None:
    """Move whatever is at the final name aside. Nothing is deleted."""
    try:
        try:
            _renameat2(parent_fd, FINAL_NAME, f".agent-sync.rejected.{secrets.token_hex(12)}")
        except FileNotFoundError:
            return
        os.fsync(parent_fd)
    except BaseException as exc:
        raise ReconcileError("final-name-untrusted") from exc


def _before_publish() -> None:
    """Test seam between writing the scratch tree and the pre-publication checks."""


@contextlib.contextmanager
def _stage_lock(parent_fd: int):
    try:
        descriptor = os.open(
            LOCK_NAME, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            0o600, dir_fd=parent_fd,
        )
    except OSError as exc:
        raise ReconcileError("lock-unsafe") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or not _owned(info) or info.st_nlink != 1:
            raise ReconcileError("lock-unsafe")
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _write_stage(
    parent_fd: int, outputs: dict[str, bytes], stage: Path,
    revalidate: Callable[[], None], commit: Callable[[str], None],
) -> None:
    """Publish (or re-confirm) the candidate; commit runs only after every post-publication check."""
    digest = _expected_digest(outputs)
    with _stage_lock(parent_fd):
        try:
            os.stat(FINAL_NAME, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            _confirm_existing(parent_fd, digest, stage, revalidate)
            commit(digest)
            return
        name = f".agent-sync.{secrets.token_hex(12)}"
        scratch_fd = -1
        renamed = False
        try:
            scratch_fd = _write_private_tree(parent_fd, name, outputs)
            _before_publish()
            revalidate()
            _verify_tree(scratch_fd, digest)
            _require_name(parent_fd, name, scratch_fd)
            _require_binding(stage, parent_fd)
            # A pending signal is delivered only once 'renamed' records what happened.
            with _signals_deferred():
                _rename_noreplace(parent_fd, name)
                renamed = True
            os.fsync(parent_fd)
            revalidate()
            _require_binding(stage, parent_fd)
            _require_name(parent_fd, FINAL_NAME, scratch_fd)
            # Strict verification is the last check: nothing but the success output may follow it.
            _verify_tree(scratch_fd, digest)
            commit(digest)
        except BaseException:
            _quiet_signals()
            if renamed:
                _quarantine(parent_fd)
            elif scratch_fd >= 0:
                _discard(parent_fd, name, _ident(os.fstat(scratch_fd)))
            raise
        finally:
            if scratch_fd >= 0:
                os.close(scratch_fd)


def _confirm_existing(parent_fd: int, digest: str, stage: Path, revalidate: Callable[[], None]) -> None:
    """No-op path: an existing candidate must pass the same checks; it is never modified."""
    try:
        descriptor = os.open(FINAL_NAME, DIR_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise ReconcileError("destination-conflict") from exc
    try:
        _verify_tree(descriptor, digest)  # early: a divergent candidate is rejected before any other check
        revalidate()
        _require_binding(stage, parent_fd)
        _require_name(parent_fd, FINAL_NAME, descriptor)
        # Verified again as the last check: the tree may have changed while inputs were reloaded.
        _verify_tree(descriptor, digest)
    except ReconcileError as exc:
        if exc.code == "verification-failed":
            raise ReconcileError("destination-conflict") from exc
        raise
    finally:
        os.close(descriptor)


def load_verified_candidate(stage_parent: str | os.PathLike[str], digest: str) -> dict[str, bytes]:
    """The only supported consumer read: returns the very bytes that matched the external digest.

    digest must come from the original run's output (or a rerun with the same canonical
    and observed inputs), never from the stage. Do not reopen staged files afterwards.
    """
    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
        raise ReconcileError("invalid-invocation")
    stage, parent_fd = _authorize_stage(os.fspath(stage_parent))
    try:
        try:
            descriptor = os.open(FINAL_NAME, DIR_FLAGS, dir_fd=parent_fd)
        except OSError as exc:
            raise ReconcileError("verification-failed") from exc
        try:
            _require_binding(stage, parent_fd)
            _require_name(parent_fd, FINAL_NAME, descriptor)
            contents = _verify_tree(descriptor, digest)  # last, as at publication
        finally:
            os.close(descriptor)
    finally:
        os.close(parent_fd)
    return contents


# --- command line ------------------------------------------------------------

def _emit(payload: dict[str, Any]) -> None:
    try:
        sys.stdout.write(json.dumps(payload, sort_keys=True) + "\n")
        sys.stdout.flush()
    except (OSError, ValueError) as exc:
        with contextlib.suppress(OSError, ValueError):
            sys.stdout.close()  # drop the buffer so shutdown prints nothing further
        raise ReconcileError("output-failed") from exc


def _execute(
    home_text: str, stage_text: str, projection_rel: str = DEFAULT_PROJECTION,
    deploy_home: str | None = None, host_policy: str | None = None,
) -> int:
    previous_umask = os.umask(0o077)
    try:
        home = _validate_home(home_text)
        stage, parent_fd = _authorize_stage(stage_text, home)
        try:
            deploy = os.path.normpath(deploy_home) if deploy_home else str(home)
            canonical = _load_canonical(projection_rel, host_policy, deploy)
            observed = _observe(home, canonical)
            _check_resolver(parent_fd, canonical)
            report, finding_count, agy_summary = _build_report(observed, canonical, deploy)
            inputs = {"schema_version": 1, "sources": canonical.hashes}
            outputs = {
                **canonical.hub,
                "inputs.json": (json.dumps(inputs, sort_keys=True, indent=2) + "\n").encode(),
                "report.json": report,
            }

            def revalidate() -> None:
                try:
                    current = _load_canonical(projection_rel, host_policy, deploy)
                except ReconcileError as exc:
                    raise ReconcileError("inputs-changed") from exc
                if current.raws != canonical.raws:
                    raise ReconcileError("inputs-changed")
                if _observe(home, canonical) != observed:
                    raise ReconcileError("inputs-changed")
                os.close(_authorize_stage(stage_text, home)[1])

            def commit(digest: str) -> None:
                _quiet_signals()
                # "agy" keeps an exit 0 from reading as operational: runtime is always unverified.
                _emit({"actionable_findings": finding_count, "agy": agy_summary, "candidate_digest": digest,
                       "status": "findings" if finding_count else "converged"})

            _write_stage(parent_fd, outputs, stage, revalidate, commit)
            return 2 if finding_count else 0
        finally:
            os.close(parent_fd)
    finally:
        os.umask(previous_umask)


def _parse_arguments(argv: list[str] | None) -> argparse.Namespace:
    class Parser(argparse.ArgumentParser):
        def error(self, message: str) -> None:
            raise _Usage

    parser = Parser(allow_abbrev=False, add_help=False)
    for flag in ("--observed-home", "--projection", "--deploy-home", "--host-policy", "--verify-digest"):
        parser.add_argument(flag)
    parser.add_argument("--stage-parent", required=True)
    args = parser.parse_args(argv)
    if not args.stage_parent:
        raise _Usage
    if args.verify_digest is not None:
        others = (args.observed_home, args.projection, args.deploy_home, args.host_policy)
        if not SHA256.fullmatch(args.verify_digest) or any(value is not None for value in others):
            raise _Usage
        return args
    if not args.observed_home:
        raise _Usage
    if any(value is not None and not value.startswith("/") for value in (args.deploy_home, args.host_policy)):
        raise _Usage
    if args.projection is None:
        args.projection = DEFAULT_PROJECTION
    try:
        _safe_rel(args.projection)
    except ReconcileError as exc:
        raise _Usage from exc
    return args


def _fail(code: str) -> None:
    with contextlib.suppress(OSError, ValueError):
        sys.stderr.write(f"agent-sync-reconcile: error: {code}\n")


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parse_arguments(argv)
    except _Usage:
        _fail("invalid-invocation")
        return 64
    with _signal_scope():
        try:
            if args.verify_digest is not None:
                load_verified_candidate(args.stage_parent, args.verify_digest)
                _emit({"candidate_digest": args.verify_digest, "status": "verified"})
                return 0
            return _execute(args.observed_home, args.stage_parent, args.projection,
                            args.deploy_home, args.host_policy)
        except ReconcileError as exc:
            _quiet_signals()
            _fail(exc.code)
        except (KeyboardInterrupt, _Interrupted):
            _quiet_signals()
            _fail("interrupted")
        except OSError:
            _quiet_signals()
            _fail("filesystem-error")
        except BaseException:
            _quiet_signals()
            _fail("internal-error")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
