from __future__ import annotations

from typing import Any, Callable


def _aliases(binding: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for raw in (binding.get('qq_display_name'), binding.get('nickname')):
        value = ' '.join(str(raw or '').split())[:80]
        if value and value not in values:
            values.append(value)
    return values


def binding_identity_rows(bindings: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """Return canonical global WoTB bindings and the number that cannot migrate."""
    bucket = bindings.get('global') if isinstance(bindings, dict) else {}
    if not isinstance(bucket, dict):
        return [], 0
    rows: list[dict[str, Any]] = []
    skipped = 0
    for raw_user_id, raw_binding in bucket.items():
        if not isinstance(raw_binding, dict):
            skipped += 1
            continue
        user_id = str(raw_user_id or '').strip()
        account_id = str(raw_binding.get('account_id') or raw_binding.get('player_id') or '').strip()
        if not user_id or not account_id:
            skipped += 1
            continue
        rows.append({
            'user_id': user_id,
            'provider': 'wotb',
            'external_id': account_id,
            'aliases': _aliases(raw_binding),
        })
    return rows, skipped


def backfill_external_identities(
    bindings: dict[str, Any],
    *,
    lookup: Callable[..., dict[str, Any] | None],
    set_identity: Callable[..., dict[str, Any]],
    dry_run: bool = True,
) -> dict[str, int]:
    """Idempotently mirror canonical bindings into generic profile identities.

    The caller supplies the generic profile boundary; this WoTB-owned module
    never reads or writes AIR profile storage directly.
    """
    rows, skipped_invalid = binding_identity_rows(bindings)
    created = existing = 0
    for row in rows:
        current = lookup(
            user_id=row['user_id'], provider='wotb', external_id=row['external_id'],
        )
        if isinstance(current, dict) and str(current.get('id') or '') == row['external_id']:
            existing += 1
            continue
        created += 1
        if not dry_run:
            set_identity(
                user_id=row['user_id'], provider='wotb', external_id=row['external_id'],
                aliases=list(row['aliases']), group_id='',
            )
    return {
        'binding_rows': len(rows),
        'skipped_invalid': skipped_invalid,
        'existing': existing,
        'would_create' if dry_run else 'created': created,
    }
