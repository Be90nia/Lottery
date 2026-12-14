# G3 Confirmatory Admission — Protected Trust Boundary

Status: implementation contract; not an authorization to execute a confirmatory trial.

## 1. Current state and security claim

The current LOT-064 v2 implementation establishes:
- canonical preregistration bytes and a content-addressed experiment ID;
- a content-addressed approval-receipt blob whose SHA-256 and experiment/spec binding are checked during registry replay;
- an exact trial-plan, snapshot, cutoff, target-ID and LOT-055 protocol binding.

It does **not** establish who approved the registration. A digest is an integrity identifier, not a signature verification result. The registration-time `approval_verifier` is supplied by the caller and is not a runtime trust root. The current runner's non-null digest check is therefore not an authorization check.

No confirmatory admission may be enabled until the controls below exist and are independently tested.

## 2. Trust architecture

Separate three objects and three responsibilities:

1. **Approval receipt (untrusted data):** immutable canonical JSON stored by digest. It binds the exact experiment/spec/LOT-055 protocol digests and carries the approval claims required by the selected protected policy (approver identity/role or an equivalent trusted approval reference, policy version, issue time and expiry where applicable). Registry contents never define the trusted policy.
2. **Protected verifier configuration (trusted boundary):** an adapter and policy supplied by the protected execution environment, not by registry data, workflow-dispatch inputs, or the checked-out PR branch. The concrete verifier may use a protected GitHub Environment approval, an externally verified approval record, or a signature/key mechanism if the deployment threat model requires it. A user-facing identity system or mandatory KMS is not an MVP prerequisite; do not introduce one merely to satisfy this contract.
3. **Runtime verifier (trusted code path):** resolves the receipt by its digest, re-hashes the exact canonical bytes, and asks the protected verifier to authenticate the approval and enforce the applicable approver role, policy version, validity/expiry and revocation rules. The trust root and policy must not be caller-controlled. A plain boolean callback supplied by an untrusted caller is not a protected verifier.

The verifier returns a structured, non-ambiguous decision containing receipt digest, approval principal/reference, effective role or policy decision, policy version, verification timestamp and trust-configuration identity. It must not return PASS for unavailable, malformed, stale, revoked, unsupported, or indeterminate state.

**Current implementation limitation:** the runner's injected callback currently gates on literal `True` and does not yet persist a structured verification attestation in the trial-start event/run receipt. This is not sufficient for the final audit contract. Before wiring the protected adapter or enabling confirmatory execution, extend the result to a closed attestation schema and bind its digest, verifier/policy identity, principal/role and verification time to the append-only trial-start event and downstream run receipt. Until then the CLI remains unable to admit confirmatory runs.

Use the repository's existing dependency-free offline MVP wherever possible. Add cryptographic primitives, signer-key management or KMS only if the chosen protected approval mechanism requires them and the threat model justifies them. Never silently treat a SHA-256 receipt digest as authentication. Test trust configuration must be isolated from production.

## 3. Admission sequence

The confirmatory path must execute this order:

1. Validate trusted GitHub execution context and protected workflow/environment identity. Expected repository name/ID, workflow ID/path, event/ref/job allowlist and environment identity must be loaded from protected runtime configuration; do not accept these expected values as caller-supplied `start_trial()` arguments.
2. Replay the append-only registry and validate registration/spec/protocol hashes.
3. Resolve the exact approval receipt by `approval_sha256`; verify canonical bytes and digest.
4. Authenticate the approval through the protected verifier and evaluate all applicable policy claims against its externally provisioned trust configuration.
5. Re-check exact `experiment_id`, `spec_sha256`, LOT-055 protocol digest, trial-plan digest, signer role, policy version, expiry and revocation.
6. Validate frozen snapshot digest, cutoff, exact target IDs and target-manifest digest.
7. `ExperimentRegistry.start_trial()` itself must enforce the protected verifier contract for v2 confirmatory specs, so callers cannot bypass the runner. Fetch external approval/revocation evidence with strict timeouts outside the ledger lock. Then, under the lock, take a fresh atomic registry snapshot, re-resolve the exact receipt/spec/trial/execution binding, locally validate the signed attestation, policy, validity window and revocation-evidence freshness, and append the start event in the same critical section. Never perform unbounded network I/O while holding the event-log lock; the under-lock verification must be bounded, deterministic and side-effect-free.
8. Append the immutable trial-start event with both the approval receipt digest and the canonical protected-attestation digest (plus verifier/policy identity as required by the closed event schema). The current implementation still accepts literal `True` and persists only the receipt digest; this remains a blocker, not an accepted implementation.

