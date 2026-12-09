"""Independent verification primitives for immutable cross-branch registry history.

This module is deliberately side-effect free: it never imports history, writes
registry events, repairs artifacts, or executes an evaluator.
"""
from __future__ import annotations

import hashlib
import io
import re
import stat
import zipfile
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from .subset_model.artifact import canonicalize, parse_json_strict, ArtifactValidationError


# The audited LOT-064 G3 source archive expands to 2,054,390,430 bytes.
# Keep the generic ZIP verifier capped at 1 GiB; only source-history replay
# opts into this separately bounded, source-specific ceiling.
SOURCE_HISTORY_MAX_UNCOMPRESSED_BYTES = 2_250_000_000


class SourceHistoryError(ValueError):
    """Raised when source-history bytes or their declared identity are invalid."""


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _is_sha(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def verify_zip_bytes(
    raw: bytes,
    *,
    expected_sha256: str,
    expected_byte_length: int,
    max_members: int = 10_000,
    max_uncompressed_bytes: int = 1_073_741_824,
) -> dict[str, bytes]:
    """Verify transport identity and safely extract a bounded ZIP in memory."""
    if not isinstance(raw, bytes):
        raise TypeError("artifact ZIP must be bytes")
    if not re.fullmatch(r"[0-9a-f]{64}", str(expected_sha256)):
        raise SourceHistoryError("expected ZIP SHA-256 is malformed")
    if type(expected_byte_length) is not int or expected_byte_length < 0:
        raise SourceHistoryError("expected ZIP byte length must be a non-negative integer")
    if len(raw) != expected_byte_length or sha256(raw) != expected_sha256:
        raise SourceHistoryError("artifact ZIP byte length or SHA-256 mismatch")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError) as exc:
        raise SourceHistoryError("artifact is not a valid ZIP archive") from exc

    result: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0
    with archive:
        infos = archive.infolist()
        if len(infos) > max_members:
            raise SourceHistoryError("artifact ZIP exceeds the member-count limit")
        for info in infos:
            name = info.filename
            if not isinstance(name, str) or not name or "\x00" in name or "\\" in name:
                raise SourceHistoryError("artifact ZIP contains an invalid member path")
            path = PurePosixPath(name)
            if (path.is_absolute() or any(part in ("", ".", "..") for part in path.parts)
                    or (path.parts and ":" in path.parts[0])):
                raise SourceHistoryError("artifact ZIP contains an unsafe member path")
            normalized = path.as_posix().rstrip("/")
            if not normalized:
                raise SourceHistoryError("artifact ZIP contains an empty member path")
            if normalized in seen:
                raise SourceHistoryError("artifact ZIP contains duplicate member paths")
            seen.add(normalized)
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise SourceHistoryError("artifact ZIP symlinks are forbidden")
            if info.flag_bits & 0x1:
                raise SourceHistoryError("encrypted ZIP members are forbidden")
            if info.is_dir():
                continue
            total += info.file_size
            if total > max_uncompressed_bytes:
                raise SourceHistoryError("artifact ZIP exceeds the uncompressed-size limit")
            try:
                payload = archive.read(info)
            except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
                raise SourceHistoryError("artifact ZIP member failed integrity validation") from exc
            if len(payload) != info.file_size:
                raise SourceHistoryError("artifact ZIP member length mismatch")
            result[normalized] = payload
    return result


