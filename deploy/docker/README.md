# AIR Docker baseline

This is the supported container topology for **Alyx Interaction Runtime**:
one selected inbound adapter (SnowLuma or NapCat) with an independently
operated external OpenClaw Gateway for each AIR instance.

It starts three containers from one pinned image:

- `air` exposes port `18910` and hosts the Alyx QQ Adapter, Alyx Session Runtime,
  and Alyx Plugin Runtime.
- `worker` is private to the Compose network on port `18916` and connects to the
  external OpenClaw Gateway.
- `account_reconciler` probes the selected SnowLuma OneBot endpoint and writes
  its current login and readiness to this instance's state volume. It exits
  without a probe when NapCat is selected.

The three long-running processes use Docker's `restart: always` policy, matching
the `Restart=always` supervision contract of the corresponding WSL systemd
services. `docker compose down` remains the explicit operator stop boundary.
AIR binds to `127.0.0.1` on the host by default; set `ALYX_AIR_BIND_HOST` only
when an intentionally external MCP or health client must reach the instance.

The package does not deploy or configure OpenClaw Gateway, NapCat, Codex,
DeepSeek harness, WorkBuddy, or a generic API provider. Those selections remain
governed by `release/alyx-runtime/capabilities.yaml`.

## Instance isolation

One AIR deployment handles one selected inbound account configuration. Its Compose
project name, host port, runtime-config root, OpenClaw config mount, Gateway
URL/token, AIR state, logs, and media must be exclusive to that instance.
Compose derives its container, network, and named-volume names from the
required `ALYX_INSTANCE` project name, so two instances may share an image tag
but must use different instance names and host ports.

The release runtime template puts memory and its knowledge index beneath
`/opt/alyx/qq_agent_service/state/plugins/memory/data`, inside that instance's
state volume. If supplying a custom runtime configuration, set the active
agent's `external_dependencies` memory paths to a writable, persistent,
instance-exclusive location; an unset path falls back outside the state volume.

AIR currently does **not** support several instances sharing one external
OpenClaw Gateway/session-state domain: their active-agent session namespaces
can collide. Give every instance its own Gateway configuration and state domain
until a separately validated session-namespace migration exists.

`ALYX_WORKER_SESSION_KEY` is deliberately a supported agent main key rather
than an instance-qualified key. The release validator requires it to match the
instance's configured active agent; the independent Gateway/state domain is
what prevents session collision between instances.

## Configure

Copy `air.env.example` to a separately named environment file such as
`.env.air-alpha`, then replace every `replace-with` value. Supply a real
external runtime-config root containing `alyx-runtime.runtime-config.yaml`,
`alyx-runtime.bridge.yaml`, the selected adapter file (`snowluma.yaml` or
`napcat.yaml`), and `plugins.yaml`; mount the instance's writable
OpenClaw configuration directory containing `openclaw.json`; and inject that
instance's Gateway token through a secret manager or deployment environment.
Do not commit any environment file, runtime state, media, or OpenClaw
configuration.

Set `ALYX_INBOUND_ADAPTER` to `snowluma` or `napcat`; it must agree with the
single selected adapter file. The runtime configuration must set
`persistent_backend.worker_url` and the mirror worker URL to
`http://worker:18916`. It must contain an explicit ACL and selected-adapter
account configuration. The checked-in release templates are deliberately
incomplete and are suitable only for `docker compose config`, not for production.
The release-local provisioning wrappers only create external operator templates;
they never invoke Docker, log in, contact a provider, or start a service.

## Validate and run

```bash
set -a
. ./.env.air-alpha
set +a
docker compose --env-file .env.air-alpha config
docker compose --env-file .env.air-alpha build
docker compose --env-file .env.air-alpha up -d
docker compose --env-file .env.air-alpha ps
curl "http://127.0.0.1:${ALYX_AIR_PORT}/health"
```

The worker fails closed when its OpenClaw config mount, gateway URL, gateway
token, or pinned OpenClaw distribution is absent. AIR fails closed when its
external runtime, bridge, selected adapter, or OpenClaw config file is absent.
For SnowLuma, the configured OneBot endpoint must be reachable from the Compose
network; an address such as `127.0.0.1` refers to the reconciler container, not
the host or another container. Inbound SnowLuma events are rejected until the
account probe reports ready.

For a second SnowLuma or NapCat account, use a different environment file with a
different `ALYX_INSTANCE`, `ALYX_AIR_PORT`, `ALYX_RUNTIME_ROOT_HOST`,
`ALYX_OPENCLAW_CONFIG_HOST`, `ALYX_GATEWAY_URL`, gateway token, and Gateway
state domain. Keep `ALYX_AIR_BIND_HOST=127.0.0.1` unless that instance has a
separately secured external listener. Start it with the same commands and its
own environment file.

### SnowLuma file attachments

When SnowLuma returns a local file path, share the corresponding directory with
only the matching AIR instance. Mount the same host directory in SnowLuma and
set `ALYX_SNOWLUMA_FILES_HOST` in that AIR instance's environment file. In its
external `snowluma.yaml`, configure `snowluma.file_mount.source_root` as the
absolute path of that directory inside SnowLuma and `local_root` as
`/run/alyx/snowluma-files`. The source root must match the paths returned by
SnowLuma; do not assume the example in the template is the actual download
directory. AIR rejects files outside that root, missing files, and symlinks
escaping the mounted directory.

For this instance, include the optional overlay in every Compose command:

```bash
docker compose --env-file .env.air-alpha -f compose.yaml -f compose.snowluma-files.yaml config
docker compose --env-file .env.air-alpha -f compose.yaml -f compose.snowluma-files.yaml up -d
```

The overlay mounts that host directory read-only into AIR. Use a separate host
directory and configuration for each SnowLuma account. This overlay is not
automatically selected by the release wrapper; use these Compose commands when
the shared file mount is needed. URL-based attachments do not need the mount.

For an instance created through `release/alyx-runtime`, the release wrapper can
run this same validated Compose sequence after operator configuration is
complete: `--inbound <snowluma|napcat> --llm openclaw --apply-instance-root <root>`.
