from __future__ import annotations

import os
import tempfile
from pathlib import Path

_RUNTIME = tempfile.TemporaryDirectory()
_RUNTIME_ROOT = Path(_RUNTIME.name) / 'runtime'
_RUNTIME_ROOT.mkdir()
(_RUNTIME_ROOT / 'alyx-runtime.runtime-config.yaml').write_text(
    'safe_root: .\nacl: {allowed_groups: []}\ngroups: {}\nroles: {}\nsecurity: {}\nmanager: {enabled: false}\nagent_runtime: {active_agent_id: qqmanageragent}\nmodel_backend: {mode: persistent}\npersistent_backend: {enabled: false}\nasync_reply: {enabled: false}\nexternal_dependencies: {}\n',
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'snowluma.yaml').write_text('snowluma: {auth: {enabled: false}, accounts: {default: {self_id: test-bot}}}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
_OPENCLAW_CONFIG = Path(_RUNTIME.name) / 'openclaw.json'
_OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN = Path(_RUNTIME.name) / 'openclaw'
_OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW_CONFIG),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
})

from plugins.arsenal.plugin import (
    PRIVATE_MAIN_MENU_PROACTIVE_QQMA_CONTENT_MAX_CHARS,
    _private_main_menu_proactive_qqma_content,
)
from alyx_interaction_runtime.app import router


ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    content = _private_main_menu_proactive_qqma_content('军火库')
    assert '用户私聊原文：军火库' in content
    assert '泛代充意图' in content
    assert 0 < len(content) <= PRIVATE_MAIN_MENU_PROACTIVE_QQMA_CONTENT_MAX_CHARS
    assert router._validated_private_menu_proactive_content(content) == content
    assert router._validated_private_menu_proactive_content('') is None
    assert router._validated_private_menu_proactive_content(['not', 'text']) is None
    assert router._validated_private_menu_proactive_content('x' * (router.PRIVATE_MENU_PROACTIVE_QQMA_CONTENT_MAX_CHARS + 1)) is None
    source = (ROOT / 'alyx_interaction_runtime' / 'app' / 'router.py').read_text(encoding='utf-8')
    assert 'PRIVATE_MENU_PROACTIVE_QQMA_PROMPT_PREFIX' not in source
    assert 'PRIVATE_MENU_PROACTIVE_QQMA_PROMPT_SUFFIX' not in source
    assert '泛代充意图只提示用户发送' not in source
    print('OK: Arsenal owns private-menu QQMA content; Router only validates and schedules it')


if __name__ == '__main__':
    main()
