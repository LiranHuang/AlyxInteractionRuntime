#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path


def test_scene_slot_state_machine_has_one_prompt_owner() -> None:
    workspace = Path(__file__).resolve().parents[2]
    contract = (workspace / 'QQManagerAgent' / 'AGENTS.md').read_text(encoding='utf-8')
    scene_rules = [line for line in contract.splitlines() if line.startswith('- `scene`:')]

    assert len(scene_rules) == 1, 'scene slot policy must have exactly one prompt owner'
    rule = scene_rules[0]
    for required in (
        'continuation, refinement, or correction of a stored scene',
        'append to the next contiguous empty slot and never overwrite an occupied slot',
        'explicit end of a stored scene',
        'when all 3 slots are occupied',
        'emit confidence below 0.75 so storage remains unchanged',
    ):
        assert required in rule
    assert 'choose the slot to replace, use slot 1 for the first scene' not in contract
    assert 'automatic L1 slot guessing' in (
        workspace / 'QQManagerAgent' / 'docs' / 'qqma_memory_system_v2_guidance.md'
    ).read_text(encoding='utf-8')


if __name__ == '__main__':
    test_scene_slot_state_machine_has_one_prompt_owner()
    print('PASS: QQMA scene slot contract state machine')
