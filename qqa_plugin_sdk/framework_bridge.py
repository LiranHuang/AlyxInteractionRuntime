from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol


class PublicAssetUrlResolver(Protocol):
    def __call__(self, path: str) -> str: ...


class FeatureGroupLookup(Protocol):
    def __call__(self, feature: str) -> list[str]: ...


class FeatureEnabledLookup(Protocol):
    def __call__(self, group_id: str, feature: str) -> bool: ...


class UserRoleFact(Protocol):
    def __call__(self, user_id: str) -> bool: ...


class GroupMemberInfoFact(Protocol):
    def __call__(self, group_id: str, user_id: str, refresh: bool) -> dict[str, Any]: ...


class GroupCardSetter(Protocol):
    def __call__(self, group_id: str, user_id: str, card: str, timeout_seconds: int) -> dict[str, Any]: ...


class DoubtFriendRequestLister(Protocol):
    def __call__(self, count: int) -> dict[str, Any]: ...


class GroupSystemMessageLister(Protocol):
    def __call__(self, timeout_seconds: int) -> dict[str, Any]: ...


class GroupMemberKicker(Protocol):
    def __call__(self, group_id: str, user_id: str, reject_add_request: bool, timeout_seconds: int) -> dict[str, Any]: ...


class FriendRequestSetter(Protocol):
    def __call__(self, flag: str, approve: bool, remark: str) -> dict[str, Any]: ...


class DoubtFriendRequestSetter(Protocol):
    def __call__(self, flag: str, approve: bool) -> dict[str, Any]: ...


class GroupAddRequestReviewer(Protocol):
    def __call__(self, group_id: str, user_id: str, request_id: str, approve: bool, reason: str) -> dict[str, Any]: ...


class PersistentQQMASubmitter(Protocol):
    def __call__(self, payload: dict[str, Any], timeout_seconds: int) -> dict[str, Any]: ...


class AirModelTaskSubmitter(Protocol):
    def __call__(
        self,
        payload: dict[str, Any],
        scene: str,
        user_id: str,
        group_id: str,
        message_id: str,
        session_id: str,
    ) -> dict[str, Any]: ...


class GroupReplySender(Protocol):
    def __call__(self, group_id: str, text: str, *, source: str, context: dict[str, Any], dedupe_ttl_seconds: int, mention_user_ids: list[str] | None = None, mention_sender: bool = False) -> dict[str, Any]: ...


class PrivateReplySender(Protocol):
    def __call__(self, user_id: str, text: str, *, source: str, context: dict[str, Any], dedupe_ttl_seconds: int) -> dict[str, Any]: ...


class QQMARequestBuilder(Protocol):
    def __call__(self, content: str, recent: list[dict[str, Any]], user_id: str, role: str, group_id: str, allowed: bool) -> dict[str, Any]: ...


class QQMATurnContextBuilder(Protocol):
    def __call__(self, **kwargs: Any) -> dict[str, Any]: ...


class QQMAReplyGenerator(Protocol):
    def __call__(self, payload: dict[str, Any], timeout_seconds: int) -> dict[str, Any]: ...


class OutboundTextNormalizer(Protocol):
    def __call__(self, text: str) -> str: ...


class MessageDeleter(Protocol):
    def __call__(self, message_id: str, group_id: str, user_id: str) -> dict[str, Any]: ...


class AclRoleMembersLookup(Protocol):
    def __call__(self, role: str) -> list[str]: ...


class AclRoleMutator(Protocol):
    def __call__(self, user_id: str, role: str) -> None: ...


