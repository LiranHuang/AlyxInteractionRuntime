from __future__ import annotations

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
_TEST_RUNTIME = tempfile.TemporaryDirectory(prefix='alyx-help-plugin-test-')
_RUNTIME_ROOT = Path(_TEST_RUNTIME.name) / 'runtime'
_RUNTIME_ROOT.mkdir()
for _name, _content in {
    'alyx-runtime.runtime-config.yaml': 'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    'alyx-runtime.bridge.yaml': 'trigger: {self_id: ""}\n',
    'snowluma.yaml': 'snowluma: {}\n',
    'plugins.yaml': 'plugins: []\n',
}.items():
    (_RUNTIME_ROOT / _name).write_text(_content, encoding='utf-8')
_OPENCLAW_CONFIG = Path(_TEST_RUNTIME.name) / 'openclaw.json'
_OPENCLAW_BIN = Path(_TEST_RUNTIME.name) / 'openclaw'
_OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_OPENCLAW_CONFIG),
    'OPENCLAW_BIN': str(_OPENCLAW_BIN),
})

from alyx_plugin_sdk import FrameworkBridge, PluginServices
from plugins.pocket_palou import runtime as pocket_palou


def help_services(*, system_masters: set[str] | None = None) -> PluginServices:
    masters = set(system_masters or {'534612161'})
    bridge = FrameworkBridge(
        feature_config=lambda _feature: {},
        project_root=ROOT,
        service_root=ROOT / 'alyx_interaction_runtime',
        session_key=lambda value: str(value),
        audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: str(value),
        safe_group_id=lambda value: str(value),
        worker_post_json=lambda _path, _body, _timeout, _operation: {},
        send_group_text=lambda *_args, **_kwargs: {},
        mark_group_essence=lambda _message_id: {},
        runtime_config_loader=lambda: {},
        system_master_lookup=lambda user_id: str(user_id) in masters,
    )
    return PluginServices(
        framework=bridge,
        service_lookup=lambda name: (
            SimpleNamespace(help_text=pocket_palou.help_text)
            if str(name) == 'pocket_palou'
            else None
        ),
    )