def verify_event_chain(raw: bytes) -> dict[str, Any]:
    """Verify canonical JSONL bytes, unique IDs, UTC timestamps and hash links."""
    if not isinstance(raw, bytes):
        raise TypeError("source event log must be bytes")
    if raw and not raw.endswith(b"\n"):
        raise SourceHistoryError("source event log must end with exactly one newline")
    lines = raw.splitlines()
    previous = "0" * 64
    seen: set[str] = set()
    event_types: dict[str, int] = {}
    for number, line in enumerate(lines, 1):
        if not line:
            raise SourceHistoryError(f"source event log contains an empty line at {number}")
        try:
            event = parse_json_strict(line)
        except ArtifactValidationError as exc:
            raise SourceHistoryError(f"source event line {number} is invalid JSON") from exc
        if not isinstance(event, dict) or canonicalize(event) != line:
            raise SourceHistoryError(f"source event line {number} is not canonical JSON")
        payload = {
            key: value for key, value in event.items()
            if key not in ("event_hash", "prev_event_hash")
        }
        event_id = payload.get("event_id")
        event_type = payload.get("event_type")
        required_fields = {
            "experiment_registered": {"schema", "event_id", "event_type", "occurred_at_utc", "actor", "experiment_id", "approval_sha256"},
            "trial_started": {"schema", "event_id", "event_type", "occurred_at_utc", "actor", "experiment_id", "attempt_id", "config_sha256"},
            "artifacts_committed": {"schema", "event_id", "event_type", "occurred_at_utc", "actor", "experiment_id", "attempt_id", "execution_id", "storage_receipts_sha256", "result_sha256", "artifact_sha256", "output_files"},
            "trial_finished": {"schema", "event_id", "event_type", "occurred_at_utc", "actor", "experiment_id", "attempt_id", "terminal_status", "artifact_sha256", "result_sha256", "failure_code"},
        }
        optional_fields = {
            "experiment_registered": set(),
            "trial_started": {"execution_context", "approval_sha256", "source_metadata_sha256", "source_verification_receipt_sha256", "source_started_at_utc", "source_run_url", "imported"},
            "artifacts_committed": set(),
            "trial_finished": {"execution_id", "approval_sha256", "storage_receipts_sha256", "source_metadata_sha256", "source_verification_receipt_sha256", "source_started_at_utc", "source_completed_at_utc", "source_run_url", "source_artifact_id", "source_artifact_zip_sha256", "scientific_result_status", "confirmatory_eligible", "imported"},
        }
        required = required_fields.get(event_type)
        optional = optional_fields.get(event_type)
        if (payload.get("schema") != "lottery.experiment-event/v1"
                or not isinstance(event_id, str) or not event_id or event_id in seen
                or required is None or optional is None
                or not required <= set(payload) or set(payload) - required - optional
                or not isinstance(payload.get("actor"), str) or not payload["actor"]
                or not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("experiment_id", "")))):
            raise SourceHistoryError(f"source event line {number} has an invalid closed schema or duplicate identity")
        if event_type == "trial_started" and (
            not isinstance(payload.get("attempt_id"), str) or not payload["attempt_id"]
            or not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("config_sha256", "")))
        ):
            raise SourceHistoryError(f"source trial-start event identity is invalid at line {number}")
        if event_type == "trial_finished" and payload.get("terminal_status") not in {
            "succeeded", "completed_uncommitted", "fit_failed", "invalid_artifact",
            "runner_error", "timeout", "cancelled", "abandoned",
        }:
            raise SourceHistoryError(f"source terminal status is invalid at line {number}")
        if event_type == "artifacts_committed" and (
            not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("storage_receipts_sha256", "")))
            or not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("execution_id", "")))
            or not isinstance(payload.get("output_files"), list)
            or not payload["output_files"]
            or payload["output_files"] != sorted(set(payload["output_files"]))
        ):
            raise SourceHistoryError(f"source artifact-commit event identity is invalid at line {number}")
        if event.get("prev_event_hash") != previous:
            raise SourceHistoryError(f"source event hash chain failed at line {number}")
        event_hash = event.get("event_hash")
        body = {key: value for key, value in event.items() if key != "event_hash"}
        if not isinstance(event_hash, str) or sha256(canonicalize(body)) != event_hash:
            raise SourceHistoryError(f"source event hash chain failed at line {number}")
        timestamp = event.get("occurred_at_utc")
        try:
            parsed = datetime.fromisoformat(timestamp)
        except (TypeError, ValueError) as exc:
            raise SourceHistoryError(f"source event timestamp is invalid at line {number}") from exc
        if parsed.tzinfo is None or parsed.utcoffset().total_seconds() != 0:
            raise SourceHistoryError(f"source event timestamp is not explicit UTC at line {number}")
        event_type = event.get("event_type")
        if not isinstance(event_type, str) or not event_type:
            raise SourceHistoryError(f"source event type is invalid at line {number}")
        seen.add(event_id)
        event_types[event_type] = event_types.get(event_type, 0) + 1
        previous = event_hash
    return {
        "event_count": len(lines),
        "event_types": dict(sorted(event_types.items())),
        "head_event_hash": previous,
        "events_sha256": sha256(raw),
        "byte_length": len(raw),
    }


def verify_prefix_extension(prefix: bytes, extended: bytes) -> dict[str, Any]:
    """Require byte-identical append-only extension, then independently verify both."""
    first = verify_event_chain(prefix)
    second = verify_event_chain(extended)
    if len(extended) < len(prefix) or not extended.startswith(prefix):
        raise SourceHistoryError("source event history is not a byte-identical prefix extension")
    if prefix and len(extended) > len(prefix) and not extended[len(prefix):].startswith(b"{"):
        raise SourceHistoryError("source event extension does not begin at a JSONL record boundary")
    return {"prefix": first, "extended": second, "added_event_count": second["event_count"] - first["event_count"]}


