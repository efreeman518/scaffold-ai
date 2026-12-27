#!/usr/bin/env python3
"""
Self-tests for the author-side Python tooling (stdlib only, never shipped).

Covers the three scripts everything else trusts:
  - scripts/install-to-project.py  - merge/copy/verify logic
  - scripts/validate-instructions.py - pure helpers + mutation tests proving the
    validator actually FAILS on bad input (its real job)
  - tests/golden-path/run-golden-path.py - fixture/prompt extraction, YAML
    transform, and the phase-3 gate

Usage:
    py -3 tests/tooling/run-tooling-tests.py           # full run
    py -3 tests/tooling/run-tooling-tests.py --fast    # skip slow mutation tests

Exit code 0 when all tests pass, 1 otherwise.
"""

from __future__ import annotations

import importlib.util
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parents[2]
FAST = "--fast" in sys.argv
if FAST:
    sys.argv.remove("--fast")


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses resolve string annotations through sys.modules
    spec.loader.exec_module(mod)
    return mod


installer = load_module("installer", REPO_ROOT / "scripts" / "install-to-project.py")
validator = load_module("validator", REPO_ROOT / "scripts" / "validate-instructions.py")
reference_validator = load_module("reference_validator", REPO_ROOT / "scripts" / "validate-reference.py")
goldenpath = load_module("goldenpath", REPO_ROOT / "tests" / "golden-path" / "run-golden-path.py")
ontology = load_module("ontology", REPO_ROOT / "scripts" / "generate-ontology.py")
sys.path.insert(0, str(REPO_ROOT / "scripts"))  # as when a script runs directly: it imports its sibling module
import network_commands  # noqa: E402

clean_tmp = load_module("clean_tmp", REPO_ROOT / "scripts" / "clean-tmp.py")
find_branch = load_module("find_branch", REPO_ROOT / "scripts" / "find-scaffold-branch.py")


