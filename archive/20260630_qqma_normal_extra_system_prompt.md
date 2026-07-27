# 2026-06-30 QQMA Normal Extra System Prompt Archive

Leon requested moving normal QQMA chat instruction text out of per-turn backend
`extra_system_prompt` and into the persistent QQManagerAgent `AGENTS.md` /
foreground message prompt path.

Archived behavior:

- normal chat `extra_system_prompt` used to join three long prompt constants:
  `QQMA_JSON_REPLY_SYSTEM_PROMPT`, `QQMA_QQA_TOOL_ACCESS_SYSTEM_PROMPT`, and
  `QQMA_MEDIA_REPLY_SYSTEM_PROMPT`;
- those normal-chat rules are now owned by
  `/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENTS.md`;
- normal chat `_extra_system_prompt_for_payload(...)` now returns only the
  narrow dual-output `message(action="send")` interim-reply contract;
- task-specific machine prompts remain active for `join_request_review` and
  `qqma_recharge_dispatch`.

Reason:

- avoid duplicating stable QQMA policy in both workspace instructions and
  backend per-turn injection;
- keep normal user-visible conversation context in the worker `message`,
  including the final `【猫娘发言提醒】` block;
- preserve narrow machine-task prompts only where a special non-chat output
  contract is required.
