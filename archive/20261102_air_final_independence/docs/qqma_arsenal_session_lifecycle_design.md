# QQMA Arsenal Session Lifecycle Design

Status: implemented and loaded for the admitted OpenClaw 2026.9.6 runtime;
the official destructive path has been exercised with a disposable no-turn
sentinel, while the first real catalog-update run remains the integrated
business success-path exercise

Scope: `arsenal_catalog_update_dispatch` only

Canonical delete operation: Gateway `sessions.delete` (the same lifecycle path used by Control UI)

Runtime baseline inspected: OpenClaw Gateway `2026.9.6`

## 1. Outcome and non-goals

This design gives each arsenal catalog-update run one durable lifecycle record and
deletes its dedicated OpenClaw session only after the business result and the one
model turn are complete. The fixed session key remains exclusively leased until
deletion and verification finish.

This design does not:

- change the QQMA model action contract;
- add a second model turn;
- delete a session from `logout_account`;
- delete OpenClaw files or SQLite rows directly;
- roll back catalog changes when session cleanup fails;
- treat OpenClaw Delete as history erasure.

## 2. Verified current facts

### 2.1 OpenClaw contract

The current official documentation and the loaded Gateway runtime establish:

- CLI `sessions delete` and Control UI use the same Gateway `sessions.delete`
  lifecycle operation.
- Ordinary deletion removes the live session and related lifecycle state, but
  preserves a verified deleted-transcript archive. With zstd available, the
  canonical compressed archive is committed in SQLite before a derived
  `*.jsonl.deleted.<timestamp>.zst` file is published and read back.
- The compressed archive can continue to consume SQLite space. Delete is not a
  secure history-destruction operation and does not guarantee an immediate
  physical-size reduction.
- The current `sessions.delete` request schema accepts:

  ```text
  key
  agentId
  deleteTranscript
  expectedSessionId
  expectedLifecycleRevision
  expectedSessionUpdatedAt
  emitLifecycleHooks
  archivedOnly
  ```

- The current success result contains `ok`, `key`, `deleted`, `archived[]`, and
  optional worktree-preservation information.
- The Gateway checks the expected session identity, lifecycle revision, and
  updated time and rechecks identity while draining active work and immediately
  before the lifecycle mutation. A changed session fails with the lifecycle
  changed error instead of deleting the replacement.
- The Gateway's own drain is a final safety net. This design still waits for the
  turn-exit barrier so Delete does not become a way to cancel a live QQMA turn.
- The lifecycle's shared quiescence check requires explicit `hasActiveRun=false`
  and `activeRunIds=[]`. It accepts `idle` only without a writer, and terminal
  `done` with either no writer or the exact recorded `openclaw_run_id`. Explicit
  failed-run cleanup also retains support for `killed` under the same writer
  constraint. A retained terminal writer is a durable ownership fence, not an
  active-call signal; QQAgent never clears it. Foreign writers, nonterminal or
  unknown states, and missing live-work fields remain blocked. Business gates,
  final delivery, identity/CAS checks, official drain, and archive verification
  remain unchanged.
- If explicit failed-run deletion already has a persisted successful official
  receipt but its read-only verification times out, an operator may call the
  same cleanup entry with `verify_existing_receipt=True`. It rechecks only that
  receipt, target absence, archive readability, original business fingerprints,
  and other-session identities; it never sends a second delete or resets the
  session. Missing/unknown receipts, replacement sessions, or changed evidence
  keep the lease held. This is cleanup reconciliation, not model-run recovery.
- An explicitly approved one-run exception may additionally pass
  `accept_other_session_drift=True` in receipt-only mode. All other verification
  checks must still pass. The original failed `other_sessions_unchanged` result,
  both digests, exact run/session, operator, reason and acceptance time remain
  recorded; it is not rewritten as a successful invariant. The approval is not
  inherited by new runs, and automatic cleanup remains strict.

Authoritative references:

- <https://docs.openclaw.ai/cli/sessions#delete-sessions>
- <https://docs.openclaw.ai/reference/session-management-compaction/maintenance>

### 2.2 Current QQAgent behavior

The lifecycle implementation now:

- acquires a durable fenced lease before the fixed key can be reset or reused;
- binds the exact `sessionId`, `lifecycleRevision`, `updatedAt`, business run id,
  and OpenClaw run id before accepting the submitted turn;
- keeps the arsenal mirror route alive only as a lifecycle observer and records
  `final_delivered` after the terminal delivery commit without starting another
  model turn;
- persists the catalog, logout, and notice facts before making deletion ready;
- releases neither `active_run` nor the fixed-key lease until final validation
  reaches `CLEANED`;
- sends all three compare-and-delete fields through the official
  `sessions.delete` method and retains the original request/error across retries;
- restores in-progress lifecycle watches and ambiguous deletes after service
  restart; and
- exposes coordinator liveness and its last error in `/health`.

