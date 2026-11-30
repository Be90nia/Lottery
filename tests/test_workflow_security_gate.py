import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.check_workflow_security import validate_subset_research_gate


class WorkflowSecurityGateOrderingTests(unittest.TestCase):
    def test_provenance_gate_precedes_all_registry_mutation_and_evaluation(self):
        lines = [
            "- name: Verify append-only CP child registration source comment before any evaluation",
            "  --registration docs/LOT055_CP_CALIBRATION_REGISTRATION_2026-11-27_G3-02.json",
            "  --legacy-registration docs/G3_DIAGNOSTIC_REGISTRATION_2026-11-22.json",
            '  --repository "$GITHUB_REPOSITORY"',
            '  --solver-parameter-comment-sha256 "d9a451cc1bb9b5a62ace3aa47ae34ca016e2f1d66c5bc65ea4003222c9c296e5"',
            "- name: Restore append-only registry and LOT-065 object history",
            "- name: Append verified historical G3 execution to the persistent registry",
            "- name: Run full frozen 2,649-target exact-subset evaluation",
            "workflow_dispatch:",
            "full-rolling-origin:",
            "  if: >-",
            "    github.ref != 'refs/heads/feat/lot-055-preregistered-holm-inference'",
            "    github.ref != 'refs/heads/feat/lot-063-prospective-score-ledger'",
            "    github.ref != 'refs/heads/feat/lot-064-g3-runtime-binding-isolated'",
            "    github.ref != 'refs/heads/feat/lottery-g3-g3-acceptance-20261127'",
            "    github.ref != 'refs/heads/feat/lot055-cp-calibration-lineage'",
            "  permissions:",
            "    contents: read",
            "    actions: read",
            "    issues: read",
            "reconcile:",
            "  if: >-",
            "    always()",
            "    github.ref != 'refs/heads/feat/lot-055-preregistered-holm-inference'",
            "    github.ref != 'refs/heads/feat/lot-063-prospective-score-ledger'",
            "    github.ref != 'refs/heads/feat/lot-064-g3-runtime-binding-isolated'",
            "    github.ref != 'refs/heads/feat/lottery-g3-g3-acceptance-20261127'",
            "    github.ref != 'refs/heads/feat/lot055-cp-calibration-lineage'",
        ]
        self.assertEqual(validate_subset_research_gate(lines), [])

    def test_rejects_gate_moved_after_restore(self):
        lines = [
            "- name: Restore append-only registry and LOT-065 object history",
            "- name: Verify append-only CP child registration source comment before any evaluation",
            "  --registration docs/LOT055_CP_CALIBRATION_REGISTRATION_2026-11-27_G3-02.json",
            "  --legacy-registration docs/G3_DIAGNOSTIC_REGISTRATION_2026-11-22.json",
            '  --repository "$GITHUB_REPOSITORY"',
            '  --solver-parameter-comment-sha256 "d9a451cc1bb9b5a62ace3aa47ae34ca016e2f1d66c5bc65ea4003222c9c296e5"',
            "- name: Append verified historical G3 execution to the persistent registry",
            "- name: Run full frozen 2,649-target exact-subset evaluation",
            "workflow_dispatch:",
        ]
        self.assertTrue(any("must precede" in item for item in validate_subset_research_gate(lines)))


    def test_requires_scoped_issue_read_permission_for_comment_lookup(self):
        lines = [
            "- name: Verify append-only CP child registration source comment before any evaluation",
            "  --registration docs/LOT055_CP_CALIBRATION_REGISTRATION_2026-11-27_G3-02.json",
            "  --legacy-registration docs/G3_DIAGNOSTIC_REGISTRATION_2026-11-22.json",
            '  --repository "$GITHUB_REPOSITORY"',
            '  --solver-parameter-comment-sha256 "d9a451cc1bb9b5a62ace3aa47ae34ca016e2f1d66c5bc65ea4003222c9c296e5"',
            "- name: Restore append-only registry and LOT-065 object history",
            "- name: Append verified historical G3 execution to the persistent registry",
            "- name: Run full frozen 2,649-target exact-subset evaluation",
            "workflow_dispatch:",
            "full-rolling-origin:",
            "  permissions:",
            "    contents: read",
            "    actions: read",
            "reconcile:",
        ]
        self.assertTrue(any("requires issues: read" in item for item in validate_subset_research_gate(lines)))

    def test_rejects_cp_branch_in_automatic_push_allowlist(self):
        lines = [
            "on:",
            "  push:",
            "    branches:",
            "      - feat/lot055-cp-calibration-lineage",
            "- name: Verify append-only CP child registration source comment before any evaluation",
            "  --registration docs/LOT055_CP_CALIBRATION_REGISTRATION_2026-11-27_G3-02.json",
            "  --legacy-registration docs/G3_DIAGNOSTIC_REGISTRATION_2026-11-22.json",
            '  --repository "$GITHUB_REPOSITORY"',
            '  --solver-parameter-comment-sha256 "d9a451cc1bb9b5a62ace3aa47ae34ca016e2f1d66c5bc65ea4003222c9c296e5"',
            "- name: Restore append-only registry and LOT-065 object history",
            "- name: Append verified historical G3 execution to the persistent registry",
            "- name: Run full frozen 2,649-target exact-subset evaluation",
            "workflow_dispatch:",
        ]
        self.assertTrue(any("excluded from automatic" in item for item in validate_subset_research_gate(lines)))


    def test_consumed_g3_branch_is_not_automatically_runnable(self):
        lines = [
            "on:",
            "  push:",
            "    branches:",
            "      - feat/lottery-g3-g3-acceptance-20261127",
            "  workflow_dispatch:",
            "- name: Verify append-only CP child registration source comment before any evaluation",
            "  --registration docs/LOT055_CP_CALIBRATION_REGISTRATION_2026-11-27_G3-02.json",
            "  --legacy-registration docs/G3_DIAGNOSTIC_REGISTRATION_2026-11-22.json",
            '  --repository "$GITHUB_REPOSITORY"',
            '  --solver-parameter-comment-sha256 "d9a451cc1bb9b5a62ace3aa47ae34ca016e2f1d66c5bc65ea4003222c9c296e5"',
            "- name: Restore append-only registry and LOT-065 object history",
            "- name: Append verified historical G3 execution to the persistent registry",
            "- name: Run full frozen 2,649-target exact-subset evaluation",
            "full-rolling-origin:",
            "  if: github.ref != 'refs/heads/feat/lottery-g3-g3-acceptance-20261127'",
            "  permissions:",
            "    contents: read",
            "    actions: read",
            "    issues: read",
            "reconcile:",
            "  if: always() && github.ref != 'refs/heads/feat/lottery-g3-g3-acceptance-20261127'",
        ]
        self.assertTrue(any("consumed research branch must be excluded" in item
                            for item in validate_subset_research_gate(lines)))

    def test_requires_manual_dispatch_guard_for_consumed_g3_branch(self):
        lines = [
            "on:",
            "  push:",
            "    branches:",
            "      - feat/lot-064-g3-runtime-binding-isolated",
            "  workflow_dispatch:",
            "- name: Verify append-only CP child registration source comment before any evaluation",
            "  --registration docs/LOT055_CP_CALIBRATION_REGISTRATION_2026-11-27_G3-02.json",
            "  --legacy-registration docs/G3_DIAGNOSTIC_REGISTRATION_2026-11-22.json",
            '  --repository "$GITHUB_REPOSITORY"',
            '  --solver-parameter-comment-sha256 "d9a451cc1bb9b5a62ace3aa47ae34ca016e2f1d66c5bc65ea4003222c9c296e5"',
            "- name: Restore append-only registry and LOT-065 object history",
            "- name: Append verified historical G3 execution to the persistent registry",
            "- name: Run full frozen 2,649-target exact-subset evaluation",
            "full-rolling-origin:",
            "  permissions:",
            "    contents: read",
            "    actions: read",
            "    issues: read",
            "reconcile:",
        ]
        errors = validate_subset_research_gate(lines)
        self.assertTrue(any("blocked from manual dispatch in full-rolling-origin" in item for item in errors))
        self.assertTrue(any("blocked from manual dispatch in reconcile" in item for item in errors))


if __name__ == "__main__":
    unittest.main()
