#!/usr/bin/env python3
"""Disposable-fixture regression tests for artifact-scoped AGY rollback (R-05)."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

GUARDED_ROLLBACK = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "tools", "guarded_rollback.py")
)


def sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def build_fixture(tmp: str):
    home = os.path.join(tmp, "home")
    bdir = os.path.join(tmp, "backup")
    qdir = os.path.join(tmp, "quarantine")
    os.makedirs(os.path.join(home, ".gemini", "config", "agents", "researcher"), exist_ok=True)
    os.makedirs(os.path.join(home, ".gemini", "config", "agents", "unrelated-custom"), exist_ok=True)
    os.makedirs(os.path.join(bdir), exist_ok=True)

    # Pre-existing files (before adoption)
    pre_gemini = os.path.join(bdir, "GEMINI.md")
    with open(pre_gemini, "w", encoding="utf-8") as f:
        f.write("# Original GEMINI.md\n")
    pre_hash = sha256(pre_gemini)

    # Adopted files (after adoption)
    live_gemini = os.path.join(home, "GEMINI.md")
    with open(live_gemini, "w", encoding="utf-8") as f:
        f.write("# Hydrogen GEMINI.md\n")
    post_gemini_hash = sha256(live_gemini)

    live_researcher = os.path.join(home, ".gemini", "config", "agents", "researcher", "agent.md")
    with open(live_researcher, "w", encoding="utf-8") as f:
        f.write("---\nname: researcher\n---\n")
    post_res_hash = sha256(live_researcher)

    unrelated_agent = os.path.join(home, ".gemini", "config", "agents", "unrelated-custom", "agent.md")
    with open(unrelated_agent, "w", encoding="utf-8") as f:
        f.write("---\nname: unrelated-custom\n---\nPreserve me.\n")

    manifest_path = os.path.join(bdir, "rollback_manifest.json")
    manifest = {
        "schema_version": "1.0.0",
        "permitted_roots": [home],
        "quarantine_directory": qdir,
        "artifacts": [
            {
                "id": "gemini_md",
                "target_path": live_gemini,
                "artifact_type": "file",
                "operation": "restore_file",
                "backup_path": pre_gemini,
                "backup_integrity_hash": pre_hash,
                "pre_change_hash": pre_hash,
                "expected_post_change_hash": post_gemini_hash,
                "expected_permissions": "0o644",
            },
            {
                "id": "agy_researcher",
                "target_path": live_researcher,
                "artifact_type": "file",
                "operation": "remove_file",
                "expected_post_change_hash": post_res_hash,
            },
        ],
    }
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    return home, bdir, manifest_path, live_gemini, live_researcher, unrelated_agent, pre_gemini


def run_rb(manifest_path: str, apply: bool = False):
    cmd = [sys.executable, GUARDED_ROLLBACK, "--manifest", manifest_path]
    if apply:
        cmd.append("--apply")
    return subprocess.run(cmd, text=True, capture_output=True)


def test_happy_path_preserves_unrelated():
    with tempfile.TemporaryDirectory() as tmp:
        home, _, mpath, live_gemini, live_res, unrelated, pre_gemini = build_fixture(tmp)
        p_dry = run_rb(mpath, apply=False)
        assert p_dry.returncode == 0, p_dry.stdout + p_dry.stderr
        assert os.path.exists(live_res), "dry-run mutated target"

        p_apply = run_rb(mpath, apply=True)
        assert p_apply.returncode == 0, p_apply.stdout + p_apply.stderr
        assert sha256(live_gemini) == sha256(pre_gemini), "GEMINI.md not restored"
        assert not os.path.exists(live_res), "managed researcher artifact not removed"
        assert os.path.isfile(unrelated), "unrelated custom agent was deleted!"
        with open(unrelated, "r", encoding="utf-8") as f:
            assert "Preserve me." in f.read()


def test_blocks_post_adoption_modification():
    with tempfile.TemporaryDirectory() as tmp:
        _, _, mpath, _, live_res, unrelated, _ = build_fixture(tmp)
        with open(live_res, "a", encoding="utf-8") as f:
            f.write("# user edit after adoption\n")
        p = run_rb(mpath, apply=True)
        assert p.returncode != 0, "should block on post-adoption user edit"
        assert os.path.exists(live_res), "modified file was overwritten/removed"
        assert os.path.exists(unrelated)


def test_blocks_corrupted_backup():
    with tempfile.TemporaryDirectory() as tmp:
        _, _, mpath, live_gemini, _, _, pre_gemini = build_fixture(tmp)
        before_hash = sha256(live_gemini)
        with open(pre_gemini, "w", encoding="utf-8") as f:
            f.write("CORRUPTED BACKUP\n")
        p = run_rb(mpath, apply=True)
        assert p.returncode != 0, "should block on corrupted backup hash"
        assert sha256(live_gemini) == before_hash, "live file mutated despite bad backup"


if __name__ == "__main__":
    test_happy_path_preserves_unrelated()
    test_blocks_post_adoption_modification()
    test_blocks_corrupted_backup()
    print("ALL 3 SCOPED ROLLBACK FIXTURE TESTS PASSED")