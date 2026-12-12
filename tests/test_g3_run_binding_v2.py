from __future__ import annotations

import copy
import hashlib
import json
from datetime import date, timedelta
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lottery.execution_context import execution_context_from_env
from lottery.experiment_registry import EXPERIMENT_SCHEMA_V2, ExperimentApprovalError, ExperimentRegistry, ExperimentRegistryError, _execution_binding_expectations
from scripts import run_subset_rolling_origin as runner
from lottery.subset_model.artifact import canonicalize, create_artifact
from lottery.subset_model.rolling_origin_ledger import (
    MODEL_ORDER,
    _normalize_experiment_binding,
)


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def actions_context():
    repository = "Be90nia/Lottery"
    workflow_path = ".github/workflows/subset-research.yml"
    commit = "a" * 40
    ref = "refs/heads/feat/lot-064-g3-runtime-binding-isolated"
    env = {
        "GITHUB_REPOSITORY": repository,
        "GITHUB_REPOSITORY_ID": "1461523125",
        "LOTTERY_WORKFLOW_ID": "423307604",
        "GITHUB_WORKFLOW_REF": f"{repository}/{workflow_path}@{ref}",
        "GITHUB_RUN_ID": "48770000000",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_JOB": "run-evaluation",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": ref,
        "GITHUB_SHA": commit,
        "GITHUB_ACTOR": "research-operator",
    }
    return execution_context_from_env(
        env,
        checked_out_sha=commit,
        expected_repository=repository,
        expected_repository_id="1461523125",
        expected_workflow_id=423307604,
        expected_workflow_path=workflow_path,
    )


def confirmatory_binding():
    config = {
        "zones": ["front", "back"],
        "model_order": list(MODEL_ORDER),
        "target_manifest_sha256": digest("targets"),
        "approval_disposition": "protected_approval",
        "approval_disposition_reason": "Protected pre-execution approval receipt verified.",
        "legacy_parent_issue_url": None,
        "legacy_child_registration_comment_url": None,
        "legacy_child_registration_comment_sha256": None,
        "parent_lineage_disposition": "new_confirmatory_root",
    }
    experiment_id = digest("confirmatory-experiment")
    return {
        "schema": "lottery.experiment-run-binding/v2",
        "experiment_id": experiment_id,
        "spec_sha256": experiment_id,
        "experiment_class": "confirmatory",
        "approval_sha256": digest("approval-receipt"),
        "approval_required": True,
        "approval_disposition": "protected_approval",
        "approval_disposition_reason": config["approval_disposition_reason"],
        "legacy_parent_issue_url": None,
        "legacy_child_registration_comment_url": None,
        "legacy_child_registration_comment_sha256": None,
        "parent_lineage_disposition": "new_confirmatory_root",
        "lot055_protocol_sha256": digest("lot055-protocol"),
        "trial_id": hashlib.sha256(canonicalize(config)).hexdigest(),
        "trial_config": config,
        "attempt_id": "confirmatory-attempt-001",
        "execution_context": actions_context(),
    }



def snapshot_rows():
    start = date(2025, 1, 1)
    first_draw_id = 25831
    return [
        {
            "draw_id": f"{first_draw_id + index:05d}",
            "draw_date": (start + timedelta(days=index)).isoformat(),
        }
        for index in range(302)
    ]


