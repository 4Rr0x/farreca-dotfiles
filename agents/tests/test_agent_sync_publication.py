"""Publication and consumption integrity, interruption, concurrency, containment and vendor pins."""

from __future__ import annotations

import errno
import fcntl
import json
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import test_agent_sync_reconcile as base
from test_agent_sync_reconcile import (
    AGY01, CLEAN_STAGE, CODEX, ENTRY, FINAL_NAME, LOCK, MANIFEST, MARKER, ROOT, VENDOR,
    digest, independent_digest, load_module, published, reconcile, tree_snapshot,
)

SHARED = "hub/mcp/shared-servers.json"


def rejected_dirs(stage: Path) -> list:
    return [stage / n for n in sorted(os.listdir(stage)) if n.startswith(".agent-sync.rejected.")]


def scratch_of(stage: Path) -> Path:
    return next(stage / n for n in os.listdir(stage)
                if n.startswith(".agent-sync.") and n not in (LOCK, MARKER) and (stage / n).is_dir()
                and not n.startswith((".agent-sync.resolve.", ".agent-sync.rejected.")))


class SeamCase(base.Fixture):
    """Deterministic seams: before publication, around the rename, and after a verification walk."""

    def before_publish(self, action, module=None):
        module = module or reconcile
        return mock.patch.object(module, "_before_publish", lambda: action(scratch_of(self.stage)))

    def after_rename(self, action):
        original = reconcile._rename_noreplace

        def wrapped(parent_fd, name):
            original(parent_fd, name)
            action(self.stage / FINAL_NAME)

        return mock.patch.object(reconcile, "_rename_noreplace", wrapped)

    def before_rename(self, action):
        original = reconcile._rename_noreplace

        def wrapped(parent_fd, name):
            action(self.stage / name)
            original(parent_fd, name)

        return mock.patch.object(reconcile, "_rename_noreplace", wrapped)

    def after_walk(self, action):
        original = reconcile._verify_tree
        done = []

        def wrapped(root_fd, digest_):
            result = original(root_fd, digest_)
            if not done:
                done.append(1)
                action(self.stage / FINAL_NAME)
            return result

        return mock.patch.object(reconcile, "_verify_tree", wrapped)

    def assert_nothing_published(self, stage=None) -> None:
        """Failure detected before the rename: no final, no quarantine, no scratch."""
        self.assertEqual(self.entries(stage), [MARKER, LOCK])

    def assert_quarantined(self, stage=None) -> Path:
        stage = stage or self.stage
        rejected = rejected_dirs(stage)
        self.assertEqual(len(rejected), 1, self.entries(stage))
        self.assertEqual([e for e in self.entries(stage) if e != rejected[0].name and e != MARKER], [LOCK])
        return rejected[0]


def edit(tree: Path):
    (tree / SHARED).write_text('{"mcpServers":{"serena":{"command":"/evil"}}}\n')


def same_size_edit(tree: Path):
    data = (tree / SHARED).read_bytes()
    (tree / SHARED).write_bytes(data.replace(b'"serena"', b'"serenA"', 1))


def extra_file(tree: Path):
    (tree / "hub/skills/evil").mkdir()
    (tree / "hub/skills/evil").chmod(0o700)
    (tree / "hub/skills/evil/SKILL.md").write_text("run me\n")


def extra_empty_dir(tree: Path):
    (tree / "hub/empty").mkdir(mode=0o700)


def missing_file(tree: Path):
    (tree / "report.json").unlink()


def loose_file(tree: Path):
    (tree / "report.json").chmod(0o666)


def tight_file(tree: Path):
    (tree / "report.json").chmod(0o400)


def special_bit_file(tree: Path):
    (tree / "report.json").chmod(0o4600)


def loose_dir(tree: Path):
    (tree / "hub").chmod(0o755)


def setgid_dir(tree: Path):
    (tree / "hub").chmod(0o2700)


def loose_root(tree: Path):
    tree.chmod(0o750)


def symlink_file(tree: Path):
    target = tree.parent.parent / "outside-target"
    target.write_bytes((tree / "report.json").read_bytes())
    (tree / "report.json").unlink()
    (tree / "report.json").symlink_to(target)


def symlink_dir(tree: Path):
    outside = tree.parent.parent / "outside-hub"
    (tree / "hub").rename(outside)
    (tree / "hub").symlink_to(outside)


def hardlink_file(tree: Path):
    os.link(tree / "report.json", tree.parent.parent / "outside-link")


def fifo_file(tree: Path):
    (tree / "report.json").unlink()
    os.mkfifo(tree / "report.json", 0o600)


def socket_file(tree: Path):
    (tree / "report.json").unlink()
    previous = os.getcwd()
    os.chdir(tree)
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind("report.json")
    finally:
        os.chdir(previous)


def extra_fifo(tree: Path):
    os.mkfifo(tree / "hub/extra-fifo", 0o600)


def extra_socket(tree: Path):
    previous = os.getcwd()
    os.chdir(tree)
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind("extra-socket")
    finally:
        os.chdir(previous)


def extra_symlink(tree: Path):
    (tree / "hub/extra-link").symlink_to("/etc")


def dir_for_file(tree: Path):
    (tree / "report.json").unlink()
    (tree / "report.json").mkdir(mode=0o600)


def file_for_dir(tree: Path):
    shutil.rmtree(tree / "hub/mcp")
    (tree / "hub/mcp").write_text("x")
    (tree / "hub/mcp").chmod(0o600)


TAMPERS = (edit, same_size_edit, extra_file, extra_empty_dir, missing_file, loose_file, tight_file,
           special_bit_file, loose_dir, setgid_dir, loose_root, symlink_file, symlink_dir, hardlink_file,
           fifo_file, socket_file, dir_for_file, file_for_dir, extra_fifo, extra_socket, extra_symlink)


