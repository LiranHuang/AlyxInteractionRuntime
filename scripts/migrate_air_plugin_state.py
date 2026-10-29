#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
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


DATASETS = (
    Dataset('deer', 'deer_checkin.json', 'plugins/deer/deer_checkin.json'),
    Dataset('farm', 'ironblood_farm.json', 'plugins/farm/ironblood_farm.json'),
    Dataset('niuniu', 'niuniu_duel.json', 'plugins/niuniu/niuniu_duel.json'),
    Dataset('pocket_palou', 'pocket_palou.json', 'plugins/pocket_palou/pocket_palou.json'),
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
        if item['status'] not in {'copy', 'merge', 'replace_empty'}:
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
                temporary_path.write_bytes(_merged_mapping_bytes(source_path, target_path))
            else:
                shutil.copy2(source_path, temporary_path)
            if item['status'] in {'copy', 'replace_empty'} and _sha256(temporary_path) != item['source_sha256']:
                raise RuntimeError(f"migration checksum mismatch: {item['plugin']}")
            os.replace(temporary_path, target_path)
        finally:
            temporary_path.unlink(missing_ok=True)
    return plan(source, target, datasets=datasets, external_source_roots=external_source_roots)


def main() -> int:
    parser = argparse.ArgumentParser(description='Migrate legacy plugin user state into one AIR account state root.')
    parser.add_argument('--source-root', required=True)
    parser.add_argument('--wotb-source-root', required=True)
    parser.add_argument('--target-root', required=True)
    parser.add_argument('--expected-account-id', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    validate_target_account(args.target_root, args.expected_account_id)
    external_source_roots = {'wotb': args.wotb_source_root}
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
