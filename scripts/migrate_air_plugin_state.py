#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True, slots=True)
class Dataset:
    plugin: str
    source: str
    target: str
    source_domain: str = 'legacy_state'
    strategy: str = 'copy'
    required: bool = False
    empty_kind: str = ''
    kind: str = 'file'
    merge_key: str = ''
    exclude_prefixes: tuple[str, ...] = ()
    exclude_suffixes: tuple[str, ...] = ('.lock', '.tmp')


DATASETS = (
    Dataset('deer', 'deer_checkin.json', 'plugins/deer/deer_checkin.json'),
    Dataset('farm', 'ironblood_farm.json', 'plugins/farm/ironblood_farm.json'),
    Dataset('niuniu', 'niuniu_duel.json', 'plugins/niuniu/niuniu_duel.json'),
    Dataset(
        'pocket_palou',
        'pocket_palou.json',
        'plugins/pocket_palou/pocket_palou.json',
        strategy='replace_empty',
        empty_kind='pocket_palou',
    ),
    Dataset('zombie', 'zombie_base.json', 'plugins/zombie/zombie_base.json'),
    Dataset('wotb', 'bindings.json', 'plugins/wotb/bindings.json', 'wotb', required=True),
    Dataset('wotb', 'auto_bind_suggestions.json', 'plugins/wotb/auto_bind_suggestions.json', 'wotb', 'merge_mapping'),
    Dataset('wotb', 'pending_auto_bindings.json', 'plugins/wotb/pending_auto_bindings.json', 'wotb', 'merge_mapping'),
    Dataset('wotb', 'pending_bindings.json', 'plugins/wotb/pending_bindings.json', 'wotb'),
    Dataset('wotb', 'pending_queries.json', 'plugins/wotb/pending_queries.json', 'wotb'),
    Dataset('wotb', 'pending_clan_queries.json', 'plugins/wotb/pending_clan_queries.json', 'wotb'),
    Dataset('wotb', 'pending_detail_queries.json', 'plugins/wotb/pending_detail_queries.json', 'wotb'),
    Dataset('wotb', 'pending_delegate_bindings.json', 'plugins/wotb/pending_delegate_bindings.json', 'wotb'),
    Dataset('wotb', 'player_id_cache.json', 'plugins/wotb/player_id_cache.json', 'wotb'),
    Dataset('wotb', 'clan_cache.json', 'plugins/wotb/clan_cache.json', 'wotb'),
    Dataset('wotb', 'clan_changes.json', 'plugins/wotb/clan_changes.json', 'wotb'),
    Dataset('wotb', 'tankopedia.json', 'plugins/wotb/tankopedia.json', 'wotb'),
    Dataset('wotb', 'seen_bind_messages.json', 'plugins/wotb/seen_bind_messages.json', 'wotb'),
    Dataset('economy', 'merit/assets.json', 'merit/assets.json', required=True),
    Dataset('economy', 'merit/economy_accounts.json', 'merit/economy_accounts.json', strategy='replace_empty', required=True, empty_kind='economy_accounts'),
    Dataset('economy', 'merit/ledger.jsonl', 'merit/ledger.jsonl'),
    Dataset('economy', 'merit/audit.jsonl', 'merit/audit.jsonl'),
    Dataset('economy', 'merit/products.json', 'merit/products.json'),
    Dataset('economy', 'merit/qqma_daily_access.json', 'merit/qqma_daily_access.json'),
    Dataset('title', 'merit/title_customizations.json', 'merit/title_customizations.json', strategy='replace_empty', empty_kind='title_customizations'),
    Dataset('arsenal', 'merit/arsenal/orders.json', 'merit/arsenal/orders.json'),
    Dataset('arsenal', 'merit/arsenal/user_sessions.json', 'merit/arsenal/user_sessions.json', strategy='replace_empty', empty_kind='arsenal_sessions'),
    Dataset('arsenal', 'merit/arsenal/audit.jsonl', 'merit/arsenal/audit.jsonl'),
    Dataset('arsenal', 'merit/arsenal/qqma_dispatches.jsonl', 'merit/arsenal/qqma_dispatches.jsonl'),
    Dataset('arsenal', 'merit/arsenal/giftcard_market.json', 'merit/arsenal/giftcard_market.json'),
    Dataset('arsenal', 'merit/arsenal/secret.key', 'merit/arsenal/secret.key', strategy='replace_source', required=True),
    Dataset('arsenal', 'merit/arsenal/payment_qr.json', 'merit/arsenal/payment_qr.json', strategy='replace_source'),
    Dataset('arsenal', 'merit/arsenal/shop_front.json', 'merit/arsenal/shop_front.json', strategy='replace_source'),
    Dataset('arsenal', 'merit/arsenal/steam_balance_account.json', 'merit/arsenal/steam_balance_account.json', strategy='replace_source'),
    Dataset('arsenal', 'merit/arsenal/images', 'merit/arsenal/images', strategy='tree_replace_source', kind='tree'),
    Dataset(
        'arsenal',
        'merit/arsenal/payment_qr_sources',
        'merit/arsenal/payment_qr_sources',
        strategy='tree_replace_source',
        kind='tree',
    ),
    Dataset('economy', 'merit/order_history.jsonl', 'merit/order_history.jsonl'),
    Dataset('economy', 'merit/weekly_salary.json', 'merit/weekly_salary.json'),
    Dataset('arsenal', 'merit/legion_gift_codes.json', 'merit/legion_gift_codes.json'),
    Dataset('arsenal', 'merit/private_documents', 'merit/private_documents', kind='tree'),
    Dataset('economy', 'group_level_quota/usage.json', 'group_level_quota/usage.json'),
    Dataset('moderation', 'spam_guard.json', 'spam_guard.json'),
    Dataset('wotb', 'wotb_news_watch.json', 'wotb_news_watch.json'),
    Dataset('interaction_trigger', 'qqma_proactive_scheduler.json', 'qqma_proactive_scheduler.json', strategy='merge_mapping'),
    Dataset(
        'alyx_daily_welfare',
        'plugins/alyx_daily_welfare/scheduler.json',
        'plugins/alyx_daily_welfare/scheduler.json',
        strategy='merge_named_mapping',
        merge_key='jobs',
    ),
    Dataset('all_members_counter', 'all_members_counter', 'all_members_counter', kind='tree'),
    Dataset('group_card_audit', 'group_card_audit', 'group_card_audit', kind='tree'),
    Dataset(
        'join_workflows',
        'join_request',
        'join_request',
        strategy='tree_replace_empty_json',
        kind='tree',
    ),
    Dataset('team_match', 'team_match', 'team_match', kind='tree'),
    Dataset('farm', 'farm_selection_images', 'plugins/farm/farm_selection_images', kind='tree'),
    Dataset('pocket_palou', 'pocket_palou_avatar_icons', 'plugins/pocket_palou/pocket_palou_avatar_icons', kind='tree'),
    Dataset('pocket_palou', 'pocket_palou_gym_leaders', 'plugins/pocket_palou/pocket_palou_gym_leaders', kind='tree'),
    Dataset('join_workflows', 'group_identity_index', 'group_identity_index', kind='tree'),
    Dataset('meme_learning', 'plugins/meme_learning', 'plugins/meme_learning', strategy='tree_replace_source', kind='tree'),
    Dataset(
        'weekly_legion_report',
        'weekly_reports',
        'weekly_reports',
        kind='tree',
        exclude_prefixes=('_generation_status/', 'avatar_cache/'),
    ),
    Dataset('multimodal_companion', 'plugins/multimodal_companion', 'plugins/multimodal_companion', kind='tree'),
    Dataset(
        'cosyvoice_tts',
        'plugins/cosyvoice_tts',
        'plugins/cosyvoice_tts',
        kind='tree',
        exclude_prefixes=('generated/',),
    ),
    Dataset(
        'soulx_singing',
        'plugins/soulx_singing',
        'plugins/soulx_singing',
        kind='tree',
        exclude_prefixes=('generated/',),
    ),
    Dataset(
        'memory',
        'group_memory',
        'plugins/memory/data/group_memory',
        source_domain='memory_derived',
        strategy='tree_merge_memory_markdown',
        required=True,
        kind='tree',
    ),
    Dataset(
        'memory',
        'user_memory',
        'plugins/memory/data/user_memory',
        source_domain='memory_derived',
        strategy='tree_merge_memory_markdown',
        required=True,
        kind='tree',
    ),
    Dataset(
        'memory',
        'group_recent_context',
        'plugins/memory/data/group_recent_context',
        source_domain='memory_derived',
        strategy='tree_preserve_target',
        kind='tree',
    ),
    Dataset(
        'memory',
        'user_recent_context',
        'plugins/memory/data/user_recent_context',
        source_domain='memory_derived',
        strategy='tree_preserve_target',
        kind='tree',
    ),
    Dataset(
        'memory',
        'user_profile_v2',
        'plugins/memory/data/user_profile_v2',
        source_domain='memory_derived',
        strategy='tree_replace_source',
        required=True,
        kind='tree',
    ),
    Dataset(
        'memory',
        'user_profiles',
        'plugins/memory/data/user_profiles',
        source_domain='memory_derived',
        strategy='tree_replace_source',
        kind='tree',
    ),
    Dataset(
        'memory',
        'archive',
        'plugins/memory/data/archive',
        source_domain='memory_derived',
        strategy='tree_preserve_target',
        kind='tree',
    ),
    Dataset(
        'memory',
        'group_profile_v2',
        'plugins/memory/data/group_profile_v2',
        source_domain='memory_workspace',
        strategy='tree_replace_source',
        kind='tree',
    ),
    Dataset(
        'memory',
        'knowledge_base',
        'plugins/memory/data/knowledge_base',
        source_domain='memory_workspace',
        strategy='tree_replace_source',
        kind='tree',
    ),
    Dataset('memory', 'persona_memory.json', 'plugins/memory/data/persona_memory.json', 'memory_workspace', 'replace_source'),
    Dataset('affinity', 'alyx_wardrobe.json', 'plugins/memory/data/alyx_wardrobe.json', 'memory_workspace', 'replace_source'),
    Dataset('memory', 'forward_incidents.sqlite3', 'plugins/memory/data/forward_incidents.sqlite3', 'memory_workspace', 'replace_source'),
    Dataset('memory', 'long_term_memory.json', 'plugins/memory/data/long_term_memory.json', 'memory_workspace', 'replace_source'),
    Dataset('memory', 'user_profiles.json', 'plugins/memory/data/user_profiles.json', 'memory_workspace', 'replace_source'),
    Dataset('memory', 'group_summaries.json', 'plugins/memory/data/group_summaries.json', 'memory_workspace', 'replace_source'),
)


