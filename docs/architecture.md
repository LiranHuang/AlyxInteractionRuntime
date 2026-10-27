# Alyx Interaction Runtime architecture

This document describes the durable public boundary of **Alyx Interaction
Runtime (AIR)**. It deliberately does not describe host-specific commands,
account policy, credentials, runtime state, or an unverified provider as a
supported deployment.

For the concise public entrypoint, start with the repository [README](../README.md).

The verified container baseline is one AIR instance for one SnowLuma account
and session-state domain, paired with an independent external OpenClaw Gateway.
The exact topology and isolation requirements are maintained in the [Docker
deployment guide](../deploy/docker/README.md). Supported and planned release
capabilities are maintained in the [release bundle](../release/alyx-runtime/README.md).

## Ownership map

```text
adapter event
  -> Alyx QQ Adapter admission and normalization
  -> AIR normalized-turn coordination
  -> Alyx Session Runtime / external worker
  -> Alyx QQ Adapter delivery projection
```

- **AIR composition**: `app/main.py` is the HTTP composition and lifecycle
  entrypoint. It wires the configured adapter, plugin host, session services,
  and normalized turn runtime; it is not a second home for plugin business
  policy.
- **Alyx QQ Adapter**: the adapter runtime and provider-specific adapter
  modules own transport admission, event normalization, reply projection, and
  provider delivery receipts. The currently verified deployment adapter is
  SnowLuma.
- **Alyx Session Runtime**: `app/air_turn_runtime.py` owns the canonical
  generic execution of one accepted normalized turn. It coordinates Router and
  worker results, generic delivery decisions, delivery acknowledgement, and
  turn-scoped lifecycle release without becoming a provider implementation.
- **Alyx Plugin Runtime**: `qqa_core` and `qqa_plugin_sdk` own manifest loading,
  typed capability dispatch, lifecycle hooks, and plugin service boundaries.
  Business behavior, group scope, state, and mutation rules remain with their
  owning plugins.
- **External session worker and Gateway**: worker coordination is separated
  from adapter transport. The deployed baseline uses an external OpenClaw
  Gateway; each AIR instance needs an independent Gateway/session-state domain.

## Plugin-provided prompt context

Plugins may contribute session-prompt blocks only through a declared, typed
operation. AIR collects opted-in contributors, validates structured receipts,
isolates a contributor failure, rejects collisions, and applies a deterministic
order. A plugin owns its own fragment's content and admission conditions;
framework code must not recreate plugin-specific prompt text.

This applies equally to optional contextual information and to plugin-owned
actions: a plugin can extend a normalized turn through its public contract, but
it does not take over adapter transport, session identity, or global delivery.

## Deployment boundary

One Compose project is one AIR instance. Its runtime configuration, account
configuration, state, logs, media, and worker networking are isolated from
other instances. Multiple instances must not share a Gateway/session-state
domain unless a separately validated namespace migration makes that topology
safe.

Repository manifests describe contracts and configured plugin inventory. Real
credentials, account-specific values, deployment configuration, state, media,
and Gateway configuration are external inputs. See [configuration boundaries](config_sources.md)
for the public configuration model and [compose.yaml](../compose.yaml) for the
checked-in topology contract.
