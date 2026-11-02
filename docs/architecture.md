# AIR architecture

The public entrypoint is the [AIR README](../README.md). Deployment topology
belongs to the [Docker guide](../deploy/docker/README.md); supported capabilities
belong to the [release matrix](../release/alyx-runtime/capabilities.yaml).

```text
SnowLuma event -> admission and normalization -> AIR turn and plugin chain
    -> durable model task -> authenticated AIR MCP -> external model platform
    -> MCP result -> plugin output chain -> SnowLuma send -> delivery receipt
```

AIR owns the task store, session binding, plugin lifecycle, and outbound delivery.
The transport adapter owns account identity, event normalization, reply targeting,
media projection, and send receipts. Plugins own their domain operations and
manifest-declared context contributions. External model platforms own model
execution and their own persona lifecycle where the capability matrix specifies
native persona. They use MCP rather than a runtime-owned persistent model worker.

One instance has one AIR container and exactly two listeners: ingress/health
on 18910 and authenticated MCP on 18911. There is no Worker or reconciler sidecar.
Instances have independent account, configuration, secret, state, log, and media
domains. An external platform binding must name the intended AIR instance.

See [configuration ownership](config_sources.md) and the
[normalized-turn call path](runtime_call_path.md) for adjacent boundaries.