Any failure at steps 1–7 must leave the registry event-chain head and event count unchanged.

## 4. GitHub Actions boundary

- Keep retrospective exploratory v1 execution on its existing compatibility path; it must never be treated as confirmatory.
- Confirmatory evaluation must be a separate job/workflow path tied to a protected ref and protected execution boundary. A GitHub Environment with required reviewers may provide a job-start gate, but it must be explicitly linked to the approval receipt or paired with a protected verifier; merely declaring an environment does not prove that a particular receipt was approved.
- Do not expose a dispatch input that selects an arbitrary registry path, approval, ref, branch, policy, trust bundle, or verifier implementation.
- Validate event type, repository ID, workflow ID/path, ref, checked-out SHA, and environment identity before loading any approval material.
- PR validation jobs must never receive the production trust bundle or enter the protected environment.
- No evaluator dispatch, confirmatory budget use, LOT-042 access, Champion mutation, promotion, or serving activation is part of implementation CI.

## 5. Required negative and positive tests

Positive:
- valid receipt signed by a test-only key and accepted only by a test-only trust bundle;
- exact experiment/spec/protocol binding and allowed signer role;
- valid receipt immediately before trial admission;
- idempotent read/replay without mutating immutable receipt bytes.

Positive resume semantics: an exact already-running attempt with the same config/execution identity may resume idempotently using the persisted start-event attestation, after verifying that it was valid at the original start timestamp. It must not require a fresh approval decision or append another start event merely because the receipt has since expired or the verifier is temporarily unavailable.

Negative (each must prove no new `trial_started` event and unchanged event-chain head):
- absent trust bundle or verifier;
- missing receipt, wrong digest, non-canonical bytes, malformed signature;
- unknown signer, disallowed role, unsupported policy version;
- not-yet-valid, expired, revoked, or stale policy bundle;
- receipt bound to another experiment, spec, LOT-055 protocol, or trial plan;
- signature valid for a different payload/domain;
- verifier timeout, exception, clock unavailable, or revocation source indeterminate;
- replayed nonce or duplicate authorization outside its declared scope;
- unprotected workflow/ref/event or mismatched execution identity;
- direct API caller supplies an arbitrary `approval_verifier` callable (including `lambda: True`) or caller-defined expected repository/workflow allowlist;
- external verifier timeout/outage or stale revocation evidence; the registry lock must be released and no partial start event may remain.

## 6. LOT-065 and readiness integration

The positive integration fixture must use the existing `FileSystemObjectStore`, not a parallel store. For every manifest-declared output it must:
- stage exact bytes with execution ID, producer commit/runtime, schema and idempotency key;
- run the correct semantic validator (not merely bytes-only validation);
- commit and verify the immutable commit receipt;
- read back object bytes and verify digest, length and receipt cross-links;
- verify every model-artifact JSON object against its closed schema and its own content-addressed `artifact_id`, not merely the containing JSONL digest;
- verify that manifest, score ledger, model artifact and provenance records all resolve to the same experiment/trial/execution/protocol identities.

A read-only G3 readiness projection must report per-gate PASS/FAIL/BLOCKED/UNKNOWN with exact evidence digests. Missing verifier, missing durable receipt, unresolved provenance, or incomplete denominator is BLOCKED/UNKNOWN, never PASS. It must not mutate experiment history or scientific acceptance thresholds.