def derive_attempt_inventory(events_raw: bytes) -> list[dict[str, Any]]:
    """Derive immutable trial inventory from a fully verified source event chain."""
    verify_event_chain(events_raw)
    starts: dict[tuple[str, str], dict[str, Any]] = {}
    terminals: dict[tuple[str, str], dict[str, Any]] = {}
    commits: dict[tuple[str, str], dict[str, Any]] = {}
    for line in events_raw.splitlines():
        event = parse_json_strict(line)
        kind = event["event_type"]
        if kind == "trial_started":
            key = (event["experiment_id"], event["attempt_id"])
            if key in starts:
                raise SourceHistoryError("source event chain contains duplicate trial starts")
            starts[key] = event
        elif kind == "trial_finished":
            key = (event["experiment_id"], event["attempt_id"])
            if key in terminals:
                raise SourceHistoryError("source event chain contains duplicate trial terminals")
            terminals[key] = event
        elif kind == "artifacts_committed":
            key = (event["experiment_id"], event["attempt_id"])
            if key in commits:
                raise SourceHistoryError("source event chain contains duplicate artifact commits")
            commits[key] = event
    if set(starts) != set(terminals) or set(commits) - set(starts):
        raise SourceHistoryError("source event chain has unmatched starts, terminals, or commits")
    inventory = []
    for key in sorted(starts):
        start = starts[key]
        terminal = terminals[key]
        commit = commits.get(key)
        if terminal.get("execution_id") != (start.get("execution_context") or {}).get("execution_id"):
            raise SourceHistoryError("source terminal execution identity differs from its start")
        if (terminal.get("terminal_status") == "succeeded") != (commit is not None):
            raise SourceHistoryError("only succeeded attempts may have an artifact-commit event")
        if commit is not None and (
            commit.get("execution_id") != terminal.get("execution_id")
            or commit.get("result_sha256") != terminal.get("result_sha256")
            or commit.get("artifact_sha256") != terminal.get("artifact_sha256")
        ):
            raise SourceHistoryError("source artifact commit differs from its terminal event")
        context = start.get("execution_context")
        source_metadata_sha256 = terminal.get("source_metadata_sha256") or start.get("source_metadata_sha256")
        source_verification_sha256 = terminal.get("source_verification_receipt_sha256") or start.get("source_verification_receipt_sha256")
        inventory.append({
            "experiment_id": key[0], "attempt_id": key[1],
            "config_sha256": start["config_sha256"],
            "execution_context": context,
            "execution_id": (context or {}).get("execution_id"),
            "execution_context_sha256": sha256(canonicalize(context)) if context is not None else None,
            "producer_commit_sha": (context or {}).get("sha"),
            "approval_sha256": start.get("approval_sha256"),
            "source_metadata_sha256": source_metadata_sha256,
            "source_verification_receipt_sha256": source_verification_sha256,
            "source_started_at_utc": terminal.get("source_started_at_utc") or start.get("source_started_at_utc") or start["occurred_at_utc"],
            "source_terminal_at_utc": terminal.get("source_completed_at_utc") or terminal["occurred_at_utc"],
            "source_run_url": terminal.get("source_run_url") or start.get("source_run_url") or (context or {}).get("run_url"),
            "source_artifact_id": terminal.get("source_artifact_id"),
            "source_artifact_zip_sha256": terminal.get("source_artifact_zip_sha256"),
            "scientific_result_status": terminal.get("scientific_result_status"),
            "confirmatory_eligible": terminal.get("confirmatory_eligible"),
            "terminal_status": terminal["terminal_status"],
            "failure_code": terminal.get("failure_code"),
            "result_sha256": terminal.get("result_sha256"),
            "artifact_sha256": terminal.get("artifact_sha256"),
            "storage_receipts_sha256": terminal.get("storage_receipts_sha256"),
            "output_files": commit.get("output_files") if commit else None,
            "start_event_id": start["event_id"],
            "terminal_event_id": terminal["event_id"],
            "artifact_commit_event_id": commit.get("event_id") if commit else None,
            "artifact_commit_event_hash": commit.get("event_hash") if commit else None,
            "artifact_commit_occurred_at_utc": commit.get("occurred_at_utc") if commit else None,
        })
    return inventory


