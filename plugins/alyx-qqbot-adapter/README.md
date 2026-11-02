# AlyxInteractionRuntime QQBot Adapter

Thin in-process OpenClaw adapter. It claims configured QQBot conversations at
`reply_dispatch`, submits the transport-neutral message to the existing AIR
runtime, and exposes one authenticated outbound route backed by the official
QQBot public API. Single-image mixed replies use one native rich-media request
with coalesced text content; ordered multi-image replies retain the channel
adapter's multi-message behavior. It does not run a separate daemon and does
not modify the installed `@openclaw/qqbot` package.

The adapter pins `@openclaw/qqbot@2026.7.1` because that release exposes its
atomic media sender from a versioned bundle path rather than its stable API
barrel. A QQBot package upgrade must update and rebuild this import explicitly.