The identity-read gap in section 8 is closed by a version-bound patch to the
authorized `sessions.describe` projection. The loaded Gateway has been restarted
and read-only probed successfully; it returns `lifecycleRevision`, explicit
`hasActiveRun`, `activeRunIds`, and `activeWriterRunId` without QQAgent reading
SQLite directly. A live wrong-identity delete probe was rejected and left the
target identity unchanged. The successful real-delete path is covered by the
isolated lifecycle tests and will first run against production state only after
a real catalog-update turn satisfies all gates.

## 3. Ownership and components

There is one canonical lifecycle owner:

```text
arsenal_catalog_update_runner
  -> persists business facts and starts the lifecycle record
  -> never deletes the session

qqma_session_mirror
  -> lifecycle-only observation of the same OpenClaw run
  -> records final_delivered; never starts a follow-up turn

arsenal_session_lifecycle_coordinator (new)
  -> owns the fixed-key lease, identity snapshot, sessions.delete call,
     retry/recovery, verification, and audit state

OpenClaw Gateway
  -> sole owner of session lookup, drain, archive, and deletion mutation

arsenal_launch_notice_gate
  -> remains the independent owner of approval and later group delivery
```

The coordinator may be a module plus the existing QQAgent background service.
It must not be a model tool. It wakes from durable state changes and service
startup, not by sending another message to QQMA.

## 4. Identities and terminology

Three identifiers must never be collapsed:

| Field | Meaning |
| --- | --- |
| `arsenal_run_id` | Business run, for example `arsenal-catalog-update-...` |
| `openclaw_run_id` | The one submitted QQMA model turn returned by Gateway |
| `session_key` | Fixed logical key `agent:qqmanageragent:arsenal-catalog-update-v2` |
| `expected_session_id` | Physical session incarnation used as `expectedSessionId` |
| `expected_lifecycle_revision` | OpenClaw lifecycle generation used as `expectedLifecycleRevision` |
| `expected_session_updated_at` | Final post-turn row version used as `expectedSessionUpdatedAt` |

The immutable cleanup identity is:

```text
(agent_id, session_key, expected_session_id, expected_lifecycle_revision)
```

`expected_session_updated_at` is captured only after the turn-exit barrier and
is added to the compare-and-delete request. It may advance during the turn, so a
value captured before submission must never be used for deletion.

### 4.1 System invariants

1. Only Gateway `sessions.delete` may mutate OpenClaw session lifecycle state.
2. One `arsenal_run_id` owns exactly one model turn and one immutable cleanup
   identity; retries do not create another turn or adopt another identity.
3. No delete attempt occurs before catalog apply, notice persistence, verified
   logout, `final_delivered`, and authoritative quiescent/no-tool evidence.
4. The fixed session key cannot be reset, submitted, or leased to a later run
   until the current lifecycle reaches `CLEANED` or an explicit operator
   resolution preserves equivalent safety.
5. A timeout is `unknown`, never implicit success or failure. Automatic retries
   use the original compare-and-delete tuple except the bounded CAS-only
   updated-time refresh in section 10.2.1.
6. Cleanup failure never rolls back catalog data or discards a persisted notice
   gate.
7. A pending master approval belongs to the notice subsystem and does not keep
   the model session alive.
8. A missing, changed, or contradictory identity fact fails closed.
9. A successful Delete proves lifecycle cleanup, not secure erasure or immediate
   physical SQLite reclamation.
10. Acceptance is one evidence bundle against the final state; any mutation
    after it makes the result stale.

## 5. Durable data contract

Store one record per `arsenal_run_id` under the existing arsenal state owner.
An implementation may use JSON with the repository's atomic-write/lock helpers
or a service-owned table; it must not write OpenClaw's database.

```json
{
  "schema_version": "qqma_arsenal_session_lifecycle_v1",
  "arsenal_run_id": "arsenal-catalog-update-...",
  "openclaw_run_id": "...",
  "agent_id": "qqmanageragent",
  "session_key": "agent:qqmanageragent:arsenal-catalog-update-v2",
  "expected_session_id": "...",
  "expected_lifecycle_revision": "...",
  "expected_session_updated_at": 0,
  "lifecycle_epoch": 1,
  "state": "TURN_RUNNING",
  "lease": {
    "resource": "qqma-arsenal-fixed-session-v2",
    "owner_run_id": "arsenal-catalog-update-...",
    "epoch": 1,
    "acquired_at": "...",
    "released_at": null
  },
  "business": {
    "catalog_applied": false,
    "final_apply_path": "...",
    "final_apply_sha256": "...",
    "product_ledger_sha256_after": "...",
    "notice_persisted": false,
    "notice_gate_run_id": "...",
    "notice_state": "none|pending|paused|approved|sent|cancelled|failed",
    "logout_verified": false,
    "logout_evidence_path": "..."
  },
  "turn": {
    "final_delivery_status": "pending",
    "terminal_output_id": "",
    "final_delivered_at": null,
    "gateway_status": null,
    "active_run_ids": [],
    "no_inflight_tools_observed_at": null
  },
  "delete": {
    "operation_id": "...",
    "idempotency_key": "...",
    "attempt": 0,
    "request": null,
    "request_started_at": null,
    "response": null,
    "outcome": "not_started",
    "last_error_class": null,
    "next_retry_at": null
  },
  "verification": {
    "target_absent": false,
    "other_session_identity_digest_before": "...",
    "other_session_identity_digest_after": "...",
    "product_ledger_unchanged_after_delete": false,
    "notice_resumable": false,
    "official_archive_paths": [],
    "archive_receipt_recorded": false
  },
  "created_at": "...",
  "updated_at": "..."
}
```