def verify_source_envelope(envelope: dict[str, Any], events_raw: bytes) -> dict[str, Any]:
    """Verify a closed v1 envelope and bind it to exact source event/attempt bytes."""
    top_fields = {
        "schema", "source_identity", "artifact_identity", "reconciliation_identity",
        "github_verification", "registry_identity", "registration_inventory",
        "attempt_inventory", "source_registry_import_id",
    }
    if not isinstance(envelope, dict) or set(envelope) != top_fields:
        raise SourceHistoryError("source-history envelope has an invalid closed field set")
    if envelope["schema"] != "lottery.experiment-source-history-import/v1":
        raise SourceHistoryError("unsupported source-history envelope schema")
    source_fields = {
        "repository", "repository_id", "workflow_id", "workflow_path", "run_id",
        "run_attempt", "run_number", "event", "ref", "sha", "run_url",
    }
    artifact_fields = {"artifact_id", "artifact_name", "zip_sha256", "byte_length"}
    reconciliation_fields = {
        "artifact_id", "artifact_name", "zip_sha256", "byte_length", "report_path",
        "report_sha256", "report_byte_length", "finding_count", "registry_event_count",
        "registered_execution_attempt_count", "mode",
    }
    registry_fields = {"events_path", "events_sha256", "byte_length", "event_count", "head_event_hash"}
    source, artifact, reconciliation, registry = (
        envelope["source_identity"], envelope["artifact_identity"],
        envelope["reconciliation_identity"], envelope["registry_identity"],
    )
    if not isinstance(source, dict) or set(source) != source_fields:
        raise SourceHistoryError("source identity has an invalid closed field set")
    if not isinstance(artifact, dict) or set(artifact) != artifact_fields:
        raise SourceHistoryError("artifact identity has an invalid closed field set")
    if not isinstance(reconciliation, dict) or set(reconciliation) != reconciliation_fields:
        raise SourceHistoryError("source reconciliation identity has an invalid closed field set")
    verification = envelope["github_verification"]
    verification_fields = {
        "schema", "verifier_id", "run", "primary_artifact",
        "reconciliation_artifact", "evaluator_job", "reconciliation_job", "metadata_sha256",
    }
    run_fields = {
        "id", "run_attempt", "run_number", "workflow_id", "path", "event",
        "head_branch", "head_sha", "status", "conclusion", "repository_id", "html_url",
    }
    artifact_metadata_fields = {
        "id", "name", "size_in_bytes", "digest", "expired", "workflow_run_id",
        "workflow_repository_id", "workflow_head_branch", "workflow_head_sha",
    }
    job_fields = {"id", "name", "status", "conclusion"}
    if not isinstance(verification, dict) or set(verification) != verification_fields:
        raise SourceHistoryError("GitHub metadata verification receipt has an invalid closed field set")
    if (verification["schema"] != "lottery.github-actions-source-verification/v1"
            or verification["verifier_id"] != "lottery.github-actions-api-metadata/v1"
            or not _is_sha(verification["metadata_sha256"])):
        raise SourceHistoryError("GitHub metadata verification receipt identity is malformed")
    run_meta = verification["run"]
    primary_meta = verification["primary_artifact"]
    reconciliation_meta = verification["reconciliation_artifact"]
    evaluator_job = verification["evaluator_job"]
    reconciliation_job = verification["reconciliation_job"]
    if not isinstance(run_meta, dict) or set(run_meta) != run_fields:
        raise SourceHistoryError("GitHub workflow-run metadata has an invalid closed field set")
    if (not isinstance(primary_meta, dict) or set(primary_meta) != artifact_metadata_fields
            or not isinstance(reconciliation_meta, dict)
            or set(reconciliation_meta) != artifact_metadata_fields):
        raise SourceHistoryError("GitHub artifact metadata has an invalid closed field set")
    if (not isinstance(evaluator_job, dict) or set(evaluator_job) != job_fields
            or not isinstance(reconciliation_job, dict) or set(reconciliation_job) != job_fields):
        raise SourceHistoryError("GitHub workflow job metadata has an invalid closed field set")
    if (run_meta["id"] != source["run_id"]
            or run_meta["run_attempt"] != source["run_attempt"]
            or run_meta["run_number"] != source["run_number"]
            or run_meta["workflow_id"] != source["workflow_id"]
            or run_meta["path"] != source["workflow_path"]
            or run_meta["event"] != source["event"]
            or run_meta["head_branch"] != source["ref"].removeprefix("refs/heads/")
            or run_meta["head_sha"] != source["sha"]
            or str(run_meta["repository_id"]) != str(source["repository_id"])
            or run_meta["html_url"] != source["run_url"]
            or run_meta["status"] != "completed" or run_meta["conclusion"] != "success"):
        raise SourceHistoryError("GitHub workflow-run metadata differs from the pinned source identity")
    for metadata, expected in (
        (primary_meta, artifact), (reconciliation_meta, reconciliation),
    ):
        if (metadata["id"] != expected["artifact_id"]
                or metadata["name"] != expected["artifact_name"]
                or metadata["size_in_bytes"] != expected["byte_length"]
                or str(metadata["digest"]).removeprefix("sha256:") != expected["zip_sha256"]
                or metadata["expired"] is not False
                or metadata["workflow_run_id"] != source["run_id"]
                or str(metadata["workflow_repository_id"]) != str(source["repository_id"])
                or metadata["workflow_head_branch"] != run_meta["head_branch"]
                or metadata["workflow_head_sha"] != source["sha"]):
            raise SourceHistoryError("GitHub artifact metadata differs from the pinned source artifact")
    if (evaluator_job["name"] != "full-rolling-origin"
            or evaluator_job["status"] != "completed" or evaluator_job["conclusion"] != "success"
            or reconciliation_job["name"] != "reconcile"
            or reconciliation_job["status"] != "completed" or reconciliation_job["conclusion"] != "success"
            or type(evaluator_job["id"]) is not int or evaluator_job["id"] <= 0
            or type(reconciliation_job["id"]) is not int or reconciliation_job["id"] <= 0):
        raise SourceHistoryError("GitHub evaluator or reconciliation job did not complete successfully")
    metadata_body = {
        "run": run_meta, "primary_artifact": primary_meta,
        "reconciliation_artifact": reconciliation_meta,
        "evaluator_job": evaluator_job, "reconciliation_job": reconciliation_job,
    }
    if sha256(canonicalize(metadata_body)) != verification["metadata_sha256"]:
        raise SourceHistoryError("GitHub metadata verification receipt digest mismatch")
    if not isinstance(registry, dict) or set(registry) != registry_fields:
        raise SourceHistoryError("registry identity has an invalid closed field set")
    for field in ("repository", "workflow_path", "ref", "sha", "run_url"):
        if not isinstance(source[field], str) or not source[field]:
            raise SourceHistoryError(f"source identity field {field} must be non-empty")
    for field in ("repository_id", "workflow_id", "run_id", "run_attempt", "run_number"):
        if type(source[field]) is not int or source[field] <= 0:
            raise SourceHistoryError(f"source identity field {field} must be a positive integer")
    if not re.fullmatch(r"[0-9a-f]{40}", source["sha"]):
        raise SourceHistoryError("source checked-out SHA is malformed")
    if (type(artifact["artifact_id"]) is not int or artifact["artifact_id"] <= 0
            or not isinstance(artifact["artifact_name"], str) or not artifact["artifact_name"]
            or type(artifact["byte_length"]) is not int or artifact["byte_length"] <= 0
            or not re.fullmatch(r"[0-9a-f]{64}", str(artifact["zip_sha256"]))):
        raise SourceHistoryError("source artifact identity is malformed")
    if (type(reconciliation["artifact_id"]) is not int or reconciliation["artifact_id"] <= 0
            or not isinstance(reconciliation["artifact_name"], str) or not reconciliation["artifact_name"]
            or not re.fullmatch(r"[0-9a-f]{64}", str(reconciliation["zip_sha256"]))
            or type(reconciliation["byte_length"]) is not int or reconciliation["byte_length"] <= 0
            or reconciliation["report_path"] != "g3-execution-reconciliation.json"
            or not re.fullmatch(r"[0-9a-f]{64}", str(reconciliation["report_sha256"]))
            or type(reconciliation["report_byte_length"]) is not int or reconciliation["report_byte_length"] <= 0
            or any(type(reconciliation[field]) is not int or reconciliation[field] < 0 for field in (
                "finding_count", "registry_event_count", "registered_execution_attempt_count"
            ))
            or reconciliation["mode"] != "read_only"):
        raise SourceHistoryError("source reconciliation identity is malformed")
    if (registry["events_path"] != "events.jsonl"
            or type(registry["byte_length"]) is not int or registry["byte_length"] != len(events_raw)
            or type(registry["event_count"]) is not int
            or not re.fullmatch(r"[0-9a-f]{64}", str(registry["events_sha256"]))
            or not re.fullmatch(r"[0-9a-f]{64}", str(registry["head_event_hash"]))):
        raise SourceHistoryError("source registry identity is malformed")
    chain = verify_event_chain(events_raw)
    if (chain["events_sha256"] != registry["events_sha256"]
            or chain["byte_length"] != registry["byte_length"]
            or chain["event_count"] != registry["event_count"]
            or chain["head_event_hash"] != registry["head_event_hash"]):
        raise SourceHistoryError("source registry identity does not match the exact event-log bytes")
    registrations = envelope["registration_inventory"]
    if not isinstance(registrations, list):
        raise SourceHistoryError("registration inventory must be a list")
    normalized = []
    for item in registrations:
        if (not isinstance(item, dict) or set(item) != {"experiment_id", "spec_sha256"}
                or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("experiment_id", "")))
                or item["experiment_id"] != item["spec_sha256"]):
            raise SourceHistoryError("registration inventory contains an invalid content-addressed registration")
        normalized.append(item)
    if normalized != sorted(normalized, key=lambda x: x["experiment_id"]):
        raise SourceHistoryError("registration inventory must be sorted by experiment ID")
    if len({x["experiment_id"] for x in normalized}) != len(normalized):
        raise SourceHistoryError("registration inventory contains duplicate experiment IDs")
    registered = set()
    for line in events_raw.splitlines():
        event = parse_json_strict(line)
        if event["event_type"] == "experiment_registered":
            registered.add(event["experiment_id"])
    if registered != {x["experiment_id"] for x in normalized}:
        raise SourceHistoryError("registration inventory differs from source registration events")
    derived = derive_attempt_inventory(events_raw)
    if envelope["attempt_inventory"] != derived:
        raise SourceHistoryError("attempt inventory differs from source event replay")
    if (reconciliation["registry_event_count"] != chain["event_count"]
            or reconciliation["registered_execution_attempt_count"] != len(derived)):
        raise SourceHistoryError("source reconciliation counts differ from verified source registry history")
    identity = {
        "source_identity": source, "artifact_identity": artifact,
        "reconciliation_identity": reconciliation,
        "registry_identity": registry, "registration_inventory": normalized,
    }
    expected = sha256(canonicalize(identity))
    if envelope["source_registry_import_id"] != expected:
        raise SourceHistoryError("source registry import ID does not match canonical source identity")
    return {
        "source_registry_import_id": expected, "attempt_count": len(derived),
        "registration_count": len(normalized), "event_count": chain["event_count"],
        "events_sha256": chain["events_sha256"],
    }


