from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_l1_is_not_exposed_to_arsenal_or_plugin_service() -> None:
    sdk = (ROOT / 'alyx_plugin_sdk' / 'memory.py').read_text(encoding='utf-8')
    service = (ROOT / 'plugins' / 'memory' / 'service.py').read_text(encoding='utf-8')
    dispatcher = (ROOT / 'plugins' / 'arsenal' / 'qqma_recharge_dispatcher.py').read_text(encoding='utf-8')
    tool_runtime = (ROOT / 'plugins' / 'arsenal' / 'qqma_recharge_tool_runtime.py').read_text(encoding='utf-8')
    assembler = (ROOT / 'plugins' / 'memory' / 'assemble_qqma_memory_prompt.py').read_text(encoding='utf-8')

    forbidden = (
        'assemble_unread_instruction_prompt',
        'consume_instruction_prompt',
        'mark_l1_prompt_injected',
        'temporary_memory_prompt',
        '_unread_instruction_memory_packet',
        '_attach_unread_instruction_temporary_memory',
    )
    for source in (sdk, service, dispatcher, tool_runtime):
        assert all(name not in source for name in forbidden)
    assert 'assemble_unread_instruction_temporary_memory_prompt' not in assembler


if __name__ == '__main__':
    test_l1_is_not_exposed_to_arsenal_or_plugin_service()
    print('OK: L1 remains internal to memory')
