from __future__ import annotations

import hashlib
import io
import stat
import unittest
import zipfile

from lottery.source_history import (
    SourceHistoryError,
    sha256,
    derive_attempt_inventory,
    verify_event_chain,
    verify_prefix_extension,
    verify_zip_bytes,
)
from lottery.subset_model.artifact import canonicalize


def event(event_id: str, previous: str, occurred: str = "2026-12-01T00:00:00+00:00") -> tuple[bytes, str]:
    body = {
        "schema": "lottery.experiment-event/v1",
        "event_id": event_id,
        "event_type": "trial_started",
        "occurred_at_utc": occurred,
        "actor": "test",
        "experiment_id": "a" * 64,
        "attempt_id": event_id,
        "config_sha256": "b" * 64,
        "prev_event_hash": previous,
    }
    digest = sha256(canonicalize(body))
    return canonicalize({**body, "event_hash": digest}) + b"\n", digest




def github_verification(source, artifact, reconciliation):
    run = {
        "id": source["run_id"], "run_attempt": source["run_attempt"],
        "run_number": source["run_number"], "workflow_id": source["workflow_id"],
        "path": source["workflow_path"], "event": source["event"],
        "head_branch": source["ref"].removeprefix("refs/heads/"),
        "head_sha": source["sha"], "status": "completed", "conclusion": "success",
        "repository_id": source["repository_id"], "html_url": source["run_url"],
    }
    def artifact_metadata(item):
        return {
            "id": item["artifact_id"], "name": item["artifact_name"],
            "size_in_bytes": item["byte_length"], "digest": "sha256:" + item["zip_sha256"],
            "expired": False, "workflow_run_id": source["run_id"],
            "workflow_repository_id": source["repository_id"],
            "workflow_head_branch": run["head_branch"],
            "workflow_head_sha": source["sha"],
        }
    primary = artifact_metadata(artifact)
    recon = artifact_metadata(reconciliation)
    evaluator = {"id": 10, "name": "full-rolling-origin", "status": "completed", "conclusion": "success"}
    reconcile = {"id": 11, "name": "reconcile", "status": "completed", "conclusion": "success"}
    metadata_body = {
        "run": run, "primary_artifact": primary, "reconciliation_artifact": recon,
        "evaluator_job": evaluator, "reconciliation_job": reconcile,
    }
    return {
        "schema": "lottery.github-actions-source-verification/v1",
        "verifier_id": "lottery.github-actions-api-metadata/v1",
        **metadata_body,
        "metadata_sha256": sha256(canonicalize(metadata_body)),
    }

