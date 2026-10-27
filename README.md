# Alyx Interaction Runtime (AIR)

Alyx Interaction Runtime is a provider-neutral message runtime for Alyx. It
accepts adapter events, normalizes one conversation turn, assembles governed
context, dispatches plugin capabilities, coordinates a session worker, and
projects the result to the originating channel.

## Architecture

```text
adapter ingress
  -> AIR normalization and admission
  -> Alyx Session Runtime / worker
  -> plugin-provided context and prompt fragments
  -> adapter delivery projection
```

The repository keeps these responsibilities separate:

- **Alyx Interaction Runtime (AIR)** owns normalized turn coordination and
  framework-neutral lifecycle boundaries.
- **Alyx QQ Adapter** owns the SnowLuma/QQ transport projection.
- **Alyx Session Runtime** owns session control, worker coordination, and
  delivery receipts.
- **Alyx Plugin Runtime** owns manifest loading, lifecycle hooks, typed
  capability dispatch, and optional context contributions.

Plugins can add their own validated blocks to a session prompt through a
manifest-declared operation. AIR collects only opted-in contributors, validates
their structured receipts, isolates failures, and preserves deterministic
ordering. A plugin therefore owns both the contents and conditions of its own
injected block; the framework does not hard-code plugin-specific prompt text.

## Supported baseline

The currently verified container baseline is:

- SnowLuma inbound and outbound through the Alyx QQ Adapter;
- an independently operated external OpenClaw Gateway per AIR instance;
- one AIR Compose project per account/session-state domain;
- isolated state, logs, media, runtime configuration, and worker networking per
  instance.

The complete topology, isolation constraints, required external configuration,
and validation procedure are maintained in the
[Docker deployment guide](deploy/docker/README.md). The root Compose definition
is [compose.yaml](compose.yaml).

## Release capabilities

The public release bundle distinguishes implemented integrations from planned
ones and avoids treating a plan as a deployment. Its capability matrix, persona
ownership rules, and dry-run release planner are documented in
[release/alyx-runtime](release/alyx-runtime/README.md).

Do not infer support for an inbound adapter or model provider solely from a
configuration name. A production deployment is supported only when the
capability matrix says it is deployable and its adapter contract has acceptance
evidence.

## Configuration and safety

Production credentials, account-specific runtime configuration, session state,
media, and Gateway state are external deployment inputs. The Docker baseline
requires each instance to use its own configuration and session-state domain;
do not commit production credentials, runtime state, or per-instance media.
Sharing a Gateway state domain between instances is not a supported topology.

## Repository guide

- [Docker deployment guide](deploy/docker/README.md) — supported container
  baseline and instance isolation.
- [Release bundle](release/alyx-runtime/README.md) — capability matrix and
  secret-free planning workflow.
- [Plugin manifests](qq_agent_service/config/plugins.yaml) — configured plugin
  inventory.
- [AIR source](app/main.py) — HTTP composition entrypoint.
- [Turn runtime](app/air_turn_runtime.py) — canonical normalized
  Router-to-delivery execution path.
