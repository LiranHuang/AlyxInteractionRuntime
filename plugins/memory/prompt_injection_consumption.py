"""Memory plugin ownership of prompt-injection consumption markers."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from qq_agent_service.app.config_service import get_qqmanager_memory_root
from plugins.memory.group_recent_context import (
    get_group_recent_context,
    mark_group_recent_context_prompt_injected,
)
from plugins.memory.user_recent_context import (
    get_user_recent_context,
    mark_user_recent_context_prompt_injected,
)


_SOURCES = ('user_recent_context', 'group_recent_context')


def mark_l1_prompt_injected_everywhere(
    *,
    user_id: str,
    group_id: str,
    injected_ids: dict[str, Any] | None = None,
    injected_refs: dict[str, Any] | None = None,
) -> dict[str, int]:
    """Consume every persisted copy of each L1 row that reached a prompt."""
    user_targets: dict[str, list[Any]] = defaultdict(list)
    group_targets: dict[str, list[Any]] = defaultdict(list)

    for target_map in (injected_ids, injected_refs):
        if not isinstance(target_map, dict):
            continue
        for source in _SOURCES:
            targets = target_map.get(source)
            if not isinstance(targets, list):
                continue
            for raw in targets:
                if isinstance(raw, dict):
                    target_user_id = str(raw.get('user_id') or '').strip()
                    target_group_id = str(raw.get('group_id') or '').strip()
                    if target_user_id:
                        user_targets[target_user_id].append(raw)
                    elif source == 'user_recent_context' and str(user_id or '').strip():
                        user_targets[str(user_id).strip()].append(raw)
                    if target_group_id:
                        group_targets[target_group_id].append(raw)
                    elif source == 'group_recent_context' and str(group_id or '').strip():
                        group_targets[str(group_id).strip()].append(raw)
                    continue

                if source == 'user_recent_context' and str(user_id or '').strip():
                    user_targets[str(user_id).strip()].append(raw)
                elif source == 'group_recent_context' and str(group_id or '').strip():
                    group_targets[str(group_id).strip()].append(raw)

    user_marked = 0
    group_marked = 0
    for target_user_id, targets in user_targets.items():
        result = mark_user_recent_context_prompt_injected(target_user_id, targets)
        user_marked += int(result.get('marked') or 0)
    for target_group_id, targets in group_targets.items():
        result = mark_group_recent_context_prompt_injected(target_group_id, targets)
        group_marked += int(result.get('marked') or 0)
    return {'user': user_marked, 'group': group_marked}


def mark_front_prompt_packet_injected(*, user_id: str, group_id: str, packet: dict[str, Any]) -> dict[str, int]:
    """Consume the L1 rows carried by one canonical front-prompt packet."""
    front_prompt = packet.get('front_prompt') if isinstance(packet, dict) else {}
    front_prompt = front_prompt if isinstance(front_prompt, dict) else {}
    return mark_l1_prompt_injected_everywhere(
        user_id=user_id,
        group_id=group_id,
        injected_ids=front_prompt.get('l1_injected_message_ids'),
        injected_refs=front_prompt.get('l1_injected_message_refs'),
    )


def reconcile_l1_prompt_injected_copies() -> dict[str, int]:
    """Propagate historical consumption markers across user/group copies."""
    root = get_qqmanager_memory_root()
    user_refs: list[dict[str, Any]] = []
    group_refs: list[dict[str, Any]] = []
    for path in sorted((root / 'user_recent_context').glob('*.md')):
        for item in get_user_recent_context(path.stem, limit=10_000).get('entries') or []:
            if isinstance(item, dict) and item.get('qqma_prompt_injected_at'):
                user_refs.append(item)
    for path in sorted((root / 'group_recent_context').glob('*.md')):
        for item in get_group_recent_context(path.stem, limit=10_000).get('entries') or []:
            if isinstance(item, dict) and item.get('qqma_prompt_injected_at'):
                group_refs.append(item)
    marked = mark_l1_prompt_injected_everywhere(
        user_id='',
        group_id='',
        injected_refs={
            'user_recent_context': user_refs,
            'group_recent_context': group_refs,
        },
    )
    return {
        'user_refs': len(user_refs),
        'group_refs': len(group_refs),
        'user_marked': marked['user'],
        'group_marked': marked['group'],
    }
