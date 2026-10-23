#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from pathlib import Path


SUPPORTED_VERSION = '2026.9.6'
SUPPORTED_VERSIONS = {SUPPORTED_VERSION, '2026.9.8', '2026.10.5'}
TARGET_GLOBS_BY_VERSION = {
    SUPPORTED_VERSION: ('builtin-openclaw-*.mjs',),
    '2026.9.8': ('builtin-openclaw-*.mjs',),
    '2026.10.5': ('attempt-system-prompt-prepare-*.mjs',),
}

ANCHOR = '''function installEmbeddedAttemptContextGuards(input) {
'''

LEGACY_COMPACTOR = '''const QQMA_MANAGED_FLOW_CATALOG_SESSION = "agent:qqmanageragent:arsenal-catalog-update-v2";
const QQMA_MANAGED_FLOW_RECHARGE_PREFIX = "agent:qqmanageragent:qqma-recharge";
function compactQqmaManagedFlowContext(messages, sessionKey) {
\tif (!Array.isArray(messages)) return messages;
\tconst key = String(sessionKey ?? "").trim();
\tconst expectedTool = key === QQMA_MANAGED_FLOW_CATALOG_SESSION ? "arsenal_catalog_action" : key.startsWith(QQMA_MANAGED_FLOW_RECHARGE_PREFIX) ? "qqma_recharge_action" : "";
\tif (!expectedTool) return messages;
\tlet newestImageResult = -1;
\tlet newestManagedResult = -1;
\tfor (let index = 0; index < messages.length; index += 1) {
\t\tconst message = messages[index];
\t\tif (message?.role !== "toolResult" || message.toolName !== expectedTool) continue;
\t\tnewestManagedResult = index;
\t\tif (Array.isArray(message.content) && message.content.some((block) => block?.type === "image")) newestImageResult = index;
\t}
\tconst keepFrom = newestImageResult >= 0 ? newestImageResult : newestManagedResult;
\tif (keepFrom <= 0) return messages;
\treturn messages.map((message, index) => {
\t\tif (index >= keepFrom || message?.role !== "toolResult" || message.toolName !== expectedTool) return message;
\t\tconst { details: _details, ...rest } = message;
\t\treturn {
\t\t\t...rest,
\t\t\tcontent: [{
\t\t\t\ttype: "text",
\t\t\t\ttext: "{\\"status\\":\\"historical_managed_flow_result_compacted\\",\\"instruction\\":\\"Superseded by a newer same-turn tool result; do not act on this historical state.\\"}"
\t\t\t}]
\t\t};
\t});
}
function installEmbeddedAttemptContextGuards(input) {
'''

COMPACTOR = '''const QQMA_MANAGED_FLOW_CATALOG_SESSION_PREFIX = "agent:qqmanageragent:arsenal-catalog-update-v2";
const QQMA_MANAGED_FLOW_RECHARGE_PREFIX = "agent:qqmanageragent:qqma-recharge";
function compactQqmaManagedFlowContext(messages, sessionKey) {
\tif (!Array.isArray(messages)) return messages;
\tconst key = String(sessionKey ?? "").trim();
\tconst isCatalogSession = key === QQMA_MANAGED_FLOW_CATALOG_SESSION_PREFIX || key.startsWith(`${QQMA_MANAGED_FLOW_CATALOG_SESSION_PREFIX}:`);
\tconst expectedTool = isCatalogSession ? "arsenal_catalog_action" : key.startsWith(QQMA_MANAGED_FLOW_RECHARGE_PREFIX) ? "qqma_recharge_action" : "";
\tif (!expectedTool) return messages;
\tlet newestImageResult = -1;
\tlet newestManagedResult = -1;
\tfor (let index = 0; index < messages.length; index += 1) {
\t\tconst message = messages[index];
\t\tif (message?.role !== "toolResult" || message.toolName !== expectedTool) continue;
\t\tnewestManagedResult = index;
\t\tif (Array.isArray(message.content) && message.content.some((block) => block?.type === "image")) newestImageResult = index;
\t}
\tconst keepFrom = newestImageResult >= 0 ? newestImageResult : newestManagedResult;
\tif (keepFrom <= 0) return messages;
\treturn messages.map((message, index) => {
\t\tif (index >= keepFrom || message?.role !== "toolResult" || message.toolName !== expectedTool) return message;
\t\tconst { details: _details, ...rest } = message;
\t\treturn {
\t\t\t...rest,
\t\t\tcontent: [{
\t\t\t\ttype: "text",
\t\t\t\ttext: "{\\"status\\":\\"historical_managed_flow_result_compacted\\",\\"instruction\\":\\"Superseded by a newer same-turn tool result; do not act on this historical state.\\"}"
\t\t\t}]
\t\t};
\t});
}
function installEmbeddedAttemptContextGuards(input) {
'''

