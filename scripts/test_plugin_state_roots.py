from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_configured_test_root = str(os.environ.get('AIR_PLUGIN_STATE_TEST_ROOT') or '').strip()
_owns_test_root = not _configured_test_root
TEST_ROOT = Path(_configured_test_root or tempfile.mkdtemp(prefix='air-plugin-state-roots-')).resolve()
RUNTIME_ROOT = TEST_ROOT / 'runtime'
RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
for _name, _content in {
    'alyx-runtime.runtime-config.yaml': 'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    'alyx-runtime.bridge.yaml': 'trigger: {self_id: ""}\n',
    'snowluma.yaml': 'snowluma: {}\n',
    'plugins.yaml': 'plugins: []\n',
}.items():
    (RUNTIME_ROOT / _name).write_text(_content, encoding='utf-8')
OPENCLAW_CONFIG = TEST_ROOT / 'openclaw.json'
OPENCLAW_BIN = TEST_ROOT / 'openclaw'
OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(RUNTIME_ROOT),
    'ALYX_STATE_ROOT': str(TEST_ROOT / 'state-root'),
    'OPENCLAW_CONFIG_PATH': str(OPENCLAW_CONFIG),
    'OPENCLAW_BIN': str(OPENCLAW_BIN),
})
if _owns_test_root:
    atexit.register(shutil.rmtree, TEST_ROOT, True)

from alyx_plugin_sdk import PluginServices
from alyx_plugin_runtime.plugin_host import _resolve_plugin_state_dir
from plugins.deer.plugin import DeerPlugin
from plugins.deer import runtime as deer
from plugins.farm.plugin import FarmPlugin
from plugins.farm import runtime as farm
from plugins.niuniu.plugin import NiuniuPlugin
from plugins.niuniu import runtime as niuniu
from plugins.pocket_palou.plugin import PocketPalouPlugin
from plugins.pocket_palou import runtime as pocket_palou
from plugins.zombie.plugin import ZombiePlugin
from plugins.zombie import runtime as zombie


def _services(root: Path) -> PluginServices:
    return PluginServices(
        state_dir=root,
        framework=object(),  # type: ignore[arg-type]
        service_lookup=lambda _name: None,
    )


def test_stateful_plugins_consume_the_manifest_owned_state_root() -> None:
    originals = {
        deer: deer.STATE_DIR,
        farm: farm.STATE_DIR,
        niuniu: niuniu.STATE_DIR,
        pocket_palou: pocket_palou.STATE_DIR,
        zombie: zombie.STATE_DIR,
    }
    try:
        root = TEST_ROOT / 'state'
        cases = (
            (DeerPlugin, deer, 'deer_checkin.json'),
            (FarmPlugin, farm, 'ironblood_farm.json'),
            (NiuniuPlugin, niuniu, 'niuniu_duel.json'),
            (PocketPalouPlugin, pocket_palou, 'pocket_palou.json'),
            (ZombiePlugin, zombie, 'zombie_base.json'),
        )
        for plugin_type, runtime, state_name in cases:
            plugin_root = root / plugin_type.name
            plugin = plugin_type()
            plugin.setup(_services(plugin_root))
            assert runtime.STATE_DIR == plugin_root.resolve()
            assert runtime.STATE_PATH == plugin_root.resolve() / state_name
            assert runtime.LOCK_PATH.parent == plugin_root.resolve()
    finally:
        deer.configure_state_dir(originals[deer])
        farm.configure_state_dir(originals[farm])
        niuniu.configure_state_dir(originals[niuniu])
        pocket_palou.configure_state_dir(originals[pocket_palou])
        zombie.configure_state_dir(originals[zombie])


def test_manifest_state_directories_are_relative_to_the_instance_state_root() -> None:
    state_root = (TEST_ROOT / 'state-root').resolve()
    assert _resolve_plugin_state_dir('plugins/deer', None) == state_root / 'plugins' / 'deer'
    assert _resolve_plugin_state_dir('', None) == state_root
    try:
        _resolve_plugin_state_dir(str(TEST_ROOT / 'outside'), None)
    except ValueError as exc:
        assert str(exc).startswith('plugin_state_dir_must_be_relative:')
    else:
        raise AssertionError('absolute manifest state directory was accepted')


if __name__ == '__main__':
    test_stateful_plugins_consume_the_manifest_owned_state_root()
    test_manifest_state_directories_are_relative_to_the_instance_state_root()
    print('OK: stateful plugins use manifest-owned state roots')
