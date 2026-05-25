#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app.openclaw_persistent_backend import _extra_system_prompt_for_payload


def test_media_contract_in_prompt() -> None:
    prompt = _extra_system_prompt_for_payload({'task_type': 'chat', 'current_user_message': '生成一张图'})
    assert 'Image/file reply contract for QQMA' in prompt
    assert 'MEDIA:/absolute/or/allowed/path/cutscene.png' in prompt or 'MEDIA:/absolute/or/allowed/path/image.png' in prompt
    assert 'Do not use Markdown image syntax' in prompt


if __name__ == '__main__':
    test_media_contract_in_prompt()
    print('ok')
