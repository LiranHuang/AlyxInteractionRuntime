from __future__ import annotations

from typing import Any

from plugins.economy.state import asset_service

STATE_DIR = asset_service.STATE_DIR
WALLETS_PATH = asset_service.LEGACY_WALLETS_PATH
LOCK_PATH = asset_service.LOCK_PATH


class MeritError(ValueError):
    pass


MeritStateLock = asset_service.AssetLock


def _convert_error(exc: Exception) -> MeritError:
    return MeritError(str(exc))


def _empty() -> dict[str, Any]:
    return {'version': 1, 'wallets': {}}


def load_wallets_unlocked() -> dict[str, Any]:
    data = asset_service.load_unlocked()
    wallets = {}
    for uid, row in (data.get('users') or {}).items():
        if isinstance(row, dict):
            wallets[str(uid)] = dict(row.get('wallet') or {})
    return {'version': 1, 'wallets': wallets}


def save_wallets_unlocked(data: dict[str, Any]) -> None:
    # Compatibility shim only. Main writes go through asset_service.
    assets = asset_service.load_unlocked()
    for uid, wallet in (data.get('wallets') or {}).items() if isinstance(data.get('wallets'), dict) else []:
        row = asset_service._normalize_user(assets, str(uid))
        row['wallet'] = asset_service._normalize_wallet(str(uid), wallet)
    asset_service.save_unlocked(assets)


def normalize_wallet(user_id: str, wallet: dict[str, Any] | None = None) -> dict[str, Any]:
    return asset_service._normalize_wallet(str(user_id or '').strip(), wallet)


def get_wallet(user_id: str) -> dict[str, Any]:
    try:
        return asset_service.get_wallet(user_id)
    except asset_service.AssetError as exc:
        raise _convert_error(exc)


def list_wallets() -> list[dict[str, Any]]:
    return asset_service.list_wallets()


def grant_merit(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'grant') -> tuple[dict[str, Any], dict[str, Any]]:
    amt = int(amount)
    if amt <= 0:
        raise MeritError('amount must be positive')
    try:
        return asset_service.change_merit(user_id, available_delta=amt, lifetime_earned_delta=amt, reason=reason, tx_type=tx_type, operator_user_id=operator_user_id)
    except asset_service.AssetError as exc:
        raise _convert_error(exc)


def deduct_merit(user_id: str, amount: int, reason: str, operator_user_id: str | None, tx_type: str = 'deduct') -> tuple[dict[str, Any], dict[str, Any]]:
    """Consume user merit through the legion fund.

    User-facing merit spending is a legion service payment, so the canonical
    path is user wallet -> 军团基金. Low-level fund_receive_user performs the
    wallet mutation directly to avoid recursion.
    """
    amt = int(amount)
    if amt <= 0:
        raise MeritError('amount must be positive')
    try:
        from plugins.economy.state.merit_economy import EconomyError, fund_receive_user
        return fund_receive_user(user_id, amt, reason, operator_user_id, tx_type=tx_type)
    except EconomyError as exc:
        raise MeritError(str(exc))


def freeze_merit(user_id: str, amount: int, reason: str, order_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    amt = int(amount)
    if amt <= 0:
        raise MeritError('amount must be positive')
    try:
        return asset_service.change_merit(user_id, available_delta=-amt, frozen_delta=amt, reason=reason, tx_type='freeze', order_id=order_id)
    except asset_service.AssetError as exc:
        raise _convert_error(exc)


def spend_frozen(user_id: str, amount: int, reason: str, order_id: str, operator_user_id: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    amt = int(amount)
    if amt <= 0:
        raise MeritError('amount must be positive')
    try:
        return asset_service.change_merit(user_id, frozen_delta=-amt, lifetime_spent_delta=amt, reason=reason, tx_type='spend', operator_user_id=operator_user_id, order_id=order_id)
    except asset_service.AssetError as exc:
        raise _convert_error(exc)


def refund_frozen(user_id: str, amount: int, reason: str, order_id: str, operator_user_id: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    amt = int(amount)
    if amt <= 0:
        raise MeritError('amount must be positive')
    try:
        return asset_service.change_merit(user_id, available_delta=amt, frozen_delta=-amt, reason=reason, tx_type='refund', operator_user_id=operator_user_id, order_id=order_id)
    except asset_service.AssetError as exc:
        raise _convert_error(exc)
