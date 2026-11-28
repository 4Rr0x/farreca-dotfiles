#!/usr/bin/env python3
"""
safe_installer.py — Core Engine for Dotfiles Coding-Agent Configuration Deployment

Implements strict state-transition guarantees:
  - Never silently overwrites, deletes, or replaces configurations.
  - Distinguishes unmanaged files from managed baseline files.
  - Distinguishes immutable managed artifacts, installer-initialized JSON entries,
    and AGY-owned mutable runtime configuration fields.
  - Supports scoped AGY deployment (--scope agy) including shared dependencies
    without touching or failing on unrelated Claude Code or Codex conflicts.
  - Halts closed on divergent user modifications, unmanaged files, or malformed JSON.
  - Verifies hashes at preflight and immediately before mutation (anti-TOCTOU).
  - Traps symlink escapes and unexpected file types.
  - Enforces process locking to prevent concurrent deployments.
  - Maintains a cryptographic manifest of all managed artifacts.
  - Declarative skill deployment: separates GLOBAL_AUTO, GLOBAL_MANUAL, PROJECT_AUTO, PROJECT_MANUAL.
"""

import argparse
import copy
import datetime
import errno
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

MANIFEST_REL_PATH = ".config/agent-quality/dotfiles_manifest.json"
LOCK_REL_PATH = ".config/agent-quality/.dotfiles-install.lock"
BACKUP_BASE_REL = ".dotfiles-backup"

OWNERSHIP_IMMUTABLE = "managed_immutable"
OWNERSHIP_CONFIG_ENTRY = "installer_initialized_entry"
OWNERSHIP_RUNTIME_FIELD = "runtime_mutable_initialized_field"

AGY_DEFAULT_MODEL = "Gemini 4 Hydrogen (High)"
AGY_HYDROGEN_MODELS = frozenset({
    "Gemini 4 Hydrogen (Low)",
    "Gemini 4 Hydrogen (Medium)",
    "Gemini 4 Hydrogen (High)",
    "Gemini 4 Hydrogen (XHigh)",
    "gemini-4-hydrogen-low",
    "gemini-4-hydrogen-medium",
    "gemini-4-hydrogen-high",
    "gemini-4-hydrogen-xhigh",
    "gemini-4-hydrogen",
})

# Core Global Non-Skill Immutable Artifacts:
# (source_rel_to_agents, dest_rel_to_target, mode, is_template, platform)
BASE_ARTIFACTS: List[Tuple[str, str, int, bool, str]] = [
    # 1. Policies & Shared Engineering Standards
    ("policies/rollback-policy.md", ".config/agent-quality/rollback-policy.md", 0o644, False, "shared"),
    ("policies/engineering-policy.md", ".config/agent-quality/engineering-policy.md", 0o644, False, "shared"),
    ("shared/AGENTS.md", "AGENTS.md", 0o644, False, "shared"),
    ("shared/GEMINI.md", "GEMINI.md", 0o644, False, "agy"),
    # 2. Shared Safety Tools
    ("tools/guarded_rollback.py", ".config/agent-quality/tools/guarded_rollback.py", 0o755, False, "shared"),
    ("tools/telemetry_ctl.py", ".config/agent-quality/tools/telemetry_ctl.py", 0o755, False, "shared"),
    # 3. Claude Code Architecture
    ("claude/CLAUDE.md", ".claude/CLAUDE.md", 0o644, False, "claude"),
    ("claude/agents/auditor.md", ".claude/agents/auditor.md", 0o644, False, "claude"),
    ("claude/agents/implementer.md", ".claude/agents/implementer.md", 0o644, False, "claude"),
    ("claude/agents/orchestrator.md", ".claude/agents/orchestrator.md", 0o644, False, "claude"),
    ("claude/agents/researcher.md", ".claude/agents/researcher.md", 0o644, False, "claude"),
    ("claude/scripts/statusline.sh", ".claude/scripts/statusline.sh", 0o755, False, "claude"),
    ("claude/hooks/opus_gate.py", ".claude/hooks/opus_gate.py", 0o755, False, "claude"),
    ("claude/hooks/serena_guard.py", ".claude/hooks/serena_guard.py", 0o755, False, "claude"),
    ("claude/hooks/evidence_hook.py", ".claude/hooks/evidence_hook.py", 0o755, False, "claude"),
    ("claude/hooks/telemetry_hook.py", ".claude/hooks/telemetry_hook.py", 0o755, False, "claude"),
    ("claude/templates/settings.json.template", ".claude/settings.json.template", 0o644, True, "claude"),
    # 4. Codex Architecture
    ("codex/AGENTS.md", ".codex/AGENTS.md", 0o644, False, "codex"),
    ("codex/agents/luna_implementer.toml", ".codex/agents/luna_implementer.toml", 0o644, False, "codex"),
    ("codex/agents/astra_auditor.toml", ".codex/agents/astra_auditor.toml", 0o644, False, "codex"),
    ("codex/hooks/serena_remind_advisory.py", ".codex/hooks/serena_remind_advisory.py", 0o755, False, "codex"),
    ("codex/rules/default.rules.template", ".codex/rules/default.rules.template", 0o644, True, "codex"),
    ("codex/templates/config.toml.template", ".codex/config.toml.template", 0o644, True, "codex"),
    ("codex/templates/hooks.json.template", ".codex/hooks.json.template", 0o644, True, "codex"),
    ("codex/profiles/cao_developer.config.toml", ".codex/cao_developer.config.toml", 0o600, False, "codex"),
    ("codex/profiles/cao_supervisor.config.toml", ".codex/cao_supervisor.config.toml", 0o600, False, "codex"),
    # 5. AGY Multi-Account Architecture (Immutable Managed Artifacts)
    ("agy/agents/researcher/agent.md", ".gemini/config/agents/researcher/agent.md", 0o644, False, "agy"),
    ("agy/agents/implementer-lite/agent.md", ".gemini/config/agents/implementer-lite/agent.md", 0o644, False, "agy"),
    ("agy/agents/implementer/agent.md", ".gemini/config/agents/implementer/agent.md", 0o644, False, "agy"),
    ("agy/agents/implementer-complex/agent.md", ".gemini/config/agents/implementer-complex/agent.md", 0o644, False, "agy"),
    ("agy/agents/tester/agent.md", ".gemini/config/agents/tester/agent.md", 0o644, False, "agy"),
    ("agy/agents/planner/agent.md", ".gemini/config/agents/planner/agent.md", 0o644, False, "agy"),
    ("agy/agents/orchestrator/agent.md", ".gemini/config/agents/orchestrator/agent.md", 0o644, False, "agy"),
    ("agy/agents/orchestrator-escalation/agent.md", ".gemini/config/agents/orchestrator-escalation/agent.md", 0o644, False, "agy"),
    ("agy/agents/architect/agent.md", ".gemini/config/agents/architect/agent.md", 0o644, False, "agy"),
    ("agy/agents/architect-argon/agent.md", ".gemini/config/agents/architect-argon/agent.md", 0o644, False, "agy"),
    ("agy/agents/swarm-verifier/agent.md", ".gemini/config/agents/swarm-verifier/agent.md", 0o644, False, "agy"),
    ("agy/agents/reviewer/agent.md", ".gemini/config/agents/reviewer/agent.md", 0o644, False, "agy"),
    ("agy/agents/auditor/agent.md", ".gemini/config/agents/auditor/agent.md", 0o644, False, "agy"),
    ("agy/agents/auditor-argon/agent.md", ".gemini/config/agents/auditor-argon/agent.md", 0o644, False, "agy"),
    ("agy/agents/audit-escalation/agent.md", ".gemini/config/agents/audit-escalation/agent.md", 0o644, False, "agy"),
    ("agy/bin/agy-role", ".gemini/config/bin/agy-role", 0o755, False, "agy"),
    ("agy/bin/agy-swarm", ".gemini/config/bin/agy-swarm", 0o755, False, "agy"),
    ("agy/bin/agy-profile-link", ".gemini/config/bin/agy-profile-link", 0o755, False, "agy"),
    ("agy/hooks/readonly_guard.py", ".gemini/config/hooks/readonly_guard.py", 0o755, False, "agy"),
    ("agy/hooks/telemetry_hook.py", ".gemini/config/hooks/telemetry_hook.py", 0o755, False, "agy"),
    ("agy/hooks/hooks.json", ".gemini/config/hooks.json", 0o644, False, "agy"),
    ("agy/templates/mcp_config.json.template", ".gemini/config/mcp_config.json.template", 0o644, True, "agy"),
]

