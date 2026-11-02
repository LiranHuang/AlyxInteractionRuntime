# Alyx Interaction Runtime (AIR)

AIR owns inbound admission, normalized turns, plugin capabilities, model tasks,
and delivery receipts. One account uses one AIR Compose project and isolated
configuration, secrets, state, logs, and media.

The supported inbound adapter is SnowLuma. AIR exposes exactly two listeners:
ingress and health on container port 18910, and authenticated MCP on 18911.
External model platforms claim tasks, bind sessions, and submit results through
MCP. AIR applies the plugin output chain and sends replies through SnowLuma.
There is no standalone Worker or account-reconciler service.

Start with the [architecture](docs/architecture.md), then follow the
[configuration boundaries](docs/config_sources.md) and
[Docker deployment guide](deploy/docker/README.md). The
[turn call path](docs/runtime_call_path.md) describes execution ownership.
The [release bundle](release/alyx-runtime/README.md) and its
[capability matrix](release/alyx-runtime/capabilities.yaml) distinguish supported
deployment from dry-run planning. NapCat is planned and cannot be applied.

Source composition starts at [app/main.py](app/main.py); normalized execution
is owned by [app/air_turn_runtime.py](app/air_turn_runtime.py). Plugin inventory
is declared by [plugins.yaml](alyx_interaction_runtime/config/plugins.yaml).
Production inputs stay outside Git. Historical deployment files and old design
records live in the [dated archive](archive/20261102_air_final_independence/MANIFEST.md);
they do not define the active runtime contract.
