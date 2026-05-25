from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from qq_agent_service.app import user_profile_service as ups
from qq_agent_service.skills import non_at_group_commands


def _ctx(user_id: str = 'u-affinity') -> dict:
    return {'scene': 'group', 'user_id': user_id, 'group_id': 'g-affinity', 'message_segments': []}


class PatchProfiles:
    def __init__(self, root: Path):
        self.root = root
        self.old_root = ups.PROFILE_ROOT
        self.old_log = ups.LOG_PATH

    def __enter__(self):
        ups.PROFILE_ROOT = self.root / 'profiles'
        ups.LOG_PATH = self.root / 'qqagent.log'

    def __exit__(self, *args):
        ups.PROFILE_ROOT = self.old_root
        ups.LOG_PATH = self.old_log


def main() -> None:
    with TemporaryDirectory() as td:
        with PatchProfiles(Path(td)):
            ret = ups.apply_affinity_delta(
                'u-affinity',
                delta=2,
                delta_affinity=2,
                delta_trust=1,
                reason_tag='gift_feed',
                confidence=0.9,
                reason='测试关键互动',
                event_type='relationship_positive',
                scene_id='test_scene',
                branch_flag='test_branch',
                chapter_progress=8,
                message_id='m-affinity-1',
            )
            assert ret['updated'] is True

            status = non_at_group_commands.route('我的好感度', _ctx())
            assert status and status['handled'] is True
            assert status['non_at_handler'] == 'affinity_self_service'
            assert status['mention_sender'] is True
            assert '关系：' in status['reply']
            assert '好感度 52' in status['reply']
            assert '下一步线索：' in status['reply']
            assert status['source'] == 'affinity_self_service_non_at'

            album = non_at_group_commands.route('我的回忆册', _ctx())
            assert album and album['handled'] is True
            assert album['non_at_handler'] == 'affinity_self_service'
            assert '【回忆册】' in album['reply']
            assert '测试场景' in album['reply']
            assert '稀有' in album['reply']
            assert '未解锁回忆线索：' in album['reply']

            settlement = non_at_group_commands.route('本周结算', _ctx())
            assert settlement and settlement['handled'] is True
            assert settlement['non_at_handler'] == 'affinity_self_service'
            assert '【本周章节结算】' in settlement['reply']
            assert '关系变化：好感 +2 / 信任 +1' in settlement['reply']
            assert '关键节点：测试场景' in settlement['reply']
            assert '下周目标：' in settlement['reply']
            assert '下一步线索：' in settlement['reply']

            assert non_at_group_commands.route('今天好像心情不错', _ctx()) is None
            assert non_at_group_commands.route('查看别人好感度', _ctx()) is None

    print('OK: affinity non-at routing verified')


if __name__ == '__main__':
    main()