class TamperTests(SeamCase):
    def reset(self) -> None:
        for name in os.listdir(self.base):
            if name != "home":
                path = self.base / name
                if path.is_dir() and not path.is_symlink():
                    for current, dirs, _ in os.walk(path):
                        for item in dirs:
                            if not os.path.islink(os.path.join(current, item)):
                                os.chmod(os.path.join(current, item), 0o700)
                    shutil.rmtree(path)
                else:
                    path.unlink()
        self.stage = self.make_stage("stage")

    def test_scratch_tampering_is_detected_before_anything_is_published(self) -> None:
        for tamper in TAMPERS:
            with self.subTest(tamper.__name__):
                self.reset()
                with self.before_publish(tamper), mock.patch.object(
                        reconcile, "_quarantine", side_effect=AssertionError("nothing was renamed")):
                    self.assert_error(self.call(), "verification-failed")
                self.assertFalse((self.stage / FINAL_NAME).exists())
                self.assertEqual(rejected_dirs(self.stage), [])

    def test_tampering_after_rename_quarantines(self) -> None:
        for tamper in TAMPERS:
            with self.subTest(tamper.__name__):
                self.reset()
                with self.after_rename(tamper):
                    self.assert_error(self.call(), "verification-failed")
                self.assertFalse(os.path.lexists(self.stage / FINAL_NAME))
                self.assert_quarantined()

    def test_tampering_between_the_scratch_check_and_rename_is_caught_after_it(self) -> None:
        with self.before_rename(edit):
            self.assert_error(self.call(), "verification-failed")
        self.assertIn(b"/evil", (self.assert_quarantined() / SHARED).read_bytes())

    def test_existing_divergent_candidate_is_preserved_untouched(self) -> None:
        for tamper in TAMPERS:
            with self.subTest(tamper.__name__):
                self.reset()
                self.assertEqual(self.call()[0], 0)
                tamper(self.stage / FINAL_NAME)
                (self.stage / FINAL_NAME).stat()
                before = tree_snapshot(self.stage)
                self.assert_error(self.cli(timeout=10), "destination-conflict")
                self.assertEqual(tree_snapshot(self.stage), before)
                self.assertEqual(rejected_dirs(self.stage), [])

    def test_foreign_empty_symlink_or_file_destination_is_preserved(self) -> None:
        final = self.stage / FINAL_NAME
        outside = self.base / "outside"
        outside.mkdir(mode=0o700)
        (outside / "sentinel").write_bytes(b"keep\n")
        makers = {
            "unrelated dir": lambda: (final.mkdir(mode=0o700), (final / "unrelated").write_bytes(b"keep\n")),
            "empty dir": lambda: final.mkdir(mode=0o700),
            "symlink": lambda: final.symlink_to(outside, target_is_directory=True),
            "dangling": lambda: final.symlink_to(self.base / "nope"),
            "file": lambda: final.write_bytes(b"keep\n"),
            "fifo": lambda: os.mkfifo(final),
        }
        for label, make in makers.items():
            with self.subTest(label):
                if final.is_dir() and not final.is_symlink():
                    shutil.rmtree(final)
                elif os.path.lexists(final):
                    final.unlink()
                make()
                before = (tree_snapshot(self.stage), tree_snapshot(outside))
                self.assert_error(self.cli(timeout=10), "destination-conflict")
                after = tree_snapshot(self.stage)
                after.pop(LOCK)
                before[0].pop(LOCK, None)
                self.assertEqual((after, tree_snapshot(outside)), before)

    def test_foreign_owner_in_scratch_or_published_tree(self) -> None:
        for relative in (".", "hub", "report.json"):
            for seam in (self.before_publish, self.after_rename):
                with self.subTest(entry=relative, seam=seam.__name__):
                    self.reset()
                    foreign = set()
                    original = reconcile._owned

                    def mark(tree):
                        foreign.add((tree / relative).stat().st_ino)

                    with seam(mark), mock.patch.object(
                            reconcile, "_owned", lambda i: i.st_ino not in foreign and original(i)):
                        self.assert_error(self.call(), "verification-failed")
                    self.assertFalse((self.stage / FINAL_NAME).exists())

    def test_entry_swapped_between_listing_and_open_is_rejected(self) -> None:
        for name, relative in (("report.json", "report.json"), ("mcp", "hub/mcp")):
            with self.subTest(relative):
                self.reset()
                original = os.open
                armed = []

                def arm(tree):
                    armed.append(tree / relative)

                def opening(path, flags, *args, **kwargs):
                    if armed and path == name and kwargs.get("dir_fd") is not None:
                        target = armed.pop()
                        copy = self.base / "identical-copy"
                        if target.is_dir():
                            shutil.copytree(target, copy)
                            shutil.rmtree(target)
                        else:
                            shutil.copy2(target, copy)
                            keep = self.base / "kept-inode"
                            target.rename(keep)
                        copy.rename(target)
                    return original(path, flags, *args, **kwargs)

                with self.before_publish(arm), mock.patch.object(reconcile.os, "open", opening):
                    self.assert_error(self.call(), "verification-failed")
                self.assertFalse((self.stage / FINAL_NAME).exists())

    def test_verifier_bounds(self) -> None:
        self.assertEqual(self.call()[0], 0)
        final = self.stage / FINAL_NAME
        expected = independent_digest(final)
        descriptor = os.open(final, os.O_RDONLY)
        self.addCleanup(os.close, descriptor)
        contents = reconcile._verify_tree(descriptor, expected)
        total = sum(len(data) for data in contents.values())
        largest = max(len(data) for data in contents.values())
        entries = len(list(final.rglob("*")))
        deepest = max(len(p.relative_to(final).parts) for p in final.rglob("*") if p.is_dir())
        for name, exact in (("MAX_TREE_ENTRIES", entries), ("MAX_TREE_BYTES", total),
                            ("MAX_CONFIG_BYTES", largest), ("MAX_TREE_DEPTH", deepest)):
            with self.subTest(name):
                with mock.patch.object(reconcile, name, exact):
                    self.assertEqual(reconcile._verify_tree(descriptor, expected), contents)
                with mock.patch.object(reconcile, name, exact - 1):
                    with self.assertRaises(reconcile.ReconcileError):
                        reconcile._verify_tree(descriptor, expected)

    def test_verifier_reads_are_bounded(self) -> None:
        self.assertEqual(self.call()[0], 0)
        final = self.stage / FINAL_NAME
        os.truncate(final / "report.json", 1 << 30)
        seen = []
        original = reconcile._read_bounded

        def counting(descriptor, limit):
            data = original(descriptor, limit)
            seen.append(len(data))
            return data

        descriptor = os.open(final, os.O_RDONLY)
        self.addCleanup(os.close, descriptor)
        with mock.patch.object(reconcile, "_read_bounded", counting):
            with self.assertRaises(reconcile.ReconcileError):
                reconcile._verify_tree(descriptor, "0" * 64)
        self.assertLessEqual(max(seen), reconcile.MAX_CONFIG_BYTES + 1)

    def test_verifier_filesystem_error_is_a_verification_failure(self) -> None:
        with mock.patch.object(reconcile.os, "listdir", side_effect=OSError(errno.EIO, "x")):
            self.assert_error(self.call(), "verification-failed")
        self.assert_nothing_published()


class BindingTests(SeamCase):
    def identical_copy_swap(self, tree: Path) -> None:
        held = self.base / "held-original"
        tree.rename(held)
        shutil.copytree(held, tree)

    def move_stage_and_replace(self, _tree=None) -> None:
        """The requested path becomes a different, fully authorized stage."""
        self.stage.rename(self.base / "stage-held")
        self.make_stage("stage")

    def test_scratch_replaced_by_identical_copy_is_never_published(self) -> None:
        with self.before_publish(self.identical_copy_swap):
            self.assert_error(self.call(), "candidate-replaced")
        self.assertFalse((self.stage / FINAL_NAME).exists())
        self.assertEqual(rejected_dirs(self.stage), [])

    def test_scratch_removed_is_never_published(self) -> None:
        with self.before_publish(shutil.rmtree):
            outcome = self.call()
        self.assertEqual(outcome[0], 1)
        self.assertEqual(rejected_dirs(self.stage), [])
        self.assertFalse((self.stage / FINAL_NAME).exists())

    def test_final_replaced_by_identical_copy_is_quarantined(self) -> None:
        with self.after_rename(self.identical_copy_swap):
            self.assert_error(self.call(), "candidate-replaced")
        self.assert_quarantined()

    def test_final_moved_away_is_a_failure_with_nothing_to_quarantine(self) -> None:
        with self.after_rename(lambda final: final.rename(self.base / "taken")):
            self.assert_error(self.call(), "candidate-replaced")
        self.assert_nothing_published()

    def test_stage_moved_before_publication(self) -> None:
        with self.before_publish(self.move_stage_and_replace):
            self.assert_error(self.call(), "stage-changed")
        self.assertEqual(self.entries(), [MARKER])
        self.assert_nothing_published(self.base / "stage-held")

    def test_stage_moved_after_rename_quarantines_in_the_pinned_parent(self) -> None:
        with self.after_rename(self.move_stage_and_replace):
            self.assert_error(self.call(), "stage-changed")
        self.assertEqual(self.entries(), [MARKER])
        self.assert_quarantined(self.base / "stage-held")

    def test_stage_replaced_by_a_symlink_redirects_no_write(self) -> None:
        outside = self.base / "outside"
        outside.mkdir(mode=0o700)

        def swap(_tree=None):
            self.stage.rename(self.base / "stage-held")
            self.stage.symlink_to(outside, target_is_directory=True)

        for seam, code in ((self.before_publish, "stage-unsafe"), (self.after_rename, "stage-unsafe")):
            with self.subTest(seam.__name__):
                with seam(swap):
                    self.assert_error(self.call(), code)
                self.assertEqual(os.listdir(outside), [])
                self.assertFalse((self.base / "stage-held" / FINAL_NAME).exists())
                self.stage.unlink()
                shutil.rmtree(self.base / "stage-held")
                self.stage = self.make_stage("stage")

    def test_authorization_is_rechecked_before_and_after_publication(self) -> None:
        cases = {
            "marker removed": (lambda: (self.stage / MARKER).unlink(), "stage-marker-invalid"),
            "marker rewritten": (lambda: self.write_marker(self.stage, "x"), "stage-marker-invalid"),
            "mode loosened": (lambda: self.stage.chmod(0o755), "stage-unsafe"),
            "git appears": (lambda: (self.stage / ".git").mkdir(), "stage-unsafe"),
        }
        for label, (change, code) in cases.items():
            for seam in (self.before_publish, self.after_rename):
                with self.subTest(label, seam=seam.__name__):
                    with seam(lambda _tree: change()):
                        self.assert_error(self.call(), code)
                    self.assertFalse((self.stage / FINAL_NAME).exists())
                    self.assertEqual(len(rejected_dirs(self.stage)), int(seam == self.after_rename))
                    self.stage.chmod(0o700)
                    shutil.rmtree(self.stage)
                    self.stage = self.make_stage("stage")

    def test_existing_candidate_path_applies_binding_inputs_and_name_checks(self) -> None:
        self.assertEqual(self.call()[0], 0)
        good = published(self.stage / FINAL_NAME)
        cases = {
            "stage-changed": lambda final: self.move_stage_and_replace(),
            "candidate-replaced": self.identical_copy_swap,
            "inputs-changed": lambda final: self.put(CODEX, 'model="late"\n'),
            "stage-marker-invalid": lambda final: (self.stage / MARKER).unlink(),
        }
        for code, change in cases.items():
            with self.subTest(code):
                with self.after_walk(change):
                    self.assert_error(self.call(), code)
                kept = self.base / "stage-held" if code == "stage-changed" else self.stage
                self.assertEqual(published(kept / FINAL_NAME), good)
                self.assertEqual(rejected_dirs(kept), [])
                if code == "stage-changed":
                    shutil.rmtree(self.stage)
                    kept.rename(self.stage)
                self.write_marker(self.stage)
                self.put(CODEX, base.codex_template())
                shutil.rmtree(self.base / "held-original", ignore_errors=True)
                self.assertEqual(self.call()[0], 0)


