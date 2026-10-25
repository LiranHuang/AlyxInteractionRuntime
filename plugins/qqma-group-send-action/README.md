# QQA Group Send Action

`qqa_group_send` is the controlled OpenClaw-to-QQA group-message action for QQManagerAgent.

The plugin does not talk to SnowLuma or QQBot directly. It posts one exact message to QQA's canonical `/api/v1/messages/send` endpoint. QQA remains the sole owner of group allowlisting, textual `@QQ` conversion, transport selection, deduplication, audit records, outbound memory, and delivery-result normalization.

## Configuration

Configure the plugin with an explicit group allowlist and expose the optional tool only to the authorized QQManagerAgent:

```json5
{
  plugins: {
    entries: {
      "qqma-group-send-action": {
        enabled: true,
        config: {
          qqaUrl: "http://127.0.0.1:18910/api/v1/messages/send",
          allowedGroupIds: ["111840729"],
          timeoutMs: 10000
        }
      }
    }
  }
}
```

The agent tool allowlist must separately include `qqa_group_send`. Keep both allowlists narrow.

## Result semantics

- `delivery_status: "success"` means QQA returned a validated successful transport result.
- `skipped: true` with `reason: "duplicate_suppressed"` means QQA's canonical dedupe owner suppressed a replay; the plugin does not resend it.
- A request timeout is reported as an unknown outcome and is never automatically replayed.
- Any non-accepted QQA response fails the tool call.
