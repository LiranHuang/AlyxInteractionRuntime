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

The OpenClaw mount contains compatibility configuration only. Model tasks and
results use AIR MCP. It is not a second task or reply interface.

## Configure and start

Use the [release workflow](../../release/alyx-runtime/README.md) to provision a
new external instance, complete its runtime files, create its instance-owned
`secrets.env`, and configure its SnowLuma and model-platform consumers.
The supported selection is SnowLuma; NapCat is planned and apply is blocked.

For an instance already started through the release apply command, pass its
`compose.env` to the canonical restart and status owners from a clean checkout:

```bash
scripts/restart.sh /absolute/path/to/instance/compose.env
scripts/status.sh /absolute/path/to/instance/compose.env
```

Both owners validate the instance's secret projections before invoking Compose.
Never commit instance configuration, credentials, state, media, or external
provider configuration.

An MCP client connects to
`http://127.0.0.1:${ALYX_MCP_HOST_PORT}/mcp` with the instance MCP bearer token.
Missing or invalid credentials fail closed with HTTP 401. The MCP listener does
not expose ingress health or webhook routes; ingress does not expose MCP.

## SnowLuma attachments

When SnowLuma reports local file paths, use
`compose.snowluma-files.yaml` and an account-exclusive host directory. Configure
`snowluma.file_mount.source_root` to the absolute SnowLuma-side directory and
`local_root` to `/run/alyx/snowluma-files`. AIR rejects files outside that
mapping, missing files, and escaping symlinks.