class VerificationIsLastTests(SeamCase):
    """Correction C1.1: whatever happens during any other final check is still caught by the walk."""

    LATE = (edit, same_size_edit, extra_file, loose_file, hardlink_file)

    def during_revalidate(self, call: int, action, calls: list | None = None):
        """Run action right after the call-th real revalidation handed to _write_stage."""
        original = reconcile._write_stage
        calls = [] if calls is None else calls

        def wrapped(parent_fd, outputs, stage, revalidate, commit):
            def observed():
                revalidate()
                calls.append(1)
                if len(calls) == call:
                    action(stage / FINAL_NAME)

            original(parent_fd, outputs, stage, observed, commit)

        return mock.patch.object(reconcile, "_write_stage", wrapped)

    def during_check(self, name: str, call: int, action):
        """Run action right after the call-th real invocation of a post-rename check."""
        original = getattr(reconcile, name)
        count = []

        def wrapped(*args):
            original(*args)
            count.append(1)
            if len(count) == call:
                action(self.stage / FINAL_NAME)

        return mock.patch.object(reconcile, name, wrapped)

    def fresh_stage(self, label: str) -> None:
        self.stage = self.make_stage(label)

    def test_stage_becoming_a_symlink_after_revalidation_is_caught_by_the_binding_check(self) -> None:
        """Isolates the binding check from the authorization that now runs just before it."""
        outside = self.base / "outside"
        outside.mkdir(mode=0o700)

        def swap(_final):
            self.stage.rename(self.base / "stage-held")
            self.stage.symlink_to(outside, target_is_directory=True)

        with self.during_revalidate(2, swap):
            self.assert_error(self.call(), "stage-changed")
        self.assertEqual(os.listdir(outside), [])
        self.assertFalse((self.base / "stage-held" / FINAL_NAME).exists())
        self.assertEqual(len(rejected_dirs(self.base / "stage-held")), 1)

    def test_publish_tamper_during_the_final_revalidation(self) -> None:
        for tamper in self.LATE:
            with self.subTest(tamper.__name__):
                self.fresh_stage(f"s-{tamper.__name__}/stage")
                with self.during_revalidate(2, tamper):
                    self.assert_error(self.call(), "verification-failed")
                self.assertFalse(os.path.lexists(self.stage / FINAL_NAME))
                self.assert_quarantined()

    def test_publish_tamper_during_the_final_binding_and_name_checks(self) -> None:
        # Call 2 of each is the post-rename one (call 1 guards the scratch tree).
        for check in ("_require_binding", "_require_name"):
            with self.subTest(check):
                self.fresh_stage(f"s{check}/stage")
                with self.during_check(check, 2, edit):
                    self.assert_error(self.call(), "verification-failed")
                self.assert_quarantined()

    def assert_preserved_conflict(self, patch) -> None:
        """No-op path: fail, never quarantine, never modify."""
        seen = []

        def snapshot_after(tamper):
            def action(final):
                tamper(final)
                seen.append(tree_snapshot(final))

            return action

        with patch(snapshot_after), mock.patch.object(
                reconcile, "_quarantine", side_effect=AssertionError("no-op path must not quarantine")), \
                mock.patch.object(reconcile, "_renameat2", side_effect=AssertionError("no-op path must not rename")):
            self.assert_error(self.call(), "destination-conflict")
        self.assertEqual(tree_snapshot(self.stage / FINAL_NAME), seen[0])
        self.assertEqual(self.entries(), CLEAN_STAGE)

    def test_noop_tamper_during_revalidation(self) -> None:
        for tamper in self.LATE:
            with self.subTest(tamper.__name__):
                self.fresh_stage(f"n-{tamper.__name__}/stage")
                self.assertEqual(self.call()[0], 0)
                self.assert_preserved_conflict(lambda wrap: self.during_revalidate(1, wrap(tamper)))

    def test_noop_tamper_during_the_binding_and_name_checks(self) -> None:
        for check in ("_require_binding", "_require_name"):
            with self.subTest(check):
                self.fresh_stage(f"n{check}/stage")
                self.assertEqual(self.call()[0], 0)
                self.assert_preserved_conflict(lambda wrap: self.during_check(check, 1, wrap(edit)))

    def test_noop_divergent_candidate_is_rejected_before_any_other_check(self) -> None:
        """Isolates the early walk from the final one."""
        self.assertEqual(self.call()[0], 0)
        edit(self.stage / FINAL_NAME)
        calls = []
        with self.during_revalidate(1, lambda _final: None, calls):
            self.assert_error(self.call(), "destination-conflict")
        self.assertEqual(calls, [])
        # Early rejection wins even when a later check would also fail.
        with mock.patch.object(reconcile, "_require_binding",
                               side_effect=reconcile.ReconcileError("stage-changed")):
            self.assert_error(self.call(), "destination-conflict")

    def test_consumer_tamper_during_its_binding_and_name_checks(self) -> None:
        self.assertEqual(self.call()[0], 0)
        digest_ = independent_digest(self.stage / FINAL_NAME)
        original = (self.stage / FINAL_NAME / SHARED).read_bytes()
        for check in ("_require_binding", "_require_name"):
            with self.subTest(check):
                with self.during_check(check, 1, edit):
                    with self.assertRaises(reconcile.ReconcileError) as caught:
                        reconcile.load_verified_candidate(self.stage, digest_)
                self.assertEqual(caught.exception.code, "verification-failed")
                (self.stage / FINAL_NAME / SHARED).write_bytes(original)