Sensitive transcript content, credentials, screenshots, and notification bodies
must not be copied into this record. Evidence fields reference existing artifacts
and hashes only.

### 5.1 Delete operation identity

The local idempotency key is deterministic:

```text
sha256(
  "qqma-arsenal-session-delete-v1" + NUL +
  arsenal_run_id + NUL + session_key + NUL +
  expected_session_id + NUL + expected_lifecycle_revision
)
```

OpenClaw `sessions.delete` currently has no request idempotency-key parameter.
The local key therefore deduplicates coordinator jobs and binds all attempts to
one immutable request identity; it must never be represented as Gateway support.

## 6. State machine

```text
IDLE
  -> LEASED
  -> TURN_RUNNING
  -> BUSINESS_DURABLE
  -> TURN_EXIT_WAIT
  -> DELETE_READY
  -> DELETE_IN_FLIGHT
       -> DELETE_UNKNOWN -> DELETE_IN_FLIGHT
       -> DELETE_RETRYABLE -> DELETE_IN_FLIGHT
       -> IDENTITY_MISMATCH_HELD
          -> DELETE_READY (one exact terminal read-back after an explicit CAS-only rejection)
       -> DELETE_SUCCEEDED
  -> VERIFYING
  -> CLEANED
```

`BUSINESS_FAILED` is a business terminal, never permission to resume the model
turn. Its session may be cleaned by the coordinator only after a terminal
runner record, final delivery and authoritative idle/no-active-work evidence.
Cleanup does not turn the failed business result into success.
`CLEANUP_FAILED_HELD` keeps the lease and requires operator-supported resolution;
it never rolls back the catalog or starts another model turn.

Explicit operator cleanup of an interrupted scan is available through
`arsenal_session_lifecycle.cleanup_failed_session(run_id, operator_user_id=..., reason=...)`.
It is not a model action, HTTP endpoint, background recovery, or retry mechanism.
The operator must explicitly authorize it for the exact failed run. The run must
remain `BUSINESS_FAILED`, its runner must be terminal, and an official identity
snapshot must show no active run. A killed run's matching stale writer claim is
handled only by official `sessions.delete` drain/commit guards, never cleared
locally. The conditional delete retains an official archive. Only confirmed
deletion, readable archive, unchanged business evidence, and unchanged unrelated
session identities release the existing lease and runner binding. The business
terminal state remains failed. Ambiguous outcomes retain the lease for manual
reconciliation and are never automatically retried. A subsequent scan is a new
run through the normal reset/pin/submit path, not continuation of the failed run.
After repairing a definitively rejected official deletion, an operator may
explicitly pass `retry_after_repair=True`. This requires the same complete
session identity and update version as the rejected request; the prior attempt
is retained in `manual_cleanup_history`. Unknown acknowledgements, in-flight
attempts, successful receipts and identity drift are never eligible for this
retry. The coordinator does not call this path.

### Archive capacity and whole-database rotation

Keep the official OpenClaw archive implementation. The superseded, never-adopted
file-backed archive modification and its deployment hook have been removed.
Ordinary cleanup still calls guarded `sessions.delete`; compressed archives
remain in SQLite. A live database below 500 MB is a point-in-time capacity result,
not a permanent ceiling. The current official 256 MiB encoded-archive limit also
remains: a single large scan can hit it before a scheduled rotation. Such a
failure must preserve the session and lease and require operator intervention;
do not raise the limit, discard the archive or silently change storage owners.

Whole-database rotation remains an explicitly authorized maintenance operation,
not a fallback performed by the scan or coordinator. Its one-run reconciliation
entry point must bind the active database to the configured QQMA agent directory,
bind the archived database to the QQMA archive root, match the recorded operator
and archived session identity, and obtain target absence through the official
Gateway identity read. Caller-supplied empty databases are not proof of rotation.
An existing replacement at the fixed key, unavailable RPC, changed configuration
or changed file identity must retain the lease. This path never deletes database
rows, resumes the failed turn or rewrites its original failure evidence.

### 6.1 Transition guards

`LEASED -> TURN_RUNNING`