# AGY Mutable/Initialized JSON Configuration Targets
AGY_MCP_CONFIG_REL = ".gemini/config/mcp_config.json"
AGY_MCP_TEMPLATE_REL = "agy/templates/mcp_config.json.template"
AGY_SETTINGS_REL = ".gemini/antigravity-cli/settings.json"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> Optional[str]:
    if not os.path.isfile(path) or os.path.islink(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def canonical_json_sha256(obj: Any) -> str:
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256_bytes(canonical)


def _normalize_serena_entry(entry: Any) -> Any:
    """Normalize optional default disabled=False so agy mcp add matches template."""
    if not isinstance(entry, dict):
        return entry
    norm = copy.deepcopy(entry)
    if norm.get("disabled") is False:
        norm.pop("disabled", None)
    return norm


class SafeInstaller:
    def __init__(
        self,
        agents_root: str,
        target_root: str,
        mode: str = "dry-run",
        adopt: bool = False,
        verbose: bool = False,
        scope: str = "global",
        project: Optional[str] = None,
        project_roots: Optional[Dict[str, str]] = None,
    ):
        self.agents_root = os.path.abspath(agents_root)
        self.target_root = os.path.abspath(target_root)
        self.mode = mode
        self.adopt = adopt
        self.verbose = verbose
        self.scope = scope
        self.project = project
        self.project_roots = project_roots or {
            "42_webserv": os.path.join(self.target_root, "42_webserv"),
            "Agenda": os.path.join(self.target_root, "Agenda"),
            "TenderOps": os.path.join(self.target_root, "TenderOps"),
        }

        self.manifest_path = os.path.join(self.target_root, MANIFEST_REL_PATH)
        self.lock_path = os.path.join(self.target_root, LOCK_REL_PATH)
        self.backup_timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
        self.backup_dir = os.path.join(self.target_root, BACKUP_BASE_REL, self.backup_timestamp, "agents")

        self.lock_acquired = False
        self.manifest = self._load_manifest()
        self.registry = self._load_registry()
        self.artifacts = self._build_artifacts_list()

    def _load_registry(self) -> Dict[str, Any]:
        reg_path = os.path.join(self.agents_root, "skills", "registry.json")
        if os.path.isfile(reg_path):
            try:
                with open(reg_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                print(f"Warning: Failed to load skill registry {reg_path}: {e}", file=sys.stderr)
        return {"skills": []}

    def _platform_selected(self, platform: str) -> bool:
        if self.scope in ("global", "all"):
            return True
        if self.scope == "agy":
            return platform in ("agy", "shared")
        return False

    def _build_artifacts_list(self) -> List[Dict[str, Any]]:
        """Build scoped list of artifact descriptors."""
        result: List[Dict[str, Any]] = []

        if self.scope in ("global", "agy", "all"):
            for src_rel, dest_rel, mode, is_tmpl, platform in BASE_ARTIFACTS:
                if self._platform_selected(platform):
                    result.append({
                        "source_rel": src_rel,
                        "dest_spec": dest_rel,
                        "mode": mode,
                        "is_template": is_tmpl,
                        "target_type": "global",
                        "platform": platform,
                        "ownership": OWNERSHIP_IMMUTABLE,
                    })

            # Registry JSON deployed globally for reference (shared dependency)
            reg_rel = "skills/registry.json"
            if os.path.isfile(os.path.join(self.agents_root, reg_rel)):
                result.append({
                    "source_rel": reg_rel,
                    "dest_spec": ".config/agent-quality/skills_registry.json",
                    "mode": 0o644,
                    "is_template": False,
                    "target_type": "global",
                    "platform": "shared",
                    "ownership": OWNERSHIP_IMMUTABLE,
                })

            # Global skills from registry
            for s in self.registry.get("skills", []):
                skill_scope = s.get("scope", "")
                if skill_scope not in ("GLOBAL_AUTO", "GLOBAL_MANUAL"):
                    continue
                eligible_agents = s.get("eligible_agents") or []
                if self.scope == "agy" and "agy" not in eligible_agents:
                    continue
                src = s.get("canonical_source")
                skill_id = s.get("id")
                if src and os.path.isfile(os.path.join(self.agents_root, src)):
                    dest = f".agents/skills/{skill_id}/SKILL.md"
                    result.append({
                        "source_rel": src,
                        "dest_spec": dest,
                        "mode": 0o644,
                        "is_template": False,
                        "target_type": "global",
                        "platform": "shared",
                        "ownership": OWNERSHIP_IMMUTABLE,
                    })

                    skill_dir = os.path.dirname(os.path.join(self.agents_root, src))
                    scripts_dir = os.path.join(skill_dir, "scripts")
                    if os.path.isdir(scripts_dir):
                        for sc in sorted(os.listdir(scripts_dir)):
                            sc_rel = os.path.join(os.path.dirname(src), "scripts", sc)
                            sc_dest = f".agents/skills/{skill_id}/scripts/{sc}"
                            result.append({
                                "source_rel": sc_rel,
                                "dest_spec": sc_dest,
                                "mode": 0o755,
                                "is_template": False,
                                "target_type": "global",
                                "platform": "shared",
                                "ownership": OWNERSHIP_IMMUTABLE,
                            })

                    agents_cfg_dir = os.path.join(skill_dir, "agents")
                    if os.path.isdir(agents_cfg_dir):
                        for ac in sorted(os.listdir(agents_cfg_dir)):
                            ac_rel = os.path.join(os.path.dirname(src), "agents", ac)
                            ac_dest = f".agents/skills/{skill_id}/agents/{ac}"
                            result.append({
                                "source_rel": ac_rel,
                                "dest_spec": ac_dest,
                                "mode": 0o644,
                                "is_template": False,
                                "target_type": "global",
                                "platform": "shared",
                                "ownership": OWNERSHIP_IMMUTABLE,
                            })

            # AGY Active Serena MCP Config (installer-initialized JSON entry)
            result.append({
                "source_rel": AGY_MCP_TEMPLATE_REL,
                "dest_spec": AGY_MCP_CONFIG_REL,
                "mode": 0o644,
                "is_template": True,
                "target_type": "global",
                "platform": "agy",
                "ownership": OWNERSHIP_CONFIG_ENTRY,
            })

            # AGY Runtime Settings (Hydrogen High initial default field)
            result.append({
                "source_rel": None,
                "dest_spec": AGY_SETTINGS_REL,
                "mode": 0o600,
                "is_template": False,
                "target_type": "global",
                "platform": "agy",
                "ownership": OWNERSHIP_RUNTIME_FIELD,
            })

        # Project skills
        if self.scope in ("projects", "all") or self.project:
            target_projects = [self.project] if self.project and self.project != "all" else list(self.project_roots.keys())
            for s in self.registry.get("skills", []):
                skill_scope = s.get("scope", "")
                if skill_scope in ("PROJECT_AUTO", "PROJECT_MANUAL"):
                    eligible = s.get("eligible_projects", [])
                    src = s.get("canonical_source")
                    skill_id = s.get("id")
                    for p in target_projects:
                        if p in eligible or "*" in eligible:
                            p_root = self.project_roots.get(p)
                            if p_root and os.path.isdir(p_root):
                                p_dest = os.path.join(p_root, ".agents", "skills", skill_id, "SKILL.md")
                                result.append({
                                    "source_rel": src,
                                    "dest_spec": p_dest,
                                    "mode": 0o644,
                                    "is_template": False,
                                    "target_type": "project",
                                    "platform": "project",
                                    "ownership": OWNERSHIP_IMMUTABLE,
                                })

        return result

    def acquire_lock(self):
        """Acquire process lockfile with PID and UTC timestamp. Reclaim stale locks safely."""
        lock_dir = os.path.dirname(self.lock_path)
        os.makedirs(lock_dir, exist_ok=True)

        if os.path.exists(self.lock_path):
            try:
                with open(self.lock_path, "r", encoding="utf-8") as f:
                    content = f.read().strip()
                lock_data = {}
                for line in content.splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        lock_data[k.strip()] = v.strip()
                pid = int(lock_data.get("pid", -1))
                if pid > 0:
                    try:
                        os.kill(pid, 0)
                        raise RuntimeError(f"Concurrent deployment in progress: lock held by active PID {pid}")
                    except OSError as err:
                        if err.errno == errno.ESRCH:
                            pass
                        elif err.errno == errno.EPERM:
                            raise RuntimeError(f"Concurrent deployment in progress: lock held by protected PID {pid}")
                        else:
                            raise
            except (ValueError, KeyError):
                pass

        temp_lock = f"{self.lock_path}.tmp.{os.getpid()}"
        with open(temp_lock, "w", encoding="utf-8") as f:
            f.write(f"pid={os.getpid()}\ntimestamp={self.backup_timestamp}\n")
        try:
            os.replace(temp_lock, self.lock_path)
            self.lock_acquired = True
        finally:
            if os.path.exists(temp_lock):
                try:
                    os.unlink(temp_lock)
                except OSError:
                    pass

    def release_lock(self):
        if self.lock_acquired and os.path.exists(self.lock_path):
            try:
                os.unlink(self.lock_path)
            except OSError:
                pass
            self.lock_acquired = False

    def _load_manifest(self) -> dict:
        if not os.path.exists(self.manifest_path):
            return {
                "version": 2,
                "engine": "safe_installer.py",
                "installed_at": None,
                "target_root": self.target_root,
                "artifacts": {},
            }
        try:
            with open(self.manifest_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or "artifacts" not in data or not isinstance(data["artifacts"], dict):
                raise ValueError("Invalid manifest structure: 'artifacts' dict missing")
            return data
        except Exception as e:
            return {"CORRUPTED": True, "error": str(e), "artifacts": {}}

    def _render_content(self, src_path: str, is_template: bool) -> bytes:
        with open(src_path, "rb") as f:
            raw = f.read()
        if is_template:
            text = raw.decode("utf-8")
            rendered = text.replace("{{HOME}}", self.target_root)
            return rendered.encode("utf-8")
        return raw

    def check_path_traversal(self, dest_path: str, root_dir: str) -> bool:
        real_dest = os.path.realpath(os.path.abspath(dest_path))
        real_root = os.path.realpath(root_dir)
        try:
            return os.path.commonpath([real_dest, real_root]) == real_root
        except ValueError:
            return False

    def _validate_dest_security(self, dest_full: str, root_scope: str) -> Optional[Tuple[str, str]]:
        """Check path traversal and non-regular existing file types. Returns (status, conflict_msg) or None."""
        if not self.check_path_traversal(dest_full, root_scope):
            return "PATH_TRAVERSAL", f"PATH_TRAVERSAL: Destination {dest_full} escapes {root_scope}"
        if os.path.islink(dest_full):
            return "SYMLINK", f"SYMLINK_ESCAPE: Destination {dest_full} is a symlink"
        if os.path.isdir(dest_full):
            return "DIRECTORY", f"UNEXPECTED_TYPE: Destination {dest_full} exists as a directory"
        if os.path.lexists(dest_full) and not os.path.isfile(dest_full):
            return "SPECIAL_FILE", f"UNEXPECTED_TYPE: Destination {dest_full} is a special device/FIFO"
        return None

    def _preflight_immutable(self, item: dict, conflicts: list) -> None:
        src_full = item["src_full"]
        dest_full = item["dest_full"]
        dest_rel = item["dest_rel"]
        root_scope = item["root_scope"]

        if not os.path.isfile(src_full):
            item["status"] = "SOURCE_MISSING"
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            item["conflict"] = f"SOURCE_MISSING: Source file {src_full} not found"
            conflicts.append(item)
            return

        try:
            desired_bytes = self._render_content(src_full, item["is_template"])
            desired_hash = sha256_bytes(desired_bytes)
            item["desired_hash"] = desired_hash
        except Exception as e:
            item["status"] = "RENDER_ERROR"
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            item["conflict"] = f"RENDER_ERROR: Failed rendering {item['source_rel']}: {e}"
            conflicts.append(item)
            return

        sec_err = self._validate_dest_security(dest_full, root_scope)
        if sec_err:
            item["status"], item["conflict"] = sec_err
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            conflicts.append(item)
            return

        manifest_entry = self.manifest.get("artifacts", {}).get(dest_rel)
        baseline_hash = manifest_entry.get("installed_sha256") if manifest_entry else None
        item["baseline_hash"] = baseline_hash

        if not os.path.lexists(dest_full):
            item["status"] = "ABSENT"
            item["action"] = "CREATE"
            item["sync_state"] = "pending_create"
            return

        current_hash = sha256_file(dest_full)
        item["current_hash"] = current_hash

        if current_hash == desired_hash:
            item["status"] = "UP_TO_DATE"
            item["action"] = "SKIP"
            item["sync_state"] = "synchronized"
        elif baseline_hash is None:
            if self.adopt:
                item["status"] = "UNMANAGED_ADOPTABLE"
                item["action"] = "ADOPT_UPDATE"
                item["sync_state"] = "pending_update"
            else:
                item["status"] = "UNMANAGED_CONFLICT"
                item["action"] = "CONFLICT"
                item["sync_state"] = "conflicting"
                item["conflict"] = (
                    f"UNMANAGED_FILE_CONFLICT: {dest_full} exists with divergent content "
                    f"(current {current_hash[:12]}, desired {desired_hash[:12]}). "
                    f"Silent overwrite blocked. Reconcile or use --adopt."
                )
                conflicts.append(item)
        elif current_hash == baseline_hash:
            item["status"] = "MANAGED_CLEAN_UPDATE"
            item["action"] = "UPDATE"
            item["sync_state"] = "pending_update"
        else:
            item["status"] = "LOCALLY_MODIFIED_CONFLICT"
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            item["conflict"] = (
                f"LOCALLY_MODIFIED_CONFLICT: {dest_full} was modified locally "
                f"(current {current_hash[:12]}, baseline {baseline_hash[:12]}, desired {desired_hash[:12]}). "
                f"Silent overwrite blocked. Reconcile changes before updating."
            )
            conflicts.append(item)

    def _preflight_mcp_config(self, item: dict, conflicts: list) -> None:
        src_full = item["src_full"]
        dest_full = item["dest_full"]
        dest_rel = item["dest_rel"]
        root_scope = item["root_scope"]

        if not os.path.isfile(src_full):
            item["status"] = "SOURCE_MISSING"
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            item["conflict"] = f"SOURCE_MISSING: Template {src_full} not found"
            conflicts.append(item)
            return

        try:
            tmpl_bytes = self._render_content(src_full, True)
            tmpl_json = json.loads(tmpl_bytes.decode("utf-8"))
            desired_serena = tmpl_json["mcpServers"]["serena"]
            if not isinstance(desired_serena, dict):
                raise ValueError("mcpServers.serena must be a JSON object")
        except Exception as e:
            item["status"] = "RENDER_ERROR"
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            item["conflict"] = f"INVALID_MCP_TEMPLATE: {src_full}: {e}"
            conflicts.append(item)
            return

        item["desired_entry"] = desired_serena
        item["desired_hash"] = canonical_json_sha256(_normalize_serena_entry(desired_serena))

        sec_err = self._validate_dest_security(dest_full, root_scope)
        if sec_err:
            item["status"], item["conflict"] = sec_err
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            conflicts.append(item)
            return

        manifest_entry = self.manifest.get("artifacts", {}).get(dest_rel) or {}
        managed_entries = manifest_entry.get("managed_entries") or {}
        baseline_serena_hash = (managed_entries.get("mcpServers.serena") or {}).get("installed_sha256")
        item["baseline_hash"] = baseline_serena_hash

        if not os.path.lexists(dest_full):
            item["status"] = "ABSENT"
            item["action"] = "CREATE"
            item["sync_state"] = "pending_create"
            return

        item["current_hash"] = sha256_file(dest_full)
        item["mode"] = oct(stat.S_IMODE(os.stat(dest_full).st_mode))
        try:
            with open(dest_full, "r", encoding="utf-8") as f:
                existing_data = json.load(f)
            if not isinstance(existing_data, dict):
                raise ValueError("Top-level MCP configuration must be a JSON object")
        except Exception as e:
            item["status"] = "MALFORMED_JSON_CONFLICT"
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            item["conflict"] = f"MALFORMED_JSON_CONFLICT: Failed parsing {dest_full}: {e}"
            conflicts.append(item)
            return

        servers = existing_data.get("mcpServers")
        if servers is not None and not isinstance(servers, dict):
            item["status"] = "INVALID_CONFIG_CONFLICT"
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            item["conflict"] = f"INVALID_CONFIG_CONFLICT: 'mcpServers' in {dest_full} must be a JSON object"
            conflicts.append(item)
            return

        if not servers or "serena" not in servers:
            item["status"] = "CONFIG_ENTRY_ABSENT"
            item["action"] = "UPDATE"
            item["sync_state"] = "pending_update"
            item["pre_change_present"] = False
            return

        existing_serena = servers["serena"]
        item["pre_change_present"] = True
        if _normalize_serena_entry(existing_serena) == _normalize_serena_entry(desired_serena):
            item["status"] = "UP_TO_DATE"
            item["action"] = "SKIP"
            item["sync_state"] = "synchronized"
            return

        current_serena_hash = canonical_json_sha256(_normalize_serena_entry(existing_serena))
        if baseline_serena_hash is not None and current_serena_hash == baseline_serena_hash:
            item["status"] = "MANAGED_CLEAN_UPDATE"
            item["action"] = "UPDATE"
            item["sync_state"] = "pending_update"
        elif self.adopt:
            item["status"] = "UNMANAGED_ADOPTABLE"
            item["action"] = "ADOPT_UPDATE"
            item["sync_state"] = "pending_update"
        else:
            item["status"] = "CONFLICTING_SERENA_CONFIG"
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            item["conflict"] = (
                f"CONFLICTING_SERENA_CONFIG: {dest_full} has conflicting 'mcpServers.serena' definition. "
                f"Silent overwrite blocked. Reconcile or use --adopt."
            )
            conflicts.append(item)

    def _preflight_settings_json(self, item: dict, conflicts: list, warnings: list) -> None:
        dest_full = item["dest_full"]
        root_scope = item["root_scope"]

        item["desired_value"] = AGY_DEFAULT_MODEL
        item["desired_hash"] = canonical_json_sha256({"model": AGY_DEFAULT_MODEL})

        sec_err = self._validate_dest_security(dest_full, root_scope)
        if sec_err:
            item["status"], item["conflict"] = sec_err
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            conflicts.append(item)
            return

        if not os.path.lexists(dest_full):
            item["status"] = "ABSENT"
            item["action"] = "CREATE"
            item["sync_state"] = "pending_create"
            item["pre_change_present"] = False
            item["pre_change_value"] = None
            return

        item["current_hash"] = sha256_file(dest_full)
        item["mode"] = oct(stat.S_IMODE(os.stat(dest_full).st_mode))
        try:
            with open(dest_full, "r", encoding="utf-8") as f:
                existing_data = json.load(f)
            if not isinstance(existing_data, dict):
                raise ValueError("Top-level settings.json must be a JSON object")
        except Exception as e:
            item["status"] = "MALFORMED_JSON_CONFLICT"
            item["action"] = "CONFLICT"
            item["sync_state"] = "conflicting"
            item["conflict"] = f"MALFORMED_JSON_CONFLICT: Failed parsing {dest_full}: {e}"
            conflicts.append(item)
            return

        has_model_key = "model" in existing_data
        current_model = existing_data.get("model")
        item["pre_change_present"] = has_model_key
        item["pre_change_value"] = current_model
        item["observed_model"] = current_model

        if current_model is None or (isinstance(current_model, str) and not current_model.strip()):
            item["status"] = "FIELD_ABSENT"
            item["action"] = "UPDATE"
            item["sync_state"] = "pending_update"
        elif current_model == AGY_DEFAULT_MODEL:
            item["status"] = "UP_TO_DATE"
            item["action"] = "SKIP"
            item["sync_state"] = "synchronized"
        elif isinstance(current_model, str) and current_model in AGY_HYDROGEN_MODELS:
            item["status"] = "RUNTIME_PRESERVED"
            item["action"] = "SKIP_PRESERVED"
            item["sync_state"] = "runtime_preserved"
        else:
            if self.adopt:
                item["status"] = "NON_HYDROGEN_MIGRATE"
                item["action"] = "ADOPT_UPDATE"
                item["sync_state"] = "pending_update"
            else:
                msg = (
                    f"NON_HYDROGEN_DEFAULT_PRESERVED: {dest_full} uses non-Hydrogen model "
                    f"{current_model!r}; preserved without overwriting (pass --adopt to migrate to {AGY_DEFAULT_MODEL!r})."
                )
                item["status"] = "NON_HYDROGEN_DEFAULT_PRESERVED"
                item["action"] = "SKIP_REPORTED"
                item["sync_state"] = "skipped"
                item["warning"] = msg
                warnings.append(msg)

    def preflight_scan(self) -> dict:
        """Inspect all artifacts in scope and classify planned actions, warnings, and conflicts."""
        if self.manifest.get("CORRUPTED"):
            return {
                "ok": False,
                "error": f"Corrupted or invalid baseline manifest at {self.manifest_path}: {self.manifest.get('error')}",
                "items": [],
                "conflicts": [],
                "warnings": [],
            }

        items: List[Dict[str, Any]] = []
        conflicts: List[Dict[str, Any]] = []
        warnings: List[str] = []

        for spec in self.artifacts:
            src_rel = spec["source_rel"]
            dest_spec = spec["dest_spec"]
            target_type = spec["target_type"]
            src_full = os.path.join(self.agents_root, src_rel) if src_rel else None

            if target_type == "global":
                dest_full = os.path.join(self.target_root, dest_spec)
                dest_rel = dest_spec
                root_scope = self.target_root
            else:
                dest_full = dest_spec
                dest_rel = dest_spec
                root_scope = os.path.dirname(os.path.dirname(os.path.dirname(dest_spec)))

            item: Dict[str, Any] = {
                "source_rel": src_rel,
                "dest_rel": dest_rel,
                "src_full": src_full,
                "dest_full": dest_full,
                "root_scope": root_scope,
                "mode": oct(spec["mode"]),
                "is_template": spec["is_template"],
                "target_type": target_type,
                "platform": spec["platform"],
                "ownership": spec["ownership"],
                "status": None,
                "action": None,
                "sync_state": None,
                "current_hash": None,
                "desired_hash": None,
                "baseline_hash": None,
                "conflict": None,
                "warning": None,
            }

            if spec["ownership"] == OWNERSHIP_IMMUTABLE:
                self._preflight_immutable(item, conflicts)
            elif spec["ownership"] == OWNERSHIP_CONFIG_ENTRY:
                self._preflight_mcp_config(item, conflicts)
            elif spec["ownership"] == OWNERSHIP_RUNTIME_FIELD:
                self._preflight_settings_json(item, conflicts, warnings)
            else:
                item["status"] = "INVALID_OWNERSHIP"
                item["action"] = "CONFLICT"
                item["sync_state"] = "conflicting"
                item["conflict"] = f"Unknown ownership classification: {spec['ownership']}"
                conflicts.append(item)

            items.append(item)

        ok = len(conflicts) == 0
        return {
            "ok": ok,
            "items": items,
            "conflicts": [c["conflict"] for c in conflicts],
            "warnings": warnings,
            "error": None if ok else f"Preflight validation failed with {len(conflicts)} blocking conflict(s)",
        }

    def _backup_existing(self, item: dict) -> str:
        dest_full = item["dest_full"]
        current_dest_hash = sha256_file(dest_full)
        if current_dest_hash != item["current_hash"]:
            raise RuntimeError(f"TOCTOU_HALT: Target {dest_full} was modified concurrently during deployment")

        rel_backup = item["dest_rel"].lstrip(os.sep)
        backup_target = os.path.join(self.backup_dir, rel_backup)
        os.makedirs(os.path.dirname(backup_target), exist_ok=True)
        shutil.copy2(dest_full, backup_target)
        return backup_target

    def _atomic_write_bytes(self, dest_full: str, payload: bytes, mode_int: int) -> None:
        dest_dir = os.path.dirname(dest_full)
        os.makedirs(dest_dir, exist_ok=True)
        temp_dest = None
        try:
            with tempfile.NamedTemporaryFile("wb", dir=dest_dir, delete=False) as tf:
                temp_dest = tf.name
                tf.write(payload)
                tf.flush()
                os.fsync(tf.fileno())
            os.chmod(temp_dest, mode_int)
            os.replace(temp_dest, dest_full)
            temp_dest = None
        finally:
            if temp_dest and os.path.exists(temp_dest):
                try:
                    os.unlink(temp_dest)
                except OSError:
                    pass

    def _build_mcp_payload(self, item: dict) -> Tuple[bytes, dict]:
        dest_full = item["dest_full"]
        src_full = item["src_full"]
        tmpl_bytes = self._render_content(src_full, True)
        tmpl_json = json.loads(tmpl_bytes.decode("utf-8"))
        desired_serena = tmpl_json["mcpServers"]["serena"]
        if canonical_json_sha256(_normalize_serena_entry(desired_serena)) != item["desired_hash"]:
            raise RuntimeError(f"SOURCE_MUTATED_HALT: Source template {src_full} changed during deployment")

        if os.path.lexists(dest_full):
            with open(dest_full, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise RuntimeError(f"TOCTOU_HALT: {dest_full} is no longer a JSON object")
            created_by_installer = False
        else:
            data = {}
            created_by_installer = True

        servers = data.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            raise RuntimeError(f"TOCTOU_HALT: 'mcpServers' in {dest_full} is not a JSON object")
        servers["serena"] = desired_serena

        rendered = (json.dumps(data, indent=2) + "\n").encode("utf-8")
        # Validate JSON round-trip before writing
        validated = json.loads(rendered.decode("utf-8"))
        if validated.get("mcpServers", {}).get("serena") != desired_serena:
            raise RuntimeError("JSON_VALIDATION_HALT: Serialized mcp_config.json failed validation")

        meta = {
            "created_by_installer": created_by_installer,
            "desired_serena_hash": canonical_json_sha256(desired_serena),
        }
        return rendered, meta

    def _build_settings_payload(self, item: dict) -> Tuple[bytes, dict]:
        dest_full = item["dest_full"]
        if os.path.lexists(dest_full):
            with open(dest_full, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise RuntimeError(f"TOCTOU_HALT: {dest_full} is no longer a JSON object")
            created_by_installer = False
        else:
            data = {}
            created_by_installer = True

        data["model"] = AGY_DEFAULT_MODEL
        rendered = (json.dumps(data, indent=2) + "\n").encode("utf-8")
        validated = json.loads(rendered.decode("utf-8"))
        if validated.get("model") != AGY_DEFAULT_MODEL:
            raise RuntimeError("JSON_VALIDATION_HALT: Serialized settings.json failed validation")

        meta = {"created_by_installer": created_by_installer}
        return rendered, meta

    def _record_manifest_entry(self, item: dict, now_iso: str, extra: Optional[dict] = None) -> None:
        dest_rel = item["dest_rel"]
        existing = self.manifest["artifacts"].get(dest_rel, {})
        managed_since = existing.get("managed_since", now_iso)
        created_flag = existing.get("created_by_installer")
        if extra and "created_by_installer" in extra:
            if dest_rel not in self.manifest["artifacts"]:
                created_flag = extra["created_by_installer"]
            elif created_flag is None:
                created_flag = extra["created_by_installer"]
        if created_flag is None:
            created_flag = item["action"] == "CREATE"

        ownership = item["ownership"]
        if ownership == OWNERSHIP_IMMUTABLE:
            self.manifest["artifacts"][dest_rel] = {
                "source_rel": item["source_rel"],
                "platform": item["platform"],
                "ownership": ownership,
                "sync_state": "synchronized",
                "file_hash_pinned": True,
                "created_by_installer": created_flag,
                "installed_sha256": item["desired_hash"],
                "installed_mode": item["mode"],
                "managed_since": managed_since,
                "last_updated": now_iso,
                "is_template": item["is_template"],
                "target_type": item["target_type"],
            }
        elif ownership == OWNERSHIP_CONFIG_ENTRY:
            prev_entry = (existing.get("managed_entries") or {}).get("mcpServers.serena") or {}
            pre_present = prev_entry.get("pre_change_present", item.get("pre_change_present", False))
            self.manifest["artifacts"][dest_rel] = {
                "source_rel": item["source_rel"],
                "platform": item["platform"],
                "ownership": ownership,
                "sync_state": "synchronized",
                "file_hash_pinned": False,
                "created_by_installer": created_flag,
                "installed_sha256": None,
                "installed_mode": item["mode"],
                "managed_entries": {
                    "mcpServers.serena": {
                        "installed_sha256": item["desired_hash"],
                        "pre_change_present": bool(pre_present),
                    }
                },
                "managed_since": managed_since,
                "last_updated": now_iso,
                "is_template": item["is_template"],
                "target_type": item["target_type"],
            }
        elif ownership == OWNERSHIP_RUNTIME_FIELD:
            prev_field = (existing.get("initialized_fields") or {}).get("model") or {}
            pre_present = prev_field.get("pre_change_present", item.get("pre_change_present", False))
            pre_val = prev_field.get("pre_change_value", item.get("pre_change_value"))
            if item["action"] in ("CREATE", "UPDATE", "ADOPT_UPDATE"):
                sync_state = "synchronized"
                observed_val = AGY_DEFAULT_MODEL
                field_status = "initialized"
            elif item["action"] == "SKIP_PRESERVED":
                sync_state = "runtime_preserved"
                observed_val = item.get("observed_model")
                field_status = "runtime_preserved"
            elif item["action"] == "SKIP_REPORTED":
                sync_state = "skipped"
                observed_val = item.get("observed_model")
                field_status = "non_hydrogen_preserved"
            else:
                sync_state = "synchronized"
                observed_val = AGY_DEFAULT_MODEL
                field_status = "initialized"

            self.manifest["artifacts"][dest_rel] = {
                "source_rel": item["source_rel"],
                "platform": item["platform"],
                "ownership": ownership,
                "sync_state": sync_state,
                "file_hash_pinned": False,
                "created_by_installer": created_flag,
                "installed_sha256": None,
                "installed_mode": item["mode"],
                "initialized_fields": {
                    "model": {
                        "initialized_value": AGY_DEFAULT_MODEL,
                        "observed_value": observed_val,
                        "pre_change_present": bool(pre_present),
                        "pre_change_value": pre_val,
                        "status": field_status,
                    }
                },
                "managed_since": managed_since,
                "last_updated": now_iso,
                "is_template": item["is_template"],
                "target_type": item["target_type"],
            }

    def _save_manifest_atomic(self) -> None:
        os.makedirs(os.path.dirname(self.manifest_path), exist_ok=True)
        tmp_manifest = f"{self.manifest_path}.tmp.{os.getpid()}"
        try:
            with open(tmp_manifest, "w", encoding="utf-8") as f:
                json.dump(self.manifest, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_manifest, self.manifest_path)
            tmp_manifest = None
        finally:
            if tmp_manifest and os.path.exists(tmp_manifest):
                try:
                    os.unlink(tmp_manifest)
                except OSError:
                    pass

    def run(self) -> dict:
        preflight = self.preflight_scan()
        if not preflight["ok"]:
            return {
                "success": False,
                "mode": self.mode,
                "scope": self.scope,
                "error": preflight["error"],
                "conflicts": preflight["conflicts"],
                "warnings": preflight.get("warnings", []),
                "summary": self._summarize(preflight),
                "preflight": preflight,
            }

        if self.mode == "dry-run":
            return {
                "success": True,
                "mode": "dry-run",
                "scope": self.scope,
                "warnings": preflight.get("warnings", []),
                "summary": self._summarize(preflight),
                "preflight": preflight,
            }

        # Apply mode
        self.acquire_lock()
        executed: List[str] = []
        manifest_dirty = False
        try:
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            self.manifest["version"] = max(int(self.manifest.get("version", 1)), 2)
            if self.manifest.get("installed_at") is None:
                self.manifest["installed_at"] = now_iso
            self.manifest["last_applied_at"] = now_iso

            for item in preflight["items"]:
                action = item["action"]
                ownership = item["ownership"]

                if action in ("CREATE", "UPDATE", "ADOPT_UPDATE"):
                    dest_full = item["dest_full"]
                    mode_int = int(item["mode"], 8)
                    extra_meta = None

                    if ownership == OWNERSHIP_IMMUTABLE:
                        src_full = item["src_full"]
                        payload = self._render_content(src_full, item["is_template"])
                        if sha256_bytes(payload) != item["desired_hash"]:
                            raise RuntimeError(
                                f"SOURCE_MUTATED_HALT: Source file {src_full} changed during deployment"
                            )
                    elif ownership == OWNERSHIP_CONFIG_ENTRY:
                        if os.path.exists(dest_full) and not os.path.islink(dest_full):
                            if sha256_file(dest_full) != item["current_hash"]:
                                raise RuntimeError(
                                    f"TOCTOU_HALT: Target {dest_full} was modified concurrently during deployment"
                                )
                        payload, extra_meta = self._build_mcp_payload(item)
                    elif ownership == OWNERSHIP_RUNTIME_FIELD:
                        if os.path.exists(dest_full) and not os.path.islink(dest_full):
                            if sha256_file(dest_full) != item["current_hash"]:
                                raise RuntimeError(
                                    f"TOCTOU_HALT: Target {dest_full} was modified concurrently during deployment"
                                )
                        payload, extra_meta = self._build_settings_payload(item)
                    else:
                        raise RuntimeError(f"Unsupported ownership classification: {ownership}")

                    if action == "CREATE" and os.path.lexists(dest_full):
                        raise RuntimeError(
                            f"TOCTOU_HALT: Target {dest_full} appeared concurrently during deployment"
                        )
                    if os.path.exists(dest_full) and not os.path.islink(dest_full):
                        self._backup_existing(item)

                    self._atomic_write_bytes(dest_full, payload, mode_int)
                    self._record_manifest_entry(item, now_iso, extra_meta)
                    manifest_dirty = True
                    executed.append(item["dest_rel"])

                elif action in ("SKIP", "SKIP_PRESERVED", "SKIP_REPORTED"):
                    existing = self.manifest["artifacts"].get(item["dest_rel"])
                    should_update_manifest = (
                        existing is None
                        or "ownership" not in existing
                        or existing.get("sync_state") != item["sync_state"]
                        # A stale pin on an up-to-date target would turn the next source change into a false conflict
                        or (ownership == OWNERSHIP_IMMUTABLE and existing.get("installed_sha256") != item["desired_hash"])
                        or (
                            ownership == OWNERSHIP_CONFIG_ENTRY
                            and ((existing.get("managed_entries") or {}).get("mcpServers.serena") or {}).get("installed_sha256")
                            != item["desired_hash"]
                        )
                        or (
                            ownership == OWNERSHIP_RUNTIME_FIELD
                            and (existing.get("initialized_fields", {}).get("model", {}).get("observed_value") != item.get("observed_model"))
                        )
                    )
                    if should_update_manifest:
                        self._record_manifest_entry(item, now_iso)
                        manifest_dirty = True

            self._save_manifest_atomic()
            manifest_dirty = False

            return {
                "success": True,
                "mode": "apply",
                "scope": self.scope,
                "executed": executed,
                "warnings": preflight.get("warnings", []),
                "backup_dir": self.backup_dir if os.path.exists(self.backup_dir) else None,
                "manifest_path": self.manifest_path,
                "summary": self._summarize(preflight),
                "preflight": preflight,
            }
        finally:
            if manifest_dirty:
                try:
                    self._save_manifest_atomic()
                except Exception:
                    pass
            self.release_lock()

    def _summarize(self, preflight: dict) -> dict:
        counts = {
            "CREATE": 0,
            "SKIP": 0,
            "SKIP_PRESERVED": 0,
            "SKIP_REPORTED": 0,
            "UPDATE": 0,
            "CONFLICT": 0,
            "ADOPT_UPDATE": 0,
        }
        for item in preflight.get("items", []):
            action = item.get("action")
            if action in counts:
                counts[action] += 1
        return counts


def main():
    parser = argparse.ArgumentParser(description="Safe Dotfiles Coding-Agent Configuration Installer")
    parser.add_argument("--apply", action="store_true", help="Execute deployment (default is dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="Preview planned deployment actions")
    parser.add_argument("--target-dir", default=os.path.expanduser("~"), help="Target root directory (default: $HOME)")
    parser.add_argument("--adopt", action="store_true", help="Explicitly adopt unmanaged or divergent configurations")
    parser.add_argument(
        "--scope",
        choices=["global", "agy", "projects", "all"],
        default="global",
        help="Deployment scope (global, agy, projects, or all)",
    )
    parser.add_argument("--project", help="Target a specific project (e.g. 42_webserv, Agenda, TenderOps)")
    parser.add_argument("--project-roots", help="Path to JSON file mapping project names to directories")
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose diagnostic output")
    parser.add_argument("--json", action="store_true", help="Output results in JSON format")

    args = parser.parse_args()

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    agents_root = repo_root
    target_root = os.path.abspath(args.target_dir)
    mode = "apply" if args.apply else "dry-run"

    project_roots_map = None
    if args.project_roots and os.path.isfile(args.project_roots):
        with open(args.project_roots, "r", encoding="utf-8") as f:
            project_roots_map = json.load(f)

    installer = SafeInstaller(
        agents_root=agents_root,
        target_root=target_root,
        mode=mode,
        adopt=args.adopt,
        verbose=args.verbose,
        scope=args.scope,
        project=args.project,
        project_roots=project_roots_map,
    )

    result = installer.run()

    if args.json:
        print(json.dumps(result, indent=2))
        sys.exit(0 if result["success"] else 1)

    print(f"=== Dotfiles Coding-Agent Installer: {mode.upper()} ===")
    print(f"Target Root: {target_root}")
    print(f"Agents Source: {agents_root}")
    print(f"Deployment Scope: {args.scope.upper()}{' (' + args.project + ')' if args.project else ''}\n")

    preflight = result.get("preflight", {})
    for item in preflight.get("items", []):
        action = item["action"]
        dest_rel = item["dest_rel"]
        ownership = item.get("ownership", OWNERSHIP_IMMUTABLE)
        if action == "SKIP":
            print(f"  [UP-TO-DATE] {dest_rel} ({ownership})")
        elif action == "SKIP_PRESERVED":
            print(f"  [RUNTIME PRESERVED] {dest_rel} -> {item.get('observed_model')!r} ({ownership})")
        elif action == "SKIP_REPORTED":
            print(f"  [REPORTED - PRESERVED] {dest_rel} -> {item.get('warning')}")
        elif action == "CREATE":
            print(f"  [WOULD CREATE] {dest_rel} (mode {item['mode']}, {ownership})")
        elif action == "UPDATE":
            print(f"  [WOULD UPDATE] {dest_rel} ({item.get('status')}, {ownership})")
        elif action == "ADOPT_UPDATE":
            print(f"  [WOULD ADOPT & UPDATE] {dest_rel} (--adopt authorized, {ownership})")
        elif action == "CONFLICT":
            print(f"  [BLOCKED CONFLICT] {dest_rel} -> {item['conflict']}")

    print("\n" + "=" * 70)
    if result["success"]:
        summary = result.get("summary", {})
        print(
            f"Preflight status: OK | Create: {summary.get('CREATE', 0)}, "
            f"Skip: {summary.get('SKIP', 0)}, "
            f"Preserved: {summary.get('SKIP_PRESERVED', 0)}, "
            f"Reported: {summary.get('SKIP_REPORTED', 0)}, "
            f"Update: {summary.get('UPDATE', 0)}, "
            f"Adopt: {summary.get('ADOPT_UPDATE', 0)}"
        )
        for w in result.get("warnings", []):
            print(f"  [WARNING] {w}")
        if mode == "dry-run":
            print("Dry-run preview complete. Zero files were modified.")
            print("To apply changes, rerun with --apply.")
        else:
            print("Deployment complete. Manifest updated.")
            if result.get("backup_dir"):
                print(f"Backups created at: {result['backup_dir']}")
        sys.exit(0)
    else:
        print(f"DEPLOYMENT HALTED: {result.get('error')}")
        for c in result.get("conflicts", []):
            print(f"  * {c}")
        sys.exit(1)


if __name__ == "__main__":
    main()
