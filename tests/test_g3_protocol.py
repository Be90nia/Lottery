from __future__ import annotations

import copy
import hashlib
import tempfile
import unittest
from pathlib import Path

from lottery.g3_protocol import (
    G3ProtocolError,
    project_lot055_preregistration,
    project_registered_lot055_preregistration,
    verify_lot055_preregistration_projection,
)
from lottery.experiment_registry import EXPERIMENT_SCHEMA_V2, ExperimentRegistry
from scripts.build_g3_preregistration import (
    G3PreregistrationBuildError,
    build_g3_preregistration,
)
from lottery.subset_model.artifact import canonicalize


def sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def protocol_spec() -> dict:
    snapshot = sha("frozen-snapshot")
    targets = sha("frozen-target-manifest")
    family = ["candidate_vs_uniform:front", "candidate_vs_uniform:back"]
    spec = {
        "schema": EXPERIMENT_SCHEMA_V2,
        "experiment_name": "prospective-lot055-v1",
        "experiment_class": "confirmatory",
        "parent_experiment_id": None,
        "hypothesis": "Candidate exact-set NLL is lower than uniform.",
        "model_family": "complete_subset_exponential",
        "population_key": "pooled_equipment_blind",
        "zone": "joint",
        "training_snapshot_sha256": snapshot,
        "training_cutoff_draw_id": "26130",
        "target_draw_ids": ["26131", "26132"],
        "target_manifest_sha256": targets,
        "source_evidence_sha256": sha("source"),
        "feature_schema_sha256": sha("features"),
        "trial_plan": [{
            "solver": "fixed-v1",
            "regularization_lambda": 1.0,
            "zones": ["front", "back"],
            "model_order": ["uniform", "expanding", "ewma", "exponential_family"],
            "target_manifest_sha256": targets,
            "approval_disposition": "protected_approval",
            "approval_disposition_reason": "Protected approval receipt verified before execution.",
            "legacy_parent_issue_url": None,
            "legacy_child_registration_comment_url": None,
            "legacy_child_registration_comment_sha256": None,
            "parent_lineage_disposition": "new_confirmatory_root",
        }],
        "primary_metric": "exact_set_nll",
        "multiplicity_family": family,
        "bootstrap_replicates": 1000,
        "block_length": 50,
        "seed_commitment_sha256": sha("seed-commitment"),
        "holdout_accessed": False,
        "outcomes_observed": False,
        "population_claim": "pooled",
        "population_evidence_sha256": None,
        "lot055_protocol": {
            "schema": "lottery.g3-protocol-contract/v1",
            "protocol_id": "LOT-055-v1",
            "snapshot_sha256": snapshot,
            "target_manifest_sha256": targets,
            "model_ids": {
                "candidate": "exponential_family",
                "uniform": "uniform",
                "expanding": "expanding",
                "ewma": "ewma",
            },
            "bootstrap_replicates": 1000,
            "block_length": 50,
            "bootstrap_seed": 20261118,
            "bootstrap_seeds_by_zone": {
                "front": 20261118,
                "back": 20261119,
            },
            "bootstrap_seeds_by_zone_and_comparison": {
                "front": {"uniform": 20261118, "expanding": 20261119, "ewma": 20261120},
                "back": {"uniform": 20261119, "expanding": 20261120, "ewma": 20261121},
            },
            "multiplicity_family": family,
            "alpha": 0.05,
            "calibration_method": "marginal-inclusion-ece-10-bin-v1",
            "calibration_tolerance": 0.05,
            "holdout_accessed": False,
            "outcomes_observed_at_registration": False,
        },
    }
    seed_contract = {
        "bootstrap_seed": spec["lot055_protocol"]["bootstrap_seed"],
        "bootstrap_seeds_by_zone": spec["lot055_protocol"]["bootstrap_seeds_by_zone"],
        "bootstrap_seeds_by_zone_and_comparison": spec["lot055_protocol"]["bootstrap_seeds_by_zone_and_comparison"],
    }
    spec["seed_commitment_sha256"] = hashlib.sha256(canonicalize(seed_contract)).hexdigest()
    return spec



