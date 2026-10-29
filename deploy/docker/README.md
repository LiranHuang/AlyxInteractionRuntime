# AIR Docker runtime

The supported topology is **one SnowLuma account per AIR container**. Each
container has one AIR runtime, one plugin/config/state domain, and exactly two
listener ports:

- `18910`: SnowLuma webhook ingress and AIR health only.
- `18911`: authenticated AIR MCP (`/mcp`) for DSH, Codex, and OpenClaw clients.

There is no Worker or account-reconciler sidecar. The AIR process owns both
listeners and the SnowLuma account lifecycle. Model clients never call
SnowLuma directly: they claim work and return results through AIR MCP; AIR then
runs the plugin output chain and its QQ Adapter actively calls the configured
SnowLuma send API. A model result is not delivered until SnowLuma returns a
successful send receipt.

## Instance isolation

Use a distinct Compose project name, environment file, host ports, runtime
configuration root, OpenClaw compatibility configuration, state volume, logs,
media, MCP token, SnowLuma endpoint, account identity, and ACL for every
account. Two instances may share the immutable image only.

The checked-in Compose file publishes both listeners on `127.0.0.1` by
default. Keep that default unless an authenticated client must connect through
an explicitly allowlisted hostname. `ALYX_MCP_ALLOWED_HOSTS` and
`ALYX_MCP_ALLOWED_ORIGINS` are exact MCP DNS-rebinding allowlists, not CORS
wildcards.

`OPENCLAW_CONFIG_PATH` remains mounted during the MCP migration because the
current Session Runtime still reads existing model/session compatibility
configuration. It is not a second task or reply interface and will be removed
with the old mirror/Worker implementation.

## Configure and start

Copy `air.env.example` to one untracked file per account and replace every
`replace-with` value. The mounted runtime root must contain:

- `alyx-runtime.runtime-config.yaml`
- `alyx-runtime.bridge.yaml`
- `snowluma.yaml`
- `plugins.yaml`

The OpenClaw compatibility mount must currently contain `openclaw.json`.
Never commit instance environment files, credentials, runtime state, media, or
provider configuration.

```bash
docker compose --env-file .env.air-alpha config
docker compose --env-file .env.air-alpha build
docker compose --env-file .env.air-alpha up -d
docker compose --env-file .env.air-alpha ps
curl "http://127.0.0.1:${ALYX_INGRESS_HOST_PORT}/health"
```

An MCP client connects to
`http://127.0.0.1:${ALYX_MCP_HOST_PORT}/mcp` with
`Authorization: Bearer ${ALYX_MCP_TOKEN}`. Missing or invalid credentials fail
closed with HTTP 401. The MCP listener does not expose the ingress health or
webhook routes, and the ingress listener does not expose MCP.

## SnowLuma attachments

When SnowLuma reports local file paths, use
`compose.snowluma-files.yaml` and an account-exclusive host directory. Configure
`snowluma.file_mount.source_root` to the absolute SnowLuma-side directory and
`local_root` to `/run/alyx/snowluma-files`. AIR rejects files outside that
mapping, missing files, and escaping symlinks.