- the fixed-key lease was acquired atomically;
- no earlier lifecycle record owns an unreleased lease;
- reset/pin/submit are still permitted only for the lease owner;
- the post-reset identity snapshot includes session id and lifecycle revision;
- the submit result has one `openclaw_run_id`, persisted before returning.

`TURN_RUNNING -> BUSINESS_DURABLE`

- `final_apply.json` exists, is parseable, and says the catalog apply succeeded;
- the product ledger after-hash is persisted;
- the launch-notice result is durably represented as no-new-products, pending,
  paused, approved, sent, cancelled, or an independently recoverable failure;
- logout is verified by the existing runner-owned visual/result evidence.

Waiting for master confirmation is not a guard. A durable `pending` notice is
sufficient because `arsenal_launch_notice_gate` owns its later lifecycle.

`BUSINESS_DURABLE -> TURN_EXIT_WAIT`

- the tool result returns to the same model turn;
- `logout_account` does not delete or release the fixed-key lease;
- the mirror has a lifecycle-only watch for exactly `openclaw_run_id`.

`TURN_EXIT_WAIT -> DELETE_READY`

All of the following must be true in one observation window:

1. a lifecycle completion receipt exists: either a real mirror final delivery,
   or a `gateway_terminal` receipt for the same successful tool-ending run;
2. a mirror receipt has its real `terminal_output_id`; a Gateway receipt instead
   records the exact run/session/revision, `status=done`, numeric `endedAt`, and
   `abortedLastRun=false`, without inventing an assistant output or changing
   `final_delivery_status` to `final_delivered`;
3. a fresh official session status passes the shared quiescence check;
4. `hasActiveRun=false` and `activeRunIds=[]` are explicitly present, and any
   retained writer is the same recorded run;
5. the read still reports the captured `expected_session_id` and
   `expected_lifecycle_revision`;
6. the row's current `updatedAt` is persisted as
   `expected_session_updated_at`;
7. business gates remain true.

A tool-ending run may legitimately have no final assistant text. For successful,
business-durable `TURN_EXIT_WAIT` records only, the lifecycle can reconcile that
case against a fresh official snapshot with the exact `lastRunId`, identity and
non-aborted terminal state. Reconciliation records facts only; it does not resume
the model, send messages, delete a session, or waive any business/delete guard.
The coordinator subsequently uses the same guarded deletion path. Same-identity
running/active or incomplete terminal metadata remains pending, not permanently
held; identity drift or a contradictory terminal owner remains protected.
Failed runs do not gain this Gateway-receipt path. A later real assistant final
remains recordable while preserving the earlier Gateway receipt as audit evidence.

`DELETE_READY -> DELETE_IN_FLIGHT`

- atomically persist the exact request and increment `attempt` before RPC;
- request payload is immutable across retries except for transport timeout:

  ```json
  {
    "key": "agent:qqmanageragent:arsenal-catalog-update-v2",
    "agentId": "qqmanageragent",
    "deleteTranscript": true,
    "expectedSessionId": "<captured>",
    "expectedLifecycleRevision": "<captured>",
    "expectedSessionUpdatedAt": 0
  }
  ```

`DELETE_IN_FLIGHT -> DELETE_SUCCEEDED`

- the complete official response is persisted before acknowledging the job;
- `ok == true` and `deleted == true` for the intended key;
- `archived[]` is persisted exactly as returned (empty only when the official
  result legitimately says so, such as an incognito contract; this task is not
  expected to be incognito).

`DELETE_SUCCEEDED -> CLEANED`

- the single validation gate in section 11 passes;
- only then release the fixed-key lease and clear `active_run`.

## 7. Mirror integration without another turn

At successful submit, register a run-scoped lifecycle watch with:

```text
arsenal_run_id
openclaw_run_id
session_key
expected_session_id
delivery_mode = lifecycle_only
deadline = no destructive expiry action
```

This is not a QQ reply route. It lets the existing global mirror loop inspect
the fixed session. The existing arsenal branch suppresses the terminal output
and records `final_delivered`; it must additionally notify the coordinator after
the route state commit.

The watch must not:

- send a QQ message;
- call `agent`, `chat.send`, `sessions.send`, or any submit API;
- synthesize a timeout reply;
- start a follow-up model turn;
- mark `final_delivered` for an interim output or a different run id.

Restart recovery reloads lifecycle watches from coordinator records rather than
creating a new turn.

## 8. Required identity-read capability

### 8.1 Evidence from the current runtime

Current `sessions.describe` is sufficient to read:

```text
key, sessionId, updatedAt, status, lastRunId, activeRunIds, snapshotAt
```

but it does not expose `lifecycleRevision`. `sessions.resolve` resolves only the
logical key/agent and also does not expose lifecycle identity. Consequently the
full compare-and-delete tuple cannot currently be constructed from a supported
read response.

### 8.2 Fail-closed implementation gate

Before implementation is enabled, the loaded Gateway must provide one supported
read or submission receipt that atomically returns:

