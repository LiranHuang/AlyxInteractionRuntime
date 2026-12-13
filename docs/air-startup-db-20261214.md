# Goal Execution Card — air-startup-db-20261214

Recovery location: `docs/air-startup-db-20261214.md` in the canonical AIR repository.

Observable outcome: AIR starts without synchronous task-database initialization blocking its event loop or recovery scanning task payloads; all existing task records remain, and QQ 534612161 ↔ Alyx private command receives one verified reply.

Scope and authority: user authorized the repair, preserving records, runtime adoption, and one private QQ acceptance reply. Preserve unrelated dirty router.py and test_group_direct_router_entry_identity.py. No task deletion, purge, database replacement, account changes, DSH restart, or other recipient sends. Existing ownership, leases, delivery fencing and task state semantics remain unchanged. Stop deployment on conflicting runtime identity or data integrity failure. Retain recovery through prior Git revision and the same persistent database.

Progress: 1/3 accepted.

1. Indexed, nonblocking startup recovery
   Scope: existing AirTaskStore initialization and run_air_outbound_delivery; production image 8ba83a18, development baseline 6874b1c5.
   Implement: enumerate account keys through existing covering index and recover completed/waiting_result rows with account-qualified indexed updates; offload lazy runtime initialization via asyncio.to_thread at the outbound pump. Update focused existing tests, preserve task payloads and states except the existing recovery transition.
   Accept: recovery query uses index search without task-table scan; reopen with multiple accounts preserves every task/payload and only intended recovery transitions; event-loop heartbeat executes while initialization is deliberately held. Existing targeted delivery test remains valid. Evidence binds scoped commit.
   State: [√] Existing owners changed with no new schema, index or state store. Four focused tests passed: indexed hot/startup selection, complete 12-row/two-account field preservation on reopen, heartbeat during held initialization, and existing in-turn media delivery. First test attempt had a fixture transaction error; corrected only that fixture and reran its failed case successfully. Scoped source commit follows; no further source changes pending.

2. Adopt and load the repaired AIR runtime
   Scope: depends on result 1; canonical Compose alyx instance only, existing persistent mounts.
   Implement: scoped local commit; build from committed source excluding unrelated dirt; preserve current runtime image changes, record old/new image IDs, recreate only AIR with existing env/secrets and persistent mounts, use canonical status/restart path as applicable. Remove old image after accepted adoption per project policy; preserve rollback via Git/rebuild and retained database.
   Accept: new runtime revision matches adopted code, startup completes without the prior multi-minute blocking, real database recovery plan is indexed, old task identities retained and persistent mounts unchanged. Previous image is absent or an exact external owner/cleanup blocker is recorded.
   State: [→] Preparing committed-source build, preserving two unrelated dirty files. Old image sha256:84b3cbca824d0caf41c023deb06a30fa740c7cadc6fc8da137da50db6602d5a8, tag alyx-interaction-runtime:8ba83a18. Baseline delta to main changes only previously adopted Steam-login helper/tests; neither task source differs. Build context will be git archive of the scoped commit, excluding all working-tree dirt.

3. QQ private end-to-end acceptance and closure
   Scope: depends on result 2; user confirmed QQ 534612161 ↔ Alyx private, one test reply only.
   Implement: exercise existing QQ/AIR command admission and delivery path with unique marker; correlate receive, command result, send action and QQ server receipt. No other channel messages. Record evidence, close owned lifecycle records and temporary build context/container resources, commit maintained acceptance record.
   Accept: one successful QQ response with matching marker and QQ retcode=0 delivery receipt; do not substitute AIR task enqueue or service health. All task-owned source committed, unrelated dirt preserved, no orphan temporary outputs.
   State: [×] Destination authorized; await deployed runtime. If authentic inbound cannot be generated locally, request one user-origin command and retain this result open until its receipt is confirmed.

Owner map: QQ SnowLuma webhook → AIR ingress/MCP → air_task_runtime.py::get_air_task_runtime → air_task_store.py::AirTaskStore.__init__ (recovery UPDATE). Container lifespan schedules air_outbound_runtime.py::run_air_outbound_delivery, whose initial synchronous get_air_task_runtime call blocks the event loop before its first await.