class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="tooling-inst-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _planner(self):
        return installer.Planner(dry_run=False)

    def test_should_skip_excluded_parts(self):
        p = self._planner()
        self.assertTrue(p._should_skip(Path("__pycache__/x.pyc")))
        self.assertTrue(p._should_skip(Path("sub/tests/x.md")))
        self.assertFalse(p._should_skip(Path("skills/api.md")))

    def test_copy_file_unchanged_overwrite_and_fresh(self):
        src = self.tmp / "src.md"
        dst = self.tmp / "dst.md"
        src.write_text("same\n", encoding="utf-8")

        p = self._planner()
        p.copy_file(src, dst, "dst.md")  # fresh copy
        self.assertEqual(p.copied, 1)
        self.assertEqual(p.overwritten, [])

        p.copy_file(src, dst, "dst.md")  # identical -> skipped
        self.assertEqual(p.unchanged, 1)
        self.assertEqual(p.copied, 1)

        dst.write_text("edited in target\n", encoding="utf-8")
        p.copy_file(src, dst, "dst.md")  # differs -> overwritten + listed
        self.assertEqual(p.overwritten, ["dst.md"])
        self.assertEqual(dst.read_text(encoding="utf-8"), "same\n")

    def test_merge_file_is_idempotent(self):
        src = self.tmp / "notes.md"
        dst = self.tmp / "target-notes.md"
        src.write_text("# Managed\nmanaged body\n", encoding="utf-8")

        self._planner().merge_file(src, dst, "notes.md")
        first = dst.read_text(encoding="utf-8")
        self.assertIn(installer.MERGE_SENTINEL_START, first)
        self.assertIn("managed body", first)

        self._planner().merge_file(src, dst, "notes.md")
        second = dst.read_text(encoding="utf-8")
        self.assertEqual(first.strip(), second.strip())

    def test_merge_file_preserves_content_outside_sentinels(self):
        src = self.tmp / "notes.md"
        dst = self.tmp / "target-notes.md"
        src.write_text("new managed body\n", encoding="utf-8")
        dst.write_text(
            "user header\n\n"
            + installer.MERGE_SENTINEL_START
            + "\nold managed body\n"
            + installer.MERGE_SENTINEL_END
            + "\n\nuser footer\n",
            encoding="utf-8",
        )
        self._planner().merge_file(src, dst, "notes.md")
        merged = dst.read_text(encoding="utf-8")
        self.assertIn("user header", merged)
        self.assertIn("user footer", merged)
        self.assertIn("new managed body", merged)
        self.assertNotIn("old managed body", merged)

    def test_merge_file_appends_block_to_unmarked_existing_file(self):
        src = self.tmp / "notes.md"
        dst = self.tmp / "target-notes.md"
        src.write_text("managed body\n", encoding="utf-8")
        dst.write_text("pre-existing app instructions\n", encoding="utf-8")
        self._planner().merge_file(src, dst, "notes.md")
        merged = dst.read_text(encoding="utf-8")
        self.assertTrue(merged.startswith("pre-existing app instructions"))
        self.assertIn(installer.MERGE_SENTINEL_START, merged)

    def test_merge_file_separator_only_after_content_and_writes_lf(self):
        src = self.tmp / "notes.md"
        src.write_text("managed body\n", encoding="utf-8")
        block = installer.MERGE_SENTINEL_START + "\nmanaged body\n" + installer.MERGE_SENTINEL_END
        cases = {
            "empty existing file": ("", block + "\n"),
            "whitespace-only file": ("\n\n  \n", block + "\n"),
            "file holding only the block": (
                installer.MERGE_SENTINEL_START + "\nold body\n" + installer.MERGE_SENTINEL_END + "\n",
                block + "\n",
            ),
            "content before the block": (
                "app header\n" + installer.MERGE_SENTINEL_START + "\nold body\n" + installer.MERGE_SENTINEL_END + "\n",
                "app header\n\n" + block + "\n",
            ),
        }
        for name, (existing, expected) in cases.items():
            with self.subTest(name):
                dst = self.tmp / f"{name}.md"
                dst.write_bytes(existing.replace("\n", "\r\n").encode("utf-8"))
                self._planner().merge_file(src, dst, dst.name)
                self.assertEqual(dst.read_bytes(), expected.encode("utf-8"))

    def test_adapt_installed_entrypoint_links(self):
        adapted = installer.adapt_installed_entrypoint_links(
            Path("AGENTS.md"), "see [README.md](README.md) for detail"
        )
        self.assertIn("[.instructions/README.md](.instructions/README.md)", adapted)
        untouched = installer.adapt_installed_entrypoint_links(
            Path("skills/api.md"), "see [README.md](README.md)"
        )
        self.assertIn("[README.md](README.md)", untouched)

    def _make_complete_install(self, root: Path, scope: str = "full") -> None:
        managed_files: dict[str, str] = {}
        managed_blocks: dict[str, str] = {}
        merge_targets = {
            dst_rel for _src, dst_rel, kind in installer.AGENT_COPIES if kind == "merge"
        }
        expected = list(installer.SMOKE_CHECK_PAYLOAD)
        if scope == "full":
            expected += installer.SMOKE_CHECK_HARNESS_ENTRYPOINTS
        for rel in expected:
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x\n", encoding="utf-8")
            if rel not in merge_targets:
                managed_files[rel] = installer.hash_file(p)
        if scope == "full":
            for _src, dst_rel, kind in installer.AGENT_COPIES:
                if kind == "merge":
                    (root / dst_rel).write_text(
                        installer.MERGE_SENTINEL_START + "\nx\n" + installer.MERGE_SENTINEL_END + "\n",
                        encoding="utf-8",
                    )
                    managed_blocks[dst_rel] = installer.hash_bytes(b"x")
        manifest = {
            "format": installer.MANIFEST_FORMAT,
            "scope": scope,
            "sourceRepository": "https://example.test/scaffold",
            "managedFiles": managed_files,
            "managedBlocks": managed_blocks,
        }
        manifest_path = root / installer.MANIFEST_REL
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def test_verify_install_passes_then_detects_missing_file(self):
        root = self.tmp / "app"
        self._make_complete_install(root)
        self.assertEqual(installer.verify_install(root, instructions_only=False), 0)
        (root / ".instructions" / "START-AI.md").unlink()
        self.assertEqual(installer.verify_install(root, instructions_only=False), 1)

    def test_verify_install_detects_tampered_file(self):
        root = self.tmp / "app"
        self._make_complete_install(root)
        (root / ".instructions" / "START-AI.md").write_text("tampered\n", encoding="utf-8")
        self.assertEqual(installer.verify_install(root, instructions_only=False), 1)

    def test_verify_install_detects_missing_sentinels(self):
        root = self.tmp / "app"
        self._make_complete_install(root)
        (root / "AGENTS.md").write_text("no markers here\n", encoding="utf-8")
        self.assertEqual(installer.verify_install(root, instructions_only=False), 1)

    def test_verify_install_detects_tampered_managed_block(self):
        root = self.tmp / "app"
        self._make_complete_install(root)
        (root / "AGENTS.md").write_text(
            installer.MERGE_SENTINEL_START
            + "\ntampered\n"
            + installer.MERGE_SENTINEL_END
            + "\n",
            encoding="utf-8",
        )
        self.assertEqual(installer.verify_install(root, instructions_only=False), 1)

    def test_verify_install_ignores_user_content_and_warns_on_extra_file(self):
        root = self.tmp / "app"
        self._make_complete_install(root)
        harness = root / "AGENTS.md"
        harness.write_text("user content\n\n" + harness.read_text(encoding="utf-8"), encoding="utf-8")
        extra = root / ".instructions" / "consumer-note.md"
        extra.write_text("consumer-owned\n", encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = installer.verify_install(root, instructions_only=False)
        self.assertEqual(result, 0)
        self.assertIn("[warn]", output.getvalue())
        self.assertIn("consumer-note.md", output.getvalue())

    def test_load_manifest_rejects_unsafe_path(self):
        root = self.tmp / "app"
        manifest_path = root / installer.MANIFEST_REL
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps({
                "format": installer.MANIFEST_FORMAT,
                "scope": "full",
                "sourceRepository": "https://example.test/scaffold",
                "managedFiles": {"../outside.md": "0" * 64},
                "managedBlocks": {},
            }),
            encoding="utf-8",
        )
        manifest, error = installer.load_manifest(root)
        self.assertIsNone(manifest)
        self.assertIn("invalid entry", error)

    def test_verify_install_warns_on_unmanifested_legacy_file(self):
        root = self.tmp / "app"
        self._make_complete_install(root)
        legacy = root / ".instructions" / "CLAUDE.md"
        legacy.write_text("locally owned legacy content\n", encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(installer.verify_install(root, instructions_only=False), 0)
        self.assertIn("unmanifested file(s) left untouched", output.getvalue())
        self.assertEqual(legacy.read_text(encoding="utf-8"), "locally owned legacy content\n")

    def test_plan_pruning_removes_unchanged_and_rejects_changed_file(self):
        root = self.tmp / "app"
        old = root / ".instructions" / "old.md"
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text("old managed content\n", encoding="utf-8")
        previous = {
            "managedFiles": {".instructions/old.md": installer.hash_file(old)},
            "managedBlocks": {},
        }
        expected = {"managedFiles": {}, "managedBlocks": {}}

        removed, blocks, conflicts = installer.plan_pruning(
            root, previous, expected, instructions_only=False
        )
        self.assertEqual(removed, [".instructions/old.md"])
        self.assertEqual(blocks, [])
        self.assertEqual(conflicts, [])

        old.write_text("local edit\n", encoding="utf-8")
        removed, _blocks, conflicts = installer.plan_pruning(
            root, previous, expected, instructions_only=False
        )
        self.assertEqual(removed, [])
        self.assertEqual(conflicts, [".instructions/old.md"])

    def test_plan_pruning_handles_removed_managed_block_safely(self):
        root = self.tmp / "app"
        harness = root / "AGENTS.md"
        harness.parent.mkdir(parents=True, exist_ok=True)
        harness.write_text(
            "user content\n\n"
            + installer.MERGE_SENTINEL_START
            + "\nmanaged\n"
            + installer.MERGE_SENTINEL_END
            + "\n",
            encoding="utf-8",
        )
        previous = {
            "managedFiles": {},
            "managedBlocks": {"AGENTS.md": installer.hash_bytes(b"managed")},
        }
        expected = {"managedFiles": {}, "managedBlocks": {}}

        files, blocks, conflicts = installer.plan_pruning(
            root, previous, expected, instructions_only=False
        )
        self.assertEqual(files, [])
        self.assertEqual(blocks, ["AGENTS.md"])
        self.assertEqual(conflicts, [])

        harness.write_text(harness.read_text(encoding="utf-8").replace("managed", "local edit"), encoding="utf-8")
        _files, blocks, conflicts = installer.plan_pruning(
            root, previous, expected, instructions_only=False
        )
        self.assertEqual(blocks, [])
        self.assertEqual(conflicts, ["AGENTS.md (managed block)"])

    def test_fresh_install_passes_full_verification(self):
        app = self.tmp / "fresh"
        app.mkdir()
        with (
            mock.patch.object(
                sys,
                "argv",
                ["install-to-project.py", "--target", str(app), "--verify"],
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(installer.main(), 0)

    def test_install_prunes_only_hash_matching_removed_file(self):
        app = self.tmp / "update"
        app.mkdir()
        with (
            mock.patch.object(sys, "argv", ["install-to-project.py", "--target", str(app)]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(installer.main(), 0)

        manifest_path = app / installer.MANIFEST_REL
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        removed_rel = ".instructions/upstream-removed.md"
        removed = app / removed_rel
        removed.write_text("prior managed content\n", encoding="utf-8")
        manifest["managedFiles"][removed_rel] = installer.hash_file(removed)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with (
            mock.patch.object(sys, "argv", ["install-to-project.py", "--target", str(app)]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(installer.main(), 0)
        self.assertFalse(removed.exists())

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        conflict_rel = ".instructions/locally-changed-removed.md"
        conflict = app / conflict_rel
        conflict.write_text("prior managed content\n", encoding="utf-8")
        manifest["managedFiles"][conflict_rel] = installer.hash_file(conflict)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        conflict.write_text("local edit\n", encoding="utf-8")
        with (
            mock.patch.object(sys, "argv", ["install-to-project.py", "--target", str(app)]),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(installer.main(), 1)
        self.assertEqual(conflict.read_text(encoding="utf-8"), "local edit\n")

    def test_pre_manifest_install_creates_manifest_and_dry_run_does_not(self):
        app = self.tmp / "app"
        app.mkdir()
        legacy = app / ".instructions" / "CLAUDE.md"
        legacy.parent.mkdir()
        legacy.write_text("locally owned legacy content\n", encoding="utf-8")
        with (
            mock.patch.object(sys, "argv", ["install-to-project.py", "--target", str(app)]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(installer.main(), 0)
        manifest, error = installer.load_manifest(app)
        self.assertIsNone(error)
        self.assertIsNotNone(manifest)
        self.assertIn(".instructions/START-AI.md", manifest["managedFiles"])
        self.assertEqual(legacy.read_text(encoding="utf-8"), "locally owned legacy content\n")

        dry = self.tmp / "dry"
        dry.mkdir()
        with (
            mock.patch.object(
                sys,
                "argv",
                ["install-to-project.py", "--target", str(dry), "--dry-run"],
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(installer.main(), 0)
        self.assertFalse((dry / installer.MANIFEST_REL).exists())

    def test_verify_install_honors_manifest_scope(self):
        root = self.tmp / "scoped"
        self._make_complete_install(root, scope="instructions-only")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(installer.verify_install(root, False), 0)

    def test_instructions_only_reinstall_preserves_full_scope_records(self):
        app = self.tmp / "rescoped"
        app.mkdir()
        with (
            mock.patch.object(sys, "argv", ["install-to-project.py", "--target", str(app)]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(installer.main(), 0)
        with (
            mock.patch.object(
                sys,
                "argv",
                ["install-to-project.py", "--target", str(app), "--instructions-only"],
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(installer.main(), 0)
        manifest, error = installer.load_manifest(app)
        self.assertIsNone(error)
        self.assertEqual(manifest["scope"], "full")
        self.assertTrue(manifest["managedBlocks"])
        self.assertTrue(any(not rel.startswith(".instructions/") for rel in manifest["managedFiles"]))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(installer.verify_install(app, False), 0)


class WorkflowStateContractTests(unittest.TestCase):
    def test_handoff_template_uses_explicit_active_terminal_contract(self):
        handoff = (REPO_ROOT / "support" / "HANDOFF.md").read_text(encoding="utf-8")
        self.assertIn("workflowStatus: active", handoff)
        self.assertIn("currentSubPhase: complete", handoff)
        self.assertNotIn("instructionVersion:", handoff)

    def test_router_checks_workflow_status_before_phase_fields(self):
        router = (REPO_ROOT / "START-AI.md").read_text(encoding="utf-8")
        status_index = router.index("Read workflowStatus first")
        phase_index = router.index("resume currentPhase/currentSubPhase")
        self.assertLess(status_index, phase_index)
        self.assertIn("complete -> Scaffold workflow is terminal", router)
        self.assertIn("ordinary repository maintenance", router)

    def test_final_validation_is_a_resumable_state(self):
        # The final sub-phase hands off to a separate Final Scaffold Validation session, so HANDOFF.md
        # needs a value an ordinary resume routes to the final checklist.
        handoff = (REPO_ROOT / "support" / "HANDOFF.md").read_text(encoding="utf-8")
        self.assertIn("| final-validation | complete", handoff)
        self.assertIn("sets `currentSubPhase: final-validation`", (REPO_ROOT / "ai" / "SKILL.md").read_text(encoding="utf-8"))
        router = (REPO_ROOT / "START-AI.md").read_text(encoding="utf-8")
        self.assertRegex(router, r"`currentSubPhase: final-validation` loads `support/final-scaffold-checklist\.md` and its code-map owner `support/context-tooling\.md`")
        # The checklist runs in that session alone, never inside the final sub-phase.
        for rel in ("ai/SKILL.md", "support/HANDOFF.md", "support/execution-gates.md", "support/golden-path-sample.md"):
            self.assertNotRegex((REPO_ROOT / rel).read_text(encoding="utf-8"), r"(final|all) enabled Phase 5 sub-phase", rel)
        checklist = (REPO_ROOT / "support" / "final-scaffold-checklist.md").read_text(encoding="utf-8")
        self.assertNotIn("At the final enabled Phase 5 sub-phase", checklist)

    def test_golden_path_fixture_starts_active(self):
        self.assertIn("workflowStatus: active", goldenpath.HANDOFF_FIXTURE)
        self.assertNotIn("instructionVersion:", goldenpath.HANDOFF_FIXTURE)


class ReferenceValidatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="tooling-reference-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _make_always_evidence(self) -> None:
        (self.tmp / "HANDOFF.md").write_text("workflowStatus: complete\n", encoding="utf-8")
        status = self.tmp / ".scaffold" / "REFERENCE-STATUS.md"
        status.parent.mkdir(parents=True, exist_ok=True)
        status.write_text(
            "- `proven`:\n- `deployment-only`:\n- `documented-only`:\n- `not enabled`:\n",
            encoding="utf-8",
        )
        for rel in reference_validator.ALWAYS_PATHS:
            p = self.tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x", encoding="utf-8")

    def _make_conditional_evidence(self, condition_key: str) -> None:
        entry = next(
            item for item in reference_validator.CONDITIONAL_EVIDENCE
            if any(condition_key in condition for condition in item[0])
        )
        _, sentinels, paths = entry
        contents: dict[str, list[str]] = {}
        for rel, expected in sentinels:
            contents.setdefault(rel, []).append(expected)
        for rel, expected in contents.items():
            path = self.tmp / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(expected), encoding="utf-8")
        for rel in paths:
            path = self.tmp / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_text("proof", encoding="utf-8")

    def test_declared_evidence_is_flag_conditional(self):
        self._make_always_evidence()
        # Undeclared capabilities require nothing beyond the always set.
        self.assertEqual(reference_validator.check_declared_evidence(self.tmp, {}), [])
        # A declared capability without its wiring evidence is an error.
        errors = reference_validator.check_declared_evidence(
            self.tmp, {"includeKeyVault": True, "useAspire": True}
        )
        registration = (
            self.tmp / "src" / "Host" / "TaskFlow.Bootstrapper" /
            "Registration" / "RegisterServices.DataProtection.cs"
        )
        self.assertTrue(any(f"missing sentinel file: {registration.relative_to(self.tmp).as_posix()}" in error for error in errors))
        registration.parent.mkdir(parents=True, exist_ok=True)
        registration.write_text("// no key vault wiring", encoding="utf-8")
        errors = reference_validator.check_declared_evidence(
            self.tmp, {"includeKeyVault": True, "useAspire": True}
        )
        self.assertTrue(any("settings.KeyVaultKeyUri" in error for error in errors))
        # Turning the capability off removes the requirement - no scaffold edit needed.
        self.assertEqual(
            reference_validator.check_declared_evidence(self.tmp, {"includeKeyVault": False, "useAspire": True}),
            [],
        )
        # A declared strict dual hosting lane requires the shared selector, topology, probe, and deploy evidence.
        errors = reference_validator.check_declared_evidence(
            self.tmp, {"hostingLanes": ["NonAzure", "Azure"]}
        )
        self.assertTrue(any("src/Shared/TaskFlow.Hosting/HostingLane.cs" in error for error in errors))
        self.assertTrue(any("AppHostLaneTopologyTests.cs" in error for error in errors))
        # Declared-config self-consistency is retained.
        errors = reference_validator.check_declared_evidence(
            self.tmp, {"includeNotifications": False, "notifications": [{"name": "x"}]}
        )
        self.assertTrue(any("notification entries" in error for error in errors))

    def test_strict_lane_contract_validates_defaults_targets_and_tamper_sentinels(self):
        self._make_always_evidence()
        self._make_conditional_evidence("hostingLanes")
        resource = {
            "hostingLanes": ["NonAzure", "Azure"],
            "deployTargets": ["DockerCompose", "ContainerApps"],
            "hostingLaneDefaults": reference_validator.STRICT_LANE_DEFAULTS,
        }
        self.assertEqual(reference_validator.check_declared_evidence(self.tmp, resource), [])

        invalid = {
            **resource,
            "hostingLaneDefaults": {
                **reference_validator.STRICT_LANE_DEFAULTS,
                "NonAzure": {
                    **reference_validator.STRICT_LANE_DEFAULTS["NonAzure"],
                    "storageProvider": "AzureBlob",
                    "deploymentTarget": "ContainerApps",
                },
            },
        }
        errors = reference_validator.check_declared_evidence(self.tmp, invalid)
        self.assertTrue(any("NonAzure.storageProvider must be 'S3'" in error for error in errors))
        self.assertTrue(any("NonAzure.deploymentTarget must be 'DockerCompose'" in error for error in errors))

        custom_missing_defaults = {
            "hostingLanes": ["PrivateCloud"],
            "deployTargets": ["Kubernetes"],
            "hostingLaneDefaults": {},
        }
        errors = reference_validator.check_declared_evidence(self.tmp, custom_missing_defaults)
        self.assertTrue(any("hostingLaneDefaults.PrivateCloud is required" in error for error in errors))

        custom_wrong_target = {
            "hostingLanes": ["PrivateCloud"],
            "deployTargets": ["DockerCompose"],
            "hostingLaneDefaults": {"PrivateCloud": {"deploymentTarget": "Kubernetes"}},
        }
        errors = reference_validator.check_declared_evidence(self.tmp, custom_wrong_target)
        self.assertTrue(any("lane PrivateCloud: deploymentTarget 'Kubernetes' must appear in deployTargets" in error
                            for error in errors))

        lane_tests = self.tmp / "tests" / "Test.Unit" / "Hosting" / "HostingLaneContractTests.cs"
        lane_tests.write_text(
            lane_tests.read_text(encoding="utf-8").replace(
                "Resolve_CrossLaneValue_ThrowsDiagnostic", "removed cross-lane test"
            ),
            encoding="utf-8",
        )
        errors = reference_validator.check_declared_evidence(self.tmp, resource)
        self.assertTrue(any("Resolve_CrossLaneValue_ThrowsDiagnostic" in error for error in errors))

    def test_deployment_only_openobserve_requires_semantic_proof_and_detects_tamper(self):
        self._make_always_evidence()
        self._make_conditional_evidence("externalDependencyModes")
        resource = {"externalDependencyModes": {"openObserve": "deployment-only", "redis": "emulator"}}
        self.assertEqual(reference_validator.check_declared_evidence(self.tmp, resource), [])

        workflow = self.tmp / ".github" / "workflows" / "deploy-vps.yml"
        workflow.write_text(
            workflow.read_text(encoding="utf-8").replace("telemetrygen@sha256:", "removed-smoke:"),
            encoding="utf-8",
        )
        errors = reference_validator.check_declared_evidence(self.tmp, resource)
        self.assertTrue(any("telemetrygen@sha256:" in error for error in errors))

        self.assertEqual(reference_validator.check_declared_evidence(self.tmp, {}), [])

    @unittest.skipUnless(importlib.util.find_spec("jsonschema"), "jsonschema not installed")
    def test_read_model_schema_accepts_only_canonical_providers(self):
        import jsonschema

        schema = json.loads(
            (REPO_ROOT / "schemas" / "resource-implementation.schema.json").read_text(encoding="utf-8")
        )
        provider_schema = schema["properties"]["readModelProviders"]["items"]
        lane_default_schema = schema["$defs"]["hostingLaneDefault"]["properties"]["readModelProvider"]

        for provider in ("Cosmos", "PostgreSqlJsonb", "MongoDb"):
            jsonschema.validate(provider, provider_schema)
            jsonschema.validate(provider, lane_default_schema)
        for provider in ("Relational", "UnknownDocumentStore"):
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(provider, provider_schema)
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(provider, lane_default_schema)

    @unittest.skipUnless(importlib.util.find_spec("jsonschema"), "jsonschema not installed")
    def test_resource_schema_types_extensible_dependency_modes_and_strict_lanes(self):
        import jsonschema

        schema = json.loads(
            (REPO_ROOT / "schemas" / "resource-implementation.schema.json").read_text(encoding="utf-8")
        )
        dependency_schema = {
            "$schema": schema["$schema"],
            "$defs": schema["$defs"],
            "$ref": "#/$defs/externalDependencyModes",
        }
        jsonschema.validate(
            {"openObserve": "deployment-only", "rabbitMq": "emulator", "projectSink": "lazy-optional"},
            dependency_schema,
        )
        for invalid in ({"openObserve": "sometimes"}, {"projectSink": {"mode": "emulator"}}):
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(invalid, dependency_schema)

        azure_schema = schema["$defs"]["azureHostingLaneDefault"]
        nonazure_schema = schema["$defs"]["nonAzureHostingLaneDefault"]
        jsonschema.validate(reference_validator.STRICT_LANE_DEFAULTS["Azure"], azure_schema)
        jsonschema.validate(reference_validator.STRICT_LANE_DEFAULTS["NonAzure"], nonazure_schema)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(
                {**reference_validator.STRICT_LANE_DEFAULTS["NonAzure"], "readModelProvider": "Cosmos"},
                nonazure_schema,
            )

    def test_markdown_links_detect_missing_tracked_target(self):
        docs = self.tmp / "docs"
        docs.mkdir()
        (docs / "ok.md").write_text("ok\n", encoding="utf-8")
        readme = self.tmp / "README.md"
        readme.write_text("[good](docs/ok.md)\n[bad](docs/missing.md)\n", encoding="utf-8")
        errors = reference_validator.check_markdown_links(self.tmp)
        self.assertEqual(len(errors), 1)
        self.assertIn("docs/missing.md", errors[0])

    def test_action_refs_require_full_sha(self):
        workflows = self.tmp / ".github" / "workflows"
        workflows.mkdir(parents=True)
        workflow = workflows / "ci.yml"
        workflow.write_text("steps:\n  - uses: actions/checkout@v7\n", encoding="utf-8")
        self.assertEqual(len(reference_validator.check_action_refs(self.tmp)), 1)
        workflow.write_text(
            "steps:\n  - uses: actions/checkout@" + "a" * 40 + " # latest stable\n",
            encoding="utf-8",
        )
        self.assertEqual(reference_validator.check_action_refs(self.tmp), [])

    def test_dependabot_config_requires_manifests_and_registries(self):
        # No config file: nothing to check (dormant guard).
        self.assertEqual(reference_validator.check_dependabot(self.tmp), [])
        gh = self.tmp / ".github"
        gh.mkdir(parents=True)
        config = gh / "dependabot.yml"
        config.write_text(
            "version: 2\n"
            "updates:\n"
            "  - package-ecosystem: npm\n"
            "    directory: /web\n"
            '  - package-ecosystem: "nuget"\n'
            '    directory: "/"\n',
            encoding="utf-8",
        )
        (self.tmp / "nuget.config").write_text(
            '<add key="private" value="https://nuget.pkg.github.com/x/index.json" />',
            encoding="utf-8",
        )
        errors = reference_validator.check_dependabot(self.tmp)
        self.assertTrue(any("no package.json" in error for error in errors))
        self.assertTrue(any("no project or packages file" in error for error in errors))
        self.assertTrue(any("registries block" in error for error in errors))

        web = self.tmp / "web"
        web.mkdir()
        (web / "package.json").write_text("{}", encoding="utf-8")
        (self.tmp / "Directory.Packages.props").write_text("<Project/>", encoding="utf-8")
        config.write_text(
            "version: 2\n"
            "registries:\n"
            "  private-feed:\n"
            "    type: nuget-feed\n"
            "updates:\n"
            "  - package-ecosystem: npm\n"
            "    directory: /web\n"
            "  - package-ecosystem: nuget\n"
            "    directory: /\n",
            encoding="utf-8",
        )
        self.assertEqual(reference_validator.check_dependabot(self.tmp), [])

    def test_proof_path_extraction_ignores_identifiers(self):
        proof = self.tmp / "proof.md"
        proof.write_text(
            "`src/Host/App`, `tests/Test.Unit/Test.Unit.csproj`, `deploy/compose/docker-compose.yml`, `ApplicationStyleResolver`\n",
            encoding="utf-8",
        )
        self.assertEqual(
            reference_validator.proof_paths(proof),
            ["src/Host/App", "tests/Test.Unit/Test.Unit.csproj", "deploy/compose/docker-compose.yml"],
        )


class ValidatorHelperTests(unittest.TestCase):
    def _make_optional_ai_contract_root(self, root: Path) -> None:
        for rel, required in validator.OPTIONAL_AI_CONTRACT_REQUIREMENTS.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if rel == "templates/test-templates-aspire.md":
                text = (
                    "### Optional Azure LiveAI eligibility before host creation\n"
                    "var unavailable = AzureFoundryTestEligibility.GetUnavailableReason();\n"
                    "await AspireTestHost.EnsureStartedAsync(context);\n"
                    "same pure Azure-selection predicate\n\n---\n"
                )
            else:
                text = "\n".join(required) + "\n"
            path.write_text(text, encoding="utf-8")

    def _make_deployment_hardening_contract_root(self, root: Path) -> None:
        for rel, required in validator.DEPLOYMENT_HARDENING_CONTRACT_REQUIREMENTS.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(required) + "\n", encoding="utf-8")
        for rel in validator.DEPLOYMENT_HARDENING_FORBIDDEN_CLAIMS:
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_text("current policy\n", encoding="utf-8")

    def test_cached_dll_lookup_takes_newest_version_and_highest_framework(self):
        names = ["2.0.132", "3.0.0-dotnet11.12", "3.0.0-dotnet11.9", "2.0.9", "not-a-version"]
        ordered = sorted((Path(n) for n in names), key=validator._version_key, reverse=True)
        self.assertEqual([p.name for p in ordered],
                         ["3.0.0-dotnet11.12", "3.0.0-dotnet11.9", "2.0.132", "2.0.9", "not-a-version"])
        self.assertGreater(validator._version_key(Path("3.0.1")), validator._version_key(Path("3.0.1-rc.1")))

        with tempfile.TemporaryDirectory(prefix="tooling-nuget-") as tmp:
            home = Path(tmp)
            cache = home / ".nuget" / "packages" / "ef.domain.contracts"
            for version, tfm in [("2.0.132", "net10.0"), ("3.0.0-dotnet11.12", "net11.0"), ("3.0.0-dotnet11.12", "netstandard2.0")]:
                lib = cache / version / "lib" / tfm
                lib.mkdir(parents=True, exist_ok=True)
                (lib / "EF.Domain.Contracts.dll").write_bytes(b"")
            with mock.patch.object(validator.Path, "home", return_value=home):
                dll = validator._find_cached_dll("EF.Domain.Contracts")
            self.assertEqual(dll, cache / "3.0.0-dotnet11.12" / "lib" / "net11.0" / "EF.Domain.Contracts.dll")

    def test_tfm_token_spelling_rejects_other_spellings(self):
        with tempfile.TemporaryDirectory(prefix="tooling-tfm-") as tmp:
            root = Path(tmp)
            good = root / "good.md"
            good.write_text("dotnet build -p:TargetFrameworkOverride=$(LatestStableTfm)-browserwasm\n", encoding="utf-8")
            bad = root / "bad.md"
            bad.write_text("bin/Debug/net{X}.0/x\n<tfm>-android\n", encoding="utf-8")
            with mock.patch.object(validator, "INSTRUCTIONS_ROOT", root):
                findings = validator.Findings()
                for path in (good, bad):
                    validator.check_tfm_token_spelling(path, findings)
            self.assertEqual(len(findings.errors), 2, findings.errors)
            self.assertTrue(all("bad.md" in str(e) for e in findings.errors), findings.errors)

    def test_optional_ai_contract_guard_requires_owner_policy_and_prehost_order(self):
        with tempfile.TemporaryDirectory(prefix="tooling-optional-ai-") as tmp:
            root = Path(tmp)
            self._make_optional_ai_contract_root(root)
            with mock.patch.object(validator, "INSTRUCTIONS_ROOT", root):
                findings = validator.Findings()
                validator.check_optional_ai_contract(findings)
                self.assertEqual(findings.errors, [])

                owner = root / "skills" / "ai-integration.md"
                owner.write_text(
                    owner.read_text(encoding="utf-8").replace(
                        "machine capacity, not a contract failure",
                        "capacity issue",
                    ),
                    encoding="utf-8",
                )
                findings = validator.Findings()
                validator.check_optional_ai_contract(findings)

            self.assertTrue(any("machine capacity" in message for _, message in findings.errors))

    def test_optional_ai_contract_guard_rejects_deprecated_failure_claim(self):
        with tempfile.TemporaryDirectory(prefix="tooling-optional-ai-") as tmp:
            root = Path(tmp)
            self._make_optional_ai_contract_root(root)
            testing = root / "skills" / "testing.md"
            testing.write_text(
                testing.read_text(encoding="utf-8")
                + "\nMissing AI configuration, runtime, or model timeout must fail red.\n",
                encoding="utf-8",
            )
            with mock.patch.object(validator, "INSTRUCTIONS_ROOT", root):
                findings = validator.Findings()
                validator.check_optional_ai_contract(findings)

            self.assertTrue(any("deprecated failure claim" in message for _, message in findings.errors))

    def test_deployment_hardening_guard_requires_wasm_interactive_policy(self):
        with tempfile.TemporaryDirectory(prefix="tooling-deployment-hardening-") as tmp:
            root = Path(tmp)
            self._make_deployment_hardening_contract_root(root)
            with mock.patch.object(validator, "INSTRUCTIONS_ROOT", root):
                findings = validator.Findings()
                validator.check_deployment_hardening_contract(findings)
                self.assertEqual(findings.errors, [])

                uno = root / "skills" / "ui-uno-mvux.md"
                uno.write_text(
                    uno.read_text(encoding="utf-8").replace(
                        "`Cross-Origin-Opener-Policy`",
                        "popup header",
                    ),
                    encoding="utf-8",
                )
                findings = validator.Findings()
                validator.check_deployment_hardening_contract(findings)

            self.assertTrue(any("Cross-Origin-Opener-Policy" in message for _, message in findings.errors))

    def test_deployment_hardening_guard_requires_release_cold_start_policy(self):
        with tempfile.TemporaryDirectory(prefix="tooling-deployment-hardening-") as tmp:
            root = Path(tmp)
            self._make_deployment_hardening_contract_root(root)
            platform = root / "skills" / "ui-uno-platforms.md"
            platform.write_text(
                platform.read_text(encoding="utf-8").replace(
                    "`BrowserRenderer.requestRender`",
                    "renderer callback",
                ),
                encoding="utf-8",
            )
            with mock.patch.object(validator, "INSTRUCTIONS_ROOT", root):
                findings = validator.Findings()
                validator.check_deployment_hardening_contract(findings)

            self.assertTrue(any("BrowserRenderer.requestRender" in message for _, message in findings.errors))

    def test_deployment_hardening_guard_rejects_ungated_local_login_claim(self):
        with tempfile.TemporaryDirectory(prefix="tooling-deployment-hardening-") as tmp:
            root = Path(tmp)
            self._make_deployment_hardening_contract_root(root)
            platform = root / "skills" / "ui-uno-platforms.md"
            platform.write_text("The development login is intentionally ungated.\n", encoding="utf-8")
            with mock.patch.object(validator, "INSTRUCTIONS_ROOT", root):
                findings = validator.Findings()
                validator.check_deployment_hardening_contract(findings)

            self.assertTrue(any("forbidden claim" in message for _, message in findings.errors))

    def test_deployment_hardening_guard_requires_deterministic_paging_policy(self):
        with tempfile.TemporaryDirectory(prefix="tooling-deployment-hardening-") as tmp:
            root = Path(tmp)
            self._make_deployment_hardening_contract_root(root)
            repository = root / "templates" / "repository-template.md"
            repository.write_text(
                repository.read_text(encoding="utf-8").replace(
                    "### Paged queries require a deterministic total order",
                    "### Paging",
                ),
                encoding="utf-8",
            )
            with mock.patch.object(validator, "INSTRUCTIONS_ROOT", root):
                findings = validator.Findings()
                validator.check_deployment_hardening_contract(findings)

            self.assertTrue(any("deterministic total order" in message for _, message in findings.errors))

    def test_deployment_hardening_guard_requires_optional_tool_policy(self):
        with tempfile.TemporaryDirectory(prefix="tooling-deployment-hardening-") as tmp:
            root = Path(tmp)
            self._make_deployment_hardening_contract_root(root)
            context = root / "support" / "context-tooling.md"
            original = context.read_text(encoding="utf-8")
            for policy in (
                "never installs, enables, or requires RTK",
                "A PR adding, moving or removing anything the map describes",
            ):
                with self.subTest(policy=policy):
                    context.write_text(original.replace(policy, ""), encoding="utf-8")
                    with mock.patch.object(validator, "INSTRUCTIONS_ROOT", root):
                        findings = validator.Findings()
                        validator.check_deployment_hardening_contract(findings)
                    self.assertTrue(any(policy in message for _, message in findings.errors))

    def test_code_map_guard_reference_patterns(self):
        template = (REPO_ROOT / "templates" / "test-templates-quality.md").read_text(encoding="utf-8")
        guard = template.split("### Code Map Guard", 1)[1].split("```csharp", 1)[1].split("```", 1)[0]
        spans, names, rooted = map(re.compile, re.findall(r'GeneratedRegex\(@"([^"]+)"', guard))
        references = [
            "Dockerfile", ".editorconfig", "App.sln", "src/Name + @.bicep",
            "nuget.config", ".runsettings", "topic.mmd", "image.svg",
        ]
        for reference in references:
            with self.subTest(reference=reference):
                self.assertEqual(spans.fullmatch(f"`{reference}`").group(1), reference)
                self.assertIsNotNone(names.search(reference))
        for non_file in ("System.Text.Json", ".NET", ".github", ".cs", "*.cs", "src/*.cs"):
            with self.subTest(non_file=non_file):
                self.assertIsNone(names.search(non_file))
        for path in ("/docs/missing.md", r"C:\docs\missing.md", r"\docs\missing.md"):
            with self.subTest(path=path):
                self.assertIsNotNone(names.search(path))
                self.assertIsNotNone(rooted.search(path))
        self.assertIsNone(rooted.search("https://example.com/file.md"))
        code = spans.fullmatch("`handlers[key](ctx)`")
        self.assertIsNone(names.search(code.group(1)))
        self.assertIsNone(code.group(2))
        link = spans.fullmatch("[File](../Name%20with%20spaces.cs)")
        self.assertEqual(link.group(2), "../Name%20with%20spaces.cs")
        link = spans.fullmatch("[File](../src/Report(Annual).cs)")
        self.assertEqual(link.group(2), "../src/Report(Annual).cs")

    def test_estimate_unique_tokens_deduplicates_across_loadset_groups(self):
        with tempfile.TemporaryDirectory(prefix="tooling-loadset-") as tmp:
            base = Path(tmp) / "base.md"
            conditional = Path(tmp) / "conditional.md"
            base.write_text("x" * 40, encoding="utf-8")
            conditional.write_text("x" * 40, encoding="utf-8")

            self.assertEqual(validator._estimate_unique_tokens([base], [base]), 10)
            self.assertEqual(
                validator._estimate_unique_tokens([base], {conditional: None}, {conditional: None}),
                20,
            )

    def test_loadset_budget_deduplicates_base_required_and_on_demand(self):
        with tempfile.TemporaryDirectory(prefix="tooling-loadset-") as tmp:
            root = Path(tmp)
            skill = root / "ai" / "SKILL.md"
            shared = root / "shared" / "item.md"
            skill.parent.mkdir(parents=True)
            shared.parent.mkdir(parents=True)
            skill.write_text(
                "## Phase 5 file table\n"
                "Base context: `ai/SKILL.md`\n"
                "| Sub-phase | Skills | Templates | Load on demand |\n"
                "|---|---|---|---|\n"
                "| **5a** | `shared/item` | | `shared/item` |\n",
                encoding="utf-8",
            )
            shared.write_text("x" * 40, encoding="utf-8")
            unique_total = validator._estimate_unique_tokens([skill, shared])

            with (
                mock.patch.object(validator, "INSTRUCTIONS_ROOT", root),
                mock.patch.object(validator, "LOADSET_SESSION_BASE", ["ai/SKILL.md"]),
                mock.patch.object(validator, "LOADSET_REQUIRED_CEILINGS", {"5a": unique_total}),
                mock.patch.object(validator, "LOADSET_FULL_CEILING", unique_total),
            ):
                findings = validator.Findings()
                validator.check_loadset_token_budget(findings)

            self.assertEqual(findings.errors, [])

    def test_strip_fenced_code_blocks_preserves_line_numbers(self):
        text = "before\n```python\ncode [link](x.md)\n```\nafter\n"
        stripped = validator.strip_fenced_code_blocks(text)
        self.assertNotIn("[link](x.md)", stripped)
        self.assertEqual(text.count("\n"), stripped.count("\n"))
        self.assertIn("after", stripped)

    def test_normalize_text(self):
        self.assertEqual(validator.normalize_text("  Foo\t Bar  "), "foo bar")

    def test_action_reference_policy_rejects_mutable_ref(self):
        temp_root = Path(tempfile.mkdtemp(prefix="tooling-action-policy-"))
        self.addCleanup(shutil.rmtree, temp_root, ignore_errors=True)
        path = temp_root / "action-policy.md"
        path.write_text("- uses: actions/checkout@v7\n", encoding="utf-8")
        findings = validator.Findings()
        validator.check_action_reference_policy(path, findings)
        self.assertEqual(len(findings.errors), 1)

        path.write_text("- uses: actions/checkout@<latest-stable-sha>\n", encoding="utf-8")
        findings = validator.Findings()
        validator.check_action_reference_policy(path, findings)
        self.assertEqual(findings.errors, [])

        # Owner-agnostic: any uses: ref is checked, and concrete refs in
        # backticked prose are rejected while <...> placeholders pass.
        path.write_text(
            "- uses: google-github-actions/auth@v3\n"
            "Pin `some-owner/some-action@v2` in prose.\n",
            encoding="utf-8",
        )
        findings = validator.Findings()
        validator.check_action_reference_policy(path, findings)
        self.assertEqual(len(findings.errors), 2)

        path.write_text(
            "- uses: ./.github/actions/local@v1\n"
            "Write `owner/action@<resolved-commit-sha> # <stable-release-tag>` into the workflow.\n"
            "See `azure/login@<latest-stable-sha>` for OIDC.\n",
            encoding="utf-8",
        )
        findings = validator.Findings()
        validator.check_action_reference_policy(path, findings)
        self.assertEqual(findings.errors, [])

    def test_heading_matches_section(self):
        headings = ["Menu Navigation: Always Land On Top Page", "5a - Foundation (TDD)", "Aspire AppHost"]
        self.assertTrue(validator.heading_matches_section(headings, "Menu Navigation"))
        self.assertTrue(validator.heading_matches_section(headings, "5a"))
        self.assertTrue(validator.heading_matches_section(headings, "aspire apphost"))
        self.assertFalse(validator.heading_matches_section(headings, "Nonexistent Section"))
        self.assertFalse(validator.heading_matches_section(headings, ""))

    def test_deprecated_layout_guard_matches_legacy_paths_only(self):
        with tempfile.TemporaryDirectory(prefix="tooling-layout-") as tmp:
            path = Path(tmp) / "paths.md"
            path.write_text(
                "\n".join([
                    "src/Test/Test.Unit/Test.Unit.csproj",
                    r"src\Test\Test.Unit\Test.Unit.csproj",
                    "Test/Test.Endpoints/EndpointsTests.cs",
                    r"Test\Test.Endpoints\EndpointsTests.cs",
                    "src/{SolutionName}.slnx",
                    r"src\TaskFlow.slnx",
                    "src/{SolutionName}.sln",
                    r"src\TaskFlow.sln",
                    "App.sln",
                    "./Test/Test.Unit/Test.Unit.csproj",
                    r"repo\Test\Test.Unit\Test.Unit.csproj",
                    "`Test.Support/Builders/EntityBuilder.cs`",
                    "src/Directory.Build.props",
                    r"src\Directory.Packages.props",
                    "src/global.json",
                    r"src\nuget.config",
                ]),
                encoding="utf-8",
            )
            findings = validator.Findings()
            validator.check_deprecated_layout(path, findings)
            self.assertEqual(len(findings.errors), 16)

            path.write_text(
                "tests/Test.Unit/Test.Unit.csproj\n"
                r"tests\Test.Endpoints\Test.Endpoints.csproj" "\n"
                "TaskFlow.slnx\nDirectory.Build.props\nDirectory.Packages.props\nglobal.json\nnuget.config\n"
                "mysrc/Test.Unit/Test.Unit.csproj\nmy-src/Testing/Test.Unit/Test.Unit.csproj\n"
                "my.src/Testing/Test.Unit/Test.Unit.csproj\nsrc/App.slnx.backup\nmysrc/global.json\n"
                "`tests/Test.Support/Builders/EntityBuilder.cs`\n"
                r"`..\Test.Support\Test.Support.csproj`" "\n"
                "Use legacy `.sln` or `*.sln` only during adoption.\n",
                encoding="utf-8",
            )
            findings = validator.Findings()
            validator.check_deprecated_layout(path, findings)
            self.assertEqual(findings.errors, [])

    def test_test_project_templates_reference_production_under_src(self):
        templates = (
            "test-templates-aspire.md",
            "test-templates-integration.md",
            "test-templates-presentation.md",
            "test-templates-quality.md",
        )
        production_layers = ("Application", "Domain", "Host", "Infrastructure", "UI")
        for name in templates:
            text = (REPO_ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertIn("..\\..\\src\\", text, name)
            for layer in production_layers:
                self.assertNotIn(f"..\\..\\{layer}\\", text, name)
                self.assertNotIn(f"../../{layer}/", text, name)


# Module-level: a function stored as a class attribute would bind as a method
# and receive self as an extra argument inside copytree.
MUTATION_IGNORE = shutil.ignore_patterns(
    ".git", ".venv", ".tmp", "__pycache__", "tests", ".vs", "node_modules", "bin", "obj"
)


@unittest.skipIf(FAST, "--fast: skipping slow validator mutation tests")
class ValidatorMutationTests(unittest.TestCase):
    """Copy the repo to a temp dir, break one thing, prove the validator fails.

    A validator that silently passes on bad input green-lights drift; these are
    the tests that catch that failure mode.
    """

    def _copy_repo(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="tooling-mut-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        dest = tmp / "repo"
        shutil.copytree(REPO_ROOT, dest, ignore=MUTATION_IGNORE)
        return dest

    def _validate(self, root: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(root / "scripts" / "validate-instructions.py")],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )

    def _run_validator(self, root: Path) -> int:
        return self._validate(root).returncode

    def test_baseline_copy_passes(self):
        repo = self._copy_repo()
        self.assertEqual(self._run_validator(repo), 0)

    def test_dangling_link_fails(self):
        repo = self._copy_repo()
        target = repo / "skills" / "api.md"
        target.write_text(
            target.read_text(encoding="utf-8") + "\nSee [missing](does-not-exist-xyz.md).\n",
            encoding="utf-8",
        )
        self.assertEqual(self._run_validator(repo), 1)

    def test_bare_version_prose_fails(self):
        repo = self._copy_repo()
        target = repo / "patterns" / "api-host-wiring.md"
        target.write_text(
            target.read_text(encoding="utf-8") + "\nPin the package to 9.9.9 for stability.\n",
            encoding="utf-8",
        )
        self.assertEqual(self._run_validator(repo), 1)

    def test_deleted_template_fails(self):
        repo = self._copy_repo()
        (repo / "templates" / "endpoint-template.md").unlink()
        self.assertEqual(self._run_validator(repo), 1)

    def test_deprecated_layout_prose_fails(self):
        repo = self._copy_repo()
        target = repo / "patterns" / "api-host-wiring.md"
        target.write_text(
            target.read_text(encoding="utf-8") + "\nBuild src/{SolutionName}.slnx.\n",
            encoding="utf-8",
        )
        self.assertEqual(self._run_validator(repo), 1)

    def test_undeclared_phase1_fixture_key_fails(self):
        """The schema/fixture parity guard still fires for keys next to the ontology block."""
        repo = self._copy_repo()
        target = repo / "support" / "golden-path-sample.md"
        text = target.read_text(encoding="utf-8")
        needle = "      namespace: https://example.com/ontology/enterprise/\n"
        self.assertIn(needle, text)
        target.write_text(text.replace(needle, needle + "ontologyExtra: x\n", 1), encoding="utf-8")
        self.assertEqual(self._run_validator(repo), 1)

    def test_harness_pair_drift_fails(self):
        repo = self._copy_repo()
        target = repo / ".github" / "agents" / "vertical-slice.agent.md"
        text = target.read_text(encoding="utf-8")
        needle = "- Do not skip DI registration or endpoint mapping steps."
        self.assertIn(needle, text)
        target.write_text(text.replace(needle, needle + " Copilot-only drift.", 1), encoding="utf-8")
        proc = self._validate(repo)
        self.assertEqual(proc.returncode, 1)
        line = 1 + [l.rstrip("\r") for l in text.split("<!-- /per-harness -->", 1)[1].strip("\r\n").split("\n")].index(needle)
        self.assertIn(f"shared body differs from .claude/commands/vertical-slice.md at body line {line} ", proc.stdout)

    def test_harness_pair_section_in_per_harness_block_fails(self):
        repo = self._copy_repo()
        for rel in (".claude/commands/vertical-slice.md", ".github/agents/vertical-slice.agent.md"):
            target = repo / rel
            text = target.read_text(encoding="utf-8")
            target.write_text(text.replace("<!-- /per-harness -->", "## Hidden\nHarness-only rule.\n<!-- /per-harness -->", 1), encoding="utf-8")
        proc = self._validate(repo)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("a <!-- per-harness --> block holds a section, list or rule line", proc.stdout)

    def test_harness_pair_rule_in_per_harness_block_fails(self):
        for hidden in ("- Harness-only rule.", "  ### Harness-only rule"):
            with self.subTest(hidden=hidden):
                repo = self._copy_repo()
                for rel in (".claude/commands/vertical-slice.md", ".github/agents/vertical-slice.agent.md"):
                    target = repo / rel
                    text = target.read_text(encoding="utf-8")
                    target.write_text(text.replace("<!-- /per-harness -->", hidden + "\n<!-- /per-harness -->", 1), encoding="utf-8")
                proc = self._validate(repo)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("a <!-- per-harness --> block holds a section, list or rule line", proc.stdout)

    def test_vendor_hand_edit_fails(self):
        repo = self._copy_repo()
        target = repo / "vendor" / "engineering-criteria" / "SKILL.md"
        target.write_text(target.read_text(encoding="utf-8") + "\nLocal tweak.\n", encoding="utf-8")
        proc = self._validate(repo)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("differs from its vendor/SOURCES.json sha256", proc.stdout)

    def test_vendor_manifest_defects_fail(self):
        cases = {
            "unlisted file": ("is not listed in vendor/SOURCES.json",
                              lambda repo, data: (repo / "vendor" / "extra.md").write_text("# Extra\n", encoding="utf-8")),
            "listed file missing": ("which does not exist",
                                    lambda repo, data: (repo / "vendor" / "engineering-criteria" / "SKILL.md").unlink()),
            "malformed entry": ("unreadable vendor manifest",
                                lambda repo, data: data["files"].update({"vendor/engineering-criteria/SKILL.md": "abc"})),
            "entry without path": ("unreadable vendor manifest",
                                   lambda repo, data: data["files"]["vendor/engineering-criteria/SKILL.md"].pop("path")),
        }
        for name, (message, mutate) in cases.items():
            with self.subTest(case=name):
                repo = self._copy_repo()
                manifest = repo / "vendor" / "SOURCES.json"
                data = json.loads(manifest.read_text(encoding="utf-8"))
                mutate(repo, data)
                manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                proc = self._validate(repo)
                self.assertEqual(proc.returncode, 1)
                self.assertIn(message, proc.stdout)

    def _vendor_source(self, repo: Path) -> tuple[dict, Path]:
        """A source tree holding the vendored files (CRLF, as a Windows checkout has them)."""
        entries = json.loads((repo / "vendor" / "SOURCES.json").read_text(encoding="utf-8"))["files"]
        source = repo.parent / "source"
        for rel, entry in entries.items():
            dest = source / entry["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((repo / rel).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        return entries, source

    # Machine-wide git config (hooks, templates, autocrlf) must not reach the throwaway source repos.
    ISOLATED_GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def _sync_vendor(self, repo: Path, source: Path, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(repo / "maintenance" / "sync-vendor.py"), "--from", str(source), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=self.ISOLATED_GIT_ENV,
        )

    def test_sync_vendor_check_reports_stale_copies(self):
        repo = self._copy_repo()
        entries, source = self._vendor_source(repo)
        self.assertEqual(self._sync_vendor(repo, source, "--check").returncode, 0)

        changed = source / entries["vendor/orchestrated-dev/SKILL.md"]["path"]
        changed.write_bytes(changed.read_bytes() + b"Upstream change.\r\n")
        proc = self._sync_vendor(repo, source, "--check")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("stale: vendor/orchestrated-dev/SKILL.md", proc.stdout)

        # A local edit is stale too, even when the source has not moved.
        local = repo / "vendor" / "engineering-criteria" / "SKILL.md"
        local.write_bytes(local.read_bytes() + b"Local tweak.\n")
        proc = self._sync_vendor(repo, source, "--check")
        self.assertIn("stale: vendor/engineering-criteria/SKILL.md", proc.stdout)

    def test_sync_vendor_matches_repository_url_forms(self):
        sync_vendor = load_module("sync_vendor", REPO_ROOT / "maintenance" / "sync-vendor.py")
        cases = {
            "https://github.com/efreeman518/workstation.git\n": True,
            "https://github.com/EFreeman518/Workstation/": True,
            "git@github.com:efreeman518/workstation.git": True,
            "ssh://git@github.com:22/efreeman518/workstation": True,
            "C:\\mirrors\\efreeman518\\workstation.git": True,
            "https://github.com/notefreeman518/workstation": False,
            "https://github.com/efreeman518/workstation-fork": False,
            "C:/src/efreeman518/workstation/.git": True,
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(sync_vendor.names_repository(url, "efreeman518/workstation"), expected)

    def test_sync_vendor_records_pushed_committed_source_only(self):
        repo = self._copy_repo()
        entries, source = self._vendor_source(repo)
        # A lookalike owner ("notefreeman518") must not pass for efreeman518.
        fork = repo.parent / "notefreeman518" / "workstation.git"
        upstream = repo.parent / "efreeman518" / "workstation.git"
        # Git writes read-only object files that the default ignore-errors cleanup would leave behind.
        self.addCleanup(clean_tmp.remove_tree, repo.parent)

        def git(*args: str, cwd: Path = source) -> str:
            return subprocess.run(
                ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                capture_output=True, text=True, check=True, env=self.ISOLATED_GIT_ENV,
            ).stdout.strip()

        fork.parent.mkdir()
        git("init", "-q", "--bare", "-b", "main", str(fork), cwd=repo.parent)
        git("init", "-q")
        git("remote", "add", "origin", str(fork))
        git("add", "-A")
        git("commit", "-q", "-m", "seed")
        git("push", "-q", "origin", "HEAD:refs/heads/main")

        changed = source / entries["vendor/engineering-criteria/SKILL.md"]["path"]
        changed.write_bytes(changed.read_bytes() + b"Upstream change.\r\n")
        proc = self._sync_vendor(repo, source)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("uncommitted changes", proc.stdout)

        git("add", "-A")
        git("commit", "-q", "-m", "change")
        proc = self._sync_vendor(repo, source)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("names efreeman518/workstation; add one", proc.stdout)

        # Pushed, but only to a lookalike fork: the recorded repository could not serve the commit.
        git("push", "-q", "origin", "HEAD:refs/heads/main")
        proc = self._sync_vendor(repo, source)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("names efreeman518/workstation; add one", proc.stdout)

        # On the recorded repository, but only on a branch that may be deleted after a squash merge.
        upstream.parent.mkdir()
        git("init", "-q", "--bare", "-b", "main", str(upstream), cwd=repo.parent)
        git("remote", "add", "upstream", str(upstream))
        git("push", "-q", "upstream", "HEAD~1:refs/heads/main", "HEAD:refs/heads/feature")
        proc = self._sync_vendor(repo, source)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("is not on the default branch of any fetchable remote for efreeman518/workstation", proc.stdout)

        # An unreadable mirror of the same repository is skipped, not fatal.
        # `git remote` lists names sorted, so "archive" is fetched (and fails) before "upstream".
        git("remote", "add", "archive", str(repo.parent / "offline" / "efreeman518" / "workstation.git"))
        git("push", "-q", "upstream", "HEAD:refs/heads/main")
        proc = self._sync_vendor(repo, source)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("git fetch -q failed", proc.stdout)
        recorded = json.loads((repo / "vendor" / "SOURCES.json").read_text(encoding="utf-8"))
        self.assertEqual(recorded["commit"], git("rev-parse", "HEAD"))
        vendored = (repo / "vendor" / "engineering-criteria" / "SKILL.md").read_bytes()
        self.assertNotIn(b"\r\n", vendored)
        self.assertTrue(vendored.endswith(b"Upstream change.\n"))

        # A later entry missing from the commit (ignored on disk) fails before any file is written.
        criteria = repo / "vendor" / "engineering-criteria" / "SKILL.md"
        manifest = repo / "vendor" / "SOURCES.json"
        before = (criteria.read_bytes(), manifest.read_bytes())
        changed.write_bytes(changed.read_bytes() + b"Second change.\r\n")
        untracked = entries["vendor/orchestrated-dev/SKILL.md"]["path"]
        (source / ".gitignore").write_text(untracked + "\n", encoding="utf-8")
        git("rm", "-q", "--cached", untracked)
        git("add", "-A")
        git("commit", "-q", "-m", "untrack")
        git("push", "-q", "upstream", "HEAD:refs/heads/main")
        proc = self._sync_vendor(repo, source)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("git show", proc.stdout)
        self.assertEqual((criteria.read_bytes(), manifest.read_bytes()), before)
        self.assertEqual(self._run_validator(repo), 0)

    def test_harness_pair_ignores_bom_and_per_harness_block(self):
        repo = self._copy_repo()
        target = repo / ".github" / "agents" / "vertical-slice.agent.md"
        text = target.read_text(encoding="utf-8")
        framing = "You are a vertical-slice code generation agent."
        self.assertIn(framing, text)
        target.write_text("\ufeff" + text.replace(framing, "You are a Copilot slice agent.", 1), encoding="utf-8")
        self.assertEqual(self._run_validator(repo), 0)

    def test_harness_pair_shorter_body_fails(self):
        repo = self._copy_repo()
        target = repo / ".github" / "agents" / "vertical-slice.agent.md"
        text = target.read_text(encoding="utf-8")
        cut = text.index("## Output")
        target.write_text(text[:cut], encoding="utf-8")
        # The truncated side ends first, so the reported line is one past its last shared line.
        line = 1 + len(text[:cut].split("<!-- /per-harness -->", 1)[1].strip("\r\n").split("\n"))
        proc = self._validate(repo)
        self.assertEqual(proc.returncode, 1)
        self.assertIn(f"shared body differs from .claude/commands/vertical-slice.md at body line {line} ", proc.stdout)

    def test_concrete_model_name_fails(self):
        repo = self._copy_repo()
        target = repo / "skills" / "ai-integration.md"
        target.write_text(
            target.read_text(encoding="utf-8") + "\nDeploy gpt-4o for chat.\n",
            encoding="utf-8",
        )
        self.assertEqual(self._run_validator(repo), 1)


class ModelNamePatternTests(unittest.TestCase):
    def test_validators_share_one_pattern(self):
        self.assertEqual(validator.CONCRETE_MODEL_PATTERN.pattern, reference_validator.CONCRETE_MODEL_PATTERN.pattern)
        self.assertEqual(validator.CONCRETE_MODEL_PATTERN.flags, reference_validator.CONCRETE_MODEL_PATTERN.flags)

    def test_pattern_matches_names_not_placeholders(self):
        pattern = validator.CONCRETE_MODEL_PATTERN
        for name in ("gpt-4o", "text-embedding-3-small", "o4-mini", "o3", "o1-preview", "claude-sonnet-4",
                     "claude-3-5-sonnet", "claude-3-opus", "gemini-2.5-pro", "gemini-embedding-001"):
            self.assertIsNotNone(pattern.search(f"model: {name}"), name)
        for text in ("model: <latest-stable>", "FoundryModel.OpenAI.<latest-stable>", "embeddingDimensions: 1536",
                     "O3 isotope", "cost O(1)", "--backend claude-cli"):
            self.assertIsNone(pattern.search(text), text)

    def test_reference_scaffold_yaml_rejects_concrete_names(self):
        root = Path(tempfile.mkdtemp(prefix="tooling-ref-models-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / ".scaffold").mkdir()
        artifact = root / ".scaffold" / "resource-implementation.yaml"
        artifact.write_text("models:\n  - name: <latest-stable>\n", encoding="utf-8")
        self.assertEqual(reference_validator.check_scaffold_model_names(root), [])
        artifact.write_text("models:\n  - name: gpt-4o\n", encoding="utf-8")
        errors = reference_validator.check_scaffold_model_names(root)
        self.assertEqual(len(errors), 1)
        self.assertIn("resource-implementation.yaml:2", errors[0])


class RetiredEfSurfaceTests(unittest.TestCase):
    def test_retired_ids_match_current_ones_do_not(self):
        pattern = validator.RETIRED_EF_SURFACE_PATTERN
        for text in ("EF.Utility.UI", "NBomber", "NetArchTest.Rules", "RedisRateLimiting.AspNetCore",
                     "AddGrpcClient2", "AddOpenTelemetryWithConfig", "AddHeaderPropagation()",
                     "[ScopedMessageHandler]", "ConcurrencyMismatchException", "readNoLock: true",
                     "EF.IntegrationTesting.Environment", "DomainResult<T>", "DomainError.Create",
                     "ProblemDetailsHelper.FromErrors", "MapOpenApi().WithDocumentPerVersion()",
                     "StaticFailureValidationResponseFactory<T>", "EntityFramework.Exceptions.Common",
                     "EF.BackgroundServices.TickerQ"):
            self.assertIsNotNone(pattern.search(text), text)
        for text in ("services.AddRedisRateLimiting();", "EF.RateLimiting.Redis", "EF.Utility", "EF.UI.Refit",
                     "EF.Testing.Architecture", "EF.Testing.Environment", "AddEFGrpcClient",
                     "AddCorrelationIdPropagation()", "ReadIsolation.Default", "Result<Unit>",
                     "new ValidationError(errors)", "error.ToProblemResult()", "EF.Data.Scheduling",
                     "DatabaseConstraintException"):
            self.assertIsNone(pattern.search(text), text)

    def test_every_retired_id_on_a_line_is_reported(self):
        root = Path(tempfile.mkdtemp(prefix="tooling-retired-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        doc = root / "sample.md"
        doc.write_text("- Load: `NBomber` scenarios; architecture: `NetArchTest.Rules`.\n", encoding="utf-8")
        findings = validator.Findings()
        validator.check_no_retired_ef_surface(doc, findings)
        messages = [msg for _, msg in findings.errors]
        self.assertEqual(len(messages), 2, messages)
        self.assertTrue(any("'NBomber'" in msg for msg in messages), messages)
        self.assertTrue(any("'NetArchTest'" in msg for msg in messages), messages)

    def test_package_type_declarations_match_uses_do_not(self):
        pattern = validator.PACKAGE_TYPE_DECLARATION_PATTERN
        for text in ("public class LoadRunner", "internal sealed class InboxStore : IInboxStore",
                     "public interface IStartupTask", "public class TenantBoundaryValidator(",
                     "public sealed class ScaffoldAuthHandler", "public record DomainEventContainer"):
            self.assertIsNotNone(pattern.search(text), text)
        for text in ("await LoadRunner.RunAsync(", "public class {Entity}StructureValidator",
                     "class\\s+TenantBoundaryValidator", "public class SeedDataTask : IStartupTask",
                     "public sealed class ScaffoldPrincipal", "public class InboxStoreTests"):
            self.assertIsNone(pattern.search(text), text)


@unittest.skipUnless(shutil.which("git"), "git not installed")
class GoldenPathTargetTests(unittest.TestCase):
    def test_enclosing_repository_detects_nested_targets(self):
        self.assertIsNotNone(goldenpath.enclosing_repository(REPO_ROOT / ".tmp" / "not-yet-created" / "ws"))
        outside = Path(tempfile.mkdtemp(prefix="tooling-gp-target-"))
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        self.assertIsNone(goldenpath.enclosing_repository(outside / "ws"))


@unittest.skipUnless(shutil.which("git"), "git not installed")
class CleanTmpTests(unittest.TestCase):
    def _git(self, cwd: Path, *args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
            cwd=cwd, check=True, capture_output=True,
        )

    def test_removes_only_clean_merged_worktrees_and_prunes_old_runs(self):
        root = Path(tempfile.mkdtemp(prefix="tooling-clean-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self._git(root, "init", "-b", "main")
        (root / ".gitignore").write_text(".tmp/\n", encoding="utf-8")
        self._git(root, "add", ".")
        self._git(root, "commit", "-m", "base")
        worktrees = root / ".tmp" / "worktrees"
        for slug in ("merged", "dirty", "unmerged", "others-merged", "others-fresh"):
            self._git(root, "worktree", "add", str(worktrees / slug), "-b", f"feature/{slug}")
        for slug in ("merged", "unmerged", "others-merged"):
            (worktrees / slug / f"{slug}.txt").write_text(slug, encoding="utf-8")
            self._git(worktrees / slug, "add", ".")
            self._git(worktrees / slug, "commit", "-m", slug)
        self._git(root, "merge", "--ff-only", "feature/merged")
        self._git(root, "merge", "--no-edit", "feature/others-merged")
        (worktrees / "dirty" / "scratch.txt").write_text("x", encoding="utf-8")
        stale_session = root / ".tmp" / "sessions" / "old"
        stale_session.mkdir(parents=True)
        (stale_session / "log.txt").write_text("x", encoding="utf-8")
        stale_time = time.time() - 30 * 86400
        os.utime(stale_session / "log.txt", (stale_time, stale_time))
        os.utime(stale_session, (stale_time, stale_time))
        runs = root / ".tmp" / "golden-path-runs"
        for name in ("20260101-000000", "20260102-000000", "20260103-000000"):
            (runs / name).mkdir(parents=True)
        shared, old = root / "workboard-gp-shared", root / "workboard-gp-old"
        for workspace, run_names in ((shared, ("20260101-000000", "20260103-000000")), (old, ("20260102-000000",))):
            workspace.mkdir()
            for name in run_names:
                (runs / name / "report.md").write_text(f"- workspace: {workspace}\n", encoding="utf-8")

        owned = [str(worktrees / slug) for slug in ("merged", "dirty", "unmerged")]
        args = ["--root", str(root), "--base", "main", "--no-gh", "--keep-runs", "1"]
        for path in owned:
            args += ["--worktree", path]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(clean_tmp.main(args), 0)
        self.assertTrue((worktrees / "merged").exists(), "dry run must not remove anything")

        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(clean_tmp.main(args + ["--apply"]), 1, "a named worktree that has to stay is not a success")
        self.assertNotIn("others-", out.getvalue(), "another session's worktree is not looked up")
        self.assertEqual(len(list(runs.iterdir())), 3, "naming a worktree limits the run to it")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(clean_tmp.main(["--root", str(root), "--base", "main", "--no-gh", "--keep-runs", "1", "--apply"]), 0)
        self.assertFalse((worktrees / "merged").exists())
        self.assertTrue((worktrees / "dirty" / "scratch.txt").exists())
        self.assertTrue((worktrees / "unmerged" / "unmerged.txt").exists())
        self.assertTrue((worktrees / "others-merged").exists(), "a merged worktree nobody named belongs to another session")
        self.assertTrue((worktrees / "others-fresh").exists(), "a fresh worktree is an ancestor of base but is not ours")
        self.assertEqual([p.name for p in runs.iterdir()], ["20260103-000000"])
        self.assertTrue(shared.exists(), "workspace still referenced by a kept run must survive")
        self.assertFalse(old.exists())
        self.assertTrue(stale_session.exists(), "sessions stay while dirty/unmerged worktrees remain")

    def _repo_with_worktrees(self, *slugs: str) -> Path:
        root = Path(tempfile.mkdtemp(prefix="tooling-clean-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self._git(root, "init", "-b", "main")
        self._git(root, "commit", "--allow-empty", "-m", "base")
        for slug in slugs:
            self._git(root, "worktree", "add", str(root / ".tmp" / "worktrees" / slug), "-b", f"feature/{slug}")
        return root

    def test_unregistered_name_fails_but_the_others_are_removed(self):
        root = self._repo_with_worktrees("mine", "gone")
        shutil.rmtree(root / ".tmp" / "worktrees" / "gone")
        # Relative names are read from the main checkout, wherever the command runs.
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = clean_tmp.main(["--root", str(root), "--base", "main", "--no-gh", "--apply", "--worktree", ".tmp/worktrees/typo",
                                   "--worktree", ".tmp/worktrees/mine", "--worktree", ".tmp/worktrees/gone"])
        self.assertEqual(code, 1)
        self.assertIn("typo is not a registered worktree", out.getvalue())
        self.assertFalse((root / ".tmp" / "worktrees" / "mine").exists())
        self.assertEqual(len(clean_tmp.list_worktrees(clean_tmp.main_checkout(root))), 1)

    def test_squash_merge_counts_only_into_the_base_and_survives_a_transient_failure(self):
        root = self._repo_with_worktrees("mine")
        mine = root / ".tmp" / "worktrees" / "mine"
        self._git(mine, "commit", "--allow-empty", "-m", "work")
        head = clean_tmp.git(mine, "rev-parse", "HEAD").stdout.strip()
        answers = [subprocess.CompletedProcess([], 1, "", "HTTP 503"),
                   subprocess.CompletedProcess([], 0, json.dumps([{"headRefOid": head}]), "")]
        with mock.patch.object(clean_tmp, "run", side_effect=answers) as gh, mock.patch.object(clean_tmp.shutil, "which", return_value="gh"), \
                mock.patch.object(network_commands.run_with_retry, "__defaults__", (lambda _s: None,)), contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("merged PR head", clean_tmp.merged_reason(root, head, "feature/mine", "main", True))
        command = gh.call_args.args[0]
        self.assertEqual(command[command.index("--base") + 1], "main")
        self.assertNotIn("--repo", command)
        self.assertEqual(gh.call_args.kwargs["cwd"], str(root), "gh reads the repository from the folder it runs in")

    def test_squash_merge_is_looked_up_in_the_repository_of_the_base(self):
        root = self._repo_with_worktrees()
        self._git(root, "remote", "add", "upstream", "https://user:token@github.com/acme/upstream.git")
        self._git(root, "remote", "add", "origin", "https://github.com/me/fork.git")
        self._git(root, "commit", "--allow-empty", "-m", "work")
        self._git(root, "update-ref", "refs/remotes/upstream/main", "HEAD~1")
        with mock.patch.object(clean_tmp, "run", return_value=subprocess.CompletedProcess([], 0, "[]", "")) as gh, \
                mock.patch.object(clean_tmp.shutil, "which", return_value="gh"):
            self.assertIsNone(clean_tmp.merged_reason(root, clean_tmp.git(root, "rev-parse", "HEAD").stdout.strip(), "work", "upstream/main", True))
        command = gh.call_args.args[0]
        self.assertEqual(command[command.index("--repo") + 1], "https://github.com/acme/upstream.git")
        self.assertIsNone(clean_tmp.base_pull_target(root, "main"), "with two remotes a branch without an upstream names no repository")
        self._git(root, "config", "branch.main.remote", "upstream")
        self._git(root, "config", "branch.main.merge", "refs/heads/trunk")
        self.assertEqual(clean_tmp.base_pull_target(root, "main")[0], "main", "its own remote copy wins over the branch it tracks")
        self._git(root, "update-ref", "-d", "refs/remotes/upstream/main")
        self.assertEqual(clean_tmp.base_pull_target(root, "main"), ("trunk", "https://github.com/acme/upstream.git"))
        self._git(root, "update-ref", "refs/remotes/gone/main", "HEAD")
        self.assertIsNone(clean_tmp.base_pull_target(root, "gone/main"), "a removed remote names no repository")

    def test_missing_directory_keeps_its_registration_until_merged(self):
        root = self._repo_with_worktrees()
        lost = root / ".tmp" / "worktrees" / "lost"
        # Neither a merged registration beside it nor an unmerged one elsewhere shares its fate.
        merged, outside = root / ".tmp" / "worktrees" / "merged", root / "outside"
        for path in (lost, merged, outside):
            self._git(root, "worktree", "add", "--detach", str(path))
        self._git(outside, "commit", "--allow-empty", "-m", "only there")
        shutil.rmtree(merged)
        shutil.rmtree(outside)
        self._git(lost, "commit", "--allow-empty", "-m", "only here")
        head = clean_tmp.git(lost, "rev-parse", "HEAD").stdout.strip()
        shutil.rmtree(lost)
        args = ["--root", str(root), "--base", "main", "--no-gh", "--apply"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(clean_tmp.main(args + ["--worktree", str(lost)]), 1)
            self.assertEqual(clean_tmp.main(args), 0)
        registered = lambda: [Path(e["worktree"]).name for e in clean_tmp.list_worktrees(clean_tmp.main_checkout(root))[1:]]
        self.assertEqual(sorted(registered()), ["lost", "outside"])
        self._git(root, "merge", "--ff-only", head)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(clean_tmp.main(args), 0)
        self.assertEqual(registered(), ["outside"])

    def test_worktree_without_its_git_file_is_kept(self):
        root = self._repo_with_worktrees("mine")
        mine = root / ".tmp" / "worktrees" / "mine"
        (mine / ".git").unlink()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = clean_tmp.main(["--root", str(root), "--base", "main", "--no-gh", "--apply", "--worktree", str(mine)])
        self.assertEqual(code, 1)
        self.assertIn(".git file is missing", out.getvalue())
        self.assertTrue(mine.exists())

    def test_base_branch_name(self):
        root = self._repo_with_worktrees()
        self._git(root, "remote", "add", "origin", "git@work-alias:acme/app.git")
        self._git(root, "update-ref", "refs/remotes/origin/scaffold/app", "HEAD")
        self.assertEqual(clean_tmp.base_pull_target(root, "origin/scaffold/app"), ("scaffold/app", None))
        self.assertEqual(clean_tmp.base_pull_target(root, "main"), ("main", None))
        self._git(root, "config", "branch.main.remote", ".")
        self.assertEqual(clean_tmp.base_pull_target(root, "main"), ("main", None), "a local upstream is no remote")
        self.assertIsNone(clean_tmp.base_pull_target(root, "HEAD~0"))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            clean_tmp.main(["--root", str(root), "--base", "HEAD~0"])
        self.assertIn("names no branch of a known remote", out.getvalue())

    def test_rejects_negative_retention(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            clean_tmp.main(["--session-days", "-1"])


WORKBOARD_SPEC_HEADING = "### `.scaffold/domain-specification.yaml`"


class FindScaffoldBranchTests(unittest.TestCase):
    """Live-branch classification of the Git Checkpoint Protocol, start step 2."""

    REPO = "acme/app"

    @staticmethod
    def pr(state: str, created: str = "2026-01-01T00:00:00Z", fork: bool = False, oid: str = "abc",
           base: str = "main") -> dict:
        return {"state": state, "createdAt": created, "isCrossRepository": fork, "headRefOid": oid, "baseRefName": base}

    def runner(self, prs: dict, url: str = "https://github.com/acme/app.git", refs: list[str] | None = None,
               failures: dict | None = None, ahead: str = "0"):
        # prs maps a branch name to its PR list; failures maps a command prefix to a queue of
        # (returncode, stderr) results returned before that command succeeds.
        refs = refs if refs is not None else [f"refs/heads/{n}" for n in prs]
        failures = failures or {}
        calls: list[list[str]] = []

        def run(cmd: list[str]) -> subprocess.CompletedProcess:
            calls.append(cmd)
            for prefix, queue in failures.items():
                if " ".join(cmd).startswith(prefix) and queue:
                    code, err = queue.pop(0)
                    return subprocess.CompletedProcess(cmd, code, "", err)
            if cmd[:3] == ["git", "remote", "get-url"]:
                return subprocess.CompletedProcess(cmd, 0 if url else 2, url + "\n", "" if url else "error: No such remote 'origin'")
            if cmd[:2] == ["git", "fetch"]:
                self.assertEqual(cmd[4:], [find_branch.SCAFFOLD_REFSPEC, "+refs/heads/main:refs/remotes/origin/main"])
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:3] == ["gh", "repo", "view"]:
                self.assertEqual(cmd[3], self.REPO)
                return subprocess.CompletedProcess(cmd, 0, "main\n", "")
            if cmd[:2] == ["git", "for-each-ref"]:
                return subprocess.CompletedProcess(cmd, 0, "\n".join(refs), "")
            if cmd[:3] == ["gh", "pr", "list"]:
                self.assertEqual(cmd[cmd.index("--repo") + 1], self.REPO)
                return subprocess.CompletedProcess(cmd, 0, json.dumps(prs[cmd[cmd.index("--head") + 1]]), "")
            if cmd[:3] == ["git", "rev-list", "--count"]:
                return subprocess.CompletedProcess(cmd, 0, ahead + "\n", "")
            raise AssertionError(cmd)

        return run, calls

    def find(self, *args, **kwargs):
        run, calls = self.runner(*args, **kwargs)
        return find_branch.find(run, sleep=lambda _s: None), calls

    @staticmethod
    def count(calls, prefix):
        return sum(1 for c in calls if c[:len(prefix)] == prefix)

    def test_classification(self):
        self.assertEqual(self.find({"scaffold/app": []})[0]["branch"], "scaffold/app")
        self.assertEqual(self.find({"scaffold/app": [self.pr("OPEN")]})[0]["result"], "live")
        merged = self.find({"scaffold/app": [self.pr("MERGED", oid="f00")]})[0]
        self.assertEqual((merged["result"], merged["merged"]), ("none", [{"name": "scaffold/app", "headRefOid": "f00"}]))
        self.assertEqual(self.find({"scaffold/app": [self.pr("CLOSED")]})[0]["result"], "ask")
        both = self.find({"scaffold/a": [self.pr("OPEN")], "scaffold/b": []})[0]
        self.assertEqual(both["result"], "ask")
        self.assertIn("more than one", both["reason"])
        mixed = self.find({"scaffold/old": [self.pr("MERGED")], "scaffold/new": [self.pr("OPEN")]})[0]
        self.assertEqual((mixed["branch"], [m["name"] for m in mixed["merged"]]), ("scaffold/new", ["scaffold/old"]))
        self.assertEqual(self.find({})[0]["result"], "none")

    def test_newest_own_pr_decides(self):
        # A newer PR reopened from a merged branch makes it live; a fork PR with the same head name is ignored.
        reopened = [self.pr("MERGED", "2026-01-01T00:00:00Z"), self.pr("OPEN", "2026-02-01T00:00:00Z")]
        self.assertEqual(self.find({"scaffold/app": reopened})[0]["result"], "live")
        fork = [self.pr("OPEN", "2026-01-01T00:00:00Z"), self.pr("MERGED", "2026-03-01T00:00:00Z", fork=True)]
        self.assertEqual(self.find({"scaffold/app": fork})[0]["result"], "live")
        # An older PR reopened after a newer one closed: any open PR means live.
        reopened_older = [self.pr("OPEN", "2026-01-01T00:00:00Z"), self.pr("CLOSED", "2026-02-01T00:00:00Z")]
        self.assertEqual(self.find({"scaffold/app": reopened_older})[0]["result"], "live")

    def test_deciding_pr_into_another_base_asks(self):
        # e.g. the default branch was renamed after the scaffold PR merged into the old name.
        outcome = self.find({"scaffold/app": [self.pr("MERGED", base="master")]})[0]
        self.assertEqual(outcome["result"], "ask")
        self.assertIn("targets master", outcome["reason"])

    def test_merged_branch_with_later_commits_asks(self):
        outcome = self.find({"scaffold/app": [self.pr("MERGED")]}, ahead="2")[0]
        self.assertEqual(outcome["result"], "ask")
        self.assertIn("commits after its merged PR", outcome["reason"])

    def test_local_and_remote_copies_are_one_name(self):
        outcome, calls = self.find({"scaffold/app": [self.pr("MERGED")]},
                                   refs=["refs/heads/scaffold/app", "refs/remotes/origin/scaffold/app"])
        self.assertEqual(outcome["result"], "none")
        self.assertEqual(self.count(calls, ["gh", "pr", "list"]), 1)
        self.assertEqual(self.count(calls, ["git", "rev-list"]), 2)  # both copies checked against the merged head
        remote_only = self.find({"scaffold/app": [self.pr("OPEN")]}, refs=["refs/remotes/origin/scaffold/app"])[0]
        self.assertEqual(remote_only["branch"], "scaffold/app")

    def test_origin_must_be_github(self):
        self.assertIn("No such remote", self.find({"scaffold/app": []}, url="")[0]["reason"])
        for url in ("https://gitlab.com/acme/app.git", "https://notgithub.com/acme/app.git",
                    "https://github.com.evil.example/acme/app.git"):
            self.assertIn("not a GitHub", self.find({"scaffold/app": []}, url=url)[0]["reason"], url)
        # A rejected URL is never echoed, since its userinfo can hold a token.
        self.assertNotIn("s3cret", self.find({"scaffold/app": []}, url="https://u:s3cret@gitlab.com/a/b.git")[0]["reason"])
        for url in ("git@github.com:acme/app.git", "ssh://git@github.com/acme/app.git",
                    "https://u:s3cret@github.com/acme/app", "https://github.com/acme/app/", "https://GitHub.com/acme/app.git"):
            self.assertEqual(self.find({"scaffold/app": []}, url=url)[0]["result"], "live", url)

    def test_each_failed_step_asks(self):
        for prefix, what in (("gh repo view", "gh repo view failed"), ("git for-each-ref", "for-each-ref failed"),
                             ("git rev-list", "rev-list for refs/heads/scaffold/app")):
            outcome, _ = self.find({"scaffold/app": [self.pr("MERGED")]}, failures={prefix: [(128, "fatal: bad revision")]})
            self.assertEqual(outcome["result"], "ask", prefix)
            self.assertIn(what, outcome["reason"], prefix)
        for empty in ("", "null"):
            run, _ = self.runner({"scaffold/app": []})
            no_default = lambda cmd: (subprocess.CompletedProcess(cmd, 0, empty + "\n", "") if cmd[:3] == ["gh", "repo", "view"] else run(cmd))
            self.assertIn("no default branch", find_branch.find(no_default, sleep=lambda _s: None)["reason"], empty)
        leaky = (128, "fatal: unable to access 'https://u:s3cret@github.com/acme/app.git/': Could not resolve host")
        with mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            outcome, _ = self.find({"scaffold/app": []}, failures={"git fetch": [leaky] * network_commands.ATTEMPTS})
        self.assertIn("git fetch failed", outcome["reason"])
        self.assertNotIn("s3cret", outcome["reason"])
        self.assertIn("retry 1/", log.getvalue())
        self.assertNotIn("s3cret", log.getvalue())

    def test_failed_or_unreadable_queries_ask_without_retry(self):
        for failure in ((1, "HTTP 401: Bad credentials"), (127, "gh not found on PATH"), (1, "HTTP 429: Too Many Requests"),
                        (1, "API rate limit exceeded (HTTP 403)"), (1, "HTTP 502: Bad Gateway (secondary rate limit)"),
                        (1, "Could not resolve to a Repository with the name 'acme/api-502'"),
                        (1, "TLS handshake failed: x509: certificate signed by unknown authority"),
                        (1, "SSL certificate problem: unable to get local issuer certificate; connection closed")):
            outcome, calls = self.find({"scaffold/app": []}, failures={"gh pr list": [failure]})
            self.assertEqual(outcome["result"], "ask", failure)
            self.assertEqual(self.count(calls, ["gh", "pr", "list"]), 1, failure)
        run, _ = self.runner({"scaffold/app": []})
        garbled = lambda cmd: (subprocess.CompletedProcess(cmd, 0, "<html>", "") if cmd[:3] == ["gh", "pr", "list"] else run(cmd))
        self.assertIn("unreadable", find_branch.find(garbled, sleep=lambda _s: None)["reason"])

    def test_transient_failures_retry_then_succeed_or_ask(self):
        ok, calls = self.find({"scaffold/app": [self.pr("OPEN")]}, failures={"git fetch": [(124, "timed out after 120s")]})
        self.assertEqual(ok["result"], "live")
        self.assertEqual(self.count(calls, ["git", "fetch"]), 2)
        down, calls = self.find({"scaffold/app": [self.pr("OPEN")]}, failures={"gh pr list": [(1, "HTTP 503")] * 3})
        self.assertEqual(down["result"], "ask")
        self.assertEqual(self.count(calls, ["gh", "pr", "list"]), network_commands.ATTEMPTS)
        for err in ("HTTP 500: Internal Server Error", "non-200 OK status code: 502 Bad Gateway",
                    "dial tcp: lookup api.github.com: no such host", "error connecting to api.github.com",
                    "fatal: unable to access: Recv failure: Connection was reset",
                    "unable to access 'https://github.com/acme/certificate-service.git/': Could not resolve host: github.com",
                    "Failed to connect to github.com port 443", 'Post "https://api.github.com/graphql": EOF',
                    "Connection to github.com closed by remote host.",
                    "wsarecv: An existing connection was forcibly closed by the remote host.",
                    "connectex: No connection could be made because the target machine actively refused it.",
                    "connectex: the connected party did not properly respond after a period of time"):
            ok, calls = self.find({"scaffold/app": [self.pr("OPEN")]}, failures={"gh repo view": [(1, err)]})
            self.assertEqual((ok["result"], self.count(calls, ["gh", "repo", "view"])), ("live", 2), err)

    def test_run_turns_missing_tool_into_failure(self):
        proc = network_commands.run(["scaffold-ai-no-such-tool"])
        self.assertEqual(proc.returncode, 127)

    def test_kill_tree_tolerates_a_vanished_group(self):
        for exc in (ProcessLookupError, PermissionError):
            with mock.patch.object(network_commands.os, "name", "posix"), \
                    mock.patch.object(network_commands.signal, "SIGKILL", 9, create=True), \
                    mock.patch.object(network_commands.os, "killpg", side_effect=exc, create=True) as killpg:
                network_commands.kill_tree(1234)
            killpg.assert_called_once_with(1234, 9)

    def test_run_interrupt_ends_the_child_and_propagates(self):
        child = mock.Mock(pid=4321)
        child.communicate.side_effect = KeyboardInterrupt
        with mock.patch.object(network_commands.subprocess, "Popen", return_value=child), \
                mock.patch.object(network_commands, "kill_tree") as kill:
            with self.assertRaises(KeyboardInterrupt):
                network_commands.run(["git", "fetch"])
        kill.assert_called_once_with(4321)

    def test_run_timeout_ends_the_process_tree(self):
        # The grandchild holds the output pipes, as git-remote-https does under git fetch.
        script = ("import subprocess, sys, time; "
                  "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdout=1, stderr=2); "
                  "time.sleep(60)")
        started = time.monotonic()
        with mock.patch.object(network_commands, "TIMEOUT_SECONDS", 1):
            proc = network_commands.run([sys.executable, "-c", script])
        self.assertEqual(proc.returncode, 124)
        # Below the 10 s drain bound: only a killed grandchild releases the pipes this fast.
        self.assertLess(time.monotonic() - started, 8)

    def test_main_exit_codes(self):
        for outcome, code in (({"result": "live"}, 0), ({"result": "none"}, 0), ({"result": "ask"}, 2)):
            with mock.patch.object(find_branch, "find", return_value=outcome), \
                    mock.patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(find_branch.main(), code)


@unittest.skipUnless(importlib.util.find_spec("yaml"), "pyyaml not installed")
class OntologyGeneratorTests(unittest.TestCase):
    """Drive scripts/generate-ontology.py against the WorkBoard fixture plus synthetic mutations."""

    @classmethod
    def setUpClass(cls) -> None:
        import yaml
        doc = goldenpath.GOLDEN_PATH_DOC.read_text(encoding="utf-8")
        cls.fixture = yaml.safe_load(goldenpath.extract_fenced_block(doc, WORKBOARD_SPEC_HEADING, "yaml"))
        cls.ns = cls.fixture["ontology"]["namespace"]

    def _spec(self, mutate=None) -> dict:
        spec = json.loads(json.dumps(self.fixture))
        spec["entities"].append({
            "name": "Incident", "extends": "WorkItem", "description": "Work item raised from an outage",
            "properties": [{"name": "Severity", "kind": "enum", "values": ["Low", "High"]}],
        })
        spec["entities"][1]["properties"].append({"name": "ReporterEmail", "kind": "string", "sensitive": True})
        if mutate:
            mutate(spec)
        return spec

    def _root(self, spec: dict) -> Path:
        import yaml
        root = Path(tempfile.mkdtemp(prefix="tooling-onto-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / ".scaffold").mkdir()
        (root / ".scaffold" / "domain-specification.yaml").write_text(
            yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
        return root

    def _run(self, root: Path, *flags: str) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = ontology.main(["--root", str(root), *flags])
        return code, buf.getvalue()

    def _tree(self, root: Path) -> dict[str, bytes]:
        out = root / ontology.OUTPUT_ROOT
        return {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()}

    def _graph(self, root: Path) -> dict[str, dict]:
        data = json.loads((root / ontology.OUTPUT_ROOT / "ontology.jsonld").read_text(encoding="utf-8"))
        return {node["@id"]: node for node in data["@graph"]}

    def _fabric(self, root: Path, kind: str) -> dict[str, dict]:
        parts = {}
        for path in (root / ontology.OUTPUT_ROOT / "fabric-iq" / kind).glob("*/definition.json"):
            obj = json.loads(path.read_text(encoding="utf-8"))
            parts[obj["name"]] = obj
        return parts

    def test_layout_and_determinism(self):
        root = self._root(self._spec())
        code, out = self._run(root)
        self.assertEqual(code, 0, out)
        tree = self._tree(root)
        for rel in ("ontology.md", "ontology.jsonld", "manifest.json", "fabric-iq/.platform", "fabric-iq/definition.json"):
            self.assertIn(rel, tree)
        entity_types = self._fabric(root, "EntityTypes")
        relationship_types = self._fabric(root, "RelationshipTypes")
        self.assertEqual(set(entity_types), {"Project", "WorkItem", "Incident"})  # no EntityType for the value object
        self.assertEqual(set(relationship_types), {"Project_WorkItems"})  # navigation folded into the child edge
        for et in entity_types.values():
            self.assertRegex(et["name"], ontology.FABRIC_NAME_RE)
            for prop in et["properties"]:
                self.assertRegex(prop["name"], ontology.FABRIC_NAME_RE)
        for rt in relationship_types.values():
            self.assertRegex(rt["name"], ontology.FABRIC_NAME_RE)
        project_id = ontology.fabric_id(self.ns + "Project")
        self.assertEqual(entity_types["Project"]["id"], project_id)
        self.assertTrue((root / ontology.OUTPUT_ROOT / "fabric-iq" / "EntityTypes" / project_id / "definition.json").is_file())
        manifest = json.loads(tree["manifest.json"])
        self.assertEqual(manifest["formatVersion"], ontology.FORMAT_VERSION)
        self.assertNotIn("manifest.json", manifest["files"])
        for rel, digest in manifest["files"].items():
            self.assertEqual(digest, ontology._sha256(tree[rel]))
        for data in tree.values():
            self.assertNotIn(b"\r\n", data)
            self.assertFalse(data.startswith(b"\xef\xbb\xbf"))

        second = self._root(self._spec())
        self.assertEqual(self._run(second)[0], 0)
        self.assertEqual(self._tree(second), tree)

    def test_jsonld_and_fabric_semantics(self):
        root = self._root(self._spec())
        self.assertEqual(self._run(root)[0], 0)
        graph = self._graph(root)
        ns = self.ns
        self.assertEqual(len(graph), len(json.loads((root / ontology.OUTPUT_ROOT / "ontology.jsonld").read_text(encoding="utf-8"))["@graph"]))
        self.assertIn({"@id": ns + "WorkItem"}, graph[ns + "Incident"]["rdfs:subClassOf"])
        enterprise = "https://example.com/ontology/enterprise/WorkContainer"
        self.assertIn({"@id": enterprise}, graph[ns + "Project"]["rdfs:subClassOf"])
        self.assertEqual(graph[enterprise]["@type"], "owl:Class")
        self.assertEqual(graph[ns + "WorkItem/Project"]["owl:inverseOf"], {"@id": ns + "Project/WorkItems"})
        self.assertEqual(graph[ns + "Project/WorkItems"]["owl:inverseOf"], {"@id": ns + "WorkItem/Project"})
        self.assertEqual(graph[ns + "Project/WorkItems"]["rdfs:label"], "has")
        self.assertEqual(graph[ns + "Project"]["scaffold:aggregateRole"], "root")
        self.assertEqual(graph[ns + "WorkItem"]["scaffold:aggregateRole"], "owned-child")
        self.assertEqual(graph[ns + "Incident"]["scaffold:aggregateRole"], "inherited")
        self.assertEqual(graph[ns + "Project"]["skos:altLabel"], ["Initiative"])
        self.assertIs(graph[ns + "WorkItem/ReporterEmail"]["scaffold:pii"], True)
        self.assertNotIn("scaffold:pii", graph[ns + "WorkItem/Title"])
        self.assertEqual(graph[ns + "ProjectSchedule"]["scaffold:conceptKind"], "value-object")
        self.assertEqual(graph[ns + "Project/Schedule"]["rdfs:range"], {"@id": ns + "ProjectSchedule"})
        self.assertEqual(graph[ns + "Project/Status/values/Draft"]["skos:inScheme"], {"@id": ns + "Project/Status/values"})
        self.assertEqual(graph[ns.rstrip("/")]["scaffold:sourceHash"], ontology.spec_hash(self._spec()))

        work_item = self._fabric(root, "EntityTypes")["WorkItem"]
        by_name = {p["name"]: p for p in work_item["properties"]}
        self.assertEqual(by_name["ReporterEmail"]["semanticEnrichment"]["customAttributes"]["pii"], "true")
        self.assertEqual(work_item["entityIdParts"], [by_name["Id"]["id"]])
        self.assertIn("TenantId", by_name)
        self.assertEqual(work_item["displayNamePropertyId"], by_name["Title"]["id"])
        project = self._fabric(root, "EntityTypes")["Project"]
        project_props = {p["name"] for p in project["properties"]}
        self.assertTrue({"ScheduleStartDate", "ScheduleDueDate"} <= project_props)  # value object flattened
        incident = self._fabric(root, "EntityTypes")["Incident"]
        self.assertEqual(incident["baseEntityTypeId"], work_item["id"])
        self.assertEqual([p["name"] for p in incident["properties"]], ["Severity"])
        edge = self._fabric(root, "RelationshipTypes")["Project_WorkItems"]
        attrs = edge["semanticEnrichment"]["customAttributes"]
        self.assertEqual(attrs["targetRole"], "Project")
        self.assertEqual((attrs["sourceCardinality"], attrs["targetCardinality"]), ("1", "*"))
        self.assertEqual(edge["source"]["entityTypeId"], project["id"])
        self.assertEqual(edge["target"]["entityTypeId"], work_item["id"])

    def test_mermaid_diagram(self):
        root = self._root(self._spec())
        self.assertEqual(self._run(root)[0], 0)
        md = (root / ontology.OUTPUT_ROOT / "ontology.md").read_text(encoding="utf-8")
        for needle in ("```mermaid\nclassDiagram", "<<root>>", "<<owned-child>>", "<<value-object>>", "<<external>>",
                       "WorkItem <|-- Incident", 'Project "1" *-- "*" WorkItem : has', "Project --> ProjectSchedule : Schedule"):
            self.assertIn(needle, md)
        self.assertNotIn("classDef", md)
        self.assertNotIn("classDiagram-v2", md)
        self.assertIn("sourceHash: " + ontology.spec_hash(self._spec()), md.splitlines()[0])

    def test_check_lifecycle(self):
        root = self._root(self._spec())
        self.assertEqual(self._run(root)[0], 0)
        self.assertEqual(self._run(root, "--check")[0], 0)

        spec_path = root / ".scaffold" / "domain-specification.yaml"
        spec_path.write_text(spec_path.read_text(encoding="utf-8").replace("Work container owned by one tenant", "Edited"), encoding="utf-8")
        code, out = self._run(root, "--check")
        self.assertEqual(code, 1)
        self.assertIn("spec changed", out)
        self.assertEqual(self._run(root)[0], 0)
        self.assertEqual(self._run(root, "--check")[0], 0)

        md = root / ontology.OUTPUT_ROOT / "ontology.md"
        md.write_text(md.read_text(encoding="utf-8") + "\nhand edit\n", encoding="utf-8")
        code, out = self._run(root, "--check")
        self.assertEqual(code, 1)
        self.assertIn("ontology.md", out)
        self.assertEqual(self._run(root)[0], 0)

        for path in (root / ontology.OUTPUT_ROOT).rglob("*"):
            if path.is_file():
                path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(self._run(root, "--check")[0], 0)  # autocrlf clones must not false-flag

        removed = self._spec(lambda s: s["entities"].pop())  # drop Incident
        incident_dir = root / ontology.OUTPUT_ROOT / "fabric-iq" / "EntityTypes" / ontology.fabric_id(self.ns + "Incident")
        self.assertTrue(incident_dir.is_dir())
        import yaml
        spec_path.write_text(yaml.safe_dump(removed, sort_keys=False), encoding="utf-8")
        code, out = self._run(root)
        self.assertEqual(code, 0, out)
        self.assertIn("1 pruned", out)
        self.assertFalse(incident_dir.exists())
        self.assertEqual(self._run(root, "--check")[0], 0)

    def test_negative_paths(self):
        no_block = self._root(self._spec(lambda s: s.pop("ontology")))
        code, out = self._run(no_block)
        self.assertEqual(code, 0)
        self.assertIn("skipped", out)
        self.assertFalse((no_block / ontology.OUTPUT_ROOT).exists())

        (no_block / ontology.OUTPUT_ROOT).mkdir()
        code, out = self._run(no_block)
        self.assertEqual(code, 1)
        self.assertIn("remove .scaffold/ontology/ or restore ontology:", out)

        def set_block(value):
            return lambda s: s.__setitem__("ontology", value)

        self.assertEqual(self._run(self._root(self._spec(set_block({}))))[0], 2)

        def bad_extends(s):
            s["entities"][-1]["extends"] = "Nope"
        self.assertEqual(self._run(self._root(self._spec(bad_extends)))[0], 2)

        def cycle(s):
            s["entities"][1]["extends"] = "Incident"  # WorkItem -> Incident -> WorkItem
        self.assertEqual(self._run(self._root(self._spec(cycle)))[0], 2)

        def member_clash(s):
            s["entities"][1]["properties"].append({"name": "Project", "kind": "identifier"})
        code, out = self._run(self._root(self._spec(member_clash)))
        self.assertEqual(code, 2)
        self.assertIn("Project", out)

    def test_warnings_and_strict(self):
        def noisy(s):
            s["entities"][0]["properties"].append({"name": "Budget", "kind": "money"})
            s["entities"][0]["properties"].append({"name": "Due Date", "kind": "date"})
        root = self._root(self._spec(noisy))
        code, out = self._run(root)
        self.assertEqual(code, 0)
        self.assertIn("money -> Double", out)
        self.assertIn("'Project.Due Date' does not match", out)
        md = (root / ontology.OUTPUT_ROOT / "ontology.md").read_text(encoding="utf-8")
        self.assertIn("money -> Double", md)
        self.assertEqual(self._run(root, "--strict")[0], 1)
        self.assertEqual(self._run(root, "--check")[0], 0)

    def test_module_constants(self):
        self.assertEqual(ontology.META_NS, "urn:scaffold-ai:ontology-meta#")
        self.assertEqual(ontology.OUTPUT_ROOT.as_posix(), ".scaffold/ontology")
        self.assertEqual(set(ontology.FABRIC_VALUE_TYPE), set(ontology.XSD_RANGE))
        self.assertEqual(set(ontology.CARDINALITY), {"one-to-many", "one-to-one", "many-to-many", "self-referencing", "polymorphic-join"})
        fid = ontology.fabric_id("https://example.com/x")
        self.assertTrue(0 < int(fid) <= 0x7FFF_FFFF_FFFF_FFFF)

    @unittest.skipUnless(importlib.util.find_spec("jsonschema"), "jsonschema not installed")
    def test_fixture_validates_against_schema(self):
        import jsonschema
        schema = json.loads((REPO_ROOT / "schemas" / "domain-specification.schema.json").read_text(encoding="utf-8"))
        jsonschema.validate(self.fixture, schema)
        jsonschema.validate(self._spec(), schema)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(self._spec(lambda s: s.__setitem__("ontology", {})), schema)  # namespace required


class GoldenPathTests(unittest.TestCase):
    def test_extract_fenced_block_found_and_missing(self):
        doc = "## Head\n\n```yaml\nkey: value\n```\n"
        self.assertEqual(goldenpath.extract_fenced_block(doc, "## Head", "yaml"), "key: value")
        with self.assertRaises(SystemExit):
            goldenpath.extract_fenced_block(doc, "## Nope", "yaml")

    def test_transform_resource_yaml_feed_replaces_placeholder(self):
        block = f"packageStrategy: feed\ncustomNugetFeeds:\n  - {goldenpath.FEED_PLACEHOLDER}\n"
        out = goldenpath.transform_resource_yaml(block, "feed", "https://example.test/index.json", "EF")
        self.assertIn("https://example.test/index.json", out)
        self.assertNotIn("{owner}", out)

    def test_transform_resource_yaml_local_swaps_strategy_and_layers(self):
        block = (
            "packageStrategy: feed\n"
            "packagePrefix: EF\n"
            "customNugetFeeds:\n"
            "  - https://nuget.pkg.github.com/someone/index.json\n"
            "otherKey: kept\n"
        )
        out = goldenpath.transform_resource_yaml(block, "local", None, "Package")
        self.assertIn("packageStrategy: local", out)
        self.assertIn("packagePrefix: Package", out)
        self.assertNotIn("customNugetFeeds", out)
        self.assertNotIn("nuget.pkg.github.com", out)
        self.assertIn("localPackageLayers:", out)
        self.assertIn("  - Domain", out)
        self.assertIn("otherKey: kept", out)

    def test_real_fixture_extracts_transforms_and_passes_sanity(self):
        doc = goldenpath.GOLDEN_PATH_DOC.read_text(encoding="utf-8")
        block = goldenpath.extract_fenced_block(doc, "## Expected Phase 2 Output", "yaml")
        for strategy in ("feed", "local"):
            transformed = goldenpath.transform_resource_yaml(
                block, strategy, "https://example.test/index.json", "Package"
            )
            goldenpath.sanity_check_resource_yaml(transformed)  # fails via SystemExit on drift

    def test_sanity_check_rejects_missing_required_key(self):
        with self.assertRaises(SystemExit):
            goldenpath.sanity_check_resource_yaml("unknownKey: 1\n")

    def test_find_solution_prefers_root_slnx(self):
        tmp = Path(tempfile.mkdtemp(prefix="tooling-solution-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "src").mkdir()
        root_solution = tmp / goldenpath.GOLDEN_SOLUTION
        root_solution.write_text("<Solution />\n", encoding="utf-8")
        (tmp / "App.slnx").write_text("<Solution />\n", encoding="utf-8")
        (tmp / "src" / "Legacy.slnx").write_text("<Solution />\n", encoding="utf-8")
        self.assertEqual(goldenpath.find_solution(tmp), root_solution)

    def test_gate_phase4_rejects_legacy_layout(self):
        tmp = Path(tempfile.mkdtemp(prefix="tooling-layout-gate-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self._skip_git_state()
        solution_xml = (
            '<Solution>\n'
            '  <Project Path="src/Product/Product.csproj" />\n'
            '  <Project Path="tests/Test.Unit/Test.Unit.csproj" />\n'
            '</Solution>\n'
        )
        root_solution = tmp / goldenpath.GOLDEN_SOLUTION
        root_solution.write_text(solution_xml, encoding="utf-8")
        (tmp / "HANDOFF.md").write_text("contractsScaffolded: true\n", encoding="utf-8")
        for name in ("Directory.Build.props", "Directory.Packages.props", "global.json"):
            (tmp / name).write_text("test\n", encoding="utf-8")
        (tmp / "src" / "Test").mkdir(parents=True)
        (tmp / "src" / "Product").mkdir()
        production_project = tmp / "src" / "Product" / "Product.csproj"
        production_project.write_text("<Project />\n", encoding="utf-8")
        (tmp / "tests" / "Test.Unit").mkdir(parents=True)
        test_project = tmp / "tests" / "Test.Unit" / "Test.Unit.csproj"
        test_project.write_text("<Project />\n", encoding="utf-8")
        legacy_solution = tmp / "src" / "Legacy.slnx"
        legacy_solution.write_text("<Solution />\n", encoding="utf-8")
        root_legacy_solution = tmp / "Legacy.sln"
        root_legacy_solution.write_text("Microsoft Visual Studio Solution File\n", encoding="utf-8")
        legacy_config = tmp / "src" / "global.json"
        legacy_config.write_text("test\n", encoding="utf-8")

        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertTrue(any("LEGACY nested solution" in note for note in notes))
        self.assertTrue(any("LEGACY root .sln" in note for note in notes))
        self.assertTrue(any("LEGACY root configuration" in note for note in notes))
        self.assertTrue(any("LEGACY test tree" in note for note in notes))

        legacy_solution.unlink()
        root_legacy_solution.unlink()
        legacy_config.unlink()
        shutil.rmtree(tmp / "src" / "Test")
        self.assertFalse((tmp / "nuget.config").exists())
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertTrue(ok, notes)

        shutil.rmtree(tmp / "tests")
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertIn("MISSING test tree tests/", notes)

        (tmp / "tests").mkdir()
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertIn("MISSING test project under tests/", notes)

        (tmp / "tests" / "Test.Unit").mkdir()
        test_project.write_text("<Project />\n", encoding="utf-8")
        (tmp / "global.json").unlink()
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertIn("MISSING root global.json", notes)

        (tmp / "global.json").write_text("test\n", encoding="utf-8")
        root_solution.unlink()
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertIn(f"MISSING root {goldenpath.GOLDEN_SOLUTION}", notes)

        root_solution.write_text(solution_xml, encoding="utf-8")
        extra_solution = tmp / "Extra.slnx"
        extra_solution.write_text("<Solution />\n", encoding="utf-8")
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertIn("UNEXPECTED root .slnx: Extra.slnx", notes)
        extra_solution.unlink()

        nested_solution = tmp / "tests" / "Legacy.slnx"
        nested_solution.write_text("<Solution />\n", encoding="utf-8")
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertTrue(any("LEGACY nested solution" in note for note in notes))
        nested_solution.unlink()

        root_solution.write_text(
            solution_xml.replace("tests/Test.Unit/Test.Unit.csproj", "Test/Test.Unit/Test.Unit.csproj"),
            encoding="utf-8",
        )
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertTrue(any("NONCANONICAL project path" in note for note in notes))
        root_solution.write_text(solution_xml, encoding="utf-8")

        (tmp / "tools").mkdir()
        misplaced_project = tmp / "tools" / "Tool.csproj"
        misplaced_project.write_text("<Project />\n", encoding="utf-8")
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertTrue(any("MISPLACED project" in note for note in notes))
        shutil.rmtree(tmp / "tools")

        production_project.unlink()
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertIn("MISSING production project under src/", notes)
        production_project.write_text("<Project />\n", encoding="utf-8")

        (tmp / "Test").mkdir()
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertIn("LEGACY test tree Test/ exists; use tests/", notes)
        shutil.rmtree(tmp / "Test")

        shutil.rmtree(tmp / "src")
        with mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
            ok, notes = goldenpath.gate("4", tmp)
        self.assertFalse(ok)
        self.assertIn("MISSING production tree src/", notes)

    def _skip_git_state(self):
        # These tests cover the file and build gates; test_git_state_issues covers the git gate.
        patcher = mock.patch.object(goldenpath, "git_state_issues", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_git_state_issues(self):
        tmp = Path(tempfile.mkdtemp(prefix="tooling-git-gate-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        # git_state_issues inherits os.environ, so the isolation must cover it too, not only the setup calls.
        isolated = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        isolated.start()
        self.addCleanup(isolated.stop)

        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                           cwd=str(tmp), check=True, capture_output=True)

        def handoff(branch, quote='"'):
            (tmp / "HANDOFF.md").write_text(f"scaffoldBranch: {quote}{branch}{quote}  # comment\n", encoding="utf-8")

        def issues():
            return " ".join(goldenpath.git_state_issues(tmp))

        git("init", "-q", "-b", "main")
        handoff("")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        self.assertIn("left on main, not a scaffold/ branch", issues())

        git("switch", "-q", "-c", "scaffold/golden")
        self.assertIn("scaffoldBranch does not name scaffold/golden", issues())
        handoff("scaffold/golden")
        self.assertIn("uncommitted changes", issues())
        git("commit", "-q", "-am", "phase 3")
        self.assertEqual(goldenpath.git_state_issues(tmp), [])
        for quote in ("'", ""):
            handoff("scaffold/golden", quote)
            git("commit", "-q", "-am", f"quote {quote!r}")
            self.assertEqual(goldenpath.git_state_issues(tmp), [])

        git("switch", "-q", "-c", "feature/widget")
        (tmp / "w.txt").write_text("w\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "slice")
        git("switch", "-q", "scaffold/golden")
        self.assertIn("not merged into scaffold/golden: feature/widget", issues())
        git("merge", "-q", "--ff-only", "feature/widget")
        self.assertEqual(goldenpath.git_state_issues(tmp), [])

        outside = Path(tempfile.mkdtemp(prefix="tooling-git-none-"))
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(outside.parent)}):
            self.assertIn("failed", " ".join(goldenpath.git_state_issues(outside)))

    def test_gate_fails_on_git_state(self):
        # A green build and green tests still fail the gate while git_state_issues reports anything.
        tmp = Path(tempfile.mkdtemp(prefix="tooling-git-wiring-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        issue = "git: branch(es) not merged into scaffold/golden: feature/x"
        # Phase 3 returns before the build gates, so it is checked with its own artifacts in place.
        (tmp / ".scaffold").mkdir()
        (tmp / ".scaffold" / "implementation-plan.md").write_text("plan\n", encoding="utf-8")
        (tmp / "HANDOFF.md").write_text('currentPhase: "4"\n', encoding="utf-8")
        for phase in ("3", "5a"):
            with mock.patch.object(goldenpath, "git_state_issues", return_value=[issue]), \
                    mock.patch.object(goldenpath, "run_gate_cmd", return_value=(True, "")):
                ok, notes = goldenpath.gate(phase, tmp)
            self.assertFalse(ok, phase)
            self.assertIn(issue, notes)
        with mock.patch.object(goldenpath, "git_state_issues", return_value=[]):
            self.assertTrue(goldenpath.gate("3", tmp)[0])

    def test_gate_phase3(self):
        tmp = Path(tempfile.mkdtemp(prefix="tooling-gate-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self._skip_git_state()
        (tmp / ".scaffold").mkdir(parents=True)
        (tmp / "HANDOFF.md").write_text('currentPhase: "4"\n', encoding="utf-8")

        ok, _notes = goldenpath.gate("3", tmp)
        self.assertFalse(ok)  # implementation-plan.md missing

        (tmp / ".scaffold" / "implementation-plan.md").write_text("# Plan\n", encoding="utf-8")
        ok, _notes = goldenpath.gate("3", tmp)
        self.assertTrue(ok)

        (tmp / "HANDOFF.md").write_text('currentPhase: "3"\n', encoding="utf-8")
        ok, _notes = goldenpath.gate("3", tmp)
        self.assertFalse(ok)  # HANDOFF did not advance


if __name__ == "__main__":
    os.chdir(REPO_ROOT)
    unittest.main(verbosity=2)
