# QQ Tools Design Draft

This document borrows low-risk QQ capability design ideas from openclaw-napcat without replacing the current Message Bridge + QQAgent architecture.

## Scope

These tools are design candidates only. They are not exposed to LLMs by default and are not implemented in production in this draft.

## Low-risk candidate tools

### qq_send_message
- Purpose: unified QQ send capability for text, image, voice, and file payloads
- Typical inputs:
  - scene: group | private
  - target_id
  - content
  - media_type (optional)
  - account_id (optional)
- Governance:
  - allowed through QQAgent only
  - still subject to ACL, rate limit, and outbound filtering

### qq_get_group_info
- Purpose: fetch group metadata for context or admin workflows
- Typical inputs:
  - group_id
  - account_id (optional)
- Governance:
  - read-only
  - should remain behind QQAgent policy checks

### qq_get_group_member_info
- Purpose: fetch a single member profile or role in a group
- Typical inputs:
  - group_id
  - user_id
  - account_id (optional)
- Governance:
  - read-only
  - useful for future mention resolution and permission reasoning

### qq_ocr_image
- Purpose: perform OCR on an incoming QQ image when explicitly allowed by future policy
- Typical inputs:
  - image_url | file_id
  - account_id (optional)
- Governance:
  - opt-in only
  - should not run automatically on all images

## High-risk tools, Master only

### qq_recall_message
- Risk: destructive / moderation action
- Policy: Master only

### qq_mute_group_member
- Risk: moderation action affecting users
- Policy: Master only

### qq_kick_group_member
- Risk: removes users from group
- Policy: Master only

### qq_send_group_notice
- Risk: broadcasts authoritative content in group
- Policy: Master only

## Implementation guardrails

- Do not bypass Message Bridge
- Do not bypass QQAgent
- Do not expose QQ management tools directly to LLMs
- Keep approval and policy checks in QQAgent governance layer
- Keep audit logging for every future qq_* call
