#!/usr/bin/env python3
"""Persistent text -> QQMA proposal -> promotion -> single prompt injection checks."""
from pathlib import Path
import tempfile
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugins.meme_learning import runtime as ml
from alyx_interaction_runtime.app.reply_normalizer import normalize_model_reply_with_metadata


def test_text_lifecycle() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        model_response = {'reply': '收到', 'canonical_safety_verdict': 'allow', 'meme_learning': {'decision': 'LEARN', 'private_model_note': 'drop', 'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': '这波属于经典反转', 'usage_context': '事情出乎预期时的轻量调侃', 'safety_classification': 'safe', 'private': 'drop'}]}}
        proposal = normalize_model_reply_with_metadata(model_response)['metadata']
        assert proposal['canonical_safety_verdict'] == 'allow'
        cleaned = ml.normalize_proposal(proposal['meme_learning'])
        assert 'private_model_note' not in cleaned
        assert 'private' not in cleaned['proposals'][0]
        assert ml.normalize_proposal({'proposals': [{'kind': 'hot_meme'}]})['proposals'] == []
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
        assert ml.observe_qqma_metadata({'canonical_safety_verdict': 'allow', 'meme_learning': {'decision': 'NO_LEARN'}}, group_id='g', user_id='u', message_id='n1', text='普通文本', state_dir=tmp)['written'] is False
        assert ml.observe_qqma_metadata({'canonical_safety_verdict': 'allow', 'meme_learning': {'proposals': [{'kind': 'speech_style', 'decision': 'LEARN', 'expression_rule': '危险', 'usage_context': '个人资料', 'safety_classification': 'privacy'}]}}, group_id='g', user_id='u', message_id='n2', text='普通文本', state_dir=tmp)['written'] is False
        assert ml.observe_qqma_metadata({'canonical_safety_verdict': 'allow', 'meme_learning': {'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': '图', 'usage_context': '图片梗', 'safety_classification': 'safe'}]}}, group_id='g', user_id='u', message_id='n3', text='[图片]', state_dir=tmp)['written'] is False
        assert ml.observe_qqma_metadata({'canonical_safety_verdict': 'allow', 'meme_learning': {'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': '抽象表达', 'usage_context': 'y', 'safety_classification': 'safe'}]}}, group_id='', user_id='u', message_id='n4', text='text', state_dir=tmp)['written'] is False
        assert ml.observe_qqma_metadata({'canonical_safety_verdict': 'allow', 'meme_learning': {'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': '抽象表达', 'usage_context': 'y', 'safety_classification': 'safe'}]}}, group_id='g', user_id='u', message_id='dup', text='text', state_dir=tmp)['written'] is True
        assert ml.observe_qqma_metadata({'canonical_safety_verdict': 'allow', 'meme_learning': {'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': '抽象表达', 'usage_context': 'y', 'safety_classification': 'safe'}]}}, group_id='g', user_id='u', message_id='dup', text='text', state_dir=tmp)['duplicate'] is True


def test_canonical_safety_and_abstractness_guards() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        def proposal(rule: str, *, verdict='allow', source='普通原消息', user='u', message='m'):
            model_response = {'reply': '收到', 'canonical_safety_verdict': verdict, 'meme_learning': {'proposals': [{'kind': 'hot_meme', 'decision': 'LEARN', 'expression_rule': rule, 'usage_context': '抽象语气', 'safety_classification': 'safe'}]}}
            metadata = normalize_model_reply_with_metadata(model_response)['metadata']
            return ml.observe_qqma_metadata(metadata, group_id='g', user_id=user, message_id=message, text=source, state_dir=tmp)
        assert proposal('普通原消息', message='equal')['written'] is False
        assert proposal('你去死！', source='你去死', message='punct')['written'] is False
        assert proposal('身份证 11010519491231002X', source='身份证号码 11010519491231002X', message='id')['written'] is False
        assert proposal('抽象表达', source='攻击描述', verdict='hate', message='moderated')['written'] is False
        assert proposal('轻量反转语气', source='天气不错', user='u1', message='safe1')['written'] is True
        assert proposal('轻量反转语气', source='今天下雨', user='u2', message='safe2')['written'] is True
        assert ml._candidates(tmp)[0]['status'] == 'candidate'  # distinct users do not bypass QQMA scoring


if __name__ == '__main__':
    test_text_lifecycle(); test_negative_and_idempotent_inputs_do_not_write(); test_canonical_safety_and_abstractness_guards(); print('OK: text meme learning verified')
