# QQAgent Conversation Mode

> Current truth source for this topic: `qq_agent_service/config/config.yaml` and current code.
>
> This document describes current conversation ownership and reset boundaries. It must not be used to infer that legacy CLI fallback is still part of the active backend path.

Current mode: `hybrid`

## Meaning

- QQAgent owns `conversation_id` construction.
- QQAgent owns per-conversation recent/context/cache/busy/rate-limit isolation.
- OpenClaw persistent backend uses per-conversation `session_key` mapping.
- We do **not** currently claim pure OpenClaw-only independent session persistence.

## Conversation ID rules

- Group chat: `group:<group_id>`
- Private chat: `private:<user_id>`

QQAgent prefers group scope when `group_id` is present.

## OpenClaw session key rules

- `group:<group_id>` -> `agent:qqmanageragent:conv:<hash>`
- `private:<user_id>` -> `agent:qqmanageragent:conv:<hash>`

Where `<hash>` is the first 12 hex chars of `sha256(conversation_id)`.

This mapping is deterministic and stored in:

- `qq_agent_service/state/openclaw_sessions.json`

## Reset behavior

Supported commands:

- `重置本群上下文`
- `重置我的私聊上下文`

Current reset guarantees:

- reset QQAgent local conversation context
- reset QQAgent local OpenClaw session mapping

Current non-guarantees:

- OpenClaw remote session reset is unsupported / not guaranteed

## What has been verified

- uncached persistent request path works
- cross-group isolation works
- private-group isolation works
- reset command works locally
- persistent production path is active

## Current backend note

Current runtime config indicates:

- `model_backend.mode = persistent`
- `persistent_backend.per_conversation_session = true`
- `persistent_backend.fallback_to_cli = false`
- `persistent_backend.fallback_to_default_session = false`

So this document should be read as:

- conversation ownership is `hybrid`
- backend main path is persistent
- CLI fallback is not part of the active runtime backend path

## Operational note

Persistent production can remain enabled, but this should still be described as `hybrid`, not `openclaw_session`.
