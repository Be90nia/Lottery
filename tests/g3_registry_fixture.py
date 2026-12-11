"""Shared real LOT-064/LOT-065 evidence fixture for G3 readiness tests."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from lottery.execution_context import execution_context_from_env
from lottery.experiment_registry import (
    EXPERIMENT_SCHEMA_V2, ExperimentRegistry, lot055_preregistration_projection,
)
from lottery.storage import FileSystemObjectStore
from lottery.subset_model.artifact import canonicalize


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _execution_context() -> dict[str, Any]:
    repository = "Be90nia/Lottery"
    workflow_path = ".github/workflows/subset-research.yml"
    commit = "a" * 40
    env = {
        "GITHUB_REPOSITORY": repository,
        "GITHUB_REPOSITORY_ID": "1461523125",
        "LOTTERY_WORKFLOW_ID": "423307604",
        "GITHUB_WORKFLOW_REF": f"{repository}/{workflow_path}@refs/heads/g3-fixture",
        "GITHUB_RUN_ID": "45130000000",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_JOB": "run-evaluation",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/g3-fixture",
        "GITHUB_SHA": commit,
        "GITHUB_ACTOR": "g3-fixture",
    }
    return execution_context_from_env(
        env,
        checked_out_sha=commit,
        expected_repository=repository,
        expected_repository_id="1461523125",
        expected_workflow_id=423307604,
        expected_workflow_path=workflow_path,
    )


def bind_g3_fixture(
    root: Path,
    *,
    preregistration: dict[str, Any],
    run_manifest: dict[str, Any],
    run_manifest_path: Path,
    ledger_raw: bytes,
    model_artifacts_raw: bytes,
    ledger_path: Path,
    model_artifacts_path: Path,
) -> tuple[bytes, dict[str, Any]]:
    """Create actual registry, execution, receipt, and durable-store evidence."""
    root.mkdir(parents=True, exist_ok=True)
    provenance_path = root / "model-artifact-provenance.jsonl"

    config = {"fixture": "g3-readiness-contract"}
    snapshot_paths = list(root.glob("*canonical-snapshot.jsonl"))
    if len(snapshot_paths) != 1:
        raise AssertionError("fixture requires exactly one frozen canonical snapshot")
    snapshot_rows = [
        json.loads(line) for line in snapshot_paths[0].read_bytes().splitlines()
    ]
    if len(snapshot_rows) != 2949:
        raise AssertionError("fixture canonical snapshot row count changed")
    target_draw_ids = [row["draw_id"] for row in snapshot_rows[300:]]
    training_cutoff_draw_id = snapshot_rows[299]["draw_id"]
    spec = {
        "schema": "lottery.experiment-preregistration/v1",
        "experiment_name": "g3-readiness-fixture",
        "experiment_class": "confirmatory",
        "parent_experiment_id": None,
        "hypothesis": "fixture validates evidence binding, not model performance",
        "model_family": "complete_subset_exponential",
        "population_key": "pooled_equipment_blind",
        "zone": "joint",
        "training_snapshot_sha256": preregistration["snapshot_sha256"],
        "training_cutoff_draw_id": training_cutoff_draw_id,
        "target_draw_ids": target_draw_ids,
        "target_manifest_sha256": preregistration["target_manifest_sha256"],
        "source_evidence_sha256": _sha(b"g3-fixture-source-evidence"),
        "feature_schema_sha256": _sha(b"g3-fixture-feature-schema"),
        "trial_plan": [config],
        "primary_metric": "exact_set_nll",
        "multiplicity_family": list(preregistration["multiplicity_family"]),
        "bootstrap_replicates": 1000,
        "block_length": 50,
        "seed_commitment_sha256": _sha(b"g3-fixture-seed-commitment"),
        "holdout_accessed": False,
        "outcomes_observed": False,
        "population_claim": "pooled",
        "population_evidence_sha256": None,
    }
    if preregistration.get("schema") == "lottery.g3-preregistration/v2":
        protocol = preregistration
        spec["schema"] = EXPERIMENT_SCHEMA_V2
        spec["seed_commitment_sha256"] = _sha(
            canonicalize(protocol["bootstrap_seeds_by_zone_and_comparison"])
        )
        spec["lot055_protocol"] = {
            "schema": "lottery.lot055-confirmatory-protocol/v1",
            "protocol_id": protocol["protocol_id"],
            "snapshot_sha256": protocol["snapshot_sha256"],
            "target_manifest_sha256": protocol["target_manifest_sha256"],
            "model_ids": dict(protocol["model_ids"]),
            "bootstrap_replicates": protocol["bootstrap_replicates"],
            "block_length": protocol["block_length"],
            "bootstrap_seed": protocol["bootstrap_seed"],
            "bootstrap_seeds_by_zone": dict(protocol["bootstrap_seeds_by_zone"]),
            "bootstrap_seeds_by_zone_and_comparison": {
                zone: dict(values)
                for zone, values in protocol["bootstrap_seeds_by_zone_and_comparison"].items()
            },
            "multiplicity_family": list(protocol["multiplicity_family"]),
            "alpha": protocol["alpha"],
            "calibration_method": protocol["calibration_method"],
            "calibration_tolerance": protocol["calibration_tolerance"],
            "holdout_accessed": protocol["holdout_accessed"],
            "outcomes_observed_at_registration": protocol["outcomes_observed_at_registration"],
        }

    registry_root = root / "experiment-registry"
    registry = ExperimentRegistry(registry_root)
    experiment_id = _sha(canonicalize(spec))
    approval = {
        "experiment_id": experiment_id,
        "spec_sha256": experiment_id,
        "approver_id": "fixture-protected-reviewer",
        "issued_at_utc": "2026-12-11T00:00:00+00:00",
        "signature": "fixture-only-signature",
    }
    registered = registry.register_experiment(
        spec,
        actor="g3-fixture",
        approval=approval,
        approval_verifier=lambda value, expected: (
            value.get("experiment_id") == expected["experiment_id"]
            and value.get("spec_sha256") == expected["spec_sha256"]
            and expected.get("policy") == "LOT-064-confirmatory-v1"
        ),
    )
    if spec["schema"] == EXPERIMENT_SCHEMA_V2:
        projection = lot055_preregistration_projection(spec, experiment_id)
        preregistration.clear()
        preregistration.update(projection)
        run_manifest["experiment_id"] = experiment_id
    context = _execution_context()
    attempt_id = "g3-fixture-attempt-1"
    started = registry.start_trial(
        experiment_id=experiment_id,
        attempt_id=attempt_id,
        config=config,
        actor="g3-fixture",
        execution_context=context,
        expected_repository="Be90nia/Lottery",
        expected_repository_id="1461523125",
        expected_workflow_id=423307604,
        expected_workflow_path=".github/workflows/subset-research.yml",
    )
    execution_id = started["execution_id"]
    trial_id = started["trial_id"]
    artifact_ids = []
    seen_artifact_ids: set[str] = set()
    for line_number, line in enumerate(model_artifacts_raw.splitlines(), 1):
        artifact = json.loads(line)
        artifact_id = artifact.get("artifact_id")
        if not isinstance(artifact_id, str) or artifact_id in seen_artifact_ids:
            raise AssertionError(f"fixture artifact ID missing or duplicated at line {line_number}")
        artifact_ids.append(artifact_id)
        seen_artifact_ids.add(artifact_id)
    provenance_raw = b"\n".join(
        canonicalize({
            "schema": "lottery.model-artifact-provenance/v1",
            "artifact_id": artifact_id,
            "experiment_id": experiment_id,
            "trial_id": trial_id,
            "attempt_id": attempt_id,
            "execution_id": execution_id,
            "evaluation_run_id": run_manifest["run_id"],
        })
        for artifact_id in artifact_ids
    ) + b"\n"
    provenance_path.write_bytes(provenance_raw)
    run_manifest["model_artifact_provenance_count"] = len(artifact_ids)

    run_manifest["experiment_binding"] = {
        "schema": "lottery.experiment-run-binding/v1",
        "experiment_id": experiment_id,
        "spec_sha256": experiment_id,
        "trial_id": trial_id,
        "registry_attempt_id": attempt_id,
        "execution_id": execution_id,
        "approval_sha256": registered["approval_sha256"],
        "execution_context": context,
    }
    run_manifest.setdefault("output_files", {})["model-artifact-provenance.jsonl"] = {
        "sha256": _sha(provenance_raw),
        "bytes": len(provenance_raw),
    }

    durable_root = root / "durable-store"
    store = FileSystemObjectStore(durable_root)
    output_bytes = {
        "run_manifest.json": b"",  # filled after the manifest digest is frozen below
        "target-score-ledger.jsonl": ledger_raw,
        "model-artifacts.jsonl": model_artifacts_raw,
        "model-artifact-provenance.jsonl": provenance_raw,
    }
    # Storage receipt bundle does not include its own bytes or the registry receipt.
    # First stage the three non-manifest outputs; then freeze and stage the manifest.
    receipts = []
    for filename in (
        "target-score-ledger.jsonl",
        "model-artifacts.jsonl",
        "model-artifact-provenance.jsonl",
    ):
        raw = output_bytes[filename]
        operation_id = hashlib.sha256(
            f"{execution_id}:{filename}".encode("utf-8")
        ).hexdigest()
        store.stage(
            idempotency_key=f"{execution_id}:{filename}",
            content=raw,
            media_type="application/octet-stream",
            schema_version="g3-fixture/v1",
            producer_commit="a" * 40,
            producer_runtime="python-fixture",
        )
        store.validate(
            operation_id=operation_id,
            validator=lambda value: isinstance(value, bytes),
            validator_id="g3-fixture-bytes/v1",
        )
        commit = store.commit(operation_id=operation_id)
        receipts.append({
            "filename": filename,
            "operation_id": operation_id,
            "content_sha256": _sha(raw),
            "byte_length": len(raw),
            "commit_receipt_sha256": _sha(canonicalize(commit)),
        })

    # The manifest binds exact non-manifest outputs and execution identity.
    body = {key: value for key, value in run_manifest.items() if key != "manifest_sha256"}
    run_manifest["manifest_sha256"] = "sha256:" + _sha(canonicalize(body))
    run_manifest_raw = canonicalize(run_manifest) + b"\n"
    run_manifest_path.write_bytes(run_manifest_raw)
    manifest_operation_id = hashlib.sha256(
        f"{execution_id}:run_manifest.json".encode("utf-8")
    ).hexdigest()
    store.stage(
        idempotency_key=f"{execution_id}:run_manifest.json",
        content=run_manifest_raw,
        media_type="application/json",
        schema_version="lot-055-run-manifest-v1",
        producer_commit="a" * 40,
        producer_runtime="python-fixture",
    )
    store.validate(
        operation_id=manifest_operation_id,
        validator=lambda value: value.endswith(b"\n"),
        validator_id="g3-fixture-manifest/v1",
    )
    manifest_commit = store.commit(operation_id=manifest_operation_id)
    receipts.append({
        "filename": "run_manifest.json",
        "operation_id": manifest_operation_id,
        "content_sha256": _sha(run_manifest_raw),
        "byte_length": len(run_manifest_raw),
        "commit_receipt_sha256": _sha(canonicalize(manifest_commit)),
    })

    storage_bundle = {
        "schema": "lottery.storage-commit-receipts/v1",
        "experiment_id": experiment_id,
        "trial_id": trial_id,
        "attempt_id": attempt_id,
        "execution_id": execution_id,
        "store_root": "durable-store",
        "receipts": receipts,
    }
    storage_raw = canonicalize(storage_bundle) + b"\n"
    (root / "storage-commit-receipts.json").write_bytes(storage_raw)
    storage_digest = _sha(storage_raw)
    registry.finish_trial(
        experiment_id=experiment_id,
        attempt_id=attempt_id,
        terminal_status="succeeded",
        result_sha256=_sha(run_manifest_raw),
        artifact_sha256=_sha(model_artifacts_raw),
        execution_id=execution_id,
        storage_commit_receipts_sha256=storage_digest,
        actor="g3-fixture",
    )
    snapshot = registry.verification_snapshot()
    registry_receipt = {
        "schema": "lottery.experiment-run-receipt/v1",
        "experiment_id": experiment_id,
        "spec_sha256": experiment_id,
        "approval_sha256": registered["approval_sha256"],
        "trial_id": trial_id,
        "attempt_id": attempt_id,
        "execution_id": execution_id,
        "evaluation_run_id": run_manifest["run_id"],
        "run_manifest_sha256": _sha(run_manifest_raw),
        "model_artifacts_sha256": _sha(model_artifacts_raw),
        "event_count": snapshot["event_count"],
        "event_chain_head_sha256": snapshot["event_chain_head_sha256"],
        "terminal_status": "succeeded",
        "storage_commit_receipts_sha256": storage_digest,
    }
    registry_receipt_raw = canonicalize(registry_receipt) + b"\n"
    (root / "registry-run-receipt.json").write_bytes(registry_receipt_raw)

    binding = {
        "schema": "lottery.g3-registry-binding/v1",
        "status": "VERIFIED",
        "registry_experiment_id": experiment_id,
        "trial_id": trial_id,
        "attempt_id": attempt_id,
        "execution_id": execution_id,
        "approval_sha256": registered["approval_sha256"],
        "registry_event_count": snapshot["event_count"],
        "event_chain_head_sha256": snapshot["event_chain_head_sha256"],
        "registry_run_receipt_sha256": _sha(registry_receipt_raw),
        "artifact_provenance_sha256": _sha(provenance_raw),
        "storage_commit_receipts_sha256": storage_digest,
        "storage_commit_count": 4,
    }
    return run_manifest_raw, binding