## 7. Compatibility and completion criteria

- Historical v1 exploratory registrations and evidence remain byte-for-byte immutable.
- No retrospective v1 record is promoted or reclassified as confirmatory.
- Existing LOT-065 grandfathered historical evidence remains under its explicitly scoped migration exception; new outputs must meet the current schema/receipt requirements.
- PRs remain Draft until the protected verifier, negative tests, positive LOT-065 fixture, and read-only readiness projection are implemented and CI-tested.
- Scientific acceptance is a separate gate. Engineering readiness must not be presented as evidence that the candidate model is statistically superior or suitable for production.


## 8. Trial budget and branch-consolidation requirements

The current v2 admission contract is not complete until the immutable execution budget is part of the same closed LOT-064 v2 spec as the nested `lot055_protocol` contract. These fields must coexist; neither may replace the other.

For a prospective confirmatory root, the default budget is one start:
- `max_total_trial_starts = 1`
- `max_attempts_per_trial = 1`
- `counting_event = trial_started`
- `count_imported_attempts = true`
- `retry_policy = none`

The registry must recompute budget consumption from the append-only event projection and enforce the limit under the same ledger lock immediately before every local or imported start. A failed, cancelled, abandoned, or runner-error start consumes the slot. Resuming the exact same already-running attempt is idempotent and does not consume another slot. Event replay must independently reject an over-budget history. The budget digest is derived from the immutable registered spec; a caller-supplied budget summary is never authoritative.

The active #133 → #134 → #135 branch must also retain the previously verified append-only source-history import capability. PR #118's apply run imported seven historical attempts and semantically deduplicated one; four successful attempts retain verified LOT-065 receipts, while three failures remain `runner_error`. The source import event and source bytes are immutable. Port the importer and replay projection into the active registry without copying/concatenating event logs, rewriting historical events, or rerunning the original evaluator. If the active branch uses a new registry root, first pin the exact destination baseline and source envelope, perform a read-only dry run, then apply at most once through the existing append-only import path.

The existing G3 readiness bridge on PR #126 is a proven v1 reference for atomic registry replay, artifact-provenance coverage, and independent LOT-065 commit/read-back verification. Port those checks selectively into the active branch, but adapt them to:
- the v2 run-binding and structured approval attestation;
- the nested LOT-055 protocol digest and immutable execution-budget digest;
- the active `experiment-registry/storage-receipts/<execution_id>.json` receipt-map layout and sibling `experiment-storage` object store;
- the five committed objects (`run_manifest.json` plus summary, target ledger, model-artifact ledger, and provenance);
- the closed v2 ledger/provenance schemas.

Do not merge parallel branches wholesale. The relevant source branches are separate and divergent: #117/#118 carry budget and source-history import; #126 carries the v1 readiness bridge; #127 has a v2 projection but is not currently CI-validated; #133/#134/#135 carry the active v2 protocol/runtime path. Selective porting and a fresh full CI matrix are required before this PR can be accepted.

## 9. Final semantic G3 readiness integration