def verify_registration_objects(
    registration_inventory: list[dict[str, Any]],
    registration_objects: dict[str, bytes],
) -> dict[str, str]:
    """Verify exact canonical registration bytes and their embedded spec digests."""
    expected_ids = {item["experiment_id"] for item in registration_inventory}
    if set(registration_objects) != expected_ids:
        raise SourceHistoryError("registration object set differs from the closed registration inventory")
    verified: dict[str, str] = {}
    for experiment_id in sorted(expected_ids):
        raw = registration_objects[experiment_id]
        try:
            registration = parse_json_strict(raw)
        except ArtifactValidationError as exc:
            raise SourceHistoryError("registration object contains invalid JSON") from exc
        if not isinstance(registration, dict) or canonicalize(registration) != raw:
            raise SourceHistoryError("registration object is not canonical JSON")
        if (registration.get("schema") != "lottery.experiment-registration/v1"
                or registration.get("experiment_id") != experiment_id
                or registration.get("spec_sha256") != experiment_id
                or not isinstance(registration.get("spec"), dict)
                or sha256(canonicalize(registration["spec"])) != experiment_id):
            raise SourceHistoryError("registration object does not match its content-addressed experiment ID")
        verified[experiment_id] = sha256(raw)
    return verified


def _verify_reconciliation_report_shape(
    report: Any,
    reconciliation_identity: dict[str, Any],
    source_identity: dict[str, Any],
    chain: dict[str, Any],
    attempt_count: int,
) -> None:
    """Validate the archived read-only report's closed structural invariants.

    This is intentionally not described as a reproduction of the historical
    live-Actions findings: those API observations were not all snapshotted.
    """
    if not isinstance(report, dict):
        raise SourceHistoryError("source reconciliation report must be a JSON object")
    findings = report.get("findings")
    finding_count = report.get("finding_count")
    if (not isinstance(findings, list) or type(finding_count) is not int
            or finding_count < 0 or finding_count != len(findings)
            or finding_count != reconciliation_identity["finding_count"]):
        raise SourceHistoryError("source reconciliation finding count differs from its findings inventory")
    for finding in findings:
        if (not isinstance(finding, dict)
                or not isinstance(finding.get("code"), str) or not finding["code"]
                or finding.get("severity") not in ("error", "warning")):
            raise SourceHistoryError("source reconciliation findings contain an invalid code/severity record")
    if (report.get("schema") != "lottery.experiment-execution-reconciliation/v1"
            or report.get("mode") != "read_only"
            or report.get("repository") != source_identity["repository"]
            or str(report.get("repository_id")) != str(source_identity["repository_id"])
            or report.get("workflow_id") != source_identity["workflow_id"]
            or report.get("workflow_path") != source_identity["workflow_path"]
            or report.get("registry_event_count") != chain["event_count"]
            or report.get("registered_execution_attempt_count") != attempt_count):
        raise SourceHistoryError("source reconciliation report does not reconcile to the source registry identity")


