#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
import types
import tempfile
import inspect
import asyncio
import threading
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_RUNTIME = tempfile.TemporaryDirectory(prefix='alyx-join-request-regression-')
_RUNTIME_ROOT = Path(_RUNTIME.name) / 'runtime'
_RUNTIME_ROOT.mkdir()
(_RUNTIME_ROOT / 'alyx-runtime.runtime-config.yaml').write_text('safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'snowluma.yaml').write_text('snowluma:\n  auth: {enabled: false, header_name: Authorization, token: ""}\n  mapping: {group_scene_route: qq_group_default, private_scene_route: qq_friend_default}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
_OPENCLAW_CONFIG = Path(_RUNTIME.name) / 'openclaw.json'
_OPENCLAW_CONFIG.write_text('{}\n', encoding='utf-8')
_OPENCLAW_BIN = Path(_RUNTIME.name) / 'openclaw'
_OPENCLAW_BIN.write_text('', encoding='utf-8')
os.environ.update({'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT), 'OPENCLAW_CONFIG_PATH': str(_OPENCLAW_CONFIG), 'OPENCLAW_BIN': str(_OPENCLAW_BIN)})

if 'httpx' not in sys.modules:
    fake = types.ModuleType('httpx')
    class _DummyTimeout:
        def __init__(self, *a, **k):
            pass
    fake.Timeout = _DummyTimeout
    sys.modules['httpx'] = fake

from alyx_interaction_runtime.app import openclaw_persistent_backend as backend
from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginServices
from plugins.join_workflows import review as m


def _join_request_admin_framework(*, leader: bool, air_model_task_submitter=None, group_reply_sender=None, group_add_request_reviewer=None) -> FrameworkBridge:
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
        runtime_config_loader=lambda: {
            'wotb_identity': {
                'managed_clan_tags': ['HHC', 'HHC-A', 'HHC-B', 'HHC-C', 'HHC-K', 'HHC-L', 'HHC-M', 'HHC-V', 'HCSR'],
                'division_clan_map': {'V团': ['HHC-V'], 'M团': ['HHC-M'], 'A团': ['HHC-A']},
            },
        },
        feature_enabled_lookup=lambda _group_id, _feature: True,
        leader_or_above_lookup=lambda _user_id: leader,
        group_add_request_reviewer=group_add_request_reviewer,
        air_model_task_submitter=air_model_task_submitter,
        group_reply_sender=group_reply_sender,
    )


class _ReviewBridgeHarness:
    """Keeps retired QQMA/outbound test seams outside the review module."""

    def __init__(self, module, framework, qqma_state, reply_state) -> None:
        object.__setattr__(self, '_module', module)
        object.__setattr__(self, '_framework', framework)
        object.__setattr__(self, '_qqma_state', qqma_state)
        object.__setattr__(self, '_reply_state', reply_state)

    def __getattr__(self, name):
        if name == 'generate_reply_via_persistent_session':
            return self._qqma_state['handler']
        if name == 'send_group_reply':
            return self._reply_state['handler']
        if name == 'handle_group_add_request':
            return lambda event, *, audit: self._module.handle_group_add_request(event, audit=audit, framework=self._framework)
        return getattr(self._module, name)

    def __setattr__(self, name, value) -> None:
        if name == 'generate_reply_via_persistent_session':
            self._qqma_state['handler'] = value
        elif name == 'send_group_reply':
            self._reply_state['handler'] = value
        else:
            setattr(self._module, name, value)


def run() -> dict:
    global m
    out = {
        'join_request_qqma_regression_added': True,
        'tests_passed': 0,
        'tests_failed': 0,
        'failed_tests': [],
        'core_group_strict_cases_passed': False,
        'non_core_assisted_cases_passed': False,
        'qqma_invalid_json_handled': False,
        'qqma_failure_handled': False,
        'service_health': 'ok',
        'remaining_issue': '',
    }

    logs: list[tuple[str, dict]] = []
    review_module = m

    def audit(evt, payload):
        logs.append((str(evt), dict(payload or {})))

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        m.STATE_DIR = base / 'state'
        m.PROCESSED_PATH = m.STATE_DIR / 'processed_requests.json'
        m.PENDING_CARD_PATH = m.STATE_DIR / 'pending_card_updates.json'
        m.HISTORY_PATH = m.STATE_DIR / 'join_request_history.jsonl'

        cfg = {
            'enabled': True,
            'verify_game_id_with_blitzstars': True,
            'qqma_assist_enabled': True,
            'core_strict_groups': ['111840729'],
            'qqma_min_confidence_auto_approve': 0.78,
            'qqma_min_confidence_auto_reject': 0.85,
            'qqma_min_confidence_auto_reject_non_core': 0.80,
            'qqma_min_confidence_candidate_retry': 0.70,
            'qqma_fail_policy': 'manual_review',
            'allow_qqma_assisted_approve_non_core': True,
            'allow_qqma_only_approve_core': False,
            'require_wotb_verified_core': True,
            'require_division_and_game_id_core': True,
            'non_core_require_wotb_verified_for_auto_approve': False,
        }

        m._cfg = lambda: dict(cfg)
        m._enabled = lambda group_id: True

        class Client:
            def __init__(self):
                self.approves = []
                self.rejects = []
            def call_api(self, path, payload, timeout=12):
                if path == '/set_group_add_request' and payload.get('approve'):
                    self.approves.append(dict(payload))
                if path == '/set_group_add_request' and payload.get('approve') is False:
                    self.rejects.append(dict(payload))
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

        client = Client()

        def group_add_request_reviewer(group_id, user_id, request_id, approve, reason):
            return client.call_api(
                '/set_group_add_request',
                {'flag': str(request_id), 'sub_type': 'add', 'approve': bool(approve), 'reason': str(reason)},
                timeout=12,
            )
        m.wotb_stats._join_wotb_identity_cfg = lambda: ({'HHC', 'HHC-A', 'HHC-B', 'HHC-C', 'HHC-K', 'HHC-L', 'HHC-M', 'HHC-V', 'HCSR'}, {'HHC-V': 'V团', 'HHC-M': 'M团', 'HHC-A': 'A团'})
        send_calls = []
        bridge_submissions = []
        bridge_replies = []
        qqma_state = {'handler': lambda *_args, **_kwargs: {'reply': ''}}
        reply_state = {'handler': lambda _group_id, _text, **_kwargs: {'success': True}}

        def complete_air_submission(target_framework, payload, scene, user_id, group_id, message_id, session_id):
            context = {
                'scene': scene, 'user_id': user_id, 'group_id': group_id,
                'message_id': message_id, 'session_id': session_id,
            }
            bridge_submissions.append((dict(payload), context))
            model_result = qqma_state['handler'](payload, 45)
            review_module.complete_join_request_review(
                payload['plugin_completion'],
                str((model_result or {}).get('reply') or ''),
                audit=audit,
                framework=target_framework,
            )
            return {'task_id': f'air-{message_id}', 'session_id': session_id}

        def air_model_task_submitter(payload, scene, user_id, group_id, message_id, session_id):
            return complete_air_submission(framework, payload, scene, user_id, group_id, message_id, session_id)

        def group_reply_sender(group_id, text, **kwargs):
            bridge_replies.append((str(group_id), str(text), dict(kwargs)))
            return reply_state['handler'](group_id, text, **kwargs)

        framework = _join_request_admin_framework(
            leader=True,
            air_model_task_submitter=air_model_task_submitter,
            group_reply_sender=group_reply_sender,
            group_add_request_reviewer=group_add_request_reviewer,
        )
        m = _ReviewBridgeHarness(review_module, framework, qqma_state, reply_state)
        m.wotb_stats._join_wotb_identity_cfg = lambda: ({'HHC', 'HHC-A', 'HHC-B', 'HHC-C', 'HHC-K', 'HHC-L', 'HHC-M', 'HHC-V', 'HCSR'}, {'HHC-V': 'V团', 'HHC-M': 'M团', 'HHC-A': 'A团'})
        m.wotb_stats._load_bindings = lambda: {m.wotb_stats.GLOBAL_BINDINGS_KEY: {}}
        m.send_group_reply = lambda group_id, text, **kwargs: send_calls.append((str(group_id), str(text), dict(kwargs))) or {'success': True}

        def test_case(name, fn):
            try:
                fn()
                out['tests_passed'] += 1
            except Exception as e:
                out['tests_failed'] += 1
                out['failed_tests'].append({'name': name, 'error': f'{e.__class__.__name__}:{e}', 'traceback': traceback.format_exc(limit=3)})

        # 1 core strict success
        def t1():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'CN_BlackOrWhite', 'clan_tag': 'OTHER', 'region': 'asia', 'browser_profile': {'clan': {'tag': 'HHC-V'}}}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.88, 'parsed': {'division_hint': 'V团', 'game_id': 'CN_BlackOrWhite'}, 'risk_flags': [], 'reason': 'ok', 'recommended_card': 'V团 CN_BlackOrWhite'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u1', 'flag': 'f1', 'comment': 'V团 CN_BlackOrWhite'}, audit=audit)
            assert r.get('status') == 'approved'
            assert bridge_submissions[-1][0]['task_type'] == 'join_request_review'
            assert bridge_submissions[-1][1]['session_id'] == 'business:join_request_review:111840729'

        # 2 core missing game id
        def t2():
            send_calls.clear()
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': '', 'clan_tag': '', 'region': 'asia'}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'manual_review', 'confidence': 0.82, 'parsed': {'division_hint': 'V团', 'game_id': ''}, 'risk_flags': ['missing_game_id'], 'reason': 'WOTB未确认其属于受管军团，需人工复核', 'recommended_card': ''}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u2', 'flag': 'f2', 'comment': 'V团'}, audit=audit)
            assert r.get('status') == 'manual_review'
            assert r.get('qqma_review', {}).get('suggested_decision') == 'manual_review'
            assert r.get('manual_review_notice', {}).get('sent') is True
            assert send_calls and send_calls[0][0] == '469117293'
            assert bridge_replies[-1][2] == {
                'source': 'join_request_qqma_manual_review',
                'context': {'source_group_id': '111840729', 'join_user_id': 'u2', 'flag': 'f2', 'final_reason': 'qqma_manual_review'},
                'dedupe_ttl_seconds': 6 * 60 * 60,
                'mention_user_ids': None,
                'mention_sender': False,
            }
            notice = send_calls[0][1]
            assert '入群审核：需要人工确认' in notice
            assert '申请：群 111840729 / QQ u2 / flag f2' in notice
            assert '回答：V团' in notice
            assert '核对项：missing_game_id、游戏ID未识别' in notice
            assert '理由：WOTB未确认其属于受管军团，需人工复核' in notice
            assert '风险' not in notice
            assert 'WOTB：' not in notice
            assert '未验证' not in notice
            for stale in ('QQMA 返回 manual_review', '申请内容：', '解析：', '管理军团=', 'QQMA结论：', 'QQMA理由：', '最终原因：'):
                assert stale not in notice, stale
            pending = json.loads(m.PENDING_CARD_PATH.read_text(encoding='utf-8')) if m.PENDING_CARD_PATH.exists() else {}
            assert '111840729:u2' not in pending, pending

        # 3 QQMA approve controls the action; local WOTB risk is context, not a
        # separate AIR veto.
        def t3():
            send_calls.clear()
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.95, 'parsed': {'division_hint': 'V团', 'game_id': 'X'}, 'risk_flags': ['wotb_not_verified'], 'reason': 'not verified', 'recommended_card': ''}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u3', 'flag': 'f3', 'comment': '我是V团成员'}, audit=audit)
            assert r.get('status') == 'approved'
            assert client.approves and client.approves[-1]['flag'] == 'f3'
            assert not send_calls

        # 4 non-core typo division but verified
        def t4():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'CN_BlackOrWhite', 'clan_tag': 'HHC-V', 'region': 'asia', 'browser_profile': {'clan': {'tag': 'HHC-V'}}}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.86, 'parsed': {'division_hint': 'HHV-V', 'game_id': 'CN_BlackOrWhite'}, 'risk_flags': [], 'reason': 'ok', 'recommended_card': 'V团 CN_BlackOrWhite'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '222222222', 'user_id': 'u4', 'flag': 'f4', 'comment': 'HHV-V CN_BlackOrWhite'}, audit=audit)
            assert r.get('status') == 'approved'

        # 5 non-core game id only
        def t5():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'CN_BlackOrWhite', 'clan_tag': 'HHC-V', 'region': 'asia', 'browser_profile': {'clan': {'tag': 'HHC-V'}}}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.81, 'parsed': {'division_hint': '', 'game_id': 'CN_BlackOrWhite'}, 'risk_flags': [], 'reason': 'ok', 'recommended_card': 'V团 CN_BlackOrWhite'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '222222223', 'user_id': 'u5', 'flag': 'f5', 'comment': 'CN_BlackOrWhite'}, audit=audit)
            assert r.get('status') == 'approved'

        # 6 qqma invalid json
        def t6():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': '这不是json'}
            r = m.handle_group_add_request({'group_id': '222222224', 'user_id': 'u6', 'flag': 'f6', 'comment': 'V团 ???'}, audit=audit)
            assert r.get('status') == 'manual_review'
            assert any(e in {'join_request_qqma_review_parse_failed', 'join_request_qqma_review_failed'} for e, _ in logs)

        # 7 qqma call failure
        def t7():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {}
            def bad(*a, **k):
                raise TimeoutError('worker timeout')
            m.generate_reply_via_persistent_session = bad
            r = m.handle_group_add_request({'group_id': '222222225', 'user_id': 'u7', 'flag': 'f7', 'comment': 'V团 userx'}, audit=audit)
            assert r.get('status') == 'manual_review'
            assert any(e == 'join_request_qqma_review_failed' for e, _ in logs)

        # 8 non-managed clan
        def t8():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'SomeExternalPlayer', 'clan_tag': 'HHC-V', 'region': 'asia', 'browser_profile': {'clan': {'tag': 'OTHER'}}}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.9, 'parsed': {'division_hint': 'A团', 'game_id': 'SomeExternalPlayer'}, 'risk_flags': ['not_managed_clan'], 'reason': 'external clan', 'recommended_card': ''}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '222222226', 'user_id': 'u8', 'flag': 'f8', 'comment': 'A团 SomeExternalPlayer'}, audit=audit)
            assert r.get('status') == 'approved'

        # 9 current WOTB resolver shape: clan tag lives under selected.clan.tag
        def t9():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'goddeity', 'region': 'asia', 'clan': {'name': 'Wrong API clan', 'tag': 'OTHER'}, 'browser_profile': {'clan': {'tag': 'HHC'}}}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.9, 'parsed': {'division_hint': 'HHC', 'game_id': 'goddeity'}, 'risk_flags': [], 'reason': 'ok', 'recommended_card': 'M团 goddeity'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u9', 'flag': 'f9', 'comment': 'hhc goddeity'}, audit=audit)
            assert r.get('status') == 'approved'


        # 10 AIR must not override a QQMA approve with its own clan verdict.
        def t10():
            client.rejects.clear()
            client.approves.clear()
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'ApiOnlyPlayer', 'clan_tag': 'HHC-V', 'region': 'asia', 'clan': {'tag': 'HHC-V'}}}
            m.wotb_stats._fetch_player_profile_with_browser = lambda *a, **k: None
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.95, 'parsed': {'division_hint': 'V团', 'game_id': 'ApiOnlyPlayer'}, 'risk_flags': [], 'reason': 'api says ok', 'recommended_card': 'V团 ApiOnlyPlayer'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u10', 'flag': 'f10', 'comment': 'V团 ApiOnlyPlayer'}, audit=audit)
            assert r.get('status') == 'approved'
            assert client.approves and client.approves[-1]['flag'] == 'f10'
            assert not client.rejects

        # 11 non-core external group may approve when WOTB finds the ID and QQMA approves,
        # even if the rendered clan tag is absent/unmanaged.
        def t11():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'ExternalApiOnly', 'clan_tag': 'HHC-V', 'region': 'asia', 'clan': {'tag': 'HHC-V'}}}
            m.wotb_stats._fetch_player_profile_with_browser = lambda *a, **k: None
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.84, 'parsed': {'division_hint': '', 'game_id': 'ExternalApiOnly'}, 'risk_flags': [], 'reason': 'api says ok', 'recommended_card': 'ExternalApiOnly'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '894271601', 'user_id': 'u11', 'flag': 'f11', 'comment': 'ExternalApiOnly 找队友'}, audit=audit)
            assert r.get('status') == 'approved'

        # 12 WOTB nicknames may legally start/end with underscores; parser must preserve them.
        def t12():
            parsed = m.parse_join_request_comment('问题：所在分团+游戏昵称\n答案：A团 _BA_Ushio_Noa_')
            assert parsed['division_hint'] == 'A团'
            assert parsed['selected_game_id'] == '_BA_Ushio_Noa_'
            assert parsed['game_id_candidates'][0] == '_BA_Ushio_Noa_'



        # 13 duplicate webhook/poll dispatch must be claimed before QQMA call
        def t13():
            calls = {'qqma': 0, 'duplicate_status': ''}
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'CN_BlackOrWhite', 'clan_tag': 'HHC-V', 'region': 'asia', 'browser_profile': {'clan': {'tag': 'HHC-V'}}}}
            def qqma(*a, **k):
                calls['qqma'] += 1
                if calls['qqma'] == 1:
                    dup = m.handle_group_add_request({'group_id': '894271601', 'user_id': 'u13', 'flag': 'f13', 'comment': 'CN_BlackOrWhite'}, audit=audit)
                    calls['duplicate_status'] = str(dup.get('status') or '')
                return {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.86, 'parsed': {'division_hint': '', 'game_id': 'CN_BlackOrWhite'}, 'risk_flags': [], 'reason': 'ok', 'recommended_card': 'V团 CN_BlackOrWhite'}, ensure_ascii=False)}
            m.generate_reply_via_persistent_session = qqma
            r = m.handle_group_add_request({'group_id': '894271601', 'user_id': 'u13', 'flag': 'f13', 'comment': 'CN_BlackOrWhite'}, audit=audit)
            assert r.get('status') == 'approved'
            assert calls['duplicate_status'] == 'duplicate', calls
            assert calls['qqma'] == 1, calls
            assert any(e == 'join_request_review_claimed' and p.get('flag') == 'f13' for e, p in logs), logs
            assert any(e == 'join_request_review_duplicate_skipped' and p.get('flag') == 'f13' and p.get('existing_status') == 'processing' for e, p in logs), logs

        # 14 core review must actively fetch the rendered page when resolver selected
        # a player but did not hydrate browser_profile.
        def t14():
            calls = {'fetch': 0}
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': '__BHWH__', 'region': 'asia', 'clan_tag': ''}}
            def fetch(url, nickname, server):
                calls['fetch'] += 1
                assert nickname == '__BHWH__'
                assert server == 'asia'
                return {'nickname': '__BHWH__', 'region': 'asia', 'clan': {'tag': 'HHC-L'}}
            m.wotb_stats._fetch_player_profile_with_browser = fetch
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.9, 'parsed': {'division_hint': 'L团', 'game_id': '__BHWH__'}, 'risk_flags': [], 'reason': 'ok', 'recommended_card': 'L团 __BHWH__'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u14', 'flag': 'f14', 'comment': '问题：所在分团+游戏昵称\n答案：L团 __BHWH__'}, audit=audit)
            assert r.get('status') == 'approved'
            assert calls['fetch'] == 1
            lookup_logs = [p for e, p in logs if e == 'join_request_wotb_lookup_completed' and p.get('flag') == 'f14']
            assert lookup_logs and lookup_logs[-1].get('clan_tag') == 'HHC-L', lookup_logs
            assert lookup_logs[-1].get('rendered_profile_attempted') is True, lookup_logs

        # 15 high-confidence QQMA reject must actively reject the join request,
        # not park it as an invisible manual-review item.
        def t15():
            client.rejects.clear()
            send_calls.clear()
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({
                'suggested_decision': 'reject',
                'confidence': 0.94,
                'parsed': {'division_hint': '', 'game_id': ''},
                'risk_flags': ['missing_division', 'missing_game_id', 'core_group_requires_division_and_verified_game_id', 'wotb_lookup_not_attempted', 'unreasonable_answer'],
                'reason': '核心群要求填写所在分团和游戏昵称',
                'recommended_card': '',
            }, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u15', 'flag': 'f15', 'comment': '问题：所在分团+游戏昵称\n答案：ai踢了'}, audit=audit)
            assert r.get('status') == 'rejected'
            assert client.rejects and client.rejects[-1]['flag'] == 'f15'
            assert client.rejects[-1]['approve'] is False
            assert '核心群要求填写所在分团和游戏昵称' in client.rejects[-1]['reason']
            assert not send_calls
            processed = json.loads(m.PROCESSED_PATH.read_text(encoding='utf-8'))
            assert processed['f15']['status'] == 'rejected'
            assert processed['f15']['final_decision'] == 'auto_reject'

        # 16 local strict failures do not reject when QQMA chooses manual review.
        def t16():
            client.rejects.clear()
            send_calls.clear()
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'Void_Orbit', 'region': 'asia', 'browser_profile': {'clan': {'tag': ''}}}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({
                'suggested_decision': 'manual_review',
                'confidence': 0.66,
                'parsed': {'division_hint': 'L团', 'game_id': 'void_orbit'},
                'risk_flags': ['clan_tag_missing', 'wotb_clan_unconfirmed_or_not_managed'],
                'reason': '需人工复核',
                'recommended_card': 'L团 Void_Orbit',
            }, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u16', 'flag': 'f16', 'comment': '问题：所在分团+游戏昵称\n答案：l团 void_orbit'}, audit=audit)
            assert r.get('status') == 'manual_review'
            assert r.get('final_reason') == 'qqma_manual_review'
            assert not client.rejects
            assert r.get('manual_review_notice', {}).get('sent') is True
            assert send_calls and send_calls[-1][0] == '469117293'
            pending = json.loads(m.PENDING_CARD_PATH.read_text(encoding='utf-8'))
            item = pending.get('111840729:u16')
            assert item and item['status'] == 'manual_review', pending
            assert item['card'] == 'L团 Void_Orbit', item
            assert any(e == 'join_request_review_pending_card_created' and p.get('flag') == 'f16' and p.get('status') == 'manual_review' for e, p in logs), logs

        # 17 duplicate-binding facts are passed to QQMA, but AIR does not reject
        # on that local finding by itself.
        def t17():
            client.rejects.clear()
            client.approves.clear()
            send_calls.clear()
            m.wotb_stats._load_bindings = lambda: {
                m.wotb_stats.GLOBAL_BINDINGS_KEY: {
                    'bound-qq': {
                        'user_id': 'bound-qq',
                        'qq_display_name': 'V团 ExistingPlayer',
                        'nickname': 'ExistingPlayer',
                        'region': 'asia',
                        'account_id': 200000017,
                        'player_id': '200000017',
                    }
                }
            }
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'ExistingPlayer', 'region': 'asia', 'account_id': 200000017, 'browser_profile': {'clan': {'tag': 'HHC-V'}}}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({
                'suggested_decision': 'approve',
                'confidence': 0.92,
                'parsed': {'division_hint': 'V团', 'game_id': 'ExistingPlayer'},
                'risk_flags': [],
                'reason': 'ok',
                'recommended_card': 'V团 ExistingPlayer',
            }, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'new-qq', 'flag': 'f17', 'comment': '问题：所在分团+游戏昵称\n答案：V团 ExistingPlayer'}, audit=audit)
            assert r.get('status') == 'approved'
            assert client.approves and client.approves[-1]['flag'] == 'f17'
            assert not client.rejects
            controlled = [p for e, p in logs if e == 'join_request_final_decision_qqma_controlled' and p.get('flag') == 'f17']
            assert controlled and controlled[-1].get('local_duplicate_detected') is True
            assert not send_calls

        # 18 the same QQ user reusing their own existing binding is not treated
        # as a duplicate account theft.
        def t18():
            m.wotb_stats._load_bindings = lambda: {
                m.wotb_stats.GLOBAL_BINDINGS_KEY: {
                    'same-qq': {
                        'user_id': 'same-qq',
                        'qq_display_name': 'V团 ExistingPlayer',
                        'nickname': 'ExistingPlayer',
                        'region': 'asia',
                        'account_id': 200000018,
                        'player_id': '200000018',
                    }
                }
            }
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'ExistingPlayer', 'region': 'asia', 'account_id': 200000018, 'browser_profile': {'clan': {'tag': 'HHC-V'}}}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({
                'suggested_decision': 'approve',
                'confidence': 0.92,
                'parsed': {'division_hint': 'V团', 'game_id': 'ExistingPlayer'},
                'risk_flags': [],
                'reason': 'ok',
                'recommended_card': 'V团 ExistingPlayer',
            }, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'same-qq', 'flag': 'f18', 'comment': '问题：所在分团+游戏昵称\n答案：V团 ExistingPlayer'}, audit=audit)
            assert r.get('status') == 'approved'

        def t19():
            prompt_source = inspect.getsource(m._submit_qqma_review)
            assert '已绑定到其他QQ' in prompt_source
            assert prompt_source.count('已绑定到其他QQ') == 1

        # 20 external group QQMA reject at the non-core threshold must be
        # executed, not turned into an invisible manual review.
        def t20():
            client.rejects.clear()
            send_calls.clear()
            m.wotb_stats._load_bindings = lambda: {m.wotb_stats.GLOBAL_BINDINGS_KEY: {}}
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({
                'suggested_decision': 'reject',
                'confidence': 0.80,
                'parsed': {'division_hint': '', 'game_id': ''},
                'risk_flags': ['claims_removed_from_main_group', 'missing_game_id', 'wotb_lookup_not_attempted'],
                'reason': '未提供游戏昵称，且申请理由为被主群移除，不符合外部群自动入群要求。',
                'recommended_card': '',
            }, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '894271601', 'user_id': 'u20', 'flag': 'f20', 'comment': '问题：游戏昵称+进群原因\n答案：被主群踢了'}, audit=audit)
            assert r.get('status') == 'rejected'
            assert r.get('final_reason') == 'qqma_high_confidence_reject'
            assert client.rejects and client.rejects[-1]['flag'] == 'f20'
            assert client.rejects[-1]['approve'] is False
            assert '被主群移除' in client.rejects[-1]['reason']
            assert not send_calls

        def t21():
            prompt_source = inspect.getsource(m._submit_qqma_review)
            assert '被主群移除/不符合主群要求' in prompt_source
            assert prompt_source.count('被主群移除/不符合主群要求') == 1

        # 22 external group reject is allowed when QQMA explicitly makes that
        # decision with sufficient confidence, even if a game ID was parsed.
        def t22():
            client.rejects.clear()
            send_calls.clear()
            m.wotb_stats._load_bindings = lambda: {m.wotb_stats.GLOBAL_BINDINGS_KEY: {}}
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'zhifeng60', 'region': 'asia', 'account_id': 2034064524}}
            m.wotb_stats._fetch_player_profile_with_browser = lambda *a, **k: None
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({
                'suggested_decision': 'reject',
                'confidence': 0.84,
                'parsed': {'division_hint': '', 'game_id': 'zhifeng60'},
                'risk_flags': ['claims_removed_from_main_group', 'wotb_lookup_incomplete'],
                'reason': '已提供游戏ID zhifeng60，但来自主群移除场景。',
                'recommended_card': 'zhifeng60',
            }, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '894271601', 'user_id': 'u22', 'flag': 'f22', 'comment': '问题：游戏昵称+进群原因\n答案：zhifeng60 被主群优化了'}, audit=audit)
            assert r.get('status') == 'rejected'
            assert r.get('final_reason') == 'qqma_high_confidence_reject'
            assert client.rejects and client.rejects[-1]['flag'] == 'f22'
            assert not send_calls

        # 23 worker disconnect wording seen in production must be retried by the
        # persistent backend instead of being treated as a permanent QQMA miss.
        def t23():
            transient, signal = backend._is_transient_connection_error(RuntimeError('Remote end closed connection without response'))
            assert transient is True
            assert signal == 'remote end closed connection without response'

        # 24 async webhook context must not call Playwright's sync API on the
        # event-loop thread. The rendered profile fetch is isolated to a worker
        # thread while preserving the synchronous review API.
        def t24():
            main_thread = threading.current_thread()
            calls = {'main_thread': None, 'thread_name': ''}

            def fetch(url, nickname, server):
                calls['main_thread'] = threading.current_thread() is main_thread
                calls['thread_name'] = threading.current_thread().name
                assert nickname == 'ZCWei'
                assert server == 'asia'
                return {'nickname': 'ZCWei', 'region': 'asia', 'clan': {'tag': 'HHC-L'}}

            m.wotb_stats._fetch_player_profile_with_browser = fetch

            async def run_inside_event_loop():
                selected = {'canonical_nickname': 'ZCWei', 'region': 'asia'}
                profile = m._rendered_profile_for_selected(selected, 'ZCWei', audit=audit)
                return profile, selected

            profile, selected = asyncio.run(run_inside_event_loop())
            assert profile and profile['clan']['tag'] == 'HHC-L'
            assert selected['browser_profile']['clan']['tag'] == 'HHC-L'
            assert calls['main_thread'] is False, calls
            assert calls['thread_name'] == 'join-request-rendered-profile-fetch', calls
            assert any(e == 'join_request_rendered_profile_thread_offload_started' and p.get('nickname') == 'ZCWei' for e, p in logs)

        # 25 join-workflow state retention is canonical: legacy `at` entries
        # and explicit pending expiry are both honored, and the legacy admin
        # command delegates instead of maintaining a second cleanup policy.
        def t25():
            from plugins.join_request_admin import runtime as admin_runtime
            from plugins.join_request_admin.plugin import JoinRequestAdminPlugin

            now_text = datetime.now().isoformat()
            m._save_json(m.PROCESSED_PATH, {
                'legacy-old': {'status': 'approved', 'at': '2000-01-01T00:00:00'},
                'active': {'status': 'manual_review', 'approved_at': now_text},
            })
            m._save_json(m.PENDING_CARD_PATH, {
                'expires-now': {'expires_at': 0},
                'created-old': {'created_at': '2000-01-01T00:00:00'},
                'active': {'group_id': 'g', 'user_id': 'u', 'division': 'V团', 'game_id': 'player', 'created_at': now_text},
            })
            assert m.processed_status('active') == 'manual_review'
            original_operator_command = m.operator_command
            operator_calls: list[str] = []
            try:
                m.operator_command = lambda command: operator_calls.append(command) or original_operator_command(command)
                admin_runtime.configure(framework=None)
                try:
                    admin_runtime.try_handle('清理过期加群记录', {'user_id': 'leader'})
                    raise AssertionError('missing framework bridge must fail closed')
                except RuntimeError as exc:
                    assert str(exc) == 'join request admin framework bridge is not configured'
                assert operator_calls == []

                plugin = JoinRequestAdminPlugin(services=PluginServices(framework=_join_request_admin_framework(leader=False)))
                denied = admin_runtime.try_handle('清理过期加群记录', {'user_id': 'member'})
                assert denied == {'handled': True, 'reply': '该功能仅团长/副团长可用喵。'}
                assert operator_calls == []

                plugin.setup(PluginServices(framework=_join_request_admin_framework(leader=True)))
                result = admin_runtime.try_handle('清理过期加群记录', {'user_id': 'leader'})
            finally:
                m.operator_command = original_operator_command
                admin_runtime.configure(framework=None)
            assert result == {'handled': True, 'reply': '已清理过期记录：processed 1 条，pending 2 条。'}, result
            assert operator_calls == ['清理过期加群记录']
            assert m.processed_status('legacy-old') == ''
            assert m.processed_status('active') == 'manual_review'
            remaining_pending = m._load_json(m.PENDING_CARD_PATH, {})
            assert set(remaining_pending) == {'active'}, remaining_pending

        # 26 absent bridge capabilities must leave the request in manual review,
        # rather than falling through the generic unavailable-hook response.
        def t26():
            from plugins.join_workflows.plugin import JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION, JoinWorkflowsPlugin

            client.approves.clear()
            client.rejects.clear()
            review_module.wotb_stats.resolve_wotb_player = lambda *a, **k: {}
            plugin = JoinWorkflowsPlugin(services=PluginServices())
            result = plugin.on_message(PluginContext(content='', extras={
                '_alyx_internal_operation': JOIN_WORKFLOWS_GROUP_ADD_REQUEST_OPERATION,
                '_alyx_internal_payload': {'hook': 'request.group_add', 'event': {
                    'group_id': '111840729', 'user_id': 'u26', 'flag': 'f26', 'comment': 'V团 userx',
                }},
            })).to_legacy()
            body = result['decision']['body']
            assert body['accepted'] is True and body['handled'] is True
            assert body['status'] == 'manual_review'
            assert body['manual_review_notice'] == {'sent': False, 'reason': 'framework_bridge_unavailable'}
            assert not client.approves and not client.rejects

        # 27 A configured bridge that lacks either delivery capability must
        # likewise preserve the manual-review decision and report no delivery.
        def t27():
            client.approves.clear()
            client.rejects.clear()
            review_module.wotb_stats.resolve_wotb_player = lambda *a, **k: {}
            result = review_module.handle_group_add_request(
                {'group_id': '111840729', 'user_id': 'u27', 'flag': 'f27', 'comment': 'V团 userx'},
                audit=audit,
                framework=_join_request_admin_framework(leader=True),
            )
            assert result['status'] == 'manual_review'
            assert result['manual_review_notice'] == {'sent': False, 'reason': 'group_reply_unavailable'}
            assert not client.approves and not client.rejects

        # 28 The concrete framework adapter alone selects QQBot versus
        # SnowLuma and preserves the exact review request protocol.
        def t28():
            from alyx_interaction_runtime.app import framework_bridge as app_bridge

            original_transport = app_bridge.message_transport
            original_runtime = app_bridge.active_qq_adapter_runtime

            class QQBotClient:
                def __init__(self):
                    self.calls = []

                def set_group_add_request(self, group_id, user_id, request_id, *, approve, reason):
                    self.calls.append((group_id, user_id, request_id, approve, reason))
                    return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

            class SnowLumaClient:
                def __init__(self):
                    self.calls = []

                def call_api(self, path, payload, timeout=12):
                    self.calls.append((path, dict(payload), timeout))
                    return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

            qqbot = QQBotClient()
            snowluma = SnowLumaClient()
            action_calls = []
            class Runtime:
                client = snowluma
                def perform_action(self, action, **payload):
                    action_calls.append((action, dict(payload)))
                    assert action == 'onebot_call'
                    return snowluma.call_api(payload['name'], payload['params'], payload['timeout'])
            try:
                app_bridge.active_qq_adapter_runtime = lambda: Runtime()
                app_bridge.message_transport = lambda *_args, **_kwargs: ('qqbot', qqbot)
                assert app_bridge._review_group_add_request('g1', 'u1', 'f1', True, 'ok')['ok'] is True
                assert qqbot.calls == [('g1', 'u1', 'f1', True, 'ok')]
                assert snowluma.calls == []

                app_bridge.message_transport = lambda *_args, **_kwargs: ('snowluma', snowluma)
                assert app_bridge._review_group_add_request('g2', 'u2', 'f2', False, 'deny')['ok'] is True
                assert snowluma.calls == [
                    ('/set_group_add_request', {'flag': 'f2', 'sub_type': 'add', 'approve': False, 'reason': 'deny'}, 12),
                ]
                assert action_calls == [('onebot_call', {'name': '/set_group_add_request', 'params': {'flag': 'f2', 'sub_type': 'add', 'approve': False, 'reason': 'deny'}, 'timeout': 12})]
            finally:
                app_bridge.message_transport = original_transport
                app_bridge.active_qq_adapter_runtime = original_runtime

        # 29 A missing configured action adapter must terminalize the claimed
        # request without sending it, then allow a safe retry after wiring is
        # restored.  Unknown transport failures remain non-retryable.
        def t29():
            client.approves.clear()
            client.rejects.clear()
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {
                'selected': {
                    'canonical_nickname': 'RetryPlayer',
                    'clan_tag': 'HHC-V',
                    'region': 'asia',
                    'browser_profile': {'clan': {'tag': 'HHC-V'}},
                },
            }
            m.generate_reply_via_persistent_session = lambda *a, **k: {
                'reply': json.dumps({
                    'suggested_decision': 'approve', 'confidence': 0.95,
                    'parsed': {'division_hint': 'V团', 'game_id': 'RetryPlayer'},
                    'risk_flags': [], 'reason': 'ok', 'recommended_card': 'V团 RetryPlayer',
                }, ensure_ascii=False),
            }
            missing_bridge_holder = {}
            missing_action_bridge = _join_request_admin_framework(
                leader=True,
                air_model_task_submitter=(
                    lambda payload, scene, user_id, group_id, message_id, session_id:
                    complete_air_submission(missing_bridge_holder['bridge'], payload, scene, user_id, group_id, message_id, session_id)
                ),
                group_reply_sender=group_reply_sender,
            )
            missing_bridge_holder['bridge'] = missing_action_bridge
            event = {'group_id': '111840729', 'user_id': 'u29', 'flag': 'f29', 'comment': 'V团 RetryPlayer'}
            first = review_module.handle_group_add_request(event, audit=audit, framework=missing_action_bridge)
            assert first['status'] == 'failed'
            stored = review_module._load_json(review_module.PROCESSED_PATH, {})
            assert stored['f29']['status'] == 'failed'
            assert stored['f29']['action_failure_reason'] == 'framework_bridge_unavailable'
            assert not client.approves and not client.rejects

            retry = review_module.handle_group_add_request(event, audit=audit, framework=framework)
            assert retry['status'] == 'approved'
            assert client.approves and client.approves[-1]['flag'] == 'f29'

        def t30():
            from alyx_interaction_runtime.app import framework_bridge as app_bridge
            calls = []
            class SelectedClient:
                def delete_msg(self, *_args, **_kwargs): raise AssertionError('normal recalls must use an AIR action')
            action_calls = []
            class Runtime:
                client = SelectedClient()
                def perform_action(self, action, **payload):
                    action_calls.append((action, dict(payload)))
                    assert action == 'delete_message'
                    calls.append(('selected-action', payload['message_id']))
                    return {'ok': True, 'status_code': 200}
            class QQBot:
                def delete_msg(self, message_id, *, group_id, user_id):
                    calls.append(('qqbot', message_id, group_id, user_id)); return {'ok': True, 'status_code': 200}
            class Snow:
                def delete_msg(self, message_id):
                    calls.append(('snowluma', message_id)); return {'ok': True, 'status_code': 200}
            original_transport, original_runtime = app_bridge.message_transport, app_bridge.active_qq_adapter_runtime
            try:
                app_bridge.active_qq_adapter_runtime = lambda: Runtime()
                app_bridge.message_transport = lambda group_id, *, is_group, snowluma_client: ('qqbot', QQBot()) if group_id == 'g-qqbot' else ('snowluma', Snow())
                assert app_bridge._delete_message('m1', 'g-qqbot', 'u1')['ok'] is True
                assert app_bridge._delete_message('m2', 'g-snowluma', 'u2')['ok'] is True
            finally:
                app_bridge.message_transport, app_bridge.active_qq_adapter_runtime = original_transport, original_runtime
            assert calls == [('qqbot', 'm1', 'g-qqbot', 'u1'), ('selected-action', 'm2')]
            assert action_calls == [('delete_message', {'message_id': 'm2'})]

        def t31():
            from plugins.join_workflows.plugin import JOIN_WORKFLOWS_OUTPUT_GUARD_OPERATION, JoinWorkflowsPlugin

            completion = {
                'plugin': 'join_workflows',
                'operation': 'join_request_review.complete.v1',
                'group_id': '111840729',
                'user_id': 'u31',
                'flag': 'f31',
                'comment': 'V团',
                'parsed': m.parse_join_request_comment('V团'),
                'wotb': {'attempted': True, 'success': False, 'managed_clan': False, 'error': 'not_found'},
                'candidates': [],
                'is_core_strict_group': True,
            }
            m._save_json(m.PROCESSED_PATH, {'f31': {
                'group_id': '111840729', 'user_id': 'u31', 'status': 'pending_model', 'task_id': 'air-f31',
            }})
            plugin = JoinWorkflowsPlugin(services=PluginServices(framework=framework))
            state = {
                'reply': json.dumps({
                    'suggested_decision': 'manual_review', 'confidence': 0.9,
                    'parsed': {'division_hint': 'V团', 'game_id': ''},
                    'risk_flags': ['missing_game_id'], 'reason': 'need review', 'recommended_card': '',
                }, ensure_ascii=False),
                'metadata': {}, 'audit_events': [], 'media': [], 'delivery_effects': [],
            }
            result = plugin.on_message(PluginContext(content='', extras={
                '_alyx_internal_operation': JOIN_WORKFLOWS_OUTPUT_GUARD_OPERATION,
                '_alyx_internal_payload': {'state': state, 'context': {
                    'task_type': 'join_request_review',
                    'turn_context': {'plugin_completion': completion},
                }},
            })).to_legacy()
            final_state = result['decision']['state']
            assert final_state['reply'] == ''
            assert final_state['metadata']['air_output_disposition'] == 'handled'
            assert final_state['audit_events'][-1]['event_type'] == 'join_review_output_completed'
            assert m.processed_status('f31') == 'manual_review'

        tests = [('t1', t1), ('t2', t2), ('t3', t3), ('t4', t4), ('t5', t5), ('t6', t6), ('t7', t7), ('t8', t8), ('t9', t9), ('t10', t10), ('t11', t11), ('t12', t12), ('t13', t13), ('t14', t14), ('t15', t15), ('t16', t16), ('t17', t17), ('t18', t18), ('t19', t19), ('t20', t20), ('t21', t21), ('t22', t22), ('t23', t23), ('t24', t24), ('t25', t25), ('t26', t26), ('t27', t27), ('t28', t28), ('t29', t29), ('t30', t30), ('t31', t31)]
        for n, fn in tests:
            test_case(n, fn)

        out['core_group_strict_cases_passed'] = all(x not in [f['name'] for f in out['failed_tests']] for x in ['t1', 't2', 't3'])
        out['non_core_assisted_cases_passed'] = all(x not in [f['name'] for f in out['failed_tests']] for x in ['t4', 't5', 't8'])
        out['qqma_invalid_json_handled'] = ('t6' not in [f['name'] for f in out['failed_tests']])
        out['qqma_failure_handled'] = ('t7' not in [f['name'] for f in out['failed_tests']])

    m = review_module
    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