The final adapter must compose the already-existing LOT-074 semantic verifier (PR #111) with the LOT-064/LOT-065 runtime evidence verifier (active #135 stack). Do not create a second statistical evaluator and do not weaken either verifier.

### 9.1 Evidence resolution order

1. Read exactly one atomic `ExperimentRegistry.verification_snapshot()`; use its registry projection, event count and event-chain head as the authority.
2. Resolve the content-addressed registration, exact trial attempt, immutable approval receipt and structured protected-attestation receipt from that snapshot. Recompute the protocol and execution-budget digests from the registered spec.
3. Verify the start, artifact-commit and terminal event identities and their order. Require the terminal event to bind the same execution ID and the same LOT-065 receipt-bundle digest.
4. Resolve the active five-object receipt map at `experiment-registry/storage-receipts/<execution_id>.json`; independently verify every stage, semantic-validation, commit, publication, pointer and object read-back receipt in the sibling `experiment-storage/` store.
5. Verify the five exact outputs: `run_manifest.json`, `subset-model-rolling-origin.json`, `target-score-ledger.jsonl`, `model-artifacts.jsonl`, and `model-artifact-provenance.jsonl`. Reject unknown, missing, duplicate or undeclared outputs.
6. Verify every model-artifact JSON object with the closed artifact schema and content-addressed ID; a valid JSONL digest alone is insufficient.
7. Only after the above checks pass, pass the exact immutable manifest, target ledger, model-artifact ledger and frozen evidence bytes to the LOT-074 semantic G3 verifier.

### 9.2 Explicit v1/v2 compatibility branches

- **v1 historical path:** retain the historical label-digest identity rule and existing exploratory-only semantics. It cannot produce a confirmatory-admission or production-readiness PASS.
- **v2 prospective path:** require `experiment_id == spec_sha256 == SHA256(canonicalize(registered_spec))` and compare the manifest/ledger/provenance IDs directly to that content-addressed identity. Do not hash the v2 ID string again. Keep `lot055_protocol_sha256`, `execution_budget_sha256`, `approval_attestation_sha256`, trial ID, attempt ID and execution ID as explicit registry-derived fields.
- The v2 ledger/provenance field set is a distinct closed schema. Validate every required field and reject missing/substituted values; never strip v2 fields to satisfy the v1 verifier.
- The preregistration projection schema must preserve identity semantics. A content-addressed v2 experiment ID must not be emitted under a v1 schema label whose historical meaning is the legacy label digest.

### 9.3 Separate engineering and scientific verdicts

The adapter returns two independent results; neither may imply the other:

- `engineering_integrity`: PASS only when registry replay, attestation, execution budget, exact output inventory, artifact provenance and all LOT-065 receipts/read-backs verify.
- `scientific_g3_acceptance`: PASS only when the full frozen 2,649-target chronology, all required model × zone × target rows, complete failure denominator, model/config identities, bootstrap/multiplicity and calibration gates satisfy the immutable preregistration.

A two-target synthetic LOT-065 fixture may pass engineering-integrity tests but must return BLOCKED/NOT_READY for scientific G3 acceptance. An actual historical exploratory run remains exploratory; its known failed Holm/non-regression/calibration gates remain FAIL/BLOCKED. Never set `confirmatory_eligible=true` merely because engineering evidence is intact.

The final readiness state is the conjunction of the applicable required gates. Missing or unauthenticated approval, exhausted/missing budget evidence, incomplete denominator, failed scientific gate, unknown schema, or absent durable receipt yields BLOCKED/FAIL/UNKNOWN as appropriate; none may be converted to PASS by a caller-supplied summary.

### 9.4 Required cross-stack tests

- v1 legacy-label digest remains accepted only by the v1 compatibility branch.
- v2 content-addressed experiment ID is accepted directly and rejected if double-hashed.
- v2 ledger/provenance exact field sets are validated against the registry-derived binding; missing, extra, swapped and cross-execution fields fail.
- A tampered approval-attestation object or stale/revoked verifier evidence blocks readiness even when all content hashes are internally consistent.
- Budget replay rejects a second distinct start and counts imported starts; source-history replay preserves the exact historical import and semantic dedup result.
- All five LOT-065 outputs independently resolve through commit and pointer read-back receipts; one missing/corrupt object makes engineering integrity BLOCKED.
- The synthetic fixture passes only engineering integrity and remains NOT_READY for scientific acceptance.
- A full-size semantic fixture is required before any scientific G3 PASS can be emitted.
- Every negative case proves the verifier is read-only and leaves the registry event-chain head unchanged.

### 3.1 Idempotent resume of an already-started attempt

Resolve the existing attempt under the ledger lock before performing a new approval decision. If the exact `attempt_id` already exists as `running` with the same immutable config digest, execution ID and canonical execution context, resume that same attempt without appending another `trial_started` event or consuming another budget slot. The resume path must verify the persisted start-event attestation digest, resolve the immutable attestation bytes, and prove that the attestation was valid for the exact registration/trial/execution at the original start timestamp. It must not require the approval receipt to remain unexpired at the later resume time, nor fail solely because the external verifier/revocation service is temporarily unavailable after the original admission was valid.

A different config, execution ID, terminal attempt, or new attempt ID is not a resume. It must take the full new-admission path, revalidate current policy/expiry/revocation evidence, and pass the one-shot budget check before appending. Preserve an explicit policy for post-start revocation; do not silently turn a resume into a second authorization or a second start.

Add tests for same-attempt resume after receipt expiry, same-attempt resume during verifier outage, mismatched execution/config rejection, and a distinct attempt after terminal failure. Each resume must preserve the event-chain head and event count; a distinct attempt must be rejected when the one-shot budget is consumed.

### 8.1 Historical source-import budget compatibility

The 2026-12-09 source-history import belongs to the original historical exploratory registration and its exact source identity. Preserve that registration as v1, keep its original content-addressed ID and source event/archive bytes, and append only the verified import event into the pinned destination registry. Do not rewrite the historical registration as v2 merely to add a budget field, and do not retroactively apply a v2 execution budget to a historical v1 registration.

The prospective confirmatory v2 root is a separate registration with its own immutable one-start budget. If a genuinely new exploratory v2 child is needed, its bounded budget must be declared in that child's immutable spec before any new attempt; imported historical attempts are counted according to the import contract and must not create an unbounded retry allowance. The historical import's seven new attempts plus one semantic dedup remain exactly as verified; no evaluator rerun, re-import into the same destination, or budget reset is allowed.

### 9.5 LOT-065 producer-runtime and summary verification

The stage manifest's `producer_runtime` is an immutable provenance claim and must be compared with the runtime identity in the exact run manifest during independent registry replay. Do not verify only `producer_commit` and `execution_id`. Define a canonical runtime identity (prefer a digest of the canonical manifest runtime object) and require every staged output to bind the same value.

The generic JSON-object/JSONL parser is a syntax preflight, not a domain semantic validator. Before commit, dispatch a filename/schema-specific validator. In particular, parse `subset-model-rolling-origin.json` against the closed `lottery.g3-summary-report/v1` schema and verify its run, experiment, trial, execution, protocol, denominator and status identities. Registry replay must independently re-check those semantics after resolving committed bytes.

Add negative tests that alter only the stage `producer_runtime` while preserving output bytes, and that alter summary fields while recomputing all enclosing content/receipt hashes. Both must fail independent replay/readiness.

The stage manifest and semantic validation receipt must also bind the exact per-object schema version, not the generic `lottery.g3-run-output/v1` wrapper. Stage `run_manifest.json` under `lot-055-run-manifest-v1`; stage every other output under the exact schema declared by `run_manifest.output_files[filename].schema_version`. During replay, require stage and validation receipt schema versions to equal the filename-specific expected schema. Preserve only the exact pinned legacy-first-G3 exception. A mutation of only the stage schema label, even with all receipt hashes recomputed, must fail.

### 9.6 Closed cross-layer provenance tuple

Define a closed, versioned provenance tuple for the exact v2 execution. The registry snapshot is authoritative; every downstream record must either carry the tuple directly or carry a deterministic digest that the verifier recomputes from it. The tuple includes experiment ID/spec digest, LOT-055 protocol digest, execution-budget digest, trial ID/config digest, attempt ID, execution ID/context digest, approval receipt and attestation digests, frozen snapshot and target-manifest digests, producer commit and canonical runtime digest.

Verify its linkage across the run manifest, every target-score row, every artifact-provenance sidecar, every LOT-065 stage/validation/commit/publication receipt, and the receipt map. Do not rely on a caller-supplied outer receipt summary. Recompute each LOT-065 operation ID from the registered provenance tuple and output filename during replay. Missing, substituted, cross-execution or detached fields fail closed.

The v2 target-ledger and artifact-provenance schemas must explicitly bind the spec and target/snapshot identities (or a documented, verifier-recomputed equivalent), in addition to experiment/trial/attempt/execution/protocol/approval identities. The stage/receipt layer must bind the same experiment/trial/protocol/target identity rather than only execution ID + object bytes. Add missing-field and single-field substitution tests independently at each layer.

A stored LOT-065 validation receipt proves only that a caller wrote a canonical receipt with matching hashes and a validator label. `validator_id` is caller-supplied metadata, not proof of which code executed. Readiness must independently run pinned, built-in semantic validators over the committed bytes (or verify a content-addressed validator implementation identity from protected policy). A forged `validator_id` plus `validated=true` must never satisfy a semantic gate.

### 9.7 Historical source-import metadata authenticity

The historical #118 source import has verified archive bytes, source event-chain integrity, registration/attempt projections and LOT-065 receipts. Its GitHub metadata receipt currently has a narrower guarantee: the importer script fetches live run/artifact/job metadata, but the registry API accepts a caller-supplied `metadata_verifier` and expected repository/workflow values, while offline replay checks only the receipt's closed schema, pinned fields and self-digest. A self-hash does not authenticate GitHub as the issuer.

Preserve the completed 2026-12-09 source artifact and its single append-only import event unchanged; do not rerun or reapply it. Before any new import into a distinct pinned destination, use a protected metadata-verifier capability and persist an issuer-verifiable attestation bound to the exact source run/attempt, primary and reconciliation artifacts, evaluator/reconciliation jobs, source event-chain digest, reconciliation-report digest and destination baseline. Replay must verify the attestation issuer/signature, or explicitly report only metadata integrity and keep source authenticity BLOCKED/UNKNOWN. Add a direct-API forged-callback test and offline replay attestation tests.

## 10. Required implementation order and completion gate

Implement the remaining work in this dependency order; do not parallelize changes that share the closed registry/event schemas.

1. **Stack reconciliation:** compare patch-equivalence for #133/#134/#135, preserve the already-present seed-commitment logic, resolve the actual #135 ancestry/mergeability blocker, and rerun CI on the exact synchronized heads. Do not merge or cherry-pick parallel branches wholesale.
2. **Closed v2 spec union:** require both `lot055_protocol` and `execution_budget` in the v2 schema. Port #117/#125 event-replay, lock-serialized budget admission and race tests. Keep the historical v1 registration/import untouched; the prospective confirmatory root has a one-start budget.
3. **Protected approval attestation:** replace caller-forgeable verifier callbacks/allowlists with the protected workflow/verifier boundary. Add the closed attestation object and persist its digest/identity in the start event, atomic snapshot, run receipt, target ledger, artifact provenance and LOT-065 receipt map. Rework admission so external verification occurs outside the ledger lock, the final freshness/budget check is atomic under lock, and exact same-attempt resume uses the original persisted attestation without reauthorization.
4. **Source-history import port:** selectively port #118's source envelope, prefix/dedup, replay and append-only import logic. Preserve the original v1 registration and completed import artifact/event; do not reapply to the same destination. Any distinct destination requires a pinned baseline, dry-run and protected issuer-verifiable GitHub metadata attestation before one append.
5. **LOT-065 exact provenance:** implement the per-output schema/runtime checks, independent summary validator, validator-code trust rule and complete cross-layer provenance tuple. Add mutation tests for each stage/receipt/manifest/ledger/provenance layer.
6. **Read-only readiness composition:** selectively port #126's registry/storage verification and #111's semantic G3 checks. Keep the v1 legacy identity path immutable; add the explicitly versioned v2 projection and closed v2 ledger branch. Return independent engineering-integrity and scientific-G3 verdicts; the synthetic fixture may pass only the former.
7. **Final validation:** run Linux unit/integration tests, Windows ledger-lock tests, workflow-security policy and fault-injection/replay tests on the exact final head. Verify deterministic readiness and unchanged registry head for all negative cases. Recheck the final PR diff and branch ancestry before merge review.

Completion requires every required engineering gate to have verified evidence and the scientific gate to report the actual preregistered result. A BLOCKED/FAIL/UNKNOWN scientific result is a valid honest outcome, not a reason to relax thresholds. No confirmatory evaluator dispatch, one-shot budget consumption, historical re-import, LOT-042 access, Champion mutation, promotion, or serving activation is part of implementation CI.

The current runner's human-readable summary is hardcoded to the historical label `LOT055-OPT-DIAG-20261120`, `exploratory_diagnostic`, and `confirmatory_eligible=false` before the v2 registry binding is applied to the run manifest. Preserve those exact semantics/bytes for the unbound historical v1 path. For a v2-bound execution, derive the summary's experiment ID, spec digest, class, trial, attempt, execution/context digest and protocol/budget/attestation digests from the registry binding; the summary and manifest must describe the same execution. Eligibility remains BLOCKED until the protected attestation is verified and persisted. Add a v2 positive summary/manifest equality fixture and v1 byte-compatibility plus v2 substitution/false-eligibility negative tests.

The active runner currently passes `experiment_registration_approved=False` to `_confirmatory_gate()` unconditionally and hardcodes the result as `exploratory_diagnostic`. Preserve this for the retrospective v1 optimizer-repair path. The v2 path must derive registration/approval eligibility only from the atomic registry snapshot plus the persisted protected attestation, exact protocol/budget/trial/execution binding and preregistered scientific gates. No caller boolean may set eligibility. A valid attestation does not make statistical gates pass, and passing metrics do not authorize an unapproved run. Add paired tests proving v1 remains non-confirmatory, v2 is eligible only with valid attestation plus all scientific gates, and any missing attestation or failed scientific gate remains false/BLOCKED.

### 9.8 Trial-plan execution equivalence

A content-addressed trial ID proves which configuration was preregistered; it does not prove the evaluator used it. The v2 runner currently selects the exact `trial_config` by digest but does not pass it into `_evaluate_zone()`; the evaluator constructs its model with defaults and the run manifest hardcodes solver/regularization metadata. Therefore the registered config and executed model can diverge without changing the trial ID.

Close this by defining a closed, versioned trial-config schema that pins optimizer implementation/version, regularization, convergence tolerances and iteration limits, baseline calibration settings, feature-schema identity, zone/model order and bootstrap schedule. The evaluator must consume these values or fail closed before `trial_started` unless they exactly match its pinned supported implementation. Persist the canonical trial-config digest and expected model-configuration digests in the registry-derived binding/manifest, and compare every candidate artifact's actual model configuration and hash against them. Mutations to optimizer, lambda, tolerance, feature schema or model order must fail before start or fail artifact replay without promoting the execution.

Clarification: the importer may support a later byte-identical-prefix extension as a new append-only import event when genuinely new source registry events/artifacts exist and a separately authorized import is performed. That is not a rerun or a replay of the already-imported envelope. The completed 2026-12-09 envelope must remain idempotent and must not be appended a second time; no future prefix-extension import is authorized by this implementation plan.

### 9.9 LOT-065 execution integrity is not disaster-recovery readiness

Expose separate readiness dimensions:

- `execution_evidence_integrity`: this execution's registry replay, artifact provenance, exact manifest/ledger bindings and local LOT-065 stage/validation/commit/pointer/read-back receipts.
- `durability_recovery_readiness`: independent failure-domain backups, immutable backup inventory/manifest, encryption and key recovery, retention/legal-hold policy, measured and approved RPO/RTO, isolated restore/replay drill, and fault-injection recovery evidence.
- `scientific_g3_acceptance`: the full frozen target/model denominator and preregistered statistical/calibration gates.

A synthetic fixture may pass only execution-evidence integrity. It must remain BLOCKED for durability/recovery and NOT_READY for scientific G3. The current local `FileSystemObjectStore` and PR #107 same-host backup/restore do not satisfy independent remote replication, key recovery, measured RPO/RTO or independent-domain restore requirements from LOT-065 (#28). Production release readiness must remain BLOCKED until those operator-owned storage and recovery controls are evidenced.

### 9.10 G3 is a subgate, not a system release state

This integration emits only a versioned, read-only LOT-067 **G3 experimental-validity gate receipt** with PASS/FAIL/BLOCKED/UNKNOWN and exact evidence references. It must not emit or imply a global LOT-067 state such as `READY_FOR_OFFLINE_VALIDATION`, `READY_FOR_SHADOW` or `READY_FOR_PRODUCTION`.

The global LOT-067 state requires independently verified G0–G8 receipts: source/build integrity, canonical official evidence, numerical engine, G3 experimental validity, G4 population validity, G5 Champion/serving lifecycle, G6 feedback/monitoring, G7 durability/recovery and G8 security/operations. The current #105/v1 readiness evaluator is structural-only; its review already identifies missing gate-specific semantic verifiers and full release-tuple cross-checks. #110/#074 must close those gaps before the global evaluator can trust a G3 receipt.

G3 PASS cannot imply G7 backup/restore PASS, G8 security PASS, three-slot Champion readiness, shadow activation or production authorization. This PR's output is an input to LOT-067, never a replacement for its global release gate.

### 9.11 Full model-artifact inventory verification

The current LOT-074 G3 verifier on #111 checks the model-artifact JSONL digest, byte count and expected 15,894 line count, but does not parse/validate the artifact objects or resolve terminal-ledger artifact IDs against them. Its positive test fixture currently uses 15,894 empty `{}` JSON objects and still expects G3 verification to pass. This is not artifact-content verification.

The integrated G3 verifier must strictly parse every artifact line, reject duplicate keys, validate the closed artifact schema, recompute each content-addressed artifact ID and build an exact ID index. Every non-uniform terminal-ledger reference must resolve to the exact artifact bytes and match model family, zone, snapshot, training cutoff/row count, model configuration and feature-schema identities. Reject missing, duplicate, unreferenced, cross-zone, cross-target and wrong-run artifacts. The v2 path must additionally bind each artifact-provenance record to the registry-derived experiment/spec/protocol/trial/attempt/execution/attestation tuple and LOT-065 commit/read-back receipts.

Replace the empty-object fixture with valid content-addressed artifacts. Add a regression test proving the current `{}\n` × 15,894 fixture fails even when every enclosing file digest, byte count and ledger reference is recomputed.

### 9.12 Recompute every target probability from the committed model artifact

Replaying the terminal ledger's row hashes, checking finite NLL values, confirming `predicted_log_probability == -negative_log_score`, and recomputing bootstrap/Holm from those scores proves internal consistency only. It does not prove that the recorded scores were generated by the registered models. The current #111 G3 verifier does not independently reconstruct candidate/expanding/EWMA probabilities from the per-target artifacts and observed subsets.

For a scientific G3 PASS, resolve and validate the exact content-addressed artifact for every non-uniform ledger row, reconstruct its model from the exact frozen snapshot/training cutoff and preregistered config, and recompute the exact target probability. For the candidate, recompute the full-support log partition and exact subset NLL from the artifact parameters. For expanding/EWMA, reconstruct the conditional-Poisson calibrated marginals/weights and recompute the exact subset probability. Recompute uniform analytically. Compare every result to the ledger using a preregistered numeric tolerance; outer hash recomputation must not make a fabricated score acceptable.

Add small-support brute-force oracle fixtures for the candidate and both baselines, plus a full-chain mutation test that alters one NLL and recomputes all row/ledger/manifest/release digests. The verifier must still reject the mismatch. Until this independent score replay exists, the G3 gate may report evidence consistency but must remain BLOCKED for scientific acceptance.
