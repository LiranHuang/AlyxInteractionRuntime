#!/usr/bin/env python3
"""Persistent text -> QQMA proposal -> promotion -> single prompt injection checks."""
from pathlib import Path
import tempfile
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugins.meme_learning import runtime as ml


def test_text_lifecycle() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        proposal = {'meme_learning': {'decision': 'LEARN', 'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': '这波属于经典反转', 'usage_context': '事情出乎预期时的轻量调侃', 'safety_classification': 'safe'}]}}
        for idx in range(1, 4):
            ret = ml.observe_qqma_metadata(proposal, group_id='g', user_id=f'u{idx}', message_id=f'm{idx}', text='普通群聊文本', state_dir=tmp)
            assert ret['written'] is True
        candidates = ml._candidates(tmp)
        assert candidates[0]['status'] == 'promoted'
        persona = Path(tmp, 'PERSONA_MEMES.md').read_text(encoding='utf-8')
        assert '这波属于经典反转' in persona
        assert '图片' not in persona
        assert ml.prompt_context(tmp).count('【群聊可复用表达风格与热梗】') == 1


def test_negative_and_idempotent_inputs_do_not_write() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        assert ml.observe_qqma_metadata({'meme_learning': {'decision': 'NO_LEARN'}}, group_id='g', user_id='u', message_id='n1', text='普通文本', state_dir=tmp)['written'] is False
        assert ml.observe_qqma_metadata({'meme_learning': {'proposals': [{'kind': 'speech_style', 'decision': 'LEARN', 'expression_rule': '危险', 'usage_context': '个人资料', 'safety_classification': 'privacy'}]}}, group_id='g', user_id='u', message_id='n2', text='普通文本', state_dir=tmp)['written'] is False
        assert ml.observe_qqma_metadata({'meme_learning': {'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': '图', 'usage_context': '图片梗', 'safety_classification': 'safe'}]}}, group_id='g', user_id='u', message_id='n3', text='[图片]', state_dir=tmp)['written'] is False
        assert ml.observe_qqma_metadata({'meme_learning': {'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': 'x', 'usage_context': 'y', 'safety_classification': 'safe'}]}}, group_id='', user_id='u', message_id='n4', text='text', state_dir=tmp)['written'] is False
        assert ml.observe_qqma_metadata({'meme_learning': {'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': 'x', 'usage_context': 'y', 'safety_classification': 'safe'}]}}, group_id='g', user_id='u', message_id='dup', text='text', state_dir=tmp)['written'] is True
        assert ml.observe_qqma_metadata({'meme_learning': {'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': 'x', 'usage_context': 'y', 'safety_classification': 'safe'}]}}, group_id='g', user_id='u', message_id='dup', text='text', state_dir=tmp)['duplicate'] is True


if __name__ == '__main__':
    test_text_lifecycle(); test_negative_and_idempotent_inputs_do_not_write(); print('OK: text meme learning verified')
