import hashlib
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from lottery.experiment_registry import (
    EVENT_SCHEMA,
    EXPERIMENT_SCHEMA,
    EXPERIMENT_SCHEMA_V2,
    LOT055_PROTOCOL_SCHEMA,
    ExperimentApprovalError,
    ExperimentRegistry,
    ExperimentRegistryError,
)
from lottery.execution_context import execution_context_from_env
from lottery.subset_model.artifact import canonicalize


def digest(label):
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def execution_context(*, attempt="1"):
    repository = "Be90nia/Lottery"
    workflow_path = ".github/workflows/subset-research.yml"
    commit = "a" * 40
    env = {
        "GITHUB_REPOSITORY": repository,
        "GITHUB_REPOSITORY_ID": "1461523125",
        "LOTTERY_WORKFLOW_ID": "423307604",
        "GITHUB_WORKFLOW_REF": f"{repository}/{workflow_path}@refs/heads/feat/lot-064-g3-runtime-binding-isolated",
        "GITHUB_RUN_ID": "45130000000",
        "GITHUB_RUN_ATTEMPT": attempt,
        "GITHUB_JOB": "run-evaluation",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/feat/lot-064-g3-runtime-binding-isolated",
        "GITHUB_SHA": commit,
        "GITHUB_ACTOR": "research-operator",
    }
    return execution_context_from_env(
        env, checked_out_sha=commit,
        expected_repository=repository,
        expected_repository_id="1461523125",
        expected_workflow_id=423307604,
        expected_workflow_path=workflow_path,
    )


def experiment_spec(*, experiment_class="confirmatory", parent=None, outcomes_observed=False):
    return {
        "schema": EXPERIMENT_SCHEMA,
        "experiment_name": "exact-subset-candidate-v1",
        "experiment_class": experiment_class,
        "parent_experiment_id": parent,
        "hypothesis": "candidate exact-set NLL is lower than uniform",
        "model_family": "complete_subset_exponential",
        "population_key": "pooled_equipment_blind",
        "zone": "joint",
        "training_snapshot_sha256": digest("training-snapshot"),
        "training_cutoff_draw_id": "26130",
        "target_draw_ids": ["26131", "26132"],
        "target_manifest_sha256": digest("target-manifest"),
        "source_evidence_sha256": digest("source-evidence"),
        "feature_schema_sha256": digest("feature-schema"),
        "trial_plan": [
            {"regularization_lambda": 1.0, "optimizer": "lbfgs"},
            {"regularization_lambda": 0.5, "optimizer": "lbfgs"},
        ],
        "primary_metric": "exact_set_nll",
        "multiplicity_family": ["front_candidate_vs_uniform", "back_candidate_vs_uniform"],
        "bootstrap_replicates": 1000,
        "block_length": 50,
        "seed_commitment_sha256": digest("protected-seed-commitment"),
        "holdout_accessed": False,
        "outcomes_observed": outcomes_observed,
        "population_claim": "pooled",
        "population_evidence_sha256": None,
    }


def lot055_protocol_spec():
    spec = experiment_spec()
    spec["schema"] = EXPERIMENT_SCHEMA_V2
    spec["training_cutoff_draw_id"] = "09999"
    spec["target_draw_ids"] = [f"{value:05d}" for value in range(10000, 12649)]
    spec["multiplicity_family"] = [
        "candidate_vs_uniform:front", "candidate_vs_uniform:back"
    ]
    seed = 20261211
    seeds_by_zone = {"front": seed, "back": seed + 1}
    seeds_by_comparison = {
        "front": {"uniform": seed, "expanding": seed + 1, "ewma": seed + 2},
        "back": {"uniform": seed + 1, "expanding": seed + 2, "ewma": seed + 3},
    }
    seed_contract = {
        "bootstrap_seed": seed,
        "bootstrap_seeds_by_zone": seeds_by_zone,
        "bootstrap_seeds_by_zone_and_comparison": seeds_by_comparison,
    }
    spec["seed_commitment_sha256"] = hashlib.sha256(
        canonicalize(seed_contract)
    ).hexdigest()
    spec["lot055_protocol"] = {
        "schema": LOT055_PROTOCOL_SCHEMA,
        "protocol_id": "LOT-055-v1",
        "experiment_class": "confirmatory",
        "outcomes_observed_at_registration": False,
        "snapshot_sha256": spec["training_snapshot_sha256"],
        "target_manifest_sha256": spec["target_manifest_sha256"],
        "model_ids": {
            "candidate": "exponential_family", "uniform": "uniform",
            "expanding": "expanding", "ewma": "ewma",
        },
        "bootstrap_replicates": 1000,
        "block_length": 50,
        "bootstrap_seed": seed,
        "bootstrap_seeds_by_zone": seeds_by_zone,
        "bootstrap_seeds_by_zone_and_comparison": seeds_by_comparison,
        "multiplicity_family": list(spec["multiplicity_family"]),
        "alpha": 0.05,
        "calibration_method": "marginal-inclusion-ece-10-bin-v1",
        "calibration_tolerance": 0.05,
        "holdout_accessed": False,
    }
    return spec


class ExperimentRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.registry = ExperimentRegistry(Path(self.temp.name) / "experiments")
        self.verifier = lambda approval, expected: (
            approval.get("experiment_id") == expected["experiment_id"]
            and approval.get("spec_sha256") == expected["spec_sha256"]
            and expected["policy"] == "LOT-064-confirmatory-v1"
        )

    def tearDown(self):
        self.temp.cleanup()

    def register_confirmatory(self, spec=None):
        spec = spec or experiment_spec()
        experiment_id = hashlib.sha256(canonicalize(spec)).hexdigest()
        approval = {
            "experiment_id": experiment_id,
            "spec_sha256": experiment_id,
            "approver_id": "protected-reviewer",
            "issued_at_utc": "2026-11-20T10:00:00+00:00",
            "signature": "test-only-signature",
        }
        result = self.registry.register_experiment(
            spec, actor="test-suite", approval=approval,
            approval_verifier=self.verifier,
        )
        return result

    def test_lot055_protocol_v2_registration_accepts_exact_frozen_contract(self):
        spec = lot055_protocol_spec()
        registered = self.register_confirmatory(spec)
        self.assertEqual(
            registered["experiment_id"],
            hashlib.sha256(canonicalize(spec)).hexdigest(),
        )
        self.assertIn(registered["experiment_id"], self.registry.snapshot()["experiments"])

    def test_lot055_protocol_v2_rejects_unbound_or_mutated_contract_fields(self):
        mutations = (
            ("protocol_id", "LOT-055-v2"),
            ("experiment_class", "exploratory"),
            ("outcomes_observed_at_registration", True),
            ("snapshot_sha256", digest("other-snapshot")),
            ("target_manifest_sha256", digest("other-targets")),
            ("model_ids", {"candidate": "other", "uniform": "uniform", "expanding": "expanding", "ewma": "ewma"}),
            ("bootstrap_replicates", 999),
            ("block_length", 49),
            ("bootstrap_seed", 7),
            ("bootstrap_seeds_by_zone", {"front": 7, "back": 8}),
            ("bootstrap_seeds_by_zone_and_comparison", {}),
            ("multiplicity_family", ["unregistered-hypothesis"]),
            ("alpha", 0.1),
            ("calibration_method", "post-hoc-method"),
            ("calibration_tolerance", 0.1),
            ("holdout_accessed", True),
        )
        for field, value in mutations:
            with self.subTest(field=field):
                spec = lot055_protocol_spec()
                spec["lot055_protocol"][field] = value
                with self.assertRaises(ExperimentRegistryError):
                    self.registry.register_experiment(spec, actor="test-suite")

    def test_confirmatory_registration_requires_protected_approval(self):
        with self.assertRaises(ExperimentApprovalError):
            self.registry.register_experiment(
                experiment_spec(), actor="test-suite",
                approval_verifier=None,
            )
        result = self.register_confirmatory()
        self.assertEqual(result["experiment_id"], result["spec_sha256"])
        self.assertEqual(len(self.registry.snapshot()["experiments"]), 1)

    def test_trial_start_and_finish_bind_exact_approval_receipt(self):
        registered = self.register_confirmatory()
        experiment_id = registered["experiment_id"]
        config = experiment_spec()["trial_plan"][0]
        started = self.registry.start_trial(
            experiment_id=experiment_id,
            attempt_id="approval-bound-001",
            config=config,
            actor="test-suite",
        )
        self.assertEqual(started["approval_sha256"], registered["approval_sha256"])
        finished = self.registry.finish_trial(
            experiment_id=experiment_id,
            attempt_id="approval-bound-001",
            terminal_status="succeeded",
            result_sha256=digest("approval-bound-result"),
            artifact_sha256=digest("approval-bound-artifact"),
            actor="test-suite",
        )
        self.assertEqual(finished["approval_sha256"], registered["approval_sha256"])

    def test_new_event_writes_reject_unknown_fields(self):
        event = {
            "schema": EVENT_SCHEMA,
            "event_id": "register:unknown-field-test",
            "event_type": "experiment_registered",
            "occurred_at_utc": "2026-11-23T00:00:00+00:00",
            "actor": "test-suite",
            "experiment_id": digest("unknown-field-experiment"),
            "approval_sha256": None,
            "untrusted_extra": "must fail",
        }
        with self.assertRaisesRegex(ExperimentRegistryError, "closed event schema"):
            self.registry._append_event_locked(event)

    def test_registration_retry_is_idempotent(self):
        first = self.register_confirmatory()
        second = self.registry.register_experiment(
            experiment_spec(), actor="retry-without-new-approval"
        )
        self.assertEqual(first, second)
        self.assertEqual(self.registry.snapshot()["event_count"], 1)

    def test_trial_must_match_preregistered_configuration_and_failures_are_retained(self):
        registered = self.register_confirmatory()
        experiment_id = registered["experiment_id"]
        with self.assertRaisesRegex(ExperimentRegistryError, "not included"):
            self.registry.start_trial(
                experiment_id=experiment_id,
                attempt_id="unregistered-config",
                config={"regularization_lambda": 99.0},
                actor="test-suite",
            )
        config = experiment_spec()["trial_plan"][0]
        started = self.registry.start_trial(
            experiment_id=experiment_id,
            attempt_id="attempt-001",
            config=config,
            actor="test-suite",
        )
        self.assertEqual(started["status"], "running")
        failed = self.registry.finish_trial(
            experiment_id=experiment_id,
            attempt_id="attempt-001",
            terminal_status="fit_failed",
            failure_code="line_search_failed",
            actor="test-suite",
        )
        self.assertEqual(failed["status"], "fit_failed")
        self.assertEqual(failed["failure_code"], "line_search_failed")
        with self.assertRaisesRegex(ExperimentRegistryError, "cannot be overwritten"):
            self.registry.finish_trial(
                experiment_id=experiment_id,
                attempt_id="attempt-001",
                terminal_status="succeeded",
                result_sha256=digest("result"),
                actor="test-suite",
            )
        self.assertEqual(
            self.registry.snapshot()["experiments"][experiment_id]["attempts"]["attempt-001"]["status"],
            "fit_failed",
        )

    def test_every_retry_attempt_is_preserved_separately(self):
        registered = self.register_confirmatory()
        experiment_id = registered["experiment_id"]
        config = experiment_spec()["trial_plan"][0]
        for attempt_id, failure in (("attempt-001", "timeout"), ("attempt-002", "line_search_failed")):
            self.registry.start_trial(
                experiment_id=experiment_id, attempt_id=attempt_id,
                config=config, actor="test-suite",
            )
            self.registry.finish_trial(
                experiment_id=experiment_id, attempt_id=attempt_id,
                terminal_status="runner_error" if failure == "timeout" else "fit_failed",
                failure_code=failure, actor="test-suite",
            )
        attempts = self.registry.snapshot()["experiments"][experiment_id]["attempts"]
        self.assertEqual(set(attempts), {"attempt-001", "attempt-002"})
        self.assertEqual(attempts["attempt-001"]["failure_code"], "timeout")
        self.assertEqual(attempts["attempt-002"]["failure_code"], "line_search_failed")

    def test_cancelled_and_abandoned_attempts_remain_first_class_terminal_states(self):
        registered = self.register_confirmatory()
        experiment_id = registered["experiment_id"]
        config = experiment_spec()["trial_plan"][0]
        for attempt_id, status, failure_code in (
            ("cancelled-001", "cancelled", "github_cancelled"),
            ("abandoned-001", "abandoned", "runner_lost"),
        ):
            self.registry.start_trial(
                experiment_id=experiment_id, attempt_id=attempt_id,
                config=config, actor="test-suite",
            )
            terminal = self.registry.finish_trial(
                experiment_id=experiment_id, attempt_id=attempt_id,
                terminal_status=status, failure_code=failure_code,
                actor="test-suite",
            )
            self.assertEqual(terminal["status"], status)
            self.assertEqual(terminal["failure_code"], failure_code)

    def test_successful_trial_requires_result_digest(self):
        registered = self.register_confirmatory()
        experiment_id = registered["experiment_id"]
        self.registry.start_trial(
            experiment_id=experiment_id, attempt_id="success-001",
            config=experiment_spec()["trial_plan"][0], actor="test-suite",
        )
        with self.assertRaisesRegex(ExperimentRegistryError, "result digest"):
            self.registry.finish_trial(
                experiment_id=experiment_id, attempt_id="success-001",
                terminal_status="succeeded", actor="test-suite",
            )
        result = self.registry.finish_trial(
            experiment_id=experiment_id, attempt_id="success-001",
            terminal_status="succeeded", result_sha256=digest("result"),
            artifact_sha256=digest("artifact"), actor="test-suite",
        )
        self.assertEqual(result["status"], "succeeded")

    def test_execution_identity_is_bound_to_trial_start_and_terminal_event(self):
        registered = self.register_confirmatory()
        experiment_id = registered["experiment_id"]
        config = experiment_spec()["trial_plan"][0]
        context = execution_context()
        started = self.registry.start_trial(
            experiment_id=experiment_id,
            attempt_id="actions-45130000000-attempt-1",
            config=config,
            actor="research-operator",
            execution_context=context,
            expected_repository="Be90nia/Lottery",
            expected_repository_id="1461523125",
            expected_workflow_id=423307604,
            expected_workflow_path=".github/workflows/subset-research.yml",
        )
        self.assertEqual(started["execution_id"], context["execution_id"])
        self.assertEqual(started["trial_id"], started["config_sha256"])
        with self.assertRaisesRegex(ExperimentRegistryError, "does not match trial start"):
            self.registry.finish_trial(
                experiment_id=experiment_id,
                attempt_id="actions-45130000000-attempt-1",
                terminal_status="succeeded",
                result_sha256=digest("result"),
                artifact_sha256=digest("artifact"),
                execution_id="f" * 64,
                actor="research-operator",
            )
        with self.assertRaisesRegex(ExperimentRegistryError, "requires an artifact digest"):
            self.registry.finish_trial(
                experiment_id=experiment_id,
                attempt_id="actions-45130000000-attempt-1",
                terminal_status="succeeded",
                result_sha256=digest("result"),
                execution_id=context["execution_id"],
                actor="research-operator",
            )
        with self.assertRaisesRegex(ExperimentRegistryError, "LOT-065 storage receipts"):
            self.registry.finish_trial(
                experiment_id=experiment_id,
                attempt_id="actions-45130000000-attempt-1",
                terminal_status="succeeded",
                result_sha256=digest("result"),
                artifact_sha256=digest("artifact"),
                execution_id=context["execution_id"],
                actor="research-operator",
            )
        with self.assertRaisesRegex(ExperimentRegistryError, "storage receipts bundle"):
            self.registry.finish_trial(
                experiment_id=experiment_id,
                attempt_id="actions-45130000000-attempt-1",
                terminal_status="succeeded",
                result_sha256=digest("result"),
                artifact_sha256=digest("artifact"),
                execution_id=context["execution_id"],
                storage_receipts_sha256=digest("storage-receipts"),
                actor="research-operator",
            )


    def test_one_actions_execution_cannot_be_reused_across_trial_attempts(self):
        first = self.register_confirmatory()
        context = execution_context()
        config = experiment_spec()["trial_plan"][0]
        self.registry.start_trial(
            experiment_id=first["experiment_id"],
            attempt_id="actions-45130000000-attempt-1",
            config=config, actor="research-operator",
            execution_context=context,
            expected_repository="Be90nia/Lottery",
            expected_repository_id="1461523125",
            expected_workflow_id=423307604,
            expected_workflow_path=".github/workflows/subset-research.yml",
        )
        with self.assertRaisesRegex(ExperimentRegistryError, "cannot be bound to multiple"):
            self.registry.start_trial(
                experiment_id=first["experiment_id"],
                attempt_id="duplicate-attempt-id",
                config=config, actor="research-operator",
                execution_context=context,
                expected_repository="Be90nia/Lottery",
                expected_repository_id="1461523125",
                expected_workflow_id=423307604,
                expected_workflow_path=".github/workflows/subset-research.yml",
            )

        second_spec = experiment_spec()
        second_spec["experiment_name"] = "another-experiment"
        second = self.register_confirmatory(second_spec)
        with self.assertRaisesRegex(ExperimentRegistryError, "cannot be bound to multiple"):
            self.registry.start_trial(
                experiment_id=second["experiment_id"],
                attempt_id="actions-45130000000-attempt-1",
                config=second_spec["trial_plan"][0], actor="research-operator",
                execution_context=context,
                expected_repository="Be90nia/Lottery",
                expected_repository_id="1461523125",
                expected_workflow_id=423307604,
                expected_workflow_path=".github/workflows/subset-research.yml",
            )

    def test_historical_import_preserves_source_times_and_stays_uncommitted(self):
        spec = experiment_spec(experiment_class="exploratory", outcomes_observed=True)
        registered = self.registry.register_experiment(spec, actor="test-suite")
        context = execution_context()
        source = {
            "source_run_url": context["run_url"],
            "source_started_at_utc": "2026-11-20T06:06:49Z",
            "source_completed_at_utc": "2026-11-20T08:07:33Z",
            "source_artifact_id": 12345,
            "source_artifact_zip_sha256": digest("artifact-zip"),
            "source_manifest_sha256": digest("manifest"),
            "source_model_artifacts_sha256": digest("model-artifacts"),
            "source_evidence_sha256": digest("evidence"),
            "scientific_result_status": "complete_with_explicit_failures",
            "confirmatory_eligible": False,
        }

        verification_calls = 0

        def verifier(metadata, execution):
            nonlocal verification_calls
            verification_calls += 1
            self.assertEqual(execution["execution_id"], context["execution_id"])
            return {
                "schema": "lottery.github-actions-verification/v1",
                "verifier_id": "test-github-actions-verifier/v1",
                "verified": True,
                "source_metadata_sha256": hashlib.sha256(canonicalize(metadata)).hexdigest(),
                "artifact_zip_sha256": metadata["source_artifact_zip_sha256"],
                "source_evidence_sha256": metadata["source_evidence_sha256"],
                "verified_at_utc": (
                    "2026-11-23T09:00:00Z" if verification_calls == 1
                    else "2026-11-23T09:01:00Z"
                ),
            }

        imported = self.registry.import_completed_trial(
            experiment_id=registered["experiment_id"],
            attempt_id="imported-actions-45130000000-attempt-1",
            config=spec["trial_plan"][0],
            actor="historical-importer",
            execution_context=context,
            source_metadata=source,
            metadata_verifier=verifier,
            expected_repository="Be90nia/Lottery",
            expected_repository_id="1461523125",
            expected_workflow_id=423307604,
            expected_workflow_path=".github/workflows/subset-research.yml",
        )
        self.assertEqual(imported["status"], "completed_uncommitted")
        self.assertTrue(imported["imported"])
        self.assertEqual(imported["source_started_at_utc"], source["source_started_at_utc"])
        self.assertEqual(imported["source_completed_at_utc"], source["source_completed_at_utc"])
        self.assertNotEqual(imported["started_at_utc"], source["source_started_at_utc"])
        self.assertNotEqual(imported["finished_at_utc"], source["source_completed_at_utc"])
        self.assertIsNone(imported["storage_receipts_sha256"])
        replayed = self.registry.import_completed_trial(
            experiment_id=registered["experiment_id"],
            attempt_id="imported-actions-45130000000-attempt-1",
            config=spec["trial_plan"][0],
            actor="historical-importer",
            execution_context=context,
            source_metadata=source,
            metadata_verifier=verifier,
            expected_repository="Be90nia/Lottery",
            expected_repository_id="1461523125",
            expected_workflow_id=423307604,
            expected_workflow_path=".github/workflows/subset-research.yml",
        )
        self.assertEqual(replayed, imported)
        self.assertEqual(self.registry.snapshot()["event_count"], 3)
        verification_path = (
            self.registry.root / "github-actions-verification"
            / f"{imported['source_verification_receipt_sha256']}.json"
        )
        self.assertTrue(verification_path.exists())
        verification_path.write_bytes(b"{}")
        with self.assertRaisesRegex(ExperimentRegistryError, "historical import evidence"):
            self.registry.snapshot()

    def test_historical_import_recovers_after_start_event_crash(self):
        spec = experiment_spec(experiment_class="exploratory", outcomes_observed=True)
        spec["experiment_name"] = "historical-import-crash-recovery"
        registered = self.registry.register_experiment(spec, actor="test-suite")
        context = execution_context()
        source = {
            "source_run_url": context["run_url"],
            "source_started_at_utc": "2026-11-20T06:06:56.6324035Z",
            "source_completed_at_utc": "2026-11-20T08:07:28.2553913Z",
            "source_artifact_id": 12345,
            "source_artifact_zip_sha256": digest("artifact-zip"),
            "source_manifest_sha256": digest("manifest"),
            "source_model_artifacts_sha256": digest("model-artifacts"),
            "source_evidence_sha256": digest("evidence"),
            "scientific_result_status": "complete_with_explicit_failures",
            "confirmatory_eligible": False,
        }

        def verifier(metadata, execution):
            return {
                "schema": "lottery.github-actions-verification/v1",
                "verifier_id": "test-github-actions-verifier/v1",
                "verified": True,
                "source_metadata_sha256": hashlib.sha256(canonicalize(metadata)).hexdigest(),
                "artifact_zip_sha256": metadata["source_artifact_zip_sha256"],
                "source_evidence_sha256": metadata["source_evidence_sha256"],
                "verified_at_utc": "2026-11-23T09:00:00Z",
            }

        original_append = self.registry._append_event_locked
        calls = 0

        def crash_after_start(event):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("simulated crash before imported terminal event")
            return original_append(event)

        self.registry._append_event_locked = crash_after_start
        with self.assertRaisesRegex(RuntimeError, "simulated crash"):
            self.registry.import_completed_trial(
                experiment_id=registered["experiment_id"],
                attempt_id="imported-actions-45130000000-attempt-1",
                config=spec["trial_plan"][0],
                actor="historical-importer",
                execution_context=context,
                source_metadata=source,
                metadata_verifier=verifier,
                expected_repository="Be90nia/Lottery",
                expected_repository_id="1461523125",
                expected_workflow_id=423307604,
                expected_workflow_path=".github/workflows/subset-research.yml",
            )
        self.registry._append_event_locked = original_append
        partial = self.registry.snapshot()["experiments"][registered["experiment_id"]]["attempts"][
            "imported-actions-45130000000-attempt-1"
        ]
        self.assertEqual(partial["status"], "running")
        self.assertTrue(partial["imported"])

        recovered = self.registry.import_completed_trial(
            experiment_id=registered["experiment_id"],
            attempt_id="imported-actions-45130000000-attempt-1",
            config=spec["trial_plan"][0],
            actor="historical-importer",
            execution_context=context,
            source_metadata=source,
            metadata_verifier=verifier,
            expected_repository="Be90nia/Lottery",
            expected_repository_id="1461523125",
            expected_workflow_id=423307604,
            expected_workflow_path=".github/workflows/subset-research.yml",
        )
        self.assertEqual(recovered["status"], "completed_uncommitted")
        self.assertEqual(self.registry.snapshot()["event_count"], 3)

    def test_historical_import_requires_trusted_verifier_and_exact_source_digest(self):
        spec = experiment_spec(experiment_class="exploratory", outcomes_observed=True)
        registered = self.registry.register_experiment(spec, actor="test-suite")
        context = execution_context()
        source = {
            "source_run_url": context["run_url"],
            "source_started_at_utc": "2026-11-20T06:06:49Z",
            "source_completed_at_utc": "2026-11-20T08:07:33Z",
            "source_artifact_id": 12345,
            "source_artifact_zip_sha256": digest("artifact-zip"),
            "source_manifest_sha256": digest("manifest"),
            "source_model_artifacts_sha256": digest("model-artifacts"),
            "source_evidence_sha256": digest("evidence"),
            "scientific_result_status": "complete_with_explicit_failures",
            "confirmatory_eligible": False,
        }
        with self.assertRaisesRegex(ExperimentRegistryError, "trusted GitHub metadata verifier"):
            self.registry.import_completed_trial(
                experiment_id=registered["experiment_id"],
                attempt_id="imported-actions-no-verifier",
                config=spec["trial_plan"][0],
                actor="historical-importer",
                execution_context=context,
                source_metadata=source,
                metadata_verifier=None,
                expected_repository="Be90nia/Lottery",
                expected_repository_id="1461523125",
                expected_workflow_id=423307604,
                expected_workflow_path=".github/workflows/subset-research.yml",
            )

        def bad_verifier(metadata, execution):
            return {
                "schema": "lottery.github-actions-verification/v1",
                "verifier_id": "test-verifier",
                "verified": True,
                "source_metadata_sha256": digest("wrong-metadata"),
                "artifact_zip_sha256": metadata["source_artifact_zip_sha256"],
                "source_evidence_sha256": metadata["source_evidence_sha256"],
                "verified_at_utc": "2026-11-23T09:00:00Z",
            }

        with self.assertRaisesRegex(ExperimentRegistryError, "did not attest"):
            self.registry.import_completed_trial(
                experiment_id=registered["experiment_id"],
                attempt_id="imported-actions-bad-attestation",
                config=spec["trial_plan"][0],
                actor="historical-importer",
                execution_context=context,
                source_metadata=source,
                metadata_verifier=bad_verifier,
                expected_repository="Be90nia/Lottery",
                expected_repository_id="1461523125",
                expected_workflow_id=423307604,
                expected_workflow_path=".github/workflows/subset-research.yml",
            )

    def test_execution_context_requires_explicit_workflow_allowlist(self):
        registered = self.register_confirmatory()
        with self.assertRaisesRegex(ExperimentRegistryError, "explicit repository/workflow allowlist"):
            self.registry.start_trial(
                experiment_id=registered["experiment_id"],
                attempt_id="actions-no-allowlist",
                config=experiment_spec()["trial_plan"][0],
                actor="research-operator",
                execution_context=execution_context(),
            )

    def test_holdout_access_and_training_target_leakage_are_rejected(self):
        bad_holdout = experiment_spec()
        bad_holdout["holdout_accessed"] = True
        with self.assertRaisesRegex(ExperimentRegistryError, "holdout"):
            self.registry.register_experiment(bad_holdout, actor="test-suite")
        leaked = experiment_spec()
        leaked["target_draw_ids"] = ["26130", "26131"]
        with self.assertRaisesRegex(ExperimentRegistryError, "strictly after"):
            self.registry.register_experiment(leaked, actor="test-suite")

    def test_post_result_child_must_be_exploratory(self):
        parent_spec = experiment_spec(experiment_class="exploratory")
        parent = self.registry.register_experiment(parent_spec, actor="test-suite")
        parent_id = parent["experiment_id"]
        self.registry.start_trial(
            experiment_id=parent_id, attempt_id="parent-attempt",
            config=parent_spec["trial_plan"][0], actor="test-suite",
        )
        self.registry.finish_trial(
            experiment_id=parent_id, attempt_id="parent-attempt",
            terminal_status="succeeded", result_sha256=digest("parent-result"),
            actor="test-suite",
        )
        confirmatory_child = experiment_spec(parent=parent_id)
        with self.assertRaisesRegex(ExperimentRegistryError, "must be exploratory"):
            self.registry.register_experiment(confirmatory_child, actor="test-suite")
        exploratory_child = experiment_spec(
            experiment_class="exploratory", parent=parent_id, outcomes_observed=True
        )
        child = self.registry.register_experiment(exploratory_child, actor="test-suite")
        self.assertIn(child["experiment_id"], self.registry.snapshot()["experiments"])

    def test_verification_snapshot_binds_projection_and_event_chain_head(self):
        registered = self.register_confirmatory()
        self.registry.start_trial(
            experiment_id=registered["experiment_id"],
            attempt_id="verification-snapshot",
            config=experiment_spec()["trial_plan"][0],
            actor="test-suite",
        )
        with patch.object(
            self.registry, "_read_events", wraps=self.registry._read_events
        ) as read_events:
            snapshot = self.registry.verification_snapshot()
        self.assertEqual(read_events.call_count, 1)
        events = self.registry._read_events()
        self.assertEqual(snapshot["event_count"], len(events))
        self.assertEqual(
            snapshot["event_chain_head_sha256"], events[-1]["event_hash"]
        )
        self.assertIn(registered["experiment_id"], snapshot["experiments"])

    def test_verification_snapshot_exposes_start_and_terminal_event_identity(self):
        registered = self.register_confirmatory()
        started = self.registry.start_trial(
            experiment_id=registered["experiment_id"],
            attempt_id="terminal-identity",
            config=experiment_spec()["trial_plan"][0],
            actor="test-suite",
        )
        finished = self.registry.finish_trial(
            experiment_id=registered["experiment_id"],
            attempt_id="terminal-identity",
            terminal_status="succeeded",
            result_sha256=digest("terminal-result"),
            artifact_sha256=digest("terminal-artifact"),
            actor="test-suite",
        )
        snapshot = self.registry.verification_snapshot()
        attempt = snapshot["experiments"][registered["experiment_id"]]["attempts"]["terminal-identity"]
        self.assertEqual(attempt["started_event_id"], started["started_event_id"])
        self.assertEqual(attempt["finished_event_id"], finished["finished_event_id"])
        self.assertEqual(attempt["finished_event_hash"], finished["finished_event_hash"])
        self.assertEqual(attempt["event_count_at_terminal"], snapshot["event_count"])
        self.assertEqual(attempt["finished_event_hash"], snapshot["event_chain_head_sha256"])

    def test_verification_snapshot_rejects_tampered_event_chain(self):
        registered = self.register_confirmatory()
        self.registry.start_trial(
            experiment_id=registered["experiment_id"],
            attempt_id="verification-tamper",
            config=experiment_spec()["trial_plan"][0],
            actor="test-suite",
        )
        raw = self.registry.events_path.read_bytes()
        self.registry.events_path.write_bytes(
            raw.replace(b"trial_started", b"trial_corrupt", 1)
        )
        with self.assertRaisesRegex(ExperimentRegistryError, "hash chain failed"):
            self.registry.verification_snapshot()

    def test_event_hash_chain_detects_tampering(self):
        registered = self.register_confirmatory()
        self.registry.start_trial(
            experiment_id=registered["experiment_id"], attempt_id="tamper",
            config=experiment_spec()["trial_plan"][0], actor="test-suite",
        )
        raw = self.registry.events_path.read_bytes()
        self.registry.events_path.write_bytes(raw.replace(b"trial_started", b"trial_corrupt", 1))
        with self.assertRaisesRegex(ExperimentRegistryError, "hash chain failed"):
            self.registry.snapshot()


if __name__ == "__main__":
    unittest.main()
