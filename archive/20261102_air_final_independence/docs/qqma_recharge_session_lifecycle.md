# QQMA recharge fixed-session lifecycle

The recharge lane owns exactly `agent:qqmanageragent:qqma-recharge` for agent
`qqmanageragent`.  `qqma_recharge_session_lifecycle.py` is its sole cleanup
owner; the Arsenal lifecycle does not participate.

1. The dispatcher first confirms the fixed key is absent, persists a reset
   intent, then creates the fresh official session with `sessions.reset`.
   Reset must be followed by `sessions.describe` with a real session id and
   lifecycle revision. A reset acknowledgement/read failure is held and is
   never retried or adopted as a new order.
2. `submission_execution()` holds the existing cross-process execution lock
   across the durable `SUBMIT_IN_FLIGHT` claim, model submit, and identity bind.
   The coordinator cannot mistake a slow live submit for a crashed one, and a
   duplicate dispatcher cannot submit a second turn. A successful submit must
   return a run id and bind to the same official `sessions.describe` incarnation:
   running sessions use `activeWriterRunId`; terminal sessions use `lastRunId`.
3. Terminal business evidence is persisted with the order artifact.  Only
   completed, explicitly skipped test purchases, aborts, out-of-stock, and
   operator cancellation may progress to cleanup. Unknown payment/logout or
   unconfirmed submission stays held with its artifacts intact.
4. Startup only starts the background coordinator; even its first reconciliation
   runs in that thread, without delaying service health on Gateway RPC. It only
   reconciles this pre-existing record. It never
   submits, injects a follow-up turn, discovers historical fixed sessions, or
   removes order artifacts.
5. Before `sessions.delete`, a fresh official snapshot must retain the bound
   session id, lifecycle revision, run id, `done` status, an end timestamp, and
   no active run. The deletion uses those exact CAS fields.
6. `sessions.delete` is persisted as `DELETE_IN_FLIGHT` with its exact CAS
   request before the RPC. Cleanup requires both a successful official
   acknowledgement containing at least one archived-transcript path and a
   later official absent read. An acknowledgement timeout, an empty archive
   receipt, or absence without the receipt remains held for manual
   reconciliation; it is never retried automatically.

The queue will not launch a later main-control order while this lane record is
not `CLEANED`.  Legacy fixed sessions without a record are deliberately not
adopted or deleted.

`fixed_lane.json` is only the active-lane pointer.  On cleanup, the complete
official identity, delete response, and archive receipt are copied to the
same owner's `runs/<task_id>.json` audit record before a later order may reuse
the pointer.  Those historical receipts are not eligible for automatic retry
or deletion.