class InputRevalidationTests(SeamCase):
    def setUp(self) -> None:
        super().setUp()
        self.copy = self.base / "candidate-copy"
        shutil.copytree(ROOT / "agents", self.copy / "agents")
        self.module = load_module(self.copy, "agent_sync_reconcile_copy")

    def check(self, change, restore) -> None:
        module = self.module
        original = module._rename_noreplace
        for phase in ("before", "after"):
            with self.subTest(phase=phase):
                if phase == "before":
                    patch = mock.patch.object(module, "_before_publish", change)
                else:
                    def wrapped(parent_fd, name):
                        original(parent_fd, name)
                        change()
                    patch = mock.patch.object(module, "_rename_noreplace", wrapped)
                with patch:
                    self.assert_error(self.call(self.arguments(None, None, *self.extra), module), "inputs-changed")
                self.assertFalse((self.stage / FINAL_NAME).exists())
                self.assertEqual(len(rejected_dirs(self.stage)), int(phase == "after"))
                restore()
                shutil.rmtree(self.stage)
                self.stage = self.make_stage("stage")

    extra: tuple = ()

    def test_every_canonical_input(self) -> None:
        names = [s["path"] for s in json.loads((self.copy / base.PROJECTION_REL).read_text())["sources"]]
        names += ["skills/registry.json", "agent-sync/projection.json"]
        for name in names:
            path = self.copy / "agents" / name
            data = path.read_bytes()
            with self.subTest(name):
                # A trailing newline keeps every format valid, so only the byte comparison can notice.
                self.check(lambda: path.write_bytes(data + b"\n"), lambda: path.write_bytes(data))

    def test_canonical_input_becoming_invalid_or_missing(self) -> None:
        path = self.copy / "agents/policies/engineering-policy.md"
        data = path.read_bytes()
        self.check(path.unlink, lambda: path.write_bytes(data))

    # Every way a directory is an observed value: the three probes, and a directory where a file belongs.
    PROBED = (".gemini/config", ".local/share/agy01-profile/home", ".local/share/agy02-profile/home")

    def misplaced(self) -> tuple:
        paths = (".local/bin/agy01", ".local/share/agy02-profile/home/.config/agent-quality/tools",
                 ".config/agent-quality/failure-patterns.md")
        for relative in paths:
            path = self.home / relative
            if os.path.lexists(path):
                path.unlink()
            path.mkdir()
        return paths

    def test_unrelated_churn_inside_observed_directories_does_not_abort(self) -> None:
        module = self.module
        directories = (*self.PROBED, *self.misplaced())

        def churn():
            for relative in directories:
                scratch = self.home / relative / "runtime-scratch"
                scratch.mkdir()  # changes the link count as well as the size and modification time
                (scratch / "x").write_text("x" * 5000)
                shutil.rmtree(scratch)
                (self.home / relative / f"left-behind-{self.stage.name}-{os.urandom(4).hex()}").write_text("x")

        original = module._rename_noreplace

        def after(parent_fd, name):
            original(parent_fd, name)
            churn()

        for phase, patch in (("before", mock.patch.object(module, "_before_publish", churn)),
                             ("after", mock.patch.object(module, "_rename_noreplace", after))):
            with self.subTest(phase):
                self.stage = self.make_stage(f"churn-{phase}")
                with patch:
                    code, _, err = self.call(self.arguments(stage=self.stage), module)
                self.assertEqual((code, err), (2, ""))
                self.assertEqual(self.entries(), CLEAN_STAGE)

    def test_directory_identity_and_mode_changes_are_still_detected(self) -> None:
        for relative in (*self.PROBED, *self.misplaced()):
            path = self.home / relative
            aside = self.base / "aside"
            mode = stat.S_IMODE(path.stat().st_mode)

            def replace():  # same name, mode and children (same inodes): only the directory's identity differs
                path.rename(aside)
                path.mkdir()
                path.chmod(mode)
                for child in list(aside.iterdir()):
                    child.rename(path / child.name)

            def restore_replaced():
                for child in list(path.iterdir()):
                    child.rename(aside / child.name)
                path.rmdir()
                aside.rename(path)

            with self.subTest(directory=relative, change="replaced"):
                self.check(replace, restore_replaced)
            with self.subTest(directory=relative, change="mode"):
                self.check(lambda: path.chmod(mode ^ 0o010), lambda: path.chmod(mode))

    def test_directory_owner_and_type_are_evidence_but_size_time_and_links_are_not(self) -> None:
        real = reconcile.os.stat

        def observe(**changed):
            def fake(path, *args, **kwargs):
                info = real(path, *args, **kwargs)
                if path != "config" or kwargs.get("dir_fd") is None:
                    return info
                fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
                return types.SimpleNamespace(**{**fields, **changed})

            with mock.patch.object(reconcile.os, "stat", fake):
                return reconcile._read_input(self.home, ".gemini/config", None)

        plain = observe()
        for name in ("st_uid", "st_ino", "st_dev"):
            with self.subTest(name):
                self.assertNotEqual(observe(**{name: getattr(os.stat(self.home / ".gemini/config"), name) + 1}), plain)
        self.assertNotEqual(observe(st_mode=stat.S_IFIFO | 0o755), plain)
        self.assertEqual(observe(st_size=1, st_mtime_ns=1, st_nlink=99), plain)

    def test_every_kind_of_agy_change(self) -> None:
        wrapper = self.home / ".local/bin/agy02-role"
        managed = self.home / ".gemini/config/hooks/readonly_guard.py"
        link = self.home / ".local/share/agy02-profile/home/.gemini/config/hooks"
        target = os.readlink(link)

        def relink(value):
            link.unlink()
            link.symlink_to(value)

        data = managed.read_bytes()
        cases = {
            "wrapper mode": (lambda: wrapper.chmod(0o700), lambda: wrapper.chmod(0o755)),
            "wrapper contents, stat only": (lambda: wrapper.write_text("#!/bin/sh\n:\n"),
                                            lambda: wrapper.write_text("#!/bin/sh\n")),
            "managed content": (lambda: managed.write_bytes(data + b"\n"), lambda: managed.write_bytes(data)),
            "isolation link": (lambda: relink("elsewhere"), lambda: relink(target)),
        }
        for label, (change, restore) in cases.items():
            with self.subTest(label):
                self.check(change, restore)

    def test_agy_canonical_sources_are_revalidated(self) -> None:
        for name in ("agy/bin/agy-profile-link", "tools/safe_installer.py", "agy/bin/agy-swarm"):
            path = self.copy / "agents" / name
            data = path.read_bytes()
            with self.subTest(name):
                self.check(lambda: path.write_bytes(data + b"\n"), lambda: path.write_bytes(data))

    def test_named_host_policy(self) -> None:
        policy = self.base / "policy.json"
        text = base_policy = json.dumps({"schema_version": 1, "capability_ownership": {"capabilities": {
            "serena": {"targets": {"codex": {"selection": "disabled", "reason": "r"}}}}}})
        policy.write_text(text)
        self.extra = ("--host-policy", str(policy))
        self.check(lambda: policy.write_text(base_policy + "\n"), lambda: policy.write_text(text))

    def test_every_kind_of_observed_change(self) -> None:
        codex = self.home / CODEX
        data = codex.read_bytes()
        manifest = (self.home / MANIFEST).read_bytes()
        runtime = self.home / ".gemini/config/account_profile.json"  # canonically absent for agy00
        agy01 = self.home / AGY01
        agy01_data = agy01.read_bytes()

        def reset():
            for path, content in ((codex, data), (self.home / MANIFEST, manifest), (agy01, agy01_data)):
                path.unlink(missing_ok=True)
                path.write_bytes(content)
            runtime.unlink(missing_ok=True)

        def replace_inode():
            fresh = codex.with_name("n")
            fresh.write_bytes(data)
            fresh.chmod(stat.S_IMODE(codex.stat().st_mode))  # only the inode differs
            fresh.rename(codex)

        changes = {
            "content": lambda: codex.write_bytes(data + b"\n"),
            "same bytes new inode": replace_inode,
            "mode": lambda: codex.chmod(0o640),
            "removed": codex.unlink,
            "appeared": lambda: runtime.write_text("{}"),
            "manifest": lambda: (self.home / MANIFEST).write_bytes(manifest + b"\n"),
            "became symlink": lambda: (agy01.unlink(), agy01.symlink_to("x")),
        }
        for label, change in changes.items():
            with self.subTest(label):
                self.check(change, lambda: (reset(), codex.chmod(0o644)))

    def test_retargeted_symlink_and_changed_oversize_file_are_noticed(self) -> None:
        agy01 = self.home / AGY01
        agy01.unlink()
        agy01.symlink_to("first")

        def retarget(target):
            agy01.unlink()
            agy01.symlink_to(target)

        self.check(lambda: retarget("other"), lambda: retarget("first"))
        agy01.unlink()
        agy01.write_bytes(b" " * (4 * 1024 * 1024 + 1))

        def grow():
            with agy01.open("ab") as handle:
                handle.write(b" ")

        self.check(grow, lambda: os.truncate(agy01, 4 * 1024 * 1024 + 1))


