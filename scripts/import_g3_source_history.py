"""Import the pinned G3 source registry history without rerunning evaluation.

Default mode verifies all pinned GitHub metadata and archive evidence, then
prints a dry-run summary. --apply appends one source_history_imported event to
the restored G3-02 destination registry. No evaluator, model fit, or lottery
prediction code is invoked.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from typing import Any

from lottery.experiment_registry import ExperimentRegistry, ExperimentRegistryError
from lottery.source_history import (
    derive_attempt_inventory, verify_event_chain, verify_source_archive,
    verify_reconciliation_findings_projection, verify_zip_bytes,
)
from lottery.subset_model.artifact import canonicalize


API = "https://api.github.com"
REPOSITORY = "Be90nia/Lottery"
REPOSITORY_ID = 1461523125
WORKFLOW_ID = 423307604
WORKFLOW_PATH = ".github/workflows/subset-research.yml"

SOURCE_RUN_ID = 45570018071
SOURCE_RUN_ATTEMPT = 1
SOURCE_RUN_NUMBER = 124
SOURCE_BRANCH = "feat/lot-064-g3-runtime-binding-isolated"
SOURCE_SHA = "de3bb0ac72338d5de8fb7c8852f4cb7957dce653"
SOURCE_EVENT = "push"
SOURCE_PRIMARY_ARTIFACT_ID = 15030369396
SOURCE_PRIMARY_ARTIFACT_NAME = "exact-subset-rolling-origin-attempt-1"
SOURCE_PRIMARY_ARTIFACT_SIZE = 190998705
SOURCE_PRIMARY_ARTIFACT_SHA256 = "5204aca9d5eef182ee128e22ac22552812385f56739cb774aa710fcde3c82550"
SOURCE_RECONCILIATION_ARTIFACT_ID = 15032087697
SOURCE_RECONCILIATION_ARTIFACT_NAME = "g3-execution-reconciliation-attempt-1"
SOURCE_RECONCILIATION_ARTIFACT_SIZE = 5287
SOURCE_RECONCILIATION_ARTIFACT_SHA256 = "874810d62cf8361174208e1f7378735f2724fed47f4b5b527629a2e4983cb48d"
SOURCE_EVALUATOR_JOB_ID = 139180975132
SOURCE_RECONCILIATION_JOB_ID = 139269642756

DESTINATION_RUN_ID = 45977484082
DESTINATION_RUN_ATTEMPT = 1
DESTINATION_RUN_NUMBER = 130
DESTINATION_BRANCH = "feat/lottery-g3-g3-acceptance-20261127"
DESTINATION_SHA = "5aff5ddd37d49c33a6062559e446daba4d870561"
DESTINATION_ARTIFACT_ID = 15201010273
DESTINATION_ARTIFACT_NAME = "exact-subset-rolling-origin-attempt-1"
DESTINATION_ARTIFACT_SIZE = 39204664
DESTINATION_ARTIFACT_SHA256 = "232102dcea39e87dde93d97dcb1e8660d37f3d388deff65925176470d644b6f0"
DESTINATION_EVENTS_SIZE = 7653
DESTINATION_EVENTS_SHA256 = "6597df5187504aabab497c30961b941fd2bc6e74be9b873d9879479e2b87bb8a"
PARENT_EXPERIMENT_ID = "29c9862ab6cb56d0aed0bcfa4eb34fc50bd2e5224b67e4398aba855f5407dce9"
PARENT_REGISTRATION_SIZE = 24798
PARENT_REGISTRATION_SHA256 = "bbf38b49f88b5e22b7c64ae14399244e650ecaa95b661962848944c4483f5998"

# The pinned 190 MB source ZIP expands to ~2.055 GB because it retains
# immutable staging and object-store evidence. Keep the generic ZIP verifier's
# 1 GiB default; grant this exact audited source path a separate hard ceiling.
SOURCE_ARCHIVE_MAX_UNCOMPRESSED_BYTES = 2_250_000_000


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _api_json(url: str, token: str) -> dict[str, Any]:
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urlopen(request, timeout=60) as response:
        value = json.loads(response.read())
    if not isinstance(value, dict):
        raise ValueError(f"GitHub API returned a non-object response: {url}")
    return value


def _download_artifact(url: str, token: str) -> bytes:
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    opener = build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=180) as response:
            return response.read()
    except HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise
        location = exc.headers.get("Location")
        if not location:
            raise ValueError("GitHub artifact download redirect omitted Location")
        # Never forward the bearer token to the signed blob host.
        with urlopen(location, timeout=180) as response:
            return response.read()


def _artifact_metadata(item: dict[str, Any]) -> dict[str, Any]:
    workflow = item.get("workflow_run") or {}
    return {
        "id": item.get("id"),
        "name": item.get("name"),
        "size_in_bytes": item.get("size_in_bytes"),
        "digest": item.get("digest"),
        "expired": item.get("expired"),
        "workflow_run_id": workflow.get("id"),
        "workflow_repository_id": workflow.get("repository_id"),
        "workflow_head_branch": workflow.get("head_branch"),
        "workflow_head_sha": workflow.get("head_sha"),
    }


def _verify_source_github_metadata(token: str):
    run = _api_json(f"{API}/repos/{REPOSITORY}/actions/runs/{SOURCE_RUN_ID}", token)
    if (run.get("id") != SOURCE_RUN_ID
            or run.get("run_attempt") != SOURCE_RUN_ATTEMPT
            or run.get("run_number") != SOURCE_RUN_NUMBER
            or run.get("workflow_id") != WORKFLOW_ID
            or run.get("path") != WORKFLOW_PATH
            or run.get("event") != SOURCE_EVENT
            or run.get("head_branch") != SOURCE_BRANCH
            or run.get("head_sha") != SOURCE_SHA
            or run.get("status") != "completed"
            or run.get("conclusion") != "success"
            or str(run.get("repository", {}).get("id")) != str(REPOSITORY_ID)):
        raise ValueError("pinned source workflow run metadata no longer matches the audited source run")

    artifact_payload = _api_json(
        f"{API}/repos/{REPOSITORY}/actions/runs/{SOURCE_RUN_ID}/artifacts?per_page=100",
        token,
    )
    artifacts = artifact_payload.get("artifacts")
    if not isinstance(artifacts, list):
        raise ValueError("GitHub source artifact response is malformed")
    by_id = {item.get("id"): item for item in artifacts if isinstance(item, dict)}
    primary = by_id.get(SOURCE_PRIMARY_ARTIFACT_ID)
    reconciliation = by_id.get(SOURCE_RECONCILIATION_ARTIFACT_ID)
    if primary is None or reconciliation is None:
        raise ValueError("one or more pinned source artifacts are missing")
    for item, artifact_id, name, size, digest in (
        (primary, SOURCE_PRIMARY_ARTIFACT_ID, SOURCE_PRIMARY_ARTIFACT_NAME,
         SOURCE_PRIMARY_ARTIFACT_SIZE, SOURCE_PRIMARY_ARTIFACT_SHA256),
        (reconciliation, SOURCE_RECONCILIATION_ARTIFACT_ID,
         SOURCE_RECONCILIATION_ARTIFACT_NAME, SOURCE_RECONCILIATION_ARTIFACT_SIZE,
         SOURCE_RECONCILIATION_ARTIFACT_SHA256),
    ):
        metadata = _artifact_metadata(item)
        if (metadata["id"] != artifact_id or metadata["name"] != name
                or metadata["size_in_bytes"] != size
                or str(metadata["digest"]).removeprefix("sha256:") != digest
                or metadata["expired"] is not False
                or metadata["workflow_run_id"] != SOURCE_RUN_ID
                or str(metadata["workflow_repository_id"]) != str(REPOSITORY_ID)
                or metadata["workflow_head_branch"] != SOURCE_BRANCH
                or metadata["workflow_head_sha"] != SOURCE_SHA):
            raise ValueError(f"pinned source artifact metadata mismatch: {artifact_id}")

    job_payload = _api_json(
        f"{API}/repos/{REPOSITORY}/actions/runs/{SOURCE_RUN_ID}/jobs?per_page=100",
        token,
    )
    jobs = job_payload.get("jobs")
    if not isinstance(jobs, list):
        raise ValueError("GitHub source job response is malformed")
    by_name = {item.get("name"): item for item in jobs if isinstance(item, dict)}
    evaluator = by_name.get("full-rolling-origin")
    reconciliation_job = by_name.get("reconcile")
    if (evaluator is None or reconciliation_job is None
            or evaluator.get("id") != SOURCE_EVALUATOR_JOB_ID
            or reconciliation_job.get("id") != SOURCE_RECONCILIATION_JOB_ID
            or evaluator.get("status") != "completed" or evaluator.get("conclusion") != "success"
            or reconciliation_job.get("status") != "completed"
            or reconciliation_job.get("conclusion") != "success"):
        raise ValueError("source evaluator or reconciliation job did not complete successfully")

    source_identity = {
        "repository": REPOSITORY,
        "repository_id": REPOSITORY_ID,
        "workflow_id": WORKFLOW_ID,
        "workflow_path": WORKFLOW_PATH,
        "run_id": SOURCE_RUN_ID,
        "run_attempt": SOURCE_RUN_ATTEMPT,
        "run_number": SOURCE_RUN_NUMBER,
        "event": SOURCE_EVENT,
        "ref": f"refs/heads/{SOURCE_BRANCH}",
        "sha": SOURCE_SHA,
        "run_url": run.get("html_url"),
    }
    run_meta = {
        "id": run["id"], "run_attempt": run["run_attempt"],
        "run_number": run["run_number"], "workflow_id": run["workflow_id"],
        "path": run["path"], "event": run["event"],
        "head_branch": run["head_branch"], "head_sha": run["head_sha"],
        "status": run["status"], "conclusion": run["conclusion"],
        "repository_id": run["repository"]["id"], "html_url": run["html_url"],
    }
    evaluator_meta = {
        "id": evaluator["id"], "name": evaluator["name"],
        "status": evaluator["status"], "conclusion": evaluator["conclusion"],
    }
    reconciliation_job_meta = {
        "id": reconciliation_job["id"], "name": reconciliation_job["name"],
        "status": reconciliation_job["status"], "conclusion": reconciliation_job["conclusion"],
    }
    primary_meta = _artifact_metadata(primary)
    reconciliation_meta = _artifact_metadata(reconciliation)
    metadata_body = {
        "run": run_meta, "primary_artifact": primary_meta,
        "reconciliation_artifact": reconciliation_meta,
        "evaluator_job": evaluator_meta,
        "reconciliation_job": reconciliation_job_meta,
    }
    github_verification = {
        "schema": "lottery.github-actions-source-verification/v1",
        "verifier_id": "lottery.github-actions-api-metadata/v1",
        **metadata_body,
        "metadata_sha256": _sha(canonicalize(metadata_body)),
    }
    return source_identity, primary, reconciliation, github_verification


def _verify_destination_base(token: str, registry_root: Path, import_id: str | None):
    run = _api_json(f"{API}/repos/{REPOSITORY}/actions/runs/{DESTINATION_RUN_ID}", token)
    if (run.get("id") != DESTINATION_RUN_ID
            or run.get("run_attempt") != DESTINATION_RUN_ATTEMPT
            or run.get("run_number") != DESTINATION_RUN_NUMBER
            or run.get("workflow_id") != WORKFLOW_ID
            or run.get("path") != WORKFLOW_PATH
            or run.get("head_branch") != DESTINATION_BRANCH
            or run.get("head_sha") != DESTINATION_SHA
            or run.get("status") != "completed" or run.get("conclusion") != "success"
            or str(run.get("repository", {}).get("id")) != str(REPOSITORY_ID)):
        raise ValueError("pinned G3-02 destination run metadata mismatch")
    artifact_payload = _api_json(
        f"{API}/repos/{REPOSITORY}/actions/runs/{DESTINATION_RUN_ID}/artifacts?per_page=100",
        token,
    )
    artifacts = artifact_payload.get("artifacts")
    if not isinstance(artifacts, list):
        raise ValueError("GitHub destination artifact response is malformed")
    matches = [item for item in artifacts if item.get("id") == DESTINATION_ARTIFACT_ID]
    if len(matches) != 1:
        raise ValueError("pinned G3-02 destination artifact is missing or ambiguous")
    item = matches[0]
    if (item.get("name") != DESTINATION_ARTIFACT_NAME
            or item.get("size_in_bytes") != DESTINATION_ARTIFACT_SIZE
            or str(item.get("digest", "")).removeprefix("sha256:") != DESTINATION_ARTIFACT_SHA256
            or item.get("expired") is not False):
        raise ValueError("pinned G3-02 destination artifact metadata mismatch")

    events_path = registry_root / "events.jsonl"
    registration_path = registry_root / "registrations" / f"{PARENT_EXPERIMENT_ID}.json"
    events_raw = events_path.read_bytes()
    registration_raw = registration_path.read_bytes()
    registry = ExperimentRegistry(registry_root)
    snapshot = registry.snapshot()
    if (len(registration_raw) != PARENT_REGISTRATION_SIZE
            or _sha(registration_raw) != PARENT_REGISTRATION_SHA256
            or PARENT_EXPERIMENT_ID not in snapshot["experiments"]):
        raise ValueError("restored G3-02 parent registration differs from the audited destination artifact")
    if import_id is not None and import_id not in snapshot.get("imported_histories", {}):
        if (len(events_raw) != DESTINATION_EVENTS_SIZE
                or _sha(events_raw) != DESTINATION_EVENTS_SHA256
                or snapshot["event_count"] != 7):
            raise ValueError("restored G3-02 registry is not the pinned pre-import baseline")
    return snapshot


def _verify_live_unbound_workflow_runs(findings: list[dict[str, Any]], token: str) -> None:
    """Recheck each archived unbound-run finding against its exact Actions attempt."""
    def verify(finding: dict[str, Any]) -> None:
        run_id = finding["run_id"]
        attempt = finding["run_attempt"]
        run = _api_json(
            f"{API}/repos/{REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}",
            token,
        )
        actual_path = run.get("path")
        if isinstance(actual_path, str):
            actual_path = actual_path.split("@", 1)[0]
        checks = {
            "id": run_id,
            "run_attempt": attempt,
            "status": finding["status"],
            "conclusion": finding["conclusion"],
            "head_sha": finding["head_sha"],
            "html_url": finding["html_url"],
            "workflow_id": WORKFLOW_ID,
            "path": WORKFLOW_PATH,
        }
        actual = dict(run)
        actual["path"] = actual_path
        mismatches = {
            key: {"expected": value, "actual": actual.get(key)}
            for key, value in checks.items() if actual.get(key) != value
        }
        if str(run.get("repository", {}).get("id")) != str(REPOSITORY_ID):
            mismatches["repository_id"] = {
                "expected": str(REPOSITORY_ID),
                "actual": str(run.get("repository", {}).get("id")),
            }
        if mismatches:
            raise ValueError(
                f"archived unbound workflow-run finding no longer matches live Actions attempt {run_id}/{attempt}: {mismatches}"
            )

    # Bounded concurrency keeps this 116-run audit comfortably below API
    # rate limits while avoiding a long serial wait.
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(verify, findings))


def _build_envelope(
    source_identity: dict[str, Any],
    primary_metadata: dict[str, Any],
    reconciliation_metadata: dict[str, Any],
    github_verification: dict[str, Any],
    primary_zip: bytes,
    reconciliation_zip: bytes,
    token: str,
) -> dict[str, Any]:
    primary_members = verify_zip_bytes(
        primary_zip,
        expected_sha256=SOURCE_PRIMARY_ARTIFACT_SHA256,
        expected_byte_length=SOURCE_PRIMARY_ARTIFACT_SIZE,
        max_uncompressed_bytes=SOURCE_ARCHIVE_MAX_UNCOMPRESSED_BYTES,
    )
    events_raw = primary_members.get("experiment-registry/events.jsonl")
    if events_raw is None:
        raise ValueError("source artifact is missing experiment-registry/events.jsonl")
    chain = verify_event_chain(events_raw)
    registrations = []
    for path, raw in primary_members.items():
        prefix = "experiment-registry/registrations/"
        if not path.startswith(prefix) or not path.endswith(".json"):
            continue
        experiment_id = Path(path).stem
        record = json.loads(raw)
        if (record.get("experiment_id") != experiment_id
                or record.get("spec_sha256") != experiment_id):
            raise ValueError(f"source registration identity mismatch: {experiment_id}")
        registrations.append({"experiment_id": experiment_id, "spec_sha256": experiment_id})
    registrations.sort(key=lambda item: item["experiment_id"])
    if not registrations:
        raise ValueError("source registry contains no immutable registrations")

    reconciliation_members = verify_zip_bytes(
        reconciliation_zip,
        expected_sha256=SOURCE_RECONCILIATION_ARTIFACT_SHA256,
        expected_byte_length=SOURCE_RECONCILIATION_ARTIFACT_SIZE,
    )
    report_raw = reconciliation_members.get("g3-execution-reconciliation.json")
    if report_raw is None:
        raise ValueError("source reconciliation artifact is missing its declared report")
    report = json.loads(report_raw)
    if report.get("mode") != "read_only":
        raise ValueError("source reconciliation report is not read-only")

    artifact_identity = {
        "artifact_id": SOURCE_PRIMARY_ARTIFACT_ID,
        "artifact_name": SOURCE_PRIMARY_ARTIFACT_NAME,
        "zip_sha256": SOURCE_PRIMARY_ARTIFACT_SHA256,
        "byte_length": SOURCE_PRIMARY_ARTIFACT_SIZE,
    }
    reconciliation_identity = {
        "artifact_id": SOURCE_RECONCILIATION_ARTIFACT_ID,
        "artifact_name": SOURCE_RECONCILIATION_ARTIFACT_NAME,
        "zip_sha256": SOURCE_RECONCILIATION_ARTIFACT_SHA256,
        "byte_length": SOURCE_RECONCILIATION_ARTIFACT_SIZE,
        "report_path": "g3-execution-reconciliation.json",
        "report_sha256": _sha(report_raw),
        "report_byte_length": len(report_raw),
        "finding_count": report["finding_count"],
        "registry_event_count": report["registry_event_count"],
        "registered_execution_attempt_count": report["registered_execution_attempt_count"],
        "mode": report["mode"],
    }
    registry_identity = {
        "events_path": "events.jsonl",
        "events_sha256": chain["events_sha256"],
        "byte_length": chain["byte_length"],
        "event_count": chain["event_count"],
        "head_event_hash": chain["head_event_hash"],
    }
    identity = {
        "source_identity": source_identity,
        "artifact_identity": artifact_identity,
        "reconciliation_identity": reconciliation_identity,
        "registry_identity": registry_identity,
        "registration_inventory": registrations,
    }
    envelope = {
        "schema": "lottery.experiment-source-history-import/v1",
        **identity,
        "github_verification": github_verification,
        "attempt_inventory": derive_attempt_inventory(events_raw),
        "source_registry_import_id": _sha(canonicalize(identity)),
    }
    verified = verify_source_archive(
        primary_zip, envelope, reconciliation_zip,
        verified_primary_members=primary_members,
    )
    unbound_findings = verify_reconciliation_findings_projection(
        report, envelope["attempt_inventory"],
        verified["lot065_receipt_audit"]["unreferenced_receipt_bundles"],
    )
    _verify_live_unbound_workflow_runs(unbound_findings, token)
    return envelope


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry-root", type=Path, required=True)
    parser.add_argument("--token-env", default="GITHUB_TOKEN")
    parser.add_argument("--apply", action="store_true", help="append the verified import event; default is dry-run")
    parser.add_argument("--actor", default="g3-source-history-import-workflow")
    args = parser.parse_args()
    token = os.environ.get(args.token_env) or os.environ.get("GH_TOKEN")
    if not token:
        raise SystemExit("GITHUB_TOKEN (Actions: read) is required")

    source_identity, primary_metadata, reconciliation_metadata, github_verification = (
        _verify_source_github_metadata(token)
    )
    # Validate destination base before downloading the large source artifact.
    destination_snapshot = _verify_destination_base(token, args.registry_root, None)

    primary_zip = _download_artifact(primary_metadata["archive_download_url"], token)
    reconciliation_zip = _download_artifact(reconciliation_metadata["archive_download_url"], token)
    envelope = _build_envelope(
        source_identity, primary_metadata, reconciliation_metadata,
        github_verification, primary_zip, reconciliation_zip, token,
    )
    import_id = envelope["source_registry_import_id"]
    destination_snapshot = _verify_destination_base(token, args.registry_root, import_id)

    print(json.dumps({
        "mode": "apply" if args.apply else "dry_run",
        "source_registry_import_id": import_id,
        "source_run_id": SOURCE_RUN_ID,
        "source_event_count": envelope["registry_identity"]["event_count"],
        "source_attempt_count": len(envelope["attempt_inventory"]),
        "source_registration_count": len(envelope["registration_inventory"]),
        "source_verified_successful_attempt_count": sum(
            1 for item in envelope["attempt_inventory"] if item["terminal_status"] == "succeeded"
        ),
        "source_failed_attempt_count": sum(
            1 for item in envelope["attempt_inventory"] if item["terminal_status"] == "runner_error"
        ),
        "destination_event_count_before": destination_snapshot["event_count"],
        "destination_parent_attempt_count_before": len(
            destination_snapshot["experiments"][PARENT_EXPERIMENT_ID]["attempts"]
        ),
        "source_zip_sha256": SOURCE_PRIMARY_ARTIFACT_SHA256,
        "reconciliation_zip_sha256": SOURCE_RECONCILIATION_ARTIFACT_SHA256,
    }, sort_keys=True, indent=2))

    if not args.apply:
        return 0
    registry = ExperimentRegistry(args.registry_root)
    receipt = registry.import_source_history(
        envelope=envelope,
        source_archive=primary_zip,
        reconciliation_archive=reconciliation_zip,
        actor=args.actor,
    )
    print(json.dumps(receipt, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