def verify_reconciliation_findings_projection(
    report: dict[str, Any],
    attempt_inventory: list[dict[str, Any]],
    unreferenced_receipt_bundles: list[str],
) -> list[dict[str, Any]]:
    """Recompute registry-derived findings and return unbound Actions runs.

    The returned workflow-run findings still require live GitHub API checks by
    the caller. This function independently derives every finding that can be
    reconstructed from the archived registry and receipt bundle inventory.
    """
    if not isinstance(report, dict) or not isinstance(report.get("findings"), list):
        raise SourceHistoryError("source reconciliation report findings are malformed")
    findings = report["findings"]
    unbound = [item for item in findings if item.get("code") == "workflow_run_without_registry_binding"]
    bound_run_ids: set[int] = set()
    for attempt in attempt_inventory:
        context = attempt.get("execution_context")
        if not isinstance(context, dict) or type(context.get("run_id")) is not int:
            raise SourceHistoryError("registered source attempt lacks a numeric Actions run ID")
        bound_run_ids.add(context["run_id"])
    unbound_ids = []
    for item in unbound:
        run_id = item.get("run_id")
        if (type(run_id) is not int or run_id <= 0 or run_id in bound_run_ids
                or type(item.get("run_attempt")) is not int or item["run_attempt"] <= 0
                or not re.fullmatch(r"[0-9a-f]{40}", str(item.get("head_sha", "")))
                or not isinstance(item.get("html_url"), str)
                or item.get("severity") != "warning"
                or item.get("status") != "completed"
                or item.get("conclusion") not in ("success", "failure", "cancelled", "timed_out", "action_required", "neutral", "skipped", "stale")):
            raise SourceHistoryError("unbound workflow-run finding has malformed or registry-bound identity")
        unbound_ids.append(run_id)
    if len(unbound_ids) != len(set(unbound_ids)):
        raise SourceHistoryError("unbound workflow-run findings contain duplicate run IDs")
    if report.get("workflow_run_count_scanned") != len(bound_run_ids | set(unbound_ids)):
        raise SourceHistoryError("source reconciliation workflow-run count does not match bound and unbound run inventories")

    orphaned = set(unreferenced_receipt_bundles)
    expected_registry_findings: list[dict[str, Any]] = []
    legacy_first_g3_sha = "1bf59f4c23f8082eb9289d3ae8ae3603312ebe05"
    for attempt in attempt_inventory:
        context = attempt["execution_context"]
        common = {
            "experiment_id": attempt["experiment_id"],
            "attempt_id": attempt["attempt_id"],
            "run_id": context["run_id"],
            "severity": "warning",
        }
        if attempt["terminal_status"] == "completed_uncommitted":
            expected_registry_findings.append({
                **common, "run_attempt": context["run_attempt"],
                "code": "historical_execution_not_durably_committed",
            })
        if attempt["terminal_status"] == "runner_error":
            execution_id = attempt["execution_id"]
            bundle_name = f"experiment-registry/storage-receipts/{execution_id}.json"
            if bundle_name in orphaned:
                expected_registry_findings.append({
                    **common,
                    "code": "storage_bundle_for_failed_execution",
                    "execution_id": execution_id,
                    "registry_status": "runner_error",
                    "failure_code": attempt["failure_code"],
                })
            if attempt.get("artifact_commit_event_id") is None:
                expected_registry_findings.append({
                    **common,
                    "code": (
                        "legacy_first_g3_run_missing_artifact_commit_event"
                        if attempt.get("producer_commit_sha") == legacy_first_g3_sha
                        else "execution_missing_artifact_commit_event"
                    ),
                    "execution_id": execution_id,
                    "registry_status": "runner_error",
                })
    actual_registry_findings = [
        item for item in findings
        if item.get("code") != "workflow_run_without_registry_binding"
    ]
    key = lambda item: (
        item.get("run_id", 0), item["code"], item.get("attempt_id", "")
    )
    if sorted(actual_registry_findings, key=key) != sorted(expected_registry_findings, key=key):
        raise SourceHistoryError("source reconciliation registry findings differ from independently derived attempt/receipt state")
    return unbound


