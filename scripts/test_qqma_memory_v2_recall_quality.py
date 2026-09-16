from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qq_agent_service.app.qqma_memory_v2 import recall_l2_memory as l2
from qq_agent_service.app.qqma_memory_v2 import recall_l3_user_profile as l3
from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import _fair_allocate_recall_candidates


def main() -> None:
    # Cross-user facts remain eligible; current subject gets only a calibrated
    # ranking bonus, not an isolation filter.
    context = {'uid': 'u1', 'resolved_subject_user_ids': []}
    own = {'subject_user_id': 'u1'}
    peer = {'subject_user_id': 'u2'}
    assert l2._scope_priority(own, context) > l2._scope_priority(peer, context)
    assert l2._scope_priority(peer, context) == 0.0

    l2_items = [{'id': f'l2-{i}', 'score': .9 - i * .01} for i in range(6)]
    l3_items = [{'id': f'l3-{i}', 'score': .7 - i * .01} for i in range(4)]
    selected_l2, selected_l3 = _fair_allocate_recall_candidates(l2_items, l3_items, total=6)
    assert len(selected_l2) + len(selected_l3) == 6
    assert len(selected_l2) >= 2 and len(selected_l3) >= 2

    assert l2._apply_semantic_abstention([{'score': .48}, {'score': .47}]) == []
    assert l2._apply_semantic_abstention([{'score': .48}, {'score': .40}])
    assert l3._apply_semantic_abstention([{'score': .48}, {'score': .47}]) == []


if __name__ == '__main__':
    main()