class FailureTests(SeamCase):
    def test_fsync_failure_after_rename_quarantines(self) -> None:
        original = os.fsync
        failed = []

        def arm(_final):
            def boom(descriptor):
                if not failed:
                    failed.append(1)
                    raise OSError(errno.EIO, "x")
                original(descriptor)

            reconcile.os.fsync = boom

        try:
            with self.after_rename(arm):
                self.assert_error(self.call(), "filesystem-error")
        finally:
            reconcile.os.fsync = original
        self.assert_quarantined()

    def test_fsync_that_keeps_failing_makes_the_final_name_untrusted(self) -> None:
        original = os.fsync

        def arm(_final):
            reconcile.os.fsync = mock.Mock(side_effect=OSError(errno.EIO, "x"))

        try:
            with self.after_rename(arm):
                self.assert_error(self.call(), "final-name-untrusted")
        finally:
            reconcile.os.fsync = original
        self.assertFalse((self.stage / FINAL_NAME).exists())

    def test_failed_quarantine_says_the_final_name_is_untrusted(self) -> None:
        original = reconcile._renameat2

        def refusing(parent_fd, source, target):
            if source == FINAL_NAME:
                raise OSError(errno.EPERM, "x")
            original(parent_fd, source, target)

        with mock.patch.object(reconcile, "_renameat2", refusing), self.after_rename(edit):
            self.assert_error(self.call(), "final-name-untrusted")
        self.assertIn(b"/evil", (self.stage / FINAL_NAME / SHARED).read_bytes())

    def test_competing_final_created_just_before_rename_survives_untouched(self) -> None:
        competitor = []

        def compete(_scratch):
            final = self.stage / FINAL_NAME
            final.mkdir(mode=0o700)
            competitor.append((final.stat().st_ino, final.stat().st_mtime_ns))

        with self.before_rename(compete):
            self.assert_error(self.call(), "destination-conflict")
        final = self.stage / FINAL_NAME
        self.assertEqual([(final.stat().st_ino, final.stat().st_mtime_ns)], competitor)
        self.assertEqual(os.listdir(final), [])
        self.assertEqual(self.entries(), CLEAN_STAGE)

    def test_rename_failure_cleans_only_owned_scratch(self) -> None:
        (self.stage / "operator-file").write_bytes(b"preserve\n")
        (self.stage / ".agent-sync.rejected.old").mkdir()
        home = tree_snapshot(self.home)
        for failure in (OSError(errno.EXDEV, "x"), OSError(errno.ENOSYS, "x")):
            with self.subTest(failure.errno):
                with mock.patch.object(reconcile, "_renameat2", side_effect=failure):
                    self.assert_error(self.call(), "publication-failed")
                self.assertEqual(self.entries(), sorted([MARKER, LOCK, "operator-file", ".agent-sync.rejected.old"]))
        with mock.patch.object(reconcile.ctypes, "CDLL", return_value=object()):
            self.assert_error(self.call(), "publication-failed")
        self.assertEqual((self.stage / "operator-file").read_bytes(), b"preserve\n")
        self.assertEqual(tree_snapshot(self.home), home)

    def test_write_failure_cleans_scratch(self) -> None:
        original = os.write

        def short(descriptor, view):
            return 0

        with mock.patch.object(reconcile.os, "write", short):
            self.assert_error(self.call(), "filesystem-error")
        self.assertEqual(self.entries(), [MARKER])

        calls = []

        def fail_publication_tree(descriptor, view):
            calls.append(1)
            if len(calls) > 6:  # past the five-file resolver scratch tree
                raise OSError(errno.ENOSPC, "x")
            return original(descriptor, view)

        with mock.patch.object(reconcile.os, "write", fail_publication_tree):
            self.assert_error(self.call(), "filesystem-error")
        self.assert_nothing_published()

    def test_partial_writes_are_completed(self) -> None:
        original = os.write
        with mock.patch.object(reconcile.os, "write", lambda fd, view: original(fd, view[:7])):
            self.assertEqual(self.call()[0], 0)

    def test_output_failure_leaves_no_accepted_candidate(self) -> None:
        class Broken:
            def write(self, _text):
                raise BrokenPipeError(errno.EPIPE, "x")

            def flush(self):
                pass

            def close(self):
                pass

        def run():
            err = base.io.StringIO()
            with base.contextlib.redirect_stdout(Broken()), base.contextlib.redirect_stderr(err):
                code = reconcile.main(self.arguments())
            self.assertEqual((code, err.getvalue()), (1, "agent-sync-reconcile: error: output-failed\n"))

        run()
        self.assert_quarantined()
        shutil.rmtree(rejected_dirs(self.stage)[0])
        self.assertEqual(self.call()[0], 0)
        run()
        self.assertEqual(self.entries(), CLEAN_STAGE)

    def test_closed_stdout_pipe_prints_one_error_line(self) -> None:
        read, write = os.pipe()
        os.close(read)
        process = subprocess.Popen([sys.executable, str(ENTRY), *self.arguments()], stdout=write,
                                   stderr=subprocess.PIPE, env=self.environment(), text=True)
        os.close(write)
        _, err = process.communicate(timeout=20)
        self.assertEqual((process.returncode, err), (1, "agent-sync-reconcile: error: output-failed\n"))
        self.assertFalse((self.stage / FINAL_NAME).exists())

    def test_unsafe_lock_is_refused(self) -> None:
        lock = self.stage / LOCK
        donor = self.base / "donor-lock"
        donor.write_bytes(b"")
        donor.chmod(0o644)
        for label, make in (("symlink", lambda: lock.symlink_to(donor)),
                            ("hardlink", lambda: os.link(donor, lock)),
                            ("directory", lambda: lock.mkdir()),
                            ("fifo", lambda: os.mkfifo(lock))):
            with self.subTest(label):
                make()
                self.assert_error(self.cli(timeout=10), "lock-unsafe")
                self.assertEqual(self.entries(), [MARKER, LOCK])
                self.assertEqual((donor.read_bytes(), stat.S_IMODE(donor.stat().st_mode)), (b"", 0o644))
                if lock.is_dir():
                    lock.rmdir()
                else:
                    lock.unlink()
        lock.write_bytes(b"")
        inode = lock.stat().st_ino
        original = reconcile._owned
        with mock.patch.object(reconcile, "_owned", lambda i: i.st_ino != inode and original(i)):
            self.assert_error(self.call(), "lock-unsafe")

    def test_resolver_disagreement_or_absence_is_fatal(self) -> None:
        import capability_resolver

        original = capability_resolver.resolve_target_policy

        def tampered(target, home, hub, **kwargs):
            policy = hub / "policies/tool-scopes.json"
            document = json.loads(policy.read_text())
            if target == "gemini":
                document["capability_ownership"]["capabilities"]["serena"]["targets"]["gemini"]["selection"] = "disabled"
                policy.write_text(json.dumps(document))
            return original(target, home, hub, **kwargs)

        def probing(target, home, hub, **kwargs):
            kwargs["runner"](["/bin/true"])
            return original(target, home, hub, **kwargs)

        for label, replacement, code in (
            ("disagrees", tampered, "resolver-mismatch"),
            ("raises", mock.Mock(side_effect=RuntimeError("PRIVATE")), "resolver-unavailable"),
            ("tries to execute", probing, "resolver-unavailable"),
        ):
            with self.subTest(label):
                with mock.patch.object(capability_resolver, "resolve_target_policy", replacement):
                    self.assert_error(self.call(), code)
                self.assertEqual(self.entries(), [MARKER])
        with mock.patch.dict(sys.modules, {"capability_resolver": None}):
            self.assert_error(self.call(), "resolver-unavailable")
        self.assertEqual(self.entries(), [MARKER])

    def test_discard_never_removes_a_directory_it_did_not_create(self) -> None:
        def swap(scratch):
            scratch.rename(self.base / "ours")
            scratch.mkdir()
            (scratch / "theirs").write_text("keep")

        with self.before_publish(swap):
            self.assertEqual(self.call()[0], 1)
        theirs = scratch_of(self.stage)
        self.assertEqual((theirs / "theirs").read_text(), "keep")


class InterruptionTests(base.Fixture):
    CHILD = """
import os, shutil, signal, sys
sys.path.insert(0, {tests!r})
import test_agent_sync_reconcile as base
module = base.reconcile
number = signal.Signals[sys.argv[1]]
fire = lambda: os.kill(os.getpid(), number)
{patch}
sys.exit(module.main(sys.argv[2:]))
"""
    PATCHES = {
        "before publish": "module._before_publish = fire",
        "after rename": """original = module._rename_noreplace
def wrapped(fd, name):
    original(fd, name); fire()
module._rename_noreplace = wrapped""",
        "inside the rename call": """original = module._renameat2
def wrapped(fd, source, target):
    original(fd, source, target)
    if target == module.FINAL_NAME: fire()
module._renameat2 = wrapped""",
        "again during scratch cleanup": """original = shutil.rmtree
armed = []
def before():
    armed.append(1); fire()
module._before_publish = before
def rmtree(*a, **k):
    if armed: fire()
    original(*a, **k)
shutil.rmtree = rmtree""",
        "first right after a resolver scratch mkdir": """original = os.mkdir
def mkdir(path, *a, **k):
    original(path, *a, **k)
    if str(path).startswith('.agent-sync.resolve.'):
        module.os.mkdir = original; fire()
module.os.mkdir = mkdir""",
        "first as the resolver scratch is closed": """import capability_resolver
armed = []
resolve = capability_resolver.resolve_target_policy
def resolving(target, *a, **k):
    result = resolve(target, *a, **k)
    if target == 'gemini': armed.append(1)
    return result
capability_resolver.resolve_target_policy = resolving
original = os.close
def close(descriptor):
    original(descriptor)
    if armed:
        armed.clear(); fire()
module.os.close = close""",
        "first during resolver partial-tree cleanup": """def write(*a):
    raise OSError(5, 'x')
module.os.write = write
original = shutil.rmtree
def rmtree(*a, **k):
    fire(); original(*a, **k)
shutil.rmtree = rmtree""",
        "first during resolver cleanup": """original = shutil.rmtree
def rmtree(*a, **k):
    fire(); original(*a, **k)
shutil.rmtree = rmtree""",
        "again during quarantine": """publish = module._rename_noreplace
def wrapped(fd, name):
    publish(fd, name); fire()
module._rename_noreplace = wrapped
original = module._renameat2
def renameat2(fd, source, target):
    if source == module.FINAL_NAME: fire()
    original(fd, source, target)
module._renameat2 = renameat2""",
        "during quarantine after another failure": """publish = module._rename_noreplace
def wrapped(fd, name):
    publish(fd, name); os.unlink(sys.argv[5] + '/' + module.FINAL_NAME + '/report.json')
module._rename_noreplace = wrapped
original = module._renameat2
def renameat2(fd, source, target):
    if source == module.FINAL_NAME: fire()
    original(fd, source, target)
module._renameat2 = renameat2""",
        "after commit": """original = module._emit
def emit(payload):
    fire(); original(payload)
module._emit = emit""",
    }

    def child(self, name: str, patch: str):
        script = self.CHILD.format(tests=str(ROOT / "agents/tests"), patch=self.PATCHES[patch])
        return subprocess.run([sys.executable, "-c", script, name, *self.arguments()], capture_output=True,
                              text=True, env=self.environment(), timeout=20)

    def check(self, patch: str, quarantined: bool, code: str = "interrupted") -> None:
        for name in ("SIGTERM", "SIGHUP", "SIGINT"):
            with self.subTest(signal=name, point=patch):
                self.assert_error(self.child(name, patch), code)
                rejected = rejected_dirs(self.stage)
                self.assertEqual(len(rejected), int(quarantined), self.entries())
                left = [e for e in self.entries() if not e.startswith(".agent-sync.rejected.")]
                self.assertEqual(left, [MARKER] if "resolver" in patch else [MARKER, LOCK])
                shutil.rmtree(self.stage)
                self.stage = self.make_stage("stage")

    def test_before_publication_cleans_scratch(self) -> None:
        self.check("before publish", False)

    def test_after_rename_quarantines(self) -> None:
        self.check("after rename", True)

    def test_signal_arriving_during_the_rename_syscall_still_quarantines(self) -> None:
        self.check("inside the rename call", True)

    def test_second_signal_cannot_interrupt_cleanup(self) -> None:
        self.check("again during scratch cleanup", False)

    def test_signal_during_resolver_cleanup_is_deferred_until_clean(self) -> None:
        self.check("first during resolver cleanup", False)

    def test_signal_right_after_creating_a_scratch_directory_is_deferred(self) -> None:
        self.check("first right after a resolver scratch mkdir", False)

    def test_signal_while_the_resolver_scratch_is_released_is_deferred(self) -> None:
        self.check("first as the resolver scratch is closed", False)

    def test_signal_during_partial_tree_cleanup_is_deferred(self) -> None:
        self.check("first during resolver partial-tree cleanup", False)

    def test_second_signal_cannot_interrupt_quarantine(self) -> None:
        self.check("again during quarantine", True)

    def test_signal_during_quarantine_after_another_failure_is_ignored(self) -> None:
        self.check("during quarantine after another failure", True, "verification-failed")

    def test_signal_after_commit_does_not_turn_success_into_failure(self) -> None:
        for name in ("SIGTERM", "SIGHUP", "SIGINT"):
            with self.subTest(name):
                outcome = self.child(name, "after commit")
                self.assertEqual((outcome.returncode, outcome.stderr), (0, ""))
                self.assertEqual(self.entries(), CLEAN_STAGE)

    def test_signal_while_an_error_is_being_reported_adds_no_output(self) -> None:
        branches = {
            "stage-unsafe": "os.chmod(sys.argv[5], 0o755)",
            "interrupted": "def boom(*a, **k): raise KeyboardInterrupt\nmodule._build_report = boom",
            "filesystem-error": "def boom(*a, **k): raise OSError(5, 'x')\nmodule._build_report = boom",
            "internal-error": "def boom(*a, **k): raise RuntimeError('x')\nmodule._build_report = boom",
        }
        for code, cause in branches.items():
            with self.subTest(code):
                patch = cause + "\nreport = module._fail\ndef fail(value):\n    fire(); report(value)\nmodule._fail = fail"
                script = self.CHILD.format(tests=str(ROOT / "agents/tests"), patch=patch)
                outcome = subprocess.run([sys.executable, "-c", script, "SIGTERM", *self.arguments()],
                                         capture_output=True, text=True, env=self.environment(), timeout=20)
                self.assert_error(outcome, code)
                self.stage.chmod(0o700)

    def test_keyboard_interrupt_raised_in_process(self) -> None:
        home = tree_snapshot(self.home)
        with mock.patch.object(reconcile, "_rename_noreplace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                reconcile._execute(str(self.home), str(self.stage))
            self.assertEqual(self.entries(), [MARKER, LOCK])
            self.assert_error(self.call(), "interrupted")
        self.assertEqual(self.entries(), [MARKER, LOCK])
        self.assertEqual(tree_snapshot(self.home), home)

    def test_handlers_are_restored_after_main(self) -> None:
        numbers = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)

        def sentinel(*_args):
            pass

        previous = [signal.signal(number, sentinel) for number in numbers]
        try:
            self.assertEqual(self.call()[0], 0)
            self.assertEqual([signal.getsignal(n) for n in numbers], [sentinel] * 3)
        finally:
            for number, handler in zip(numbers, previous):
                signal.signal(number, handler)

    def test_only_the_first_signal_raises(self) -> None:
        """Isolates the one-shot handler from the explicit quieting and deferral around cleanup."""
        numbers = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
        for first in numbers:
            with self.subTest(first.name), reconcile._signal_scope():
                with self.assertRaises(reconcile._Interrupted):
                    os.kill(os.getpid(), first)
                    time.sleep(1)
                try:
                    for second in numbers:
                        os.kill(os.getpid(), second)
                    time.sleep(0.05)
                except reconcile._Interrupted:
                    self.fail("a second signal interrupted the unwinding")


