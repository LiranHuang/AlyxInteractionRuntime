from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from app.qqma_delivery_projection import runtime_from_events
from qq_agent_service.app.knowledge_base_tools import read_static_knowledge, search_static_knowledge
from qq_agent_service.app.openclaw_persistent_backend import _sanitize_manager_tool_observation


ROOT = Path(__file__).resolve().parents[1]
RETIRED_IDENTIFIERS = tuple('_'.join(parts) for parts in (('knowledge', 'base', 'search'), ('knowledge', 'base', 'read')))
ACTIVE_SOURCES = (
    ROOT / 'qq_agent_service' / 'node_helpers' / 'openclaw_gateway_worker.js',
    ROOT / 'qq_agent_service' / 'app' / 'openclaw_persistent_backend.py',
    ROOT / 'app' / 'main.py',
    ROOT / 'qq_agent_service' / 'app' / 'knowledge_base_tools.py',
    ROOT / 'qq_agent_service' / 'app' / 'manager_core.py',
)


def test_retired_openclaw_knowledge_tool_identifiers_are_absent_from_active_runtime() -> None:
    for path in ACTIVE_SOURCES:
        text = path.read_text(encoding='utf-8')
        assert all(identifier not in text for identifier in RETIRED_IDENTIFIERS), path


def test_static_knowledge_interface_is_explicitly_not_an_openclaw_tool() -> None:
    assert callable(search_static_knowledge)
    assert callable(read_static_knowledge)
    module = sys.modules[search_static_knowledge.__module__]
    assert all(not hasattr(module, identifier) for identifier in RETIRED_IDENTIFIERS)


def test_generic_observation_survives_without_retired_tool_fields() -> None:
    observation = _sanitize_manager_tool_observation({
        'memory_search_called': True,
        'memory_get_called': False,
        'memory_hit': True,
        'knowledge_hit': True,
        'tool_names': ['web_search', 'custom_current_tool'],
        'tool_call_count': 2,
        'knowledge_sources': ['knowledge_base/legion/rules.md'],
        'tool_arguments': [{'tool_name': 'web_search', 'args': {'source': 'knowledge_base/legion/rules.md'}}],
        'execution_trace_present': True,
        'tool_summary_present': True,
        'system_tools_visible': True,
    })
    assert observation['tool_names'] == ['web_search', 'custom_current_tool']
    assert observation['knowledge_sources'] == ['knowledge_base/legion/rules.md']
    assert observation['knowledge_hit'] is True
    assert all(identifier + '_called' not in observation for identifier in RETIRED_IDENTIFIERS)

    runtime = runtime_from_events([{'event_type': 'manager_tool_observation', 'payload': observation}], 'chat', False)
    assert runtime['manager_tools']['tool_names'] == ['web_search', 'custom_current_tool']
    assert runtime['manager_tools']['knowledge_hit'] is True
    assert all(identifier + '_called' not in runtime['manager_tools'] for identifier in RETIRED_IDENTIFIERS)


def test_worker_keeps_generic_tool_and_source_observation() -> None:
    script = '''
import { extractManagerToolObservation } from './qq_agent_service/node_helpers/openclaw_gateway_worker.js';
const observation = extractManagerToolObservation({ result: { meta: {
  systemPromptReport: { tools: { entries: [{ name: 'web_search' }, { name: 'custom_current_tool' }] } },
  executionTrace: { toolCalls: [{ toolName: 'web_search', arguments: { source: 'knowledge_base/legion/rules.md' } }] }
} } });
const retired = [['knowledge', 'base', 'search'].join('_'), ['knowledge', 'base', 'read'].join('_')];
if (!observation.system_tools_visible || observation.tool_call_count !== 1 || !observation.tool_names.includes('web_search') || !observation.tool_names.includes('custom_current_tool') || observation.knowledge_sources[0] !== 'knowledge_base/legion/rules.md' || observation.knowledge_hit !== true || retired.some((name) => Object.hasOwn(observation, `${name}_called`))) process.exit(1);
process.stdout.write(JSON.stringify(observation));
'''
    result = subprocess.run(['node', '--input-type=module', '--eval', script], cwd=ROOT, text=True, capture_output=True, check=True)
    assert json.loads(result.stdout)['tool_call_count'] == 1


def main() -> None:
    test_retired_openclaw_knowledge_tool_identifiers_are_absent_from_active_runtime()
    test_static_knowledge_interface_is_explicitly_not_an_openclaw_tool()
    test_generic_observation_survives_without_retired_tool_fields()
    test_worker_keeps_generic_tool_and_source_observation()
    print('OK: retired OpenClaw knowledge-tool cleanup verified')


if __name__ == '__main__':
    main()
