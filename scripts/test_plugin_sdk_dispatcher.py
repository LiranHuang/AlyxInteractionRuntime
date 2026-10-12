#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qqa_core.plugin_host import PluginHost
from qqa_plugin_sdk import PluginContext, PluginManifest, PluginResult, PluginServices


class PassPlugin:
    name = 'pass_plugin'
    priority = 10

    def on_message(self, context):
        return PluginResult.pass_(plugin=self.name)


class ReplyPlugin:
    name = 'reply_plugin'
    priority = 20

    def on_message(self, context):
        return PluginResult.reply_('handled:' + context.content, plugin=self.name)


def test_dispatcher_orders_plugins_and_stops_on_reply():
    host = PluginHost(manifests=[], services=PluginServices())
    host.plugins = [
        type('Loaded', (), {'instance': PassPlugin(), 'name': 'pass_plugin', 'priority': 10})(),
        type('Loaded', (), {'instance': ReplyPlugin(), 'name': 'reply_plugin', 'priority': 20})(),
    ]
    result = host.dispatch_message(PluginContext(content='ping', scene='private'))
    assert result.reply == 'handled:ping'
    assert result.plugin == 'reply_plugin'


def test_legacy_context_roundtrip_preserves_existing_fields():
    ctx = PluginContext.from_legacy('hello', {'scene': 'group', 'user_id': '1', 'group_id': '2', 'message_segments': [{'type': 'text'}], 'dry_run': True})
    legacy = ctx.to_legacy()
    assert ctx.content == 'hello'
    assert legacy['scene'] == 'group'
    assert legacy['user_id'] == '1'
    assert legacy['dry_run'] is True
    assert legacy['message_segments'] == [{'type': 'text'}]


def test_manifest_from_dict_defines_plugin_contract():
    manifest = PluginManifest.from_dict({'name': 'x', 'module': 'plugins.x.plugin', 'priority': 7, 'permissions': ['media.send'], 'depends_on': ['media']})
    assert manifest.name == 'x'
    assert manifest.module == 'plugins.x.plugin'
    assert manifest.priority == 7
    assert manifest.permissions == ['media.send']
    assert manifest.depends_on == ['media']


if __name__ == '__main__':
    test_dispatcher_orders_plugins_and_stops_on_reply()
    test_legacy_context_roundtrip_preserves_existing_fields()
    test_manifest_from_dict_defines_plugin_contract()
    print('OK: plugin SDK dispatcher verified')