class SourceHistoryVerificationTests(unittest.TestCase):
    def test_verifies_canonical_hash_chained_jsonl(self):
        first, head = event("one", "0" * 64)
        second, _ = event("two", head)
        result = verify_event_chain(first + second)
        self.assertEqual(result["event_count"], 2)
        self.assertEqual(result["event_types"], {"trial_started": 2})

    def test_rejects_tampered_event_and_noncanonical_json(self):
        raw, _ = event("one", "0" * 64)
        with self.assertRaisesRegex(SourceHistoryError, "hash chain"):
            verify_event_chain(raw.replace(b'"actor":"test"', b'"actor":"evil"'))
        with self.assertRaises(SourceHistoryError):
            verify_event_chain(raw.replace(b'{"actor"', b'{ "actor"', 1))

    def test_rejects_duplicate_event_ids_and_non_utc_timestamps(self):
        first, head = event("same", "0" * 64)
        duplicate, _ = event("same", head)
        with self.assertRaisesRegex(SourceHistoryError, "duplicate"):
            verify_event_chain(first + duplicate)
        bad, _ = event("bad-time", "0" * 64, "2026-12-01T00:00:00+08:00")
        with self.assertRaisesRegex(SourceHistoryError, "UTC"):
            verify_event_chain(bad)

    def test_prefix_extension_is_byte_exact(self):
        first, head = event("one", "0" * 64)
        second, _ = event("two", head)
        result = verify_prefix_extension(first, first + second)
        self.assertEqual(result["added_event_count"], 1)
        unrelated, _ = event("unrelated", "0" * 64)
        with self.assertRaisesRegex(SourceHistoryError, "prefix"):
            verify_prefix_extension(first, unrelated)

    def test_zip_digest_length_and_member_content(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("registry/events.jsonl", b"immutable")
        raw = stream.getvalue()
        result = verify_zip_bytes(
            raw, expected_sha256=sha256(raw), expected_byte_length=len(raw)
        )
        self.assertEqual(result["registry/events.jsonl"], b"immutable")
        with self.assertRaisesRegex(SourceHistoryError, "mismatch"):
            verify_zip_bytes(raw, expected_sha256="0" * 64, expected_byte_length=len(raw))

    def test_zip_uncompressed_limit_is_explicit_and_enforced(self):
        stream = io.BytesIO()
        payload = b"eight-bytes"
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("payload.bin", payload)
        raw = stream.getvalue()
        kwargs = {"expected_sha256": sha256(raw), "expected_byte_length": len(raw)}
        with self.assertRaisesRegex(SourceHistoryError, "uncompressed-size limit"):
            verify_zip_bytes(raw, **kwargs, max_uncompressed_bytes=len(payload) - 1)
        self.assertEqual(
            verify_zip_bytes(raw, **kwargs, max_uncompressed_bytes=len(payload))["payload.bin"],
            payload,
        )

    def test_zip_rejects_traversal_and_duplicate_paths(self):
        for names in (("../escape", "safe"), ("same", "same")):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as archive:
                for name in names:
                    archive.writestr(name, b"x")
            raw = stream.getvalue()
            with self.assertRaises(SourceHistoryError):
                verify_zip_bytes(
                    raw, expected_sha256=sha256(raw), expected_byte_length=len(raw)
                )




    def test_closed_envelope_binds_registry_registration_and_attempt_projection(self):
        from lottery.source_history import verify_source_envelope

        def append_event(lines, body):
            previous = "0" * 64
            if lines:
                previous = parse_event(lines[-1])["event_hash"]
            body = {**body, "prev_event_hash": previous}
            digest = sha256(canonicalize(body))
            lines.append(canonicalize({**body, "event_hash": digest}) + b"\n")

        from lottery.subset_model.artifact import parse_json_strict as parse_event
        experiment_id = "a" * 64
        lines = []
        common = {
            "schema": "lottery.experiment-event/v1",
            "occurred_at_utc": "2026-12-01T00:00:00+00:00",
            "actor": "test",
            "experiment_id": experiment_id,
        }
        append_event(lines, {
            **common, "event_id": "register", "event_type": "experiment_registered",
            "approval_sha256": None,
        })
        append_event(lines, {
            **common, "event_id": "start", "event_type": "trial_started",
            "attempt_id": "attempt-1", "config_sha256": "b" * 64,
            "execution_context": None,
        })
        append_event(lines, {
            **common, "event_id": "finish", "event_type": "trial_finished",
            "attempt_id": "attempt-1", "terminal_status": "runner_error",
            "artifact_sha256": None, "result_sha256": None, "failure_code": "runner_crash",
            "execution_id": None,
        })
        events_raw = b"".join(lines)
        chain = verify_event_chain(events_raw)
        source = {
            "repository": "owner/repo", "repository_id": 123,
            "workflow_id": 456, "workflow_path": ".github/workflows/test.yml",
            "run_id": 789, "run_attempt": 1, "run_number": 10,
            "event": "push", "ref": "refs/heads/test", "sha": "c" * 40,
            "run_url": "https://github.com/owner/repo/actions/runs/789",
        }
        artifact = {
            "artifact_id": 321, "artifact_name": "registry",
            "zip_sha256": "d" * 64, "byte_length": 1,
        }
        reconciliation = {
            "artifact_id": 654, "artifact_name": "reconciliation",
            "zip_sha256": "e" * 64, "byte_length": 1,
            "report_path": "g3-execution-reconciliation.json",
            "report_sha256": "f" * 64, "report_byte_length": 10,
            "finding_count": 0, "registry_event_count": 3,
            "registered_execution_attempt_count": 1, "mode": "read_only",
        }
        registry = {
            "events_path": "events.jsonl", "events_sha256": chain["events_sha256"],
            "byte_length": len(events_raw), "event_count": chain["event_count"],
            "head_event_hash": chain["head_event_hash"],
        }
        registrations = [{"experiment_id": experiment_id, "spec_sha256": experiment_id}]
        identity = {
            "source_identity": source, "artifact_identity": artifact,
            "reconciliation_identity": reconciliation,
            "github_verification": github_verification(source, artifact, reconciliation),
            "registry_identity": registry, "registration_inventory": registrations,
        }
        envelope = {
            "schema": "lottery.experiment-source-history-import/v1",
            **identity,
            "attempt_inventory": derive_attempt_inventory(events_raw),
            "source_registry_import_id": sha256(canonicalize({key: value for key, value in identity.items() if key != "github_verification"})),
        }
        result = verify_source_envelope(envelope, events_raw)
        self.assertEqual(result["attempt_count"], 1)
        self.assertEqual(result["registration_count"], 1)
        envelope["attempt_inventory"][0]["terminal_status"] = "succeeded"
        with self.assertRaisesRegex(SourceHistoryError, "attempt inventory"):
            verify_source_envelope(envelope, events_raw)

    def test_source_archive_verifies_registration_bytes_and_zip_transport(self):
        import hashlib
        import json
        from lottery.source_history import verify_source_archive
        from lottery.subset_model.artifact import parse_json_strict

        spec = {"schema": "test-spec/v1", "name": "immutable"}
        experiment_id = sha256(canonicalize(spec))
        registration = {
            "schema": "lottery.experiment-registration/v1",
            "experiment_id": experiment_id,
            "spec_sha256": experiment_id,
            "spec": spec,
            "approval_sha256": None,
        }
        registration_raw = canonicalize(registration)

        def add(lines, body):
            previous = parse_json_strict(lines[-1])["event_hash"] if lines else "0" * 64
            body = {**body, "prev_event_hash": previous}
            digest = sha256(canonicalize(body))
            lines.append(canonicalize({**body, "event_hash": digest}) + b"\n")

        common = {
            "schema": "lottery.experiment-event/v1",
            "occurred_at_utc": "2026-12-01T00:00:00+00:00",
            "actor": "test",
            "experiment_id": experiment_id,
        }
        lines = []
        add(lines, {**common, "event_id": "registered", "event_type": "experiment_registered", "approval_sha256": None})
        add(lines, {**common, "event_id": "started", "event_type": "trial_started", "attempt_id": "a1", "config_sha256": "b" * 64, "execution_context": None})
        add(lines, {**common, "event_id": "finished", "event_type": "trial_finished", "attempt_id": "a1", "terminal_status": "runner_error", "artifact_sha256": None, "result_sha256": None, "failure_code": "runner_error", "execution_id": None})
        events_raw = b"".join(lines)
        chain = verify_event_chain(events_raw)
        source = {
            "repository": "owner/repo", "repository_id": 1, "workflow_id": 2,
            "workflow_path": ".github/workflows/test.yml", "run_id": 3,
            "run_attempt": 1, "run_number": 4, "event": "push",
            "ref": "refs/heads/test", "sha": "c" * 40, "run_url": "https://github.com/owner/repo/actions/runs/3",
        }
        registry = {
            "events_path": "events.jsonl", "events_sha256": chain["events_sha256"],
            "byte_length": len(events_raw), "event_count": chain["event_count"],
            "head_event_hash": chain["head_event_hash"],
        }
        registrations = [{"experiment_id": experiment_id, "spec_sha256": experiment_id}]
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("experiment-registry/events.jsonl", events_raw)
            archive.writestr(f"experiment-registry/registrations/{experiment_id}.json", registration_raw)
        zip_raw = stream.getvalue()
        artifact = {
            "artifact_id": 5, "artifact_name": "source",
            "zip_sha256": sha256(zip_raw), "byte_length": len(zip_raw),
        }
        report = {
            "schema": "lottery.experiment-execution-reconciliation/v1",
            "mode": "read_only", "repository": "owner/repo", "repository_id": "1",
            "workflow_id": 2, "workflow_path": ".github/workflows/test.yml",
            "finding_count": 0, "registry_event_count": 3,
            "registered_execution_attempt_count": 1, "findings": [],
        }
        report_raw = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
        recon_stream = io.BytesIO()
        with zipfile.ZipFile(recon_stream, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("g3-execution-reconciliation.json", report_raw)
        recon_zip = recon_stream.getvalue()
        reconciliation = {
            "artifact_id": 6, "artifact_name": "reconciliation",
            "zip_sha256": sha256(recon_zip), "byte_length": len(recon_zip),
            "report_path": "g3-execution-reconciliation.json",
            "report_sha256": sha256(report_raw), "report_byte_length": len(report_raw),
            "finding_count": 0, "registry_event_count": 3,
            "registered_execution_attempt_count": 1, "mode": "read_only",
        }
        identity = {
            "source_identity": source, "artifact_identity": artifact,
            "reconciliation_identity": reconciliation,
            "github_verification": github_verification(source, artifact, reconciliation),
            "registry_identity": registry, "registration_inventory": registrations,
        }
        envelope = {
            "schema": "lottery.experiment-source-history-import/v1",
            **identity, "attempt_inventory": derive_attempt_inventory(events_raw),
            "source_registry_import_id": sha256(canonicalize({
                key: value for key, value in identity.items()
                if key != "github_verification"
            })),
        }
        verified = verify_source_archive(zip_raw, envelope, recon_zip)
        preverified_members = verify_zip_bytes(
            zip_raw, expected_sha256=sha256(zip_raw), expected_byte_length=len(zip_raw)
        )
        reused = verify_source_archive(
            zip_raw, envelope, recon_zip, verified_primary_members=preverified_members
        )
        self.assertEqual(reused["attempt_count"], 1)
        self.assertEqual(verified["attempt_count"], 1)
        self.assertEqual(verified["registration_object_sha256"][experiment_id], sha256(registration_raw))



    def test_failed_attempt_receipt_bundle_is_reported_not_promoted(self):
        from lottery.source_history import verify_lot065_receipts

        attempt = {
            "terminal_status": "runner_error",
            "execution_id": "a" * 64,
            "storage_receipts_sha256": None,
            "output_files": None,
        }
        members = {
            f"experiment-registry/storage-receipts/{'a' * 64}.json": b"{}",
        }
        result = verify_lot065_receipts(members, [attempt])
        self.assertEqual(result["verified_successful_attempts"], 0)
        self.assertEqual(result["verified_output_objects"], 0)
        self.assertEqual(len(result["unreferenced_receipt_bundles"]), 1)

    def test_successful_attempt_requires_lot065_bundle(self):
        from lottery.source_history import verify_lot065_receipts

        attempt = {
            "terminal_status": "succeeded",
            "execution_id": "a" * 64,
            "storage_receipts_sha256": "b" * 64,
            "output_files": ["run_manifest.json"],
        }
        with self.assertRaisesRegex(SourceHistoryError, "missing its LOT-065 receipt bundle"):
            verify_lot065_receipts({}, [attempt])



    def test_semantic_duplicate_ignores_only_verification_receipt_instance(self):
        from lottery.source_history import semantic_attempt_identity

        attempt = {
            "experiment_id": "a" * 64, "attempt_id": "imported-1",
            "config_sha256": "b" * 64, "execution_id": "c" * 64,
            "execution_context_sha256": "d" * 64, "producer_commit_sha": "e" * 40,
            "source_metadata_sha256": "f" * 64,
            "source_started_at_utc": "2026-12-01T00:00:00+00:00",
            "source_terminal_at_utc": "2026-12-01T00:10:00+00:00",
            "source_run_url": "https://github.com/owner/repo/actions/runs/1",
            "source_artifact_id": 9, "source_artifact_zip_sha256": "1" * 64,
            "scientific_result_status": "complete_with_explicit_failures",
            "confirmatory_eligible": False, "terminal_status": "completed_uncommitted",
            "failure_code": None, "result_sha256": "2" * 64,
            "artifact_sha256": "3" * 64, "storage_receipts_sha256": None,
            "output_files": None, "source_verification_receipt_sha256": "4" * 64,
        }
        other_receipt = dict(attempt, source_verification_receipt_sha256="5" * 64)
        self.assertEqual(semantic_attempt_identity(attempt), semantic_attempt_identity(other_receipt))
        conflict = dict(attempt, source_metadata_sha256="6" * 64)
        self.assertNotEqual(semantic_attempt_identity(attempt), semantic_attempt_identity(conflict))

    def test_zip_rejects_symlinks(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            info = zipfile.ZipInfo("link")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "target")
        raw = stream.getvalue()
        with self.assertRaisesRegex(SourceHistoryError, "symlink"):
            verify_zip_bytes(
                raw, expected_sha256=sha256(raw), expected_byte_length=len(raw)
            )


    def test_reconciliation_report_requires_exact_findings_inventory(self):
        from lottery.source_history import _verify_reconciliation_report_shape

        reconciliation = {"finding_count": 1}
        source = {
            "repository": "owner/repo", "repository_id": 1,
            "workflow_id": 2, "workflow_path": ".github/workflows/test.yml",
        }
        chain = {"event_count": 3}
        report = {
            "schema": "lottery.experiment-execution-reconciliation/v1",
            "mode": "read_only", "repository": "owner/repo",
            "repository_id": "1", "workflow_id": 2,
            "workflow_path": ".github/workflows/test.yml",
            "registry_event_count": 3,
            "registered_execution_attempt_count": 1,
            "finding_count": 1,
            "findings": [{"code": "storage_bundle_for_failed_execution", "severity": "warning"}],
        }
        _verify_reconciliation_report_shape(report, reconciliation, source, chain, 1)

        mismatched = dict(report, findings=[])
        with self.assertRaisesRegex(SourceHistoryError, "finding count"):
            _verify_reconciliation_report_shape(mismatched, reconciliation, source, chain, 1)

        malformed = dict(report, findings=[{"code": "bad", "severity": "success"}])
        with self.assertRaisesRegex(SourceHistoryError, "code/severity"):
            _verify_reconciliation_report_shape(malformed, reconciliation, source, chain, 1)


    def test_reconciliation_findings_are_recomputed_from_attempt_and_receipt_state(self):
        from lottery.source_history import verify_reconciliation_findings_projection

        legacy = "1bf59f4c23f8082eb9289d3ae8ae3603312ebe05"
        attempts = [
            {
                "experiment_id": "a" * 64, "attempt_id": "failed-legacy",
                "execution_context": {"run_id": 100, "run_attempt": 1},
                "execution_id": "b" * 64, "producer_commit_sha": legacy,
                "terminal_status": "runner_error", "failure_code": "ExperimentRegistryError",
                "artifact_commit_event_id": None,
            },
            {
                "experiment_id": "a" * 64, "attempt_id": "failed-modern",
                "execution_context": {"run_id": 101, "run_attempt": 1},
                "execution_id": "c" * 64, "producer_commit_sha": "d" * 40,
                "terminal_status": "runner_error", "failure_code": "timeout",
                "artifact_commit_event_id": None,
            },
            {
                "experiment_id": "a" * 64, "attempt_id": "historical",
                "execution_context": {"run_id": 102, "run_attempt": 1},
                "execution_id": "e" * 64, "producer_commit_sha": "f" * 40,
                "terminal_status": "completed_uncommitted", "failure_code": None,
                "artifact_commit_event_id": None,
            },
        ]
        unbound = [{
            "code": "workflow_run_without_registry_binding", "severity": "warning",
            "run_id": 999, "run_attempt": 1, "head_sha": "1" * 40,
            "html_url": "https://github.com/owner/repo/actions/runs/999",
            "status": "completed", "conclusion": "cancelled",
        }]
        findings = unbound + [
            {
                "code": "storage_bundle_for_failed_execution", "severity": "warning",
                "experiment_id": "a" * 64, "attempt_id": "failed-legacy",
                "run_id": 100, "execution_id": "b" * 64,
                "registry_status": "runner_error", "failure_code": "ExperimentRegistryError",
            },
            {
                "code": "legacy_first_g3_run_missing_artifact_commit_event", "severity": "warning",
                "experiment_id": "a" * 64, "attempt_id": "failed-legacy",
                "run_id": 100, "execution_id": "b" * 64,
                "registry_status": "runner_error",
            },
            {
                "code": "execution_missing_artifact_commit_event", "severity": "warning",
                "experiment_id": "a" * 64, "attempt_id": "failed-modern",
                "run_id": 101, "execution_id": "c" * 64,
                "registry_status": "runner_error",
            },
            {
                "code": "historical_execution_not_durably_committed", "severity": "warning",
                "experiment_id": "a" * 64, "attempt_id": "historical",
                "run_id": 102, "run_attempt": 1,
            },
        ]
        report = {
            "workflow_run_count_scanned": 4,
            "findings": findings,
        }
        result = verify_reconciliation_findings_projection(
            report, attempts,
            ["experiment-registry/storage-receipts/" + "b" * 64 + ".json"],
        )
        self.assertEqual(result, unbound)

        tampered = dict(report, findings=findings[:-1])
        with self.assertRaisesRegex(SourceHistoryError, "findings differ"):
            verify_reconciliation_findings_projection(
                tampered, attempts,
                ["experiment-registry/storage-receipts/" + "b" * 64 + ".json"],
            )


if __name__ == "__main__":
    unittest.main()
