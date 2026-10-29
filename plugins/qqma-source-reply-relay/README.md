# QQMA Source Reply Relay

Observes successful completed agent runs and relays their final replies to the
configured AIR source-reply endpoint for that agent.
The plugin never sends QQ messages itself; `qqma_session_mirror.py` remains the
single QQ outbound owner.

Set `agentRoutes` to an object mapping each agent ID to its own AIR endpoint.
When present, only listed agents are relayed; an empty object disables relaying.
For existing single-agent deployments without `agentRoutes`, the `agentId` and
`workerUrl` settings remain supported and default to the existing local route.