```text
key
agentId
sessionId
lifecycleRevision
updatedAt
status
activeRunIds (or an equivalent authoritative active-work fact)
```

Preferred remedy: extend the official `sessions.describe` result with
`lifecycleRevision` (and, if necessary, the active writer/run identity), then
use that Gateway read everywhere.

Acceptable minimal alternative: an OpenClaw-owned identity-snapshot RPC backed
by the official session accessor and guarded by the same operator authorization.
It must be read-only, versioned, and return the tuple above from one snapshot.
QQAgent may consume that response but must not read the SQLite database itself.

Not acceptable:

- reading SQLite or `sessions.json` directly from QQAgent;
- deriving a lifecycle revision from timestamps, run ids, or filenames;
- omitting `expectedLifecycleRevision` from Delete;
- using `sessions.create` as a read operation;
- rereading a replacement session and overwriting the stored identity.

## 9. Concurrency and ABA protection

The fixed-key lease is a fencing lock, not only a boolean `active_run` marker.

- Acquisition atomically increments `lifecycle_epoch` and records its owner.
- Every reset, pin, submit, finalization, watch update, delete attempt, and lease
  release compares `(owner_run_id, lifecycle_epoch)`.
- A new run cannot reset or submit to the fixed key while any earlier record is
  outside `CLEANED` or an explicitly operator-resolved terminal state.
- The immutable OpenClaw identity cannot change after submit. A mismatch moves
  the record to `IDENTITY_MISMATCH_HELD`, emits an alert, and performs no delete.
- The Gateway's `expected*` checks are the second fence at mutation time.

This closes both ABA forms:

1. key reset to a new physical session before cleanup;
2. stale worker/restart attempting cleanup after another owner acquires the key.

## 10. Timeout, retry, and restart recovery

### 10.1 Result classification

| Observation | State/action |
| --- | --- |
| Official success response persisted | `DELETE_SUCCEEDED` |
| Explicit lifecycle-changed/identity mismatch | `IDENTITY_MISMATCH_HELD`; never rebind (one CAS-only updated-time refresh is separately bounded below) |
| Explicit active-work/retryable unavailable | `DELETE_RETRYABLE`; retry same request after backoff |
| Archive/disk/export failure | `DELETE_RETRYABLE`; keep business result and lease |
| Client/RPC/process timeout | `DELETE_UNKNOWN`; outcome is unknown, not failure or success |
| Authentication/schema/permission error | `CLEANUP_FAILED_HELD`; operator repair required |

### 10.2 Safe retry algorithm

1. Load the same lifecycle record and acquire its epoch fence.
2. Never call a fresh read to replace any expected identity field.
3. Reissue the exact stored `sessions.delete` payload.
4. Persist the entire response or classified error before changing state.
5. If a read shows a different session id/revision, stop as identity mismatch.
6. If the target is absent but no success receipt was persisted, do not infer
   which operation removed it and do not unlock merely from absence. Reconcile
   the durable Gateway deletion receipt/archive evidence described below.

### 10.2.1 Bounded updated-time fence refresh

The loaded Gateway can reject a request as `changed before deletion` when the
session's `updatedAt` advances after the terminal snapshot. QQAgent records that
first rejection as `IDENTITY_MISMATCH_HELD`; it does not treat every changed
message as harmless. Only an error explicitly identified as the official
compare-and-delete rejection can trigger one read-back. The read-back must prove
the same key, agent, session id, lifecycle revision, `lastRunId`, numeric
`endedAt`, `status=done`, no active run, and the same retained writer, while the
new `updatedAt` is strictly greater than the rejected request's value. The
original request, error, and full read-back are retained in
`delete.fence_refresh_history`; only `expectedSessionUpdatedAt` is rebuilt.

There is one automatic fence-refresh per lifecycle record and therefore at most
two official delete RPCs. A changed session/revision/run/end time, active or
foreign writer, target absence, unknown/timeout outcome, failed read-back, time
rollback, or a second churn remains held. This is not an identity rebind and
does not weaken the final validation gate.

`reverify_changed_cas_rejection(run_id, operator_user_id, reason)` exposes the
same one-time read-back only after explicit operator authorization for an
already held official CAS rejection. It holds the existing per-run execution
lock across record load, official read-back, and request rebuild. It never
calls `sessions.delete`, changes `BUSINESS_FAILED`, or runs automatically; the
normal `DELETE_READY` path performs any subsequently authorized delete.
Before that request can become ready, it rechecks the original successful
catalog-apply hash, terminal logout evidence, and notice resumability. A stale
or modified final apply/logout record remains held before any delete RPC;
legitimate historical ledger/catalog expiry drift is not used as this guard.