@dataclass(frozen=True, slots=True)
class FrameworkBridge:
    """Typed, fail-closed framework capabilities made available to plugins."""

    feature_config: Callable[[str], dict[str, Any]]
    project_root: Path
    service_root: Path
    session_key: Callable[[str], str]
    audit_event: Callable[[str, dict[str, Any]], None]
    preview_text: Callable[[str, int], str]
    safe_group_id: Callable[[str], str]
    worker_post_json: Callable[[str, dict[str, Any], int, str], dict[str, Any]]
    send_group_text: Callable[..., dict[str, Any]]
    mark_group_essence: Callable[[str], dict[str, Any]]
    inbound_file_resolver: Callable[[str], dict[str, Any]] | None = None
    public_asset_url_resolver: PublicAssetUrlResolver | None = None
    runtime_config_loader: Callable[[], dict[str, Any]] | None = None
    self_user_ids_lookup: Callable[[], set[str]] | None = None
    feature_group_lookup: FeatureGroupLookup | None = None
    feature_enabled_lookup: FeatureEnabledLookup | None = None
    leader_or_above_lookup: UserRoleFact | None = None
    system_master_lookup: UserRoleFact | None = None
    group_member_info_lookup: GroupMemberInfoFact | None = None
    group_card_setter: GroupCardSetter | None = None
    doubt_friend_request_lister: DoubtFriendRequestLister | None = None
    group_system_message_lister: GroupSystemMessageLister | None = None
    group_member_kicker: GroupMemberKicker | None = None
    friend_request_setter: FriendRequestSetter | None = None
    doubt_friend_request_setter: DoubtFriendRequestSetter | None = None
    group_add_request_reviewer: GroupAddRequestReviewer | None = None
    persistent_qqma_submitter: PersistentQQMASubmitter | None = None
    air_model_task_submitter: AirModelTaskSubmitter | None = None
    qqma_prompt_payload_builder: Callable[..., tuple[dict[str, Any], dict[str, Any]]] | None = None
    group_reply_sender: GroupReplySender | None = None
    private_reply_sender: PrivateReplySender | None = None
    qqma_request_builder: QQMARequestBuilder | None = None
    qqma_turn_context_builder: QQMATurnContextBuilder | None = None
    qqma_reply_generator: QQMAReplyGenerator | None = None
    outbound_text_normalizer: OutboundTextNormalizer | None = None
    persistent_worker_health_probe: Callable[[str, int], dict[str, Any]] | None = None
    existing_persistent_session_model_pinner: Callable[[str, str, str], dict[str, Any]] | None = None
    group_image_sender: Callable[..., dict[str, Any]] | None = None
    group_segments_sender: Callable[..., dict[str, Any]] | None = None
    group_mixed_text_image_sender: Callable[..., dict[str, Any]] | None = None
    image_segment_builder: Callable[..., tuple[dict[str, Any], dict[str, Any]]] | None = None
    message_deleter: MessageDeleter | None = None
    beijing_iso_factory: Callable[[], str] | None = None
    acl_role_members_lookup: AclRoleMembersLookup | None = None
    acl_role_granter: AclRoleMutator | None = None
    acl_role_revoker: AclRoleMutator | None = None

    def self_user_ids(self) -> set[str]:
        """Return the active adapter's account identifiers without a local fallback."""
        if self.self_user_ids_lookup is None:
            raise RuntimeError('adapter_self_identity_unavailable')
        values = self.self_user_ids_lookup()
        if not isinstance(values, set):
            raise RuntimeError('adapter_self_identity_invalid')
        return {str(value).strip() for value in values if str(value).strip().isdigit()}

    def audit(self, event_type: str, **payload: Any) -> None:
        self.audit_event(event_type, dict(payload))

    def resolve_inbound_file(self, file_id: str) -> dict[str, Any]:
        if self.inbound_file_resolver is None:
            raise RuntimeError('inbound file resolver is not configured')
        return self.inbound_file_resolver(str(file_id or ''))

    def public_asset_url(self, path: str) -> str:
        """Return a URL only for a manifest-declared local plugin asset."""
        if self.public_asset_url_resolver is None:
            raise RuntimeError('public asset URL resolver is not configured')
        return str(self.public_asset_url_resolver(str(path)) or '')

    def runtime_config(self) -> dict[str, Any]:
        if self.runtime_config_loader is None:
            raise RuntimeError('runtime config loader is not configured')
        value = self.runtime_config_loader()
        return dict(value) if isinstance(value, dict) else {}

    def feature_groups(self, feature: str) -> list[str]:
        if self.feature_group_lookup is None:
            raise RuntimeError('feature group lookup is not configured')
        return [str(group_id).strip() for group_id in self.feature_group_lookup(str(feature)) if str(group_id).strip()]

    def feature_enabled(self, group_id: str, feature: str) -> bool:
        if self.feature_enabled_lookup is None:
            raise RuntimeError('feature enabled lookup is not configured')
        return bool(self.feature_enabled_lookup(str(group_id), str(feature)))

    def is_leader_or_above(self, user_id: str) -> bool:
        if self.leader_or_above_lookup is None:
            raise RuntimeError('leader role lookup is not configured')
        return bool(self.leader_or_above_lookup(str(user_id)))

    def is_system_master(self, user_id: str) -> bool:
        if self.system_master_lookup is None:
            raise RuntimeError('system master lookup is not configured')
        return bool(self.system_master_lookup(str(user_id)))

    def group_member_info(self, group_id: str, user_id: str, *, refresh: bool = False) -> dict[str, Any]:
        """Return one SnowLuma-backed member fact without exposing a client."""
        if self.group_member_info_lookup is None:
            raise RuntimeError('group member info lookup is not configured')
        value = self.group_member_info_lookup(str(group_id), str(user_id), bool(refresh))
        return dict(value) if isinstance(value, dict) else {}

    def set_group_card(self, group_id: str, user_id: str, card: str, *, timeout_seconds: int = 12) -> dict[str, Any]:
        """Update a member card through the configured QQ transport adapter."""
        if self.group_card_setter is None:
            raise RuntimeError('group card setter is not configured')
        value = self.group_card_setter(str(group_id), str(user_id), str(card), int(timeout_seconds))
        return dict(value) if isinstance(value, dict) else {}

    def list_doubt_friend_requests(self, count: int) -> dict[str, Any]:
        if self.doubt_friend_request_lister is None:
            raise RuntimeError('doubt friend request lister is not configured')
        value = self.doubt_friend_request_lister(int(count))
        return dict(value) if isinstance(value, dict) else {}

    def list_group_system_messages(self, *, timeout_seconds: int = 12) -> dict[str, Any]:
        if self.group_system_message_lister is None:
            raise RuntimeError('group system message lister is not configured')
        value = self.group_system_message_lister(int(timeout_seconds))
        return dict(value) if isinstance(value, dict) else {}

    def kick_group_member(self, group_id: str, user_id: str, *, reject_add_request: bool, timeout_seconds: int = 12) -> dict[str, Any]:
        if self.group_member_kicker is None:
            raise RuntimeError('group member kicker is not configured')
        value = self.group_member_kicker(str(group_id), str(user_id), bool(reject_add_request), int(timeout_seconds))
        return dict(value) if isinstance(value, dict) else {}

    def set_friend_add_request(self, flag: str, *, approve: bool, remark: str) -> dict[str, Any]:
        if self.friend_request_setter is None:
            raise RuntimeError('friend request setter is not configured')
        value = self.friend_request_setter(str(flag), bool(approve), str(remark))
        return dict(value) if isinstance(value, dict) else {}

    def set_doubt_friends_add_request(self, flag: str, *, approve: bool) -> dict[str, Any]:
        if self.doubt_friend_request_setter is None:
            raise RuntimeError('doubt friend request setter is not configured')
        value = self.doubt_friend_request_setter(str(flag), bool(approve))
        return dict(value) if isinstance(value, dict) else {}

    def review_group_add_request(self, group_id: str, user_id: str, request_id: str, *, approve: bool, reason: str = '') -> dict[str, Any]:
        """Submit one group-add review through the configured QQ adapter."""
        if self.group_add_request_reviewer is None:
            raise RuntimeError('group add request reviewer is not configured')
        value = self.group_add_request_reviewer(
            str(group_id),
            str(user_id),
            str(request_id),
            bool(approve),
            str(reason),
        )
        return dict(value) if isinstance(value, dict) else {}

    def submit_persistent_qqma(self, payload: dict[str, Any], timeout_seconds: int) -> dict[str, Any]:
        if self.persistent_qqma_submitter is None:
            raise RuntimeError('persistent QQMA submitter is not configured')
        value = self.persistent_qqma_submitter(dict(payload), int(timeout_seconds))
        return dict(value) if isinstance(value, dict) else {}

    def submit_air_model_task(
        self,
        payload: dict[str, Any],
        *,
        scene: str,
        user_id: str,
        group_id: str = '',
        message_id: str,
        session_id: str = '',
    ) -> dict[str, Any]:
        """Queue one plugin-initiated turn through AIR's canonical MCP task owner."""
        if self.air_model_task_submitter is None:
            raise RuntimeError('AIR model task submitter is not configured')
        value = self.air_model_task_submitter(
            dict(payload), str(scene), str(user_id), str(group_id),
            str(message_id), str(session_id),
        )
        return dict(value) if isinstance(value, dict) else {}

    def build_qqma_prompt_payload(self, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if self.qqma_prompt_payload_builder is None:
            raise RuntimeError('QQMA prompt payload builder is not configured')
        payload, context = self.qqma_prompt_payload_builder(**kwargs)
        return (
            dict(payload) if isinstance(payload, dict) else {},
            dict(context) if isinstance(context, dict) else {},
        )

    def send_group_reply(self, group_id: str, text: str, *, source: str, context: dict[str, Any], dedupe_ttl_seconds: int, mention_user_ids: list[str] | None = None, mention_sender: bool = False) -> dict[str, Any]:
        if self.group_reply_sender is None:
            raise RuntimeError('group reply sender is not configured')
        value = self.group_reply_sender(
            str(group_id),
            str(text),
            source=str(source),
            context=dict(context),
            dedupe_ttl_seconds=int(dedupe_ttl_seconds),
            mention_user_ids=list(mention_user_ids) if mention_user_ids is not None else None,
            mention_sender=bool(mention_sender),
        )
        return dict(value) if isinstance(value, dict) else {}

    def send_private_reply(self, user_id: str, text: str, *, source: str, context: dict[str, Any], dedupe_ttl_seconds: int = 180) -> dict[str, Any]:
        """Deliver plugin-owned private output through the selected AIR adapter."""
        if self.private_reply_sender is None:
            raise RuntimeError('private reply sender is not configured')
        value = self.private_reply_sender(str(user_id), str(text), source=str(source), context=dict(context), dedupe_ttl_seconds=int(dedupe_ttl_seconds))
        return dict(value) if isinstance(value, dict) else {}

    def build_qqma_request(self, content: str, *, recent: list[dict[str, Any]], user_id: str, role: str = 'user', group_id: str = '', allowed: bool = True) -> dict[str, Any]:
        """Create a normalized model request without importing AIR implementation modules."""
        if self.qqma_request_builder is None:
            raise RuntimeError('QQMA request builder is not configured')
        value = self.qqma_request_builder(
            str(content),
            [dict(item) for item in recent if isinstance(item, dict)],
            str(user_id),
            str(role),
            str(group_id),
            bool(allowed),
        )
        return dict(value) if isinstance(value, dict) else {}

    def prepare_qqma_turn_context(self, **kwargs: Any) -> dict[str, Any]:
        """Resolve framework-owned model-turn policy for a plugin initiated turn."""
        if self.qqma_turn_context_builder is None:
            raise RuntimeError('QQMA turn context builder is not configured')
        value = self.qqma_turn_context_builder(**kwargs)
        return dict(value) if isinstance(value, dict) else {}

    def generate_qqma_reply(self, payload: dict[str, Any], *, timeout_seconds: int) -> dict[str, Any]:
        """Submit one normalized model request through the configured AIR backend."""
        if self.qqma_reply_generator is None:
            raise RuntimeError('QQMA reply generator is not configured')
        value = self.qqma_reply_generator(dict(payload), int(timeout_seconds))
        return dict(value) if isinstance(value, dict) else {}

    def normalize_outbound_text(self, text: str) -> str:
        """Apply the one framework-owned outbound text safety normalizer."""
        if self.outbound_text_normalizer is None:
            raise RuntimeError('outbound text normalizer is not configured')
        return str(self.outbound_text_normalizer(str(text)))

    def probe_persistent_worker(self, worker_url: str, *, timeout_seconds: int = 5) -> dict[str, Any]:
        if self.persistent_worker_health_probe is None:
            raise RuntimeError('persistent worker health probe is not configured')
        value = self.persistent_worker_health_probe(str(worker_url), int(timeout_seconds))
        return dict(value) if isinstance(value, dict) else {}

    def pin_existing_persistent_session_model(self, session_key: str, model: str, provider: str) -> dict[str, Any]:
        if self.existing_persistent_session_model_pinner is None:
            raise RuntimeError('persistent session model pinner is not configured')
        value = self.existing_persistent_session_model_pinner(str(session_key), str(model), str(provider))
        return dict(value) if isinstance(value, dict) else {}

    def send_group_image(self, group_id: str, image_url_or_path: str, **kwargs: Any) -> dict[str, Any]:
        if self.group_image_sender is None:
            raise RuntimeError('group image sender is not configured')
        value = self.group_image_sender(str(group_id), str(image_url_or_path), **kwargs)
        return dict(value) if isinstance(value, dict) else {}

    def send_group_segments(self, group_id: str, segments: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        if self.group_segments_sender is None:
            raise RuntimeError('group segments sender is not configured')
        value = self.group_segments_sender(str(group_id), list(segments), **kwargs)
        return dict(value) if isinstance(value, dict) else {}

    def send_group_mixed_text_image(self, group_id: str, text: str, image_url_or_path: str, **kwargs: Any) -> dict[str, Any]:
        if self.group_mixed_text_image_sender is None:
            raise RuntimeError('group mixed text/image sender is not configured')
        value = self.group_mixed_text_image_sender(str(group_id), str(text), str(image_url_or_path), **kwargs)
        return dict(value) if isinstance(value, dict) else {}

    def build_image_segment(self, image_url_or_path: str, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if self.image_segment_builder is None:
            raise RuntimeError('image segment builder is not configured')
        segment, metadata = self.image_segment_builder(str(image_url_or_path), **kwargs)
        return (dict(segment) if isinstance(segment, dict) else {}, dict(metadata) if isinstance(metadata, dict) else {})

    def delete_message(self, message_id: str, *, group_id: str = '', user_id: str = '') -> dict[str, Any]:
        """Delete one QQ message through the selected transport adapter."""
        if self.message_deleter is None:
            raise RuntimeError('message deleter is not configured')
        value = self.message_deleter(str(message_id), str(group_id), str(user_id))
        return dict(value) if isinstance(value, dict) else {}

    def beijing_iso(self) -> str:
        if self.beijing_iso_factory is None:
            raise RuntimeError('beijing ISO clock is not configured')
        return str(self.beijing_iso_factory() or '')

    def acl_role_members(self, role: str) -> list[str]:
        if self.acl_role_members_lookup is None:
            raise RuntimeError('ACL role members lookup is not configured')
        return [str(user_id) for user_id in self.acl_role_members_lookup(str(role))]

    def grant_acl_role(self, user_id: str, role: str) -> None:
        if self.acl_role_granter is None:
            raise RuntimeError('ACL role granter is not configured')
        self.acl_role_granter(str(user_id), str(role))

    def revoke_acl_role(self, user_id: str, role: str) -> None:
        if self.acl_role_revoker is None:
            raise RuntimeError('ACL role revoker is not configured')
        self.acl_role_revoker(str(user_id), str(role))
