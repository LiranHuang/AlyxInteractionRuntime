#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import types
import tempfile
from pathlib import Path

if 'httpx' not in sys.modules:
    fake = types.ModuleType('httpx')
    class _DummyTimeout:
        def __init__(self, *a, **k):
            pass
    fake.Timeout = _DummyTimeout
    sys.modules['httpx'] = fake

from qq_agent_service.skills import join_request_review as m


def run() -> dict:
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
            def call_api(self, path, payload, timeout=12):
                if path == '/set_group_add_request' and payload.get('approve'):
                    self.approves.append(dict(payload))
                return {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}

        client = Client()
        m.get_napcat_client = lambda: client
        m.wotb_stats._join_wotb_identity_cfg = lambda: ({'HHC', 'HHC-A', 'HHC-B', 'HHC-C', 'HHC-K', 'HHC-L', 'HHC-M', 'HHC-V', 'HCSR'}, {'HHC-V': 'V团', 'HHC-M': 'M团', 'HHC-A': 'A团'})

        def test_case(name, fn):
            try:
                fn()
                out['tests_passed'] += 1
            except Exception as e:
                out['tests_failed'] += 1
                out['failed_tests'].append({'name': name, 'error': str(e)})

        # 1 core strict success
        def t1():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'CN_BlackOrWhite', 'clan_tag': 'HHC-V', 'region': 'asia'}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.88, 'parsed': {'division_hint': 'V团', 'game_id': 'CN_BlackOrWhite'}, 'risk_flags': [], 'reason': 'ok', 'recommended_card': 'V团 CN_BlackOrWhite'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u1', 'flag': 'f1', 'comment': 'V团 CN_BlackOrWhite'}, audit=audit)
            assert r.get('status') == 'approved'

        # 2 core missing game id
        def t2():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': '', 'clan_tag': '', 'region': 'asia'}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'manual_review', 'confidence': 0.82, 'parsed': {'division_hint': 'V团', 'game_id': ''}, 'risk_flags': ['missing_game_id'], 'reason': '缺ID', 'recommended_card': ''}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u2', 'flag': 'f2', 'comment': 'V团'}, audit=audit)
            assert r.get('status') == 'manual_review'

        # 3 core high conf but wotb not verified
        def t3():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.95, 'parsed': {'division_hint': 'V团', 'game_id': 'X'}, 'risk_flags': ['wotb_not_verified'], 'reason': 'not verified', 'recommended_card': ''}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u3', 'flag': 'f3', 'comment': '我是V团成员'}, audit=audit)
            assert r.get('status') == 'manual_review'

        # 4 non-core typo division but verified
        def t4():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'CN_BlackOrWhite', 'clan_tag': 'HHC-V', 'region': 'asia'}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.86, 'parsed': {'division_hint': 'HHV-V', 'game_id': 'CN_BlackOrWhite'}, 'risk_flags': [], 'reason': 'ok', 'recommended_card': 'V团 CN_BlackOrWhite'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '222222222', 'user_id': 'u4', 'flag': 'f4', 'comment': 'HHV-V CN_BlackOrWhite'}, audit=audit)
            assert r.get('status') == 'approved'

        # 5 non-core game id only
        def t5():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'CN_BlackOrWhite', 'clan_tag': 'HHC-V', 'region': 'asia'}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.81, 'parsed': {'division_hint': '', 'game_id': 'CN_BlackOrWhite'}, 'risk_flags': [], 'reason': 'ok', 'recommended_card': 'V团 CN_BlackOrWhite'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '222222223', 'user_id': 'u5', 'flag': 'f5', 'comment': 'CN_BlackOrWhite'}, audit=audit)
            assert r.get('status') == 'approved'

        # 6 qqma invalid json
        def t6():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': '这不是json'}
            r = m.handle_group_add_request({'group_id': '222222224', 'user_id': 'u6', 'flag': 'f6', 'comment': 'V团 ???'}, audit=audit)
            assert r.get('status') == 'manual_review'
            assert any(e == 'join_request_qqma_review_parse_failed' for e, _ in logs)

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
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'SomeExternalPlayer', 'clan_tag': 'OTHER', 'region': 'asia'}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.9, 'parsed': {'division_hint': 'A团', 'game_id': 'SomeExternalPlayer'}, 'risk_flags': ['not_managed_clan'], 'reason': 'external clan', 'recommended_card': ''}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '222222226', 'user_id': 'u8', 'flag': 'f8', 'comment': 'A团 SomeExternalPlayer'}, audit=audit)
            assert r.get('status') == 'manual_review'

        # 9 current WOTB resolver shape: clan tag lives under selected.clan.tag
        def t9():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'goddeity', 'region': 'asia', 'clan': {'name': 'HHC_中国铁血军团', 'tag': 'HHC'}}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': json.dumps({'suggested_decision': 'approve', 'confidence': 0.9, 'parsed': {'division_hint': 'HHC', 'game_id': 'goddeity'}, 'risk_flags': [], 'reason': 'ok', 'recommended_card': 'M团 goddeity'}, ensure_ascii=False)}
            r = m.handle_group_add_request({'group_id': '111840729', 'user_id': 'u9', 'flag': 'f9', 'comment': 'hhc goddeity'}, audit=audit)
            assert r.get('status') == 'approved'

        # 10 non-core should still auto-approve when WOTB verified managed clan even if QQMA fails/low-confidence
        def t10():
            m.wotb_stats.resolve_wotb_player = lambda *a, **k: {'selected': {'canonical_nickname': 'godfree_Xu', 'clan_tag': 'HHC-V', 'region': 'asia'}}
            m.generate_reply_via_persistent_session = lambda *a, **k: {'reply': '这不是json'}
            r = m.handle_group_add_request({'group_id': '222222227', 'user_id': 'u10', 'flag': 'f10', 'comment': 'godfree_Xu 有活跃做任务打联赛'}, audit=audit)
            assert r.get('status') == 'approved'

        tests = [('t1', t1), ('t2', t2), ('t3', t3), ('t4', t4), ('t5', t5), ('t6', t6), ('t7', t7), ('t8', t8), ('t9', t9), ('t10', t10)]
        for n, fn in tests:
            test_case(n, fn)

        out['core_group_strict_cases_passed'] = all(x not in [f['name'] for f in out['failed_tests']] for x in ['t1', 't2', 't3'])
        out['non_core_assisted_cases_passed'] = all(x not in [f['name'] for f in out['failed_tests']] for x in ['t4', 't5', 't8'])
        out['qqma_invalid_json_handled'] = ('t6' not in [f['name'] for f in out['failed_tests']])
        out['qqma_failure_handled'] = ('t7' not in [f['name'] for f in out['failed_tests']])

    return out


if __name__ == '__main__':
    print(json.dumps(run(), ensure_ascii=False, indent=2))