For this explicit operator path only, the revalidation also persists a new
`delete.preservation_baseline` immediately before the rebuilt request: the
current non-target identity digest plus presence/SHA-256 fingerprints for the
catalog, recorded-products ledger, final apply, terminal logout evidence, and
notice. The old business hashes and pre-hold identity digest are retained under
the baseline's historical audit facts; they are not rewritten to match a later
legitimate expiry delist or unrelated-session change. Final validation compares
the before/after of this newly authorized delete window. It still requires the
original catalog-apply hash and valid terminal logout evidence, and it keeps the
existing notice-state transition rules. A catalog, ledger, final-apply, logout,
or non-target identity change during this window fails closed. Automatic
immediate CAS refreshes use the original baseline and cannot create this window.

The RPC should run in a durable background worker whose own caller timeout does
not cancel result persistence. This minimizes the window where a committed
Gateway delete loses its response.

### 10.3 Ambiguous commit reconciliation

The current Gateway method has no idempotency key or public
`get-delete-operation(operation_id)` receipt API. A conditional retry is safe
against deleting a replacement, but a committed first attempt may leave the
session absent before its response was persisted.

Therefore implementation must provide at least one of:

1. preferred upstream support: Gateway accepts an idempotency key and exposes
   the durable prior result, including archive paths; or
2. a supported OpenClaw deletion-receipt lookup keyed by
   `(agentId, sessionKey, deletedSessionId)`; or
3. durable same-host RPC execution that atomically records the official response
   before reporting any timeout to QQAgent, plus read-only verification of the
   exact Gateway-created archive artifact when export succeeded.

If none can prove the official result, keep `DELETE_UNKNOWN`, retain the lease,
and alert. Never issue an unguarded delete just to obtain a success response.

### 10.4 Restart recovery

On QQAgent start, scan only nonterminal lifecycle records:

- `TURN_RUNNING` / `BUSINESS_DURABLE`: restore the lifecycle-only mirror watch;
- `TURN_EXIT_WAIT`: re-evaluate the exit barrier without submitting a turn;
- `DELETE_READY` / `DELETE_RETRYABLE`: enqueue the same immutable request;
- `DELETE_IN_FLIGHT`: first acquire that run's nonblocking OS execution lock.
  Lock contention proves another coordinator still owns the RPC response channel,
  so this tick skips without changing state. Only a lock holder may classify the
  in-flight request as orphaned and convert it to `DELETE_UNKNOWN`; it then
  remains held for official receipt reconciliation or explicit operator action;
- `DELETE_SUCCEEDED` / `VERIFYING`: rerun the one validation gate;
- held states: alert and preserve the lease.

Catalog apply and launch-notice records are never undone during recovery.

### 10.5 Per-run coordinator execution ownership

`process_run_once` holds one OS advisory lock scoped to its exact
`arsenal_run_id` for the complete state progression, including Gateway RPC and
response persistence. The short global state lock remains only for atomic JSON
updates; it is never held across Gateway I/O. A second thread or process that
cannot acquire the run lock returns the unchanged durable record and must not
reclassify `DELETE_IN_FLIGHT`, issue a second delete, or manufacture a receipt.

After an actual process death, the OS releases the advisory lock. The next
coordinator can then mark a still-`DELETE_IN_FLIGHT` record `DELETE_UNKNOWN`,
but must set no automatic retry deadline: the response channel was lost, so an
automatic repeat would be blind. Target absence, an archive filename, or an
uncorrelated response remains insufficient evidence of delete success and keeps
the run held for official receipt reconciliation or explicit operator action.

## 11. Single final validation gate

Capture the following pre-delete evidence immediately before the request:

- target identity tuple and official status snapshot;
- digest of all non-target `(agentId, key, sessionId)` rows visible to the
  operator (exclude volatile timestamps and presentation fields);
- product ledger hash and `final_apply.json` hash;
- notice gate run id, state, and persistence hash.

After official Delete, one evidence bundle must prove all checks together:

1. `sessions.describe` for the exact key returns no target session;
2. the non-target session identity digest is unchanged;
3. product ledger and `final_apply.json` hashes are unchanged by cleanup;
4. the notice gate still loads and a pending/approved/failed delivery remains
   processable by its existing handler/timer without the deleted session;
5. the persisted official delete response has the expected key,
   `deleted == true`, and its `archived[]` result;
6. every archive path reported by Gateway is recorded and, when it is a file,
   exists/read-verifies according to the official result contract;
7. no second QQMA turn exists for this `arsenal_run_id`;
8. the fixed-key lease still belongs to the same lifecycle epoch during all
   checks.

The decision is one `PASS` or `FAIL`. On `PASS`, atomically mark `CLEANED`,
release the lease, and clear the active run. On `FAIL`, keep the lease and repair
or retry the same owned path; do not stack additional acceptance layers.

## 12. Acceptance matrix

