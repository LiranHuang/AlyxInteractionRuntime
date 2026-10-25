# QQA Group Send Action

`qqa_group_send` is the controlled OpenClaw-to-QQA group-message action for QQManagerAgent.

The plugin cannot select an endpoint or transport. It makes one authenticated request to the fixed loopback QQA `/api/v1/messages/send` controlled lane. QQA remains the sole owner of group ACL enforcement, exact-text handling, textual `@QQ` conversion, transport selection, durable non-expiring idempotency, audit records, outbound memory, and delivery-result normalization.

## Configuration

Configure an explicit group allowlist and expose the optional tool only to the authorized QQManagerAgent:

```json5
{
  plugins: {
    entries: {
      "qqma-group-send-action": {
        enabled: true,
        config: {
          allowedGroupIds: ["111840729"],
          timeoutMs: 10000
        }
      }
    }
  }
}
```

The agent tool allowlist must separately include `qqa_group_send`. Keep both allowlists narrow. Both the OpenClaw gateway and `qqagent.service` must receive the same `QQMA_GROUP_SEND_TOKEN` from the protected runtime environment; it is never a tool argument or source value.

## Result semantics

- `outcome: "sent"` with `delivery_status: "success"` is a confirmed QQA transport result.
- `outcome: "deduplicated"` is accepted only when the same key/group/text previously reached confirmed success; QQA returns the original message ID when available.
- `delivery_unknown`, `failed`, `blocked`, malformed responses, and request timeouts fail the tool call and are never automatically replayed.
- Idempotency keys are retained without expiry; reusing a key with different text or a different group fails closed as `idempotency_conflict`.
- The plugin binds the confirmed response to the exact requested group, key, and SHA-256 of the supplied text.
- Media directives, private targets, caller-selected transports/endpoints, and arbitrary request fields are unavailable.