def confirmatory_spec():
    snapshot = digest("prospective-snapshot")
    rows = snapshot_rows()
    target_rows = rows[300:]
    target_manifest = hashlib.sha256(canonicalize({
        "targets": [
            {"target_draw_id": row["draw_id"], "target_draw_date": row["draw_date"]}
            for row in target_rows
        ]
    })).hexdigest()
    family = ["candidate_vs_uniform:front", "candidate_vs_uniform:back"]
    trial_config = {
        "regularization_lambda": 1.0,
        "optimizer": "lbfgs",
        "zones": ["front", "back"],
        "model_order": list(MODEL_ORDER),
        "target_manifest_sha256": target_manifest,
        "approval_disposition": "protected_approval",
        "approval_disposition_reason": "Protected approval receipt verified before execution.",
        "legacy_parent_issue_url": None,
        "legacy_child_registration_comment_url": None,
        "legacy_child_registration_comment_sha256": None,
        "parent_lineage_disposition": "new_confirmatory_root",
    }
    spec = {
        "schema": EXPERIMENT_SCHEMA_V2,
        "experiment_name": "prospective-lot055-confirmatory",
        "experiment_class": "confirmatory",
        "parent_experiment_id": None,
        "hypothesis": "Candidate exact-set NLL is lower than uniform.",
        "model_family": "complete_subset_exponential",
        "population_key": "pooled_equipment_blind",
        "zone": "joint",
        "training_snapshot_sha256": snapshot,
        "training_cutoff_draw_id": "26130",
        "target_draw_ids": ["26131", "26132"],
        "target_manifest_sha256": target_manifest,
        "source_evidence_sha256": digest("prospective-source"),
        "feature_schema_sha256": digest("prospective-features"),
        "trial_plan": [trial_config],
        "primary_metric": "exact_set_nll",
        "multiplicity_family": family,
        "bootstrap_replicates": 1000,
        "block_length": 50,
        "seed_commitment_sha256": digest("prospective-seed-commitment"),
        "holdout_accessed": False,
        "outcomes_observed": False,
        "population_claim": "pooled",
        "population_evidence_sha256": None,
        "lot055_protocol": {
            "schema": "lottery.g3-protocol-contract/v1",
            "protocol_id": "LOT-055-v1",
            "snapshot_sha256": snapshot,
            "target_manifest_sha256": target_manifest,
            "model_ids": {
                "candidate": "exponential_family",
                "uniform": "uniform",
                "expanding": "expanding",
                "ewma": "ewma",
            },
            "bootstrap_replicates": 1000,
            "block_length": 50,
            "bootstrap_seed": 20261118,
            "bootstrap_seeds_by_zone": {"front": 20261118, "back": 20261119},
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


def register_confirmatory_spec(registry):
    spec = confirmatory_spec()
    experiment_id = hashlib.sha256(canonicalize(spec)).hexdigest()
    approval = {
        "experiment_id": experiment_id,
        "spec_sha256": experiment_id,
        "approver_id": "protected-test-reviewer",
        "issued_at_utc": "2026-12-11T00:00:00+00:00",
        "signature": "test-only-signature",
    }
    registration = registry.register_experiment(
        spec,
        actor="test-suite",
        approval=approval,
        approval_verifier=lambda value, expected: (
            value.get("experiment_id") == expected["experiment_id"]
            and value.get("spec_sha256") == expected["spec_sha256"]
            and expected.get("policy") == "LOT-064-confirmatory-v1"
        ),
    )
    trial_id = hashlib.sha256(canonicalize(spec["trial_plan"][0])).hexdigest()
    return spec, registration, trial_id


def actions_environment():
    repository = "Be90nia/Lottery"
    workflow_path = ".github/workflows/subset-research.yml"
    ref = "refs/heads/feat/lot-064-g3-runtime-binding-isolated"
    commit = "a" * 40
    return {
        "GITHUB_REPOSITORY": repository,
        "GITHUB_REPOSITORY_ID": "1461523125",
        "LOTTERY_WORKFLOW_ID": "423307604",
        "GITHUB_WORKFLOW_REF": f"{repository}/{workflow_path}@{ref}",
        "GITHUB_RUN_ID": "48770000001",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_JOB": "full-rolling-origin",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": ref,
        "GITHUB_SHA": commit,
        "GITHUB_ACTOR": "research-operator",
    }


class ConfirmatoryRunBindingV2Tests(unittest.TestCase):
    def test_confirmatory_binding_v2_normalizes_and_preserves_protocol_digest(self):
        binding = confirmatory_binding()
        normalized = _normalize_experiment_binding(binding)
        self.assertEqual(normalized["schema"], "lottery.experiment-run-binding/v2")
        self.assertEqual(normalized["lot055_protocol_sha256"], binding["lot055_protocol_sha256"])
        self.assertEqual(normalized["execution_id"], binding["execution_context"]["execution_id"])


    def test_registry_replay_expectations_bind_v2_protocol_digest(self):
        binding = confirmatory_binding()
        protocol = {
            "schema": "lottery.g3-protocol-contract/v1",
            "protocol_id": "LOT-055-v1",
        }
        spec = {
            "schema": EXPERIMENT_SCHEMA_V2,
            "experiment_class": "confirmatory",
            "trial_plan": [binding["trial_config"]],
            "target_draw_ids": ["26131", "26132"],
            "target_manifest_sha256": binding["trial_config"]["target_manifest_sha256"],
            "lot055_protocol": protocol,
        }
        experiment_id = hashlib.sha256(canonicalize(spec)).hexdigest()
        experiment = {
            "registration": {
                "spec": spec,
                "spec_sha256": experiment_id,
            },
        }
        attempt = {
            "config_sha256": binding["trial_id"],
            "execution_context": binding["execution_context"],
            "approval_sha256": binding["approval_sha256"],
        }
        expected = _execution_binding_expectations(
            experiment_id,
            experiment,
            attempt,
            binding["attempt_id"],
            binding["execution_context"]["execution_id"],
        )
        self.assertEqual(expected["schema"], "lottery.experiment-run-binding/v2")
        self.assertEqual(
            expected["lot055_protocol_sha256"],
            hashlib.sha256(canonicalize(protocol)).hexdigest(),
        )
        self.assertTrue(expected["approval_required"])
        self.assertEqual(expected["approval_disposition"], "protected_approval")

    def test_confirmatory_binding_v2_rejects_each_unbound_or_unsafe_field(self):
        mutations = (
            ("class", lambda b: b.update(experiment_class="exploratory")),
            ("approval_required", lambda b: b.update(approval_required=False)),
            ("approval_missing", lambda b: b.update(approval_sha256=None)),
            ("approval_disposition", lambda b: b.update(approval_disposition="not_required_exploratory")),
            ("protocol_digest", lambda b: b.update(lot055_protocol_sha256="x" * 64)),
            ("legacy_parent", lambda b: b.update(legacy_parent_issue_url="https://example.invalid")),
            ("lineage", lambda b: b.update(parent_lineage_disposition="legacy_child")),
            ("trial_zones", lambda b: b["trial_config"].update(zones=["front"])),
            ("trial_models", lambda b: b["trial_config"].update(model_order=["uniform"])),
            ("target_digest", lambda b: b["trial_config"].update(target_manifest_sha256="bad")),
            ("unknown_field", lambda b: b.update(unreviewed=True)),
        )
        for label, mutate in mutations:
            with self.subTest(field=label):
                binding = copy.deepcopy(confirmatory_binding())
                mutate(binding)
                if "trial_config" in binding:
                    binding["trial_id"] = hashlib.sha256(canonicalize(binding["trial_config"])).hexdigest()
                with self.assertRaises(ValueError):
                    _normalize_experiment_binding(binding)

    def test_v1_exploratory_binding_remains_compatible(self):
        context = actions_context()
        config = {
            "approval_disposition": "not_required_exploratory",
            "approval_disposition_reason": "Historical post-outcome child registration.",
            "legacy_parent_issue_url": "https://github.com/Be90nia/Lottery/issues/18",
            "legacy_child_registration_comment_url": "https://github.com/Be90nia/Lottery/issues/27#issuecomment-7028060751",
            "legacy_child_registration_comment_sha256": digest("legacy-comment"),
            "parent_lineage_disposition": "exploratory_child",
        }
        experiment_id = digest("legacy-experiment")
        binding = {
            "experiment_id": experiment_id,
            "spec_sha256": experiment_id,
            "experiment_class": "exploratory",
            "approval_sha256": None,
            "approval_required": False,
            "approval_disposition": config["approval_disposition"],
            "approval_disposition_reason": config["approval_disposition_reason"],
            "legacy_parent_issue_url": config["legacy_parent_issue_url"],
            "legacy_child_registration_comment_url": config["legacy_child_registration_comment_url"],
            "legacy_child_registration_comment_sha256": config["legacy_child_registration_comment_sha256"],
            "parent_lineage_disposition": config["parent_lineage_disposition"],
            "trial_config": config,
            "trial_id": hashlib.sha256(canonicalize(config)).hexdigest(),
            "attempt_id": "legacy-attempt-001",
            "execution_context": context,
        }
        normalized = _normalize_experiment_binding(binding)
        self.assertNotIn("schema", normalized)
        self.assertEqual(normalized["execution_id"], context["execution_id"])


    def test_runner_admits_only_an_existing_approved_v2_experiment_and_exact_trial(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = ExperimentRegistry(Path(directory) / "experiment-registry")
            spec, registration, trial_id = register_confirmatory_spec(registry)
            env = actions_environment()
            with patch.dict(os.environ, env, clear=False), patch.object(
                runner.subprocess,
                "run",
                return_value=SimpleNamespace(stdout="a" * 40 + "\n"),
            ):
                verifier_calls = []
                def protected_test_verifier(receipt, expected):
                    verifier_calls.append((receipt, expected))
                    return (
                        receipt["experiment_id"] == expected["experiment_id"]
                        and receipt["spec_sha256"] == expected["spec_sha256"]
                        and expected["policy"] == "LOT-064-confirmatory-v1"
                        and expected["approval_disposition"] == "protected_approval"
                        and expected["trial_id"] == trial_id
                        and expected["lot055_protocol_sha256"] == hashlib.sha256(
                            canonicalize(spec["lot055_protocol"])
                        ).hexdigest()
                    )
                loaded_registry, binding = runner._start_confirmatory_registered_execution(
                    registry.root, registration["experiment_id"], trial_id,
                    snapshot_rows(), spec["training_snapshot_sha256"],
                    approval_verifier=protected_test_verifier,
                )
            self.assertEqual(len(verifier_calls), 1)
            self.assertEqual(verifier_calls[0][0]["experiment_id"], registration["experiment_id"])
            self.assertEqual(verifier_calls[0][1]["execution_context"]["execution_id"], binding["execution_context"]["execution_id"])
            self.assertEqual(loaded_registry.root, registry.root)
            self.assertEqual(binding["schema"], "lottery.experiment-run-binding/v2")
            self.assertEqual(binding["experiment_class"], "confirmatory")
            self.assertEqual(binding["approval_sha256"], registration["approval_sha256"])
            self.assertTrue(binding["approval_required"])
            self.assertEqual(
                binding["lot055_protocol_sha256"],
                hashlib.sha256(canonicalize(spec["lot055_protocol"])).hexdigest(),
            )
            self.assertIsNone(binding["legacy_parent_issue_url"])
            attempt = registry.verification_snapshot()["experiments"][registration["experiment_id"]]["attempts"][binding["attempt_id"]]
            self.assertEqual(attempt["status"], "running")
            self.assertEqual(attempt["config_sha256"], trial_id)

    def test_confirmatory_v2_run_commits_and_replays_all_lot065_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = ExperimentRegistry(Path(directory) / "experiment-registry")
            spec, registration, trial_id = register_confirmatory_spec(registry)
            rows = snapshot_rows()
            with patch.dict(os.environ, actions_environment(), clear=False), patch.object(
                runner.subprocess,
                "run",
                return_value=SimpleNamespace(stdout="a" * 40 + "\n"),
            ):
                _, binding = runner._start_confirmatory_registered_execution(
                    registry.root, registration["experiment_id"], trial_id,
                    rows, spec["training_snapshot_sha256"],
                    approval_verifier=lambda receipt, expected: (
                        receipt["experiment_id"] == expected["experiment_id"]
                        and expected["trial_id"] == trial_id
                        and expected["lot055_protocol_sha256"] == hashlib.sha256(
                            canonicalize(spec["lot055_protocol"])
                        ).hexdigest()
                    ),
                )

            output_dir = Path(directory) / "outputs"
            output_dir.mkdir()
            output_path = output_dir / "subset-model-rolling-origin.json"
            feature_names = ["sum", "odd_count", "range", "adjacent_count", "gap_variance"]
            runtime = {"python": "3.12"}
            feature_schema = {
                "version": "lot-051-symmetric-v1",
                "names": feature_names,
                "uniform_means": [0.0] * 5,
                "uniform_population_stds": [1.0] * 5,
                "zero_variance_policy": "drop_and_record",
                "candidate_names": feature_names,
                "zero_variance_features": [],
            }
            model_configuration = {
                "model_family": "complete_subset_exponential",
                "zone": "front",
                "population_size": 35,
                "selection_size": 5,
                "feature_schema_hash": "sha256:" + hashlib.sha256(canonicalize(feature_schema)).hexdigest(),
                "objective_scale": "mean_nll",
                "regularization_lambda": 1.0,
                "solver": "L-BFGS-B",
                "max_iterations": 5000,
                "gradient_tolerance": 1e-8,
            }
            model_payload = {
                "schema_version": 1,
                "artifact_schema": "lottery.subset-probability-model/v1",
                "artifact_type": "fitted_model",
                "model_family": "complete_subset_exponential",
                "zone": "front",
                "population_size": 35,
                "selection_size": 5,
                "support": {"population_size": 35, "selection_size": 5, "support_count": 324632, "subset_order": "lexicographic_ascending"},
                "feature_schema": feature_schema,
                "parameters": {"theta": [0.1, -0.2, 0.3, 0.0, 0.05], "parameter_order": "feature_schema.names"},
                "normalization": {"method": "full_support_logsumexp", "log_partition": 12.0, "numeric_dtype": "float64"},
                "fit": {"status": "converged", "termination_reason": "gradient_tolerance", "objective": 1.0, "gradient_inf_norm": 1e-9, "iterations": 10, "optimizer": "L-BFGS-B", "lambda": 1.0},
                "training": {"snapshot_sha256": spec["training_snapshot_sha256"], "row_count": 300, "first_draw_id": rows[0]["draw_id"], "last_draw_id": rows[299]["draw_id"], "cutoff_draw_id": rows[299]["draw_id"], "cutoff_inclusive": True},
                "implementation": {"code_revision": "a" * 40, "runtime": runtime, "library_versions": {}, "rng_algorithm": "injected_rng.random_v1"},
                "training_snapshot_sha256": spec["training_snapshot_sha256"],
                "training_cutoff_draw_id": rows[299]["draw_id"],
                "training_row_count": 300,
                "feature_schema_hash": model_configuration["feature_schema_hash"],
                "model_configuration_hash": "sha256:" + hashlib.sha256(canonicalize(model_configuration)).hexdigest(),
                "model_configuration": model_configuration,
                "training_first_draw_id": rows[0]["draw_id"],
                "training_last_draw_id": rows[299]["draw_id"],
                "code_revision": "a" * 40,
                "runtime": runtime,
                "fit_diagnostics": {"terminal_status": "converged", "gradient_infinity_norm": 1e-9},
                "forecast_ready": False,
                "feature_schema_version": "lot-051-symmetric-v1",
                "active_feature_names": feature_names,
                "theta": [0.1, -0.2, 0.3, 0.0, 0.05],
                "objective_scale": "mean_nll",
                "regularization_lambda": 1.0,
            }
            artifact_raw, artifact_id = create_artifact(model_payload)
            target_rows = rows[300:]
            target_manifest_rows = [
                {"target_draw_id": row["draw_id"], "target_draw_date": row["draw_date"]}
                for row in target_rows
            ]
            model_pairs = [
                {"zone": zone, "model_name": model_name}
                for zone in ("front", "back")
                for model_name in MODEL_ORDER
            ]
            target_records = []
            for model in model_pairs:
                for target in target_rows:
                    uniform = model["model_name"] == "uniform"
                    row = {
                        "zone": model["zone"],
                        "model_name": model["model_name"],
                        "model_family": "uniform_analytic" if uniform else "test_model",
                        "converged": uniform,
                        "optimizer_solver_status": "analytic_closed_form" if uniform else "fit_failed",
                        "target_draw_id": target["draw_id"],
                        "target_draw_date": target["draw_date"],
                        "training_last_draw_id": rows[299]["draw_id"],
                        "training_row_count": 300,
                        "training_dates_strictly_before_target": True,
                        "terminal_status": "scored" if uniform else "fit_failed",
                        "artifact_id": None if uniform else artifact_id,
                        "diagnostic_ref": None if uniform else artifact_id,
                        "experiment_id": binding["experiment_id"],
                        "trial_id": binding["trial_id"],
                        "registry_attempt_id": binding["attempt_id"],
                        "execution_id": binding["execution_context"]["execution_id"],
                        "approval_sha256": binding["approval_sha256"],
                        "approval_required": True,
                        "approval_disposition": "protected_approval",
                        "lot055_protocol_sha256": binding["lot055_protocol_sha256"],
                    }
                    row["record_sha256"] = "sha256:" + hashlib.sha256(canonicalize(row)).hexdigest()
                    target_records.append(row)

            artifact_records = [json.loads(artifact_raw)]
            provenance_records = [{
                "schema": "lottery.model-artifact-provenance/v1",
                "artifact_id": artifact_id,
                "experiment_id": binding["experiment_id"],
                "trial_id": binding["trial_id"],
                "attempt_id": binding["attempt_id"],
                "execution_id": binding["execution_context"]["execution_id"],
                "approval_sha256": binding["approval_sha256"],
                "approval_required": True,
                "approval_disposition": "protected_approval",
                "experiment_class": "confirmatory",
                "legacy_parent_issue_url": None,
                "legacy_child_registration_comment_url": None,
                "legacy_child_registration_comment_sha256": None,
                "parent_lineage_disposition": "new_confirmatory_root",
                "lot055_protocol_sha256": binding["lot055_protocol_sha256"],
                "evaluation_run_id": "lot055-v2-integration-fixture",
            }]
            output_payloads = {
                "target-score-ledger.jsonl": b"".join(canonicalize(row) + b"\n" for row in target_records),
                "model-artifacts.jsonl": artifact_raw + b"\n",
                "model-artifact-provenance.jsonl": b"".join(canonicalize(row) + b"\n" for row in provenance_records),
                "subset-model-rolling-origin.json": canonicalize({"fixture": "v2"}) + b"\n",
            }
            for filename, raw in output_payloads.items():
                (output_dir / filename).write_bytes(raw)

            manifest_binding = {
                "schema": binding["schema"],
                "experiment_id": binding["experiment_id"],
                "spec_sha256": binding["spec_sha256"],
                "approval_sha256": binding["approval_sha256"],
                "approval_required": True,
                "approval_disposition": "protected_approval",
                "approval_disposition_reason": binding["approval_disposition_reason"],
                "legacy_parent_issue_url": None,
                "legacy_child_registration_comment_url": None,
                "legacy_child_registration_comment_sha256": None,
                "parent_lineage_disposition": "new_confirmatory_root",
                "experiment_class": "confirmatory",
                "trial_id": binding["trial_id"],
                "registry_attempt_id": binding["attempt_id"],
                "execution_id": binding["execution_context"]["execution_id"],
                "execution_context": binding["execution_context"],
                "lot055_protocol_sha256": binding["lot055_protocol_sha256"],
            }
            manifest = {
                "run_id": "lot055-v2-integration-fixture",
                "status": "complete_with_explicit_failures",
                "confirmatory_eligible": False,
                "experiment_id": binding["experiment_id"],
                "experiment_class": "confirmatory",
                "experiment_binding": manifest_binding,
                "target_manifest": {
                    "target_count_per_zone": len(target_rows),
                    "first_target_draw_id": target_rows[0]["draw_id"],
                    "last_target_draw_id": target_rows[-1]["draw_id"],
                    "target_list_sha256": "sha256:" + hashlib.sha256(
                        canonicalize({"targets": target_manifest_rows})
                    ).hexdigest(),
                },
                "models": model_pairs,
                "expected_target_record_count": len(target_records),
                "actual_target_record_count": len(target_records),
                "model_artifact_count": len(artifact_records),
                "model_artifact_provenance_count": len(provenance_records),
                "terminal_status_counts": {
                    "scored": 4,
                    "fit_failed": len(target_records) - 4,
                },
                "output_files": {
                    filename: {
                        "schema_version": {
                            "target-score-ledger.jsonl": "lottery.target-score-ledger/v1",
                            "model-artifacts.jsonl": "lottery.subset-probability-model/v1",
                            "model-artifact-provenance.jsonl": "lottery.model-artifact-provenance/v1",
                            "subset-model-rolling-origin.json": "lottery.g3-summary-report/v1",
                        }[filename],
                        "sha256": hashlib.sha256(raw).hexdigest(),
                        "bytes": len(raw),
                    }
                    for filename, raw in output_payloads.items()
                },
            }
            manifest["manifest_sha256"] = "sha256:" + hashlib.sha256(canonicalize(manifest)).hexdigest()
            (output_dir / "run_manifest.json").write_bytes(canonicalize(manifest) + b"\n")

            receipt = runner._finish_registered_execution(registry, binding, output_path)
            replay = registry.verification_snapshot()
            attempt = replay["experiments"][binding["experiment_id"]]["attempts"][binding["attempt_id"]]
            self.assertEqual(attempt["status"], "succeeded")
            self.assertEqual(receipt["terminal_status"], "succeeded")
            self.assertEqual(set(receipt["storage_receipts"]), {
                "run_manifest.json", "target-score-ledger.jsonl", "model-artifacts.jsonl",
                "model-artifact-provenance.jsonl", "subset-model-rolling-origin.json",
            })
            self.assertTrue(all(item["read_back_verified"] for item in receipt["storage_receipts"].values()))
            self.assertEqual(receipt["approval_sha256"], registration["approval_sha256"])
            self.assertEqual(receipt["start_event_id"], attempt["started_event_id"])
            self.assertEqual(receipt["start_event_sha256"], attempt["started_event_hash"])
            self.assertEqual(receipt["terminal_event_id"], attempt["finished_event_id"])
            self.assertEqual(receipt["terminal_event_sha256"], attempt["finished_event_hash"])
            self.assertEqual(receipt["event_count_at_terminal"], replay["event_count"])
            self.assertEqual(receipt["event_chain_head_sha256"], replay["event_chain_head_sha256"])
            self.assertEqual(
                [event["event_type"] for event in registry._read_events()],
                ["experiment_registered", "trial_started", "artifacts_committed", "trial_finished"],
            )

    def test_approval_receipt_resolution_uses_one_canonical_digest_bound_byte_read(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = ExperimentRegistry(Path(directory) / "experiment-registry")
            spec, registration, _ = register_confirmatory_spec(registry)
            receipt = registry.load_approval_receipt(
                registration["approval_sha256"],
                experiment_id=registration["experiment_id"],
                spec_sha256=registration["spec_sha256"],
            )
            self.assertEqual(receipt["experiment_id"], registration["experiment_id"])
            with self.assertRaises(ExperimentApprovalError):
                registry.load_approval_receipt(
                    registration["approval_sha256"],
                    experiment_id=digest("different-experiment"),
                    spec_sha256=registration["spec_sha256"],
                )
            approval_path = registry._approval_path(registration["approval_sha256"])
            approval_path.write_bytes(approval_path.read_bytes() + b" ")
            with self.assertRaises(ExperimentApprovalError):
                registry.load_approval_receipt(
                    registration["approval_sha256"],
                    experiment_id=registration["experiment_id"],
                    spec_sha256=registration["spec_sha256"],
                )
            with self.assertRaises(ExperimentRegistryError):
                registry.verification_snapshot()

    def test_registry_api_cannot_bypass_v2_protected_approval_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = ExperimentRegistry(Path(directory) / "experiment-registry")
            spec, registration, _ = register_confirmatory_spec(registry)
            context = actions_context()
            with self.assertRaises(ExperimentApprovalError):
                registry.start_trial(
                    experiment_id=registration["experiment_id"],
                    attempt_id="direct-registry-bypass",
                    config=spec["trial_plan"][0],
                    actor=context["actor"],
                    execution_context=context,
                    expected_repository="Be90nia/Lottery",
                    expected_repository_id="1461523125",
                    expected_workflow_id=423307604,
                    expected_workflow_path=".github/workflows/subset-research.yml",
                )
            snapshot = registry.verification_snapshot()
            self.assertEqual(snapshot["event_count"], 1)
            self.assertEqual(snapshot["experiments"][registration["experiment_id"]]["attempts"], {})

    def test_confirmatory_runner_fails_closed_without_or_after_rejected_runtime_verifier(self):
        def raising_verifier(receipt, expected):
            raise RuntimeError("protected policy service unavailable")

        for verifier in (None, lambda receipt, expected: False, raising_verifier):
            with self.subTest(verifier_available=verifier is not None), tempfile.TemporaryDirectory() as directory:
                registry = ExperimentRegistry(Path(directory) / "experiment-registry")
                spec, registration, trial_id = register_confirmatory_spec(registry)
                with patch.dict(os.environ, actions_environment(), clear=False), patch.object(
                    runner.subprocess,
                    "run",
                    return_value=SimpleNamespace(stdout="a" * 40 + "\n"),
                ):
                    with self.assertRaisesRegex(ExperimentApprovalError, "protected runtime approval verifier"):
                        runner._start_confirmatory_registered_execution(
                            registry.root, registration["experiment_id"], trial_id,
                            snapshot_rows(), spec["training_snapshot_sha256"],
                            approval_verifier=verifier,
                        )
                snapshot = registry.verification_snapshot()
                self.assertEqual(snapshot["event_count"], 1)
                self.assertEqual(snapshot["event_chain_head_sha256"], registry._read_events()[-1]["event_hash"])
                self.assertEqual(
                    snapshot["experiments"][registration["experiment_id"]]["attempts"], {}
                )

    def test_runner_rejects_unregistered_trial_before_starting_an_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = ExperimentRegistry(Path(directory) / "experiment-registry")
            spec, registration, _ = register_confirmatory_spec(registry)
            with patch.dict(os.environ, actions_environment(), clear=False), patch.object(
                runner.subprocess,
                "run",
                return_value=SimpleNamespace(stdout="a" * 40 + "\n"),
            ):
                with self.assertRaisesRegex(ValueError, "not present in the immutable registered trial plan"):
                    runner._start_confirmatory_registered_execution(
                        registry.root, registration["experiment_id"], digest("unregistered-trial"),
                        snapshot_rows(), spec["training_snapshot_sha256"],
                    )
            self.assertEqual(registry.verification_snapshot()["event_count"], 1)


    def test_runner_rejects_snapshot_or_target_drift_before_attempt_start(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = ExperimentRegistry(Path(directory) / "experiment-registry")
            spec, registration, trial_id = register_confirmatory_spec(registry)
            env = actions_environment()
            rows = snapshot_rows()
            with patch.dict(os.environ, env, clear=False), patch.object(
                runner.subprocess,
                "run",
                return_value=SimpleNamespace(stdout="a" * 40 + "\n"),
            ):
                with self.assertRaisesRegex(ValueError, "training snapshot differs"):
                    runner._start_confirmatory_registered_execution(
                        registry.root, registration["experiment_id"], trial_id,
                        rows, digest("wrong-snapshot"),
                    )
                wrong_targets = copy.deepcopy(rows)
                wrong_targets[-1]["draw_id"] = "26133"
                with self.assertRaisesRegex(ValueError, "target IDs or training cutoff differ"):
                    runner._start_confirmatory_registered_execution(
                        registry.root, registration["experiment_id"], trial_id,
                        wrong_targets, spec["training_snapshot_sha256"],
                    )
            self.assertEqual(registry.verification_snapshot()["event_count"], 1)

    def test_confirmatory_ids_cannot_be_ignored_by_unbound_runner_mode(self):
        with patch.object(runner, "_load_and_validate", side_effect=AssertionError("evaluator input loaded")):
            with self.assertRaisesRegex(ValueError, "require --require-execution-binding"):
                runner._run_impl(
                    Path("unused-snapshot.jsonl"),
                    Path("unused-output.json"),
                    confirmatory_experiment_id=digest("experiment"),
                    confirmatory_trial_id=digest("trial"),
                )


if __name__ == "__main__":
    unittest.main()
