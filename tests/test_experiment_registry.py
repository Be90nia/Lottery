import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import io
import zipfile
from pathlib import Path

from lottery.experiment_registry import (
    EVENT_SCHEMA,
    EXPERIMENT_SCHEMA,
    EXPERIMENT_SCHEMA_V2,
    ExperimentApprovalError,
    ExperimentRegistry,
    ExperimentRegistryError,
    _execution_binding_expectations,
    _validate_manifest_experiment_binding,
)
from lottery.execution_context import execution_context_from_env
from lottery.subset_model.artifact import canonicalize
from lottery.source_history import derive_attempt_inventory, verify_event_chain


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


def budgeted_experiment_spec():
    spec = experiment_spec(experiment_class="exploratory", outcomes_observed=True)
    spec["schema"] = EXPERIMENT_SCHEMA_V2
    spec["execution_budget"] = {
        "max_total_trial_starts": 1,
        "max_attempts_per_trial": 1,
        "counting_event": "trial_started",
        "count_imported_attempts": True,
        "retry_policy": "none",
    }
    return spec




def source_history_fixture(
    registry, experiment_id, spec, context, *,
    failure_code="runner_crash", snapshot_run_id=None, artifact_id=100,
    archive_marker="source", snapshot_branch=None,
):
    """Build a tiny immutable source ZIP + separate read-only reconciliation ZIP."""
    snapshot_run_id = snapshot_run_id or context["run_id"]
    source = {
        "repository": context["repository"],
        "repository_id": int(context["repository_id"]),
        "workflow_id": context["workflow_id"],
        "workflow_path": context["workflow_path"],
        "run_id": snapshot_run_id,
        "run_attempt": 1,
        "run_number": 1,
        "event": context["event_name"],
        "ref": f"refs/heads/{snapshot_branch}" if snapshot_branch else context["ref"],
        "sha": context["sha"],
        "run_url": f"https://github.com/{context['repository']}/actions/runs/{snapshot_run_id}",
    }
    registration_raw = registry._registration_path(experiment_id).read_bytes()
    lines = []
    previous = "0" * 64

    def append(body):
        nonlocal previous
        event_body = {**body, "prev_event_hash": previous}
        event_hash = hashlib.sha256(canonicalize(event_body)).hexdigest()
        lines.append(canonicalize({**event_body, "event_hash": event_hash}) + b"\n")
        previous = event_hash

    common = {
        "schema": EVENT_SCHEMA,
        "occurred_at_utc": "2026-12-01T00:00:00+00:00",
        "actor": "source-workflow",
        "experiment_id": experiment_id,
    }
    append({
        **common, "event_id": f"register:{experiment_id}",
        "event_type": "experiment_registered", "approval_sha256": None,
    })
    attempt_id = "source-attempt-001"
    config_sha = hashlib.sha256(canonicalize(spec["trial_plan"][0])).hexdigest()
    append({
        **common, "event_id": f"start:{attempt_id}", "event_type": "trial_started",
        "attempt_id": attempt_id, "config_sha256": config_sha,
        "execution_context": context, "approval_sha256": None,
    })
    append({
        **{**common, "occurred_at_utc": "2026-12-01T00:10:00+00:00"},
        "event_id": f"finish:{attempt_id}", "event_type": "trial_finished",
        "attempt_id": attempt_id, "terminal_status": "runner_error",
        "artifact_sha256": None, "result_sha256": None,
        "failure_code": failure_code, "execution_id": context["execution_id"],
    })
    events_raw = b"".join(lines)
    chain = verify_event_chain(events_raw)
    registry_identity = {
        "events_path": "events.jsonl",
        "events_sha256": chain["events_sha256"],
        "byte_length": len(events_raw),
        "event_count": chain["event_count"],
        "head_event_hash": chain["head_event_hash"],
    }
    registrations = [{"experiment_id": experiment_id, "spec_sha256": experiment_id}]
    primary_stream = io.BytesIO()
    with zipfile.ZipFile(primary_stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("experiment-registry/events.jsonl", events_raw)
        archive.writestr(
            f"experiment-registry/registrations/{experiment_id}.json", registration_raw
        )
        archive.writestr("snapshot-marker.txt", archive_marker.encode())
    primary_raw = primary_stream.getvalue()
    artifact_identity = {
        "artifact_id": artifact_id,
        "artifact_name": "source-registry",
        "zip_sha256": hashlib.sha256(primary_raw).hexdigest(),
        "byte_length": len(primary_raw),
    }
    report = {
        "schema": "lottery.experiment-execution-reconciliation/v1",
        "mode": "read_only",
        "repository": source["repository"],
        "repository_id": str(source["repository_id"]),
        "workflow_id": source["workflow_id"],
        "workflow_path": source["workflow_path"],
        "finding_count": 0,
        "registry_event_count": chain["event_count"],
        "registered_execution_attempt_count": 1,
        "findings": [],
    }
    report_raw = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    reconciliation_stream = io.BytesIO()
    with zipfile.ZipFile(reconciliation_stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("g3-execution-reconciliation.json", report_raw)
    reconciliation_raw = reconciliation_stream.getvalue()
    reconciliation_identity = {
        "artifact_id": artifact_id + 1,
        "artifact_name": "source-reconciliation",
        "zip_sha256": hashlib.sha256(reconciliation_raw).hexdigest(),
        "byte_length": len(reconciliation_raw),
        "report_path": "g3-execution-reconciliation.json",
        "report_sha256": hashlib.sha256(report_raw).hexdigest(),
        "report_byte_length": len(report_raw),
        "finding_count": 0,
        "registry_event_count": chain["event_count"],
        "registered_execution_attempt_count": 1,
        "mode": "read_only",
    }
    run_meta = {
        "id": source["run_id"], "run_attempt": source["run_attempt"],
        "run_number": source["run_number"], "workflow_id": source["workflow_id"],
        "path": source["workflow_path"], "event": source["event"],
        "head_branch": source["ref"].removeprefix("refs/heads/"),
        "head_sha": source["sha"], "status": "completed", "conclusion": "success",
        "repository_id": source["repository_id"], "html_url": source["run_url"],
    }
    def artifact_meta(item):
        return {
            "id": item["artifact_id"], "name": item["artifact_name"],
            "size_in_bytes": item["byte_length"], "digest": "sha256:" + item["zip_sha256"],
            "expired": False, "workflow_run_id": source["run_id"],
            "workflow_repository_id": source["repository_id"],
            "workflow_head_branch": run_meta["head_branch"],
            "workflow_head_sha": source["sha"],
        }
    primary_meta = artifact_meta(artifact_identity)
    reconciliation_meta = artifact_meta(reconciliation_identity)
    evaluator_job = {"id": 10, "name": "full-rolling-origin", "status": "completed", "conclusion": "success"}
    reconciliation_job = {"id": 11, "name": "reconcile", "status": "completed", "conclusion": "success"}
    metadata_body = {
        "run": run_meta, "primary_artifact": primary_meta,
        "reconciliation_artifact": reconciliation_meta,
        "evaluator_job": evaluator_job, "reconciliation_job": reconciliation_job,
    }
    github_verification = {
        "schema": "lottery.github-actions-source-verification/v1",
        "verifier_id": "lottery.github-actions-api-metadata/v1",
        **metadata_body,
        "metadata_sha256": hashlib.sha256(canonicalize(metadata_body)).hexdigest(),
    }
    identity = {
        "source_identity": source,
        "artifact_identity": artifact_identity,
        "reconciliation_identity": reconciliation_identity,
        "github_verification": github_verification,
        "registry_identity": registry_identity,
        "registration_inventory": registrations,
    }
    envelope = {
        "schema": "lottery.experiment-source-history-import/v1",
        **identity,
        "attempt_inventory": derive_attempt_inventory(events_raw),
        "source_registry_import_id": hashlib.sha256(canonicalize({key: value for key, value in identity.items() if key != "github_verification"})).hexdigest(),
    }
    return envelope, primary_raw, reconciliation_raw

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

    def test_registry_event_timestamps_must_be_explicit_utc(self):
        base = {
            "schema": EVENT_SCHEMA,
            "event_id": "register:timestamp-validation",
            "event_type": "experiment_registered",
            "occurred_at_utc": "2026-11-23T00:00:00+00:00",
            "actor": "test-suite",
            "experiment_id": digest("timestamp-validation-experiment"),
            "approval_sha256": None,
        }
        for timestamp in ("2026-11-23T00:00:00", "2026-11-23T01:00:00+01:00"):
            with self.subTest(timestamp=timestamp):
                event = {**base, "occurred_at_utc": timestamp}
                with self.assertRaisesRegex(ExperimentRegistryError, "must be explicitly UTC"):
                    self.registry._append_event_locked(event)
        self.registry._append_event_locked(base)
        self.assertEqual(len(self.registry._read_events()), 1)

    def test_event_replay_rejects_rehashed_non_utc_timestamp(self):
        event = {
            "schema": EVENT_SCHEMA,
            "event_id": "register:replay-timestamp-validation",
            "event_type": "experiment_registered",
            "occurred_at_utc": "2026-11-23T00:00:00+00:00",
            "actor": "test-suite",
            "experiment_id": digest("replay-timestamp-validation-experiment"),
            "approval_sha256": None,
        }
        self.registry._append_event_locked(event)
        persisted = json.loads(self.registry.events_path.read_text(encoding="utf-8"))
        persisted["occurred_at_utc"] = "2026-11-23T00:00:00"
        body = {key: value for key, value in persisted.items() if key != "event_hash"}
        persisted["event_hash"] = hashlib.sha256(canonicalize(body)).hexdigest()
        self.registry.events_path.write_bytes(canonicalize(persisted) + b"\n")
        with self.assertRaisesRegex(ExperimentRegistryError, "must be explicitly UTC"):
            self.registry._read_events()

    def test_event_replay_rejects_rehashed_unknown_fields(self):
        event = {
            "schema": EVENT_SCHEMA,
            "event_id": "register:replay-closed-schema",
            "event_type": "experiment_registered",
            "occurred_at_utc": "2026-11-23T00:00:00+00:00",
            "actor": "test-suite",
            "experiment_id": digest("replay-closed-schema-experiment"),
            "approval_sha256": None,
        }
        self.registry._append_event_locked(event)
        persisted = json.loads(self.registry.events_path.read_text(encoding="utf-8"))
        persisted["untrusted_extra"] = "rehashed but not part of the event contract"
        body = {key: value for key, value in persisted.items() if key != "event_hash"}
        persisted["event_hash"] = hashlib.sha256(canonicalize(body)).hexdigest()
        self.registry.events_path.write_bytes(canonicalize(persisted) + b"\n")
        with self.assertRaisesRegex(ExperimentRegistryError, "closed event schema"):
            self.registry._read_events()

    def test_event_replay_rejects_non_object_json_lines(self):
        self.registry.events_path.parent.mkdir(parents=True, exist_ok=True)
        self.registry.events_path.write_bytes(canonicalize(["not", "an", "event"]) + b"\n")
        with self.assertRaisesRegex(ExperimentRegistryError, "line 1 is invalid"):
            self.registry._read_events()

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

    def test_cp_registration_source_binding_is_closed_and_content_addressed(self):
        config = {
            "regularization_lambda": 1.0,
            "registration_schema": "lottery.cp-calibration-preregistration/v1",
            "registration_source_sha256": digest("cp-registration-source"),
            "approval_disposition_reason": "post-outcome exploratory registration",
            "legacy_parent_issue_url": "https://github.com/Be90nia/Lottery/issues/18",
            "legacy_child_registration_comment_url": "https://github.com/Be90nia/Lottery/issues/27#issuecomment-7184888699",
            "legacy_child_registration_comment_sha256": digest("child-registration-comment"),
            "parent_lineage_disposition": "append-only exploratory child",
        }
        experiment_id = digest("cp-experiment")
        attempt_id = "exec-" + digest("cp-execution")
        execution_id = digest("cp-execution")
        experiment = {
            "registration": {
                "spec": {
                    "experiment_class": "exploratory",
                    "trial_plan": [config],
                    "target_draw_ids": ["00001"],
                    "target_manifest_sha256": digest("target-manifest"),
                    "source_evidence_sha256": digest("cp-registration-source"),
                },
                "spec_sha256": digest("cp-spec"),
            }
        }
        attempt = {
            "approval_sha256": None,
            "config_sha256": hashlib.sha256(canonicalize(config)).hexdigest(),
            "execution_context": {"execution_id": execution_id},
        }
        binding = _execution_binding_expectations(
            experiment_id, experiment, attempt, attempt_id, execution_id,
        )
        self.assertEqual(
            binding["registration_schema"],
            "lottery.cp-calibration-preregistration/v1",
        )
        self.assertEqual(
            binding["registration_source_sha256"],
            digest("cp-registration-source"),
        )
        binding_fields = (
            "experiment_id", "spec_sha256", "approval_sha256",
            "approval_required", "approval_disposition",
            "approval_disposition_reason", "legacy_parent_issue_url",
            "legacy_child_registration_comment_url",
            "legacy_child_registration_comment_sha256",
            "parent_lineage_disposition", "experiment_class", "trial_id",
            "registry_attempt_id", "execution_id", "execution_context",
            "registration_schema", "registration_source_sha256",
        )
        manifest_binding = {
            "schema": "lottery.experiment-run-binding/v1",
            **{field: binding[field] for field in binding_fields},
        }
        manifest = {
            "experiment_id": experiment_id,
            "experiment_class": "exploratory",
        }
        _validate_manifest_experiment_binding(manifest_binding, manifest, binding)
        tampered_binding = dict(manifest_binding, unregistered_extension=True)
        with self.assertRaisesRegex(ExperimentRegistryError, "closed registry experiment binding"):
            _validate_manifest_experiment_binding(tampered_binding, manifest, binding)

        mismatched_config = dict(config, registration_source_sha256=digest("other-source"))
        mismatched_attempt = dict(
            attempt,
            config_sha256=hashlib.sha256(canonicalize(mismatched_config)).hexdigest(),
        )
        mismatched_experiment = {
            "registration": {
                "spec": dict(experiment["registration"]["spec"], trial_plan=[mismatched_config]),
                "spec_sha256": digest("cp-spec"),
            }
        }
        with self.assertRaisesRegex(ExperimentRegistryError, "registration source binding"):
            _execution_binding_expectations(
                experiment_id, mismatched_experiment, mismatched_attempt,
                attempt_id, execution_id,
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


    def test_v2_budget_is_consumed_by_failed_attempt_and_blocks_retry(self):
        spec = budgeted_experiment_spec()
        registered = self.registry.register_experiment(spec, actor="test-suite")
        experiment_id = registered["experiment_id"]
        config = spec["trial_plan"][0]
        self.registry.start_trial(
            experiment_id=experiment_id, attempt_id="budget-first",
            config=config, actor="test-suite",
        )
        self.registry.finish_trial(
            experiment_id=experiment_id, attempt_id="budget-first",
            terminal_status="runner_error", failure_code="runner_crash",
            actor="test-suite",
        )
        with self.assertRaisesRegex(ExperimentRegistryError, "execution budget exhausted"):
            self.registry.start_trial(
                experiment_id=experiment_id, attempt_id="budget-retry",
                config=config, actor="test-suite",
            )
        self.assertEqual(
            set(self.registry.snapshot()["experiments"][experiment_id]["attempts"]),
            {"budget-first"},
        )


    def test_v2_registration_budget_schema_is_revalidated_during_replay(self):
        spec = budgeted_experiment_spec()
        spec["execution_budget"]["max_total_trial_starts"] = True
        experiment_id = hashlib.sha256(canonicalize(spec)).hexdigest()
        registration = {
            "schema": "lottery.experiment-registration/v1",
            "experiment_id": experiment_id,
            "spec_sha256": experiment_id,
            "spec": spec,
            "approval_sha256": None,
        }
        path = self.registry._registration_path(experiment_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonicalize(registration))
        self.registry._append_event_locked({
            "schema": EVENT_SCHEMA,
            "event_id": f"register:{experiment_id}",
            "event_type": "experiment_registered",
            "occurred_at_utc": "2026-11-30T00:00:00+00:00",
            "actor": "test-suite",
            "experiment_id": experiment_id,
            "approval_sha256": None,
        })
        with self.assertRaisesRegex(ExperimentRegistryError, "positive integer"):
            self.registry.snapshot()


    def test_v2_budget_is_enforced_during_event_replay(self):
        spec = budgeted_experiment_spec()
        registered = self.registry.register_experiment(spec, actor="test-suite")
        experiment_id = registered["experiment_id"]
        config_hash = digest(canonicalize(spec["trial_plan"][0]).decode("utf-8"))
        for attempt_id in ("replay-first", "replay-overrun"):
            self.registry._append_event_locked({
                "schema": EVENT_SCHEMA,
                "event_id": digest(f"{experiment_id}:{attempt_id}:start"),
                "event_type": "trial_started",
                "occurred_at_utc": "2026-11-30T00:00:00+00:00",
                "actor": "test-suite",
                "experiment_id": experiment_id,
                "attempt_id": attempt_id,
                "config_sha256": config_hash,
                "execution_context": None,
                "approval_sha256": None,
            })
        with self.assertRaisesRegex(ExperimentRegistryError, "execution budget exhausted"):
            self.registry.snapshot()


    def test_v2_budget_counts_historical_imports_and_preserves_idempotent_resume(self):
        spec = budgeted_experiment_spec()
        registered = self.registry.register_experiment(spec, actor="test-suite")
        experiment_id = registered["experiment_id"]
        config = spec["trial_plan"][0]
        context = execution_context()

        source_metadata = {
            "source_run_url": context["run_url"],
            "source_started_at_utc": "2026-11-29T01:00:00+00:00",
            "source_completed_at_utc": "2026-11-29T01:10:00+00:00",
            "source_artifact_id": 12345,
            "source_artifact_zip_sha256": digest("import-zip"),
            "source_manifest_sha256": digest("import-manifest"),
            "source_model_artifacts_sha256": digest("import-artifacts"),
            "source_evidence_sha256": digest("import-evidence"),
            "scientific_result_status": "complete_exploratory",
            "confirmatory_eligible": False,
        }

        def verifier(metadata, execution):
            return {
                "schema": "lottery.github-actions-verification/v1",
                "verifier_id": "test-github-verifier",
                "verified": True,
                "source_metadata_sha256": hashlib.sha256(canonicalize(metadata)).hexdigest(),
                "artifact_zip_sha256": metadata["source_artifact_zip_sha256"],
                "source_evidence_sha256": metadata["source_evidence_sha256"],
                "verified_at_utc": "2026-11-30T00:00:00+00:00",
            }

        kwargs = {
            "experiment_id": experiment_id,
            "config": config,
            "actor": "test-suite",
            "execution_context": context,
            "source_metadata": source_metadata,
            "metadata_verifier": verifier,
            "expected_repository": "Be90nia/Lottery",
            "expected_repository_id": "1461523125",
            "expected_workflow_id": 423307604,
            "expected_workflow_path": ".github/workflows/subset-research.yml",
        }
        imported = self.registry.import_completed_trial(
            attempt_id="imported-first", **kwargs,
        )
        self.assertEqual(imported["status"], "completed_uncommitted")
        resumed = self.registry.import_completed_trial(
            attempt_id="imported-first", **kwargs,
        )
        self.assertEqual(resumed["attempt_id"], "imported-first")
        with self.assertRaisesRegex(ExperimentRegistryError, "execution budget exhausted"):
            self.registry.import_completed_trial(
                attempt_id="imported-second",
                execution_context=execution_context(attempt="2"),
                **{key: value for key, value in kwargs.items() if key != "execution_context"},
            )
        self.assertEqual(
            set(self.registry.snapshot()["experiments"][experiment_id]["attempts"]),
            {"imported-first"},
        )


    def test_v2_budget_rejects_boolean_limits_and_unbounded_no_retry_policy(self):
        invalid = budgeted_experiment_spec()
        invalid["execution_budget"]["max_total_trial_starts"] = True
        with self.assertRaisesRegex(ExperimentRegistryError, "positive integer"):
            self.registry.register_experiment(invalid, actor="test-suite")
        invalid = budgeted_experiment_spec()
        invalid["execution_budget"]["max_total_trial_starts"] = 2
        with self.assertRaisesRegex(ExperimentRegistryError, "retry_policy=none"):
            self.registry.register_experiment(invalid, actor="test-suite")

    def test_v1_registration_keeps_legacy_unbudgeted_retry_semantics(self):
        spec = experiment_spec(experiment_class="exploratory")
        registered = self.registry.register_experiment(spec, actor="test-suite")
        config = spec["trial_plan"][0]
        for attempt_id in ("legacy-one", "legacy-two"):
            self.registry.start_trial(
                experiment_id=registered["experiment_id"], attempt_id=attempt_id,
                config=config, actor="test-suite",
            )
            self.registry.finish_trial(
                experiment_id=registered["experiment_id"], attempt_id=attempt_id,
                terminal_status="runner_error", failure_code="test_failure",
                actor="test-suite",
            )
        self.assertEqual(
            len(self.registry.snapshot()["experiments"][registered["experiment_id"]]["attempts"]),
            2,
        )


    def test_source_history_import_is_append_only_idempotent_and_consumes_budget(self):
        spec = budgeted_experiment_spec()
        registered = self.registry.register_experiment(spec, actor="test-suite")
        context = execution_context()
        envelope, source_zip, reconciliation_zip = source_history_fixture(
            self.registry, registered["experiment_id"], spec, context,
        )
        from unittest.mock import patch
        from lottery import experiment_registry as registry_module
        with patch.object(
            registry_module, "verify_source_archive",
            wraps=registry_module.verify_source_archive,
        ) as replay_verifier:
            with patch.object(
                registry_module, "verify_zip_bytes",
                wraps=registry_module.verify_zip_bytes,
            ) as registry_zip_verifier:
                receipt = self.registry.import_source_history(
                    envelope=envelope, source_archive=source_zip,
                    reconciliation_archive=reconciliation_zip, actor="test-suite",
                )
        self.assertGreaterEqual(len(replay_verifier.call_args_list), 3)
        self.assertTrue(all(
            call.kwargs.get("max_uncompressed_bytes")
            == registry_module.SOURCE_HISTORY_MAX_UNCOMPRESSED_BYTES
            for call in replay_verifier.call_args_list
        ), "import entry, append preflight, and registry replay must all use the dedicated bounded source-history ZIP ceiling")
        self.assertGreaterEqual(len(registry_zip_verifier.call_args_list), 2)
        self.assertTrue(all(
            call.kwargs.get("max_uncompressed_bytes")
            == registry_module.SOURCE_HISTORY_MAX_UNCOMPRESSED_BYTES
            for call in registry_zip_verifier.call_args_list
        ), "source snapshot and append-only prior-snapshot replay must use the dedicated bounded ZIP ceiling")
        self.assertEqual(receipt["newly_imported_attempt_count"], 1)
        self.assertEqual(receipt["deduplicated_attempt_count"], 0)
        snapshot = self.registry.snapshot()
        attempt = snapshot["experiments"][registered["experiment_id"]]["attempts"]["source-attempt-001"]
        self.assertEqual(attempt["status"], "runner_error")
        self.assertTrue(attempt["imported_history"])
        self.assertEqual(snapshot["event_count"], 2)

        resumed = self.registry.import_source_history(
            envelope=envelope, source_archive=source_zip,
            reconciliation_archive=reconciliation_zip, actor="test-suite",
        )
        self.assertEqual(resumed["source_registry_import_id"], receipt["source_registry_import_id"])
        self.assertEqual(self.registry.snapshot()["event_count"], 2)
        with self.assertRaisesRegex(ExperimentRegistryError, "execution budget exhausted"):
            self.registry.start_trial(
                experiment_id=registered["experiment_id"],
                attempt_id="budget-after-import",
                config=spec["trial_plan"][1], actor="test-suite",
            )

    def test_source_history_semantically_deduplicates_same_attempt_in_later_snapshot(self):
        spec = experiment_spec(experiment_class="exploratory", outcomes_observed=True)
        registered = self.registry.register_experiment(spec, actor="test-suite")
        context = execution_context()
        first, first_zip, first_recon = source_history_fixture(
            self.registry, registered["experiment_id"], spec, context,
            snapshot_run_id=context["run_id"], artifact_id=200, archive_marker="snapshot-one",
        )
        second, second_zip, second_recon = source_history_fixture(
            self.registry, registered["experiment_id"], spec, context,
            snapshot_run_id=context["run_id"] + 1, artifact_id=201, archive_marker="snapshot-two",
        )
        first_receipt = self.registry.import_source_history(
            envelope=first, source_archive=first_zip,
            reconciliation_archive=first_recon, actor="test-suite",
        )
        from unittest.mock import patch
        from lottery import experiment_registry as registry_module
        with patch.object(
            registry_module, "verify_zip_bytes",
            wraps=registry_module.verify_zip_bytes,
        ) as prior_snapshot_verifier:
            second_receipt = self.registry.import_source_history(
                envelope=second, source_archive=second_zip,
                reconciliation_archive=second_recon, actor="test-suite",
            )
        self.assertGreaterEqual(len(prior_snapshot_verifier.call_args_list), 2)
        self.assertTrue(all(
            call.kwargs.get("max_uncompressed_bytes")
            == registry_module.SOURCE_HISTORY_MAX_UNCOMPRESSED_BYTES
            for call in prior_snapshot_verifier.call_args_list
        ), "both current and prior same-lineage snapshots must use the dedicated bounded ZIP ceiling")
        self.assertEqual(first_receipt["newly_imported_attempt_count"], 1)
        self.assertEqual(second_receipt["newly_imported_attempt_count"], 0)
        self.assertEqual(second_receipt["deduplicated_attempt_count"], 1)
        snapshot = self.registry.snapshot()
        self.assertEqual(
            len(snapshot["experiments"][registered["experiment_id"]]["attempts"]), 1
        )
        self.assertEqual(len(snapshot["imported_histories"]), 2)

    def test_source_history_conflicting_duplicate_fails_before_ledger_append(self):
        spec = experiment_spec(experiment_class="exploratory", outcomes_observed=True)
        registered = self.registry.register_experiment(spec, actor="test-suite")
        context = execution_context()
        first, first_zip, first_recon = source_history_fixture(
            self.registry, registered["experiment_id"], spec, context,
            failure_code="runner_crash", snapshot_run_id=context["run_id"],
            artifact_id=300, archive_marker="original",
        )
        self.registry.import_source_history(
            envelope=first, source_archive=first_zip,
            reconciliation_archive=first_recon, actor="test-suite",
        )
        conflict, conflict_zip, conflict_recon = source_history_fixture(
            self.registry, registered["experiment_id"], spec, context,
            failure_code="different_failure", snapshot_run_id=context["run_id"] + 1,
            artifact_id=301, archive_marker="conflict",
            snapshot_branch="feat/other-source-snapshot",
        )
        with self.assertRaisesRegex(ExperimentRegistryError, "conflicts with existing immutable history"):
            self.registry.import_source_history(
                envelope=conflict, source_archive=conflict_zip,
                reconciliation_archive=conflict_recon, actor="test-suite",
            )
        self.assertEqual(self.registry.snapshot()["event_count"], 2)
        self.assertEqual(
            self.registry.snapshot()["experiments"][registered["experiment_id"]]["attempts"]["source-attempt-001"]["failure_code"],
            "runner_crash",
        )


    def test_v2_budget_allows_only_one_concurrent_distinct_attempt_start(self):
        spec = budgeted_experiment_spec()
        registered = self.registry.register_experiment(spec, actor="test-suite")
        experiment_id = registered["experiment_id"]
        registry_root = Path(self.temp.name) / "experiments"
        gate = Path(self.temp.name) / "release-workers"
        worker_code = r"""
import json
import sys
import time
from pathlib import Path
from lottery.experiment_registry import ExperimentRegistry, ExperimentRegistryError

root, experiment_id, attempt_id, gate, ready = sys.argv[1:]
ready_path = Path(ready)
ready_path.write_text("ready", encoding="utf-8")
deadline = time.monotonic() + 15
while not Path(gate).exists():
    if time.monotonic() >= deadline:
        raise SystemExit("barrier timeout")
    time.sleep(0.01)
registry = ExperimentRegistry(Path(root))
try:
    result = registry.start_trial(
        experiment_id=experiment_id,
        attempt_id=attempt_id,
        config={"regularization_lambda": 1.0, "optimizer": "lbfgs"},
        actor="concurrent-budget-test",
    )
    print(json.dumps({"status": "started", "attempt_id": result["attempt_id"]}))
except ExperimentRegistryError as exc:
    print(json.dumps({"status": "rejected", "error": str(exc)}))
"""
        workers = []
        try:
            for attempt_id in ("concurrent-a", "concurrent-b"):
                ready = Path(self.temp.name) / (attempt_id + ".ready")
                workers.append(subprocess.Popen(
                    [
                        sys.executable, "-c", worker_code,
                        str(registry_root), experiment_id, attempt_id,
                        str(gate), str(ready),
                    ],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True,
                ))
            deadline = time.monotonic() + 15
            ready_paths = [
                Path(self.temp.name) / "concurrent-a.ready",
                Path(self.temp.name) / "concurrent-b.ready",
            ]
            while not all(path.exists() for path in ready_paths):
                if time.monotonic() >= deadline:
                    self.fail("concurrent registry workers did not reach the start barrier")
                time.sleep(0.01)
            gate.touch()
            results = []
            for worker in workers:
                stdout, stderr = worker.communicate(timeout=30)
                self.assertEqual(worker.returncode, 0, stderr)
                results.append(json.loads(stdout.strip()))
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait()

        self.assertEqual(
            sorted(item["status"] for item in results),
            ["rejected", "started"],
        )
        rejected = next(item for item in results if item["status"] == "rejected")
        self.assertIn("execution budget exhausted", rejected["error"])
        snapshot = self.registry.snapshot()
        attempts = snapshot["experiments"][experiment_id]["attempts"]
        self.assertEqual(len(attempts), 1)
        self.assertEqual(
            set(attempts),
            {next(item["attempt_id"] for item in results if item["status"] == "started")},
        )
        self.assertEqual(
            sum(event["event_type"] == "trial_started"
                for event in self.registry._read_events()),
            1,
        )


if __name__ == "__main__":
    unittest.main()