class MigrationConflict(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _resolved_roots(source_root: str | Path, target_root: str | Path) -> tuple[Path, Path]:
    source = Path(source_root).expanduser().resolve()
    target = Path(target_root).expanduser().resolve()
    if source == target:
        raise ValueError('source and target state roots must differ')
    if not source.is_dir() or not target.is_dir():
        raise ValueError('source and target state roots must already exist')
    return source, target


def _source_roots(
    source_root: Path,
    external_source_roots: dict[str, str | Path] | None,
) -> dict[str, Path]:
    roots = {'legacy_state': source_root}
    for name, value in (external_source_roots or {}).items():
        root = Path(value).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f'external source root is unavailable: {name}')
        roots[str(name)] = root
    return roots


def _merged_mapping_bytes(source_path: Path, target_path: Path) -> bytes:
    try:
        source_value = json.loads(source_path.read_text(encoding='utf-8'))
        target_value = json.loads(target_path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise MigrationConflict('mapping merge input is invalid') from exc
    if not isinstance(source_value, dict) or not isinstance(target_value, dict):
        raise MigrationConflict('mapping merge input must be an object')
    merged = dict(source_value)
    merged.update(target_value)
    return (json.dumps(merged, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')


def _merged_named_mapping_bytes(source_path: Path, target_path: Path, key: str) -> bytes:
    try:
        source_value = json.loads(source_path.read_text(encoding='utf-8'))
        target_value = json.loads(target_path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise MigrationConflict('named mapping merge input is invalid') from exc
    if not isinstance(source_value, dict) or not isinstance(target_value, dict):
        raise MigrationConflict('named mapping merge input must be an object')
    source_mapping = source_value.get(key)
    target_mapping = target_value.get(key)
    if not isinstance(source_mapping, dict) or not isinstance(target_mapping, dict):
        raise MigrationConflict('named mapping merge field must be an object')
    merged = dict(source_value)
    for field, value in target_value.items():
        if field != key:
            merged[field] = value
    combined = dict(source_mapping)
    combined.update(target_mapping)
    merged[key] = combined
    if isinstance(source_value.get('updated_at'), (int, float)) and isinstance(target_value.get('updated_at'), (int, float)):
        merged['updated_at'] = max(source_value['updated_at'], target_value['updated_at'])
    return (json.dumps(merged, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')


def _tree_files(root: Path, dataset: Dataset) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob('*'):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if any(relative.startswith(prefix) for prefix in dataset.exclude_prefixes):
            continue
        if any(relative.endswith(suffix) for suffix in dataset.exclude_suffixes):
            continue
        files.append(path)
    return sorted(files, key=lambda item: item.relative_to(root).as_posix())


def _json_is_empty(path: Path) -> bool:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return False
    return isinstance(value, (dict, list)) and not value


def _memory_markdown_blocks(text: str) -> tuple[str, list[str]]:
    header: list[str] = []
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for raw in str(text or '').splitlines():
        if raw.startswith('### '):
            if current:
                blocks.append(current)
            current = [raw]
        elif current is None:
            header.append(raw)
        else:
            current.append(raw)
    if current:
        blocks.append(current)
    return '\n'.join(header).strip(), ['\n'.join(block).strip() for block in blocks if any(line.strip() for line in block)]


def _memory_markdown_block_key(block: str) -> str:
    match = re.search(r'^\[message_id:\s*([^\]]+)\]\s*$', block, re.MULTILINE)
    if match and match.group(1).strip():
        return f'message:{match.group(1).strip()}'
    normalized = ' '.join(str(block or '').split()).lower()
    return 'content:' + hashlib.sha256(normalized.encode('utf-8')).hexdigest()


def _merged_memory_markdown_bytes(source_path: Path, target_path: Path) -> bytes:
    source_header, source_blocks = _memory_markdown_blocks(source_path.read_text(encoding='utf-8', errors='strict'))
    target_header, target_blocks = _memory_markdown_blocks(target_path.read_text(encoding='utf-8', errors='strict'))
    seen: set[str] = set()
    merged: list[str] = []
    for block in [*source_blocks, *target_blocks]:
        key = _memory_markdown_block_key(block)
        if key in seen:
            continue
        seen.add(key)
        merged.append(block.rstrip())
    header = source_header or target_header
    sections = [section for section in (header, *merged) if section]
    return ('\n\n'.join(sections).rstrip() + '\n').encode('utf-8')


def _tree_plan(source_root: Path, target_root: Path, dataset: Dataset) -> tuple[str, str, int]:
    if not source_root.is_dir():
        return ('required_source_missing' if dataset.required else 'source_missing', '', 0)
    if target_root.exists() and not target_root.is_dir():
        return 'conflict', '', 0
    target_has_entries = target_root.is_dir() and next(target_root.iterdir(), None) is not None
    files = _tree_files(source_root, dataset)
    digest = hashlib.sha256()
    missing = 0
    replaceable = 0
    target_preserved = 0
    for source_path in files:
        relative = source_path.relative_to(source_root)
        source_digest = _sha256(source_path)
        digest.update(relative.as_posix().encode('utf-8') + b'\0' + source_digest.encode('ascii') + b'\n')
        target_path = target_root / relative
        if not target_path.exists():
            missing += 1
        elif not target_path.is_file():
            return 'conflict', digest.hexdigest(), len(files)
        elif _sha256(target_path) != source_digest:
            if dataset.strategy == 'tree_replace_empty_json' and _json_is_empty(target_path):
                replaceable += 1
            elif dataset.strategy == 'tree_replace_source':
                replaceable += 1
            elif dataset.strategy == 'tree_preserve_target':
                target_preserved += 1
            elif dataset.strategy == 'tree_merge_memory_markdown' and target_path.suffix.lower() == '.md':
                merged_digest = hashlib.sha256(_merged_memory_markdown_bytes(source_path, target_path)).hexdigest()
                if merged_digest != _sha256(target_path):
                    replaceable += 1
            else:
                return 'conflict', digest.hexdigest(), len(files)
    if missing or replaceable:
        return (
            'copy_tree' if missing == len(files) and not target_has_entries and not replaceable else 'merge_tree',
            digest.hexdigest(),
            len(files),
        )
    if target_preserved:
        return 'target_preserved', digest.hexdigest(), len(files)
    return 'identical', digest.hexdigest(), len(files)


def _copy_tree_missing(source_root: Path, target_root: Path, dataset: Dataset) -> None:
    for source_path in _tree_files(source_root, dataset):
        relative = source_path.relative_to(source_root)
        target_path = target_root / relative
        payload: bytes | None = None
        if target_path.exists():
            if target_path.is_file() and _sha256(target_path) == _sha256(source_path):
                continue
            if target_path.is_file() and dataset.strategy == 'tree_preserve_target':
                continue
            if target_path.is_file() and dataset.strategy == 'tree_replace_source':
                payload = source_path.read_bytes()
            elif (
                target_path.is_file()
                and dataset.strategy == 'tree_merge_memory_markdown'
                and target_path.suffix.lower() == '.md'
            ):
                payload = _merged_memory_markdown_bytes(source_path, target_path)
            if not (
                payload is not None
                or (
                    target_path.is_file()
                    and dataset.strategy == 'tree_replace_empty_json'
                    and _json_is_empty(target_path)
                )
            ):
                raise MigrationConflict(f'target tree conflict: {dataset.plugin}:{relative.as_posix()}')
        target_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f'.{target_path.name}.air-migrate-',
            dir=str(target_path.parent),
        )
        os.close(descriptor)
        temporary_path = Path(temporary_name)
        try:
            if payload is None:
                shutil.copy2(source_path, temporary_path)
                expected_digest = _sha256(source_path)
            else:
                temporary_path.write_bytes(payload)
                expected_digest = hashlib.sha256(payload).hexdigest()
            if _sha256(temporary_path) != expected_digest:
                raise RuntimeError(f'migration checksum mismatch: {dataset.plugin}:{relative.as_posix()}')
            os.replace(temporary_path, target_path)
        finally:
            temporary_path.unlink(missing_ok=True)


def _target_is_empty(path: Path, kind: str) -> bool:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return False
    if not isinstance(value, dict):
        return False
    if kind == 'economy_accounts':
        fund = value.get('fund')
        return (
            isinstance(fund, dict)
            and int(fund.get('balance') or 0) == int(fund.get('initial_balance') or 0)
            and int(fund.get('total_in') or 0) == int(fund.get('initial_balance') or 0)
            and int(fund.get('total_out') or 0) == 0
            and not value.get('transactions')
            and not value.get('subgroups')
            and not value.get('weeks')
        )
    if kind == 'title_customizations':
        return not value.get('active') and not value.get('pending')
    if kind == 'arsenal_sessions':
        return not value.get('sessions')
    if kind == 'pocket_palou':
        return not value.get('groups') and not value.get('users') and not value.get('recovery_log')
    return False


def validate_target_account(target_root: str | Path, expected_account_id: str) -> None:
    expected = str(expected_account_id or '').strip()
    if not expected:
        raise ValueError('expected AIR account id is required')
    identity_path = Path(target_root) / 'snowluma_active_account.json'
    try:
        identity = json.loads(identity_path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise ValueError('target AIR account identity is unavailable') from exc
    if not isinstance(identity, dict) or str(identity.get('active_self_id') or '').strip() != expected:
        raise ValueError('target AIR account identity mismatch')


def plan(
    source_root: str | Path,
    target_root: str | Path,
    *,
    datasets: Iterable[Dataset] = DATASETS,
    external_source_roots: dict[str, str | Path] | None = None,
) -> list[dict[str, str]]:
    source, target = _resolved_roots(source_root, target_root)
    roots = _source_roots(source, external_source_roots)
    result: list[dict[str, str]] = []
    for dataset in datasets:
        domain_root = roots.get(dataset.source_domain)
        source_path = domain_root / dataset.source if domain_root is not None else None
        target_path = target / dataset.target
        if dataset.kind == 'tree' and source_path is not None:
            status, digest, file_count = _tree_plan(source_path, target_path, dataset)
            result.append({
                **asdict(dataset),
                'status': status,
                'source_sha256': digest,
                'file_count': file_count,
            })
            continue
        if source_path is None or not source_path.is_file():
            status = 'required_source_missing' if dataset.required else 'source_missing'
            digest = ''
        else:
            digest = _sha256(source_path)
            if not target_path.exists():
                status = 'copy'
            elif not target_path.is_file():
                status = 'conflict'
            elif _sha256(target_path) == digest:
                status = 'identical'
            elif dataset.strategy == 'merge_mapping':
                merged = _merged_mapping_bytes(source_path, target_path)
                status = 'identical' if hashlib.sha256(merged).hexdigest() == _sha256(target_path) else 'merge'
            elif dataset.strategy == 'merge_named_mapping':
                merged = _merged_named_mapping_bytes(source_path, target_path, dataset.merge_key)
                status = 'identical' if hashlib.sha256(merged).hexdigest() == _sha256(target_path) else 'merge'
            elif dataset.strategy == 'replace_source':
                status = 'replace_source'
            elif dataset.strategy == 'replace_empty' and _target_is_empty(target_path, dataset.empty_kind):
                status = 'replace_empty'
            else:
                status = 'conflict'
        result.append({
            **asdict(dataset),
            'status': status,
            'source_sha256': digest,
        })
    return result


def apply(
    source_root: str | Path,
    target_root: str | Path,
    *,
    expected_account_id: str,
    datasets: Iterable[Dataset] = DATASETS,
    external_source_roots: dict[str, str | Path] | None = None,
) -> list[dict[str, str]]:
    source, target = _resolved_roots(source_root, target_root)
    roots = _source_roots(source, external_source_roots)
    validate_target_account(target, expected_account_id)
    migration_plan = plan(source, target, datasets=datasets, external_source_roots=external_source_roots)
    conflicts = [item['plugin'] for item in migration_plan if item['status'] == 'conflict']
    if conflicts:
        raise MigrationConflict('target state conflict: ' + ','.join(conflicts))
    missing = [item['plugin'] for item in migration_plan if item['status'] == 'required_source_missing']
    if missing:
        raise MigrationConflict('required source state is missing: ' + ','.join(missing))
    for item in migration_plan:
        dataset = Dataset(**{
            key: item[key] for key in (
                'plugin', 'source', 'target', 'source_domain', 'strategy', 'required',
                'empty_kind', 'kind', 'merge_key', 'exclude_prefixes', 'exclude_suffixes',
            )
        })
        if item['status'] in {'copy_tree', 'merge_tree'}:
            _copy_tree_missing(
                roots[item['source_domain']] / item['source'],
                target / item['target'],
                dataset,
            )
            continue
        if item['status'] not in {'copy', 'merge', 'replace_empty', 'replace_source'}:
            continue
        source_path = roots[item['source_domain']] / item['source']
        target_path = target / item['target']
        target_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f'.{target_path.name}.air-migrate-',
            dir=str(target_path.parent),
        )
        os.close(descriptor)
        temporary_path = Path(temporary_name)
        try:
            if item['status'] == 'merge':
                temporary_path.write_bytes(
                    _merged_named_mapping_bytes(source_path, target_path, item['merge_key'])
                    if item['strategy'] == 'merge_named_mapping'
                    else _merged_mapping_bytes(source_path, target_path)
                )
            else:
                shutil.copy2(source_path, temporary_path)
            if item['status'] in {'copy', 'replace_empty', 'replace_source'} and _sha256(temporary_path) != item['source_sha256']:
                raise RuntimeError(f"migration checksum mismatch: {item['plugin']}")
            os.replace(temporary_path, target_path)
        finally:
            temporary_path.unlink(missing_ok=True)
    return plan(source, target, datasets=datasets, external_source_roots=external_source_roots)


def main() -> int:
    parser = argparse.ArgumentParser(description='Migrate legacy plugin user state into one AIR account state root.')
    parser.add_argument('--source-root', required=True)
    parser.add_argument('--wotb-source-root', required=True)
    parser.add_argument('--memory-derived-source-root', required=True)
    parser.add_argument('--memory-workspace-source-root', required=True)
    parser.add_argument('--target-root', required=True)
    parser.add_argument('--expected-account-id', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    validate_target_account(args.target_root, args.expected_account_id)
    external_source_roots = {
        'wotb': args.wotb_source_root,
        'memory_derived': args.memory_derived_source_root,
        'memory_workspace': args.memory_workspace_source_root,
    }
    result = (
        apply(
            args.source_root,
            args.target_root,
            expected_account_id=args.expected_account_id,
            external_source_roots=external_source_roots,
        )
        if args.apply
        else plan(args.source_root, args.target_root, external_source_roots=external_source_roots)
    )
    print(json.dumps({'applied': bool(args.apply), 'datasets': result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
