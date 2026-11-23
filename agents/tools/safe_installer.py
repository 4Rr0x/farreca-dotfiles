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

MANIFEST_REL_PATH = ".config/agent-quality/dotfiles_manifest.json"
LOCK_REL_PATH = ".config/agent-quality/.dotfiles-install.lock"
BACKUP_BASE_REL = ".dotfiles-backup"

# Artifact definitions: (source_rel_to_agents, dest_rel_to_target, mode, is_template)
ARTIFACTS = [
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
    # 5. Cross-Agent Reusable Project Skills
    ("skills/cpp98_42_school/SKILL.md", ".agents/skills/cpp98_42_school/SKILL.md", 0o644, False),
    ("skills/concurrency_invariants/SKILL.md", ".agents/skills/concurrency_invariants/SKILL.md", 0o644, False),
    ("skills/api_contracts/SKILL.md", ".agents/skills/api_contracts/SKILL.md", 0o644, False),
]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(filepath: str) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class SafeInstaller:
    def __init__(self, agents_root: str, target_root: str, mode: str = "dry-run",
                 adopt: bool = False, verbose: bool = False):
        self.agents_root = os.path.abspath(agents_root)
        self.target_root = os.path.abspath(target_root)
        self.mode = mode  # "dry-run" or "apply"
        self.adopt = adopt
        self.verbose = verbose
        self.manifest_path = os.path.join(self.target_root, MANIFEST_REL_PATH)
        self.lock_path = os.path.join(self.target_root, LOCK_REL_PATH)
        self.timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
        self.backup_dir = os.path.join(self.target_root, BACKUP_BASE_REL, self.timestamp, "agents")
        self.manifest = self._load_manifest()

    def _load_manifest(self) -> dict:
        if not os.path.exists(self.manifest_path):
            return {
                "manifest_version": "1.0.0",
                "created_at": None,
                "updated_at": None,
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
            # Corrupted manifest
            return {"CORRUPTED": True, "error": str(e), "artifacts": {}}

    def _render_content(self, src_path: str, is_template: bool) -> bytes:
        with open(src_path, "rb") as f:
            raw = f.read()
        if is_template:
            text = raw.decode("utf-8")
            rendered = text.replace("{{HOME}}", self.target_root)
            return rendered.encode("utf-8")
        return raw

    def check_path_traversal(self, dest_path: str) -> bool:
        real_dest = os.path.realpath(os.path.abspath(dest_path))
        real_target = os.path.realpath(self.target_root)
        try:
            return os.path.commonpath([real_dest, real_target]) == real_target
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

        for src_rel, dest_rel, mode, is_template in ARTIFACTS:
            src_full = os.path.join(self.agents_root, src_rel)
            dest_full = os.path.join(self.target_root, dest_rel)

            item = {
                "source_rel": src_rel,
                "dest_rel": dest_rel,
                "src_full": src_full,
                "dest_full": dest_full,
                "mode": oct(mode),
                "is_template": is_template,
                "status": None,
                "action": None,
                "current_hash": None,
                "desired_hash": None,
                "baseline_hash": None,
                "conflict": None,
            }

            # Verify source exists
            if not os.path.isfile(src_full):
                item["conflict"] = f"SOURCE_MISSING: Source file {src_full} not found"
                conflicts.append(item)
                items.append(item)
                continue

            # Compute desired hash
            try:
                desired_bytes = self._render_content(src_full, is_template)
                desired_hash = sha256_bytes(desired_bytes)
                item["desired_hash"] = desired_hash
            except Exception as e:
                item["conflict"] = f"RENDER_ERROR: Failed rendering {src_rel}: {e}"
                conflicts.append(item)
                items.append(item)
                continue

            # Path traversal check
            if not self.check_path_traversal(dest_full):
                item["conflict"] = f"PATH_TRAVERSAL: Destination {dest_full} escapes {self.target_root}"
                conflicts.append(item)
                items.append(item)
                continue

            # Check if destination exists
            dest_exists = os.path.lexists(dest_full)
            managed_info = self.manifest["artifacts"].get(dest_rel)
            baseline_hash = managed_info.get("installed_sha256") if managed_info else None
            item["baseline_hash"] = baseline_hash

            if not dest_exists:
                item["status"] = "DOES_NOT_EXIST"
                item["action"] = "CREATE"
            else:
                # Target exists: inspect file type
                is_symlink = os.path.islink(dest_full)
                if is_symlink:
                    # Check symlink target
                    link_target = os.readlink(dest_full)
                    real_target = os.path.realpath(dest_full)
                    real_root = os.path.realpath(self.target_root)
                    if not (real_target == real_root or real_target.startswith(real_root + os.sep)):
                        item["conflict"] = f"SYMLINK_ESCAPE: Symlink {dest_full} points outside target root ({link_target})"
                        conflicts.append(item)
                        items.append(item)
                        continue

                # Check if it's a regular file (or symlink to regular file)
                if not os.path.isfile(dest_full) and not is_symlink:
                    item["conflict"] = f"UNEXPECTED_TYPE: Destination {dest_full} exists but is not a regular file or symlink"
                    conflicts.append(item)
                    items.append(item)
                    continue

                # Compute current hash
                try:
                    current_hash = sha256_file(dest_full)
                    item["current_hash"] = current_hash
                except Exception as e:
                    item["conflict"] = f"READ_ERROR: Cannot compute hash of {dest_full}: {e}"
                    conflicts.append(item)
                    items.append(item)
                    continue

                # Evaluation against state transition rules:
                if current_hash == desired_hash:
                    # Content already matches desired
                    item["status"] = "MATCHES_DESIRED"
                    item["action"] = "SKIP"
                elif managed_info is not None:
                    # It is recorded in manifest as managed
                    if current_hash == baseline_hash:
                        # Unchanged by user; managed update from dotfiles
                        item["status"] = "MATCHES_BASELINE"
                        item["action"] = "UPDATE"
                    else:
                        # Divergent from recorded baseline! User changed it locally!
                        item["status"] = "DIVERGENT_FROM_BASELINE"
                        item["action"] = "CONFLICT"
                        item["conflict"] = (
                            f"LOCALLY_MODIFIED_CONFLICT: Target {dest_rel} differs from managed baseline "
                            f"(current={current_hash[:12]}, baseline={baseline_hash[:12]}, desired={desired_hash[:12]}). "
                            "Local changes would be clobbered."
                        )
                        conflicts.append(item)
                else:
                    # File exists on host but has NO trusted management record!
                    if self.adopt:
                        item["status"] = "UNMANAGED_EXPLICIT_ADOPT"
                        item["action"] = "ADOPT_UPDATE"
                    else:
                        item["status"] = "UNMANAGED_EXISTS"
                        item["action"] = "CONFLICT"
                        item["conflict"] = (
                            f"UNMANAGED_FILE_CONFLICT: Target {dest_rel} exists without a dotfiles management record "
                            f"(current={current_hash[:12]}, desired={desired_hash[:12]}). "
                            "Silent adoption or overwrite is forbidden. Requires explicit reconciliation or --adopt."
                        )
                        conflicts.append(item)

            items.append(item)

        return {
            "ok": len(conflicts) == 0,
            "items": items,
            "conflicts": conflicts,
        }

    def acquire_lock(self):
        os.makedirs(os.path.dirname(self.lock_path), exist_ok=True)
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(f"pid={os.getpid()}\ntimestamp={self.timestamp}\n")
            return True
        except OSError as e:
            if e.errno == errno.EEXIST:
                # Check if locking process is alive
                try:
                    with open(self.lock_path, "r") as f:
                        content = f.read()
                    pid = None
                    for line in content.splitlines():
                        if line.startswith("pid="):
                            pid = int(line.split("=")[1])
                    if pid and pid > 0:
                        os.kill(pid, 0)
                        # Process is still running!
                        raise RuntimeError(f"Concurrent deployment in progress: lock held by active PID {pid} at {self.lock_path}")
                except (OSError, ValueError):
                    # Stale lock
                    os.unlink(self.lock_path)
                    return self.acquire_lock()
            raise

    def release_lock(self):
        if os.path.exists(self.lock_path):
            try:
                os.unlink(self.lock_path)
            except OSError:
                pass

    def run(self) -> dict:
        preflight = self.preflight_scan()
        if not preflight["ok"]:
            if self.mode == "apply":
                return {
                    "success": False,
                    "mode": self.mode,
                    "error": "PREFLIGHT_FAILED: Blocking conflicts found. Deployment halted closed.",
                    "conflicts": [c.get("conflict") for c in preflight.get("conflicts", [])],
                    "preflight": preflight,
                }

        if self.mode == "dry-run":
            return {
                "success": True,
                "mode": "dry-run",
                "preflight": preflight,
                "summary": self._summarize(preflight),
            }

        # Apply mode: Must pass preflight with zero conflicts
        self.acquire_lock()
        try:
            executed = []
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            if not self.manifest.get("created_at"):
                self.manifest["created_at"] = now_iso
            self.manifest["updated_at"] = now_iso

            for item in preflight["items"]:
                action = item["action"]
                if action == "SKIP":
                    # Record in manifest if not present (adoption of matching file)
                    dest_rel = item["dest_rel"]
                    if dest_rel not in self.manifest["artifacts"]:
                        self.manifest["artifacts"][dest_rel] = {
                            "source_rel": item["source_rel"],
                            "installed_sha256": item["desired_hash"],
                            "installed_mode": item["mode"],
                            "managed_since": now_iso,
                            "last_updated": now_iso,
                            "is_template": item["is_template"],
                        }
                    continue

                if action in ("CREATE", "UPDATE", "ADOPT_UPDATE"):
                    dest_full = item["dest_full"]
                    src_full = item["src_full"]

                    # 1. TOCTOU Revalidation: recheck target state immediately before mutation
                    if os.path.lexists(dest_full):
                        current_now = sha256_file(dest_full)
                        if current_now != item["current_hash"]:
                            raise RuntimeError(
                                f"TOCTOU_HALT: Target {item['dest_rel']} changed between preflight and execution "
                                f"(was {item['current_hash']}, now {current_now}). Halting immediately."
                            )

                    # 2. Source revalidation: ensure source didn't change
                    src_rendered_now = self._render_content(src_full, item["is_template"])
                    if sha256_bytes(src_rendered_now) != item["desired_hash"]:
                        raise RuntimeError(
                            f"SOURCE_MUTATED_HALT: Source {item['source_rel']} changed during deployment. Halting immediately."
                        )

                    # 3. Pre-change backup if destination exists
                    if os.path.lexists(dest_full):
                        backup_target = os.path.join(self.backup_dir, item["dest_rel"])
                        os.makedirs(os.path.dirname(backup_target), exist_ok=True)
                        shutil.copy2(dest_full, backup_target)

                    # 4. Atomic write
                    dest_dir = os.path.dirname(dest_full)
                    os.makedirs(dest_dir, exist_ok=True)

                    mode_int = int(item["mode"], 8)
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

                    # 5. Update manifest record
                    self.manifest["artifacts"][item["dest_rel"]] = {
                        "source_rel": item["source_rel"],
                        "installed_sha256": item["desired_hash"],
                        "installed_mode": item["mode"],
                        "managed_since": self.manifest["artifacts"].get(item["dest_rel"], {}).get("managed_since", now_iso),
                        "last_updated": now_iso,
                        "is_template": item["is_template"],
                    }
                    executed.append(item["dest_rel"])

            # 6. Save manifest atomically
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
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose diagnostic output")
    parser.add_argument("--json", action="store_true", help="Output results in JSON format")

    args = parser.parse_args()

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    agents_root = repo_root
    target_root = os.path.abspath(args.target_dir)
    mode = "apply" if args.apply else "dry-run"

    installer = SafeInstaller(
        agents_root=agents_root,
        target_root=target_root,
        mode=mode,
        adopt=args.adopt,
        verbose=args.verbose,
    )

    result = installer.run()

    if args.json:
        print(json.dumps(result, indent=2))
        sys.exit(0 if result["success"] else 1)

    print(f"=== Dotfiles Coding-Agent Installer: {mode.upper()} ===")
    print(f"Target Root: {target_root}")
    print(f"Agents Source: {agents_root}\n")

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