| Case | Setup/fault | Required evidence |
| --- | --- | --- |
| Happy path | apply + notice pending + verified logout + final output | guarded Delete succeeds; target absent; archive recorded; lease released |
| Master pending | do not confirm preview before cleanup | session deletes; pending notice later confirms/sends normally |
| No new products | apply succeeds with no added SKUs | no notice required; cleanup still succeeds |
| Final not delivered | hold mirror before terminal output | no delete call; fixed-key lease remains |
| Tool still active | final barrier lacks authoritative idle fact | no delete call; retry observation only |
| Timeout before commit | transport drops request | same immutable request retried; no fresh identity substitution |
| Timeout after commit | response is lost | state remains unknown until durable receipt/archive reconciliation; no blind delete |
| Service restart before final | stop after business persistence | watch restores; no second turn; eventual guarded delete |
| Service restart in delete | stop with `DELETE_IN_FLIGHT` | recover as unknown and reuse exact request/operation identity |
| ABA/reset attempt | try to start next run before cleanup | lease rejects reset/submit; target identity unchanged |
| Replacement session | force key to a new session in test fixture | expected identity rejects delete; replacement survives |
| Updated-at race | mutate target after final snapshot | `expectedSessionUpdatedAt` rejects delete |
| Lifecycle race | change lifecycle revision | `expectedLifecycleRevision` rejects delete |
| Archive capacity/export failure | inject ENOSPC/export error | catalog stays applied; notice stays processable; no manual cleanup; guarded retry only |
| Other-session protection | create sentinel sessions | identity digest unchanged after target delete |
| Ledger protection | hash ledger before delete | hashes equal after cleanup |
| Notice continuation | delete while preview is pending | later approval/auto-dispatch uses persisted gate successfully |
| Duplicate coordinator wake | enqueue same record twice | one local idempotency key; at most one in-flight RPC |
| Unauthorized/manual path | attempt filesystem/SQL deletion | test/policy rejects path; no mutation |
| Missing lifecycle revision | current read contract | fail closed before `DELETE_READY`; implementation cannot be enabled |

Use an isolated test Gateway/state copy for destructive lifecycle tests. The
tests must never target the live main session, unrelated user conversations, or
production catalog/notification state.

## 13. Observability and audit

Emit structured events without transcript text or credentials:

```text
arsenal_session_lifecycle_leased
arsenal_session_business_durable
arsenal_session_final_delivered
arsenal_session_delete_ready
arsenal_session_delete_attempted
arsenal_session_delete_unknown
arsenal_session_delete_retryable
arsenal_session_identity_mismatch
arsenal_session_delete_succeeded
arsenal_session_validation_passed
arsenal_session_validation_failed
arsenal_session_cleanup_held
arsenal_session_lifecycle_cleaned
```

Each event includes `arsenal_run_id`, `openclaw_run_id`, `session_key`, masked or
hashed physical identity, lifecycle epoch, attempt, state transition, error
class, and evidence paths/hashes. It must not include transcript content,
credentials, or full notification text.

Metrics:

- cleanup latency from `final_delivered` to `CLEANED`;
- count/age of records in `TURN_EXIT_WAIT`, `DELETE_UNKNOWN`, retryable, and held
  states;
- identity mismatch count;
- archive/disk failure count;
- fixed-key lease age.

## 14. Capacity and archive failure policy

- Never fall back to deleting transcript files or OpenClaw SQLite rows.
- Keep the business catalog result and notice gate intact.
- Preserve the fixed-key lease until official cleanup is proven or an operator
  resolves the held lifecycle without reusing the old identity.
- Repair capacity through supported OpenClaw maintenance/retention procedures,
  then retry the same guarded Delete.
- Report that a successful Delete can still leave compressed history in SQLite
  and may not immediately reduce the database file because WAL/checkpoint/vacuum
  behavior is separate.
- Any future secure-erasure requirement is a different project and cannot be
  claimed by this lifecycle.

## 15. Design assumptions and unresolved items

### 15.1 Admitted assumptions and test coverage

- For this task type, a mirror-attributed non-interim assistant output plus an
  authoritative idle/no-active-run snapshot is sufficient proof that the tool
  loop has returned and no tool is in flight.
- The launch-notice gate remains independently recoverable after its creating
  QQMA session is deleted because all later approval/timer inputs are stored in
  its own run-scoped state.
- Gateway's successful `archived[]` response is the canonical file-export
  receipt, while the documented SQLite archive remains authoritative when file
  export needs retry.
- Existing atomic JSON and file-lock helpers can provide a correct single-host
  fencing lease; multi-host execution would require a shared transactional
  owner and is outside the admitted baseline.

The lifecycle test suite covers these assumptions with isolated durable state,
including pending-to-sent notice progression, replacement-session rejection,
timeout/restart recovery, exact-request retry, and preservation of the ledger
and other sessions. They are not a claim that a destructive production delete
was performed during deployment.

### 15.2 Unresolved hard gates

1. Closed for the loaded `2026.9.6` runtime: the authorized
   `sessions.describe` result now exposes `lifecycleRevision` and explicit
   active-work facts through a version-bound, fail-closed runtime patch.