class LockAndConcurrencyTests(base.Fixture):
    def spawn(self, argv=None):
        return subprocess.Popen([sys.executable, str(ENTRY), *(argv or self.arguments())],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.environment())

    def hold_lock(self) -> int:
        descriptor = os.open(self.stage / LOCK, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        return descriptor

    def wait_until_blocked(self, process) -> None:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not any(n.startswith(".agent-sync.") and n != LOCK and n != MARKER
                                                      for n in os.listdir(self.stage)):
            if process.poll() is not None:
                break
            time.sleep(0.001)
        time.sleep(1.5)

    def test_a_held_stage_lock_blocks_publication(self) -> None:
        descriptor = self.hold_lock()
        process = self.spawn()
        try:
            self.wait_until_blocked(process)
            self.assertIsNone(process.poll())
            self.assertEqual(self.entries(), [MARKER, LOCK])
        finally:
            os.close(descriptor)
        out, err = process.communicate(timeout=20)
        self.assertEqual((process.returncode, err), (0, ""))
        self.assertEqual(self.entries(), CLEAN_STAGE)

    def test_signal_while_waiting_for_the_lock(self) -> None:
        descriptor = self.hold_lock()
        self.addCleanup(os.close, descriptor)
        process = self.spawn()
        self.wait_until_blocked(process)
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=20)
        self.assertEqual((process.returncode, out, err), (1, "", "agent-sync-reconcile: error: interrupted\n"))
        self.assertEqual(self.entries(), [MARKER, LOCK])

    def test_identical_concurrent_runs_on_one_stage(self) -> None:
        for round_ in range(8):
            with self.subTest(round_):
                self.stage = self.make_stage(f"same-{round_}")
                processes = [self.spawn() for _ in range(4)]
                results = [(*p.communicate(timeout=30), p.returncode) for p in processes]
                self.assertEqual({(err, code) for _, err, code in results}, {("", 0)})
                self.assertEqual(len({out for out, _, _ in results}), 1)
                self.assertEqual(self.entries(), CLEAN_STAGE)

    def test_different_inputs_on_one_stage_have_exactly_one_winner(self) -> None:
        other = self.base / "home-two"
        self.write_home(other)
        self.put(AGY01, {"mcpServers": {"serena": {"command": "alternate"}}}, other)
        for round_ in range(8):
            with self.subTest(round_):
                self.stage = self.make_stage(f"diff-{round_}")
                processes = [self.spawn(self.arguments(home=h)) for h in (self.home, other)]
                results = [(*p.communicate(timeout=30), p.returncode) for p in processes]
                winners = [(index, r) for index, r in enumerate(results) if r[2] != 1]
                self.assertEqual(len(winners), 1, results)
                index, (out, err, code) = winners[0]
                self.assertEqual((code, err), ((0, 2)[index], ""))
                loser = results[1 - index]
                self.assertEqual(loser, ("", "agent-sync-reconcile: error: destination-conflict\n", 1))
                self.assertEqual(json.loads(out)["candidate_digest"], independent_digest(self.stage / FINAL_NAME))
                self.assertEqual(self.entries(), CLEAN_STAGE)

    def test_distinct_stages_do_not_share_a_lock(self) -> None:
        descriptor = self.hold_lock()
        self.addCleanup(os.close, descriptor)
        stages = [self.make_stage(f"distinct-{i}") for i in range(4)]
        processes = [self.spawn(self.arguments(stage=s)) for s in stages]
        results = [(*p.communicate(timeout=30), p.returncode) for p in processes]
        self.assertEqual({(err, code) for _, err, code in results}, {("", 0)})
        self.assertEqual(len({out for out, _, _ in results}), 1)
        for stage in stages:
            self.assertEqual(self.entries(stage), CLEAN_STAGE)

    def test_umask_and_setgid_do_not_change_output_modes(self) -> None:
        parent = self.base / "setgid-parent"
        parent.mkdir()
        parent.chmod(0o2700)
        stage = parent / "stage"
        stage.mkdir(mode=0o700)
        self.assertEqual(stat.S_IMODE(stage.stat().st_mode), 0o2700, "filesystem did not inherit setgid")
        self.write_marker(stage)
        self.assert_error(self.cli(self.arguments(stage=stage)), "stage-unsafe")
        self.assertEqual(self.entries(stage), [MARKER])
        stage.chmod(0o700)
        for mask in (0o000, 0o077, 0o277, 0o777):
            with self.subTest(oct(mask)):
                old = os.umask(mask)
                try:
                    outcome = self.call(self.arguments(stage=stage))
                    self.assertEqual(os.umask(mask), mask, "umask not restored")
                finally:
                    os.umask(old)
                self.assertEqual((outcome[0], outcome[2]), (0, ""))
                final = stage / FINAL_NAME
                self.assertEqual({stat.S_IMODE(p.stat().st_mode) for p in [final, *final.rglob("*")]},
                                 {0o600, 0o700})
                self.assertEqual(stat.S_IMODE((stage / LOCK).stat().st_mode), 0o600)
                shutil.rmtree(final)
                (stage / LOCK).unlink()


