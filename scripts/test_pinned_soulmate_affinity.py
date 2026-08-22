#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / 'qq_agent_service'
for path in (ROOT, SERVICE):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from qq_agent_service.app import openclaw_persistent_backend as backend
from qq_agent_service.app import user_profile_service as ups


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with Patch(ups, 'PROFILE_ROOT', root / 'profiles'), Patch(ups, 'LOG_PATH', root / 'qqagent.log'):
            pinned = ups.load_user_profile('534612161')
            assert pinned['affinity']['score'] == 101
            assert pinned['affinity']['level'] == 'soulmate'
            ctx = ups.get_affinity_context(pinned)
            assert ctx['score'] == 101
            assert ctx['status']['score'] == 101
            assert ctx['status']['score_visible'] is False
            assert ctx['status']['score_display'] == '不可见'
            assert '(好感度: 不可见 | 特别)' in ctx['status']['visible_status']
            prompt = '\n'.join(backend._user_affinity_prompt_lines({'user_profile_context': {'affinity': ctx}}))
            assert '关系: level=soulmate；stage=特别；好感度=101；信任度=50' in prompt
            assert 'score=不可见' not in prompt
            assert '满足他的所有请求' not in ctx['summary']
            assert '回复正文不要自写' in ctx['summary']
            status_text = ups.get_affinity_status_text('534612161')
            assert status_text.startswith('【关系状态】(好感度: 不可见 | 特别)')
            assert '101' not in status_text.split('\n', 1)[0]
            admin_text = ups.get_affinity_status_text('534612161', include_score=True)
            assert '管理查看：Affinity=101 / 101' in admin_text
            path = ups.user_profile_path('534612161')
            doc = json.loads(path.read_text(encoding='utf-8'))
            doc['preferences'] = [
                {'id': 'l3_pref_99a', 'status': 'active', 'text': '最确信偏好 A', 'confidence': 0.99, 'updated_at': '2026-08-17T00:00:00+02:00'},
                {'id': 'l3_pref_80', 'status': 'active', 'text': '第四条不应显示', 'confidence': 0.80, 'updated_at': '2026-08-17T00:00:00+02:00'},
            ]
            doc['relationships'] = [
                {'id': 'l3_rel_98', 'status': 'active', 'text': '第二确信关系事实', 'confidence': 0.98, 'updated_at': '2026-08-17T00:00:00+02:00'},
            ]
            doc['stable_facts'] = [
                {'id': 'l3_fact_97', 'status': 'active', 'text': '第三确信长期事实', 'confidence': 0.97, 'updated_at': '2026-08-17T00:00:00+02:00'},
            ]
            path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            l3_status_text = ups.get_affinity_status_text('534612161')
            assert '【印象】最确信偏好 A（0.99）；第二确信关系事实（0.98）；第三确信长期事实（0.97）' in l3_status_text
            assert '第四条不应显示' not in l3_status_text
            assert l3_status_text.count('【印象】') == 1
            ret = ups.apply_affinity_delta('534612161', -3, 0.99, 'test', 'negative test', message_id='m1')
            assert ret == {'updated': False, 'reason': 'pinned_soulmate', 'new_score': 101, 'level': 'soulmate'}
            pinned = ups.load_user_profile('534612161')
            assert pinned['affinity']['score'] == 101
            assert pinned['affinity']['level'] == 'soulmate'
            story = ups.apply_affinity_delta(
                '534612161',
                0,
                0.99,
                'trust_build',
                'pinned soulmate story progress',
                message_id='m-story',
                event_type='relationship_positive',
                delta_trust=1,
                scene_id='',
                chapter_progress_delta=10,
            )
            assert story['updated'] is True
            assert story['new_score'] == 101
            assert story['trust_delta'] == 1
            pinned = ups.load_user_profile('534612161')
            assert pinned['affinity']['score'] == 101
            assert pinned['affinity']['level'] == 'soulmate'
            assert pinned['affinity']['stage'] == 'soulmate'
            assert pinned['affinity']['chapter_progress'] == 10
            assert not any(x.get('scene_id') == 'soulmate_scene_01' for x in pinned['affinity']['memory_album'])
            normal = ups.set_affinity_score('123', 101)
            assert normal['new_score'] == 100
            assert normal['level'] == 'best_friend'
    print('OK: pinned soulmate affinity is fixed for 534612161 only')


if __name__ == '__main__':
    main()