2. The official `sessions.delete` API still has no caller idempotency key or
   public durable delete-receipt lookup. The admitted behavior is therefore to
   retry only the immutable compare-and-delete request a bounded number of times
   and then retain the lease in `DELETE_UNKNOWN`; absence alone is never promoted
   to success.
3. Closed for the loaded runtime: the final identity snapshot exposes explicit
   `hasActiveRun`, `activeRunIds`, and `activeWriterRunId` facts.

Item 2 is a permanent safety boundary for this version, not a reason to bypass
the official lifecycle. It blocks a `CLEANED` claim after an unacknowledged
commit, and requires operator reconciliation or a future official receipt API.

### 15.3 One-time manual archive reconciliation

`reconcile_authorized_manual_archive_release` is a deliberately narrow operator
entry point for an already `IDENTITY_MISMATCH_HELD` run whose guarded official
Delete was logged as successful but whose structured response was lost. It is
not called by the coordinator and never calls `sessions.delete`, writes a
delete response, or creates a completion receipt. It records the independent
manual evidence under `manual_archive_reconciliation` and finishes as
`CLEANED_BY_MANUAL_RECONCILIATION`.

The caller must bind the exact run, recorded session id and lifecycle revision,
record owner, reason, approval reference, and a structured reference to the
official success log. The archive must be a non-empty stable `.zst` file directly
under the official agent `sessions/` root. OpenClaw resolves this from a store
under `.../agent` to its sibling `.../sessions`; it is never `agent/sessions`
and this lifecycle supplies no fallback. The archive must have the exact
deleted-session file name for that session; its inode/stat tuple and SHA-256 are
recorded before the lease release. Gateway `describe` must report the exact
target absent twice.

The ordinary lifecycle still requires its original non-target-session digest to
match. This one-time manual function can accept an already-observed historical
digest drift only when the caller explicitly sets
`accept_historical_other_session_drift=True`; it records the original and
current digests and leaves `original_other_sessions_unchanged=false`. It still
requires the two new list observations taken by this operation to match each
other, so the release itself cannot race unrelated-session change. No approval
or digest exception is inherited by another run or automatic cleanup.

## 16. Implemented boundary

Items 1 through 7 are implemented in the loaded runtime. The acceptance bundle
uses isolated lifecycle state, a live read-only identity probe, a live rejected
wrong-identity probe, and one successful official Delete of a disposable
no-turn sentinel. It deliberately does not delete the current production
arsenal session merely to manufacture deployment evidence.

The first real catalog-update run is the production business-integration
exercise. If it reaches an ambiguous acknowledgement, the correct terminal
state is `DELETE_UNKNOWN` with the fixed-key lease retained; operators must not
replace that result with direct file or SQLite cleanup.

Implementation must stop at gate 1 if the loaded runtime cannot supply the
required lifecycle identity. That is a deliberate fail-closed result, not
permission to weaken the delete request.

## 17. Acceptance evidence (2026-10-03)

The final acceptance bundle used the loaded runtime and one disposable explicit
session whose creation started no model run. It did not delete or reset the
production arsenal session.

- Live `sessions.describe` returned `sessionId`, `lifecycleRevision`,
  `updatedAt`, `status=idle`, `hasActiveRun=false`, `activeRunIds=[]`, and no
  active writer for both the production target and the sentinel.
- The sentinel was deleted through Gateway `sessions.delete` with the exact
  captured `expectedSessionId`, `expectedLifecycleRevision`, and
  `expectedSessionUpdatedAt`. The official response reported `deleted=true`.
- A subsequent official read returned no sentinel session.
- The digest of all 70 non-sentinel QQMA session identities was identical
  before and after Delete:
  `97ff9494dd74e4c1da445399fb901d36b486847f7b2b7199e6bdfe78b61b3c9b`.
- The production arsenal session retained the same session id, lifecycle
  revision, and updated time, and remained idle with no active work.
- The merchandise ledger SHA-256 was unchanged:
  `59D234BFC6A1EB679A44A0E1985DA10EA480F533DC1D728BFEBEB1504036B5E6`.
- Gateway returned one `.zst` archive path. The file existed, was readable, and
  passed zstd integrity validation. It was retained rather than manually
  removed, consistent with the official archive contract.
- The isolated lifecycle suite passed 17 checks, including exact-request retry
  after timeout, restart recovery without a second turn, replacement-session
  rejection, contradictory running/owner snapshot rejection, notice
  pending-to-sent continuity, other-session and ledger preservation, and
  fail-closed handling of an unreadable official archive.
- After loading the final code, `qqagent.service`, `qqagent-worker.service`, and
  `openclaw-gateway.service` were active; `/health` reported both the mirror and
  lifecycle coordinator alive with no coordinator error.

This evidence proves the transport, fencing, archive, and non-regression path.
The first real arsenal run remains necessary to observe the full business flow
end to end, but it is no longer needed to prove that the official conditional
Delete contract is usable or that an unrelated session survives it.