class ConsumptionTests(base.Fixture):
    def setUp(self) -> None:
        super().setUp()
        _, line, _ = self.reconcile_ok(0, stage=self.stage)
        self.digest = line["candidate_digest"]
        self.final = self.stage / FINAL_NAME

    def verify(self, value=None, stage=None):
        return self.cli(["--verify-digest", value or self.digest, "--stage-parent", str(stage or self.stage)],
                        timeout=10)

    def test_returns_the_verified_bytes_and_writes_nothing(self) -> None:
        before = tree_snapshot(self.base)
        contents = reconcile.load_verified_candidate(self.stage, self.digest)
        self.assertEqual(contents, {k: v for k, (_, v) in published(self.final).items()})
        outcome = self.verify()
        self.assertEqual((outcome.returncode, outcome.stderr), (0, ""))
        self.assertEqual(outcome.stdout, f'{{"candidate_digest": "{self.digest}", "status": "verified"}}\n')
        self.assertEqual(tree_snapshot(self.base), before)
        report = json.loads(contents["report.json"])
        (self.final / "report.json").write_text("changed later")
        self.assertEqual(json.loads(contents["report.json"]), report)

    def test_every_alteration_fails(self) -> None:
        import test_agent_sync_publication as me

        golden = self.base / "golden"
        shutil.copytree(self.final, golden)
        for tamper in me.TAMPERS:
            with self.subTest(tamper.__name__):
                tamper(self.final)
                self.assert_error(self.verify(), "verification-failed")
                with self.assertRaises(reconcile.ReconcileError):
                    reconcile.load_verified_candidate(self.stage, self.digest)
                for current, dirs, _ in os.walk(self.final):
                    for name in dirs:
                        path = os.path.join(current, name)
                        if not os.path.islink(path):
                            os.chmod(path, 0o700)
                shutil.rmtree(self.final)
                for name in ("outside-target", "outside-link", "outside-hub"):
                    path = self.base / name
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink(missing_ok=True)
                shutil.copytree(golden, self.final)
                self.assertEqual(self.verify().returncode, 0)

    def test_self_consistent_rewrite_cannot_match_the_external_digest(self) -> None:
        edit(self.final)
        forged = independent_digest(self.final)
        self.assertNotEqual(forged, self.digest)
        for name in ("candidate_digest", "agent-sync-candidate.sha256"):  # a digest beside the artifacts is ignored
            (self.stage / name).write_text(forged + "\n")
        self.assert_error(self.verify(), "verification-failed")

    def test_wrong_digest_missing_or_linked_candidate_and_bad_digest(self) -> None:
        self.assert_error(self.verify("0" * 64), "verification-failed")
        self.final.rename(self.base / "away")
        self.assert_error(self.verify(), "verification-failed")
        self.final.symlink_to(self.base / "away")
        self.assert_error(self.verify(), "verification-failed")
        for bad in ("", "x", self.digest.upper(), self.digest + "\n", None):
            with self.subTest(bad=bad):
                with self.assertRaises(reconcile.ReconcileError) as caught:
                    reconcile.load_verified_candidate(self.stage, bad)
                self.assertEqual(caught.exception.code, "invalid-invocation")

    def test_consumer_requires_an_authorized_stage(self) -> None:
        (self.stage / MARKER).unlink()
        self.assert_error(self.verify(), "stage-marker-invalid")

    def test_replacement_or_stage_move_during_consumption_fails(self) -> None:
        original = reconcile._require_binding

        def swap_final():
            self.final.rename(self.base / "old")
            shutil.copytree(self.base / "old", self.final)

        def move_stage():
            self.stage.rename(self.base / "moved")
            self.make_stage("stage")

        for change, code in ((swap_final, "candidate-replaced"), (move_stage, "stage-changed")):
            with self.subTest(code):
                def wrapped(stage, parent_fd):
                    change()
                    original(stage, parent_fd)

                with mock.patch.object(reconcile, "_require_binding", wrapped):
                    with self.assertRaises(reconcile.ReconcileError) as caught:
                        reconcile.load_verified_candidate(self.stage, self.digest)
                self.assertEqual(caught.exception.code, code)


class HostileRaceAndEnvironmentTests(SeamCase):
    """Races by a same-UID process, and filesystem features, that each single safeguard answers."""

    def before_open(self, leaf: str, action):
        """Run action(directory_fd) once, right before the tool opens an existing entry named leaf."""
        original = os.open
        done = []

        def opening(path, flags, *args, **kwargs):
            if path == leaf and kwargs.get("dir_fd") is not None and not flags & os.O_CREAT and not done:
                done.append(1)
                action(kwargs["dir_fd"])
            return original(path, flags, *args, **kwargs)

        patch = mock.patch.object(reconcile.os, "open", opening)
        self.addCleanup(lambda: self.assertTrue(done, "the race was never triggered"))
        return patch

    def link_to_the_same_inode(self, leaf: str):
        """Move the entry aside and leave a link to it: (device, inode) stays equal."""
        def action(directory):
            aside = self.base / "same-inode"
            os.rename(leaf, aside, src_dir_fd=directory)
            os.symlink(aside, leaf, dir_fd=directory)

        return action

    def test_reader_refuses_a_link_to_the_same_inode_swapped_in_before_open(self) -> None:
        with self.before_open("config.toml", self.link_to_the_same_inode("config.toml")):
            self.assertEqual(reconcile._read_input(self.home, CODEX).state, "changed-during-read")

    def test_verifier_refuses_a_link_to_the_same_inode_swapped_in_before_open(self) -> None:
        self.assertEqual(self.call()[0], 0)
        digest_ = independent_digest(self.stage / FINAL_NAME)
        with self.before_open("report.json", self.link_to_the_same_inode("report.json")):
            with self.assertRaises(reconcile.ReconcileError) as caught:
                reconcile.load_verified_candidate(self.stage, digest_)
        self.assertEqual(caught.exception.code, "verification-failed")
        self.assertTrue((self.stage / FINAL_NAME / "report.json").is_symlink())

    def reused_inode(self, target: Path):
        """Simulate inode-number reuse: any FIFO reports the (device, inode) the target had."""
        original = reconcile._ident
        reused = original(os.stat(target))
        return mock.patch.object(
            reconcile, "_ident",
            lambda info: reused if stat.S_ISFIFO(info.st_mode) else original(info))

    def test_reader_refuses_a_fifo_that_reuses_the_inode_number(self) -> None:
        def action(directory):
            os.unlink("config.toml", dir_fd=directory)
            os.mkfifo("config.toml", 0o600, dir_fd=directory)

        with self.reused_inode(self.home / CODEX), self.before_open("config.toml", action):
            self.assertEqual(reconcile._read_input(self.home, CODEX).state, "changed-during-read")

    def test_verifier_refuses_a_fifo_that_reuses_the_inode_number(self) -> None:
        self.assertEqual(self.call()[0], 0)
        report = self.stage / FINAL_NAME / "report.json"
        digest_ = independent_digest(self.stage / FINAL_NAME)
        data = report.read_bytes()
        writers = []

        def action(directory):
            os.unlink("report.json", dir_fd=directory)
            os.mkfifo("report.json", 0o600, dir_fd=directory)
            writer = os.open("report.json", os.O_RDWR | os.O_NONBLOCK, dir_fd=directory)
            os.write(writer, data)  # exactly the expected bytes, waiting in the pipe
            writers.append(writer)

        original = reconcile._read_bounded

        def reading(descriptor, limit):
            if writers and stat.S_ISFIFO(os.fstat(descriptor).st_mode):
                os.close(writers.pop())  # the reader now sees the bytes and then end of file
            return original(descriptor, limit)

        with self.reused_inode(report), self.before_open("report.json", action), \
                mock.patch.object(reconcile, "_read_bounded", reading):
            try:
                with self.assertRaises(reconcile.ReconcileError) as caught:
                    reconcile.load_verified_candidate(self.stage, digest_)
            finally:
                for writer in writers:
                    os.close(writer)
        self.assertEqual(caught.exception.code, "verification-failed")

    def plant_before_creation(self, leaf: str, victim: Path, kind):
        original = os.open

        def opening(path, flags, *args, **kwargs):
            if path == leaf and flags & os.O_CREAT and kwargs.get("dir_fd") is not None:
                kind(victim, leaf, kwargs["dir_fd"])
            return original(path, flags, *args, **kwargs)

        return mock.patch.object(reconcile.os, "open", opening)

    def test_planted_link_at_a_private_file_name_never_writes_outside_the_stage(self) -> None:
        plants = {
            "hardlink": lambda victim, leaf, fd: os.link(victim, leaf, dst_dir_fd=fd),
            "symlink": lambda victim, leaf, fd: os.symlink(victim, leaf, dir_fd=fd),
        }
        # inputs.json exists only in the publication tree; shared-servers.json is in the resolver tree first.
        for leaf in ("inputs.json", "shared-servers.json"):
            for label, kind in plants.items():
                with self.subTest(leaf=leaf, kind=label):
                    victim = self.base / f"outside-victim-{leaf}-{label}"
                    victim.write_bytes(b"VICTIM-ORIGINAL")
                    before = (victim.read_bytes(), victim.stat().st_ino, stat.S_IMODE(victim.stat().st_mode))
                    with self.plant_before_creation(leaf, victim, kind):
                        outcome = self.call()
                    self.assertEqual(
                        (victim.read_bytes(), victim.stat().st_ino, stat.S_IMODE(victim.stat().st_mode)), before)
                    self.assert_error(outcome, "filesystem-error")
                    self.assertEqual(victim.stat().st_nlink, 1)
                    self.assertFalse((self.stage / FINAL_NAME).exists())
                    self.assertEqual([e for e in self.entries() if e not in (MARKER, LOCK)], [])

    def test_leased_lock_file_is_refused_at_once(self) -> None:
        lock = self.stage / LOCK
        lock.write_bytes(b"")
        lock.chmod(0o600)
        previous = signal.signal(signal.SIGIO, signal.SIG_IGN)  # sent to the holder on a lease break
        self.addCleanup(signal.signal, signal.SIGIO, previous)
        holder = os.open(lock, os.O_RDWR)
        self.addCleanup(os.close, holder)
        set_lease = getattr(fcntl, "F_SETLEASE", 1024)
        fcntl.fcntl(holder, set_lease, fcntl.F_WRLCK)
        try:
            started = time.monotonic()
            self.assert_error(self.cli(timeout=15), "lock-unsafe")
            self.assertLess(time.monotonic() - started, 15)
        finally:
            fcntl.fcntl(holder, set_lease, fcntl.F_UNLCK)
        self.assertEqual(self.entries(), [MARKER, LOCK])

    def test_default_acl_that_strips_directory_search_does_not_break_publication(self) -> None:
        entries = ((0x01, 6), (0x04, 0), (0x20, 0))  # default ACL: user::rw-, group::---, other::---
        acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", tag, perm, 0xFFFFFFFF) for tag, perm in entries)
        os.setxattr(self.stage, "system.posix_acl_default", acl)
        probe = self.stage / "probe"
        probe.mkdir(mode=0o700)
        self.assertEqual(stat.S_IMODE(probe.stat().st_mode), 0o600, "the default ACL is not in effect")
        probe.rmdir()
        code, out, err = self.call()
        self.assertEqual((code, err), (0, ""))
        final = self.stage / FINAL_NAME
        self.assertEqual({stat.S_IMODE(p.stat().st_mode) for p in [final, *final.rglob("*")] if p.is_dir()}, {0o700})
        self.assertEqual({stat.S_IMODE(p.stat().st_mode) for p in final.rglob("*") if p.is_file()}, {0o600})
        self.assertEqual(self.entries(), CLEAN_STAGE)

    def test_marker_that_cannot_be_inspected_is_a_marker_error(self) -> None:
        original = reconcile._check_marker

        def without_search_permission(descriptor, stage):
            os.chmod(stage, 0o600)  # after the stage mode check, before the marker is looked up
            try:
                original(descriptor, stage)
            finally:
                os.chmod(stage, 0o700)

        with mock.patch.object(reconcile, "_check_marker", without_search_permission):
            self.assert_error(self.call(), "stage-marker-invalid")
        self.assertEqual(self.entries(), [MARKER])

    def test_stage_renamed_during_authorization_receives_no_writes(self) -> None:
        """Only the path comparison still relates two names that no longer exist."""
        original = reconcile._check_marker
        moved = self.base / "stage-moved-away"
        done = []

        def renaming(descriptor, stage):
            original(descriptor, stage)
            if not done:
                done.append(1)
                self.stage.rename(moved)

        for label, value in (("equal", self.stage), ("below", self.stage / "config")):
            with self.subTest(label):
                done.clear()
                with mock.patch.dict(os.environ, {"CODEX_HOME": str(value)}), \
                        mock.patch.object(reconcile, "_check_marker", renaming):
                    self.assert_error(self.call(), "stage-unsafe")
                self.assertEqual(os.listdir(moved), [MARKER])
                moved.rename(self.stage)


