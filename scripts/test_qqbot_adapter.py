from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
import json
from pathlib import Path

import yaml

from app.adapters import qqbot_adapter
from alyx_interaction_runtime.app import snowluma_client
from alyx_interaction_runtime.app.snowluma_client import SnowlumaClientService
from alyx_interaction_runtime.app import qqbot_transport
from plugins.persona_progression import profile_state as ups
from alyx_plugin_runtime.plugin_host import PluginHost
from alyx_plugin_sdk.manifest import PluginManifest


class QQBotAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.original_runtime_root = os.environ.get('ALYX_RUNTIME_ROOT')
        self.original_state_root = os.environ.get('ALYX_STATE_ROOT')
        self.original_snowluma_cfg_path = snowluma_client.SNOWLUMA_CFG_PATH
        self.original_config_getter = qqbot_adapter.get_qqbot_adapter_config_path
        self.original_snowluma_config_getter = qqbot_adapter.get_snowluma_adapter_config_path
        self.original_registry = qqbot_adapter.REGISTRY_PATH
        self.original_profile_root = ups.PROFILE_ROOT
        self.original_profile_log = ups.LOG_PATH
        self.original_identity_profile = qqbot_adapter._identity_profile
        self.identity_manifest = PluginManifest(
            name='persona_progression', module='plugins.persona_progression.plugin',
            config={'router_capabilities': [{'name': 'identity-profile', 'operation': 'persona_progression.identity_profile.v1'}]},
        )
        self.identity_host = PluginHost([self.identity_manifest])
        qqbot_adapter._identity_profile = lambda action, **payload: self.identity_host.resolve_configured_router_capability(
            'identity-profile', {'action': action, **payload},
        )
        self.config_path = root / 'qqbot_adapter.yaml'
        self.snowluma_config_path = root / 'snowluma.yaml'
        runtime_root = root / 'runtime'
        runtime_root.mkdir(parents=True, exist_ok=True)
        (runtime_root / 'alyx-runtime.runtime-config.yaml').write_text(
            (Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime' / 'config' / 'config.yaml').read_text(encoding='utf-8'), encoding='utf-8'
        )
        (runtime_root / 'alyx-runtime.bridge.yaml').write_text(
            (Path(__file__).resolve().parents[1] / 'config' / 'bridge.yaml').read_text(encoding='utf-8'), encoding='utf-8'
        )
        (runtime_root / 'plugins.yaml').write_text(
            (Path(__file__).resolve().parents[1] / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml').read_text(encoding='utf-8'), encoding='utf-8'
        )
        (runtime_root / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
        os.environ['ALYX_RUNTIME_ROOT'] = str(runtime_root)
        os.environ['ALYX_STATE_ROOT'] = str(root / 'state')
        from alyx_interaction_runtime.app import plugin_dispatch
        plugin_dispatch._PLUGIN_RUNTIME.reset()
        plugin_dispatch._PLUGIN_RUNTIME.config_path = runtime_root / 'plugins.yaml'
        snowluma_client.SNOWLUMA_CFG_PATH = self.snowluma_config_path
        qqbot_adapter.get_qqbot_adapter_config_path = lambda: self.config_path
        qqbot_adapter.get_snowluma_adapter_config_path = lambda: self.snowluma_config_path
        qqbot_adapter.REGISTRY_PATH = root / 'registry.json'
        ups.PROFILE_ROOT = root / 'memory' / 'user_profile_v2'
        ups.LOG_PATH = root / 'alyx.log'
        self.config_path.write_text(yaml.safe_dump({
            'enabled': True,
            'account_id': 'default',
            'inbound': {'token': 'test'},
            'outbound': {'url': 'http://127.0.0.1:18789/plugins/alyx-qqbot/outbound'},
            'identity': {
                'legacy_bot_id': '2267236706',
                'self_openids': ['BOT'],
                'groups': {'GROUP': '111840729'},
                'users': {'LEON': '534612161', 'TARGET': '1558650100'},
            },
        }), encoding='utf-8')
        self.snowluma_config_path.write_text(yaml.safe_dump({
            'snowluma': {
                'runtime': 'snowluma',
                'webhook': {'enabled': True},
            },
        }), encoding='utf-8')
        (runtime_root / 'snowluma.yaml').write_text(
            self.snowluma_config_path.read_text(encoding='utf-8'), encoding='utf-8'
        )

    def tearDown(self) -> None:
        qqbot_adapter.get_qqbot_adapter_config_path = self.original_config_getter
        qqbot_adapter.get_snowluma_adapter_config_path = self.original_snowluma_config_getter
        qqbot_adapter.REGISTRY_PATH = self.original_registry
        ups.PROFILE_ROOT = self.original_profile_root
        ups.LOG_PATH = self.original_profile_log
        qqbot_adapter._identity_profile = self.original_identity_profile
        snowluma_client.SNOWLUMA_CFG_PATH = self.original_snowluma_cfg_path
        if self.original_runtime_root is None:
            os.environ.pop('ALYX_RUNTIME_ROOT', None)
        else:
            os.environ['ALYX_RUNTIME_ROOT'] = self.original_runtime_root
        if self.original_state_root is None:
            os.environ.pop('ALYX_STATE_ROOT', None)
        else:
            os.environ['ALYX_STATE_ROOT'] = self.original_state_root
        from alyx_interaction_runtime.app import plugin_dispatch
        plugin_dispatch._PLUGIN_RUNTIME.reset()
        self.temp.cleanup()

    def test_disabled_identity_plugin_preserves_basic_ingress(self) -> None:
        self.identity_manifest.enabled = False
        body = qqbot_adapter.qqbot_payload_to_snowluma({
            'scene': 'private', 'sender_openid': 'NEW', 'sender_name': 'Example',
            'message_id': 'test', 'text': 'hello',
        })
        self.assertTrue(body['user_id'])
        self.assertEqual(body['raw_message'], 'hello')
        self.assertEqual(body['user_id'], qqbot_adapter.canonical_identity('user', 'NEW', sender_name='Example'))
        self.assertFalse(ups.PROFILE_ROOT.exists())

    def test_unavailable_identity_plugin_preserves_basic_ingress(self) -> None:
        self.identity_manifest.module = 'missing_identity_plugin_for_test'
        body = qqbot_adapter.qqbot_payload_to_snowluma({
            'scene': 'private', 'sender_openid': 'FAIL', 'sender_name': 'Example',
            'message_id': 'test', 'text': 'hello',
        })
        self.assertTrue(body['user_id'])
        self.assertEqual(body['raw_message'], 'hello')
        self.assertFalse(ups.PROFILE_ROOT.exists())

    def _write_historical_name(self, user_id: str, name: str, group_id: str = '111840729') -> None:
        recent_root = ups.PROFILE_ROOT.parent / 'user_recent_context'
        recent_root.mkdir(parents=True, exist_ok=True)
        row = {'user_id': user_id, 'group_id': group_id, 'display_name': name, 'nickname': name}
        (recent_root / f'{user_id}.md').write_text(f'# user_recent_context {user_id}\n\n- {json.dumps(row, ensure_ascii=False)}\n', encoding='utf-8')
        ups.rebuild_user_alias_index()

    def test_private_history_name_resolves_in_group_before_provisional_profile(self) -> None:
        self._write_historical_name('3300931644', '阳炎⑧号舰', group_id='')
        self.assertEqual(
            qqbot_adapter.canonical_identity(
                'user',
                'AC9FC5EE507EC5A38AB5100D41962DCD',
                sender_name='阳炎⑧号舰',
                group_id='111840729',
            ),
            '3300931644',
        )

    def test_wotb_binding_name_resolves_without_existing_v2_profile(self) -> None:
        binding_path = ups.PROFILE_ROOT.parent / 'wotb' / 'bindings.json'
        binding_path.parent.mkdir(parents=True, exist_ok=True)
        binding_path.write_text(
            json.dumps(
                {
                    'global': {
                        '2782136328': {
                            'user_id': '2782136328',
                            'qq_display_name': 'V团 SteveN_SHIJ',
                            'nickname': 'SteveN_SHIJ',
                        }
                    }
                },
                ensure_ascii=False,
            ),
            encoding='utf-8',
        )
        ups.rebuild_user_alias_index()
        self.assertEqual(
            qqbot_adapter.canonical_identity(
                'user',
                '56FA8927F0589C63F9FC9E0C2FCE04A0',
                sender_name='SteveN_SHIJ',
                group_id='111840729',
            ),
            '2782136328',
        )

    def test_historical_group_memory_nickname_resolves_existing_numeric_profile(self) -> None:
        group_memory_root = ups.PROFILE_ROOT.parent / 'group_memory'
        group_memory_root.mkdir(parents=True, exist_ok=True)
        (group_memory_root / 'group_memory_111840729_2026-05-27.md').write_text(
            '\n'.join([
                '### 2026-05-27 11:36',
                '[user_id: 982999787]',
                '[sender_card: A团 finalending]',
                '[nickname: 沙威玛哦沙威玛哦沙威玛]',
                '[source: group_observed_chat]',
                '[confidence: 0.60]',
                '',
                '普通群消息',
                '',
                '---',
            ]),
            encoding='utf-8',
        )
        profile = ups.load_user_profile('982999787')
        profile['display_name'] = 'finalending'
        profile['wotb']['bound_nickname'] = 'finalending'
        ups.save_user_profile(profile)
        provisional = ups.load_user_profile('qqname_existing')
        provisional['display_name'] = '沙威玛哦沙威玛哦沙威玛'
        ups.save_user_profile(provisional)
        ups.rebuild_user_alias_index()

        self.assertEqual(
            qqbot_adapter.canonical_identity(
                'user',
                'FFFC1637D6543E32897D548401D322F5',
                sender_name='沙威玛哦沙威玛哦沙威玛',
                group_id='111840729',
            ),
            '982999787',
        )

    def test_provisional_group_alias_does_not_shadow_historical_numeric_uid(self) -> None:
        native_id = 'AC9FC5EE507EC5A38AB5100D41962DCD'
        provisional = qqbot_adapter.canonical_identity(
            'user', native_id, sender_name='阳炎⑧号舰', group_id='111840729'
        )
        self.assertTrue(provisional.startswith('qqname_'))
        qqbot_adapter.qqbot_payload_to_snowluma({
            'scene': 'group',
            'group_openid': 'GROUP',
            'sender_openid': native_id,
            'sender_name': '阳炎⑧号舰',
            'text': '鹿',
        })
        binding_path = ups.PROFILE_ROOT.parent / 'wotb' / 'bindings.json'
        binding_path.parent.mkdir(parents=True, exist_ok=True)
        binding_path.write_text(
            json.dumps({'global': {'3300931644': {'nickname': 'Snow0wind0protects0you', 'qq_display_name': '阳炎⑧号舰'}}}, ensure_ascii=False),
            encoding='utf-8',
        )
        ups.rebuild_user_alias_index()
        self.assertEqual(
            qqbot_adapter.canonical_identity(
                'user', native_id, sender_name='阳炎⑧号舰', group_id='111840729'
            ),
            '3300931644',
        )

    def test_explicit_and_sender_name_identity_are_stable_and_reversible(self) -> None:
        self.assertEqual(qqbot_adapter.canonical_identity('group', 'GROUP'), '111840729')
        self.assertEqual(qqbot_adapter.canonical_identity('user', 'LEON'), '534612161')
        self._write_historical_name('1975618493', 'YK')
        self.assertEqual(
            qqbot_adapter.canonical_identity('user', 'UNKNOWN', sender_name='YK', group_id='111840729'),
            '1975618493',
        )
        self.assertEqual(qqbot_adapter.canonical_identity('user', 'UNKNOWN'), '1975618493')
        self.assertEqual(qqbot_adapter.native_identity('user', '1975618493'), 'UNKNOWN')
        provisional = qqbot_adapter.canonical_identity('user', 'NO_HISTORY', sender_name='Nobody', group_id='111840729')
        self.assertTrue(provisional.startswith('qqname_'))
        self.assertFalse(provisional.isdecimal())
        self.assertEqual(qqbot_adapter.canonical_identity('user', 'NO_HISTORY'), provisional)

    def test_profile_external_id_index_resolves_target_without_registry_or_name(self) -> None:
        profile = ups.load_user_profile('1975618493')
        profile['display_name'] = 'YK'
        ups.save_user_profile(profile)
        ups.link_user_external_identity(
            '1975618493', provider='qqbot', external_id='EXTERNAL_TARGET', display_name='YK', group_id='111840729'
        )
        self.assertEqual(
            ups.resolve_user_id_by_external_identity(provider='qqbot', external_id='EXTERNAL_TARGET')['user_id'],
            '1975618493',
        )
        self.assertEqual(qqbot_adapter.canonical_identity('user', 'EXTERNAL_TARGET'), '1975618493')

    def test_every_target_user_command_uses_the_same_canonical_at_segment(self) -> None:
        self._write_historical_name('1975618493', 'YK')
        commands = (
            '捕捉', '收服', '查战绩', '查询战绩', '对比我和', '决斗', '对决', '鹿', '看鹿',
            '出战', '偷菜', '他的农场', '结盟', '解除结盟', '牛牛通缉', '牛牛贴贴',
            '悬赏', '撤回悬赏', '查群等级', '查看画像', '查看好感度', '扣除功勋',
        )
        for index, command in enumerate(commands):
            native_target = f'UNIFIED_TARGET_{index}'
            body = qqbot_adapter.qqbot_payload_to_snowluma({
                'scene': 'group',
                'group_openid': 'GROUP',
                'sender_openid': 'LEON',
                'sender_name': 'Leon',
                'text': f'{command}<@{native_target}>',
                'mentioned_users': [{'openid': native_target, 'name': 'YK'}],
            })
            target_segments = [
                item for item in body['message']
                if item.get('type') == 'at' and str((item.get('data') or {}).get('qq')) != '2267236706'
            ]
            self.assertEqual(len(target_segments), 1, command)
            self.assertEqual(target_segments[0]['data']['qq'], '1975618493', command)
            self.assertEqual(body['_alyx_mentioned_user_ids'], ['1975618493'], command)
            command_segment_index = next(
                position for position, item in enumerate(body['message'])
                if item.get('type') == 'text' and command in str((item.get('data') or {}).get('text') or '')
            )
            target_segment_index = body['message'].index(target_segments[0])
            self.assertLess(command_segment_index, target_segment_index, command)

    def test_qqbot_duel_keeps_command_prefix_for_pocket_palou_router(self) -> None:
        from app.adapters.snowluma_adapter import snowluma_message_to_text
        from plugins.pocket_palou import runtime as pocket_palou

        segments: list[dict] = []
        qqbot_adapter._append_ordered_target_segments(  # noqa: SLF001
            segments,
            '对决<@TARGET>',
            [{
                'native_id': 'TARGET',
                'canonical_id': '343282863',
                'display_name': '总部 团副 Dr_fanmo',
            }],
        )
        content = snowluma_message_to_text(segments)
        parsed = pocket_palou._parse_kind(content, {  # noqa: SLF001
            'message_segments': segments,
            'user_id': '534612161',
            'group_id': '111840729',
        })
        self.assertTrue(content.startswith('对决'))
        self.assertEqual((parsed or {}).get('kind'), 'duel')
        self.assertEqual((parsed or {}).get('mentions'), [
            {'user_id': '343282863', 'name': '总部 团副 Dr_fanmo'}
        ])

    def test_payload_adapts_to_existing_message_contract(self) -> None:
        body = qqbot_adapter.qqbot_payload_to_snowluma({
            'account_id': 'default',
            'message_id': 'ROBOT1.message',
            'scene': 'group',
            'group_openid': 'GROUP',
            'sender_openid': 'LEON',
            'sender_name': 'Leon',
            'text': '决斗<@TARGET>',
            'mentioned': True,
            'mentioned_user_ids': ['BOT', 'TARGET'],
            'reply_to_id': 'opaque-reply-id',
            'reply_to_body': 'quoted text',
            'media_urls': ['https://example.test/a.png'],
            'media_types': ['image/png'],
            'timestamp_seconds': 10,
        })
        self.assertEqual(body['group_id'], '111840729')
        self.assertEqual(body['user_id'], '534612161')
        self.assertEqual(body['_alyx_transport'], 'qqbot')
        self.assertTrue(body['_alyx_identity_trusted'])
        self.assertEqual([item['type'] for item in body['message']], ['reply', 'at', 'text', 'text', 'at', 'image'])
        self.assertEqual(body['message'][0]['data']['text'], 'quoted text')
        self.assertEqual(body['message'][1]['data']['qq'], '2267236706')
        self.assertEqual(body['message'][3]['data']['text'], '决斗')
        self.assertEqual(body['message'][4]['data']['qq'], '1558650100')
        self.assertEqual(body['raw_message'], '决斗')
        self.assertEqual(body['_alyx_mentioned_user_ids'], ['1558650100'])

        self._write_historical_name('1975618493', 'YK')
        mapped = qqbot_adapter.qqbot_payload_to_snowluma({
            'scene': 'group',
            'group_openid': 'GROUP',
            'sender_openid': 'UNKNOWN',
            'sender_name': 'YK',
            'text': 'ping',
        })
        self.assertEqual(mapped['user_id'], '1975618493')
        self.assertTrue(mapped['_alyx_identity_trusted'])
        profile = ups.load_user_profile('1975618493')
        self.assertEqual(profile['external_ids']['qqbot'][0]['id'], 'UNKNOWN')
        self.assertEqual(profile['display_name'], 'YK')
        self.assertEqual(profile['groups_seen']['111840729']['display_name'], 'YK')

        new_user = qqbot_adapter.qqbot_payload_to_snowluma({
            'scene': 'group',
            'group_openid': 'GROUP',
            'sender_openid': 'BRAND_NEW',
            'sender_name': 'Nobody',
            'text': 'ping',
        })
        self.assertTrue(new_user['user_id'].startswith('qqname_'))
        self.assertFalse(new_user['user_id'].isdecimal())
        self.assertTrue(new_user['_alyx_identity_trusted'])
        new_profile = ups.load_user_profile(new_user['user_id'])
        self.assertEqual(new_profile['display_name'], 'Nobody')
        self.assertEqual(new_profile['external_ids']['qqbot'][0]['id'], 'BRAND_NEW')
        registry = json.loads(qqbot_adapter.REGISTRY_PATH.read_text(encoding='utf-8'))
        self.assertEqual(registry['users']['BRAND_NEW']['source'], 'sender_name_profile')

        nameless = qqbot_adapter.qqbot_payload_to_snowluma({
            'scene': 'private',
            'sender_openid': 'NO_NAME',
            'sender_name': '',
            'text': 'ping',
        })
        self.assertTrue(nameless['user_id'].isdecimal())
        self.assertTrue(nameless['user_id'].startswith('9'))
        self.assertTrue(nameless['_alyx_identity_trusted'])
        self.assertEqual(
            qqbot_adapter.qqbot_payload_to_snowluma({
                'scene': 'private',
                'sender_openid': 'NO_NAME',
                'sender_name': '',
                'text': 'ping again',
            })['user_id'],
            nameless['user_id'],
        )
        nameless_profile = ups.load_user_profile(nameless['user_id'])
        self.assertEqual(nameless_profile['external_ids']['qqbot'][0]['id'], 'NO_NAME')
        registry = json.loads(qqbot_adapter.REGISTRY_PATH.read_text(encoding='utf-8'))
        self.assertEqual(registry['users']['NO_NAME']['source'], 'qqbot_virtual')

    def test_qqbot_group_ingress_is_suppressed_when_onebot_runtime_owns_group(self) -> None:
        result = qqbot_adapter.qqbot_onebot_overlap_suppression({
            'scene': 'group',
            'group_openid': 'GROUP',
            'sender_openid': 'LEON',
            'message_id': 'ROBOT1.duplicate',
        })

        self.assertTrue(result['suppressed'])
        self.assertEqual(result['reason'], 'onebot_runtime_active')
        self.assertEqual(result['group_id'], '111840729')

        private_result = qqbot_adapter.qqbot_onebot_overlap_suppression({
            'scene': 'private',
            'sender_openid': 'LEON',
            'message_id': 'ROBOT1.private',
        })
        self.assertFalse(private_result['suppressed'])

        unmapped_result = qqbot_adapter.qqbot_onebot_overlap_suppression({
            'scene': 'group',
            'group_openid': 'UNMAPPED',
            'sender_openid': 'LEON',
            'message_id': 'ROBOT1.unmapped',
        })
        self.assertFalse(unmapped_result['suppressed'])
        self.assertFalse(qqbot_adapter.REGISTRY_PATH.exists())

    def test_qqbot_group_ingress_suppression_respects_switches(self) -> None:
        cfg = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
        cfg['inbound']['suppress_when_onebot_runtime_active'] = False
        self.config_path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
        result = qqbot_adapter.qqbot_onebot_overlap_suppression({
            'scene': 'group',
            'group_openid': 'GROUP',
            'sender_openid': 'LEON',
        })
        self.assertFalse(result['suppressed'])

        cfg['inbound']['suppress_when_onebot_runtime_active'] = True
        self.config_path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
        self.snowluma_config_path.write_text(yaml.safe_dump({
            'snowluma': {
                'runtime': 'qqbot',
                'webhook': {'enabled': True},
            },
        }), encoding='utf-8')
        inactive_result = qqbot_adapter.qqbot_onebot_overlap_suppression({
            'scene': 'group',
            'group_openid': 'GROUP',
            'sender_openid': 'LEON',
        })
        self.assertFalse(inactive_result['suppressed'])
        self.assertEqual(inactive_result['reason'], 'onebot_runtime_inactive')

    def test_provider_owned_http_ingress_preserves_statuses_and_single_handoff(self) -> None:
        async def invoke(headers, payload, *, submit=None):
            events: list[tuple[str, dict]] = []
            handoffs: list[tuple[dict, str]] = []

            async def read_json():
                if isinstance(payload, BaseException):
                    raise payload
                return payload

            async def submit_to_air(body, transport):
                handoffs.append((dict(body), str(transport)))
                if submit is not None:
                    return await submit(body, transport)
                return type('Response', (), {'status_code': 200})()

            result = await qqbot_adapter.handle_qqbot_inbound(
                headers=headers,
                read_json=read_json,
                snowluma_config={'snowluma': {'runtime': 'snowluma', 'webhook': {'enabled': True}}},
                submit_to_air=submit_to_air,
                audit=lambda event, detail: events.append((event, dict(detail))),
            )
            await asyncio.sleep(0)
            return result, handoffs, events

        disabled = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
        disabled['enabled'] = False
        self.config_path.write_text(yaml.safe_dump(disabled), encoding='utf-8')
        result, handoffs, _events = asyncio.run(invoke({}, {}))
        self.assertEqual((result.status_code, result.body), (503, {'detail': 'qqbot_adapter_disabled'}))
        self.assertEqual(handoffs, [])

        disabled['enabled'] = True
        self.config_path.write_text(yaml.safe_dump(disabled), encoding='utf-8')
        result, handoffs, _events = asyncio.run(invoke({}, {}))
        self.assertEqual((result.status_code, result.body), (401, {'detail': 'bad_qqbot_token'}))
        self.assertEqual(handoffs, [])
        result, handoffs, _events = asyncio.run(invoke({'x-alyx-token': 'test'}, ValueError('bad json')))
        self.assertEqual((result.status_code, result.body), (400, {'detail': 'invalid_json'}))
        self.assertEqual(handoffs, [])
        result, handoffs, _events = asyncio.run(invoke({'x-alyx-token': 'test'}, ['not-an-object']))
        self.assertEqual((result.status_code, result.body), (400, {'detail': 'invalid_payload'}))
        self.assertEqual(handoffs, [])
        result, handoffs, _events = asyncio.run(invoke({'x-alyx-token': 'test'}, {'sender_openid': 'BOT'}))
        self.assertEqual((result.status_code, result.body), (200, {'accepted': True, 'ignored': True, 'reason': 'qqbot_self_message'}))
        self.assertEqual(handoffs, [])

        result, handoffs, events = asyncio.run(invoke({'x-alyx-token': 'test'}, {
            'scene': 'group', 'group_openid': 'GROUP', 'sender_openid': 'LEON', 'message_id': 'suppressed',
        }))
        self.assertEqual(result.status_code, 202)
        self.assertTrue(result.body['suppressed'])
        self.assertEqual(handoffs, [])
        self.assertIn('qqbot_ingress_suppressed_onebot_active', [event for event, _detail in events])

        result, handoffs, events = asyncio.run(invoke({'x-alyx-token': 'test'}, {
            'scene': 'private', 'sender_openid': 'LEON', 'sender_name': 'Leon', 'message_id': 'accepted', 'text': 'hello',
        }))
        self.assertEqual((result.status_code, result.body), (202, {'accepted': True, 'queued': True, 'message_id': 'accepted'}))
        self.assertEqual(len(handoffs), 1)
        self.assertEqual(handoffs[0][1], 'qqbot')
        self.assertEqual(handoffs[0][0]['message_id'], 'accepted')
        self.assertIn('qqbot_ingress_adapted', [event for event, _detail in events])

    def test_qqbot_sender_name_is_not_invented_as_group_card(self) -> None:
        body = qqbot_adapter.qqbot_payload_to_snowluma({
            'scene': 'group',
            'group_openid': 'GROUP',
            'sender_openid': 'TARGET',
            'sender_name': 'Xx.',
            'text': '咱俩什么关系？',
        })
        self.assertEqual(body['nickname'], 'Xx.')
        self.assertEqual(body['sender']['nickname'], 'Xx.')
        self.assertEqual(body['sender']['card'], '')

        card_body = qqbot_adapter.qqbot_payload_to_snowluma({
            'scene': 'group',
            'group_openid': 'GROUP',
            'sender_openid': 'TARGET',
            'sender_name': 'Xx.',
            'sender_card': '总部 NuyoahXWX',
            'text': '咱俩什么关系？',
        })
        self.assertEqual(card_body['sender']['nickname'], 'Xx.')
        self.assertEqual(card_body['sender']['card'], '总部 NuyoahXWX')

    def test_private_payload_does_not_inject_self_mention_into_command_text(self) -> None:
        from app.adapters.snowluma_inbound import normalize_snowluma_event
        from app.adapters.snowluma_adapter import snowluma_message_to_text
        from plugins.arsenal import runtime as ironblood_arsenal
        from alyx_interaction_runtime.app import router as skill_router

        for text, action in (
            ('军火库', 'arsenal_menu'),
            ('#', 'arsenal_main_menu'),
            ('＃', 'arsenal_main_menu'),
            ('# 0 军火库', 'arsenal_menu'),
            ('＃ 0 军火库', 'arsenal_menu'),
        ):
            body = qqbot_adapter.qqbot_payload_to_snowluma({
                'account_id': 'default',
                'message_id': f'ROBOT1.private.{text}',
                'scene': 'private',
                'sender_openid': 'LEON',
                'sender_name': 'Leon',
                'text': text,
                'timestamp_seconds': 10,
            })

            self.assertEqual(body['message_type'], 'private')
            self.assertEqual(body['user_id'], '534612161')
            self.assertEqual([item['type'] for item in body['message']], ['text'])
            self.assertEqual(snowluma_message_to_text(body['message']), text)
            self.assertEqual(body['raw_message'], text)
            envelope = normalize_snowluma_event(body, 'qq_friend_default')
            ironblood_arsenal._clear_session('534612161')
            routed = skill_router._route_plugins(envelope['content']['text'], {
                'scene': 'private',
                'user_id': envelope['user_ref']['id'],
                'group_id': '',
                'display_name': envelope['user_ref']['display_name'],
                'message_segments': envelope['message_segments'],
                'raw_text': envelope['content']['text'],
                'content': envelope['content']['text'],
                'dry_run': True,
            })
            self.assertIsInstance(routed, dict)
            self.assertEqual(routed.get('action'), action)

    def test_qqbot_segment_renderer_preserves_media_and_maps_mentions(self) -> None:
        rendered = qqbot_transport._segment_text([
            {'type': 'at', 'data': {'qq': '534612161'}},
            {'type': 'text', 'data': {'text': ' hello '}},
            {'type': 'image', 'data': {'file': r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\x.png'}},
        ])
        self.assertEqual(rendered, '<@LEON> hello <qqimg>/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/x.png</qqimg>')

    def test_single_image_segments_use_one_structured_rich_media_payload(self) -> None:
        payload = qqbot_transport._outbound_payload([
            {'type': 'text', 'data': {'text': '正文\n'}},
            {'type': 'image', 'data': {'file': r'D:\OpenClawWorkspaces\AlyxInteractionRuntime\x.png'}},
            {'type': 'text', 'data': {'text': '\n(好感度: 不可见 | 特别)'}},
        ])
        self.assertEqual(payload, {
            'content': '正文\n\n(好感度: 不可见 | 特别)',
            'media': {
                'kind': 'image',
                'source': '/mnt/d/OpenClawWorkspaces/AlyxInteractionRuntime/x.png',
            },
        })

    def test_multiple_images_keep_the_ordered_text_fallback(self) -> None:
        segments = [
            {'type': 'text', 'data': {'text': 'A'}},
            {'type': 'image', 'data': {'file': '/tmp/1.png'}},
            {'type': 'text', 'data': {'text': 'B'}},
            {'type': 'image', 'data': {'file': '/tmp/2.png'}},
        ]
        self.assertEqual(qqbot_transport._outbound_payload(segments), {
            'text': 'A<qqimg>/tmp/1.png</qqimg>B<qqimg>/tmp/2.png</qqimg>',
        })

    def test_qqbot_config_has_no_global_transport_switch(self) -> None:
        config = yaml.safe_load(self.config_path.read_text(encoding='utf-8'))
        self.assertNotIn('runtime', config)
        self.assertFalse(hasattr(qqbot_adapter, 'transport_mode'))
        self.assertFalse(hasattr(qqbot_adapter, 'transport_mode_is'))

    def test_snowluma_client_stays_available_with_qqbot_config_present(self) -> None:
        client = SnowlumaClientService()
        client._account_gate = lambda expected_generation=None: (True, '', {'generation': expected_generation or 0})  # type: ignore[method-assign]
        client._debug_call = lambda action, payload, timeout: (200, {'status': 'ok', 'retcode': 0})  # type: ignore[method-assign]

        result = client.call_api('get_group_member_info', {'group_id': 1, 'user_id': 2})

        self.assertTrue(result['ok'])
        self.assertEqual(result['error'], '')


if __name__ == '__main__':
    unittest.main()
