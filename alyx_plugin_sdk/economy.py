from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


class EconomyInsufficientFunds(RuntimeError):
    """A provider-normalized insufficient-funds result for plugin consumers."""


@runtime_checkable
class EconomyService(Protocol):
    """Transport-neutral economy contract exposed to plugins."""

    def wallet(self, user_id: str) -> dict[str, Any]: ...

    def grant_merit(
        self,
        user_id: str,
        amount: int,
        reason: str,
        operator_user_id: str | None = None,
        *,
        tx_type: str = 'grant',
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...

    def deduct_merit(
        self,
        user_id: str,
        amount: int,
        reason: str,
        operator_user_id: str | None = None,
        *,
        tx_type: str = 'deduct',
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...

    def item_changes(
        self,
        user_id: str,
        *,
        adds: dict[str, int] | None = None,
        removes: dict[str, int] | None = None,
        source: str = '',
        reason: str = '',
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    def merit_item_transaction(
        self,
        user_id: str,
        *,
        merit_delta: int = 0,
        lifetime_earned_delta: int = 0,
        lifetime_spent_delta: int = 0,
        item_adds: dict[str, int] | None = None,
        item_removes: dict[str, int] | None = None,
        reason: str,
        tx_type: str = 'asset_transaction',
        operator_user_id: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...

    def has_user_transaction(
        self,
        user_id: str,
        *,
        tx_type: str,
        reason_prefix: str,
        limit: int,
    ) -> bool: ...