def verify_source_archive(
    raw: bytes,
    envelope: dict[str, Any],
    reconciliation_raw: bytes | None = None,
    *,
    verified_primary_members: dict[str, bytes] | None = None,
    max_uncompressed_bytes: int = 1_073_741_824,
) -> dict[str, Any]:
    """Verify primary ZIP, separate read-only reconciliation artifact, and envelope together.

    Internal callers may pass members already extracted by verify_zip_bytes to
    avoid a second multi-gigabyte decompression. The raw transport digest and
    byte length are still checked before those members are trusted.
    """
    artifact = envelope.get("artifact_identity", {})
    if verified_primary_members is None:
        members = verify_zip_bytes(
            raw,
            expected_sha256=artifact.get("zip_sha256"),
            expected_byte_length=artifact.get("byte_length"),
            max_uncompressed_bytes=max_uncompressed_bytes,
        )
    else:
        if (not isinstance(verified_primary_members, dict)
                or len(raw) != artifact.get("byte_length")
                or sha256(raw) != artifact.get("zip_sha256")):
            raise SourceHistoryError("preverified source ZIP members are not bound to the declared transport")
        members = verified_primary_members
    events_path = "experiment-registry/" + envelope["registry_identity"]["events_path"]
    if events_path not in members:
        raise SourceHistoryError("source archive is missing its declared experiment registry event log")
    registration_objects = {}
    for item in envelope["registration_inventory"]:
        path = f"experiment-registry/registrations/{item['experiment_id']}.json"
        if path not in members:
            raise SourceHistoryError("source archive is missing a declared registration object")
        registration_objects[item["experiment_id"]] = members[path]
    registration_digests = verify_registration_objects(
        envelope["registration_inventory"], registration_objects
    )
    reconciliation_identity = envelope["reconciliation_identity"]
    if reconciliation_raw is None:
        raise SourceHistoryError("source reconciliation artifact bytes are required")
    reconciliation_members = verify_zip_bytes(
        reconciliation_raw,
        expected_sha256=reconciliation_identity["zip_sha256"],
        expected_byte_length=reconciliation_identity["byte_length"],
    )
    report_path = reconciliation_identity["report_path"]
    if report_path not in reconciliation_members:
        raise SourceHistoryError("source reconciliation artifact is missing its declared report")
    report_raw = reconciliation_members[report_path]
    if (len(report_raw) != reconciliation_identity["report_byte_length"]
            or sha256(report_raw) != reconciliation_identity["report_sha256"]):
        raise SourceHistoryError("source reconciliation report digest or byte length mismatch")
    try:
        report = parse_json_strict(report_raw)
    except ArtifactValidationError as exc:
        raise SourceHistoryError("source reconciliation report contains invalid JSON") from exc
    source_identity = envelope["source_identity"]
    chain = verify_event_chain(members[events_path])
    attempt_inventory = derive_attempt_inventory(members[events_path])
    _verify_reconciliation_report_shape(
        report, reconciliation_identity, source_identity, chain, len(attempt_inventory)
    )
    result = verify_source_envelope(envelope, members[events_path])
    result["registration_object_sha256"] = registration_digests
    result["reconciliation_report_sha256"] = reconciliation_identity["report_sha256"]
    result["lot065_receipt_audit"] = verify_lot065_receipts(members, envelope["attempt_inventory"])
    return result


