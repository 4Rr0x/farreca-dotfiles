#!/usr/bin/env python3
"""
guarded_rollback.py - Reusable, Hash-Guarded Configuration Recovery Utility
Author: AGY (Harness² Stage 7B.2a)
Version: 1.0.0
Authoritative Policy: ~/.config/agent-quality/rollback-policy.md

Enforces non-destructive, verifiable rollback:
- Dry-run by default (--apply required for execution)
- Two-phase execution: complete preflight check before any filesystem modification
- Strict current-state SHA-256 validation (anti-clobber protection)
- Backup integrity SHA-256 validation
- Canonical path traversal & symlink escape containment
- Directory manifest validation & quarantine-based directory rollback
- Permission preservation (exact octal modes)
- Fail-closed atomicity with zero unconditional destructive fallbacks
"""

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def compute_sha256(filepath: str) -> str:
    """Compute SHA-256 hash of a regular file."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def canonicalize_path(p: str) -> str:
    """Resolve absolute path without resolving terminal symlink if it exists."""
    p_obj = Path(p).expanduser()
    # Resolve parent to avoid traversal, but keep terminal name
    parent_resolved = p_obj.parent.resolve()
    return str(parent_resolved / p_obj.name)


def is_path_within_roots(target: str, permitted_roots: List[str]) -> bool:
    """Verify target path (or its parent if it is a symlink) is strictly contained within permitted roots."""
    try:
        p = Path(target)
        if p.is_symlink() or not p.exists():
            target_check = p.parent.resolve()
        else:
            target_check = p.resolve()
        for root in permitted_roots:
            root_resolved = Path(root).resolve()
            if target_check == root_resolved or root_resolved in target_check.parents:
                return True
    except Exception:
        return False
    return False


class RollbackError(Exception):
    """Base exception for rollback verification failures."""
    pass


class PreflightResult:
    def __init__(self, artifact_id: str, action: str, status: str, message: str, details: Optional[Dict[str, Any]] = None):
        self.artifact_id = artifact_id
        self.action = action  # 'restore_file', 'remove_file', 'remove_symlink', 'quarantine_directory', 'already_satisfied', 'noop'
        self.status = status  # 'READY', 'ALREADY_SATISFIED', 'BLOCKED', 'ERROR'
        self.message = message
        self.details = details or {}

    def is_executable(self) -> bool:
        return self.status == "READY"

    def is_safe(self) -> bool:
        return self.status in ("READY", "ALREADY_SATISFIED")


class GuardedRollbackEngine:
    def __init__(self, manifest_data: Dict[str, Any], manifest_dir: str):
        self.manifest = manifest_data
        self.manifest_dir = manifest_dir
        self._validate_manifest_schema()
        self.permitted_roots = [
            str(Path(r).expanduser().resolve())
            for r in self.manifest.get("permitted_roots", [str(Path.home())])
        ]
        quarantine_raw = self.manifest.get("quarantine_directory", "~/.agent-configs-quarantine")
        self.quarantine_dir = str(Path(quarantine_raw).expanduser().resolve())

    def _validate_manifest_schema(self):
        """Strict validation of manifest schema version and required fields."""
        if not isinstance(self.manifest, dict):
            raise RollbackError("Manifest must be a JSON object.")
        if self.manifest.get("schema_version") != "1.0.0":
            raise RollbackError(f"Unsupported schema_version: {self.manifest.get('schema_version')}. Expected '1.0.0'.")
        if "artifacts" not in self.manifest or not isinstance(self.manifest["artifacts"], list):
            raise RollbackError("Manifest must contain an 'artifacts' array.")
        if len(self.manifest["artifacts"]) == 0:
            raise RollbackError("Manifest 'artifacts' array cannot be empty.")

        for idx, art in enumerate(self.manifest["artifacts"]):
            if not isinstance(art, dict):
                raise RollbackError(f"Artifact #{idx} is not an object.")
            for req in ("id", "target_path", "artifact_type", "operation"):
                if req not in art:
                    raise RollbackError(f"Artifact #{idx} missing required field: '{req}'.")
            if art["artifact_type"] not in ("file", "symlink", "directory"):
                raise RollbackError(f"Artifact #{idx} has invalid artifact_type: '{art['artifact_type']}'.")
            if art["operation"] not in ("restore_file", "remove_file", "remove_symlink", "quarantine_directory"):
                raise RollbackError(f"Artifact #{idx} has invalid operation: '{art['operation']}'.")

    def preflight_artifact(self, art: Dict[str, Any]) -> PreflightResult:
        art_id = art["id"]
        op = art["operation"]
        atype = art["artifact_type"]
        raw_target = art["target_path"]

        # Resolve target path without dereferencing terminal symlink
        if not os.path.isabs(raw_target):
            raw_full = str((Path(self.manifest_dir) / raw_target).expanduser())
        else:
            raw_full = str(Path(raw_target).expanduser())
        target = canonicalize_path(raw_full)

        # Path traversal and root containment of the target itself
        if not is_path_within_roots(target, self.permitted_roots):
            return PreflightResult(
                art_id, op, "ERROR",
                f"Path traversal detected: target '{target}' outside permitted roots {self.permitted_roots}."
            )

        if art.get("requires_manual_reconciliation", False):
            return PreflightResult(
                art_id, op, "BLOCKED",
                f"Artifact flagged for mandatory manual reconciliation: {art.get('reconciliation_reason', 'Unspecified')}"
            )

        # Dispatch based on operation
        if op == "restore_file":
            return self._preflight_restore_file(art, target)
        elif op == "remove_file":
            return self._preflight_remove_file(art, target)
        elif op == "remove_symlink":
            return self._preflight_remove_symlink(art, target)
        elif op == "quarantine_directory":
            return self._preflight_quarantine_directory(art, target)
        else:
            return PreflightResult(art_id, op, "ERROR", f"Unknown operation '{op}'.")

    def _preflight_restore_file(self, art: Dict[str, Any], target: str) -> PreflightResult:
        art_id = art["id"]
        backup_raw = art.get("backup_path")
        if not backup_raw:
            return PreflightResult(art_id, "restore_file", "ERROR", "Missing required 'backup_path'.")

        backup = str(Path(backup_raw).expanduser().resolve())
        if not os.path.exists(backup) or not os.path.isfile(backup):
            return PreflightResult(art_id, "restore_file", "ERROR", f"Backup file missing or not regular: '{backup}'.")

        # Verify backup integrity hash
        expected_backup_hash = art.get("backup_integrity_hash") or art.get("pre_change_hash")
        if not expected_backup_hash:
            return PreflightResult(art_id, "restore_file", "ERROR", "No backup_integrity_hash or pre_change_hash provided.")

        actual_backup_hash = compute_sha256(backup)
        if actual_backup_hash.lower() != expected_backup_hash.lower():
            return PreflightResult(
                art_id, "restore_file", "ERROR",
                f"Backup integrity failure! Expected hash {expected_backup_hash}, got {actual_backup_hash}."
            )

        # Check target state
        if not os.path.lexists(target):
            # Target is missing
            if art.get("allow_missing_target", False):
                return PreflightResult(
                    art_id, "restore_file", "READY",
                    f"Target does not currently exist; backup will be restored to create it."
                )
            return PreflightResult(art_id, "restore_file", "BLOCKED", f"Target file unexpectedly missing: '{target}'.")

        if os.path.islink(target):
            return PreflightResult(art_id, "restore_file", "ERROR", f"Target is a symlink, expected regular file: '{target}'.")
        if not os.path.isfile(target):
            return PreflightResult(art_id, "restore_file", "ERROR", f"Target is not a regular file: '{target}'.")

        current_hash = compute_sha256(target)
        expected_post_hash = art.get("expected_post_change_hash")
        pre_change_hash = art.get("pre_change_hash")

        # Anti-clobber check:
        # If current hash matches pre_change_hash, it's ALREADY restored!
        if pre_change_hash and current_hash.lower() == pre_change_hash.lower():
            return PreflightResult(
                art_id, "restore_file", "ALREADY_SATISFIED",
                f"Target already matches pre-change hash ({pre_change_hash[:12]}...). No action needed.",
                {"current_hash": current_hash}
            )

        # Must match expected_post_change_hash
        if not expected_post_hash:
            return PreflightResult(
                art_id, "restore_file", "BLOCKED",
                "No expected_post_change_hash recorded in manifest; cannot safely verify live state."
            )

        if current_hash.lower() != expected_post_hash.lower():
            return PreflightResult(
                art_id, "restore_file", "BLOCKED",
                f"ANTI-CLOBBER HALT: Current target hash ({current_hash}) differs from expected post-change hash ({expected_post_hash}). "
                "File has been modified since change was applied. Stop and reconcile with user.",
                {"current_hash": current_hash, "expected_post_hash": expected_post_hash}
            )

        return PreflightResult(
            art_id, "restore_file", "READY",
            f"Preflight verified. Current hash matches expected ({current_hash[:12]}...). Backup verified.",
            {"current_hash": current_hash, "backup": backup}
        )

    def _preflight_remove_file(self, art: Dict[str, Any], target: str) -> PreflightResult:
        art_id = art["id"]
        if not os.path.lexists(target):
            return PreflightResult(
                art_id, "remove_file", "ALREADY_SATISFIED",
                f"Target already absent: '{target}'. No action needed."
            )

        if os.path.islink(target):
            return PreflightResult(art_id, "remove_file", "ERROR", f"Target is a symlink, expected regular file: '{target}'.")
        if not os.path.isfile(target):
            return PreflightResult(art_id, "remove_file", "ERROR", f"Target is not a regular file: '{target}'.")

        current_hash = compute_sha256(target)
        expected_post_hash = art.get("expected_post_change_hash")

        if not expected_post_hash:
            return PreflightResult(
                art_id, "remove_file", "BLOCKED",
                "No expected_post_change_hash recorded for file slated for removal."
            )

        if current_hash.lower() != expected_post_hash.lower():
            return PreflightResult(
                art_id, "remove_file", "BLOCKED",
                f"ANTI-CLOBBER HALT: File slated for removal has unexpected modifications. "
                f"Current hash {current_hash} != expected {expected_post_hash}. Aborting.",
                {"current_hash": current_hash, "expected_post_hash": expected_post_hash}
            )

        return PreflightResult(
            art_id, "remove_file", "READY",
            f"Preflight verified. File matches expected post-change hash ({current_hash[:12]}...). Slated for quarantine.",
            {"current_hash": current_hash}
        )

    def _preflight_remove_symlink(self, art: Dict[str, Any], target: str) -> PreflightResult:
        art_id = art["id"]
        if not os.path.lexists(target):
            return PreflightResult(
                art_id, "remove_symlink", "ALREADY_SATISFIED",
                f"Symlink target already absent: '{target}'."
            )

        if not os.path.islink(target):
            return PreflightResult(art_id, "remove_symlink", "ERROR", f"Expected symlink at '{target}', but found regular file/dir.")

        actual_dest = os.readlink(target)
        expected_dest = art.get("expected_symlink_target")

        # Resolve destination to check containment
        try:
            target_parent = Path(target).parent
            dest_resolved = (target_parent / actual_dest).resolve()
            if not is_path_within_roots(str(dest_resolved), self.permitted_roots):
                return PreflightResult(
                    art_id, "remove_symlink", "ERROR",
                    f"Symlink escapes permitted roots! Target '{target}' points to '{dest_resolved}'."
                )
        except Exception as e:
            return PreflightResult(art_id, "remove_symlink", "ERROR", f"Failed resolving symlink destination: {e}")

        if expected_dest and actual_dest != expected_dest:
            return PreflightResult(
                art_id, "remove_symlink", "BLOCKED",
                f"Symlink destination mismatch: expected '{expected_dest}', got '{actual_dest}'."
            )

        return PreflightResult(
            art_id, "remove_symlink", "READY",
            f"Preflight verified. Symlink points to '{actual_dest}'. Slated for safe removal."
        )

    def _preflight_quarantine_directory(self, art: Dict[str, Any], target: str) -> PreflightResult:
        art_id = art["id"]
        if not os.path.lexists(target):
            return PreflightResult(
                art_id, "quarantine_directory", "ALREADY_SATISFIED",
                f"Directory already absent: '{target}'."
            )

        if not os.path.isdir(target) or os.path.islink(target):
            return PreflightResult(art_id, "quarantine_directory", "ERROR", f"Target is not a directory: '{target}'.")

        dir_manifest = art.get("directory_manifest")
        if not dir_manifest or not isinstance(dir_manifest, list):
            return PreflightResult(
                art_id, "quarantine_directory", "BLOCKED",
                "Directory quarantine requires an explicit 'directory_manifest' listing all expected files."
            )

        # Build map of expected relative files and expected hashes
        expected_files = {}
        for item in dir_manifest:
            rel = item.get("path")
            exp_hash = item.get("hash")
            if not rel:
                return PreflightResult(art_id, "quarantine_directory", "ERROR", "Invalid directory_manifest item: missing 'path'.")
            expected_files[rel] = exp_hash

        # Scan actual filesystem directory
        actual_files = set()
        for root, dirs, files in os.walk(target):
            for d in dirs:
                full_dir = os.path.join(root, d)
                if os.path.islink(full_dir):
                    return PreflightResult(art_id, "quarantine_directory", "ERROR", f"Unexpected symlinked dir inside '{target}': {full_dir}")
            for f in files:
                full_file = os.path.join(root, f)
                rel_path = os.path.relpath(full_file, target)
                actual_files.add(rel_path)

                if rel_path not in expected_files:
                    return PreflightResult(
                        art_id, "quarantine_directory", "BLOCKED",
                        f"UNEXPECTED FILE in directory: '{rel_path}' is not in the directory manifest! Aborting quarantine."
                    )

                if os.path.islink(full_file):
                    return PreflightResult(art_id, "quarantine_directory", "ERROR", f"Unexpected symlink file inside directory: '{rel_path}'.")

                expected_h = expected_files[rel_path]
                if expected_h:
                    curr_h = compute_sha256(full_file)
                    if curr_h.lower() != expected_h.lower():
                        return PreflightResult(
                            art_id, "quarantine_directory", "BLOCKED",
                            f"MODIFIED FILE in directory: '{rel_path}' hash ({curr_h}) != expected ({expected_h}). Aborting quarantine."
                        )

        # Check for missing expected files
        missing_files = set(expected_files.keys()) - actual_files
        if missing_files:
            return PreflightResult(
                art_id, "quarantine_directory", "BLOCKED",
                f"Missing expected files in directory: {missing_files}. Aborting quarantine."
            )

        return PreflightResult(
            art_id, "quarantine_directory", "READY",
            f"Preflight verified. All {len(actual_files)} files match recorded manifest. Slated for quarantine."
        )

    def run_preflight(self) -> Tuple[bool, List[PreflightResult]]:
        """Run preflight check across ALL artifacts. Returns (all_safe_to_proceed, results)."""
        results = []
        all_passed = True
        for art in self.manifest["artifacts"]:
            res = self.preflight_artifact(art)
            results.append(res)
            if not res.is_safe():
                all_passed = False
        return all_passed, results

    def apply_rollback(self, preflight_results: List[PreflightResult]) -> List[Dict[str, Any]]:
        """Apply rollback changes for preflighted artifacts."""
        # Check that preflight results had ZERO errors or blocks
        for res in preflight_results:
            if not res.is_safe():
                raise RollbackError(f"Cannot apply: preflight failed for artifact '{res.artifact_id}' ({res.status}): {res.message}")

        os.makedirs(self.quarantine_dir, mode=0o700, exist_ok=True)
        # Ensure restrictive permissions on quarantine root
        os.chmod(self.quarantine_dir, 0o700)

        execution_log = []
        timestamp = time.strftime("%Y%m%d_%H%M%S")

        # Create lookup by id
        art_map = {art["id"]: art for art in self.manifest["artifacts"]}

        for res in preflight_results:
            if res.status == "ALREADY_SATISFIED":
                execution_log.append({
                    "id": res.artifact_id,
                    "action": res.action,
                    "status": "SKIPPED",
                    "message": res.message
                })
                continue

            art = art_map[res.artifact_id]
            op = art["operation"]
            target = str(Path(art["target_path"]).expanduser().resolve())

            if op == "restore_file":
                log_entry = self._apply_restore_file(art, target)
            elif op == "remove_file":
                log_entry = self._apply_remove_file(art, target, timestamp)
            elif op == "remove_symlink":
                log_entry = self._apply_remove_symlink(art, target)
            elif op == "quarantine_directory":
                log_entry = self._apply_quarantine_directory(art, target, timestamp)
            else:
                raise RollbackError(f"Unsupported operation '{op}'.")

            execution_log.append(log_entry)

        return execution_log

    def _apply_restore_file(self, art: Dict[str, Any], target: str) -> Dict[str, Any]:
        art_id = art["id"]
        backup = str(Path(art["backup_path"]).expanduser().resolve())
        target_dir = os.path.dirname(target)
        os.makedirs(target_dir, exist_ok=True)

        # Atomic staging: copy to target directory as temp file, then atomic rename
        temp_fd, temp_path = tempfile.mkstemp(dir=target_dir, prefix=f".guard_tmp_{art_id}_")
        os.close(temp_fd)

        try:
            shutil.copy2(backup, temp_path)

            # Preserve or set permissions
            expected_perms = art.get("expected_permissions")
            if expected_perms:
                mode = int(expected_perms, 8) if isinstance(expected_perms, str) else expected_perms
                os.chmod(temp_path, mode)
            else:
                # Retain backup permissions
                b_st = os.stat(backup)
                os.chmod(temp_path, stat.S_IMODE(b_st.st_mode))

            # POSIX atomic replace
            os.replace(temp_path, target)

            # Post-check verification
            restored_hash = compute_sha256(target)
            expected_hash = art.get("pre_change_hash") or art.get("backup_integrity_hash")
            if restored_hash.lower() != expected_hash.lower():
                raise RollbackError(f"Post-restore verification failed! Expected {expected_hash}, got {restored_hash}.")

            return {
                "id": art_id,
                "action": "restore_file",
                "status": "SUCCESS",
                "target": target,
                "restored_hash": restored_hash
            }
        except Exception:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            raise

    def _apply_remove_file(self, art: Dict[str, Any], target: str, timestamp: str) -> Dict[str, Any]:
        art_id = art["id"]
        quarantine_target = os.path.join(self.quarantine_dir, f"{timestamp}_{art_id}_{os.path.basename(target)}")
        shutil.move(target, quarantine_target)
        os.chmod(quarantine_target, 0o600)
        return {
            "id": art_id,
            "action": "remove_file",
            "status": "SUCCESS",
            "target": target,
            "quarantined_to": quarantine_target
        }

    def _apply_remove_symlink(self, art: Dict[str, Any], target: str) -> Dict[str, Any]:
        art_id = art["id"]
        old_dest = os.readlink(target)
        os.unlink(target)
        return {
            "id": art_id,
            "action": "remove_symlink",
            "status": "SUCCESS",
            "target": target,
            "previous_target": old_dest
        }

    def _apply_quarantine_directory(self, art: Dict[str, Any], target: str, timestamp: str) -> Dict[str, Any]:
        art_id = art["id"]
        quarantine_target = os.path.join(self.quarantine_dir, f"{timestamp}_{art_id}_{os.path.basename(target)}")
        shutil.move(target, quarantine_target)
        return {
            "id": art_id,
            "action": "quarantine_directory",
            "status": "SUCCESS",
            "target": target,
            "quarantined_to": quarantine_target
        }


def main():
    parser = argparse.ArgumentParser(
        description="Guarded Configuration Rollback Utility (Harness² Stage 7B.2a)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Dry-run inspection (default):
  python3 guarded_rollback.py --manifest rollback_manifest.json

  # Execute verified rollback:
  python3 guarded_rollback.py --manifest rollback_manifest.json --apply
        """
    )
    parser.add_argument("--manifest", required=True, help="Path to versioned rollback_manifest.json")
    parser.add_argument("--apply", action="store_true", help="Execute changes. Without this flag, dry-run is enforced.")
    parser.add_argument("--json", action="store_true", help="Output results in JSON format.")
    args = parser.parse_args()

    manifest_path = Path(args.manifest).expanduser().resolve()
    if not manifest_path.exists():
        print(f"[FATAL] Manifest file not found: {manifest_path}", file=sys.stderr)
        sys.exit(1)

    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest_data = json.load(f)
    except Exception as e:
        print(f"[FATAL] Failed parsing manifest JSON: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        engine = GuardedRollbackEngine(manifest_data, str(manifest_path.parent))
    except Exception as e:
        print(f"[FATAL] Manifest initialization failed: {e}", file=sys.stderr)
        sys.exit(1)

    all_passed, preflight_results = engine.run_preflight()

    if args.json:
        report = {
            "dry_run": not args.apply,
            "all_passed": all_passed,
            "preflight": [
                {
                    "artifact_id": r.artifact_id,
                    "action": r.action,
                    "status": r.status,
                    "message": r.message,
                    "details": r.details
                }
                for r in preflight_results
            ]
        }
        if args.apply and all_passed:
            try:
                report["execution"] = engine.apply_rollback(preflight_results)
            except Exception as e:
                report["execution_error"] = str(e)
                print(json.dumps(report, indent=2))
                sys.exit(1)
        print(json.dumps(report, indent=2))
        sys.exit(0 if all_passed else 2)

    # Human-readable output
    mode_str = "APPLY MODE" if args.apply else "DRY-RUN MODE (Default - no files will be modified)"
    print(f"==================================================================")
    print(f"GUARDED ROLLBACK ENGINE - {mode_str}")
    print(f"Manifest: {manifest_path}")
    print(f"Artifacts registered: {len(preflight_results)}")
    print(f"==================================================================")

    for idx, r in enumerate(preflight_results, 1):
        status_color = r.status
        print(f"[{idx:02d}] {r.artifact_id:<28} | {r.action:<20} | {status_color:<16} | {r.message}")

    print(f"------------------------------------------------------------------")
    if not all_passed:
        print("[FAIL] Preflight checks failed! One or more artifacts blocked or invalid.")
        print("[FAIL] No modifications performed. System failed closed safely.")
        sys.exit(2)

    print("[PASS] All preflight checks passed successfully.")

    if not args.apply:
        print("\nDry-run complete. Zero modifications performed.")
        print("To execute this rollback, re-run with '--apply'.")
        sys.exit(0)

    print("\nExecuting guarded rollback...")
    try:
        log = engine.apply_rollback(preflight_results)
        print("\nRollback execution log:")
        for entry in log:
            print(f"  * {entry['id']}: {entry['action']} -> {entry['status']}")
            if "quarantined_to" in entry:
                print(f"    Quarantined to: {entry['quarantined_to']}")
            if "restored_hash" in entry:
                print(f"    Restored SHA-256: {entry['restored_hash']}")
        print("\n[SUCCESS] Guarded rollback completed successfully.")
        sys.exit(0)
    except Exception as e:
        print(f"\n[FATAL] Error during execution: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
