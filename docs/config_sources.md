# AIR configuration boundaries

The [AIR README](../README.md) links the active documentation chain.

Tracked contracts are the root Compose definition, Docker image and entrypoint,
plugin manifests, release templates, and the
[capability matrix](../release/alyx-runtime/capabilities.yaml).
Production account configuration, credentials, state, logs, media, and external
model-platform settings are instance-owned inputs outside the repository.

`ALYX_RUNTIME_ROOT` is the application configuration authority. Its four files
are `alyx-runtime.runtime-config.yaml`, `alyx-runtime.bridge.yaml`,
`snowluma.yaml`, and `plugins.yaml` for the supported SnowLuma deployment.
The instance's `compose.env` binds unique host paths, ports, and identity.
The instance's `secrets.env` owns the MCP, inbound webhook, and outbound API
tokens. Deployment preflight validates projections to the SnowLuma and DSH
consumers without printing secret values.

The OpenClaw configuration mount is compatibility configuration, not a model
task interface. External model platforms communicate through AIR MCP.
Do not share writable state or consumer bindings between accounts.

Follow the [release workflow](../release/alyx-runtime/README.md) to create and
validate an external instance and the [Docker guide](../deploy/docker/README.md)
for topology. A rendered plan is an operator template, not a deployed account.
