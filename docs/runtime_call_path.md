# AIR normalized-turn call path

See the [architecture](architecture.md) for ownership and the
[Docker guide](../deploy/docker/README.md) for listener topology.

1. The selected adapter authenticates the event and normalizes its account,
   conversation, message, media, and explicit reply metadata.
2. AIR applies admission and session decisions and runs manifest-declared plugin
   operations and context contributions.
3. AIR persists model work. An authenticated external model platform claims the
   task, binds its model session, and submits its result through AIR MCP.
4. AIR runs the plugin output chain and projects the result through the selected
   adapter. SnowLuma is the supported production transport.
5. AIR's durable outbound pump records delivery only after the transport returns
   a successful send receipt. A submitted model result alone is not delivery.

Composition starts at `app/main.py`; normalized turn execution is owned by
`app/air_turn_runtime.py`. There is no parallel standalone Worker service.
The [release capability matrix](../release/alyx-runtime/capabilities.yaml) owns
adapter deployment eligibility; a template or abstraction does not grant it.