def verify_lot065_receipts(
    members: dict[str, bytes], attempt_inventory: list[dict[str, Any]]
) -> dict[str, Any]:
    """Independently verify successful attempts' immutable LOT-065 receipt chains.

    Receipt bundles left by failed attempts are reported as uncommitted evidence;
    they are never upgraded to success or modified.
    """
    referenced_bundles: set[str] = set()
    verified_objects = 0
    verified_attempts = 0
    for attempt in attempt_inventory:
        if attempt["terminal_status"] != "succeeded":
            continue
        execution_id = attempt.get("execution_id")
        if not isinstance(execution_id, str) or not re.fullmatch(r"[0-9a-f]{64}", execution_id):
            raise SourceHistoryError("successful attempt lacks a valid execution ID")
        bundle_path = f"experiment-registry/storage-receipts/{execution_id}.json"
        if bundle_path not in members:
            raise SourceHistoryError("successful attempt is missing its LOT-065 receipt bundle")
        referenced_bundles.add(bundle_path)
        bundle_raw = members[bundle_path]
        if sha256(bundle_raw) != attempt.get("storage_receipts_sha256"):
            raise SourceHistoryError("successful attempt LOT-065 receipt bundle digest mismatch")
        try:
            bundle = parse_json_strict(bundle_raw)
        except ArtifactValidationError as exc:
            raise SourceHistoryError("LOT-065 receipt bundle contains invalid JSON") from exc
        if not isinstance(bundle, dict) or not bundle or canonicalize(bundle) != bundle_raw:
            raise SourceHistoryError("LOT-065 receipt bundle must be a non-empty canonical object")
        if attempt.get("output_files") != sorted(bundle):
            raise SourceHistoryError("LOT-065 receipt bundle output coverage differs from artifact commit event")
        for filename, receipt in bundle.items():
            fields = {
                "byte_length", "commit_receipt_sha256", "content_sha256", "operation_id",
                "pointer_name", "publication_receipt_sha256", "read_back_verified",
                "stage_manifest_sha256", "validation_receipt_sha256",
            }
            if (not isinstance(filename, str) or PurePosixPath(filename).name != filename
                    or not isinstance(receipt, dict) or set(receipt) != fields
                    or receipt.get("read_back_verified") is not True
                    or type(receipt.get("byte_length")) is not int or receipt["byte_length"] < 0):
                raise SourceHistoryError("LOT-065 output receipt has an invalid closed field set")
            for field in (
                "commit_receipt_sha256", "content_sha256", "stage_manifest_sha256",
                "validation_receipt_sha256", "publication_receipt_sha256",
            ):
                if not re.fullmatch(r"[0-9a-f]{64}", str(receipt.get(field, ""))):
                    raise SourceHistoryError(f"LOT-065 output receipt {field} is malformed")
            operation_id = receipt.get("operation_id")
            pointer_name = receipt.get("pointer_name")
            if (not isinstance(operation_id, str) or not re.fullmatch(r"[0-9a-f]{64}", operation_id)
                    or not isinstance(pointer_name, str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", pointer_name)):
                raise SourceHistoryError("LOT-065 operation or pointer identity is malformed")
            base = "experiment-storage/"
            paths = {
                "stage": f"{base}operations/{operation_id}.json",
                "validation": f"{base}validations/{operation_id}.json",
                "commit": f"{base}commits/{operation_id}.json",
                "publication": f"{base}publications/{pointer_name}.{operation_id}.json",
                "pointer": f"{base}pointers/{pointer_name}.json",
            }
            if any(path not in members for path in paths.values()):
                raise SourceHistoryError("LOT-065 receipt chain is missing an immutable stage/validation/commit/publication/pointer object")
            raw_stage = members[paths["stage"]]
            raw_validation = members[paths["validation"]]
            raw_commit = members[paths["commit"]]
            raw_publication = members[paths["publication"]]
            raw_pointer = members[paths["pointer"]]
            if (sha256(raw_stage) != receipt["stage_manifest_sha256"]
                    or sha256(raw_validation) != receipt["validation_receipt_sha256"]
                    or sha256(raw_commit) != receipt["commit_receipt_sha256"]
                    or sha256(raw_publication) != receipt["publication_receipt_sha256"]):
                raise SourceHistoryError("LOT-065 immutable receipt digest mismatch")
            try:
                stage, validation, commit, publication, pointer = (
                    parse_json_strict(raw_stage), parse_json_strict(raw_validation),
                    parse_json_strict(raw_commit), parse_json_strict(raw_publication),
                    parse_json_strict(raw_pointer),
                )
            except ArtifactValidationError as exc:
                raise SourceHistoryError("LOT-065 immutable receipt contains invalid JSON") from exc
            if any(canonicalize(obj) != raw for obj, raw in (
                (stage, raw_stage), (validation, raw_validation), (commit, raw_commit),
                (publication, raw_publication), (pointer, raw_pointer),
            )):
                raise SourceHistoryError("LOT-065 immutable receipt is not canonical JSON")
            content_hash = receipt["content_sha256"]
            byte_length = receipt["byte_length"]
            if (stage.get("schema") != "lottery.storage-stage/v1"
                    or stage.get("operation_id") != operation_id
                    or stage.get("content_sha256") != content_hash
                    or stage.get("byte_length") != byte_length
                    or stage.get("execution_id") != execution_id
                    or stage.get("producer_commit") != attempt.get("producer_commit_sha")):
                raise SourceHistoryError("LOT-065 stage manifest does not bind the exact execution/output")
            if (validation.get("schema") != "lottery.storage-validation/v1"
                    or validation.get("operation_id") != operation_id
                    or validation.get("content_sha256") != content_hash
                    or validation.get("byte_length") != byte_length
                    or validation.get("validated") is not True
                    or validation.get("validation_mode") != "semantic"):
                raise SourceHistoryError("LOT-065 semantic validation receipt is missing or mismatched")
            if (commit.get("schema") != "lottery.storage-commit/v1"
                    or commit.get("operation_id") != operation_id
                    or commit.get("content_sha256") != content_hash
                    or commit.get("byte_length") != byte_length
                    or commit.get("committed") is not True
                    or commit.get("stage_manifest_sha256") != sha256(raw_stage)
                    or commit.get("validation_receipt_sha256") != sha256(raw_validation)):
                raise SourceHistoryError("LOT-065 commit receipt does not bind the verified stage and validation")
            object_key = commit.get("object_key")
            expected_key = f"objects/sha256/{content_hash[:2]}/{content_hash}.bin"
            if object_key != expected_key:
                raise SourceHistoryError("LOT-065 commit object key is not content-addressed")
            object_path = base + object_key
            if object_path not in members:
                raise SourceHistoryError("LOT-065 committed content object is missing")
            object_raw = members[object_path]
            if len(object_raw) != byte_length or sha256(object_raw) != content_hash:
                raise SourceHistoryError("LOT-065 committed object read-back digest or length mismatch")
            if (publication.get("schema") != "lottery.storage-publication/v1"
                    or publication.get("operation_id") != operation_id
                    or publication.get("pointer_name") != pointer_name
                    or publication.get("object_sha256") != content_hash):
                raise SourceHistoryError("LOT-065 publication receipt does not bind the committed object")
            if (pointer.get("schema") != "lottery.storage-pointer/v1"
                    or pointer.get("name") != pointer_name
                    or pointer.get("last_operation_id") != operation_id
                    or pointer.get("object_sha256") != content_hash
                    or pointer.get("commit_receipt_sha256") != sha256(raw_commit)):
                raise SourceHistoryError("LOT-065 published pointer does not resolve to the exact commit receipt")
            verified_objects += 1
        verified_attempts += 1
    all_bundles = {
        name for name in members
        if name.startswith("experiment-registry/storage-receipts/") and name.endswith(".json")
    }
    return {
        "verified_successful_attempts": verified_attempts,
        "verified_output_objects": verified_objects,
        "unreferenced_receipt_bundles": sorted(all_bundles - referenced_bundles),
    }


def semantic_attempt_identity(attempt: dict[str, Any]) -> str:
    """Hash source-attempt semantics while excluding verifier-receipt instance IDs.

    A second independent verification of identical source bytes creates a new
    verification receipt, not a new historical trial. The receipt digest stays
    in the envelope for audit, but is intentionally not part of this key.
    """
    fields = (
        "experiment_id", "attempt_id", "config_sha256", "execution_id",
        "execution_context_sha256", "producer_commit_sha",
        "source_metadata_sha256", "source_started_at_utc", "source_terminal_at_utc",
        "source_run_url", "source_artifact_id", "source_artifact_zip_sha256",
        "scientific_result_status", "confirmatory_eligible", "terminal_status",
        "failure_code", "result_sha256", "artifact_sha256", "storage_receipts_sha256",
        "output_files",
    )
    if not isinstance(attempt, dict) or any(field not in attempt for field in fields):
        raise SourceHistoryError("attempt inventory is missing semantic identity fields")
    semantic = {field: attempt[field] for field in fields}
    return sha256(canonicalize(semantic))
