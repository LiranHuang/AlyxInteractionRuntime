# QQA → QQMA Session Mirror Redesign Plan

Date: 2026-05-17
Status: design baseline before implementation

## Goal

Replace the redundant QQA ↔ QQMA persistent-backend waiting/relay/fallback communication layer with a clean session-mirror delivery model.

QQA remains the only QQ entrance and the only QQ outbound sender.

## Non-goals / preserved behavior

Do **not** replace or bypass the existing NapCat → QQA ingress layer.

The following QQA behavior must remain in the main path:

- NapCat message normalization
- system / notice / meta event filtering
- @ detection and non-@ group trigger rules
- QQA command parsing and help handling
- QQA ACL / permission checks
- QQA local skills and plugin system
- local feature handling such as WOTB, weekly reports, deer check-in, farm, merit, niuniu, join/bridge flows, etc.
- existing payload construction before QQMA dispatch
- Alyx/persona prompt injection
- current speaker/user profile injection
- group memory injection
- single-user recent context injection
- image/path/attachment forwarding capability
- mixed text/image/sticker outbound capability

Only the QQA ↔ QQMA reply transport layer is in scope.

## Correct session routing rule

### Group chats

A QQ group uses exactly one shared QQMA session:

```text
group:{group_id} -> session_id
```

Do **not** create one QQMA session per group user.

The group user's `user_id` remains turn metadata only. It is used for current speaker context, user profile/recent-context injection, audit, and optional reply mention when the output can be reliably correlated to that user's inbound turn.

### Private chats

A private QQ chat uses one QQMA session per user:

```text
private:{user_id} -> session_id
```

## Proposed main path

```text
NapCat
  -> QQA inbound normalizer
  -> QQA filters / commands / local skills / plugin router
  -> if QQMA is needed:
       route_key = group:{group_id} or private:{user_id}
       session_id = session route table lookup/create
       submit payload to QQMA session

QQMA session output
  -> QQA session mirror listener
  -> session_id route lookup
  -> QQA outbound
  -> NapCat
  -> QQ frontend
```

QQA should no longer treat QQMA as a request/response backend that must return inside a response window.

## Persistent state

### 1. Session route table

Single source of truth for where QQMA session outputs should be sent.

```json
{
  "group:469117293": {
    "scene": "group",
    "group_id": "469117293",
    "session_id": "agent:qqmanageragent:conv:dc024fe8666e",
    "last_seen_output_id": "...",
    "created_at": "...",
    "updated_at": "..."
  },
  "private:534612161": {
    "scene": "private",
    "user_id": "534612161",
    "session_id": "agent:qqmanageragent:conv:xxxx",
    "last_seen_output_id": "...",
    "created_at": "...",
    "updated_at": "..."
  }
}
```

### 2. Turn correlation table

Used only for user-level context and optional mentions. It must not split group sessions.

```json
{
  "run_or_inbound_id": {
    "session_id": "agent:qqmanageragent:conv:dc024fe8666e",
    "scene": "group",
    "group_id": "469117293",
    "speaker_user_id": "534612161",
    "inbound_message_id": "...",
    "submitted_at": "..."
  }
}
```

If a QQMA output cannot be reliably correlated to a specific group speaker, QQA should send it to the group without guessing a mention target.

## QQMA session mirror listener

Add a long-running QQA-side listener analogous to the NapCat listener.

Responsibilities:

1. Load active session routes.
2. Listen to or incrementally read QQMA session assistant outputs.
3. For each new output after the route cursor:
   - ignore terminal silence tokens such as `NO_REPLY` and `__NO_REPLY__`
   - preserve text/media/mixed output structure where available
   - find the route by `session_id`
   - group route: send to `group_id`
   - private route: send to `user_id`
   - update the session cursor only after successful or intentionally suppressed handling
4. Keep delivery idempotent across restarts.

Preferred input source is an OpenClaw session event stream if available. If only `sessions.get` is available, it should be one durable global mirror loop with cursors, not per-request temporary polling.

## Output delivery rules

QQMA assistant outputs are delivery events, not fallback candidates.

- short assistant replies: forward immediately
- final assistant replies: forward immediately
- multi-part assistant outputs: forward in order
- media outputs: preserve current QQA/NapCat media send path
- `NO_REPLY` / `__NO_REPLY__`: suppress and advance cursor
- duplicate outputs: suppress via output id / hash cursor

The main path should not classify outputs as first/interim/final/deferred/fallback.

## Old communication layer to retire

After the mirror path is proven, remove or archive the old overlapping paths:

- `agent.wait` as a QQA reply transport requirement
- per-request `sessions.get` fallback reply extraction
- timeout fallback text handling
- `latest_assistant_timestamp` response-window logic
- `/poll-final`
- `qqma_deferred_relay.py`
- interim/final reply classification for delivery
- per-request relay threads

The payload-building parts of `openclaw_persistent_backend.py` can be retained or moved into a new submit-only QQMA client, but it should stop owning QQ outbound reply extraction.

## Migration plan

### Phase 0 — baseline

Commit and push this design document before implementation starts.

### Phase 1 — route state only

Add/normalize the route table and turn correlation table.

- group route key: `group:{group_id}`
- private route key: `private:{user_id}`
- no group-user session splitting
- preserve existing QQMA payload injection

### Phase 2 — observe-only mirror listener

Add the QQMA mirror listener in observe-only mode.

- read active sessions
- detect new assistant outputs
- audit route decisions
- do not send QQ messages yet
- compare observed outputs against current persistent-backend/deferred behavior

### Phase 3 — mirror delivery enabled

Enable mirror delivery for QQMA assistant outputs.

- QQA submits to QQMA and returns silence for the immediate call path
- mirror listener owns QQMA output forwarding
- existing local QQA skills still return directly as before
- old deferred relay remains disabled or shadow-only during validation

### Phase 4 — remove old paths

After validation, remove stale overlapping delivery logic.

- no fallback text
- no response windows
- no per-request polling relay
- no first/final/interim delivery distinction

## Verification gates

Before claiming implementation complete:

- group route test: two users in the same group resolve to the same session_id
- private route test: two private users resolve to different session_ids
- parallel route test: multiple group/private sessions emit outputs and route correctly
- no-window test: delayed QQMA output still forwards after the old timeout window would have expired
- short-output test: short QQMA reply forwards immediately
- multi-output test: multiple outputs forward in order without duplication
- silence test: `NO_REPLY` / `__NO_REPLY__` never reaches QQ
- local-plugin test: QQA local commands/skills still bypass QQMA where intended
- prompt/image preservation test: existing persona/profile/group-memory/recent-context/image forwarding payloads are unchanged
- restart recovery test: listener restarts without duplicate sends and resumes from cursor
- service health: QQA and worker health endpoints OK after restart

## Design risk notes

- If OpenClaw does not expose a reliable session event stream, `sessions.get` mirror mode must use durable cursors and bounded scan windows.
- Group session sharing means unrelated users in one group share conversational history by design; speaker identity must remain explicit in the injected current-speaker block.
- Mentioning a group user is optional and only safe when output correlation is reliable.
- Existing QQMA prompt/schema constraints remain higher priority than mirror delivery convenience.
