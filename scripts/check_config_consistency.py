#!/usr/bin/env python3
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path('/home/leon/OpenClawWorkspaces/QQAgent')
RUNTIME = ROOT / 'qq_agent_service' / 'config' / 'config.yaml'
MIRROR = ROOT / 'config' / 'qqagent.yaml'

# Every per-group QQA capability switch that must be explicit in
# groups.registry.<group_id>.features. Keep non-runtime mirror files aligned.
REQUIRED_FEATURES = {
    'chat', 'wotb', 'wotb_compare', 'wotb_clan_search', 'tank_stats', 'chat_gate',
    'group_card_audit', 'team_match', 'all_members_counter', 'group_level',
    'weekly_report', 'join_request_auto_approve', 'join_request_review',
    'join_card_rename', 'join_welcome', 'random_reply', 'local_docs', 'knowledge',
    'startup_wake_notice', 'deer_checkin', 'niuniu_duel', 'ironblood_farm',
    'zombie_base',
}


def scan_code_feature_gates() -> set[str]:
    features: set[str] = set()
    patterns = (
        r"FEATURE_NAME\s*=\s*['\"]([^'\"]+)['\"]",
        r"is_feature_enabled\([^,]+,\s*['\"]([^'\"]+)['\"]",
        r"require_feature_or_reply\([^,]+,\s*['\"]([^'\"]+)['\"]",
    )
    for base in [ROOT / 'app', ROOT / 'qq_agent_service', ROOT / 'skills']:
        if not base.exists():
            continue
        for p in base.rglob('*.py'):
            if '__pycache__' in p.parts:
                continue
            text = p.read_text(encoding='utf-8', errors='ignore')
            for pattern in patterns:
                features.update(re.findall(pattern, text))
    return features


def load_yaml(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def scan_hardcoded_group_refs() -> dict:
    needles = ('1072756612', '469117293', '111840729', 'PROD_GROUP_ID', 'DEFAULT_ALLOWED_GROUP_IDS')
    prod: list[str] = []
    test_only: list[str] = []
    legacy: list[str] = []
    for base in [ROOT / 'app', ROOT / 'qq_agent_service']:
        for p in base.rglob('*'):
            if p.is_dir():
                continue
            s = str(p)
            if any(x in s for x in ['/config/', '/docs/', '/state/', '/tests/']):
                continue
            if p.suffix not in {'.py', '.md', '.js', '.ts', '.yaml', '.yml'}:
                continue
            try:
                text = p.read_text(encoding='utf-8', errors='ignore')
            except Exception:
                continue
            for n in needles:
                if n in text:
                    rel = str(p.relative_to(ROOT))
                    if 'image_source_test.py' in rel:
                        test_only.append(rel)
                    elif 'LEGACY_DEFAULT_ALLOWED_GROUP_IDS' in text or 'legacy fallback only' in text.lower():
                        legacy.append(rel)
                    else:
                        prod.append(rel)
                    break
    return {
        'production_hardcoded_group_gates': sorted(set(prod)),
        'test_only_group_refs': sorted(set(test_only)),
        'legacy_group_refs': sorted(set(legacy)),
    }


def main() -> None:
    runtime = load_yaml(RUNTIME)
    mirror = load_yaml(MIRROR)
    code_features = scan_code_feature_gates()

    registry = (((runtime.get('groups') or {}).get('registry')) or {}) if isinstance(runtime, dict) else {}
    groups_registry_ok = isinstance(registry, dict) and bool(registry)

    missing_features: list[dict] = []
    if isinstance(registry, dict):
        for gid, row in registry.items():
            if not isinstance(row, dict):
                continue
            features = row.get('features') if isinstance(row.get('features'), dict) else {}
            miss = sorted(list(REQUIRED_FEATURES - set(features.keys())))
            if miss:
                missing_features.append({'group_id': str(gid), 'missing': miss})

    mirror_registry = (((mirror.get('groups') or {}).get('registry')) or {}) if isinstance(mirror, dict) else {}
    mirror_missing_features: list[dict] = []
    if isinstance(mirror_registry, dict):
        for gid, row in mirror_registry.items():
            if not isinstance(row, dict):
                continue
            features = row.get('features') if isinstance(row.get('features'), dict) else {}
            miss = sorted(list(REQUIRED_FEATURES - set(features.keys())))
            if miss:
                mirror_missing_features.append({'group_id': str(gid), 'missing': miss})

    warnings: list[str] = []
    if not runtime:
        warnings.append('runtime config empty or unreadable')
    if not mirror:
        warnings.append('root mirror/template config empty or unreadable')

    mirror_meta = (mirror.get('meta') or {}) if isinstance(mirror.get('meta'), dict) else {}
    if str(mirror_meta.get('role') or '').strip() not in {'template', 'mirror', 'template_or_mirror'}:
        warnings.append('root config meta.role should mark template/mirror')

    scan = scan_hardcoded_group_refs()
    if scan['test_only_group_refs']:
        warnings.append('test-only group refs detected (non-blocking)')
    if scan['legacy_group_refs']:
        warnings.append('legacy group refs detected (non-blocking)')
    code_features_missing_from_required = sorted(code_features - REQUIRED_FEATURES)
    if code_features_missing_from_required:
        warnings.append('code feature gates missing from REQUIRED_FEATURES')

    result = {
        'runtime_primary_ok': RUNTIME.exists() and bool(runtime),
        'groups_registry_ok': groups_registry_ok,
        'required_features': sorted(REQUIRED_FEATURES),
        'code_feature_gates': sorted(code_features),
        'code_features_missing_from_required': code_features_missing_from_required,
        'missing_features': missing_features,
        'mirror_missing_features': mirror_missing_features,
        'production_hardcoded_group_gates': scan['production_hardcoded_group_gates'],
        'test_only_group_refs': scan['test_only_group_refs'],
        'legacy_group_refs': scan['legacy_group_refs'],
        'warnings': warnings,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
