# AIR normalized-turn call path

This is the public, provider-safe execution path for one accepted message turn.
It documents stable ownership rather than local endpoints, account policy, or
provider implementation details. For the verified container topology, use the
[Docker deployment guide](../deploy/docker/README.md).

The repository [README](../README.md) defines the corresponding AIR component
map and public capability boundary.

```text
adapter ingress
  -> adapter admission and normalized event
  -> AIR admission and plugin/session decisions
  -> normalized turn execution and session worker coordination
  -> adapter-specific delivery projection
  -> originating channel
```

## 1. Adapter ingress

The configured adapter validates and adopts a provider event, normalizes its
transport-specific fields, and supplies the delivery facts required to answer
on the originating channel. The adapter owns provider-specific identity,
formatting, media representation, and delivery receipt interpretation.

The verified deployed adapter is SnowLuma. An adapter abstraction is not by
itself evidence that another provider is deployable; the [release capability
matrix](../release/alyx-runtime/README.md) is authoritative for that question.

## 2. AIR admission and extension points

AIR converts an accepted event into one normalized turn. Framework admission,
session-control decisions, and lifecycle coordination use typed runtime
contracts. The manifest-driven plugin runtime may then handle a plugin-owned
capability, contribute typed context, or decline the event.

A plugin that supplies prompt context does so through its declared contributor
operation. AIR validates the receipt and preserves deterministic ordering, but
the plugin remains the owner of its content, scope, and state mutation rules.
An unhandled or rejected plugin capability does not create an alternative
adapter or delivery path.

## 3. Session and turn execution

`AirTurnRuntime` executes the canonical Router-to-delivery flow for a
normalized request. It coordinates the configured session worker, carries
turn-scoped delivery context, applies generic no-reply and acknowledgement
handling, and releases owned turn lifecycle work exactly once.

The deployed baseline uses a private worker paired with an independently
operated external OpenClaw Gateway. Session control is an AIR/session-runtime
concern; a business plugin does not own global session identity or transport
delivery.

## 4. Delivery projection

AIR produces a normalized reply outcome. The adapter projects it back into its
provider-specific outgoing representation and is the sole owner of the actual
transport send and receipt. Generic turn logic does not encode a second
provider-specific send route.

## Boundary checks

- A normal turn has one accepted adapter ingress and one adapter delivery
  projection.
- Plugin-owned handling terminates only through its typed result; it must not
  depend on hidden framework copies of its business behavior.
- Prompt fragments are optional, validated additions to a session request, not
  a bypass around normal turn admission or delivery.
- Provider support is a release/deployment claim only when the capability
  matrix and its acceptance evidence mark it deployable.
