# QQMA Source Reply Relay

Observes completed `message` tool calls for the QQMA agent and relays only
successful `internal-ui` source replies to QQAgent's existing mirror queue.
The plugin never sends QQ messages itself; `qqma_session_mirror.py` remains the
single QQ outbound owner.
