#!/usr/bin/env python3
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        runtime_root = root / 'runtime'
        runtime_root.mkdir()
        for name, text in {
            'alyx-runtime.runtime-config.yaml': 'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
            'alyx-runtime.bridge.yaml': 'trigger: {self_id: ""}\n',
            'snowluma.yaml': 'snowluma: {}\n',
            'plugins.yaml': (
                'plugins:\n'
                '- name: help\n'
                '  module: plugins.help.plugin\n'
                '  factory: create_plugin\n'
                '  priority: 56\n'
                '  enabled: true\n'
                '  pre_qqma_terminal_command:\n'
                '    name: help-terminal\n'
                '    operation: help.pre_qqma_terminal_command.v1\n'
                '    order: 56\n'
                '    phase: late\n'
            ),
        }.items():
            (runtime_root / name).write_text(text, encoding='utf-8')
        openclaw = root / 'openclaw.json'
        binary = root / 'openclaw'
        openclaw.write_text('{}\n', encoding='utf-8')
        binary.write_text('', encoding='utf-8')
        previous = {key: os.environ.get(key) for key in ('ALYX_RUNTIME_ROOT', 'OPENCLAW_CONFIG_PATH', 'OPENCLAW_BIN')}
        try:
            os.environ.update({
                'ALYX_RUNTIME_ROOT': str(runtime_root),
                'OPENCLAW_CONFIG_PATH': str(openclaw),
                'OPENCLAW_BIN': str(binary),
            })
            from alyx_interaction_runtime.app.plugin_dispatch import resolve_configured_pre_qqma_terminal_command

            payload = {'content': 'help', 'scene': 'group', 'user_id': 'u1', 'group_id': 'g1', 'message_id': 'm1'}
            reply = resolve_configured_pre_qqma_terminal_command(payload, phase='late')
            assert isinstance(reply, str) and reply.strip()
            assert resolve_configured_pre_qqma_terminal_command({**payload, 'content': 'ordinary chat'}, phase='late') is None
            assert resolve_configured_pre_qqma_terminal_command(payload, phase='early') is None
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    source = (ROOT / 'alyx_interaction_runtime/app/router.py').read_text(encoding='utf-8')
    assert 'help_path_hit' not in source
    assert "_route_named_plugin('help', content" not in source
    assert '_route_affinity_command' not in source
    assert "phase='early'" in source and "phase='late'" in source
    print('OK: manifest-declared early and late QQMA terminal command phases verified')


if __name__ == '__main__':
    main()
