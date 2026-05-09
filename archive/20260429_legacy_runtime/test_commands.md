# Test Commands

## 1. 启动服务
### mock NapCat
```bash
cd /home/leon/OpenClawWorkspaces/message_bridge
source .venv/bin/activate
./start_mock_napcat.sh
```

### bridge
```bash
cd /home/leon/OpenClawWorkspaces/message_bridge
source .venv/bin/activate
./start_bridge.sh
```

### mock OpenClaw inbound（可选，用于 ping→pong 闭环）
```bash
cd /home/leon/OpenClawWorkspaces/message_bridge
source .venv/bin/activate
python -m uvicorn mock_openclaw:app --host 127.0.0.1 --port 18912 --reload
```

## 2. 生成 outbound HMAC（仅标准签名测试时需要）
```bash
python3 - <<'PY'
import json, hmac, hashlib, time
secret = 'CHANGE_ME_BRIDGE_SHARED_SECRET'
timestamp = str(int(time.time()))
body = {
  "message_id": "bridge-out-001",
  "direction": "outbound",
  "source": {"system": "openclaw", "adapter": "openclaw_local"},
  "target": {"system": "napcat", "route_key": "qq_group_default"},
  "channel": {"platform": "qq_gateway", "scene": "group"},
  "user_ref": {"id": "u_12345", "display_name": "Alice"},
  "conversation_ref": {"id": "g_98765"},
  "content_type": "text",
  "content": {"text": "hello from openclaw"},
  "timestamp": "2026-04-28T00:00:00Z",
  "signature": {"algo": "hmac-sha256", "value": "placeholder"},
  "metadata": {"reply_to": None}
}
raw = json.dumps(body, ensure_ascii=False, separators=(",",":"), sort_keys=True).encode()
sig = hmac.new(secret.encode(), timestamp.encode() + b'.' + raw, hashlib.sha256).hexdigest()
print('TIMESTAMP=' + timestamp)
print('SIGNATURE=' + sig)
PY
```

## 3. outbound 最简本地测试
```bash
curl -X POST http://127.0.0.1:18910/api/v1/messages/send \
  -H "Content-Type: application/json" \
  -d '{
    "message_id": "real-test-001",
    "direction": "outbound",
    "channel": "qq",
    "target": "1072756612",
    "content_type": "text",
    "content": "hello from OpenClaw 🚀",
    "timestamp": 1714300000
  }'
```

## 4. inbound 群聊不触发测试（应被忽略）
```bash
curl -X POST http://127.0.0.1:18910/api/v1/webhooks/napcat \
  -H 'Content-Type: application/json' \
  -H 'X-NapCat-Token: CHANGE_ME_NAPCAT_SHARED_TOKEN' \
  -d '{
    "post_type": "message",
    "message_type": "group",
    "group_id": "98765",
    "user_id": "12345",
    "nickname": "Alice",
    "message": "大家好",
    "time": 1777305600
  }'
```

## 5. inbound 群聊触发测试（应匹配 @Alyx）
```bash
curl -X POST http://127.0.0.1:18910/api/v1/webhooks/napcat \
  -H 'Content-Type: application/json' \
  -H 'X-NapCat-Token: CHANGE_ME_NAPCAT_SHARED_TOKEN' \
  -d '{
    "post_type": "message",
    "message_type": "group",
    "group_id": "98765",
    "user_id": "12345",
    "nickname": "Alice",
    "message": "@Alyx ping",
    "time": 1777305600
  }'
```

## 6. inbound 私聊默认触发测试
```bash
curl -X POST http://127.0.0.1:18910/api/v1/webhooks/napcat \
  -H 'Content-Type: application/json' \
  -H 'X-NapCat-Token: CHANGE_ME_NAPCAT_SHARED_TOKEN' \
  -d '{
    "post_type": "message",
    "message_type": "private",
    "user_id": "12345",
    "nickname": "Alice",
    "message": "hello",
    "time": 1777305600
  }'
```

## 7. health
```bash
curl http://127.0.0.1:18910/health
curl http://127.0.0.1:18911/health
curl http://127.0.0.1:18912/health
```

## 8. ping -> pong 闭环验证
1. 在 `config/bridge.yaml` 中把：
```yaml
openclaw:
  inbound_url: "http://127.0.0.1:18912/plugins/webhooks/bridge-inbound"
  enabled: true
```
2. 启动 `mock_openclaw.py`
3. 执行“inbound 群聊触发测试（@Alyx ping）”
4. 检查：
   - `logs/audit.jsonl` 中有
     - `inbound_trigger_matched`
     - `inbound_forward_to_openclaw`
     - `inbound_openclaw_response`
   - `logs/mock_openclaw.jsonl` 中收到 `content: ping`
   - HTTP 返回体里有 `reply: pong`
