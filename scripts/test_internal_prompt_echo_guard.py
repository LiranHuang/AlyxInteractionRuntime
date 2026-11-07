"""Internal prompt text must never be forwarded to a chat."""
from __future__ import annotations

from alyx_interaction_runtime.app.reply_normalizer import (
    final_outbound_text_guard,
    normalize_outbound_reply,
)

RUNTIME_BANNER = (
    'Current runtime context. This snapshot supersedes earlier runtime-context snapshots.\n'
    'Current working directory: "D:\\AlyxWorkspaces".'
)
CONTRACT_ECHO = '【AIR 模型回复契约】\n用户可见正文直接输出为纯文本，不得放进 JSON。'
REPAIR_ECHO = (
    'Your previous final response did not satisfy the AIR output contract.\n'
    'Preserve the same user-visible answer as plain text.'
)
MODERATION_ECHO = '【QQMA群管上下文】\nAGENTS「QQMA Group Moderation Policy」'
BATCH_ECHO = '【近期未读上下文】\nbatch_id=qqma-g10-111840729-c23aa498 | group_id=111840729'
TASK_ECHO = '【AIR 任务元数据】\n{"task_type":"chat","session_ref":"group:111840729"}'


def test_prompt_echo_is_delivered_as_silence() -> None:
    for echo in (RUNTIME_BANNER, CONTRACT_ECHO, REPAIR_ECHO, MODERATION_ECHO, BATCH_ECHO, TASK_ECHO):
        assert final_outbound_text_guard(echo) == 'NO_REPLY'
        assert normalize_outbound_reply(echo)['no_reply'] is True


def test_ordinary_reply_still_passes_the_guard() -> None:
    for reply in ('哼 自己菜还怪别人喵。', '【群管】这事我记下了喵', '群管上下文我看过了'):
        assert final_outbound_text_guard(reply) == reply
