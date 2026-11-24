#!/usr/bin/env python3
"""
safe_installer.py — Core Engine for Dotfiles Coding-Agent Configuration Deployment

Implements strict state-transition guarantees:
  - Never silently overwrites, deletes, or replaces configurations.
  - Distinguishes unmanaged files from managed baseline files.
  - Halts closed on divergent user modifications or unmanaged files.
  - Verifies hashes at preflight and immediately before mutation (anti-TOCTOU).
  - Traps symlink escapes and unexpected file types.
  - Enforces process locking to prevent concurrent deployments.
  - Maintains a cryptographic manifest of all managed artifacts.
  - Declarative skill deployment: separates GLOBAL_AUTO, GLOBAL_MANUAL, PROJECT_AUTO, PROJECT_MANUAL.
"""

import argparse
import datetime
import errno
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from typing import Dict, Any, List, Tuple, Optional

MANIFEST_REL_PATH = ".config/agent-quality/dotfiles_manifest.json"
LOCK_REL_PATH = ".config/agent-quality/.dotfiles-install.lock"
BACKUP_BASE_REL = ".dotfiles-backup"

# 21 Core Global Non-Skill Artifacts: (source_rel_to_agents, dest_rel_to_target, mode, is_template)
BASE_ARTIFACTS = [
    # 1. Policies & Engineering Standards
    ("policies/rollback-policy.md", ".config/agent-quality/rollback-policy.md", 0o644, False),
    ("policies/engineering-policy.md", ".config/agent-quality/engineering-policy.md", 0o644, False),
    ("shared/AGENTS.md", "AGENTS.md", 0o644, False),
    ("shared/GEMINI.md", "GEMINI.md", 0o644, False),
    # 2. Safety Tools
    ("tools/guarded_rollback.py", ".config/agent-quality/tools/guarded_rollback.py", 0o755, False),
    # 3. Claude Code Architecture
    ("claude/CLAUDE.md", ".claude/CLAUDE.md", 0o644, False),
    ("claude/agents/auditor.md", ".claude/agents/auditor.md", 0o644, False),
    ("claude/agents/implementer.md", ".claude/agents/implementer.md", 0o644, False),
    ("claude/agents/orchestrator.md", ".claude/agents/orchestrator.md", 0o644, False),
    ("claude/agents/researcher.md", ".claude/agents/researcher.md", 0o644, False),
    ("claude/scripts/statusline.sh", ".claude/scripts/statusline.sh", 0o755, False),
    ("claude/hooks/opus_gate.py", ".claude/hooks/opus_gate.py", 0o755, False),
    ("claude/hooks/serena_guard.py", ".claude/hooks/serena_guard.py", 0o755, False),
    ("claude/hooks/evidence_hook.py", ".claude/hooks/evidence_hook.py", 0o755, False),
    ("claude/templates/settings.json.template", ".claude/settings.json.template", 0o644, True),
    # 4. Codex Architecture
    ("codex/AGENTS.md", ".codex/AGENTS.md", 0o644, False),
    ("codex/agents/luna_implementer.toml", ".codex/agents/luna_implementer.toml", 0o644, False),
    ("codex/hooks/serena_remind_advisory.py", ".codex/hooks/serena_remind_advisory.py", 0o755, False),
    ("codex/rules/default.rules.template", ".codex/rules/default.rules.template", 0o644, True),
    ("codex/templates/config.toml.template", ".codex/config.toml.template", 0o644, True),
    ("codex/templates/hooks.json.template", ".codex/hooks.json.template", 0o644, True),
    # 5. AGY Hydrogen Architecture
    ("agy/agents/researcher/agent.md", ".gemini/config/agents/researcher/agent.md", 0o644, False),
    ("agy/agents/implementer-lite/agent.md", ".gemini/config/agents/implementer-lite/agent.md", 0o644, False),
    ("agy/agents/implementer/agent.md", ".gemini/config/agents/implementer/agent.md", 0o644, False),
    ("agy/agents/planner/agent.md", ".gemini/config/agents/planner/agent.md", 0o644, False),
    ("agy/agents/reviewer/agent.md", ".gemini/config/agents/reviewer/agent.md", 0o644, False),
    ("agy/bin/agy-role", ".gemini/config/bin/agy-role", 0o755, False),
    ("agy/hooks/readonly_guard.py", ".gemini/config/hooks/readonly_guard.py", 0o755, False),
    ("agy/hooks/hooks.json", ".gemini/config/hooks.json", 0o644, False),
    ("agy/templates/mcp_config.json.template", ".gemini/config/mcp_config.json.template", 0o644, True),
]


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

    def _build_artifacts_list(self) -> List[Tuple[str, str, int, bool, str]]:
        """
        Builds list of artifacts:
        (source_rel, dest_rel_or_abs, mode, is_template, target_type)
        target_type is 'global' or 'project'
        """
        result = []

        # 1. Base global artifacts
        if self.scope in ("global", "all"):
            for src_rel, dest_rel, mode, is_tmpl in BASE_ARTIFACTS:
                result.append((src_rel, dest_rel, mode, is_tmpl, "global"))

            # Registry JSON deployed globally for reference
            reg_rel = "skills/registry.json"
            if os.path.isfile(os.path.join(self.agents_root, reg_rel)):
                result.append((reg_rel, ".config/agent-quality/skills_registry.json", 0o644, False, "global"))

            # Global skills from registry
            for s in self.registry.get("skills", []):
                scope = s.get("scope", "")
                if scope in ("GLOBAL_AUTO", "GLOBAL_MANUAL"):
                    src = s.get("canonical_source")
                    skill_id = s.get("id")
                    if src and os.path.isfile(os.path.join(self.agents_root, src)):
                        dest = f".agents/skills/{skill_id}/SKILL.md"
                        result.append((src, dest, 0o644, False, "global"))

                        # Helper scripts if present
                        skill_dir = os.path.dirname(os.path.join(self.agents_root, src))
                        scripts_dir = os.path.join(skill_dir, "scripts")
                        if os.path.isdir(scripts_dir):
                            for sc in os.listdir(scripts_dir):
                                sc_rel = os.path.join(os.path.dirname(src), "scripts", sc)
                                sc_dest = f".agents/skills/{skill_id}/scripts/{sc}"
                                result.append((sc_rel, sc_dest, 0o755, False, "global"))

                        # Agent-specific platform configs (e.g. openai.yaml for Codex) if present
                        agents_cfg_dir = os.path.join(skill_dir, "agents")
                        if os.path.isdir(agents_cfg_dir):
                            for ac in os.listdir(agents_cfg_dir):
                                ac_rel = os.path.join(os.path.dirname(src), "agents", ac)
                                ac_dest = f".agents/skills/{skill_id}/agents/{ac}"
                                result.append((ac_rel, ac_dest, 0o644, False, "global"))

        # 2. Project skills
        if self.scope in ("projects", "all") or self.project:
            target_projects = [self.project] if self.project and self.project != "all" else list(self.project_roots.keys())
            for s in self.registry.get("skills", []):
                scope = s.get("scope", "")
                if scope in ("PROJECT_AUTO", "PROJECT_MANUAL"):
                    eligible = s.get("eligible_projects", [])
                    src = s.get("canonical_source")
                    skill_id = s.get("id")
                    for p in target_projects:
                        if p in eligible or "*" in eligible:
                            p_root = self.project_roots.get(p)
                            if p_root and os.path.isdir(p_root):
                                p_dest = os.path.join(p_root, ".agents", "skills", skill_id, "SKILL.md")
                                result.append((src, p_dest, 0o644, False, "project"))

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
                "version": 1,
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

    def preflight_scan(self) -> dict:
        """Inspect all artifacts and classify planned actions and conflicts."""
        if self.manifest.get("CORRUPTED"):
            return {
                "ok": False,
                "error": f"Corrupted or invalid baseline manifest at {self.manifest_path}: {self.manifest.get('error')}",
                "items": [],
            }

        items = []
        conflicts = []

        for src_rel, dest_spec, mode, is_template, target_type in self.artifacts:
            src_full = os.path.join(self.agents_root, src_rel)
            if target_type == "global":
                dest_full = os.path.join(self.target_root, dest_spec)
                dest_rel = dest_spec
                root_scope = self.target_root
            else:
                dest_full = dest_spec
                dest_rel = dest_spec
                root_scope = os.path.dirname(os.path.dirname(os.path.dirname(dest_spec)))

            item = {
                "source_rel": src_rel,
                "dest_rel": dest_rel,
                "src_full": src_full,
                "dest_full": dest_full,
                "mode": oct(mode),
                "is_template": is_template,
                "target_type": target_type,
                "status": None,
                "action": None,
                "current_hash": None,
                "desired_hash": None,
                "baseline_hash": None,
                "conflict": None,
            }

            if not os.path.isfile(src_full):
                item["conflict"] = f"SOURCE_MISSING: Source file {src_full} not found"
                conflicts.append(item)
                items.append(item)
                continue

            try:
                desired_bytes = self._render_content(src_full, is_template)
                desired_hash = sha256_bytes(desired_bytes)
                item["desired_hash"] = desired_hash
            except Exception as e:
                item["conflict"] = f"RENDER_ERROR: Failed rendering {src_rel}: {e}"
                conflicts.append(item)
                items.append(item)
                continue

            if not self.check_path_traversal(dest_full, root_scope):
                item["conflict"] = f"PATH_TRAVERSAL: Destination {dest_full} escapes {root_scope}"
                conflicts.append(item)
                items.append(item)
                continue

            # Check filesystem state
            dest_exists = os.path.lexists(dest_full)
            is_symlink = os.path.islink(dest_full)
            is_dir = os.path.isdir(dest_full) and not is_symlink
            is_file = os.path.isfile(dest_full) and not is_symlink

            manifest_entry = self.manifest.get("artifacts", {}).get(dest_rel)
            baseline_hash = manifest_entry.get("installed_sha256") if manifest_entry else None
            item["baseline_hash"] = baseline_hash

            if not dest_exists:
                item["status"] = "ABSENT"
                item["action"] = "CREATE"
            elif is_symlink:
                item["status"] = "SYMLINK"
                item["action"] = "CONFLICT"
                item["conflict"] = f"SYMLINK_ESCAPE: Destination {dest_full} is a symlink"
                conflicts.append(item)
            elif is_dir:
                item["status"] = "DIRECTORY"
                item["action"] = "CONFLICT"
                item["conflict"] = f"UNEXPECTED_TYPE: Destination {dest_full} exists as a directory"
                conflicts.append(item)
            elif is_file:
                current_hash = sha256_file(dest_full)
                item["current_hash"] = current_hash

                if current_hash == desired_hash:
                    item["status"] = "UP_TO_DATE"
                    item["action"] = "SKIP"
                else:
                    if baseline_hash is None:
                        if self.adopt:
                            item["status"] = "UNMANAGED_ADOPTABLE"
                            item["action"] = "ADOPT_UPDATE"
                        else:
                            item["status"] = "UNMANAGED_CONFLICT"
                            item["action"] = "CONFLICT"
                            item["conflict"] = (
                                f"UNMANAGED_FILE_CONFLICT: {dest_full} exists with divergent content "
                                f"(current {current_hash[:12]}, desired {desired_hash[:12]}). "
                                f"Silent overwrite blocked. Reconcile or use --adopt."
                            )
                            conflicts.append(item)
                    elif current_hash == baseline_hash:
                        item["status"] = "MANAGED_CLEAN_UPDATE"
                        item["action"] = "UPDATE"
                    else:
                        item["status"] = "LOCALLY_MODIFIED_CONFLICT"
                        item["action"] = "CONFLICT"
                        item["conflict"] = (
                            f"LOCALLY_MODIFIED_CONFLICT: {dest_full} was modified locally "
                            f"(current {current_hash[:12]}, baseline {baseline_hash[:12]}, desired {desired_hash[:12]}). "
                            f"Silent overwrite blocked. Reconcile changes before updating."
                        )
                        conflicts.append(item)
            else:
                item["status"] = "SPECIAL_FILE"
                item["action"] = "CONFLICT"
                item["conflict"] = f"UNEXPECTED_TYPE: Destination {dest_full} is a special device/FIFO"
                conflicts.append(item)

            items.append(item)

        ok = len(conflicts) == 0
        return {
            "ok": ok,
            "items": items,
            "conflicts": [c["conflict"] for c in conflicts],
            "error": None if ok else f"Preflight validation failed with {len(conflicts)} blocking conflict(s)",
        }

    def run(self) -> dict:
        preflight = self.preflight_scan()
        if not preflight["ok"]:
            return {
                "success": False,
                "mode": self.mode,
                "error": preflight["error"],
                "conflicts": preflight["conflicts"],
                "preflight": preflight,
            }

        if self.mode == "dry-run":
            return {
                "success": True,
                "mode": "dry-run",
                "summary": self._summarize(preflight),
                "preflight": preflight,
            }

        # Apply mode
        self.acquire_lock()
        try:
            executed = []
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

            for item in preflight["items"]:
                action = item["action"]
                if action in ("CREATE", "UPDATE", "ADOPT_UPDATE"):
                    dest_full = item["dest_full"]
                    src_full = item["src_full"]
                    mode_int = int(item["mode"], 8)
                    dest_dir = os.path.dirname(dest_full)
                    os.makedirs(dest_dir, exist_ok=True)

                    # 1. Anti-TOCTOU Source Revalidation
                    src_rendered_now = self._render_content(src_full, item["is_template"])
                    if sha256_bytes(src_rendered_now) != item["desired_hash"]:
                        raise RuntimeError(f"SOURCE_MUTATED_HALT: Source file {src_full} changed during deployment")

                    # 2. Pre-change Backup if replacing existing file
                    if os.path.exists(dest_full) and not os.path.islink(dest_full):
                        # Anti-TOCTOU Dest Revalidation
                        current_dest_hash = sha256_file(dest_full)
                        if current_dest_hash != item["current_hash"]:
                            raise RuntimeError(f"TOCTOU_HALT: Target {dest_full} was modified concurrently during deployment")

                        os.makedirs(self.backup_dir, exist_ok=True)
                        backup_target = os.path.join(self.backup_dir, os.path.basename(dest_full))
                        shutil.copy2(dest_full, backup_target)

                    # 3. Write via NamedTemporaryFile + fsync + os.replace
                    temp_dest = None
                    try:
                        with tempfile.NamedTemporaryFile("wb", dir=dest_dir, delete=False) as tf:
                            temp_dest = tf.name
                            tf.write(src_rendered_now)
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

                    # 4. Update manifest record
                    self.manifest["artifacts"][item["dest_rel"]] = {
                        "source_rel": item["source_rel"],
                        "installed_sha256": item["desired_hash"],
                        "installed_mode": item["mode"],
                        "managed_since": self.manifest["artifacts"].get(item["dest_rel"], {}).get("managed_since", now_iso),
                        "last_updated": now_iso,
                        "is_template": item["is_template"],
                        "target_type": item["target_type"],
                    }
                    executed.append(item["dest_rel"])
                elif action == "SKIP":
                    # Adopt existing matching file into baseline ledger if not yet recorded
                    if item["dest_rel"] not in self.manifest["artifacts"]:
                        self.manifest["artifacts"][item["dest_rel"]] = {
                            "source_rel": item["source_rel"],
                            "installed_sha256": item["desired_hash"],
                            "installed_mode": item["mode"],
                            "managed_since": now_iso,
                            "last_updated": now_iso,
                            "is_template": item["is_template"],
                            "target_type": item["target_type"],
                        }

            # 5. Save manifest atomically
            os.makedirs(os.path.dirname(self.manifest_path), exist_ok=True)
            tmp_manifest = self.manifest_path + ".tmp"
            with open(tmp_manifest, "w", encoding="utf-8") as f:
                json.dump(self.manifest, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_manifest, self.manifest_path)

            return {
                "success": True,
                "mode": "apply",
                "executed": executed,
                "backup_dir": self.backup_dir if os.path.exists(self.backup_dir) else None,
                "manifest_path": self.manifest_path,
                "summary": self._summarize(preflight),
                "preflight": preflight,
            }
        finally:
            self.release_lock()

    def _summarize(self, preflight: dict) -> dict:
        counts = {"CREATE": 0, "SKIP": 0, "UPDATE": 0, "CONFLICT": 0, "ADOPT_UPDATE": 0}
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
    parser.add_argument("--adopt", action="store_true", help="Explicitly adopt unmanaged existing configurations")
    parser.add_argument("--scope", choices=["global", "projects", "all"], default="global", help="Deployment scope")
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
        if action == "SKIP":
            print(f"  [UP-TO-DATE] {dest_rel}")
        elif action == "CREATE":
            print(f"  [WOULD CREATE] {dest_rel} (mode {item['mode']})")
        elif action == "UPDATE":
            print(f"  [WOULD UPDATE] {dest_rel} (baseline match -> upgrade allowed)")
        elif action == "ADOPT_UPDATE":
            print(f"  [WOULD ADOPT & UPDATE] {dest_rel} (--adopt authorized)")
        elif action == "CONFLICT":
            print(f"  [BLOCKED CONFLICT] {dest_rel} -> {item['conflict']}")

    print("\n" + "=" * 70)
    if result["success"]:
        summary = result.get("summary", {})
        print(f"Preflight status: OK | Create: {summary.get('CREATE', 0)}, Skip: {summary.get('SKIP', 0)}, Update: {summary.get('UPDATE', 0)}")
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