class G3ProtocolProjectionTests(unittest.TestCase):
    def test_projection_is_exact_deterministic_and_content_addressed(self):
        spec = protocol_spec()
        projection = project_lot055_preregistration(spec)
        expected_id = hashlib.sha256(canonicalize(spec)).hexdigest()
        self.assertEqual(projection["experiment_id"], expected_id)
        self.assertEqual(projection["schema"], "lottery.g3-preregistration/v1")
        self.assertEqual(projection["snapshot_sha256"], spec["training_snapshot_sha256"])
        self.assertEqual(projection["target_manifest_sha256"], spec["target_manifest_sha256"])
        self.assertEqual(projection["model_ids"], spec["lot055_protocol"]["model_ids"])
        self.assertEqual(project_lot055_preregistration(spec), projection)
        verify_lot055_preregistration_projection(spec, projection)

    def test_every_projected_field_is_checked_against_immutable_spec(self):
        mutations = (
            ("schema", lambda p: p.update(schema="lottery.g3-preregistration/v2")),
            ("protocol_id", lambda p: p.update(protocol_id="LOT-055-v2")),
            ("experiment_id", lambda p: p.update(experiment_id=sha("other-id"))),
            ("experiment_class", lambda p: p.update(experiment_class="exploratory")),
            ("outcomes", lambda p: p.update(outcomes_observed_at_registration=True)),
            ("snapshot", lambda p: p.update(snapshot_sha256=sha("other-snapshot"))),
            ("target", lambda p: p.update(target_manifest_sha256=sha("other-targets"))),
            ("model_ids", lambda p: p["model_ids"].update(candidate="other-model")),
            ("bootstrap_replicates", lambda p: p.update(bootstrap_replicates=999)),
            ("block_length", lambda p: p.update(block_length=49)),
            ("bootstrap_seed", lambda p: p.update(bootstrap_seed=1)),
            ("zone_seeds", lambda p: p["bootstrap_seeds_by_zone"].update(front=1)),
            ("comparison_seeds", lambda p: p["bootstrap_seeds_by_zone_and_comparison"]["front"].update(ewma=1)),
            ("multiplicity", lambda p: p["multiplicity_family"].append("unregistered")),
            ("alpha", lambda p: p.update(alpha=0.10)),
            ("calibration_method", lambda p: p.update(calibration_method="posthoc")),
            ("calibration_tolerance", lambda p: p.update(calibration_tolerance=0.10)),
            ("holdout", lambda p: p.update(holdout_accessed=True)),
            ("unknown", lambda p: p.update(unreviewed=True)),
        )
        spec = protocol_spec()
        original = project_lot055_preregistration(spec)
        for label, mutate in mutations:
            with self.subTest(field=label):
                changed = copy.deepcopy(original)
                mutate(changed)
                with self.assertRaises(G3ProtocolError):
                    verify_lot055_preregistration_projection(spec, changed)

    def test_projection_cannot_repair_a_changed_or_retrospective_spec(self):
        spec = protocol_spec()
        projection = project_lot055_preregistration(spec)
        changed = copy.deepcopy(spec)
        changed["training_snapshot_sha256"] = sha("new-snapshot")
        changed["lot055_protocol"]["snapshot_sha256"] = changed["training_snapshot_sha256"]
        with self.assertRaisesRegex(G3ProtocolError, "differs from immutable LOT-064 spec"):
            verify_lot055_preregistration_projection(changed, projection)

        retrospective = copy.deepcopy(spec)
        retrospective["outcomes_observed"] = True
        retrospective["lot055_protocol"]["outcomes_observed_at_registration"] = True
        with self.assertRaises(G3ProtocolError):
            project_lot055_preregistration(retrospective)


    def test_projection_requires_replayed_registry_and_protected_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = ExperimentRegistry(Path(directory) / "experiment-registry")
            spec = protocol_spec()
            experiment_id = hashlib.sha256(canonicalize(spec)).hexdigest()
            approval = {
                "experiment_id": experiment_id,
                "spec_sha256": experiment_id,
                "approver_id": "protected-test-reviewer",
                "issued_at_utc": "2026-12-11T00:00:00+00:00",
                "signature": "test-only-signature",
            }
            registry.register_experiment(
                spec,
                actor="test-suite",
                approval=approval,
                approval_verifier=lambda value, expected: (
                    value.get("experiment_id") == expected["experiment_id"]
                    and value.get("spec_sha256") == expected["spec_sha256"]
                    and expected.get("policy") == "LOT-064-confirmatory-v1"
                ),
            )
            projected = project_registered_lot055_preregistration(
                str(registry.root), experiment_id,
            )
            self.assertEqual(projected, project_lot055_preregistration(spec))

            approval_path = registry._approval_path(
                registry.snapshot()["experiments"][experiment_id]["registration"]["approval_sha256"]
            )
            approval_path.write_bytes(b"tampered")
            with self.assertRaisesRegex(G3ProtocolError, "registry replay failed"):
                project_registered_lot055_preregistration(str(registry.root), experiment_id)


    def test_preregistration_builder_is_immutable_and_replay_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = ExperimentRegistry(Path(directory) / "experiment-registry")
            spec = protocol_spec()
            experiment_id = hashlib.sha256(canonicalize(spec)).hexdigest()
            approval = {
                "experiment_id": experiment_id,
                "spec_sha256": experiment_id,
                "approver_id": "protected-test-reviewer",
                "issued_at_utc": "2026-12-11T00:00:00+00:00",
                "signature": "test-only-signature",
            }
            registry.register_experiment(
                spec,
                actor="test-suite",
                approval=approval,
                approval_verifier=lambda value, expected: (
                    value.get("experiment_id") == expected["experiment_id"]
                    and value.get("spec_sha256") == expected["spec_sha256"]
                    and expected.get("policy") == "LOT-064-confirmatory-v1"
                ),
            )
            output = Path(directory) / "evidence" / "preregistration.json"
            first = build_g3_preregistration(
                registry_root=registry.root,
                experiment_id=experiment_id,
                output_path=output,
            )
            self.assertEqual(first, project_lot055_preregistration(spec))
            expected_bytes = canonicalize(first) + b"\n"
            self.assertEqual(output.read_bytes(), expected_bytes)
            second = build_g3_preregistration(
                registry_root=registry.root,
                experiment_id=experiment_id,
                output_path=output,
            )
            self.assertEqual(second, first)
            output.write_bytes(b"tampered")
            with self.assertRaises(G3PreregistrationBuildError):
                build_g3_preregistration(
                    registry_root=registry.root,
                    experiment_id=experiment_id,
                    output_path=output,
                )

    def test_projection_rejects_unregistered_experiment_id(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = ExperimentRegistry(Path(directory) / "experiment-registry")
            with self.assertRaisesRegex(G3ProtocolError, "not registered"):
                project_registered_lot055_preregistration(
                    str(registry.root), sha("not-registered"),
                )

    def test_legacy_v1_registration_is_not_silently_projected(self):
        spec = protocol_spec()
        spec["schema"] = "lottery.experiment-preregistration/v1"
        spec.pop("lot055_protocol")
        with self.assertRaises(G3ProtocolError):
            project_lot055_preregistration(spec)


if __name__ == "__main__":
    unittest.main()
