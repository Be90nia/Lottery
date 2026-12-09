# LOT-064 G3 Cross-Branch Source-History Import v1

Status: implementation contract; no historical import has been executed by this change.

## Problem statement

The G3-02 destination registry restored from the 2026-11-27 branch contains the same immutable parent registration as the 2026-11-25 source registry, but omits seven already-recorded parent attempts. The verified source snapshot is run `45570018071`, artifact `15030369396`. Its event log is a byte-identical append-only extension of run `45569227840` (18 events), and contains 21 events / 8 starts / 8 terminal events / 4 artifact commits. The destination G3-02 snapshot contains 7 events / 2 starts. The missing attempts are three `runner_error` and four `succeeded` attempts. Existing source and destination artifacts are immutable.

This import must preserve the original source chain as a separately verifiable object. It must not concatenate source event lines into the destination event log, re-hash/rewrite either chain, fabricate commit events, or turn failed attempts into success.

## Import envelope

Introduce a closed schema `lottery.experiment-source-history-import/v1`. One canonical envelope per source snapshot contains:

- Source identity: repository full name and numeric ID, workflow ID/path, run ID/attempt/number, event, branch/ref, checked-out SHA, and run URL.
- GitHub metadata verification receipt: exact run metadata, both artifact metadata records, evaluator/reconciliation job IDs and successful conclusions, plus a canonical metadata digest. The receipt is deterministic across retries; the append event records the import time.
- Primary and reconciliation artifact identities: artifact ID/name, exact ZIP SHA-256 and byte length, and exact reconciliation-report SHA-256/byte length and read-only counts.
- Exact source registry identity: source `events.jsonl` SHA-256 and byte length, event count, head event hash, source registry schema/runtime identity.
- Exact source registration inventory: experiment IDs and canonical registration/spec digests.
- Recomputed attempt inventory: experiment ID, attempt ID, config digest, execution ID/context, source start/terminal timestamps, terminal status/failure code, result/artifact digests, and artifact-commit event identity where present.
- Source storage-receipt bundle digest and exact output filename set for committed executions.
- Deterministic `source_registry_import_id`: SHA-256 over canonical source identity + primary ZIP identity + reconciliation ZIP/report identity + event-log identity + source registration inventory. The GitHub verification receipt is bound by the envelope digest but its receipt-instance metadata is excluded from the deterministic import ID.

The envelope references immutable content-addressed copies of the original ZIP, source event log, registration files, verification metadata, and source reconciliation report. File writes use no-clobber semantics and verify bytes after writing.

## Verification before append

1. Fetch live GitHub run, attempt, job, and artifact metadata. Require exact repository/workflow/run/attempt/ref/SHA/artifact identity; require artifact not expired and exact artifact name, ZIP digest, and byte length.
2. Verify downloaded ZIP SHA-256 and byte length before extraction. Reject unsafe paths, duplicate ZIP members, symlinks, traversal, and unlisted/unexpected evidence files. The pinned primary source ZIP is 190,998,705 bytes and expands to 2,054,390,430 bytes; the import and registry-replay paths therefore apply a shared source-specific 2.25 GB uncompressed ceiling while retaining the generic verifier's 1 GiB default. The import path reuses the already-verified extracted member map for subsequent archive checks to avoid a second full decompression. A regression test asserts that append preflight and subsequent registry replay both pass the dedicated bound.
3. Parse source event log using strict JSON/JCS; validate every closed event schema, UTC timestamp, previous hash, event hash, and unique event identity.
4. Rebuild source registry projection using the source registration/spec bytes and existing LOT-065 verifier. Validate all registration hashes and all trial-start/terminal pairings.
5. For every successful execution, independently verify artifact-commit event, receipt bundle, each stage/semantic-validation/commit/publication/read-back receipt, pointer cross-link, object byte length and SHA-256, exact manifest output coverage, and source workflow evaluator job success.
6. For failed/cancelled/timeout/abandoned attempts, preserve the exact terminal status and failure code. Any leftover staged/committed objects remain evidence/warnings; never invent a successful commit.
7. Verify source reconciliation report and independently recompute its findings against the same source registry and live Actions metadata. A source report is not trusted merely because it was uploaded.

## Append-only destination semantics

Add one new event type `source_history_imported` to the destination hash chain. The event binds the import ID, source envelope digest, primary source ZIP digest, reconciliation ZIP digest, exact registration inventory digest, and exact source attempt inventory digest. Replay re-verifies the GitHub metadata receipt, both archives, source event chain, registrations, and LOT-065 receipts. Source event bytes remain nested immutable evidence and are never spliced into the destination chain.

Replay independently resolves every referenced object, revalidates the envelope and source chain, and recomputes its attempt projection. Imported attempts are exposed in a separate `imported_histories` projection; local attempts remain in `attempts`. Reconciliation/global accounting includes both, while preserving origin and source timestamps.

