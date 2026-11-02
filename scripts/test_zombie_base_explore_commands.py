#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from alyx_plugin_sdk import FrameworkBridge
from alyx_plugin_sdk import PluginServices
from plugins.zombie.plugin import ZombiePlugin
from plugins.zombie import runtime as zombie_base


def _framework(*, enabled: bool) -> FrameworkBridge:
    return FrameworkBridge(
        feature_config=lambda _feature: {},
        project_root=Path.cwd(),
        service_root=Path.cwd(),
        session_key=lambda value: value,
        audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value,
        safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {},
        send_group_text=lambda *_args, **_kwargs: {},
        mark_group_essence=lambda _message_id: {},
        feature_enabled_lookup=lambda _group_id, _feature: enabled,
    )

def main() -> None:
    old_state = zombie_base.STATE_PATH
    old_lock = zombie_base.LOCK_PATH
    old_conflict = zombie_base._recent_conflict
    try:
        with tempfile.TemporaryDirectory() as tmp:
            zombie_base.STATE_PATH = Path(tmp) / 'zombie_base.json'
            zombie_base.LOCK_PATH = Path(tmp) / 'zombie_base.lock'
            zombie_base._recent_conflict = lambda *a, **k: ''
            context = {'scene': 'group', 'group_id': '894271601', 'user_id': 'u0', 'sender_card': 'Tester'}

            zombie_base.configure(framework=None)
            try:
                zombie_base.try_handle('基地', context)
                raise AssertionError('missing framework bridge must fail closed')
            except RuntimeError as exc:
                assert str(exc) == 'zombie framework bridge is not configured'
            assert not zombie_base.STATE_PATH.exists()

            plugin = ZombiePlugin(services=PluginServices(framework=_framework(enabled=False)))
            disabled = zombie_base.try_handle('基地', context)
            assert disabled == {'handled': True, 'reply': '最后据点暂未在本群开启喵。', 'action': 'zombie_base_disabled'}
            assert not zombie_base.STATE_PATH.exists()

            plugin.setup(PluginServices(framework=_framework(enabled=True)))
            for idx, (cmd, area) in enumerate([
                ('探索 居民区', '居民区'),
                ('探索 警局', '警局'),
                ('探索 超市', '超市'),
                ('探索：超市', '超市'),
                ('搜刮 地铁', '地铁站'),
            ]):
                ctx = {'scene': 'group', 'group_id': '894271601', 'user_id': f'u{idx}', 'sender_card': 'Tester'}
                ret = zombie_base.try_handle(cmd, ctx)
                assert isinstance(ret, dict) and ret.get('handled'), cmd
                reply = str(ret.get('reply') or '')
                assert f'【最后据点｜探索{area}】' in reply, (cmd, reply)
                assert '未知区域' not in reply, (cmd, reply)
            assert zombie_base.STATE_PATH.exists()
    finally:
        zombie_base.configure(framework=None)
        zombie_base.STATE_PATH = old_state
        zombie_base.LOCK_PATH = old_lock
        zombie_base._recent_conflict = old_conflict
    print('OK: zombie base exploration commands verified')


if __name__ == '__main__':
    main()
