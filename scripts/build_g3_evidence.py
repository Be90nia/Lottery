"""Build typed G3 evidence documents from immutable LOT-055 run outputs.

This adapter never invents a preregistration or calibration result. It requires
an explicit registration record and, when absent, emits a BLOCKED calibration
document instead of fabricating target-level diagnostics.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from lottery.execution_context import ExecutionContextError, validate_execution_context
from lottery.experiment_registry import (
    EXPERIMENT_SCHEMA, EXPERIMENT_SCHEMA_V2,
    ExperimentRegistry, ExperimentRegistryError,
)
from lottery.storage import FileSystemObjectStore, StorageError
from lottery.subset_model.artifact import canonicalize
from lottery.subset_model.exponential import ExponentialFamily
from lottery.subset_model.uniform import build_uniform_feature_table
from lottery.readiness_receipts import _g3_moving_block_bootstrap

EXPECTED_SNAPSHOT_SHA256 = "9f4cc51b76fd258dd056e0b86f675192d3d9a41c2901f771cab778c65ec2b6aa"
EXPECTED_ROWS = 2949
MIN_TRAIN = 300
TARGET_COUNT = EXPECTED_ROWS - MIN_TRAIN
MODEL_IDS = {
    "candidate": "exponential_family",
    "uniform": "uniform",
    "expanding": "expanding",
    "ewma": "ewma",
}
ZONES = ("front", "back")
COMPARATORS = ("uniform", "expanding", "ewma")
BOOTSTRAP_METHOD = "holm-step-down-one-sided-centered-moving-block-bootstrap"


class G3EvidenceBuildError(ValueError):
    """Raised when immutable run inputs cannot safely be adapted into G3 evidence."""


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _verify_historical_artifact(raw: bytes) -> dict[str, Any]:
    """Verify content-addressed v1 artifact bytes without rewriting its historical schema."""
    artifact = _strict_json(raw, "historical model artifact")
    artifact_id = artifact.get("artifact_id")
    model_config = artifact.get("model_configuration")
    feature_schema = artifact.get("feature_schema")
    if (
        artifact.get("schema_version") != 1
        or artifact.get("artifact_schema") != "lottery.subset-probability-model/v1"
        or artifact.get("artifact_type") != "fitted_model"
        or not isinstance(artifact_id, str)
        or not artifact_id.startswith("sha256:")
        or not isinstance(model_config, dict)
        or not isinstance(feature_schema, dict)
    ):
        raise G3EvidenceBuildError("historical model artifact schema/identity invalid")
    body = {key: value for key, value in artifact.items() if key != "artifact_id"}
    if artifact_id != "sha256:" + _sha256(canonicalize(body)):
        raise G3EvidenceBuildError("historical model artifact content digest mismatch")
    if artifact.get("model_configuration_hash") != "sha256:" + _sha256(canonicalize(model_config)):
        raise G3EvidenceBuildError("historical model configuration digest mismatch")
    if artifact.get("feature_schema_hash") != "sha256:" + _sha256(canonicalize(feature_schema)):
        raise G3EvidenceBuildError("historical feature schema digest mismatch")
    if (
        model_config.get("model_family") != artifact.get("model_family")
        or model_config.get("zone") != artifact.get("zone")
        or model_config.get("population_size") != artifact.get("population_size")
        or model_config.get("selection_size") != artifact.get("selection_size")
    ):
        raise G3EvidenceBuildError("historical artifact model configuration identity mismatch")
    return artifact


def _strict_json(raw: bytes, label: str) -> dict[str, Any]:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise G3EvidenceBuildError(f"{label}: duplicate JSON key {key}")
            result[key] = value
        return result
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise G3EvidenceBuildError(f"{label}: invalid JSON") from exc
    if not isinstance(value, dict):
        raise G3EvidenceBuildError(f"{label}: expected JSON object")
    return value


def _read_snapshot(path: Path, expected_sha256: str) -> tuple[bytes, list[dict[str, Any]]]:
    raw = path.read_bytes()
    if _sha256(raw) != expected_sha256:
        raise G3EvidenceBuildError("frozen snapshot SHA-256 mismatch")
    try:
        rows = [_strict_json(line, f"snapshot line {index}") for index, line in enumerate(raw.splitlines(), 1)]
    except G3EvidenceBuildError:
        raise
    if len(rows) != EXPECTED_ROWS:
        raise G3EvidenceBuildError("frozen snapshot row count mismatch")
    required = {"draw_id", "draw_date", "front_numbers", "back_numbers"}
    ids, dates = [], []
    for index, row in enumerate(rows):
        if not required <= set(row):
            raise G3EvidenceBuildError(f"snapshot row {index} is missing required draw fields")
        draw_id, draw_date = row["draw_id"], row["draw_date"]
        if not isinstance(draw_id, str) or len(draw_id) != 5 or not draw_id.isdigit():
            raise G3EvidenceBuildError(f"snapshot row {index} has invalid draw ID")
        if not isinstance(draw_date, str) or len(draw_date) != 10:
            raise G3EvidenceBuildError(f"snapshot row {index} has invalid draw date")
        ids.append(draw_id)
        dates.append(draw_date)
        for field, population, picks in (("front_numbers", 35, 5), ("back_numbers", 12, 2)):
            values = row[field]
            if (not isinstance(values, list) or len(values) != picks
                    or any(type(value) is not int or not 1 <= value <= population for value in values)
                    or len(set(values)) != picks or values != sorted(values)):
                raise G3EvidenceBuildError(f"snapshot row {index} has invalid {field}")
    if ids != sorted(set(ids)) or dates != sorted(set(dates)):
        raise G3EvidenceBuildError("snapshot source order is not strictly chronological")
    if ids[300] != "09054" or ids[-1] != "26131":
        raise G3EvidenceBuildError("frozen target boundaries differ from LOT-055 preregistration")
    return raw, rows


def _bootstrap(values: list[float], seed: int) -> tuple[float, float, float]:
    return _g3_moving_block_bootstrap(tuple(values), seed)


def _holm(p_values: dict[str, float]) -> dict[str, float]:
    ordered = sorted(p_values.items(), key=lambda item: item[1])
    adjusted, running = {}, 0.0
    for rank, (hypothesis, p_value) in enumerate(ordered):
        running = max(running, min(1.0, (len(ordered) - rank) * p_value))
        adjusted[hypothesis] = running
    return adjusted


def _legacy_label_digest(run_manifest: dict[str, Any]) -> str:
    """Return the digest of the historical display label, never a registry ID."""
    label = run_manifest.get("experiment_id")
    if not isinstance(label, str) or not label:
        raise G3EvidenceBuildError("run manifest lacks its historical experiment label")
    return _sha256(label.encode("utf-8"))


def _lot055_preregistration_projection(experiment_id: str, protocol: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "lottery.g3-preregistration/v1",
        "protocol_id": protocol["protocol_id"],
        "experiment_id": experiment_id,
        "experiment_class": protocol["experiment_class"],
        "outcomes_observed_at_registration": protocol["outcomes_observed_at_registration"],
        "snapshot_sha256": protocol["snapshot_sha256"],
        "target_manifest_sha256": protocol["target_manifest_sha256"],
        "model_ids": protocol["model_ids"],
        "bootstrap_replicates": protocol["bootstrap_replicates"],
        "block_length": protocol["block_length"],
        "bootstrap_seed": protocol["bootstrap_seed"],
        "bootstrap_seeds_by_zone": protocol["bootstrap_seeds_by_zone"],
        "bootstrap_seeds_by_zone_and_comparison": protocol["bootstrap_seeds_by_zone_and_comparison"],
        "multiplicity_family": protocol["multiplicity_family"],
        "alpha": protocol["alpha"],
        "calibration_method": protocol["calibration_method"],
        "calibration_tolerance": protocol["calibration_tolerance"],
        "holdout_accessed": protocol["holdout_accessed"],
    }


def _verify_registry_binding(
    *,
    run_manifest: dict[str, Any],
    run_manifest_raw: bytes,
    model_artifacts_raw: bytes,
    registration_raw: bytes,
    registry_root: Path | None,
    registry_run_receipt_path: Path | None,
    artifact_provenance_path: Path | None,
    durable_store_root: Path | None,
    storage_commit_receipts_path: Path | None,
    ledger_path: Path,
) -> dict[str, Any]:
    binding = run_manifest.get("experiment_binding")
    if binding is None:
        return {
            "schema": "lottery.g3-registry-binding/v1",
            "status": "UNBOUND_LEGACY",
            "legacy_experiment_label": run_manifest.get("experiment_id"),
            "legacy_label_sha256": _legacy_label_digest(run_manifest),
            "registry_experiment_id": None,
            "trial_id": None,
            "execution_id": None,
            "reason": "The historical run has no content-addressed LOT-064 execution binding.",
        }
    if not isinstance(binding, dict):
        raise G3EvidenceBuildError("run manifest experiment_binding must be an object or null")
    if (registry_root is None or registry_run_receipt_path is None
            or artifact_provenance_path is None or durable_store_root is None
            or storage_commit_receipts_path is None):
        return {
            "schema": "lottery.g3-registry-binding/v1",
            "status": "INCOMPLETE",
            "registry_experiment_id": binding.get("experiment_id"),
            "trial_id": binding.get("trial_id"),
            "execution_id": binding.get("execution_id"),
            "reason": "registry, run receipt, provenance, or LOT-065 storage paths were not supplied",
        }
    if (not registry_root.is_dir() or not registry_run_receipt_path.is_file()
            or not artifact_provenance_path.is_file() or not durable_store_root.is_dir()
            or not storage_commit_receipts_path.is_file()):
        return {
            "schema": "lottery.g3-registry-binding/v1",
            "status": "INCOMPLETE",
            "registry_experiment_id": binding.get("experiment_id"),
            "trial_id": binding.get("trial_id"),
            "execution_id": binding.get("execution_id"),
            "reason": "one or more immutable registry/storage evidence files are missing",
        }

    required_binding = {
        "schema", "experiment_id", "spec_sha256", "approval_sha256",
        "approval_required", "approval_disposition", "approval_disposition_reason",
        "legacy_parent_issue_url", "legacy_child_registration_comment_url",
        "legacy_child_registration_comment_sha256", "parent_lineage_disposition",
        "experiment_class", "trial_id", "registry_attempt_id", "execution_id",
        "execution_context",
    }
    if set(binding) != required_binding or binding.get("schema") != "lottery.experiment-run-binding/v1":
        raise G3EvidenceBuildError("run manifest experiment_binding fields/schema are invalid")
    experiment_id = binding["experiment_id"]
    trial_id = binding["trial_id"]
    attempt_id = binding["registry_attempt_id"]
    execution_id = binding["execution_id"]
    if (not isinstance(experiment_id, str) or not re.fullmatch(r"[0-9a-f]{64}", experiment_id)
            or binding["spec_sha256"] != experiment_id
            or not isinstance(trial_id, str) or not re.fullmatch(r"[0-9a-f]{64}", trial_id)
            or not isinstance(attempt_id, str) or not attempt_id
            or not isinstance(execution_id, str) or not re.fullmatch(r"[0-9a-f]{64}", execution_id)):
        raise G3EvidenceBuildError("run manifest registry/trial/execution identity is malformed")

    try:
        registry = ExperimentRegistry(registry_root)
        snapshot = registry.verification_snapshot()
        experiment = snapshot["experiments"].get(experiment_id)
    except (ExperimentRegistryError, OSError, ValueError, TypeError) as exc:
        raise G3EvidenceBuildError("LOT-064 registry replay or LOT-065 storage verification failed") from exc
    if experiment is None:
        raise G3EvidenceBuildError("run manifest experiment_id does not resolve in LOT-064 registry")
    registration = experiment["registration"]
    spec = registration.get("spec")
    if (registration.get("schema") != "lottery.experiment-registration/v1"
            or registration.get("experiment_id") != experiment_id
            or registration.get("spec_sha256") != experiment_id
            or not isinstance(spec, dict)
            or registration.get("approval_sha256") != binding["approval_sha256"]):
        raise G3EvidenceBuildError("immutable LOT-064 registration does not match run manifest binding")
    if spec.get("schema") == EXPERIMENT_SCHEMA_V2:
        protocol = spec.get("lot055_protocol")
        if not isinstance(protocol, dict):
            raise G3EvidenceBuildError("v2 registration is missing its immutable LOT-055 protocol contract")
        expected_preregistration = _lot055_preregistration_projection(experiment_id, protocol)
        if canonicalize(expected_preregistration) + b"\n" != registration_raw:
            raise G3EvidenceBuildError("LOT-055 preregistration is not the exact projection of the immutable v2 registry spec")
        if (spec.get("experiment_class") != "confirmatory"
                or spec.get("outcomes_observed") is not False
                or spec.get("holdout_accessed") is not False):
            raise G3EvidenceBuildError("v2 registry spec is not a prospective confirmatory registration")
    elif spec.get("schema") == EXPERIMENT_SCHEMA:
        if (spec.get("experiment_class") != "exploratory"
                or spec.get("outcomes_observed") is not True
                or spec.get("holdout_accessed") is not False
                or spec.get("source_evidence_sha256") != _sha256(registration_raw)):
            raise G3EvidenceBuildError("legacy v1 G3 registration must remain explicitly retrospective exploratory and source-bound")
    else:
        raise G3EvidenceBuildError("unsupported immutable experiment specification version")
    if trial_id not in {_sha256(canonicalize(item)) for item in spec.get("trial_plan", [])}:
        raise G3EvidenceBuildError("run manifest trial_id is not in the immutable registered trial plan")

    attempt = experiment["attempts"].get(attempt_id)
    if attempt is None or attempt.get("status") != "succeeded":
        raise G3EvidenceBuildError("registry has no successful terminal event for the bound trial attempt")
    if (attempt.get("config_sha256") != trial_id
            or attempt.get("trial_id") != trial_id
            or attempt.get("execution_id") != execution_id
            or attempt.get("execution_context") != binding["execution_context"]
            or attempt.get("approval_sha256") != binding["approval_sha256"]):
        raise G3EvidenceBuildError("registry trial attempt does not match run manifest identities")

    try:
        validate_execution_context(
            binding["execution_context"],
            expected_repository="Be90nia/Lottery",
            expected_repository_id="1461523125",
            expected_workflow_id=423307604,
            expected_workflow_path=".github/workflows/subset-research.yml",
        )
    except (ExecutionContextError, KeyError, TypeError, ValueError) as exc:
        raise G3EvidenceBuildError("registered execution context is not from the trusted workflow allowlist") from exc

    receipt_raw = registry_run_receipt_path.read_bytes()
    receipt = _strict_json(receipt_raw, "registry run receipt")
    if canonicalize(receipt) + b"\n" != receipt_raw:
        raise G3EvidenceBuildError("registry run receipt is not canonical JSON")
    manifest_digest = _sha256(run_manifest_raw)
    artifacts_digest = _sha256(model_artifacts_raw)
    provenance_raw = artifact_provenance_path.read_bytes()
    provenance_digest = _sha256(provenance_raw)
    storage_raw = storage_commit_receipts_path.read_bytes()
    storage_bundle = _strict_json(storage_raw, "LOT-065 storage receipts")
    storage_digest = _sha256(storage_raw)
    committed = attempt.get("artifacts_committed")
    if not isinstance(committed, dict):
        raise G3EvidenceBuildError("successful registry attempt lacks an artifacts_committed event")
    if (attempt.get("result_sha256") != manifest_digest
            or attempt.get("artifact_sha256") != artifacts_digest
            or attempt.get("storage_receipts_sha256") != storage_digest
            or committed.get("execution_id") != execution_id
            or committed.get("result_sha256") != manifest_digest
            or committed.get("artifact_sha256") != artifacts_digest
            or committed.get("storage_receipts_sha256") != storage_digest):
        raise G3EvidenceBuildError("terminal registry attempt and LOT-065 artifact commit do not bind exact output digests")

    output_declarations = run_manifest.get("output_files")
    if not isinstance(output_declarations, dict) or set(output_declarations) != {
        "target-score-ledger.jsonl", "model-artifacts.jsonl",
        "model-artifact-provenance.jsonl", "subset-model-rolling-origin.json",
    }:
        raise G3EvidenceBuildError("run manifest output inventory differs from the closed LOT-065 G3 set")
    expected_outputs = {"run_manifest.json": run_manifest_raw}
    for filename, declaration in output_declarations.items():
        if filename == "target-score-ledger.jsonl":
            raw = ledger_path.read_bytes()
        elif filename == "model-artifacts.jsonl":
            raw = model_artifacts_raw
        elif filename == "model-artifact-provenance.jsonl":
            raw = provenance_raw
        else:
            raw = (ledger_path.parent / filename).read_bytes()
        if (not isinstance(declaration, dict)
                or declaration.get("sha256") != _sha256(raw)
                or declaration.get("bytes") != len(raw)):
            raise G3EvidenceBuildError(f"run manifest output declaration does not match exact bytes: {filename}")
        expected_outputs[filename] = raw

    if (canonicalize(storage_bundle) != storage_raw
            or not isinstance(storage_bundle, dict)
            or set(storage_bundle) != set(expected_outputs)
            or committed.get("output_files") != sorted(expected_outputs)):
        raise G3EvidenceBuildError("LOT-065 storage receipt inventory is not the exact manifest output set")
    store = FileSystemObjectStore(durable_store_root)
    for filename, raw in expected_outputs.items():
        entry = storage_bundle.get(filename)
        if (not isinstance(entry, dict)
                or set(entry) != {
                    "operation_id", "content_sha256", "byte_length",
                    "stage_manifest_sha256", "validation_receipt_sha256",
                    "commit_receipt_sha256", "publication_receipt_sha256",
                    "pointer_name", "read_back_verified",
                }
                or entry.get("read_back_verified") is not True):
            raise G3EvidenceBuildError(f"LOT-065 receipt entry is malformed: {filename}")
        expected_operation_id = hashlib.sha256(
            f"lot064-g3:{experiment_id}:{trial_id}:{execution_id}:{filename}".encode("utf-8")
        ).hexdigest()
        digest = _sha256(raw)
        if (entry.get("operation_id") != expected_operation_id
                or entry.get("content_sha256") != digest
                or entry.get("byte_length") != len(raw)):
            raise G3EvidenceBuildError(f"LOT-065 receipt does not bind exact output bytes: {filename}")
        try:
            verified_commit = store.verify_commit(
                operation_id=expected_operation_id, expected_content_sha256=digest,
            )
            pointer = store.read_pointer(entry["pointer_name"])
            publication_path = store.publications / f'{entry["pointer_name"]}.{expected_operation_id}.json'
            publication_raw = publication_path.read_bytes()
            publication = _strict_json(publication_raw, f"LOT-065 publication receipt {filename}")
            stage_raw = store._operation_path(expected_operation_id).read_bytes()
            validation_raw = store._validation_path(expected_operation_id).read_bytes()
            commit_raw = store._commit_path(expected_operation_id).read_bytes()
        except (StorageError, OSError, ValueError, TypeError, KeyError) as exc:
            raise G3EvidenceBuildError(f"LOT-065 commit/pointer read-back failed: {filename}") from exc
        expected_publication = {
            "schema": "lottery.storage-publication/v1",
            "pointer_name": entry["pointer_name"],
            "generation": pointer["generation"],
            "object_sha256": digest,
            "operation_id": expected_operation_id,
            "previous_object_sha256": pointer.get("previous_object_sha256"),
        }
        if "published_at_utc" in pointer:
            expected_publication["published_at_utc"] = pointer["published_at_utc"]
        if (hashlib.sha256(canonicalize(verified_commit)).hexdigest() != entry["commit_receipt_sha256"]
                or _sha256(stage_raw) != entry["stage_manifest_sha256"]
                or _sha256(validation_raw) != entry["validation_receipt_sha256"]
                or _sha256(commit_raw) != entry["commit_receipt_sha256"]
                or _sha256(publication_raw) != entry["publication_receipt_sha256"]
                or publication != expected_publication
                or pointer.get("last_operation_id") != expected_operation_id
                or pointer.get("object_sha256") != digest):
            raise G3EvidenceBuildError(f"LOT-065 receipt cross-links do not match committed bytes: {filename}")

    if (receipt.get("schema") != "lottery.experiment-run-receipt/v1"
            or receipt.get("experiment_id") != experiment_id
            or receipt.get("spec_sha256") != experiment_id
            or receipt.get("approval_sha256") != binding["approval_sha256"]
            or receipt.get("trial_id") != trial_id
            or receipt.get("attempt_id") != attempt_id
            or receipt.get("execution_id") != execution_id
            or receipt.get("evaluation_run_id") != run_manifest.get("run_id")
            or receipt.get("run_manifest_sha256") != manifest_digest
            or receipt.get("model_artifacts_sha256") != artifacts_digest
            or receipt.get("storage_receipts_sha256") != storage_digest
            or receipt.get("storage_receipts") != storage_bundle
            or receipt.get("event_count_at_terminal") != attempt.get("event_count_at_terminal")
            or receipt.get("event_chain_head_sha256") != attempt.get("finished_event_hash")
            or receipt.get("start_event_id") != attempt.get("started_event_id")
            or receipt.get("start_event_sha256") != attempt.get("started_event_hash")
            or receipt.get("artifact_commit_event_id") != committed.get("event_id")
            or receipt.get("artifact_commit_event_sha256") != committed.get("event_hash")
            or receipt.get("terminal_event_id") != attempt.get("finished_event_id")
            or receipt.get("terminal_event_sha256") != attempt.get("finished_event_hash")
            or receipt.get("terminal_status") != "succeeded"):
        raise G3EvidenceBuildError("registry run receipt does not bind manifest, artifacts, and terminal event")

    if (receipt.get("event_count_at_terminal") != attempt.get("event_count_at_terminal")
            or receipt.get("event_chain_head_sha256") != attempt.get("finished_event_hash")):
        raise G3EvidenceBuildError("registry receipt terminal event identity differs from the immutable registry projection")

    return {
        "schema": "lottery.g3-registry-binding/v1",
        "status": "VERIFIED",
        "registry_experiment_id": experiment_id,
        "trial_id": trial_id,
        "attempt_id": attempt_id,
        "execution_id": execution_id,
        "approval_sha256": binding["approval_sha256"],
        "registry_event_count": attempt["event_count_at_terminal"],
        "event_chain_head_sha256": attempt["finished_event_hash"],
        "registry_run_receipt_sha256": _sha256(receipt_raw),
        "artifact_provenance_sha256": provenance_digest,
        "storage_commit_receipts_sha256": storage_digest,
        "storage_commit_count": len(storage_bundle),
    }


def build_g3_evidence_bundle(
    *, snapshot_path: Path, run_manifest_path: Path, ledger_path: Path,
    model_artifacts_path: Path, registration_path: Path, output_dir: Path, expected_snapshot_sha256: str,
    expected_run_manifest_sha256: str, calibration_path: Path | None = None,
    registry_root: Path | None = None,
    registry_run_receipt_path: Path | None = None,
    artifact_provenance_path: Path | None = None,
    durable_store_root: Path | None = None,
    storage_commit_receipts_path: Path | None = None,
) -> dict[str, Any]:
    """Create six G3 evidence files and an explicit non-authorizing build summary."""
    if expected_snapshot_sha256 != EXPECTED_SNAPSHOT_SHA256:
        raise G3EvidenceBuildError("only the frozen LOT-055 snapshot digest is supported")
    snapshot_raw, rows = _read_snapshot(snapshot_path, expected_snapshot_sha256)
    run_raw = run_manifest_path.read_bytes()
    if _sha256(run_raw) != expected_run_manifest_sha256:
        raise G3EvidenceBuildError("run manifest byte digest mismatch")
    run_manifest = _strict_json(run_raw, "run manifest")
    run_body = {key: value for key, value in run_manifest.items() if key != "manifest_sha256"}
    if run_manifest.get("manifest_sha256") != "sha256:" + _sha256(canonicalize(run_body)):
        raise G3EvidenceBuildError("run manifest internal digest mismatch")
    if run_manifest.get("schema") != "lot-055-run-manifest-v1":
        raise G3EvidenceBuildError("unsupported LOT-055 run manifest schema")
    if run_manifest.get("snapshot", {}).get("sha256") != expected_snapshot_sha256:
        raise G3EvidenceBuildError("run manifest snapshot digest mismatch")

    target_rows = rows[MIN_TRAIN:]
    target_list = [
        {"target_draw_id": row["draw_id"], "target_draw_date": row["draw_date"]}
        for row in target_rows
    ]
    target_manifest_digest = "sha256:" + _sha256(canonicalize({"targets": target_list}))
    if run_manifest.get("target_manifest", {}).get("target_list_sha256") != target_manifest_digest:
        raise G3EvidenceBuildError("run manifest target-list digest does not match the frozen snapshot")
    if (run_manifest.get("target_manifest", {}).get("target_count_per_zone") != TARGET_COUNT
            or run_manifest.get("target_manifest", {}).get("first_target_draw_id") != target_rows[0]["draw_id"]
            or run_manifest.get("target_manifest", {}).get("last_target_draw_id") != target_rows[-1]["draw_id"]):
        raise G3EvidenceBuildError("run manifest target denominator/bounds mismatch")

    registration = _strict_json(registration_path.read_bytes(), "G3 registration")
    if registration.get("schema") != "lottery.g3-preregistration/v1":
        raise G3EvidenceBuildError("registration must use lottery.g3-preregistration/v1")
    if registration.get("snapshot_sha256") != expected_snapshot_sha256:
        raise G3EvidenceBuildError("registration snapshot digest mismatch")
    if registration.get("target_manifest_sha256") != target_manifest_digest.removeprefix("sha256:"):
        raise G3EvidenceBuildError("registration target manifest digest mismatch")
    legacy_label_digest = _legacy_label_digest(run_manifest)
    binding = run_manifest.get("experiment_binding")
    allowed_registration_ids = {legacy_label_digest}
    if isinstance(binding, dict) and isinstance(binding.get("experiment_id"), str):
        allowed_registration_ids.add(binding["experiment_id"])
    if registration.get("experiment_id") not in allowed_registration_ids:
        raise G3EvidenceBuildError("G3 preregistration does not match either the preserved legacy label or bound registry identity")
    if registration.get("experiment_class") != run_manifest.get("experiment_class"):
        raise G3EvidenceBuildError("registration/run experiment class mismatch")

    # The legacy label digest is a historical consistency check only. A real
    # binding must resolve through the immutable LOT-064 registry and receipts.
    registry_binding = _verify_registry_binding(
        run_manifest=run_manifest,
        run_manifest_raw=run_raw,
        model_artifacts_raw=model_artifacts_path.read_bytes(),
        registration_raw=registration_path.read_bytes(),
        registry_root=registry_root,
        registry_run_receipt_path=registry_run_receipt_path,
        artifact_provenance_path=artifact_provenance_path,
        durable_store_root=durable_store_root,
        storage_commit_receipts_path=storage_commit_receipts_path,
        ledger_path=ledger_path,
    )

    ledger_raw = ledger_path.read_bytes()
    ledger_digest = _sha256(ledger_raw)
    model_artifacts_raw = model_artifacts_path.read_bytes()
    model_artifacts_digest = _sha256(model_artifacts_raw)
    declared_artifacts = run_manifest.get("output_files", {}).get("model-artifacts.jsonl", {})
    if (declared_artifacts.get("sha256") != model_artifacts_digest
            or declared_artifacts.get("bytes") != len(model_artifacts_raw)
            or run_manifest.get("model_artifact_count") != len(model_artifacts_raw.splitlines())
            or run_manifest.get("model_artifact_count") != 2649 * 2 * 3):
        raise G3EvidenceBuildError("model-artifact bytes/count do not match immutable run manifest")
    declared_ledger = run_manifest.get("output_files", {}).get("target-score-ledger.jsonl", {})
    if declared_ledger.get("sha256") != ledger_digest or declared_ledger.get("bytes") != len(ledger_raw):
        raise G3EvidenceBuildError("terminal ledger bytes do not match immutable run manifest")
    ledger = [_strict_json(line, f"terminal ledger line {index}") for index, line in enumerate(ledger_raw.splitlines(), 1)]
    expected_records = TARGET_COUNT * len(MODEL_IDS) * len(ZONES)
    if len(ledger) != expected_records or run_manifest.get("actual_target_record_count") != expected_records:
        raise G3EvidenceBuildError("terminal ledger does not cover the frozen model × zone × target denominator")
    if run_manifest.get("expected_target_record_count") != expected_records:
        raise G3EvidenceBuildError("run manifest expected denominator mismatch")

    target_ids = [item["target_draw_id"] for item in target_list]
    target_ids_hash = _sha256(canonicalize(target_ids))
    chronology = {
        "schema": "lottery.g3-chronological-targets/v1",
        "snapshot_sha256": expected_snapshot_sha256,
        "target_manifest_sha256": target_manifest_digest.removeprefix("sha256:"),
        "snapshot_row_count": EXPECTED_ROWS,
        "target_ids": target_ids,
        "target_ids_sha256": target_ids_hash,
        "target_dates": [item["target_draw_date"] for item in target_list],
        "training_cutoff_ids": [rows[index - 1]["draw_id"] for index in range(MIN_TRAIN, EXPECTED_ROWS)],
        "training_cutoff_dates": [rows[index - 1]["draw_date"] for index in range(MIN_TRAIN, EXPECTED_ROWS)],
        "minimum_training_draws": MIN_TRAIN,
        "strictly_before_target": True,
        "equipment_fields_used": False,
        "holdout_accessed": False,
    }

    status_counts = {key: 0 for key in (
        "scored", "fit_failed", "artifact_invalid", "probability_invalid", "runner_error"
    )}
    indexed = {}
    for row in ledger:
        key = (row.get("model_name"), row.get("zone"), row.get("target_draw_id"))
        if key in indexed:
            raise G3EvidenceBuildError(f"duplicate terminal ledger row {key}")
        if key[0] not in MODEL_IDS.values() or key[1] not in ZONES or key[2] not in set(target_ids):
            raise G3EvidenceBuildError(f"unexpected terminal ledger identity {key}")
        indexed[key] = row
        status = row.get("terminal_status")
        if status not in status_counts:
            raise G3EvidenceBuildError(f"unknown terminal status {status}")
        status_counts[status] += 1
    if len(indexed) != expected_records:
        raise G3EvidenceBuildError("terminal ledger has a missing model × zone × target row")
    for model in MODEL_IDS.values():
        for zone in ZONES:
            for target in target_ids:
                if (model, zone, target) not in indexed:
                    raise G3EvidenceBuildError("terminal ledger is missing a required model × zone × target row")
    if run_manifest.get("terminal_status_counts") != status_counts:
        raise G3EvidenceBuildError("run manifest terminal status counts do not match ledger")

    run_model_specs = {
        (item["zone"], item["model_name"]): item for item in run_manifest.get("models", [])
        if isinstance(item, dict) and "zone" in item and "model_name" in item
    }
    cutoff_to_target = {
        rows[index - 1]["draw_id"]: rows[index]["draw_id"]
        for index in range(MIN_TRAIN, EXPECTED_ROWS)
    }
    candidate_artifacts = {}
    artifact_counts = {}
    for line_number, raw_artifact in enumerate(model_artifacts_raw.splitlines(), 1):
        try:
            artifact = _verify_historical_artifact(raw_artifact)
        except Exception as exc:
            raise G3EvidenceBuildError(f"model artifact line {line_number} failed historical content/schema verification: {exc}") from exc
        zone = artifact.get("zone")
        family = artifact.get("model_family")
        if family == "complete_subset_exponential":
            model_name = "exponential_family"
        elif family == "conditional_poisson":
            model_name = artifact.get("model_configuration", {}).get("baseline")
        else:
            raise G3EvidenceBuildError(f"unsupported historical model family {family}")
        spec = run_model_specs.get((zone, model_name))
        if spec is None or (
            artifact.get("model_configuration_hash") != spec.get("model_configuration_hash")
            or artifact.get("feature_schema_hash") != spec.get("feature_schema_hash")
            or artifact.get("training_snapshot_sha256") != expected_snapshot_sha256
        ):
            raise G3EvidenceBuildError(f"model artifact line {line_number} does not match immutable run model inventory")
        cutoff = artifact.get("training_cutoff_draw_id")
        target = cutoff_to_target.get(cutoff)
        if target is None:
            raise G3EvidenceBuildError(f"model artifact line {line_number} has unknown training cutoff")
        ledger_record = indexed.get((model_name, zone, target))
        if ledger_record is None or (
            artifact.get("artifact_id") != ledger_record.get("artifact_id")
            or artifact.get("training_row_count") != ledger_record.get("training_row_count")
            or artifact.get("training_last_draw_id") != ledger_record.get("training_last_draw_id")
        ):
            raise G3EvidenceBuildError(f"model artifact line {line_number} does not match terminal ledger artifact identity")
        artifact_counts[(zone, model_name)] = artifact_counts.get((zone, model_name), 0) + 1
        if model_name == "exponential_family":
            key = (zone, cutoff)
            if key in candidate_artifacts:
                raise G3EvidenceBuildError(f"duplicate candidate model artifact for {key}")
            candidate_artifacts[key] = artifact
    expected_artifact_keys = {
        (zone, model_name)
        for zone in ZONES for model_name in ("exponential_family", "expanding", "ewma")
    }
    if set(artifact_counts) != expected_artifact_keys or any(
        artifact_counts[key] != TARGET_COUNT for key in expected_artifact_keys
    ):
        raise G3EvidenceBuildError("model-artifact inventory does not cover all non-uniform model × zone × target rows")
    if len(candidate_artifacts) != TARGET_COUNT * len(ZONES):
        raise G3EvidenceBuildError("candidate model-artifact inventory does not cover every target and zone")

    calibration_zones = {}
    calibration_method = "marginal-inclusion-ece-10-bin-v1"
    for zone, population_size, selection_size in (("front", 35, 5), ("back", 12, 2)):
        first_artifact = next(
            artifact for (artifact_zone, _), artifact in candidate_artifacts.items()
            if artifact_zone == zone
        )
        schema = first_artifact.get("feature_schema")
        if not isinstance(schema, dict):
            raise G3EvidenceBuildError(f"{zone}: candidate artifact feature schema missing")
        candidate_names = schema.get("candidate_names")
        include_gap_variance = isinstance(candidate_names, list) and "gap_variance" in candidate_names
        table = build_uniform_feature_table(
            population_size, selection_size,
            include_gap_variance=include_gap_variance,
            feature_schema_version=schema.get("version", "lot-051-symmetric-v1"),
        )
        if (
            schema.get("candidate_names") != list(table.stats.candidate_feature_names)
            or schema.get("names") != list(table.stats.feature_names)
            or len(schema.get("uniform_means", [])) != len(table.stats.all_means)
            or len(schema.get("uniform_population_stds", [])) != len(table.stats.all_standard_deviations)
            or any(abs(float(left) - right) > 1e-12 for left, right in zip(schema["uniform_means"], table.stats.all_means))
            or any(abs(float(left) - right) > 1e-12 for left, right in zip(schema["uniform_population_stds"], table.stats.all_standard_deviations))
        ):
            raise G3EvidenceBuildError(f"{zone}: candidate feature schema differs from exact support table")
        model = ExponentialFamily(table)
        bin_counts = [0] * 10
        bin_predicted = [0.0] * 10
        bin_observed = [0] * 10
        per_target_brier = []
        for target in target_ids:
            record = indexed[(MODEL_IDS["candidate"], zone, target)]
            artifact = candidate_artifacts.get((zone, record.get("training_last_draw_id")))
            if artifact is None:
                raise G3EvidenceBuildError(f"{zone}/{target}: candidate fitted artifact missing")
            if (
                artifact.get("artifact_id") != record.get("artifact_id")
                or artifact.get("artifact_type") != "fitted_model"
                or artifact.get("training_snapshot_sha256") != expected_snapshot_sha256
                or artifact.get("training_cutoff_draw_id") != record.get("training_last_draw_id")
                or artifact.get("training_row_count") != record.get("training_row_count")
                or artifact.get("model_configuration_hash") != record.get("model_configuration_hash")
                or artifact.get("feature_schema_hash") != record.get("feature_schema_hash")
            ):
                raise G3EvidenceBuildError(f"{zone}/{target}: candidate artifact/ledger provenance mismatch")
            theta = artifact.get("parameters", {}).get("theta")
            if not isinstance(theta, list):
                raise G3EvidenceBuildError(f"{zone}/{target}: candidate theta missing")
            probabilities = model.inclusion_marginals(theta)
            observed_subset = record.get("observed_subset")
            if not isinstance(observed_subset, list) or len(observed_subset) != selection_size:
                raise G3EvidenceBuildError(f"{zone}/{target}: observed subset malformed")
            observed = set(observed_subset)
            squared_error = 0.0
            for item_index, probability in enumerate(probabilities, 1):
                outcome = 1 if item_index in observed else 0
                squared_error += (probability - outcome) ** 2
                bin_index = min(9, int(probability * 10))
                bin_counts[bin_index] += 1
                bin_predicted[bin_index] += probability
                bin_observed[bin_index] += outcome
            per_target_brier.append(squared_error / population_size)
        observation_count = TARGET_COUNT * population_size
        bins = []
        weighted_gap = 0.0
        gaps = []
        for index in range(10):
            count = bin_counts[index]
            mean_predicted = bin_predicted[index] / count if count else 0.0
            observed_frequency = bin_observed[index] / count if count else 0.0
            gap = abs(mean_predicted - observed_frequency)
            bins.append({
                "bin_index": index, "lower": index / 10, "upper": (index + 1) / 10,
                "count": count, "mean_predicted_probability": mean_predicted,
                "observed_frequency": observed_frequency, "abs_gap": gap,
            })
            weighted_gap += count * gap
            gaps.append(gap)
        calibration_zones[zone] = {
            "target_count": TARGET_COUNT,
            "population_size": population_size,
            "selection_size": selection_size,
            "observation_count": observation_count,
            "brier_score": sum(per_target_brier) / len(per_target_brier),
            "ece": weighted_gap / observation_count,
            "max_abs_bin_gap": max(gaps),
            "bins": bins,
            "per_target_brier_scores": per_target_brier,
        }
    generated_calibration = {
        "schema": "lottery.g3-calibration/v1",
        "target_ids_sha256": target_ids_hash,
        "method": calibration_method,
        "zones": calibration_zones,
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    staged_ledger = output_dir / "target-score-ledger.jsonl"
    staged_manifest = output_dir / "run_manifest.json"
    staged_artifacts = output_dir / "model-artifacts.jsonl"
    shutil.copyfile(ledger_path, staged_ledger)
    shutil.copyfile(run_manifest_path, staged_manifest)
    shutil.copyfile(model_artifacts_path, staged_artifacts)
    if registry_binding.get("status") == "VERIFIED":
        shutil.copyfile(registration_path, output_dir / "g3-registration-source.json")
        shutil.copyfile(registry_run_receipt_path, output_dir / "registry-run-receipt.json")
        shutil.copyfile(artifact_provenance_path, output_dir / "model-artifact-provenance.jsonl")
        shutil.copyfile(storage_commit_receipts_path, output_dir / "storage-commit-receipts.json")
        shutil.copytree(registry_root, output_dir / "experiment-registry", dirs_exist_ok=True)
        shutil.copytree(durable_store_root, output_dir / "durable-store", dirs_exist_ok=True)
    denominator = {
        "schema": "lottery.g3-terminal-ledger-index/v1",
        "target_ids_sha256": target_ids_hash,
        "model_ids": MODEL_IDS,
        "zones": list(ZONES),
        "expected_target_count": TARGET_COUNT,
        "expected_record_count": expected_records,
        "terminal_record_count": len(ledger),
        "status_counts": {key: value for key, value in status_counts.items() if value},
        "ledger": {"path": staged_ledger.name, "sha256": ledger_digest},
        "run_manifest": {"path": staged_manifest.name, "sha256": _sha256(staged_manifest.read_bytes())},
        "model_artifacts": {"path": staged_artifacts.name, "sha256": _sha256(staged_artifacts.read_bytes())},
        "registry_binding": {
            "status": registry_binding.get("status"),
            "experiment_id": registry_binding.get("registry_experiment_id"),
            "trial_id": registry_binding.get("trial_id"),
            "execution_id": registry_binding.get("execution_id"),
            "registry_run_receipt_sha256": registry_binding.get("registry_run_receipt_sha256"),
            "storage_commit_receipts_sha256": registry_binding.get("storage_commit_receipts_sha256"),
        },
    }

    bootstrap = run_manifest.get("bootstrap", {})
    seeds = bootstrap.get("seeds_by_zone_and_comparison", {})
    baseline_zones, hypotheses = {}, []
    complete_scores = all(status_counts["scored"] == expected_records for _ in [0])
    for zone in ZONES:
        zone_means, paired = {}, {}
        for role, model in MODEL_IDS.items():
            values = [
                indexed[(model, zone, target)].get("negative_log_score")
                for target in target_ids
                if indexed[(model, zone, target)].get("terminal_status") == "scored"
            ]
            if len(values) == TARGET_COUNT and all(type(value) in (int, float) and math.isfinite(value) for value in values):
                zone_means[role] = sum(values) / len(values)
            else:
                zone_means[role] = None
        intervals = {}
        for comparator in COMPARATORS:
            candidate, reference = MODEL_IDS["candidate"], MODEL_IDS[comparator]
            differences = []
            for target in target_ids:
                left, right = indexed[(candidate, zone, target)], indexed[(reference, zone, target)]
                if left.get("terminal_status") != "scored" or right.get("terminal_status") != "scored":
                    differences = []
                    break
                differences.append(float(left["negative_log_score"]) - float(right["negative_log_score"]))
            if len(differences) == TARGET_COUNT:
                seed = seeds.get(zone, {}).get(comparator)
                if type(seed) is not int:
                    raise G3EvidenceBuildError(f"missing preregistered bootstrap seed for {zone}/{comparator}")
                lower, upper, p_value = _bootstrap(differences, seed)
                intervals[comparator] = {"lower": lower, "upper": upper, "p_value": p_value, "mean": sum(differences) / len(differences)}
                paired[comparator] = differences
            else:
                intervals[comparator] = None
        baseline_zones[zone] = {
            "scored_pairs": len(paired.get("uniform", [])),
            "mean_nll": zone_means,
            "candidate_vs_uniform_mean_delta": intervals["uniform"]["mean"] if intervals["uniform"] else None,
            "candidate_vs_uniform_ci95": [intervals["uniform"]["lower"], intervals["uniform"]["upper"]] if intervals["uniform"] else None,
            "candidate_vs_expanding_ci95_upper": intervals["expanding"]["upper"] if intervals["expanding"] else None,
            "candidate_vs_ewma_ci95_upper": intervals["ewma"]["upper"] if intervals["ewma"] else None,
        }
        if intervals["uniform"]:
            hypotheses.append({
                "hypothesis_id": f"candidate_vs_uniform:{zone}",
                "p_value": intervals["uniform"]["p_value"],
                "ci95_lower": intervals["uniform"]["lower"],
                "ci95_upper": intervals["uniform"]["upper"],
            })

    raw_p = {item["hypothesis_id"]: item["p_value"] for item in hypotheses}
    adjusted = _holm(raw_p) if len(raw_p) == 2 else {}
    for item in hypotheses:
        item["holm_adjusted_p_value"] = adjusted.get(item["hypothesis_id"])

    preregistration = registration
    multiplicity = {
        "schema": "lottery.g3-holm-control/v1",
        "target_ids_sha256": target_ids_hash,
        "bootstrap_replicates": bootstrap.get("replicates"),
        "block_length": bootstrap.get("block_length"),
        "bootstrap_seed": bootstrap.get("seed"),
        "bootstrap_seeds_by_zone": registration.get("bootstrap_seeds_by_zone"),
        "bootstrap_seeds_by_zone_and_comparison": seeds,
        "method": BOOTSTRAP_METHOD,
        "alpha": registration.get("alpha"),
        "hypotheses": hypotheses,
    }

    if calibration_path is not None:
        calibration = _strict_json(calibration_path.read_bytes(), "G3 calibration")
    else:
        calibration = generated_calibration

    reports = {
        "preregistration": preregistration,
        "chronological_targets": chronology,
        "complete_denominator": denominator,
        "baseline_comparison": {
            "schema": "lottery.g3-baseline-comparison/v1",
            "target_ids_sha256": target_ids_hash,
            "target_count": TARGET_COUNT,
            "candidate_model_id": MODEL_IDS["candidate"],
            "baseline_model_ids": {key: MODEL_IDS[key] for key in COMPARATORS},
            "zones": baseline_zones,
        },
        "multiplicity_control": multiplicity,
        "calibration": calibration,
        "registry_execution_binding": registry_binding,
    }
    for name, report in reports.items():
        (output_dir / f"{name}.json").write_bytes(canonicalize(report) + b"\n")

    blockers = []
    if registry_binding.get("status") != "VERIFIED":
        blockers.append(
            "G3 run is not verified against a LOT-064 registry experiment, trial, execution, and artifact provenance"
        )
    if run_manifest.get("experiment_class") != "confirmatory" or run_manifest.get("confirmatory_eligible") is not True:
        blockers.append("run manifest explicitly marks this experiment as exploratory/non-confirmatory")
    if registration.get("outcomes_observed_at_registration") is not False:
        blockers.append("registration is not a verified pre-outcome registration")
    if (registration.get("calibration_method") != calibration_method
            or type(registration.get("calibration_tolerance")) not in (int, float)
            or registration.get("calibration_tolerance", 0) < 0.05
            or registration.get("outcomes_observed_at_registration") is not False):
        blockers.append("marginal-inclusion calibration was computed exploratorily but was not specified in a pre-outcome registration")
    if not complete_scores:
        blockers.append("one or more terminal ledger rows are not scored")
    for zone in ZONES:
        if (calibration_zones[zone]["ece"] > 0.05
                or calibration_zones[zone]["max_abs_bin_gap"] > 0.05):
            blockers.append(f"{zone} marginal-inclusion ECE/max-bin-gap exceeds the proposed 0.05 tolerance")
    for zone in ZONES:
        item = baseline_zones[zone]
        if item["candidate_vs_uniform_ci95"] is None or item["candidate_vs_uniform_ci95"][1] >= 0:
            blockers.append(f"{zone} candidate-vs-uniform 95% interval does not lie wholly below zero")
        for comparator in ("expanding", "ewma"):
            upper = item[f"candidate_vs_{comparator}_ci95_upper"]
            if upper is None or upper > 0:
                blockers.append(f"{zone} candidate fails non-regression against {comparator}")
    if len(adjusted) != 2 or any(value is None or value >= registration.get("alpha", 0.05) for value in adjusted.values()):
        blockers.append("the two co-primary Holm-adjusted tests do not both pass alpha")

    summary = {
        "schema": "lottery.g3-evidence-build-summary/v1",
        "status": "BLOCKED" if blockers else "EVIDENCE_COMPLETE_NOT_AUTHORIZED",
        "run_id": run_manifest.get("run_id"),
        "experiment_id": run_manifest.get("experiment_id"),
        "experiment_class": run_manifest.get("experiment_class"),
        "confirmatory_eligible": run_manifest.get("confirmatory_eligible"),
        "registry_binding_status": registry_binding["status"],
        "registry_experiment_id": registry_binding.get("registry_experiment_id"),
        "trial_id": registry_binding.get("trial_id"),
        "execution_id": registry_binding.get("execution_id"),
        "snapshot_sha256": expected_snapshot_sha256,
        "target_count_per_zone": TARGET_COUNT,
        "terminal_record_count": len(ledger),
        "model_artifact_count": run_manifest.get("model_artifact_count"),
        "model_artifacts_sha256": model_artifacts_digest,
        "terminal_status_counts": status_counts,
        "candidate_minus_uniform": {
            zone: baseline_zones[zone]["candidate_vs_uniform_mean_delta"] for zone in ZONES
        },
        "holm_adjusted_p_values": adjusted,
        "blockers": blockers,
        "calibration_status": (
            "PREREGISTERED_METHOD_MATCH"
            if registration.get("calibration_method") == calibration_method
            and registration.get("outcomes_observed_at_registration") is False
            else "EXPLORATORY_UNREGISTERED"
        ),
        "calibration_metrics": {
            zone: {
                "brier_score": calibration_zones[zone]["brier_score"],
                "ece": calibration_zones[zone]["ece"],
                "max_abs_bin_gap": calibration_zones[zone]["max_abs_bin_gap"],
            }
            for zone in ZONES
        },
        "readiness_authorized": False,
        "production_ready": False,
    }
    (output_dir / "G3-BUILD-SUMMARY.json").write_bytes(canonicalize(summary) + b"\n")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--expected-snapshot-sha256", required=True)
    parser.add_argument("--run-manifest", type=Path, required=True)
    parser.add_argument("--expected-run-manifest-sha256", required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--model-artifacts", type=Path, required=True)
    parser.add_argument("--registration", type=Path, required=True)
    parser.add_argument("--calibration", type=Path)
    parser.add_argument("--registry-root", type=Path)
    parser.add_argument("--registry-run-receipt", type=Path)
    parser.add_argument("--artifact-provenance", type=Path)
    parser.add_argument("--durable-store-root", type=Path)
    parser.add_argument("--storage-commit-receipts", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        summary = build_g3_evidence_bundle(
            snapshot_path=args.snapshot, expected_snapshot_sha256=args.expected_snapshot_sha256,
            run_manifest_path=args.run_manifest,
            expected_run_manifest_sha256=args.expected_run_manifest_sha256,
            ledger_path=args.ledger, model_artifacts_path=args.model_artifacts,
            registration_path=args.registration, calibration_path=args.calibration,
            registry_root=args.registry_root,
            registry_run_receipt_path=args.registry_run_receipt,
            artifact_provenance_path=args.artifact_provenance,
            durable_store_root=args.durable_store_root,
            storage_commit_receipts_path=args.storage_commit_receipts,
            output_dir=args.output_dir,
        )
    except (OSError, G3EvidenceBuildError, ValueError, KeyError, TypeError) as exc:
        print(f"G3_EVIDENCE_BUILD_FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
