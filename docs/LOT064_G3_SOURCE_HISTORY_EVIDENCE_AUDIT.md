# G3 Source-History Evidence Audit (2026-12-04)

This report records an independent read-only audit of the source and destination workflow artifacts. It does not import or modify registry state.

## Exact source and destination artifacts

Source workflow run: `45570018071`, attempt 1, workflow `.github/workflows/subset-research.yml`, workflow ID `423307604`, branch `feat/lot-064-g3-runtime-binding-isolated`, checked-out SHA `de3bb0ac72338d5de8fb7c8852f4cb7957dce653`.

- Primary artifact ID `15030369396`, name `exact-subset-rolling-origin-attempt-1`, 190,998,705 bytes, ZIP SHA-256 `5204aca9d5eef182ee128e22ac22552812385f56739cb774aa710fcde3c82550`.
- Separate read-only reconciliation artifact ID `15032087697`, name `g3-execution-reconciliation-attempt-1`, 5,287 bytes, ZIP SHA-256 `874810d62cf8361174208e1f7378735f2724fed47f4b5b527629a2e4983cb48d`.
- Source `experiment-registry/events.jsonl`: 23,766 bytes, SHA-256 `9b2c5215381b8bda08bb54013caf11d709fdb0584783e713b210305657a70460`; 21 events, 8 starts, 8 terminal events, 4 artifact-commit events, 1 registration.
- Source reconciliation report: 44,526 bytes, SHA-256 `995e582a6d52c4feddaad08e373864df9fbd4d108eb6ed3d2c215872688a1f25`; read-only, 123 findings, 8 registered execution attempts.

Destination G3-02 workflow run: `45977484082`, branch `feat/lottery-g3-g3-acceptance-20261127`, SHA `5aff5ddd37d49c33a6062559e446daba4d870561`.

- Primary artifact ID `15201010273`, 39,204,664 bytes, ZIP SHA-256 `232102dcea39e87dde93d97dcb1e8660d37f3d388deff65925176470d644b6f0`.
- Destination event log: 7,653 bytes, SHA-256 `6597df5187504aabab497c30961b941fd2bc6e74be9b873d9879479e2b87bb8a`; 7 events, 2 starts, 2 terminal events, 1 artifact-commit event.
- Destination reconciliation report: read-only, 129 findings, 2 registered execution attempts.

## Parent registration and attempt delta

The parent experiment registration `29c9862ab6cb56d0aed0bcfa4eb34fc50bd2e5224b67e4398aba855f5407dce9` is byte-identical in the source and destination artifacts (24,798 bytes; SHA-256 `bbf38b49f88b5e22b7c64ae14399244e650ecaa95b661962848944c4483f5998`).

The destination already contains the historical imported attempt `imported-actions-44685498725-attempt-1`. It semantically matches the corresponding source attempt on execution context, config, source metadata digest, source timestamps, source run URL, result/artifact digests, artifact ID/ZIP digest, scientific status, and eligibility. The source and destination verification-receipt digests differ because each registry independently verified the same source evidence. That difference is expected and must be retained; verification receipt instance IDs are excluded from semantic attempt identity, not discarded from provenance.

The source parent history has 8 attempts; destination parent history has 1. Therefore exactly 7 attempts are missing from the destination parent projection:

- 3 `runner_error` attempts.
- 4 `succeeded` attempts.
- 1 pre-existing `completed_uncommitted` attempt is already represented and must be deduplicated, not appended again.

## LOT-065 receipt audit

For the four source attempts marked `succeeded`, all 20 output-object chains were independently checked against the archived evidence:

- canonical storage-receipt bundle and digest;
- exact output filename coverage from the `artifacts_committed` event;
- stage manifest, semantic validation receipt, and immutable commit receipt;
- content-addressed object bytes, exact byte length and SHA-256;
- publication receipt and published pointer cross-links.

All 4 successful attempts had 5 output objects each, and all 20 chains verified.

Three additional receipt bundles exist for the three `runner_error` attempts. They are not referenced by successful artifact-commit events. The source reconciliation report explicitly flags `storage_bundle_for_failed_execution` for all three, plus missing artifact-commit events for two and a legacy-first-run missing-commit finding for the first. These remain failed/uncommitted evidence and must never be promoted to success or treated as committed artifacts.

## Import constraints

1. Preserve the source ZIP, reconciliation ZIP, event log, registration bytes, and receipts as immutable content-addressed evidence.
2. Do not splice the source event log into the destination hash chain.
3. Append a single destination source-history import event bound to the envelope and both source artifact digests.
4. Replay the source event chain and reconstruct all 8 attempts; semantically deduplicate the existing historical import and project exactly 7 newly represented attempts.
5. Keep the three failed attempts failed and report their leftover storage bundles as uncommitted evidence.
6. Reconciliation remains read-only. No evaluator rerun, budget reset, artifact rewrite, threshold relaxation, Champion mutation, or serving activation is permitted.

This is evidence verification, not an import receipt and not G3 acceptance.