OLD_TRANSFORM = '''\tconst previousComputerFrameTransform = activeSession.agent.transformContext;
\tactiveSession.agent.transformContext = async (messages, signal) => {
\t\tconst transformed = previousComputerFrameTransform ? await previousComputerFrameTransform.call(activeSession.agent, messages, signal) : messages;
\t\tconst modelContext = Array.isArray(transformed) ? transformed : messages;
'''

FIXED_TRANSFORM = '''\tconst previousComputerFrameTransform = activeSession.agent.transformContext;
\tactiveSession.agent.transformContext = async (messages, signal) => {
\t\tconst transformed = previousComputerFrameTransform ? await previousComputerFrameTransform.call(activeSession.agent, messages, signal) : messages;
\t\tconst rawModelContext = Array.isArray(transformed) ? transformed : messages;
\t\tconst modelContext = compactQqmaManagedFlowContext(rawModelContext, attempt.sessionKey);
'''

OLD_TRANSFORM_2026105 = '''\tconst previousComputerFrameTransform = activeSession.agent.transformContext;
\tactiveSession.agent.transformContext = async (messages, signal) => {
\t\tconst modelContext = previousComputerFrameTransform ? await previousComputerFrameTransform.call(activeSession.agent, messages, signal) : messages;
\t\tinvalidateComputerFrameIfMissing({
'''

FIXED_TRANSFORM_2026105 = '''\tconst previousComputerFrameTransform = activeSession.agent.transformContext;
\tactiveSession.agent.transformContext = async (messages, signal) => {
\t\tconst rawModelContext = previousComputerFrameTransform ? await previousComputerFrameTransform.call(activeSession.agent, messages, signal) : messages;
\t\tconst modelContext = compactQqmaManagedFlowContext(rawModelContext, attempt.sessionKey);
\t\tinvalidateComputerFrameIfMissing({
'''

TRANSFORMS_BY_VERSION = {
    SUPPORTED_VERSION: (OLD_TRANSFORM, FIXED_TRANSFORM),
    '2026.9.8': (OLD_TRANSFORM, FIXED_TRANSFORM),
    '2026.10.5': (OLD_TRANSFORM_2026105, FIXED_TRANSFORM_2026105),
}


def ensure_managed_flow_context_compaction(package_dir: Path) -> dict[str, str | bool]:
    package_dir = package_dir.resolve()
    package = json.loads((package_dir / 'package.json').read_text(encoding='utf-8'))
    version = str(package.get('version') or '')
    if version not in SUPPORTED_VERSIONS:
        raise RuntimeError(f'unsupported_openclaw_managed_flow_context_version_{version}')
    old_transform, fixed_transform = TRANSFORMS_BY_VERSION[version]
    candidates = []
    for target_glob in TARGET_GLOBS_BY_VERSION[version]:
        candidates.extend(
            path for path in sorted((package_dir / 'dist').glob(target_glob))
            if ANCHOR in path.read_text(encoding='utf-8') or COMPACTOR in path.read_text(encoding='utf-8')
        )
    if len(candidates) != 1:
        raise RuntimeError(f'expected_one_openclaw_builtin_harness_found_{len(candidates)}')
    target = candidates[0]
    source = target.read_text(encoding='utf-8')
    already_compacted = COMPACTOR in source and fixed_transform in source
    if already_compacted:
        return {'ok': True, 'changed': False, 'version': version, 'path': str(target)}
    if LEGACY_COMPACTOR in source and fixed_transform in source:
        patched = source.replace(LEGACY_COMPACTOR, COMPACTOR, 1)
        fd, temporary_name = tempfile.mkstemp(prefix=f'.{target.name}.', suffix='.tmp', dir=target.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
                handle.write(patched)
            os.replace(temporary_name, target)
        finally:
            try:
                Path(temporary_name).unlink()
            except FileNotFoundError:
                pass
        return {'ok': True, 'changed': True, 'version': version, 'path': str(target)}
    if COMPACTOR in source or fixed_transform in source:
        raise RuntimeError('openclaw_managed_flow_context_partial_patch_detected')
    if source.count(ANCHOR) != 1 or source.count(old_transform) != 1:
        raise RuntimeError('openclaw_managed_flow_context_signature_changed')
    patched = source.replace(ANCHOR, COMPACTOR, 1).replace(old_transform, fixed_transform, 1)
    backup = target.with_name(f'{target.name}.qqma-managed-flow-context.backup')
    if not backup.exists():
        shutil.copy2(target, backup)
    fd, temporary_name = tempfile.mkstemp(prefix=f'.{target.name}.', suffix='.tmp', dir=target.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            handle.write(patched)
        os.replace(temporary_name, target)
    finally:
        try:
            Path(temporary_name).unlink()
        except FileNotFoundError:
            pass
    return {
        'ok': True,
        'changed': True,
        'version': version,
        'path': str(target),
        'backup': str(backup),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--package-dir', required=True)
    args = parser.parse_args()
    result = ensure_managed_flow_context_compaction(Path(args.package_dir))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
