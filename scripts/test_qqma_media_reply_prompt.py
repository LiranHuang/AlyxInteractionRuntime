#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from alyx_interaction_runtime.app.openclaw_persistent_backend import _extra_system_prompt_for_payload


def test_media_contract_lives_in_agents_not_backend_extra() -> None:
    prompt = _extra_system_prompt_for_payload({'task_type': 'chat', 'current_user_message': '生成一张图'})
    assert prompt == ''
    agent_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENTS.md').read_text(encoding='utf-8')
    assert 'Media for QQ must be standalone `MEDIA:/path/or/url` lines inside `reply`' in agent_prompt
    assert 'no Markdown image syntax and no media left only as tool output' in agent_prompt
    assert 'Galgame chapter boundary' in agent_prompt


if __name__ == '__main__':
    test_media_contract_lives_in_agents_not_backend_extra()
    print('ok')