### Duplicate and conflict rules

- Same import ID + same envelope/object digests: idempotent replay; return the original import receipt.
- Same source run/attempt and same immutable semantic identity tuple (source metadata digest, execution ID/context, config digest, source start/terminal timestamps, result/artifact/ZIP digests): classify as already represented. Keep both independently generated verification receipts; do not append a second trial start.
- Same source run/attempt or execution ID with any differing immutable identity field: hard conflict.
- A second source snapshot that is a valid byte-prefix extension of a previously imported source chain is a distinct import envelope. Verify prefix identity and append a new import event that references the superset; do not mutate the earlier envelope.
- Overlapping attempts across source snapshots are semantically deduplicated in the projection, but both source snapshots and their verification receipts remain retained.

## Budget interaction

Do not retroactively apply v2 execution budgets to historical v1 registrations. For v2 registrations, imported `trial_started` attempts count toward the immutable budget exactly once by semantic source-attempt identity. Budget validation occurs under the same ledger lock as import-event append and during replay. An import that would exceed a v2 budget fails closed before any destination event is appended. Idempotent duplicate imports do not consume another slot.

## Crash consistency

Stage all source objects and the canonical envelope first. Verify the staged bytes, then atomically append the single destination import event under the registry ledger lock. If a crash occurs before append, staged objects are unreferenced and reported read-only; retry may safely reuse only byte-identical objects. If a crash occurs after append, replay must resolve and verify all objects. No automatic repair or deletion is performed by reconciliation.

## Required tests

- Valid source import with 3 failed + 4 successful missing attempts; exact source chain preserved.
- ZIP digest/length, artifact metadata, workflow identity, attempt number, ref/SHA, event chain, registration digest, source receipt, pointer, output coverage and object tamper rejection.
- Unsafe ZIP members, duplicate paths, symlinks, path traversal and missing objects rejected.
- Failed attempts remain failed; successful attempts require all LOT-065 receipts.
- Exact duplicate import idempotency; semantic duplicate with distinct local verification receipt; conflicting duplicate hard failure.
- Prefix/superset source snapshot continuity and overlapping attempt projection.
- V2 budget accounting for imported starts, concurrent imports under one lock, and replay rejection of budget overrun.
- Crash before append and after append; orphaned immutable objects reported without mutation.
- Read-only reconciliation reports missing/corrupt source objects and does not repair evidence.

## Explicit non-goals

No full evaluator rerun, no historical registration/event/artifact mutation, no LOT-042 access, no threshold relaxation, no Champion mutation, no model promotion, no serving activation, and no claim of predictive advantage. The G3-02 scientific result remains exploratory and fails its front-zone EWMA non-regression gate.


## Implemented verification and controlled entry point

The isolated branch now contains:

- `src/lottery/source_history.py`: bounded ZIP verification, closed event-schema/hash-chain replay, exact registration-object checks, source reconciliation artifact binding, LOT-065 success-receipt verification, prefix-extension verification, and semantic attempt identity.
- `ExperimentRegistry.import_source_history`: immutable source envelope/archive storage, one append-only `source_history_imported` event, replay projection, semantic duplicate handling, and v2 budget accounting.
- `scripts/import_g3_source_history.py`: pinned GitHub API verification for source run `45570018071`, primary artifact `15030369396`, reconciliation artifact `15032087697`, and G3-02 destination baseline run `45977484082`. Default mode is dry-run; `--apply` is required to append.
- `.github/workflows/g3-source-history-import.yml`: manual-only workflow on the isolated import branch. It does not run the evaluator. Its `apply` input defaults to false and its Actions permission is scoped read-only.

No import workflow has been dispatched. The source and destination artifacts remain unchanged until an explicit apply dispatch is approved and completed.

## Independent reconciliation-findings verification

The import path now verifies the source reconciliation findings rather than accepting the uploaded report on digest/count alone:

- It reconstructs the seven registry-derived findings from the exact source attempt inventory and the LOT-065 orphan-receipt inventory: three failed-execution storage bundles, two non-legacy missing artifact-commit events, one legacy-first-G3 missing commit event, and one historical completed-uncommitted attempt.
- It requires the 116 `workflow_run_without_registry_binding` findings to be unique and disjoint from the eight registered execution run IDs, and verifies that the resulting 124-run inventory matches the archived scan count.
- It re-fetches each of those 116 exact Actions run attempts with bounded concurrency and compares repository, workflow ID/path, run ID/attempt, status, conclusion, checked-out SHA, and run URL against the archived finding.

This verification code has been added but is not yet exercised against the live 116-run set by the dedicated workflow. The dry-run must complete successfully before any apply dispatch. The archived finding report remains immutable evidence; this new check is an independent verification pass, not a rewrite of the report.