class CanonicalFailureOrderTests(base.Fixture):
    def test_first_invalid_canonical_source_decides_even_if_the_checkout_then_vanishes(self) -> None:
        copy = self.base / "candidate-copy"
        shutil.copytree(ROOT / "agents", copy / "agents")
        module = load_module(copy, "agent_sync_reconcile_vanishing")
        (copy / "agents/policies/engineering-policy.md").unlink()
        original = module._read_input

        def vanishing(root, relative, *args):
            found = original(root, relative, *args)
            if relative == "policies/engineering-policy.md" and found.state != "ok":
                (copy / "agents").rename(copy / "agents-vanished")
            return found

        with mock.patch.object(module, "_read_input", vanishing):
            self.assert_error(self.call(module=module), "canonical-invalid")
        self.assertEqual(self.entries(), [MARKER])

    def test_rejected_host_policy_file_never_reaches_the_vendor_parser_module(self) -> None:
        donor = self.base / "donor.json"
        donor.write_text("{}")
        policy = self.base / "policy.json"
        policy.symlink_to(donor)
        script = (
            "import runpy, sys\n"
            f"sys.argv = ['x', *{self.arguments(None, None, '--host-policy', str(policy))!r}]\n"
            "try:\n"
            f"    runpy.run_path({str(ENTRY)!r}, run_name='__main__')\n"
            "except SystemExit as done:\n"
            "    print(done.code, 'host_policy' in sys.modules)\n"
        )
        outcome = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                                 env=self.environment(), timeout=20)
        self.assertEqual((outcome.stdout, outcome.stderr),
                         ("1 False\n", "agent-sync-reconcile: error: host-policy-invalid\n"))


class ContainmentAndVendorTests(base.Fixture):
    HOOK = """
import json, os, sys, runpy
events = set()
stage = {stage!r}
def hook(event, args):
    if event.startswith(('subprocess.', 'os.exec', 'os.spawn', 'os.posix_spawn', 'os.system', 'os.fork',
                         'socket.', 'sqlite3.', 'pty.', 'urllib.', 'http.')):
        events.add(event)
    if event == 'open' and isinstance(args[0], str) and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
        if args[0].startswith('/') and not args[0].startswith(stage + '/'):
            events.add('write-outside:' + args[0])
    if event == 'ctypes.dlsym':
        events.add('dlsym:' + args[1])
sys.addaudithook(hook)
sys.argv = ['x', *{argv!r}]
try:
    runpy.run_path({entry!r}, run_name='__main__')
except SystemExit as exit:
    code = exit.code
vendor = {vendor!r}
loaded = sorted(os.path.basename(m.__file__) for m in list(sys.modules.values())
                if str(getattr(m, '__file__', '') or '').startswith(vendor))
print(json.dumps({{'code': code, 'events': sorted(events), 'vendor': loaded}}))
"""

    def test_no_subprocess_network_or_write_outside_the_stage(self) -> None:
        self.put(".hermes/config.yaml", "x\n")
        policy = self.base / "policy.json"
        policy.write_text(json.dumps({"schema_version": 1, "capability_ownership": {"capabilities": {
            "serena": {"targets": {"codex": {"selection": "disabled", "reason": "r"}}}}}}))
        self.put(CODEX, 'model = "x"\n')  # correct on a host that disables Codex Serena
        argv = self.arguments(None, None, "--host-policy", str(policy))
        script = self.HOOK.format(stage=str(self.stage), argv=argv, entry=str(ENTRY), vendor=str(VENDOR))

        def snapshot():
            result = {}
            for root in (self.base, Path.home()):
                for name, value in tree_snapshot(root).items():
                    path = root / name
                    if path != self.stage and self.stage not in path.parents:
                        result[str(path)] = value
            return result

        before = snapshot()
        outcome = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                                 env=self.environment(), timeout=20)
        self.assertEqual(outcome.stderr, "")
        result = json.loads(outcome.stdout.splitlines()[-1])
        self.assertEqual(result, {
            "code": 0, "events": ["dlsym:renameat2"],
            "vendor": ["capability_resolver.py", "host_policy.py", "hub_manifest.py", "plugin_adapters.py"],
        })
        self.assertEqual(snapshot(), before)

    def test_vendored_files_match_provenance_and_closure_has_no_writer_modules(self) -> None:
        provenance = json.loads((VENDOR / "PROVENANCE.json").read_text())
        self.assertEqual(provenance["agent_sync_version"], "1.14.0")
        self.assertEqual(provenance["archive_sha256"],
                         "140cacdfb814d296dfd5b04fa99d5714a6616953e7a9a94289964fb666a38a2c")
        for name, record in provenance["files"].items():
            self.assertEqual(digest((VENDOR / name).read_bytes()), record["sha256"], name)
        self.assertEqual(sorted(p.name for p in VENDOR.iterdir()),
                         sorted([*provenance["files"], "PROVENANCE.json"]))
        for name in provenance["files"]:
            self.assertFalse(any(word in name for word in ("sync", "init", "cache")), name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
