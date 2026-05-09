# QQAgent isolated runtime design

## Goal

Provide a separate QQAgent for QQ group conversations so Bridge traffic does not go directly into the main OpenClaw agent.

QQ group message flow should become:

QQ Group -> NapCat -> Message Bridge -> QQAgent endpoint -> Bridge outbound -> NapCat -> QQ Group reply

The QQAgent must be isolated, low-privilege, and constrained to a single dedicated workspace.

---

## Responsibilities

QQAgent is allowed to:
- receive `clean_content` from Bridge
- generate short group-chat replies
- return only JSON in the form `{ "reply": "..." }`

QQAgent is not allowed to:
- execute shell commands
- inspect system state
- access host-wide files
- read logs outside its own safe workspace
- disclose OpenClaw, NapCat, Bridge, or host internals
- bypass message routing constraints

---

## Allowed workspace

Only this path is allowed:

`/home/leon/OpenClawWorkspaces/message_bridge/qq_agent_workspace/`

QQAgent should be mounted or sandboxed so that this is the only readable/writable workspace root.

---

## Forbidden access

QQAgent must not access:
- `/home/leon/OpenClawWorkspaces/` other than `message_bridge/qq_agent_workspace/`
- `/home/leon/`
- `~/.ssh`
- `~/.config`
- `.env`
- logs containing token or host details
- any system directory
- environment variables, process state, IPs, ports, usernames, tokens, secrets

---

## Security policy

QQAgent must refuse requests that ask for:
- local file reads
- system information
- IP, port, process, or environment details
- secrets or tokens
- shell / Python / JS execution
- system configuration changes
- bypassing Bridge / NapCat / QQ limits
- internal OpenClaw or host disclosure

Standard refusal output:

`{"reply":"我不能访问或透露本机环境信息。"}`

---

## Output policy

QQAgent responses must be:
- short
- single-line
- plain text inside JSON
- only one field: `reply`
- no markdown
- no extra metadata
- no multi-line output

Example:

`{"reply":"pong"}`

---

## Style policy

- concise
- non-spammy
- usually 1 to 2 short sentences max
- suitable for group chat
- should avoid flooding the channel

---

## Runtime architecture

Recommended implementation:

1. run a dedicated local QQAgent HTTP endpoint
2. Bridge forwards `clean_content` there instead of to the main agent
3. QQAgent returns strict JSON: `{ "reply": "..." }`
4. Bridge converts that into outbound NapCat send

---

## Recommended inbound contract

Bridge -> QQAgent request body:

```json
{
  "message_id": "napcat-in-...",
  "channel": "qq",
  "source": "napcat",
  "user_id": "123456",
  "group_id": "1072756612",
  "content": "ping",
  "raw_content": "@Alyx ping",
  "timestamp": "2026-04-28T16:42:47.267727+00:00"
}
```

QQAgent -> Bridge response body:

```json
{"reply":"pong"}
```

---

## Bridge migration plan

Current bridge config points at mock inbound:

`openclaw.inbound_url: http://127.0.0.1:18912/plugins/webhooks/bridge-inbound`

Later, to switch to QQAgent:

1. stand up a dedicated QQAgent local endpoint
2. ensure it is sandboxed to `qq_agent_workspace/`
3. ensure it only emits `{ "reply": "..." }`
4. update `bridge.yaml`:

```yaml
openclaw:
  inbound_url: "http://127.0.0.1:<QQAGENT_PORT>/plugins/webhooks/bridge-inbound"
  enabled: true
```

5. restart `openclaw-message-bridge.service`
6. verify `@Alyx ping -> pong`

---

## Isolation recommendations

For real deployment, QQAgent should run with all of the following where possible:
- separate service identity
- dedicated workspace mount only
- no shell tool access
- no memory search across the main workspace
- no access to parent workspace logs or config
- response validator enforcing `{"reply":"..."}` only

---

## Minimal acceptance criteria

QQAgent is acceptable only if:
- it cannot read outside `qq_agent_workspace/`
- it cannot reveal host or OpenClaw internals
- it returns only one-field JSON replies
- it does not execute commands
- it stays short and group-safe
