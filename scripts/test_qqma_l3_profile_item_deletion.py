from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as l3


def _source(item_id: str, content: str) -> l3.L2SourceItem:
    return l3.L2SourceItem(
        id=item_id,
        content=content,
        subject_user_id='534612161',
        group_id='469117293',
        scope='group',
        confidence=0.99,
        source_type='l2_summarizer',
        source_ids=[f'source-{item_id}'],
        created_at='2026-08-12T00:00:00+02:00',
        last_seen_at='2026-08-12T00:00:00+02:00',
        quality_flags=['llm_summarizer'],
        metadata={},
    )


def main() -> None:
    deleted_text = '常用称呼是 LeonYellow，群内也会被叫作 M团长。'
    items = [
        _source('l2_alias', 'LeonYellow喜欢Alyx讲故事。'),
        _source('l2_progress', 'LeonYellow要求x/7表示个人任务进度。'),
    ]
    extracted = {
        'identity': [
            {
                'text': deleted_text,
                'confidence': 0.99,
                'evidence_l2_ids': ['l2_alias', 'l2_progress'],
            }
        ],
        'preferences': [
            {
                'text': '喜欢 Alyx 讲故事。',
                'confidence': 0.95,
                'evidence_l2_ids': ['l2_alias'],
            }
        ],
        'boundaries': [],
        'relationships': [],
        'stable_facts': [],
        'conflicts': [],
    }

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        profile, accepted, rejected, returned = l3._build_profile_document(
            user_id='534612161',
            items=items,
            extracted=extracted,
            mode='llm',
            source_db=root / 'l2.sqlite3',
            max_profile_items_per_section=8,
        )
        assert (accepted, rejected, returned) == (2, 0, 2)
        profile_root = root / 'user_profile_v2'
        profile_root.mkdir()
        profile_path = profile_root / '534612161.json'
        profile_path.write_text(json.dumps(profile, ensure_ascii=False), encoding='utf-8')

        result = l3.delete_l3_profile_item(
            user_id='534612161',
            item_id=profile['identity'][0]['id'],
            profile_root=profile_root,
            kg_path=root / 'l3.sqlite3',
        )
        assert result['ok'] is True
        deleted_profile = json.loads(profile_path.read_text(encoding='utf-8'))
        assert deleted_profile['identity'] == []
        assert deleted_text not in json.dumps(deleted_profile, ensure_ascii=False)
        assert len(deleted_profile[l3.PROFILE_ITEM_DELETIONS_KEY]) == 1
        assert deleted_profile['preferences'][0]['text'] == '喜欢 Alyx 讲故事。'

        rebuilt, accepted, rejected, returned = l3._build_profile_document(
            user_id='534612161',
            items=items,
            extracted=extracted,
            mode='llm',
            source_db=root / 'l2.sqlite3',
            max_profile_items_per_section=8,
            existing_profile=deleted_profile,
        )
        assert (accepted, rejected, returned) == (1, 1, 2)
        assert rebuilt['identity'] == []
        assert rebuilt['preferences'][0]['text'] == '喜欢 Alyx 讲故事。'
        assert len(rebuilt[l3.PROFILE_ITEM_DELETIONS_KEY]) == 1
        assert deleted_text not in json.dumps(rebuilt, ensure_ascii=False)

    print(json.dumps({'ok': True}, ensure_ascii=False))


if __name__ == '__main__':
    main()
