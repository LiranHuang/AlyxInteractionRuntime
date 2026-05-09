# P4.7 IMAGE ATTACHMENT LANE ISOLATION REPORT 2026-05-09

## 1. 根因判断
- 图文请求在 Python 侧会把图片文件读成 base64，并以内联 `attachments[].content` 形式直接发送给 Node worker。
- 真实日志显示图文请求仍复用 group conversation lane，例如 `agent:qqmanageragent:conv:2cca4735c7c9`，同群并发图文请求会共享同一 session lane。
- 真实日志还出现 `RangeError: Maximum call stack size exceeded`，说明 worker/server 在处理图文大 payload 时至少有一次发生了栈溢出或深层对象处理异常。
- 因此最小修复方向为：图文请求使用 request-scoped lane 隔离，并增加 attachment size-only 诊断，避免日志打印完整 base64。

## 2. 修改文件
- `qq_agent_service/app/openclaw_persistent_backend.py`
- `qq_agent_service/node_helpers/openclaw_gateway_worker.js`
- `qq_agent_service/node_helpers/openclaw_gateway_worker_server.js`

## 3. 图文 lane 策略
- 无附件请求：保持原逻辑，继续使用 `agent:qqmanageragent:conv:<hash>`。
- 有附件请求：改用 `agent:qqmanageragent:req:<request_id>`。
- 新日志字段：
  - `request_id`
  - `conversation_id`
  - `session_key`
  - `session_key_type` (`conv` / `req`)
  - `has_attachments`
  - `attachment_count`

## 4. attachment size 日志字段
Python 侧新增：
- `attachment_size_summary`
  - `request_id`
  - `attachment_count`
  - `items[]`
    - `fileName`
    - `mimeType`
    - `raw_size_bytes`
    - `base64_size_chars`
- `attachment_large_warning`
  - 当 `base64_size_chars > 2_000_000`

Node 侧新增/收紧：
- `worker_attachment_shape_summary`
  - `request_id`
  - `has_attachments`
  - `attachment_count`
  - `attachment_size_chars`
- `image_attachment_passed_to_openclaw`
  - 仅记录 name/type/mime/size_chars
  - 不打印完整 base64

## 5. 普通文本是否仍走 conv lane
- 代码验证：是。
- mock 验证得到：
  - `conv_lane = agent:qqmanageragent:conv:2cca4735c7c9`

## 6. 图文是否走 req lane
- 代码验证：是。
- mock 验证得到：
  - `req_lane = agent:qqmanageragent:req:qqagent-<timestamp>`

## 7. 是否仍有 RangeError
- 历史日志中仍可见旧样本：`RangeError: Maximum call stack size exceeded`。
- 本轮未做 live 图文实测，因此不能宣称已经完全消失。
- 但本轮补丁已针对两个最高嫌疑面做最小收敛：
  1. 图文 lane 并发污染
  2. attachment/base64 诊断与日志收口

## 8. 是否做 live 图文测试
- 未做 live 图文测试。
- 进行了语法校验与 mock lane 选择验证。

## 9. 剩余风险
- 仍未确认 `RangeError` 的精确爆栈行号，因为当前先做的是最小隔离与诊断增强。
- 若后续 live 仍复现，需要继续抓：
  - worker 收到请求后的 phase 日志
  - attachment 总 size 与具体失败样本的对应关系
  - 是否某些 quoted/image 结构触发深层递归
- 当前未做图片压缩、未做 attachment 外部化传输、未做 worker body/shape 更深重构。
