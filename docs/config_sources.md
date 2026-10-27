# AIR configuration boundaries

AIR separates repository contracts from per-instance operational inputs. This
document is a public boundary guide, not a substitute for a deployment
environment file or an operator runbook.

## Repository contracts

Tracked repository files define portable contracts and defaults. Examples
include:

- `compose.yaml` and `deploy/docker/` for the checked-in container topology;
- `qq_agent_service/config/plugins.yaml` and plugin package manifests for the
  configured plugin inventory and public plugin identity;
- source-level AIR, adapter, session, and plugin-runtime contracts;
- `release/alyx-runtime/capabilities.yaml` for the distinction between
  implemented and planned integrations.

Repository contracts and checked-in defaults are not production deployment
credentials or a source of active session state. Production account-specific
configuration, secrets, runtime state, media, and Gateway state must be
supplied externally for each deployment.

## Per-instance deployment inputs

Every AIR deployment receives its account-specific runtime configuration from
outside the repository. A production instance must provide its own:

- runtime and account configuration;
- secrets and Gateway authentication material through an appropriate deployment
  secret mechanism;
- writable state, logs, and media locations;
- OpenClaw Gateway configuration and session-state domain;
- unique Compose instance identity and any externally exposed listener mapping.

The [Docker deployment guide](../deploy/docker/README.md) defines the verified
SnowLuma plus external OpenClaw baseline, required isolation, and validation
sequence. It is authoritative for mutable deployment detail.

## Configuration ownership

Plugin inventory and plugin contracts are repository-owned; a plugin owns the
meaning of its own options, state, prompt fragments, and feature scope. AIR
owns generic loading, validation, typed dispatch, and lifecycle boundaries. An
adapter owns provider-specific transport configuration and projection. Session
worker and Gateway configuration remain deployment inputs rather than plugin
configuration.

Do not infer a supported runtime topology from a dormant configuration key,
template name, or adapter interface. The [release bundle](../release/alyx-runtime/README.md)
and Docker guide state which integrations are deployable.

## Isolation rules

One verified AIR Compose project represents one SnowLuma account/session-state
domain. Its state, logs, media, runtime configuration, and Gateway/session
domain must be isolated from every other instance. Sharing a Gateway
session-state domain is unsupported until a separately validated migration
establishes safe namespaces.

When a configuration contract changes, update the canonical deployment or
release documentation first, then keep this boundary description and the root
[README](../README.md) aligned.
