from __future__ import annotations

import asyncio
import copy
import importlib
import inspect
import json
import os
import re
import threading
import time
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from alyx_plugin_sdk import PluginContext, PluginManifest, PluginResult, PluginResultType, PluginServices


_LIFECYCLE_CHECKPOINTS = frozenset({
    'startup.plugins',
    'shutdown.plugins',
})
_LIFECYCLE_POLICIES = frozenset({'fatal', 'audit', 'ignore'})
_LIFECYCLE_VALUE_TYPES = frozenset({'mapping', 'nonempty_string'})
_VERSIONED_OPERATION = re.compile(r'^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*\.v[1-9][0-9]*$')
_HTTP_CAPABILITY = re.compile(r'^[a-z][a-z0-9-]{0,79}$')
_HTTP_ERROR_TOKEN = re.compile(r'^[a-z][a-z0-9_]{0,79}$')
_PUBLIC_ASSET_NAME = re.compile(r'^[a-z][a-z0-9-]{0,79}$')
_PUBLIC_ASSET_PATH = re.compile(r'^[a-z][a-z0-9_-]{0,79}$')
_EXTERNAL_WEBHOOK = re.compile(r'^[a-z][a-z0-9-]{0,79}/[a-z][a-z0-9-]{0,79}$')
_ONEBOT_INBOUND_HOOKS = frozenset({'request.friend', 'request.group_add', 'notice.group_increase', 'notice.poke_self'})
_HEALTH_PROJECTION_KEY = re.compile(r'^[a-z][a-z0-9_]{0,79}$')
_FRAMEWORK_HEALTH_KEYS = frozenset({'status', 'service', 'qqma_mirror_listener'})
_QQMA_WORKER_CONTEXT_KEY = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
_QQMA_WORKER_CONTEXT_RESERVED_KEYS = frozenset({
    'agent_id', 'attachments', 'content', 'current_speaker', 'current_user_message',
    'extra_system_prompt', 'idempotency_key', 'image_input_mode', 'image_tool_sources',
    'openclaw_identity', 'plugin_contexts', 'plugin_prompt_fragments', 'turn_prompt_context',
    'quoted_context', 'session_key', 'task_type', 'user_profile_context',
})
_ADMITTED_MESSAGE_GATE_RESERVED_RESPONSE_KEYS = frozenset({'accepted', 'handled', 'ignored', 'reason'})
_ADMITTED_MESSAGE_ACTION_RECEIPTS = frozenset({'wrote_boolean'})
_ADMITTED_MESSAGE_ACTION_RECEIPT_FIELD_TYPES = frozenset({'boolean', 'string'})
_ADMITTED_MESSAGE_INGRESS_ROUTER_DELIVERY_MODES = frozenset({'group_reply', 'group_text'})
_ADMITTED_MESSAGE_INGRESS_ROUTER_SOURCE = re.compile(r'^[a-z][a-z0-9_:-]{0,95}$')
_ADMITTED_MESSAGE_TERMINAL_REPLY_MAX_CHARS = 12_000
_ADMITTED_MESSAGE_TERMINAL_PHASES = frozenset({'pre_observation', 'post_context', 'post_plugin'})
_ADMITTED_MESSAGE_TERMINAL_AUDIT_EVENTS_MAX = 16
_ADMITTED_MESSAGE_TERMINAL_AUDIT_BYTES_MAX = 16_384
_POST_PRIMARY_DELIVERY_JOB_ID = re.compile(r'^[A-Za-z0-9:_-]{1,160}$')
_FAIL_CLOSED_TERMINAL_COMMAND_PHASES = frozenset({'pre_gate'})
_FAIL_CLOSED_TERMINAL_COMMAND_PREFIXES_MAX = 16
_FAIL_CLOSED_TERMINAL_COMMAND_PREFIX_MAX_CHARS = 96
_FAIL_CLOSED_TERMINAL_COMMAND_EVENT_TYPE = re.compile(r'^[a-z][a-z0-9_]{0,95}$')
_FAIL_CLOSED_TERMINAL_COMMAND_CONFIG_REPLY = '当前命令处理配置不可用，请稍后再试。'
_POST_NORMALIZATION_MESSAGE_GATE_POLICIES = frozenset({'pass'})
_ROUTER_CAPABILITY_MAX_BYTES = 24_000
_ROUTER_CAPABILITY_MAX_DEPTH = 12
_QQMA_TURN_POLICY_REASON = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
_PRE_QQMA_TERMINAL_REPLY_MAX_CHARS = 12_000
_PRE_QQMA_TERMINAL_COMMAND_PHASES = frozenset({'early', 'late'})
_QQMA_OUTPUT_POSTPROCESSOR_NAME = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
_QQMA_MODEL_OUTPUT_SCHEMA_MAX_BYTES = 24_000
_NON_AT_HANDLER_DISPATCHES = frozenset({'message', 'operation'})
_OUTBOUND_PRESENTATION_TOKEN_NAMESPACE = re.compile(r'^[a-z][a-z0-9_-]{0,31}$')
_NEUTRAL_QQMA_TURN_POLICY = {
    'rate_limit_exempt': False,
    'quota_exempt': False,
    'quota_exempt_reason': '',
}


def _plugin_state_root() -> Path:
    configured = str(os.getenv('ALYX_STATE_ROOT') or '').strip()
    if not configured:
        raise RuntimeError('plugin_state_root_required')
    return Path(configured).expanduser().resolve()


def _resolve_plugin_state_dir(raw_state_dir: str, default_state_dir: Path | None) -> Path | None:
    """Resolve manifest state below AIR's single writable state root."""
    root = _plugin_state_root()
    raw = str(raw_state_dir or '').strip()
    if not raw:
        resolved = default_state_dir.resolve() if default_state_dir else root
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError(f'plugin_default_state_dir_escapes_state_root:{resolved}') from exc
        return resolved
    candidate = Path(raw)
    if candidate.is_absolute():
        raise ValueError(f'plugin_state_dir_must_be_relative:{raw}')
    resolved = (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f'plugin_state_dir_escapes_state_root:{raw}') from exc
    return resolved


class ConfiguredPluginLifecycleError(RuntimeError):
    """A manifest-declared lifecycle operation failed under a fatal policy."""


class ConfiguredPluginHttpCapabilityError(ValueError):
    """A manifest-declared internal HTTP capability is malformed or ambiguous."""


class ConfiguredPluginExternalWebhookError(ValueError):
    """A manifest-declared public webhook is malformed or ambiguous."""


class ConfiguredPluginOneBotInboundHookError(ValueError):
    """A manifest-declared trusted OneBot inbound hook is malformed or ambiguous."""


class ConfiguredPluginHealthProjectionError(ValueError):
    """A manifest-declared health projection is malformed or conflicts."""


class ConfiguredPluginAdmittedMessageIngressGateError(ValueError):
    """A manifest-declared post-admission message gate is malformed or conflicts."""


class ConfiguredPluginAdmittedMessageActionError(ValueError):
    """A manifest-declared post-normalization message action is malformed or ambiguous."""


class ConfiguredPluginAdmittedMessageIngressRouterError(ValueError):
    """A manifest-declared admitted group-message router is malformed or ambiguous."""


class ConfiguredPluginAdmittedMessageTerminalHandlerError(ValueError):
    """A manifest-declared post-admission terminal handler is malformed or ambiguous."""


class ConfiguredPluginFailClosedTerminalCommandError(ValueError):
    """A manifest-declared fail-closed terminal command is malformed or ambiguous."""


class ConfiguredPluginRouterCapabilityError(ValueError):
    """A manifest-declared generic router capability is malformed or ambiguous."""


class ConfiguredPluginPostNormalizationMessageGateError(ValueError):
    """A manifest-declared post-normalization message gate is malformed or ambiguous."""


class ConfiguredPluginQQMATurnPolicyError(ValueError):
    """A manifest-declared QQMA turn policy is malformed or ambiguous."""


class ConfiguredPluginQQMATurnEntitlementError(ValueError):
    """A manifest-declared QQMA turn-entitlement provider is invalid."""


class ConfiguredPluginPreQQMATerminalCommandError(ValueError):
    """A manifest-declared pre-QQMA terminal command is malformed or ambiguous."""


class ConfiguredPluginNonAtHandlerError(ValueError):
    """A manifest-declared non-@ command handler is malformed or ambiguous."""


class ConfiguredPluginPublicAssetError(ValueError):
    """A manifest-declared public asset root is malformed or ambiguous."""


class ConfiguredPluginPresentationTokenError(ValueError):
    """A manifest-declared outbound presentation-token resolver is invalid."""


@dataclass(frozen=True, slots=True)
class ConfiguredPluginPublicAssetRoot:
    plugin: str
    name: str
    root: Path
    public_path: str
    outbound: bool
    enabled: bool


@dataclass(frozen=True, slots=True)
class ConfiguredPluginLifecycleReceipt:
    plugin: str
    phase: str
    checkpoint: str
    operation: str
    classification: str
    policy: str
    decision: dict[str, Any] | None = None
    error_type: str = ''


def _lifecycle_error(message: str) -> ValueError:
    return ValueError(f'configured_plugin_lifecycle_invalid: {message}')


@dataclass(slots=True)
class LoadedPlugin:
    manifest: PluginManifest
    instance: Any

    @property
    def name(self) -> str:
        return str(getattr(self.instance, 'name', self.manifest.name) or self.manifest.name)

    @property
    def priority(self) -> int:
        return int(getattr(self.instance, 'priority', self.manifest.priority) or self.manifest.priority)


@dataclass(slots=True)
class PluginEventOutcome:
    """One listener result from a non-short-circuiting plugin event broadcast."""

    plugin: str
    result: PluginResult


@dataclass
class PluginHost:
    manifests: list[PluginManifest]
    services: PluginServices = field(default_factory=PluginServices)
    plugins: list[LoadedPlugin] = field(default_factory=list)
    _manifest_positions: dict[str, int] = field(default_factory=dict, init=False, repr=False)
    _loading: set[str] = field(default_factory=set, init=False, repr=False)
    _load_lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        # The manifest declaration is the canonical tie-breaker.  A plugin can
        # be target-loaded at any time by framework lifecycle code, so insertion
        # order is not a valid execution policy for equal priorities.
        self._manifest_positions = {
            manifest.name: position
            for position, manifest in enumerate(self.manifests)
        }

    def _manifest_position(self, name: str) -> int:
        return self._manifest_positions.get(name, len(self._manifest_positions))

    def _manifest_order_key(self, manifest: PluginManifest) -> tuple[int, int, str]:
        return (int(manifest.priority), self._manifest_position(manifest.name), manifest.name)

    def _loaded_order_key(self, loaded: LoadedPlugin) -> tuple[int, int, str]:
        # The name fallback is only relevant to synthetic test plugins that do
        # not originate in this configured host; configured plugins always use
        # their immutable manifest position above.
        manifest = getattr(loaded, 'manifest', None)
        manifest_name = str(getattr(manifest, 'name', getattr(loaded, 'name', '')) or '')
        return (int(loaded.priority), self._manifest_position(manifest_name), manifest_name)

    def _sort_loaded_plugins(self) -> None:
        self.plugins.sort(key=self._loaded_order_key)

    def _loaded_plugin(self, manifest_name: str) -> LoadedPlugin | None:
        return next((item for item in self.plugins if getattr(getattr(item, 'manifest', None), 'name', None) == manifest_name), None)

    def load(self) -> None:
        """Load every enabled configured plugin exactly once, in configured priority order."""
        for manifest in self.manifests:
            if manifest.enabled:
                self.get_plugin(manifest.name)
        self._sort_loaded_plugins()

    def _load_manifest(self, manifest: PluginManifest) -> LoadedPlugin:
        module = importlib.import_module(manifest.module)
        factory = getattr(module, manifest.factory)
        plugin_services = PluginServices(
            config=manifest.config,
            state_dir=_resolve_plugin_state_dir(manifest.state_dir, self.services.state_dir),
            logger=self.services.logger, framework=self.services.framework, transport=self.services.transport, backend=self.services.backend,
            storage=self.services.storage, scheduler=self.services.scheduler, media=self.services.media,
            economy=self.services.economy, memory=self.services.memory, profile=self.services.profile, multimodal=self.services.multimodal,
            qqma_prompt_fragment_collector=self.services.qqma_prompt_fragment_collector,
            non_at_handler_selector=self.dispatch_configured_non_at_handlers,
            service_lookup=self.get_service,
        )
        plugin = factory(manifest.config, plugin_services)
        setup = getattr(plugin, 'setup', None)
        if callable(setup):
            setup(plugin_services)
        return LoadedPlugin(manifest=manifest, instance=plugin)

    def get_plugin(self, name: str) -> Any | None:
        """Target-load one enabled configured plugin without loading the full chain."""
        with self._load_lock:
            target = str(name or '').strip()
            if not target:
                return None
            for loaded in self.plugins:
                if loaded.manifest.enabled and loaded.manifest.name == target:
                    return loaded.instance
            manifest = next((item for item in self.manifests if item.enabled and item.name == target), None)
            if manifest is None:
                return None
            if target in self._loading:
                chain = ' -> '.join([*sorted(self._loading), target])
                raise RuntimeError(f'plugin_dependency_cycle: {chain}')
            self._loading.add(target)
            try:
                for dependency in manifest.depends_on:
                    if self.get_plugin(dependency) is None:
                        raise RuntimeError(f'plugin_dependency_unavailable: {target} -> {dependency}')
                loaded = self._load_manifest(manifest)
                self.plugins.append(loaded)
                self._sort_loaded_plugins()
                return loaded.instance
            finally:
                self._loading.discard(target)

    def get_service(self, name: str) -> Any | None:
        """Return a plugin-owned typed service with target-only lazy loading."""
        plugin = self.get_plugin(name)
        if plugin is None:
            return None
        return getattr(plugin, 'service', plugin)

    def _public_asset_project_root(self) -> Path:
        bridge_root = getattr(self.services.framework, 'project_root', None)
        if bridge_root:
            return Path(bridge_root).resolve()
        configured_root = str(os.environ.get('ALYX_REPO_ROOT') or '').strip()
        if configured_root:
            return Path(configured_root).expanduser().resolve()
        return Path(__file__).resolve().parents[1]

    def configured_public_asset_roots(self) -> list[ConfiguredPluginPublicAssetRoot]:
        """Return the one validated public-asset registry for configured plugins.

        Declarations are validated even for disabled plugins. That prevents a
        latent duplicate or overlap from becoming a different policy merely by
        toggling a plugin later.
        """
        project_root = self._public_asset_project_root()
        declared: list[ConfiguredPluginPublicAssetRoot] = []
        for manifest in self.manifests:
            raw_roots = manifest.public_asset_roots
            if raw_roots is None:
                continue
            if not isinstance(raw_roots, list):
                raise ConfiguredPluginPublicAssetError(f'public_asset_roots_not_list:{manifest.name}')
            for raw_spec in raw_roots:
                if not isinstance(raw_spec, dict) or set(raw_spec) != {'name', 'root', 'public_path', 'outbound'}:
                    raise ConfiguredPluginPublicAssetError(f'public_asset_root_spec_invalid:{manifest.name}')
                name = str(raw_spec.get('name') or '').strip()
                root_text = str(raw_spec.get('root') or '').strip()
                public_path = str(raw_spec.get('public_path') or '').strip()
                outbound = raw_spec.get('outbound')
                if not _PUBLIC_ASSET_NAME.fullmatch(name) or not _PUBLIC_ASSET_PATH.fullmatch(public_path):
                    raise ConfiguredPluginPublicAssetError(f'public_asset_root_name_invalid:{manifest.name}')
                if not isinstance(outbound, bool):
                    raise ConfiguredPluginPublicAssetError(f'public_asset_root_outbound_invalid:{manifest.name}:{name}')
                root_path = Path(root_text)
                if not root_text or root_path.is_absolute() or '\\' in root_text or any(part in {'', '.', '..'} for part in root_path.parts):
                    raise ConfiguredPluginPublicAssetError(f'public_asset_root_path_invalid:{manifest.name}:{name}')
                root = (project_root / root_path).resolve()
                try:
                    root.relative_to(project_root)
                except ValueError as exc:
                    raise ConfiguredPluginPublicAssetError(f'public_asset_root_path_invalid:{manifest.name}:{name}') from exc
                declared.append(ConfiguredPluginPublicAssetRoot(
                    plugin=manifest.name,
                    name=name,
                    root=root,
                    public_path=public_path,
                    outbound=outbound,
                    enabled=manifest.enabled,
                ))
        names: set[str] = set()
        public_paths: set[str] = set()
        for item in declared:
            if item.name in names or item.public_path in public_paths:
                raise ConfiguredPluginPublicAssetError(f'public_asset_root_ambiguous:{item.name}')
            names.add(item.name)
            public_paths.add(item.public_path)
        for index, current in enumerate(declared):
            for other in declared[index + 1:]:
                try:
                    other.root.relative_to(current.root)
                except ValueError:
                    pass
                else:
                    raise ConfiguredPluginPublicAssetError(f'public_asset_root_overlap:{current.name}:{other.name}')
                try:
                    current.root.relative_to(other.root)
                except ValueError:
                    pass
                else:
                    raise ConfiguredPluginPublicAssetError(f'public_asset_root_overlap:{current.name}:{other.name}')
        return declared

    def resolve_configured_public_asset(self, asset_name: str, file_path: str) -> Path | None:
        name = str(asset_name or '').strip()
        raw_path = str(file_path or '')
        if not _PUBLIC_ASSET_PATH.fullmatch(name) or not raw_path or '%' in raw_path or '\\' in raw_path:
            return None
        relative = Path(raw_path)
        if relative.is_absolute() or any(part in {'', '.', '..'} for part in relative.parts):
            return None
        matches = [item for item in self.configured_public_asset_roots() if item.enabled and item.public_path == name]
        if len(matches) != 1:
            return None
        root = matches[0].root
        candidate = (root / relative).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            return None
        return candidate if candidate.exists() and candidate.is_file() else None

    def outbound_public_asset_url(self, local_path: str, public_base_url: str) -> str | None:
        raw_path = str(local_path or '').strip()
        if not raw_path:
            return None
        try:
            candidate = Path(raw_path).resolve()
        except (OSError, ValueError):
            return None
        if not candidate.exists() or not candidate.is_file():
            return None
        parsed = urlsplit(str(public_base_url or '').strip())
        if parsed.scheme not in {'http', 'https'} or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {'', '/'}:
            return None
        matches: list[tuple[ConfiguredPluginPublicAssetRoot, Path]] = []
        for item in self.configured_public_asset_roots():
            if not item.enabled or not item.outbound:
                continue
            try:
                matches.append((item, candidate.relative_to(item.root)))
            except ValueError:
                continue
        if len(matches) != 1:
            return None
        item, relative = matches[0]
        return f'{parsed.scheme}://{parsed.netloc}/static/{item.public_path}/{relative.as_posix()}'

    def _configured_http_capability(self, capability: str) -> tuple[PluginManifest, str, str, str, str, str, bool] | None:
        target = str(capability or '').strip()
        if not _HTTP_CAPABILITY.fullmatch(target):
            raise ConfiguredPluginHttpCapabilityError('internal_http_capability_name_invalid')
        matches: list[tuple[PluginManifest, str, str, str, str, str, bool]] = []
        for manifest in self.manifests:
            raw_capabilities = manifest.config.get('internal_http_capabilities') if isinstance(manifest.config, dict) else None
            if raw_capabilities is None:
                continue
            if not isinstance(raw_capabilities, dict):
                raise ConfiguredPluginHttpCapabilityError(f'internal_http_capabilities_not_mapping:{manifest.name}')
            for raw_name, raw_spec in raw_capabilities.items():
                name = str(raw_name or '').strip()
                if not _HTTP_CAPABILITY.fullmatch(name):
                    raise ConfiguredPluginHttpCapabilityError(f'internal_http_capability_name_invalid:{manifest.name}')
                allowed_keys = {'operation', 'request_policy', 'body_policy', 'failure_detail_policy', 'unavailable_response'}
                if not isinstance(raw_spec, dict) or 'operation' not in raw_spec or set(raw_spec) - allowed_keys:
                    raise ConfiguredPluginHttpCapabilityError(f'internal_http_capability_spec_invalid:{manifest.name}:{name}')
                operation = str(raw_spec.get('operation') or '').strip()
                if not _VERSIONED_OPERATION.fullmatch(operation) or not operation.startswith(f'{manifest.name}.'):
                    raise ConfiguredPluginHttpCapabilityError(f'internal_http_capability_operation_invalid:{manifest.name}:{name}')
                request_policy = str(raw_spec.get('request_policy') or '').strip()
                if 'request_policy' in raw_spec and request_policy != 'strip_private_keys':
                    raise ConfiguredPluginHttpCapabilityError(f'internal_http_capability_request_policy_invalid:{manifest.name}:{name}')
                body_policy = str(raw_spec.get('body_policy') or '').strip()
                if 'body_policy' in raw_spec and body_policy != 'nonmapping_to_empty_mapping':
                    raise ConfiguredPluginHttpCapabilityError(f'internal_http_capability_body_policy_invalid:{manifest.name}:{name}')
                failure_detail_policy = str(raw_spec.get('failure_detail_policy') or '').strip()
                if 'failure_detail_policy' in raw_spec and failure_detail_policy != 'failed_500_detail_300':
                    raise ConfiguredPluginHttpCapabilityError(f'internal_http_capability_failure_detail_policy_invalid:{manifest.name}:{name}')
                unavailable_detail = ''
                if 'unavailable_response' in raw_spec:
                    unavailable_response = raw_spec['unavailable_response']
                    if not isinstance(unavailable_response, dict) or set(unavailable_response) != {'status', 'detail'}:
                        raise ConfiguredPluginHttpCapabilityError(f'internal_http_capability_unavailable_response_invalid:{manifest.name}:{name}')
                    status = unavailable_response.get('status')
                    detail = unavailable_response.get('detail')
                    if (
                        not isinstance(status, int)
                        or isinstance(status, bool)
                        or status != 500
                        or not isinstance(detail, str)
                        or not _HTTP_ERROR_TOKEN.fullmatch(detail)
                    ):
                        raise ConfiguredPluginHttpCapabilityError(f'internal_http_capability_unavailable_response_invalid:{manifest.name}:{name}')
                    unavailable_detail = detail
                if name == target:
                    matches.append((manifest, operation, request_policy, body_policy, failure_detail_policy, unavailable_detail, manifest.enabled))
        enabled_matches = [match for match in matches if match[-1]]
        disabled_matches = [match for match in matches if not match[-1]]
        if len(enabled_matches) > 1 or (not enabled_matches and len(disabled_matches) > 1):
            raise ConfiguredPluginHttpCapabilityError(f'internal_http_capability_ambiguous:{target}')
        if enabled_matches:
            return enabled_matches[0]
        return disabled_matches[0] if disabled_matches else None

    @staticmethod
    def _configured_http_capability_unavailable(detail: str) -> PluginResult:
        if not detail:
            return PluginResult.pass_(reason='internal_http_capability_unavailable')
        return PluginResult.reply_('', payload={
            'decision': {'outcome': 'http_failed', 'status': 500, 'detail': detail},
        })

    def dispatch_configured_http_capability(self, capability: str, body: Any) -> PluginResult:
        """Dispatch exactly one manifest-declared internal HTTP capability.

        Capabilities are a target-only transport contract.  They never use
        broadcast events and the framework owns no endpoint-to-plugin map.
        """
        resolved = self._configured_http_capability(capability)
        if resolved is None:
            return PluginResult.pass_(reason='internal_http_capability_unavailable')
        manifest, operation, request_policy, body_policy, failure_detail_policy, unavailable_detail, enabled = resolved
        if not enabled:
            return self._configured_http_capability_unavailable(unavailable_detail)
        if not isinstance(body, dict):
            if body_policy != 'nonmapping_to_empty_mapping':
                raise TypeError('internal_http_capability_body_must_be_mapping')
            request: dict[str, Any] = {}
        else:
            request = dict(body)
        if request_policy == 'strip_private_keys':
            request = {key: value for key, value in request.items() if not str(key).startswith('_')}
        try:
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                '_alyx_internal_operation': operation,
                '_alyx_internal_payload': {'request': request, 'capability': str(capability or '').strip()},
            }))
        except Exception as exc:
            self.services.audit('configured_http_capability_dispatch_error', capability=str(capability or '').strip(), error_type=exc.__class__.__name__)
            return self._configured_http_capability_unavailable(unavailable_detail)
        if result.type == PluginResultType.PASS:
            return self._configured_http_capability_unavailable(unavailable_detail)
        result.payload['_alyx_internal_http_failure_detail_policy'] = failure_detail_policy
        result.payload.pop('_alyx_internal_http_unavailable_response', None)
        return result

    def _configured_external_webhook(self, webhook: str) -> tuple[PluginManifest, str, str, str, str, bool] | None:
        target = str(webhook or '').strip()
        if not _EXTERNAL_WEBHOOK.fullmatch(target):
            return None
        matches: list[tuple[PluginManifest, str, str, str, str, bool]] = []
        for manifest in self.manifests:
            raw_webhooks = manifest.config.get('external_webhooks') if isinstance(manifest.config, dict) else None
            if raw_webhooks is None:
                continue
            if not isinstance(raw_webhooks, dict):
                raise ConfiguredPluginExternalWebhookError(f'external_webhooks_not_mapping:{manifest.name}')
            for raw_name, raw_spec in raw_webhooks.items():
                name = str(raw_name or '').strip()
                if not _EXTERNAL_WEBHOOK.fullmatch(name):
                    raise ConfiguredPluginExternalWebhookError(f'external_webhook_name_invalid:{manifest.name}')
                allowed_keys = {'operation', 'body_policy', 'query_policy', 'unavailable_response'}
                if not isinstance(raw_spec, dict) or set(raw_spec) != allowed_keys:
                    raise ConfiguredPluginExternalWebhookError(f'external_webhook_spec_invalid:{manifest.name}:{name}')
                operation = str(raw_spec.get('operation') or '').strip()
                if not _VERSIONED_OPERATION.fullmatch(operation) or not operation.startswith(f'{manifest.name}.'):
                    raise ConfiguredPluginExternalWebhookError(f'external_webhook_operation_invalid:{manifest.name}:{name}')
                body_policy = str(raw_spec.get('body_policy') or '').strip()
                if body_policy != 'nonmapping_to_empty_mapping':
                    raise ConfiguredPluginExternalWebhookError(f'external_webhook_body_policy_invalid:{manifest.name}:{name}')
                query_policy = str(raw_spec.get('query_policy') or '').strip()
                if query_policy != 'dry_run_legacy_truthy':
                    raise ConfiguredPluginExternalWebhookError(f'external_webhook_query_policy_invalid:{manifest.name}:{name}')
                unavailable_response = raw_spec.get('unavailable_response')
                if not isinstance(unavailable_response, dict) or set(unavailable_response) != {'status', 'detail'}:
                    raise ConfiguredPluginExternalWebhookError(f'external_webhook_unavailable_response_invalid:{manifest.name}:{name}')
                status = unavailable_response.get('status')
                detail = unavailable_response.get('detail')
                if (
                    not isinstance(status, int)
                    or isinstance(status, bool)
                    or status != 500
                    or not isinstance(detail, str)
                    or not _HTTP_ERROR_TOKEN.fullmatch(detail)
                ):
                    raise ConfiguredPluginExternalWebhookError(f'external_webhook_unavailable_response_invalid:{manifest.name}:{name}')
                if name == target:
                    matches.append((manifest, operation, body_policy, query_policy, detail, manifest.enabled))
        enabled_matches = [match for match in matches if match[-1]]
        disabled_matches = [match for match in matches if not match[-1]]
        if len(enabled_matches) > 1 or (not enabled_matches and len(disabled_matches) > 1):
            raise ConfiguredPluginExternalWebhookError(f'external_webhook_ambiguous:{target}')
        if enabled_matches:
            return enabled_matches[0]
        return disabled_matches[0] if disabled_matches else None

    @staticmethod
    def _configured_external_webhook_unavailable(detail: str) -> PluginResult:
        return PluginResult.reply_('', payload={'decision': {
            'outcome': 'failed',
            'detail': detail,
            'error_type': 'configured_plugin_external_webhook_unavailable',
        }})

    def dispatch_configured_external_webhook(self, webhook: str, body: Any, query: dict[str, Any] | None = None) -> PluginResult:
        """Dispatch exactly one manifest-declared public webhook to its owner.

        This registry is intentionally distinct from internal HTTP capabilities:
        public ingress has its own closed URL, body, query, and receipt contract.
        """
        resolved = self._configured_external_webhook(webhook)
        if resolved is None:
            return PluginResult.pass_(reason='external_webhook_unavailable')
        manifest, operation, body_policy, query_policy, unavailable_detail, enabled = resolved
        if not enabled:
            return self._configured_external_webhook_unavailable(unavailable_detail)
        request = dict(body) if isinstance(body, dict) else {}
        if body_policy != 'nonmapping_to_empty_mapping':
            raise AssertionError('validated external webhook body policy changed unexpectedly')
        raw_query = dict(query) if isinstance(query, dict) else {}
        if query_policy != 'dry_run_legacy_truthy':
            raise AssertionError('validated external webhook query policy changed unexpectedly')
        normalized_query = {
            'dry_run': str(raw_query.get('dry_run') or '').strip().lower() in {'1', 'true', 'yes'},
        }
        try:
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                '_alyx_internal_operation': operation,
                '_alyx_internal_payload': {
                    'request': request,
                    'webhook': str(webhook or '').strip(),
                    'query': normalized_query,
                },
            }))
        except Exception as exc:
            self.services.audit('configured_external_webhook_dispatch_error', webhook=str(webhook or '').strip(), error_type=exc.__class__.__name__)
            return self._configured_external_webhook_unavailable(unavailable_detail)
        if result.type == PluginResultType.PASS:
            return self._configured_external_webhook_unavailable(unavailable_detail)
        return result

    @staticmethod
    def _onebot_inbound_hook_response(status: int, body: dict[str, Any]) -> PluginResult:
        return PluginResult.reply_('', payload={'decision': {
            'outcome': 'onebot_inbound_hook_response', 'status': status, 'body': body,
        }})

    @staticmethod
    def _onebot_inbound_hook_response_spec(raw: Any, error: str) -> tuple[int, dict[str, Any]]:
        if not isinstance(raw, dict) or set(raw) != {'status', 'body'}:
            raise ConfiguredPluginOneBotInboundHookError(error)
        status = raw.get('status')
        body = raw.get('body')
        if not isinstance(status, int) or isinstance(status, bool) or not 100 <= status <= 599 or not isinstance(body, dict):
            raise ConfiguredPluginOneBotInboundHookError(error)
        return status, dict(body)

    def _configured_onebot_inbound_hook(self, hook: str) -> tuple[PluginManifest, str, tuple[int, dict[str, Any]], bool] | None:
        target = str(hook or '').strip()
        if target not in _ONEBOT_INBOUND_HOOKS:
            return None
        matches: list[tuple[PluginManifest, str, tuple[int, dict[str, Any]], bool]] = []
        for manifest in self.manifests:
            raw_hooks = manifest.config.get('onebot_inbound_hooks') if isinstance(manifest.config, dict) else None
            if raw_hooks is None:
                continue
            if not isinstance(raw_hooks, dict):
                raise ConfiguredPluginOneBotInboundHookError(f'onebot_inbound_hooks_not_mapping:{manifest.name}')
            for raw_name, raw_spec in raw_hooks.items():
                name = str(raw_name or '').strip()
                if name not in _ONEBOT_INBOUND_HOOKS:
                    raise ConfiguredPluginOneBotInboundHookError(f'onebot_inbound_hook_name_invalid:{manifest.name}')
                if not isinstance(raw_spec, dict) or set(raw_spec) != {'operation', 'unavailable_response'}:
                    raise ConfiguredPluginOneBotInboundHookError(f'onebot_inbound_hook_spec_invalid:{manifest.name}:{name}')
                operation = str(raw_spec.get('operation') or '').strip()
                if not _VERSIONED_OPERATION.fullmatch(operation) or not operation.startswith(f'{manifest.name}.'):
                    raise ConfiguredPluginOneBotInboundHookError(f'onebot_inbound_hook_operation_invalid:{manifest.name}:{name}')
                unavailable_response = self._onebot_inbound_hook_response_spec(
                    raw_spec.get('unavailable_response'),
                    f'onebot_inbound_hook_unavailable_response_invalid:{manifest.name}:{name}',
                )
                if name == target:
                    matches.append((manifest, operation, unavailable_response, manifest.enabled))
        enabled_matches = [match for match in matches if match[-1]]
        disabled_matches = [match for match in matches if not match[-1]]
        if len(enabled_matches) > 1 or (not enabled_matches and len(disabled_matches) > 1):
            raise ConfiguredPluginOneBotInboundHookError(f'onebot_inbound_hook_ambiguous:{target}')
        if enabled_matches:
            return enabled_matches[0]
        return disabled_matches[0] if disabled_matches else None

    def _project_onebot_inbound_hook(self, unavailable_response: tuple[int, dict[str, Any]], result: PluginResult) -> PluginResult:
        routed = result.to_legacy()
        decision = routed.get('decision') if isinstance(routed, dict) else None
        if isinstance(decision, dict) and set(decision) == {'outcome', 'status', 'body'} and decision.get('outcome') == 'onebot_inbound_hook_response':
            try:
                status, body = self._onebot_inbound_hook_response_spec(
                    {'status': decision.get('status'), 'body': decision.get('body')},
                    'onebot_inbound_hook_plugin_response_invalid',
                )
            except ConfiguredPluginOneBotInboundHookError:
                pass
            else:
                return self._onebot_inbound_hook_response(status, body)
        status, body = unavailable_response
        return self._onebot_inbound_hook_response(status, body)

    def dispatch_configured_onebot_inbound_hook(
        self,
        hook: str,
        event: Any,
        transport: str,
        *,
        dry_run: bool = False,
        effective_self_id: str = '',
    ) -> PluginResult:
        """Target-dispatch one trusted adapter event under a closed manifest contract."""
        resolved = self._configured_onebot_inbound_hook(hook)
        if resolved is None:
            return PluginResult.pass_(reason='onebot_inbound_hook_unavailable')
        manifest, operation, unavailable_response, enabled = resolved
        if not enabled:
            return self._onebot_inbound_hook_response(*unavailable_response)
        try:
            payload = {
                'event': dict(event) if isinstance(event, dict) else {},
                'hook': str(hook or '').strip(),
                'transport': str(transport or '').strip(),
            }
            if dry_run:
                payload['dry_run'] = True
            normalized_self_id = str(effective_self_id or '').strip()
            if normalized_self_id:
                payload['effective_self_id'] = normalized_self_id
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                '_alyx_internal_operation': operation,
                '_alyx_internal_payload': payload,
            }))
        except Exception as exc:
            self.services.audit('configured_onebot_inbound_hook_dispatch_error', hook=str(hook or '').strip(), error_type=exc.__class__.__name__)
            return self._onebot_inbound_hook_response(*unavailable_response)
        if result.type == PluginResultType.PASS:
            return self._onebot_inbound_hook_response(*unavailable_response)
        return self._project_onebot_inbound_hook(unavailable_response, result)

    def dispatch_named_message(self, name: str, context: PluginContext) -> PluginResult:
        """Dispatch only to the named enabled configured plugin; missing targets PASS."""
        target = str(name or '').strip()
        plugin = self.get_plugin(target)
        if plugin is not None:
            handler = getattr(plugin, 'on_message', None)
            if callable(handler):
                try:
                    result = handler(context)
                except Exception as exc:
                    self.services.audit('plugin_dispatch_error', plugin=target, error_type=exc.__class__.__name__, error=str(exc)[:300])
                else:
                    if result is not None:
                        if not isinstance(result, PluginResult):
                            result = PluginResult.from_legacy(result, plugin=target)
                        if not result.plugin:
                            result.plugin = target
                        if result.type != PluginResultType.PASS:
                            self.services.audit('plugin_dispatch_handled', plugin=target, result_type=result.type.value, message_id=context.message_id, group_id=context.group_id, user_id=context.user_id, reason=result.reason)
                            return result
        self.services.audit('plugin_dispatch_passed', message_id=context.message_id, group_id=context.group_id, user_id=context.user_id, reason='named_plugin_not_handled')
        return PluginResult.pass_(reason='named_plugin_not_handled')

    def _validate_non_at_handler_spec(self, manifest: PluginManifest) -> dict[str, Any] | None:
        raw = manifest.config.get('non_at_handler') if isinstance(manifest.config, dict) else None
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise ConfiguredPluginNonAtHandlerError(f'non_at_handler_spec_invalid:{manifest.name}')
        required = {
            'handler_id', 'order', 'dispatch', 'source', 'reason',
            'mention_sender', 'extract_leading_mentions', 'media_first',
        }
        allowed = required | {'operation', 'timing_audit_prefix', 'terminal_on_failure'}
        if set(raw) - allowed or not required.issubset(raw):
            raise ConfiguredPluginNonAtHandlerError(f'non_at_handler_fields_invalid:{manifest.name}')
        handler_id = raw.get('handler_id')
        source = raw.get('source')
        reason = raw.get('reason')
        dispatch = raw.get('dispatch')
        order = raw.get('order')
        if not all(isinstance(value, str) and _HTTP_ERROR_TOKEN.fullmatch(value) for value in (handler_id, source, reason)):
            raise ConfiguredPluginNonAtHandlerError(f'non_at_handler_token_invalid:{manifest.name}')
        if isinstance(order, bool) or not isinstance(order, int):
            raise ConfiguredPluginNonAtHandlerError(f'non_at_handler_order_invalid:{manifest.name}')
        if dispatch not in _NON_AT_HANDLER_DISPATCHES:
            raise ConfiguredPluginNonAtHandlerError(f'non_at_handler_dispatch_invalid:{manifest.name}')
        if any(type(raw.get(key)) is not bool for key in ('mention_sender', 'extract_leading_mentions', 'media_first')):
            raise ConfiguredPluginNonAtHandlerError(f'non_at_handler_delivery_invalid:{manifest.name}')
        operation = raw.get('operation')
        if dispatch == 'operation':
            if (
                not isinstance(operation, str)
                or not _VERSIONED_OPERATION.fullmatch(operation)
                or not operation.startswith(f'{manifest.name}.')
            ):
                raise ConfiguredPluginNonAtHandlerError(f'non_at_handler_operation_invalid:{manifest.name}')
        elif operation is not None:
            raise ConfiguredPluginNonAtHandlerError(f'non_at_handler_message_operation_invalid:{manifest.name}')
        timing_audit_prefix = raw.get('timing_audit_prefix', '')
        if not isinstance(timing_audit_prefix, str) or (timing_audit_prefix and not _HTTP_ERROR_TOKEN.fullmatch(timing_audit_prefix)):
            raise ConfiguredPluginNonAtHandlerError(f'non_at_handler_timing_invalid:{manifest.name}')
        terminal_on_failure = raw.get('terminal_on_failure', False)
        if type(terminal_on_failure) is not bool:
            raise ConfiguredPluginNonAtHandlerError(f'non_at_handler_failure_policy_invalid:{manifest.name}')
        return {
            'handler_id': handler_id,
            'plugin': manifest.name,
            'order': order,
            'dispatch': dispatch,
            'operation': operation if dispatch == 'operation' else None,
            'source': source,
            'reason': reason,
            'mention_sender': raw['mention_sender'],
            'extract_leading_mentions': raw['extract_leading_mentions'],
            'media_first': raw['media_first'],
            'timing_audit_prefix': timing_audit_prefix,
            'terminal_on_failure': terminal_on_failure,
            'manifest_position': self._manifest_position(manifest.name),
        }

    def configured_non_at_handlers(self) -> list[dict[str, Any]]:
        """Return the enabled, manifest-owned ordered local command registry."""
        declarations: list[dict[str, Any]] = []
        for manifest in self.manifests:
            try:
                spec = self._validate_non_at_handler_spec(manifest)
            except ConfiguredPluginNonAtHandlerError as exc:
                self.services.audit('configured_non_at_handler_invalid', plugin=manifest.name, error=str(exc))
                continue
            if spec is not None and manifest.enabled:
                declarations.append(spec)
        duplicate_fields = ('handler_id', 'order', 'operation')
        rejected: set[tuple[str, Any]] = set()
        for field in duplicate_fields:
            values = [item[field] for item in declarations if item.get(field) is not None]
            for value in {value for value in values if values.count(value) > 1}:
                rejected.add((field, value))
        if rejected:
            self.services.audit('configured_non_at_handler_ambiguous', declarations=sorted(f'{field}:{value}' for field, value in rejected))
        accepted = [
            item for item in declarations
            if not any((field, item.get(field)) in rejected for field in duplicate_fields)
        ]
        return sorted(accepted, key=lambda item: (item['order'], item['manifest_position'], item['handler_id']))

    @staticmethod
    def _non_at_downstream_context(context: dict[str, Any]) -> dict[str, Any]:
        """Remove host-only coordination capabilities before target dispatch."""
        return {
            key: value for key, value in dict(context or {}).items()
            if key not in {
                '_framework_audit', '_plugin_dispatch_named', '_alyx_internal_operation',
                '_alyx_internal_payload', 'non_at_handler_selector',
            }
        }

    @staticmethod
    def _non_at_json_mapping(value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        try:
            json.dumps(value, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            return None
        return dict(value)

    def _non_at_result_from_operation(self, result: PluginResult) -> dict[str, Any] | None:
        routed = result.to_legacy()
        decision = routed.get('decision') if isinstance(routed, dict) else None
        if isinstance(decision, dict) and set(decision) == {'outcome'} and decision.get('outcome') == 'pass':
            return None
        if not (isinstance(decision, dict) and set(decision) == {'outcome', 'result'} and decision.get('outcome') == 'handled'):
            return None
        return self._non_at_json_mapping(decision.get('result'))

    def _non_at_result_from_message(self, result: PluginResult) -> dict[str, Any] | None:
        routed = result.to_legacy()
        if isinstance(routed, str):
            return {'handled': True, 'reply': routed}
        return self._non_at_json_mapping(routed)

    def dispatch_configured_non_at_handlers(self, content: str, context: dict[str, Any]) -> dict[str, Any] | None:
        """Run locally handled commands through the one manifest-declared registry.

        Target plugins own recognition and business results.  AIR owns registry
        validation, dispatch containment, and delivery projection, so a plugin
        cannot alter another plugin's order or outbound routing semantics.
        """
        downstream = self._non_at_downstream_context(context)
        for spec in self.configured_non_at_handlers():
            prefix = spec['timing_audit_prefix']
            started_at = time.time()
            audit_payload = {
                'group_id': str(downstream.get('group_id') or ''),
                'user_id': str(downstream.get('user_id') or ''),
                'message_id': str(downstream.get('message_id') or ''),
            }
            if prefix:
                ingress_started_at = float(downstream.get('_ingress_started_at') or 0.0)
                self.services.audit(f'{prefix}_handler_entry', **audit_payload, elapsed_since_ingress_ms=int((started_at - ingress_started_at) * 1000) if ingress_started_at > 0 else None)
            try:
                operation_failure = False
                if spec['dispatch'] == 'operation':
                    result = self.dispatch_named_message(spec['plugin'], PluginContext.from_legacy('', {
                        '_alyx_internal_operation': spec['operation'],
                        '_alyx_internal_payload': {'content': str(content or ''), **downstream},
                    }))
                    raw = self._non_at_result_from_operation(result)
                    routed = result.to_legacy()
                    decision = routed.get('decision') if isinstance(routed, dict) else None
                    operation_failure = (
                        result.type != PluginResultType.PASS
                        and raw is None
                        and not (isinstance(decision, dict) and set(decision) == {'outcome'} and decision.get('outcome') == 'pass')
                    )
                else:
                    result = self.dispatch_named_message(spec['plugin'], PluginContext.from_legacy(str(content or ''), downstream))
                    raw = self._non_at_result_from_message(result)
            except Exception as exc:
                self.services.audit('configured_non_at_handler_dispatch_error', plugin=spec['plugin'], handler_id=spec['handler_id'], error_type=exc.__class__.__name__)
                raw = None
            elapsed_ms = int((time.time() - started_at) * 1000)
            if prefix:
                ingress_started_at = float(downstream.get('_ingress_started_at') or 0.0)
                self.services.audit(f'{prefix}_handler_exit', **audit_payload, handled=bool(isinstance(raw, dict) and raw.get('handled') is True), handler_elapsed_ms=elapsed_ms, elapsed_since_ingress_ms=int((time.time() - ingress_started_at) * 1000) if ingress_started_at > 0 else None)
            if not (isinstance(raw, dict) and raw.get('handled') is True and isinstance(raw.get('reply'), str)):
                if operation_failure and spec['terminal_on_failure']:
                    self.services.audit('configured_non_at_handler_terminal_failure', plugin=spec['plugin'], handler_id=spec['handler_id'])
                    return {'_non_at_terminal': True}
                continue
            merged = dict(raw)
            merged.update({
                'handled': True,
                'reply': str(raw['reply']),
                'non_at_handler': spec['handler_id'],
                'source': spec['source'],
                'reason': spec['reason'],
                'mention_sender': spec['mention_sender'],
                'extract_leading_mentions': spec['extract_leading_mentions'],
                'media_first': spec['media_first'],
            })
            if prefix:
                merged['_timing_audit_prefix'] = prefix
                merged['_handler_elapsed_ms'] = elapsed_ms
            return merged
        return None

    async def dispatch_named_async_message(self, name: str, context: PluginContext) -> PluginResult:
        """Await one explicit named async operation on the configured plugin.

        This is deliberately separate from ordinary message dispatch: the latter
        remains synchronous, while lifecycle callers must retain their awaited
        start/stop and cancellation semantics.
        """
        target = str(name or '').strip()
        plugin = self.get_plugin(target)
        if plugin is not None:
            handler = getattr(plugin, 'on_async_operation', None)
            if callable(handler):
                try:
                    pending = handler(context)
                    if not inspect.isawaitable(pending):
                        raise TypeError('plugin_async_operation_not_awaitable')
                    result = await pending
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.services.audit('plugin_async_dispatch_error', plugin=target, error_type=exc.__class__.__name__, error=str(exc)[:300])
                else:
                    if result is not None:
                        if not isinstance(result, PluginResult):
                            result = PluginResult.from_legacy(result, plugin=target)
                        if not result.plugin:
                            result.plugin = target
                        if result.type != PluginResultType.PASS:
                            self.services.audit('plugin_async_dispatch_handled', plugin=target, result_type=result.type.value, message_id=context.message_id, group_id=context.group_id, user_id=context.user_id, reason=result.reason)
                            return result
        self.services.audit('plugin_async_dispatch_passed', message_id=context.message_id, group_id=context.group_id, user_id=context.user_id, reason='named_plugin_not_handled')
        return PluginResult.pass_(reason='named_plugin_not_handled')

    def dispatch_message(self, context: PluginContext) -> PluginResult:
        self.load()
        for loaded in self.plugins:
            handler = getattr(loaded.instance, 'on_message', None)
            if not callable(handler):
                continue
            try:
                result = handler(context)
            except Exception as exc:
                self.services.audit('plugin_dispatch_error', plugin=loaded.name, error_type=exc.__class__.__name__, error=str(exc)[:300])
                continue
            if result is None:
                continue
            if not isinstance(result, PluginResult):
                result = PluginResult.from_legacy(result, plugin=loaded.name)
            if not result.plugin:
                result.plugin = loaded.name
            if result.type != PluginResultType.PASS:
                self.services.audit('plugin_dispatch_handled', plugin=loaded.name, result_type=result.type.value, message_id=context.message_id, group_id=context.group_id, user_id=context.user_id, reason=result.reason)
                return result
        self.services.audit('plugin_dispatch_passed', message_id=context.message_id, group_id=context.group_id, user_id=context.user_id, reason='no_plugin_handled')
        return PluginResult.pass_(reason='no_plugin_handled')

    def emit_event(self, event: dict[str, Any]) -> list[PluginEventOutcome]:
        """Broadcast an internal event to enabled configured plugins in priority order.

        Events deliberately do not reuse message dispatch: every listener gets a
        chance to observe the envelope, and a failed listener is isolated from
        later listeners and from the inbound QQ route.
        """
        envelope = dict(event or {})
        event_type = str(envelope.get('event_type') or '').strip()
        outcomes: list[PluginEventOutcome] = []
        listeners: list[tuple[tuple[int, int, str], PluginManifest, Any | None, PluginResult | None]] = []
        for manifest in sorted((item for item in self.manifests if item.enabled), key=self._manifest_order_key):
            try:
                plugin = self.get_plugin(manifest.name)
            except Exception as exc:
                result = PluginResult(PluginResultType.ERROR, plugin=manifest.name, reason='plugin_event_load_failed')
                self.services.audit('plugin_event_error', plugin=manifest.name, emitted_event_type=event_type, stage='load', error_type=exc.__class__.__name__, error=str(exc)[:300])
                listeners.append((self._manifest_order_key(manifest), manifest, None, result))
                continue
            if plugin is None:
                continue
            loaded = self._loaded_plugin(manifest.name)
            if loaded is None:
                continue
            listeners.append((self._loaded_order_key(loaded), manifest, plugin, None))

        for _order_key, manifest, plugin, load_failure in sorted(listeners, key=lambda item: item[0]):
            if load_failure is not None:
                outcomes.append(PluginEventOutcome(plugin=manifest.name, result=load_failure))
                continue
            handler = getattr(plugin, 'on_event', None)
            if not callable(handler):
                continue
            try:
                result = handler(envelope)
            except Exception as exc:
                result = PluginResult(PluginResultType.ERROR, plugin=manifest.name, reason='plugin_event_handler_failed')
                self.services.audit('plugin_event_error', plugin=manifest.name, emitted_event_type=event_type, stage='handler', error_type=exc.__class__.__name__, error=str(exc)[:300])
            else:
                if not isinstance(result, PluginResult):
                    result = PluginResult.from_legacy(result, plugin=manifest.name)
                if not result.plugin:
                    result.plugin = manifest.name
            outcomes.append(PluginEventOutcome(plugin=manifest.name, result=result))
        self.services.audit('plugin_event_emitted', emitted_event_type=event_type, listener_count=len(outcomes), error_count=sum(item.result.type == PluginResultType.ERROR for item in outcomes))
        return outcomes

    def qqma_prompt_contributors(self) -> list[dict[str, Any]]:
        """Return manifest-declared, target-only QQMA prompt contributors.

        This deliberately does not call ``load`` or resolve a plugin instance.
        QQMA payload assembly must never fan out through every enabled plugin;
        the caller will target-load only these explicitly declared operations.
        Invalid declarations are isolated to their plugin and are not a reason
        to reject an otherwise valid chat turn.  A contributor may additionally
        declare the generic task types for which its receipt is required; AIR
        does not assign domain meaning to those task labels.
        """
        contributors: list[dict[str, Any]] = []
        for manifest in sorted(self.manifests, key=self._manifest_order_key):
            raw = manifest.qqma_prompt_injection
            if raw is None:
                continue
            if (
                not isinstance(raw, dict)
                or 'operation' not in raw
                or set(raw) - {'operation', 'required_task_types'}
            ):
                self.services.audit('qqma_prompt_contributor_declaration_invalid', plugin=manifest.name)
                continue
            operation = raw.get('operation')
            required_task_types = raw.get('required_task_types', [])
            if (
                not isinstance(operation, str)
                or not operation.startswith(f'{manifest.name}.')
                or not _VERSIONED_OPERATION.fullmatch(operation)
                or not isinstance(required_task_types, list)
                or len(required_task_types) > 8
                or any(
                    not isinstance(task_type, str)
                    or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', task_type)
                    for task_type in required_task_types
                )
                or len(set(required_task_types)) != len(required_task_types)
            ):
                self.services.audit('qqma_prompt_contributor_declaration_invalid', plugin=manifest.name)
                continue
            if not manifest.enabled and not required_task_types:
                continue
            contributors.append({
                'plugin': manifest.name,
                'operation': operation,
                'priority': int(manifest.priority),
                'manifest_position': self._manifest_position(manifest.name),
                'required_task_types': list(required_task_types),
                'enabled': bool(manifest.enabled),
            })
        return contributors

    def qqma_execution_profile_contributors(self) -> list[dict[str, str | int]]:
        """Return target-only providers for bounded AIR model execution profiles.

        A profile changes only generic turn mechanics.  Its business meaning is
        intentionally opaque to AIR and stays with the declaring plugin.
        """
        contributors: list[dict[str, str | int]] = []
        for manifest in sorted((item for item in self.manifests if item.enabled), key=self._manifest_order_key):
            raw = manifest.qqma_execution_profile
            if raw is None:
                continue
            if not isinstance(raw, dict) or set(raw) != {'operation'}:
                self.services.audit('qqma_execution_profile_declaration_invalid', plugin=manifest.name)
                continue
            operation = raw.get('operation')
            if (
                not isinstance(operation, str)
                or not operation.startswith(f'{manifest.name}.')
                or not _VERSIONED_OPERATION.fullmatch(operation)
            ):
                self.services.audit('qqma_execution_profile_declaration_invalid', plugin=manifest.name)
                continue
            contributors.append({
                'plugin': manifest.name,
                'operation': operation,
                'priority': int(manifest.priority),
                'manifest_position': self._manifest_position(manifest.name),
            })
        return contributors

    def outbound_presentation_token_resolvers(self) -> list[dict[str, str | int]]:
        """Return the closed registry for plugin-owned outbound token semantics.

        Core renders only text and a host-validated declared asset.  Namespace
        ownership, token interpretation and eligibility remain in the plugin.
        """
        roots = self.configured_public_asset_roots()
        resolvers: list[dict[str, str | int]] = []
        namespaces: set[str] = set()
        for manifest in self.manifests:
            raw = manifest.outbound_presentation_tokens
            if raw is None:
                continue
            if not isinstance(raw, list) or not raw or len(raw) > 8:
                raise ConfiguredPluginPresentationTokenError(f'outbound_presentation_tokens_invalid:{manifest.name}')
            for item in raw:
                if not isinstance(item, dict) or set(item) != {'namespace', 'operation', 'asset_root'}:
                    raise ConfiguredPluginPresentationTokenError(f'outbound_presentation_token_invalid:{manifest.name}')
                namespace, operation, asset_root = item.get('namespace'), item.get('operation'), item.get('asset_root')
                if (
                    not isinstance(namespace, str)
                    or not _OUTBOUND_PRESENTATION_TOKEN_NAMESPACE.fullmatch(namespace)
                    or not isinstance(operation, str)
                    or not operation.startswith(f'{manifest.name}.')
                    or not _VERSIONED_OPERATION.fullmatch(operation)
                    or not isinstance(asset_root, str)
                    or not _PUBLIC_ASSET_PATH.fullmatch(asset_root)
                    or not any(root.plugin == manifest.name and root.public_path == asset_root for root in roots)
                    or namespace in namespaces
                ):
                    raise ConfiguredPluginPresentationTokenError(f'outbound_presentation_token_invalid:{manifest.name}')
                namespaces.add(namespace)
                if manifest.enabled:
                    resolvers.append({
                        'plugin': manifest.name,
                        'namespace': namespace,
                        'operation': operation,
                        'asset_root': asset_root,
                    })
        return resolvers

    def qqma_prompt_context_enrichers(self) -> list[dict[str, str | int | list[str]]]:
        """Return closed, target-only context contributors for a QQMA turn."""
        enrichers: list[dict[str, str | int | list[str]]] = []
        claimed_worker_keys: set[str] = set()
        for manifest in sorted((item for item in self.manifests if item.enabled), key=self._manifest_order_key):
            raw = manifest.qqma_prompt_context_enrichment
            if raw is None:
                continue
            if not isinstance(raw, dict) or set(raw) != {'operation', 'worker_context_keys'}:
                self.services.audit('qqma_prompt_context_enricher_declaration_invalid', plugin=manifest.name)
                continue
            operation = raw.get('operation')
            worker_keys = raw.get('worker_context_keys')
            if (
                not isinstance(operation, str)
                or not operation.startswith(f'{manifest.name}.')
                or not _VERSIONED_OPERATION.fullmatch(operation)
                or not isinstance(worker_keys, list)
                or len(worker_keys) > 8
                or any(
                    not isinstance(key, str)
                    or not _QQMA_WORKER_CONTEXT_KEY.fullmatch(key)
                    or key in _QQMA_WORKER_CONTEXT_RESERVED_KEYS
                    for key in worker_keys
                )
                or len(set(worker_keys)) != len(worker_keys)
                or any(key in claimed_worker_keys for key in worker_keys)
            ):
                self.services.audit('qqma_prompt_context_enricher_declaration_invalid', plugin=manifest.name)
                continue
            claimed_worker_keys.update(worker_keys)
            enrichers.append({
                'plugin': manifest.name,
                'operation': operation,
                'worker_context_keys': list(worker_keys),
                'priority': int(manifest.priority),
                'manifest_position': self._manifest_position(manifest.name),
            })
        return enrichers

    def qqma_output_postprocessors(self) -> list[dict[str, str | int]]:
        """Return validated, globally ordered QQMA output stages.

        These declarations are intentionally separate from event broadcast: a
        later stage receives the prior stage's validated output state.  An
        invalid or ambiguous declaration is isolated and never makes a chat
        turn unavailable.
        """
        candidates: list[dict[str, str | int]] = []
        for manifest in sorted((item for item in self.manifests if item.enabled), key=self._manifest_order_key):
            raw = manifest.qqma_output_postprocessors
            if raw is None:
                continue
            if not isinstance(raw, list) or not raw or len(raw) > 8:
                self.services.audit('qqma_output_postprocessor_declaration_invalid', plugin=manifest.name)
                continue
            for item in raw:
                if not isinstance(item, dict) or not {'name', 'operation', 'order'}.issubset(item) or set(item) - {'name', 'operation', 'order', 'metadata_keys'}:
                    self.services.audit('qqma_output_postprocessor_declaration_invalid', plugin=manifest.name)
                    continue
                name, operation, order = item.get('name'), item.get('operation'), item.get('order')
                metadata_keys = item.get('metadata_keys', [])
                if (
                    not isinstance(name, str)
                    or not _QQMA_OUTPUT_POSTPROCESSOR_NAME.fullmatch(name)
                    or not isinstance(operation, str)
                    or not operation.startswith(f'{manifest.name}.')
                    or not _VERSIONED_OPERATION.fullmatch(operation)
                    or isinstance(order, bool)
                    or not isinstance(order, int)
                    or not 0 <= order <= 9999
                    or not isinstance(metadata_keys, list)
                    or len(metadata_keys) > 16
                    or len(set(metadata_keys)) != len(metadata_keys)
                    or any(not isinstance(key, str) or not _QQMA_WORKER_CONTEXT_KEY.fullmatch(key) for key in metadata_keys)
                ):
                    self.services.audit('qqma_output_postprocessor_declaration_invalid', plugin=manifest.name)
                    continue
                candidates.append({
                    'plugin': manifest.name,
                    'name': name,
                    'operation': operation,
                    'order': order,
                    'metadata_keys': list(metadata_keys),
                    'manifest_position': self._manifest_position(manifest.name),
                })
        name_counts: dict[str, int] = {}
        order_counts: dict[int, int] = {}
        operation_counts: dict[str, int] = {}
        for item in candidates:
            name_counts[str(item['name'])] = name_counts.get(str(item['name']), 0) + 1
            order_counts[int(item['order'])] = order_counts.get(int(item['order']), 0) + 1
            operation_counts[str(item['operation'])] = operation_counts.get(str(item['operation']), 0) + 1
        accepted = [
            item for item in candidates
            if (
                name_counts[str(item['name'])] == 1
                and order_counts[int(item['order'])] == 1
                and operation_counts[str(item['operation'])] == 1
            )
        ]
        for item in candidates:
            if (
                name_counts[str(item['name'])] > 1
                or order_counts[int(item['order'])] > 1
                or operation_counts[str(item['operation'])] > 1
            ):
                self.services.audit(
                    'qqma_output_postprocessor_declaration_ambiguous',
                    plugin=str(item['plugin']), name=str(item['name']), operation=str(item['operation']), order=int(item['order']),
                )
        return sorted(accepted, key=lambda item: int(item['order']))

    def qqma_event_metadata_keys(self) -> list[str]:
        """Collect bounded declarations from enabled event consumers."""
        keys: set[str] = set()
        for manifest in sorted((item for item in self.manifests if item.enabled), key=self._manifest_order_key):
            raw = manifest.qqma_event_metadata_keys
            if raw is None:
                continue
            if (not isinstance(raw, list) or len(raw) > 16
                    or any(not isinstance(key, str) or not _QQMA_WORKER_CONTEXT_KEY.fullmatch(key) for key in raw)
                    or len(set(raw)) != len(raw)):
                self.services.audit('qqma_event_metadata_declaration_invalid', plugin=manifest.name)
                continue
            keys.update(raw)
        return sorted(keys)

    def qqma_model_output_fields(self) -> list[dict[str, Any]]:
        """Return uniquely owned model-output fields from enabled plugins.

        A declaration maps one flat ``metadata`` field to its JSON Schema.  AIR
        remains ignorant of the business meaning while rejecting malformed or
        ambiguous ownership before it compiles a model-turn contract. A field
        is exposed only when the same plugin also declares its consumer.
        """
        consumed_by_plugin: dict[str, set[str]] = {}
        for stage in self.qqma_output_postprocessors():
            plugin = str(stage.get('plugin') or '')
            consumed_by_plugin.setdefault(plugin, set()).update(
                str(key) for key in stage.get('metadata_keys') or []
            )
        for manifest in self.manifests:
            raw_event_keys = manifest.qqma_event_metadata_keys
            if (
                isinstance(raw_event_keys, list)
                and len(raw_event_keys) <= 16
                and all(isinstance(key, str) and _QQMA_WORKER_CONTEXT_KEY.fullmatch(key) for key in raw_event_keys)
                and len(set(raw_event_keys)) == len(raw_event_keys)
            ):
                consumed_by_plugin.setdefault(manifest.name, set()).update(raw_event_keys)

        candidates: list[dict[str, Any]] = []
        for manifest in sorted((item for item in self.manifests if item.enabled), key=self._manifest_order_key):
            raw = manifest.qqma_model_output_schema
            if raw is None:
                continue
            if not isinstance(raw, dict) or not raw or len(raw) > 16:
                self.services.audit('qqma_model_output_schema_declaration_invalid', plugin=manifest.name)
                continue
            declaration_valid = True
            plugin_fields: list[dict[str, Any]] = []
            for field_name, field_schema in raw.items():
                if (
                    not isinstance(field_name, str)
                    or not _QQMA_WORKER_CONTEXT_KEY.fullmatch(field_name)
                    or not isinstance(field_schema, dict)
                ):
                    declaration_valid = False
                    break
                try:
                    encoded = json.dumps(field_schema, ensure_ascii=False, separators=(',', ':'))
                    if len(encoded.encode('utf-8')) > _QQMA_MODEL_OUTPUT_SCHEMA_MAX_BYTES:
                        raise ValueError('schema_too_large')
                    Draft202012Validator.check_schema(field_schema)
                except (TypeError, ValueError, SchemaError):
                    declaration_valid = False
                    break
                plugin_fields.append({
                    'plugin': manifest.name,
                    'field': field_name,
                    'schema': copy.deepcopy(field_schema),
                    'manifest_position': self._manifest_position(manifest.name),
                })
            if not declaration_valid:
                self.services.audit('qqma_model_output_schema_declaration_invalid', plugin=manifest.name)
                continue
            unconsumed = sorted(
                item['field'] for item in plugin_fields
                if item['field'] not in consumed_by_plugin.get(manifest.name, set())
            )
            if unconsumed:
                self.services.audit(
                    'qqma_model_output_schema_consumer_missing',
                    plugin=manifest.name, fields=unconsumed,
                )
                plugin_fields = [item for item in plugin_fields if item['field'] not in unconsumed]
            candidates.extend(plugin_fields)

        field_counts: dict[str, int] = {}
        for item in candidates:
            field = str(item['field'])
            field_counts[field] = field_counts.get(field, 0) + 1
        for item in candidates:
            if field_counts[str(item['field'])] > 1:
                self.services.audit(
                    'qqma_model_output_schema_declaration_ambiguous',
                    plugin=str(item['plugin']), field=str(item['field']),
                )
        return sorted(
            (item for item in candidates if field_counts[str(item['field'])] == 1),
            key=lambda item: (int(item['manifest_position']), str(item['field'])),
        )

    def qqma_identity_augmentation_provider(self) -> dict[str, str | int] | None:
        """Return the sole manifest-declared user identity augmentation provider.

        Identity augmentation is intentionally not a normal prompt-context or
        Worker-context capability: a QQMA turn has one current user identity,
        and an ambiguous declaration must fail closed rather than select one
        plugin by priority.
        """
        providers: list[dict[str, str | int]] = []
        for manifest in sorted((item for item in self.manifests if item.enabled), key=self._manifest_order_key):
            raw = manifest.qqma_identity_augmentation
            if raw is None:
                continue
            if not isinstance(raw, dict) or set(raw) != {'operation'}:
                self.services.audit('qqma_identity_augmentation_declaration_invalid', plugin=manifest.name)
                continue
            operation = raw.get('operation')
            if (
                not isinstance(operation, str)
                or not operation.startswith(f'{manifest.name}.')
                or not _VERSIONED_OPERATION.fullmatch(operation)
            ):
                self.services.audit('qqma_identity_augmentation_declaration_invalid', plugin=manifest.name)
                continue
            providers.append({
                'plugin': manifest.name,
                'operation': operation,
                'priority': int(manifest.priority),
                'manifest_position': self._manifest_position(manifest.name),
            })
        if len(providers) == 1:
            return providers[0]
        if providers:
            self.services.audit('qqma_identity_augmentation_provider_ambiguous', plugins=[item['plugin'] for item in providers])
        return None

    @staticmethod
    def _health_projection_unavailable(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
        result_keys = spec['result_keys']
        return {
            key: dict(item['unavailable'])
            for key, item in result_keys.items()
        }

    @classmethod
    def _validate_health_projection_spec(cls, manifest: PluginManifest) -> dict[str, Any] | None:
        raw = manifest.config.get('health_projection') if isinstance(manifest.config, dict) else None
        if raw is None:
            return None
        if not isinstance(raw, dict) or set(raw) != {'operation', 'payload', 'result_keys', 'on_failed'}:
            raise ConfiguredPluginHealthProjectionError(f'health_projection_spec_invalid:{manifest.name}')
        operation = raw.get('operation')
        if (
            not isinstance(operation, str)
            or not _VERSIONED_OPERATION.fullmatch(operation)
            or not operation.startswith(f'{manifest.name}.')
        ):
            raise ConfiguredPluginHealthProjectionError(f'health_projection_operation_invalid:{manifest.name}')
        payload = raw.get('payload')
        if not isinstance(payload, dict):
            raise ConfiguredPluginHealthProjectionError(f'health_projection_payload_invalid:{manifest.name}')
        on_failed = raw.get('on_failed')
        if on_failed != 'raise':
            raise ConfiguredPluginHealthProjectionError(f'health_projection_on_failed_invalid:{manifest.name}')
        raw_result_keys = raw.get('result_keys')
        if not isinstance(raw_result_keys, dict) or not raw_result_keys:
            raise ConfiguredPluginHealthProjectionError(f'health_projection_result_keys_invalid:{manifest.name}')
        result_keys: dict[str, dict[str, dict[str, Any]]] = {}
        for key, item in raw_result_keys.items():
            if (
                not isinstance(key, str)
                or not _HEALTH_PROJECTION_KEY.fullmatch(key)
                or key in _FRAMEWORK_HEALTH_KEYS
                or not isinstance(item, dict)
                or set(item) != {'unavailable'}
                or not isinstance(item.get('unavailable'), dict)
            ):
                raise ConfiguredPluginHealthProjectionError(f'health_projection_result_key_invalid:{manifest.name}')
            result_keys[key] = {'unavailable': dict(item['unavailable'])}
        return {
            'operation': operation,
            'payload': dict(payload),
            'result_keys': result_keys,
            'on_failed': on_failed,
        }

    def collect_configured_health_projections(self) -> dict[str, dict[str, Any]]:
        """Project current plugin health through closed manifest declarations.

        Health is an aggregation surface, rather than a lifecycle or HTTP
        capability.  Each declaration is target-dispatched to its owner, and
        only the predeclared mapping keys can be projected into the response.
        """
        declarations: list[tuple[PluginManifest, dict[str, Any]]] = []
        claimed_keys: set[str] = set()
        for manifest in self.manifests:
            spec = self._validate_health_projection_spec(manifest)
            if spec is None:
                continue
            keys = set(spec['result_keys'])
            if claimed_keys & keys:
                raise ConfiguredPluginHealthProjectionError('health_projection_result_key_ambiguous')
            claimed_keys.update(keys)
            declarations.append((manifest, spec))

        projected: dict[str, dict[str, Any]] = {}
        for manifest, spec in declarations:
            fallback = self._health_projection_unavailable(spec)
            if not manifest.enabled:
                projected.update(fallback)
                continue
            try:
                result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                    '_alyx_internal_operation': spec['operation'],
                    '_alyx_internal_payload': dict(spec['payload']),
                }))
            except Exception as exc:
                self.services.audit('configured_health_projection_dispatch_error', plugin=manifest.name, error_type=exc.__class__.__name__)
                projected.update(fallback)
                continue
            if result.type == PluginResultType.PASS:
                projected.update(fallback)
                continue
            routed = result.to_legacy()
            decision = routed.get('decision') if isinstance(routed, dict) else None
            if (
                isinstance(decision, dict)
                and set(decision) == {'outcome', 'error'}
                and decision.get('outcome') == 'failed'
                and isinstance(decision.get('error'), str)
                and bool(decision['error'].strip())
            ):
                raise RuntimeError(decision['error'])
            expected_keys = set(spec['result_keys'])
            result_mapping = decision.get('result') if isinstance(decision, dict) else None
            if (
                isinstance(decision, dict)
                and set(decision) == {'outcome', 'result'}
                and decision.get('outcome') == 'success'
                and isinstance(result_mapping, dict)
                and set(result_mapping) == expected_keys
                and all(isinstance(result_mapping.get(key), dict) for key in expected_keys)
            ):
                projected.update({key: dict(result_mapping[key]) for key in expected_keys})
                continue
            projected.update(fallback)
        return projected

    @classmethod
    def _validate_admitted_message_ingress_gate_spec(cls, manifest: PluginManifest) -> dict[str, Any] | None:
        raw = manifest.config.get('admitted_message_ingress_gate') if isinstance(manifest.config, dict) else None
        if raw is None:
            return None
        if not isinstance(raw, dict) or set(raw) != {'operation', 'response_key', 'order'}:
            raise ConfiguredPluginAdmittedMessageIngressGateError(f'admitted_message_ingress_gate_spec_invalid:{manifest.name}')
        operation = raw.get('operation')
        if (
            not isinstance(operation, str)
            or not _VERSIONED_OPERATION.fullmatch(operation)
            or not operation.startswith(f'{manifest.name}.')
        ):
            raise ConfiguredPluginAdmittedMessageIngressGateError(f'admitted_message_ingress_gate_operation_invalid:{manifest.name}')
        response_key = raw.get('response_key')
        if (
            not isinstance(response_key, str)
            or not _HTTP_ERROR_TOKEN.fullmatch(response_key)
            or response_key in _ADMITTED_MESSAGE_GATE_RESERVED_RESPONSE_KEYS
        ):
            raise ConfiguredPluginAdmittedMessageIngressGateError(f'admitted_message_ingress_gate_response_key_invalid:{manifest.name}')
        order = raw.get('order')
        if isinstance(order, bool) or not isinstance(order, int):
            raise ConfiguredPluginAdmittedMessageIngressGateError(f'admitted_message_ingress_gate_order_invalid:{manifest.name}')
        return {'operation': operation, 'response_key': response_key, 'order': order}

    def dispatch_configured_admitted_message_ingress_gates(self, event: Any) -> dict[str, Any] | None:
        """Run ordered, manifest-declared gates after generic admission and dedupe.

        The returned response plan is opaque to the transport layer: only the
        manifest-declared response key and the plugin-owned gate result can be
        emitted.  Nonterminal or unavailable gates deliberately fall through.
        """
        declarations: list[tuple[PluginManifest, dict[str, Any]]] = []
        claimed_response_keys: set[str] = set()
        claimed_orders: set[int] = set()
        for manifest in self.manifests:
            spec = self._validate_admitted_message_ingress_gate_spec(manifest)
            if spec is None:
                continue
            response_key = spec['response_key']
            order = spec['order']
            if response_key in claimed_response_keys:
                raise ConfiguredPluginAdmittedMessageIngressGateError('admitted_message_ingress_gate_response_key_ambiguous')
            if order in claimed_orders:
                raise ConfiguredPluginAdmittedMessageIngressGateError('admitted_message_ingress_gate_order_ambiguous')
            claimed_response_keys.add(response_key)
            claimed_orders.add(order)
            declarations.append((manifest, spec))

        normalized_event = dict(event) if isinstance(event, dict) else {}
        for manifest, spec in sorted(declarations, key=lambda item: (item[1]['order'], self._manifest_position(item[0].name))):
            if not manifest.enabled:
                continue
            try:
                result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                    '_alyx_internal_operation': spec['operation'],
                    '_alyx_internal_payload': {'event': dict(normalized_event)},
                }))
            except Exception as exc:
                self.services.audit('configured_admitted_message_ingress_gate_dispatch_error', plugin=manifest.name, error_type=exc.__class__.__name__)
                continue
            if result.type == PluginResultType.PASS:
                continue
            routed = result.to_legacy()
            decision = routed.get('decision') if isinstance(routed, dict) else None
            gate_result = decision.get('gate_result') if isinstance(decision, dict) and set(decision) == {'gate_result'} else None
            if isinstance(gate_result, dict) and gate_result.get('handled') is True:
                return {'response_key': spec['response_key'], 'result': dict(gate_result)}
        return None

    @classmethod
    def _validate_admitted_message_action_receipt(cls, receipt: Any, manifest_name: str) -> str | dict[str, Any]:
        if isinstance(receipt, str) and receipt in _ADMITTED_MESSAGE_ACTION_RECEIPTS:
            return receipt
        if not isinstance(receipt, dict) or set(receipt) != {'outcome', 'fields'}:
            raise ConfiguredPluginAdmittedMessageActionError(f'admitted_message_action_receipt_invalid:{manifest_name}')
        outcome = receipt.get('outcome')
        fields = receipt.get('fields')
        if (
            not isinstance(outcome, str)
            or not _HTTP_ERROR_TOKEN.fullmatch(outcome)
            or not isinstance(fields, dict)
            or not fields
            or len(fields) > 16
            or any(
                not isinstance(name, str)
                or name == 'outcome'
                or not _HTTP_ERROR_TOKEN.fullmatch(name)
                or not isinstance(value_type, str)
                or value_type not in _ADMITTED_MESSAGE_ACTION_RECEIPT_FIELD_TYPES
                for name, value_type in fields.items()
            )
        ):
            raise ConfiguredPluginAdmittedMessageActionError(f'admitted_message_action_receipt_invalid:{manifest_name}')
        return {'outcome': outcome, 'fields': dict(fields)}

    @classmethod
    def _validate_admitted_message_action_specs(cls, manifest: PluginManifest) -> list[dict[str, Any]]:
        """Validate the manifest-owned actions for one generic AIR phase."""
        raw = manifest.config.get('admitted_message_actions') if isinstance(manifest.config, dict) else None
        if raw is None:
            return []
        if not isinstance(raw, list) or not raw:
            raise ConfiguredPluginAdmittedMessageActionError(f'admitted_message_actions_spec_invalid:{manifest.name}')
        specs: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict) or set(item) != {'action', 'operation', 'receipt'}:
                raise ConfiguredPluginAdmittedMessageActionError(f'admitted_message_actions_spec_invalid:{manifest.name}')
            action = item.get('action')
            if not isinstance(action, str) or not _HTTP_CAPABILITY.fullmatch(action):
                raise ConfiguredPluginAdmittedMessageActionError(f'admitted_message_action_name_invalid:{manifest.name}')
            operation = item.get('operation')
            if (
                not isinstance(operation, str)
                or not _VERSIONED_OPERATION.fullmatch(operation)
                or not operation.startswith(f'{manifest.name}.')
            ):
                raise ConfiguredPluginAdmittedMessageActionError(f'admitted_message_action_operation_invalid:{manifest.name}')
            receipt = cls._validate_admitted_message_action_receipt(item.get('receipt'), manifest.name)
            specs.append({'action': action, 'operation': operation, 'receipt': receipt})
        if len({spec['action'] for spec in specs}) != len(specs):
            raise ConfiguredPluginAdmittedMessageActionError(f'admitted_message_action_ambiguous:{manifest.name}')
        return specs

    def _declared_admitted_message_action(self, action: str) -> tuple[PluginManifest, dict[str, Any]] | None:
        target = str(action or '').strip()
        declared: tuple[PluginManifest, dict[str, Any]] | None = None
        for manifest in self.manifests:
            for spec in self._validate_admitted_message_action_specs(manifest):
                if spec['action'] != target:
                    continue
                if declared is not None:
                    raise ConfiguredPluginAdmittedMessageActionError(f'admitted_message_action_ambiguous:{target}')
                declared = (manifest, spec)
        return declared

    def dispatch_configured_admitted_message_action(self, action: str, payload: Any) -> bool:
        """Run one closed, target-only post-normalization action and project its mechanical receipt."""
        target = str(action or '').strip()
        declared = self._declared_admitted_message_action(target)
        if declared is None:
            return False
        manifest, spec = declared
        if not manifest.enabled:
            return False
        try:
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                '_alyx_internal_operation': spec['operation'],
                '_alyx_internal_payload': dict(payload) if isinstance(payload, dict) else {},
            }))
        except Exception as exc:
            self.services.audit('configured_admitted_message_action_dispatch_error', action=target, plugin=manifest.name, error_type=exc.__class__.__name__)
            return False
        if result.type == PluginResultType.PASS:
            return False
        routed = result.to_legacy()
        decision = routed.get('decision') if isinstance(routed, dict) else None
        return (
            spec['receipt'] == 'wrote_boolean'
            and isinstance(decision, dict)
            and set(decision) == {'outcome', 'wrote'}
            and decision.get('outcome') == 'success'
            and isinstance(decision.get('wrote'), bool)
            and decision['wrote']
        )

    def dispatch_configured_admitted_message_observers(self, event: str, payload: Any) -> int:
        """Notify each enabled plugin that declares this observation event."""
        target = str(event or '').strip()
        notified = 0
        for manifest in sorted(self.manifests, key=self._manifest_order_key):
            if not manifest.enabled:
                continue
            try:
                specs = self._validate_admitted_message_action_specs(manifest)
                for spec in specs:
                    if spec['action'] != target:
                        continue
                    if spec['receipt'] != 'wrote_boolean':
                        raise ConfiguredPluginAdmittedMessageActionError('observer_receipt_invalid')
                    result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                        '_alyx_internal_operation': spec['operation'],
                        '_alyx_internal_payload': copy.deepcopy(payload) if isinstance(payload, dict) else {},
                    }))
                    if result.type == PluginResultType.PASS:
                        continue
                    routed = result.to_legacy()
                    decision = routed.get('decision') if isinstance(routed, dict) else None
                    if isinstance(decision, dict) and set(decision) == {'outcome', 'wrote'} and decision.get('outcome') == 'success' and type(decision.get('wrote')) is bool:
                        notified += int(decision['wrote'])
                    else:
                        self.services.audit('configured_admitted_message_observer_invalid_receipt', plugin=manifest.name, event=target)
            except Exception as exc:
                self.services.audit('configured_admitted_message_observer_error', plugin=manifest.name, event=target, error_type=exc.__class__.__name__)
        return notified

    def resolve_configured_admitted_message_action_receipt(self, action: str, payload: Any) -> dict[str, Any] | None:
        """Run one manifest-declared write action and return only its declared structured receipt."""
        target = str(action or '').strip()
        declared = self._declared_admitted_message_action(target)
        if declared is None:
            return None
        manifest, spec = declared
        receipt_spec = spec['receipt']
        if not manifest.enabled or not isinstance(receipt_spec, dict):
            return None
        try:
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                '_alyx_internal_operation': spec['operation'],
                '_alyx_internal_payload': dict(payload) if isinstance(payload, dict) else {},
            }))
        except Exception as exc:
            self.services.audit('configured_admitted_message_action_receipt_dispatch_error', action=target, plugin=manifest.name, error_type=exc.__class__.__name__)
            return None
        if result.type == PluginResultType.PASS:
            return None
        routed = result.to_legacy()
        decision = routed.get('decision') if isinstance(routed, dict) else None
        fields = receipt_spec['fields']
        if (
            not isinstance(decision, dict)
            or set(decision) != ({'outcome'} | set(fields))
            or decision.get('outcome') != receipt_spec['outcome']
            or any(
                (value_type == 'boolean' and type(decision.get(name)) is not bool)
                or (value_type == 'string' and not isinstance(decision.get(name), str))
                for name, value_type in fields.items()
            )
        ):
            self.services.audit('configured_admitted_message_action_receipt_invalid', action=target, plugin=manifest.name)
            return None
        return copy.deepcopy(decision)

    @classmethod
    def _validate_router_capability_specs(cls, manifest: PluginManifest) -> list[dict[str, str]]:
        """Validate generic, plugin-owned values that Router is allowed to project."""
        raw = manifest.config.get('router_capabilities') if isinstance(manifest.config, dict) else None
        if raw is None:
            return []
        if not isinstance(raw, list) or not raw:
            raise ConfiguredPluginRouterCapabilityError(f'router_capabilities_spec_invalid:{manifest.name}')
        specs: list[dict[str, str]] = []
        for item in raw:
            if not isinstance(item, dict) or set(item) != {'name', 'operation'}:
                raise ConfiguredPluginRouterCapabilityError(f'router_capability_spec_invalid:{manifest.name}')
            name = item.get('name')
            operation = item.get('operation')
            if not isinstance(name, str) or not _HTTP_CAPABILITY.fullmatch(name):
                raise ConfiguredPluginRouterCapabilityError(f'router_capability_name_invalid:{manifest.name}')
            if (
                not isinstance(operation, str)
                or not _VERSIONED_OPERATION.fullmatch(operation)
                or not operation.startswith(f'{manifest.name}.')
            ):
                raise ConfiguredPluginRouterCapabilityError(f'router_capability_operation_invalid:{manifest.name}')
            specs.append({'name': name, 'operation': operation})
        if len({spec['name'] for spec in specs}) != len(specs) or len({spec['operation'] for spec in specs}) != len(specs):
            raise ConfiguredPluginRouterCapabilityError(f'router_capability_ambiguous:{manifest.name}')
        return specs

    @staticmethod
    def _copy_bounded_router_capability_mapping(value: Any) -> dict[str, Any] | None:
        """Copy only small, JSON-safe values across the framework/plugin boundary."""
        if not isinstance(value, dict):
            return None

        def is_bounded_json(item: Any, depth: int) -> bool:
            if depth > _ROUTER_CAPABILITY_MAX_DEPTH:
                return False
            if item is None or isinstance(item, (str, bool, int, float)):
                return True
            if isinstance(item, dict):
                return all(isinstance(key, str) and is_bounded_json(child, depth + 1) for key, child in item.items())
            if isinstance(item, (list, tuple)):
                return all(is_bounded_json(child, depth + 1) for child in item)
            return False

        if not is_bounded_json(value, 0):
            return None
        try:
            encoded = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        except (TypeError, ValueError):
            return None
        if len(encoded.encode('utf-8')) > _ROUTER_CAPABILITY_MAX_BYTES:
            return None
        return copy.deepcopy(value)

    def resolve_configured_router_capability(self, capability: str, payload: Any) -> dict[str, Any] | None:
        """Resolve one manifest-declared, target-only Router capability.

        AIR deliberately projects an opaque bounded JSON object. The calling
        Router function remains responsible for its own typed interpretation.
        """
        target = str(capability or '').strip()
        if not _HTTP_CAPABILITY.fullmatch(target):
            self.services.audit('configured_router_capability_neutral', classification='invalid_name')
            return None
        request = self._copy_bounded_router_capability_mapping(payload)
        if request is None:
            self.services.audit('configured_router_capability_neutral', capability=target, classification='invalid_payload')
            return None
        declarations: list[tuple[PluginManifest, dict[str, str]]] = []
        try:
            for manifest in self.manifests:
                for spec in self._validate_router_capability_specs(manifest):
                    declarations.append((manifest, spec))
        except ConfiguredPluginRouterCapabilityError as exc:
            self.services.audit('configured_router_capability_neutral', capability=target, classification='invalid', error=str(exc))
            return None
        names = [spec['name'] for _manifest, spec in declarations]
        operations = [spec['operation'] for _manifest, spec in declarations]
        if len(names) != len(set(names)) or len(operations) != len(set(operations)):
            self.services.audit('configured_router_capability_neutral', capability=target, classification='ambiguous')
            return None
        matches = [(manifest, spec) for manifest, spec in declarations if spec['name'] == target]
        if len(matches) != 1:
            self.services.audit('configured_router_capability_neutral', capability=target, classification='missing' if not matches else 'ambiguous')
            return None
        manifest, spec = matches[0]
        if not manifest.enabled:
            self.services.audit('configured_router_capability_neutral', capability=target, plugin=manifest.name, classification='disabled')
            return None
        try:
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                '_alyx_internal_operation': spec['operation'],
                '_alyx_internal_payload': request,
            }))
        except Exception as exc:
            self.services.audit('configured_router_capability_neutral', capability=target, plugin=manifest.name, classification='dispatch_error', error_type=exc.__class__.__name__)
            return None
        if result.type == PluginResultType.PASS:
            self.services.audit('configured_router_capability_neutral', capability=target, plugin=manifest.name, classification='pass')
            return None
        routed = result.to_legacy()
        receipt = routed.get('decision') if isinstance(routed, dict) else None
        valid = self._copy_bounded_router_capability_mapping(receipt)
        if valid is None:
            self.services.audit('configured_router_capability_neutral', capability=target, plugin=manifest.name, classification='invalid_receipt')
            return None
        return valid

    @classmethod
    def _validate_admitted_message_ingress_router_spec(cls, manifest: PluginManifest) -> dict[str, str] | None:
        raw = manifest.config.get('admitted_message_ingress_router') if isinstance(manifest.config, dict) else None
        if raw is None:
            return None
        if not isinstance(raw, dict) or set(raw) != {'name', 'operation'}:
            raise ConfiguredPluginAdmittedMessageIngressRouterError(
                f'admitted_message_ingress_router_spec_invalid:{manifest.name}'
            )
        name = raw.get('name')
        operation = raw.get('operation')
        if not isinstance(name, str) or not _HTTP_CAPABILITY.fullmatch(name):
            raise ConfiguredPluginAdmittedMessageIngressRouterError(
                f'admitted_message_ingress_router_name_invalid:{manifest.name}'
            )
        if (
            not isinstance(operation, str)
            or not _VERSIONED_OPERATION.fullmatch(operation)
            or not operation.startswith(f'{manifest.name}.')
        ):
            raise ConfiguredPluginAdmittedMessageIngressRouterError(
                f'admitted_message_ingress_router_operation_invalid:{manifest.name}'
            )
        return {'name': name, 'operation': operation}

    @classmethod
    def _normalize_admitted_message_ingress_delivery(cls, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or set(value) not in ({'mode', 'source'}, {'mode', 'source', 'media_first'}):
            return None
        mode = value.get('mode')
        source = value.get('source')
        if not isinstance(mode, str) or mode not in _ADMITTED_MESSAGE_INGRESS_ROUTER_DELIVERY_MODES:
            return None
        if not isinstance(source, str) or _ADMITTED_MESSAGE_INGRESS_ROUTER_SOURCE.fullmatch(source) is None:
            return None
        media_first = value.get('media_first', False)
        if not isinstance(media_first, bool):
            return None
        if mode == 'group_text' and 'media_first' in value:
            return None
        result = {'mode': mode, 'source': source}
        if mode == 'group_reply':
            result['media_first'] = media_first
        return result

    def resolve_configured_admitted_message_ingress_router(self, payload: Any) -> dict[str, Any] | None:
        """Run the one manifest-declared plugin owner for an observed group message.

        The framework owns only the lifecycle point and standard delivery
        receipt.  Command priority, identity gates, local matching, business
        state, and all unhandled decisions remain in the selected plugin.
        """
        declarations: list[tuple[PluginManifest, dict[str, str]]] = []
        try:
            for manifest in self.manifests:
                if not manifest.enabled:
                    continue
                spec = self._validate_admitted_message_ingress_router_spec(manifest)
                if spec is not None:
                    declarations.append((manifest, spec))
        except ConfiguredPluginAdmittedMessageIngressRouterError as exc:
            self.services.audit('configured_admitted_message_ingress_router_invalid', error=str(exc))
            return None
        if not declarations:
            return None
        if len(declarations) != 1:
            self.services.audit(
                'configured_admitted_message_ingress_router_ambiguous',
                plugins=[manifest.name for manifest, _spec in declarations],
            )
            return None
        manifest, spec = declarations[0]
        legacy_context = copy.deepcopy(payload) if isinstance(payload, dict) else {}
        legacy_context['_alyx_internal_operation'] = spec['operation']
        legacy_context['_alyx_internal_payload'] = copy.deepcopy(payload) if isinstance(payload, dict) else {}
        try:
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', legacy_context))
        except Exception as exc:
            self.services.audit(
                'configured_admitted_message_ingress_router_dispatch_error',
                plugin=manifest.name,
                error_type=exc.__class__.__name__,
            )
            return None
        if result.type == PluginResultType.PASS:
            return None
        routed = result.to_legacy()
        decision = routed.get('decision') if isinstance(routed, dict) else None
        if isinstance(decision, dict) and set(decision) == {'outcome'} and decision.get('outcome') == 'pass':
            return None
        if not isinstance(decision, dict) or decision.get('outcome') != 'handled' or not isinstance(decision.get('reply'), str):
            self.services.audit('configured_admitted_message_ingress_router_invalid_receipt', plugin=manifest.name)
            return None
        if len(decision['reply']) > _ADMITTED_MESSAGE_TERMINAL_REPLY_MAX_CHARS:
            self.services.audit('configured_admitted_message_ingress_router_invalid_receipt', plugin=manifest.name)
            return None
        delivery = self._normalize_admitted_message_ingress_delivery(decision.get('delivery'))
        audit_events = self._normalize_admitted_message_terminal_audit_events(decision.get('audit_events', []))
        expected_keys = {'outcome', 'reply', 'delivery'}
        if 'audit_events' in decision:
            expected_keys.add('audit_events')
        if set(decision) != expected_keys or delivery is None or audit_events is None:
            self.services.audit('configured_admitted_message_ingress_router_invalid_receipt', plugin=manifest.name)
            return None
        response: dict[str, Any] = {
            'plugin': manifest.name,
            'reply': decision['reply'],
            'delivery': delivery,
        }
        if audit_events:
            response['audit_events'] = [
                {'event_type': event['event_type'], 'payload': dict(event['payload'])}
                for event in audit_events
            ]
        return response

    @classmethod
    def _validate_admitted_message_terminal_handler_spec(cls, manifest: PluginManifest) -> dict[str, Any] | None:
        raw = manifest.config.get('admitted_message_terminal_handler') if isinstance(manifest.config, dict) else None
        if raw is None:
            return None
        if not isinstance(raw, dict) or set(raw) != {'name', 'operation', 'order', 'phase'}:
            raise ConfiguredPluginAdmittedMessageTerminalHandlerError(
                f'admitted_message_terminal_handler_spec_invalid:{manifest.name}'
            )
        name = raw.get('name')
        operation = raw.get('operation')
        order = raw.get('order')
        phase = raw.get('phase')
        if not isinstance(name, str) or not _HTTP_CAPABILITY.fullmatch(name):
            raise ConfiguredPluginAdmittedMessageTerminalHandlerError(
                f'admitted_message_terminal_handler_name_invalid:{manifest.name}'
            )
        if (
            not isinstance(operation, str)
            or not _VERSIONED_OPERATION.fullmatch(operation)
            or not operation.startswith(f'{manifest.name}.')
        ):
            raise ConfiguredPluginAdmittedMessageTerminalHandlerError(
                f'admitted_message_terminal_handler_operation_invalid:{manifest.name}'
            )
        if isinstance(order, bool) or not isinstance(order, int) or not 0 <= order <= 9999:
            raise ConfiguredPluginAdmittedMessageTerminalHandlerError(
                f'admitted_message_terminal_handler_order_invalid:{manifest.name}'
            )
        if not isinstance(phase, str) or phase not in _ADMITTED_MESSAGE_TERMINAL_PHASES:
            raise ConfiguredPluginAdmittedMessageTerminalHandlerError(
                f'admitted_message_terminal_handler_phase_invalid:{manifest.name}'
            )
        return {'name': name, 'operation': operation, 'order': order, 'phase': phase}

    @staticmethod
    def _normalize_admitted_message_terminal_audit_events(value: Any) -> list[dict[str, Any]] | None:
        """Accept only bounded JSON audit records from a terminal plugin receipt."""
        if not isinstance(value, list) or len(value) > _ADMITTED_MESSAGE_TERMINAL_AUDIT_EVENTS_MAX:
            return None

        def json_tree_valid(item: Any, depth: int = 0) -> bool:
            if depth > 32:
                return False
            if item is None or isinstance(item, (str, int, float, bool)):
                return True
            if isinstance(item, list):
                return all(json_tree_valid(child, depth + 1) for child in item)
            if isinstance(item, dict):
                return all(isinstance(key, str) and json_tree_valid(child, depth + 1) for key, child in item.items())
            return False

        for event in value:
            if (
                not isinstance(event, dict)
                or set(event) != {'event_type', 'payload'}
                or not isinstance(event.get('event_type'), str)
                or not event['event_type'].strip()
                or len(event['event_type']) > 96
                or not isinstance(event.get('payload'), dict)
                or len(event['payload']) > 32
                or not json_tree_valid(event['payload'])
            ):
                return None
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            if len(encoded.encode('utf-8')) > _ADMITTED_MESSAGE_TERMINAL_AUDIT_BYTES_MAX:
                return None
            normalized = json.loads(encoded)
        except (TypeError, ValueError, OverflowError, RecursionError):
            return None
        if not isinstance(normalized, list) or not all(
            isinstance(event, dict)
            and set(event) == {'event_type', 'payload'}
            and isinstance(event.get('event_type'), str)
            and isinstance(event.get('payload'), dict)
            for event in normalized
        ):
            return None
        return normalized

    @staticmethod
    def _normalize_post_primary_delivery(value: Any) -> dict[str, Any] | None:
        """Accept one opaque, bounded post-primary-delivery receipt from a plugin."""
        if value is None:
            return None
        if (
            not isinstance(value, dict)
            or set(value) != {'job_id', 'owns_job'}
            or not isinstance(value.get('job_id'), str)
            or _POST_PRIMARY_DELIVERY_JOB_ID.fullmatch(value['job_id']) is None
            or type(value.get('owns_job')) is not bool
        ):
            return None
        return {'job_id': value['job_id'], 'owns_job': value['owns_job']}

    def dispatch_configured_admitted_message_terminal_handlers(self, payload: Any, *, phase: str) -> dict[str, Any] | None:
        """Run ordered plugin-owned terminal handlers for one AIR ingress phase.

        A handler's explicit ``handled`` outcome is terminal even for an empty
        reply. Missing, disabled, malformed, or failing declarations remain
        neutral so they cannot suppress an otherwise normal AIR turn.
        """
        phase_value = str(phase or '').strip()
        if phase_value not in _ADMITTED_MESSAGE_TERMINAL_PHASES:
            self.services.audit('configured_admitted_message_terminal_handler_phase_invalid', phase=phase_value)
            return None
        declarations: list[tuple[PluginManifest, dict[str, Any]]] = []
        try:
            for manifest in self.manifests:
                if not manifest.enabled:
                    continue
                spec = self._validate_admitted_message_terminal_handler_spec(manifest)
                if spec is not None and spec['phase'] == phase_value:
                    declarations.append((manifest, spec))
        except ConfiguredPluginAdmittedMessageTerminalHandlerError as exc:
            self.services.audit('configured_admitted_message_terminal_handler_invalid', error=str(exc))
            return None
        if not declarations:
            return None
        names = [item[1]['name'] for item in declarations]
        operations = [item[1]['operation'] for item in declarations]
        orders = [item[1]['order'] for item in declarations]
        if len(set(names)) != len(names) or len(set(operations)) != len(operations) or len(set(orders)) != len(orders):
            self.services.audit('configured_admitted_message_terminal_handler_ambiguous', plugins=[item[0].name for item in declarations])
            return None
        for manifest, spec in sorted(declarations, key=lambda item: item[1]['order']):
            legacy_context = copy.deepcopy(payload) if isinstance(payload, dict) else {}
            legacy_context['_alyx_internal_operation'] = spec['operation']
            legacy_context['_alyx_internal_payload'] = copy.deepcopy(payload) if isinstance(payload, dict) else {}
            try:
                result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', legacy_context))
            except Exception as exc:
                self.services.audit('configured_admitted_message_terminal_handler_dispatch_error', plugin=manifest.name, error_type=exc.__class__.__name__)
                continue
            if result.type == PluginResultType.PASS:
                continue
            routed = result.to_legacy()
            decision = routed.get('decision') if isinstance(routed, dict) else None
            if isinstance(decision, dict) and set(decision) == {'outcome'} and decision.get('outcome') == 'pass':
                continue
            if isinstance(decision, dict) and decision.get('outcome') == 'handled' and isinstance(decision.get('reply'), str) and len(decision['reply']) <= _ADMITTED_MESSAGE_TERMINAL_REPLY_MAX_CHARS:
                audit_events = self._normalize_admitted_message_terminal_audit_events(decision.get('audit_events', []))
                post_primary_delivery = self._normalize_post_primary_delivery(decision.get('post_primary_delivery'))
                expected_keys = {'outcome', 'reply'}
                if 'audit_events' in decision:
                    expected_keys.add('audit_events')
                if 'post_primary_delivery' in decision:
                    expected_keys.add('post_primary_delivery')
                if (
                    set(decision) == expected_keys
                    and audit_events is not None
                    and ('post_primary_delivery' not in decision or post_primary_delivery is not None)
                ):
                    response: dict[str, Any] = {'plugin': manifest.name, 'reply': decision['reply']}
                    if audit_events:
                        response['audit_events'] = [
                            {'event_type': event['event_type'], 'payload': dict(event['payload'])}
                            for event in audit_events
                        ]
                    if post_primary_delivery is not None:
                        response['post_primary_delivery'] = post_primary_delivery
                    return response
            self.services.audit('configured_admitted_message_terminal_handler_invalid_receipt', plugin=manifest.name)
        return None

    @classmethod
    def _validate_fail_closed_terminal_command_spec(cls, manifest: PluginManifest) -> dict[str, Any] | None:
        raw = manifest.config.get('fail_closed_terminal_command') if isinstance(manifest.config, dict) else None
        if raw is None:
            return None
        expected = {'name', 'operation', 'order', 'phase', 'candidate_prefixes', 'unavailable_reply', 'unavailable_event_type'}
        if not isinstance(raw, dict) or set(raw) != expected:
            raise ConfiguredPluginFailClosedTerminalCommandError(f'fail_closed_terminal_command_spec_invalid:{manifest.name}')
        name = raw.get('name')
        operation = raw.get('operation')
        order = raw.get('order')
        phase = raw.get('phase')
        prefixes = raw.get('candidate_prefixes')
        unavailable_reply = raw.get('unavailable_reply')
        unavailable_event_type = raw.get('unavailable_event_type')
        if not isinstance(name, str) or not _HTTP_CAPABILITY.fullmatch(name):
            raise ConfiguredPluginFailClosedTerminalCommandError(f'fail_closed_terminal_command_name_invalid:{manifest.name}')
        if not isinstance(operation, str) or not _VERSIONED_OPERATION.fullmatch(operation) or not operation.startswith(f'{manifest.name}.'):
            raise ConfiguredPluginFailClosedTerminalCommandError(f'fail_closed_terminal_command_operation_invalid:{manifest.name}')
        if isinstance(order, bool) or not isinstance(order, int) or not 0 <= order <= 9999:
            raise ConfiguredPluginFailClosedTerminalCommandError(f'fail_closed_terminal_command_order_invalid:{manifest.name}')
        if not isinstance(phase, str) or phase not in _FAIL_CLOSED_TERMINAL_COMMAND_PHASES:
            raise ConfiguredPluginFailClosedTerminalCommandError(f'fail_closed_terminal_command_phase_invalid:{manifest.name}')
        if (
            not isinstance(prefixes, list)
            or not 1 <= len(prefixes) <= _FAIL_CLOSED_TERMINAL_COMMAND_PREFIXES_MAX
            or any(not isinstance(prefix, str) or not prefix or prefix != prefix.strip() or len(prefix) > _FAIL_CLOSED_TERMINAL_COMMAND_PREFIX_MAX_CHARS for prefix in prefixes)
            or len(set(prefixes)) != len(prefixes)
        ):
            raise ConfiguredPluginFailClosedTerminalCommandError(f'fail_closed_terminal_command_prefixes_invalid:{manifest.name}')
        if (
            not isinstance(unavailable_reply, str)
            or not unavailable_reply.strip()
            or len(unavailable_reply) > _ADMITTED_MESSAGE_TERMINAL_REPLY_MAX_CHARS
            or not isinstance(unavailable_event_type, str)
            or not _FAIL_CLOSED_TERMINAL_COMMAND_EVENT_TYPE.fullmatch(unavailable_event_type)
        ):
            raise ConfiguredPluginFailClosedTerminalCommandError(f'fail_closed_terminal_command_fallback_invalid:{manifest.name}')
        return {
            'name': name, 'operation': operation, 'order': order, 'phase': phase,
            'candidate_prefixes': list(prefixes), 'unavailable_reply': unavailable_reply,
            'unavailable_event_type': unavailable_event_type,
        }

    @staticmethod
    def _fail_closed_terminal_command_response(manifest: PluginManifest, spec: dict[str, Any], payload: Any) -> dict[str, Any]:
        source = payload if isinstance(payload, dict) else {}
        return {
            'plugin': manifest.name,
            'reply': str(spec['unavailable_reply']),
            'audit_events': [{
                'event_type': str(spec['unavailable_event_type']),
                'payload': {'actor_user_id': str(source.get('user_id') or '')},
            }],
        }

    def dispatch_configured_fail_closed_terminal_commands(self, payload: Any, *, phase: str) -> dict[str, Any] | None:
        """Dispatch a manifest-owned command lane without letting a candidate reach QQMA."""
        phase_value = str(phase or '').strip()
        if phase_value not in _FAIL_CLOSED_TERMINAL_COMMAND_PHASES:
            self.services.audit('configured_fail_closed_terminal_command_phase_invalid', phase=phase_value)
            return None
        declarations: list[tuple[PluginManifest, dict[str, Any]]] = []
        try:
            for manifest in self.manifests:
                spec = self._validate_fail_closed_terminal_command_spec(manifest)
                if spec is not None and spec['phase'] == phase_value:
                    declarations.append((manifest, spec))
        except ConfiguredPluginFailClosedTerminalCommandError as exc:
            self.services.audit('configured_fail_closed_terminal_command_invalid', error=str(exc))
            return {'plugin': 'air', 'reply': _FAIL_CLOSED_TERMINAL_COMMAND_CONFIG_REPLY, 'audit_events': []}
        if not declarations:
            return None
        names = [item[1]['name'] for item in declarations]
        operations = [item[1]['operation'] for item in declarations]
        orders = [item[1]['order'] for item in declarations]
        prefixes = [prefix for _manifest, spec in declarations for prefix in spec['candidate_prefixes']]
        if (
            len(set(names)) != len(names)
            or len(set(operations)) != len(operations)
            or len(set(orders)) != len(orders)
            or len(set(prefixes)) != len(prefixes)
            or any(first.startswith(second) or second.startswith(first) for index, first in enumerate(prefixes) for second in prefixes[index + 1:])
        ):
            self.services.audit('configured_fail_closed_terminal_command_ambiguous', plugins=[item[0].name for item in declarations])
            return {'plugin': 'air', 'reply': _FAIL_CLOSED_TERMINAL_COMMAND_CONFIG_REPLY, 'audit_events': []}
        source = payload if isinstance(payload, dict) else {}
        content = str(source.get('content') or '').strip()
        candidates = [item for item in declarations if any(content.startswith(prefix) for prefix in item[1]['candidate_prefixes'])]
        if not candidates:
            return None
        manifest, spec = sorted(candidates, key=lambda item: item[1]['order'])[0]
        fallback = self._fail_closed_terminal_command_response(manifest, spec, source)
        if not manifest.enabled:
            self.services.audit('configured_fail_closed_terminal_command_disabled', plugin=manifest.name)
            return fallback
        legacy_context = copy.deepcopy(source)
        legacy_context['_alyx_internal_operation'] = spec['operation']
        legacy_context['_alyx_internal_payload'] = copy.deepcopy(source)
        try:
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', legacy_context))
        except Exception as exc:
            self.services.audit('configured_fail_closed_terminal_command_dispatch_error', plugin=manifest.name, error_type=exc.__class__.__name__)
            return fallback
        if result.type == PluginResultType.PASS:
            self.services.audit('configured_fail_closed_terminal_command_candidate_pass', plugin=manifest.name)
            return fallback
        routed = result.to_legacy()
        decision = routed.get('decision') if isinstance(routed, dict) else None
        if isinstance(decision, dict) and decision.get('outcome') == 'handled' and isinstance(decision.get('reply'), str):
            audit_events = self._normalize_admitted_message_terminal_audit_events(decision.get('audit_events', []))
            if set(decision) in ({'outcome', 'reply'}, {'outcome', 'reply', 'audit_events'}) and len(decision['reply']) <= _ADMITTED_MESSAGE_TERMINAL_REPLY_MAX_CHARS and audit_events is not None:
                response: dict[str, Any] = {'plugin': manifest.name, 'reply': decision['reply']}
                if audit_events:
                    response['audit_events'] = audit_events
                return response
        self.services.audit('configured_fail_closed_terminal_command_invalid_receipt', plugin=manifest.name)
        return fallback

    @classmethod
    def _validate_post_normalization_message_gate_spec(cls, manifest: PluginManifest) -> dict[str, str] | None:
        raw = manifest.config.get('post_normalization_message_gate') if isinstance(manifest.config, dict) else None
        if raw is None:
            return None
        if not isinstance(raw, dict) or set(raw) != {'gate', 'operation', 'unavailable'}:
            raise ConfiguredPluginPostNormalizationMessageGateError(f'post_normalization_message_gate_spec_invalid:{manifest.name}')
        gate = raw.get('gate')
        operation = raw.get('operation')
        unavailable = raw.get('unavailable')
        if not isinstance(gate, str) or not _HTTP_CAPABILITY.fullmatch(gate):
            raise ConfiguredPluginPostNormalizationMessageGateError(f'post_normalization_message_gate_name_invalid:{manifest.name}')
        if not isinstance(operation, str) or not _VERSIONED_OPERATION.fullmatch(operation) or not operation.startswith(f'{manifest.name}.'):
            raise ConfiguredPluginPostNormalizationMessageGateError(f'post_normalization_message_gate_operation_invalid:{manifest.name}')
        if not isinstance(unavailable, str) or unavailable not in _POST_NORMALIZATION_MESSAGE_GATE_POLICIES:
            raise ConfiguredPluginPostNormalizationMessageGateError(f'post_normalization_message_gate_unavailable_invalid:{manifest.name}')
        return {'gate': gate, 'operation': operation, 'unavailable': unavailable}

    def dispatch_configured_post_normalization_message_gate(self, gate: str, payload: Any) -> tuple[int, dict[str, Any]] | None:
        target = str(gate or '').strip()
        declared: tuple[PluginManifest, dict[str, str]] | None = None
        for manifest in self.manifests:
            spec = self._validate_post_normalization_message_gate_spec(manifest)
            if spec is None or spec['gate'] != target:
                continue
            if declared is not None:
                raise ConfiguredPluginPostNormalizationMessageGateError(f'post_normalization_message_gate_ambiguous:{target}')
            declared = (manifest, spec)
        if declared is None:
            return None
        manifest, spec = declared
        if not manifest.enabled:
            return None
        try:
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                '_alyx_internal_operation': spec['operation'],
                '_alyx_internal_payload': dict(payload) if isinstance(payload, dict) else {},
            }))
        except Exception as exc:
            self.services.audit('configured_post_normalization_message_gate_dispatch_error', gate=target, plugin=manifest.name, error_type=exc.__class__.__name__)
            return None
        if result.type == PluginResultType.PASS:
            return None
        routed = result.to_legacy()
        decision = routed.get('decision') if isinstance(routed, dict) else None
        if isinstance(decision, dict) and set(decision) == {'outcome'} and decision.get('outcome') == 'pass':
            return None
        if not (isinstance(decision, dict) and set(decision) == {'outcome', 'status', 'body'} and decision.get('outcome') == 'terminal'):
            return None
        status = decision.get('status')
        body = decision.get('body')
        if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599 and isinstance(body, dict):
            return status, dict(body)
        return None

    @classmethod
    def _validate_qqma_turn_policy_spec(cls, manifest: PluginManifest) -> dict[str, Any] | None:
        raw = manifest.config.get('qqma_turn_policy') if isinstance(manifest.config, dict) else None
        if raw is None:
            return None
        if not isinstance(raw, dict) or set(raw) != {
            'operation', 'rate_limit_exempt', 'quota_exempt', 'quota_exempt_reason',
        }:
            raise ConfiguredPluginQQMATurnPolicyError(f'qqma_turn_policy_spec_invalid:{manifest.name}')
        operation = raw.get('operation')
        if (
            not isinstance(operation, str)
            or not _VERSIONED_OPERATION.fullmatch(operation)
            or not operation.startswith(f'{manifest.name}.')
        ):
            raise ConfiguredPluginQQMATurnPolicyError(f'qqma_turn_policy_operation_invalid:{manifest.name}')
        rate_limit_exempt = raw.get('rate_limit_exempt')
        quota_exempt = raw.get('quota_exempt')
        if type(rate_limit_exempt) is not bool or type(quota_exempt) is not bool:
            raise ConfiguredPluginQQMATurnPolicyError(f'qqma_turn_policy_exemptions_invalid:{manifest.name}')
        quota_exempt_reason = raw.get('quota_exempt_reason')
        if not isinstance(quota_exempt_reason, str) or not _QQMA_TURN_POLICY_REASON.fullmatch(quota_exempt_reason):
            raise ConfiguredPluginQQMATurnPolicyError(f'qqma_turn_policy_reason_invalid:{manifest.name}')
        return {
            'operation': operation,
            'rate_limit_exempt': rate_limit_exempt,
            'quota_exempt': quota_exempt,
            'quota_exempt_reason': quota_exempt_reason,
        }

    def resolve_configured_qqma_turn_policy(self, payload: Any) -> dict[str, Any]:
        """Project one manifest-declared plugin policy into transport-neutral QQMA facts."""
        declarations: list[tuple[PluginManifest, dict[str, Any]]] = []
        try:
            for manifest in self.manifests:
                spec = self._validate_qqma_turn_policy_spec(manifest)
                if spec is not None and manifest.enabled:
                    declarations.append((manifest, spec))
        except ConfiguredPluginQQMATurnPolicyError as exc:
            self.services.audit('configured_qqma_turn_policy_invalid', error=str(exc))
            return dict(_NEUTRAL_QQMA_TURN_POLICY)
        if not declarations:
            self.services.audit('configured_qqma_turn_policy_neutral', classification='missing')
            return dict(_NEUTRAL_QQMA_TURN_POLICY)
        if len(declarations) != 1:
            self.services.audit('configured_qqma_turn_policy_ambiguous', plugins=[item[0].name for item in declarations])
            return dict(_NEUTRAL_QQMA_TURN_POLICY)
        manifest, spec = declarations[0]
        try:
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                '_alyx_internal_operation': spec['operation'],
                '_alyx_internal_payload': dict(payload) if isinstance(payload, dict) else {},
            }))
        except Exception as exc:
            self.services.audit('configured_qqma_turn_policy_dispatch_error', plugin=manifest.name, error_type=exc.__class__.__name__)
            return dict(_NEUTRAL_QQMA_TURN_POLICY)
        if result.type == PluginResultType.PASS:
            self.services.audit('configured_qqma_turn_policy_neutral', plugin=manifest.name, classification='pass')
            return dict(_NEUTRAL_QQMA_TURN_POLICY)
        routed = result.to_legacy()
        decision = routed.get('decision') if isinstance(routed, dict) else None
        if isinstance(decision, dict) and set(decision) == {'outcome'} and decision.get('outcome') == 'pass':
            self.services.audit('configured_qqma_turn_policy_neutral', plugin=manifest.name, classification='pass')
            return dict(_NEUTRAL_QQMA_TURN_POLICY)
        if isinstance(decision, dict) and set(decision) == {'outcome'} and decision.get('outcome') == 'apply':
            return {
                'rate_limit_exempt': spec['rate_limit_exempt'],
                'quota_exempt': spec['quota_exempt'],
                'quota_exempt_reason': spec['quota_exempt_reason'],
            }
        self.services.audit('configured_qqma_turn_policy_invalid_receipt', plugin=manifest.name)
        return dict(_NEUTRAL_QQMA_TURN_POLICY)

    @classmethod
    def _validate_qqma_turn_entitlement_spec(cls, manifest: PluginManifest) -> dict[str, str] | None:
        raw = manifest.config.get('qqma_turn_entitlement') if isinstance(manifest.config, dict) else None
        if raw is None:
            return None
        if not isinstance(raw, dict) or set(raw) != {'operation'}:
            raise ConfiguredPluginQQMATurnEntitlementError(f'qqma_turn_entitlement_spec_invalid:{manifest.name}')
        operation = raw.get('operation')
        if not isinstance(operation, str) or not _VERSIONED_OPERATION.fullmatch(operation) or not operation.startswith(f'{manifest.name}.'):
            raise ConfiguredPluginQQMATurnEntitlementError(f'qqma_turn_entitlement_operation_invalid:{manifest.name}')
        return {'operation': operation}

    @staticmethod
    def _valid_qqma_turn_entitlement_receipt(value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or set(value) != {'outcome', 'reply', 'prompt_context', 'delivery_effect', 'audit_events'}:
            return None
        outcome, reply = value.get('outcome'), value.get('reply')
        prompt_context, effect, audit_events = value.get('prompt_context'), value.get('delivery_effect'), value.get('audit_events')
        if outcome not in {'allow', 'deny'} or not isinstance(reply, str) or not isinstance(prompt_context, dict) or not isinstance(audit_events, list):
            return None
        if (outcome == 'allow') != (not reply.strip()):
            return None
        if len(audit_events) > 32 or not all(isinstance(item, dict) for item in audit_events):
            return None
        if effect is not None:
            if not isinstance(effect, dict) or set(effect) != {'text', 'recipient_user_id', 'confirmed_primary_only'}:
                return None
            if not isinstance(effect['text'], str) or not effect['text'].strip() or not isinstance(effect['recipient_user_id'], str) or not effect['recipient_user_id'].strip() or effect['confirmed_primary_only'] is not True:
                return None
        try:
            encoded = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        except (TypeError, ValueError):
            return None
        if len(encoded.encode('utf-8')) > 24_000:
            return None
        return copy.deepcopy(value)

    def resolve_configured_qqma_turn_entitlement(self, payload: Any) -> dict[str, Any] | None:
        """Resolve one manifest-declared, domain-owned turn entitlement receipt.

        Missing, duplicate, disabled, malformed, and failing providers deliberately
        stay neutral: AIR does not invent admission, charging, or delivery policy.
        """
        declarations: list[tuple[PluginManifest, dict[str, str]]] = []
        try:
            for manifest in self.manifests:
                spec = self._validate_qqma_turn_entitlement_spec(manifest)
                if spec is not None and manifest.enabled:
                    declarations.append((manifest, spec))
        except ConfiguredPluginQQMATurnEntitlementError as exc:
            self.services.audit('configured_qqma_turn_entitlement_neutral', classification='invalid', error=str(exc))
            return None
        if len(declarations) != 1:
            self.services.audit('configured_qqma_turn_entitlement_neutral', classification='missing' if not declarations else 'ambiguous')
            return None
        manifest, spec = declarations[0]
        try:
            result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                '_alyx_internal_operation': spec['operation'],
                '_alyx_internal_payload': copy.deepcopy(payload if isinstance(payload, dict) else {}),
            }))
        except Exception as exc:
            self.services.audit('configured_qqma_turn_entitlement_neutral', plugin=manifest.name, classification='dispatch_error', error_type=exc.__class__.__name__)
            return None
        if result.type == PluginResultType.PASS:
            self.services.audit('configured_qqma_turn_entitlement_neutral', plugin=manifest.name, classification='pass')
            return None
        routed = result.to_legacy()
        receipt = routed.get('decision') if isinstance(routed, dict) else None
        valid = self._valid_qqma_turn_entitlement_receipt(receipt)
        if valid is None:
            self.services.audit('configured_qqma_turn_entitlement_neutral', plugin=manifest.name, classification='invalid_receipt')
            return None
        return valid

    @classmethod
    def _validate_pre_qqma_terminal_command_spec(cls, manifest: PluginManifest) -> dict[str, Any] | None:
        raw = manifest.pre_qqma_terminal_command
        if raw is None:
            return None
        if not isinstance(raw, dict) or set(raw) != {'name', 'operation', 'order', 'phase'}:
            raise ConfiguredPluginPreQQMATerminalCommandError(f'pre_qqma_terminal_command_spec_invalid:{manifest.name}')
        name = raw.get('name')
        operation = raw.get('operation')
        order = raw.get('order')
        phase = raw.get('phase')
        if not isinstance(name, str) or not _HTTP_CAPABILITY.fullmatch(name):
            raise ConfiguredPluginPreQQMATerminalCommandError(f'pre_qqma_terminal_command_name_invalid:{manifest.name}')
        if (
            not isinstance(operation, str)
            or not _VERSIONED_OPERATION.fullmatch(operation)
            or not operation.startswith(f'{manifest.name}.')
        ):
            raise ConfiguredPluginPreQQMATerminalCommandError(f'pre_qqma_terminal_command_operation_invalid:{manifest.name}')
        if isinstance(order, bool) or not isinstance(order, int):
            raise ConfiguredPluginPreQQMATerminalCommandError(f'pre_qqma_terminal_command_order_invalid:{manifest.name}')
        if not isinstance(phase, str) or phase not in _PRE_QQMA_TERMINAL_COMMAND_PHASES:
            raise ConfiguredPluginPreQQMATerminalCommandError(f'pre_qqma_terminal_command_phase_invalid:{manifest.name}')
        return {'name': name, 'operation': operation, 'order': order, 'phase': phase}

    def resolve_configured_pre_qqma_terminal_command(self, payload: Any, *, phase: str) -> str | None:
        """Run one manifest-declared terminal-command phase before QQMA.

        Plugins own their command grammars.  AIR only invokes a phase declared
        in the manifest, in deterministic order, and accepts one strict
        terminal receipt.  Invalid global declarations fail closed; one
        plugin's runtime failure is isolated so another declaration in the
        same phase can still handle its own command.
        """
        if phase not in _PRE_QQMA_TERMINAL_COMMAND_PHASES:
            self.services.audit('configured_pre_qqma_terminal_command_phase_invalid', phase=str(phase or ''))
            return None
        declarations: list[tuple[PluginManifest, dict[str, Any]]] = []
        try:
            for manifest in self.manifests:
                spec = self._validate_pre_qqma_terminal_command_spec(manifest)
                if spec is not None and manifest.enabled:
                    declarations.append((manifest, spec))
        except ConfiguredPluginPreQQMATerminalCommandError as exc:
            self.services.audit('configured_pre_qqma_terminal_command_invalid', error=str(exc))
            return None
        if not declarations:
            return None
        names = [item[1]['name'] for item in declarations]
        operations = [item[1]['operation'] for item in declarations]
        orders = [item[1]['order'] for item in declarations]
        if len(set(names)) != len(names) or len(set(operations)) != len(operations) or len(set(orders)) != len(orders):
            self.services.audit('configured_pre_qqma_terminal_command_ambiguous', plugins=[item[0].name for item in declarations])
            return None
        for manifest, spec in sorted(
            (item for item in declarations if item[1]['phase'] == phase),
            key=lambda item: item[1]['order'],
        ):
            try:
                result = self.dispatch_named_message(manifest.name, PluginContext.from_legacy('', {
                    '_alyx_internal_operation': spec['operation'],
                    '_alyx_internal_payload': dict(payload) if isinstance(payload, dict) else {},
                }))
            except Exception as exc:
                self.services.audit('configured_pre_qqma_terminal_command_dispatch_error', plugin=manifest.name, error_type=exc.__class__.__name__)
                continue
            if result.type == PluginResultType.PASS:
                continue
            routed = result.to_legacy()
            decision = routed.get('decision') if isinstance(routed, dict) else None
            if isinstance(decision, dict) and set(decision) == {'outcome'} and decision.get('outcome') == 'pass':
                continue
            if (
                isinstance(decision, dict)
                and set(decision) == {'outcome', 'reply'}
                and decision.get('outcome') == 'handled'
                and isinstance(decision.get('reply'), str)
                and bool(decision['reply'].strip())
                and len(decision['reply']) <= _PRE_QQMA_TERMINAL_REPLY_MAX_CHARS
            ):
                return decision['reply']
            self.services.audit('configured_pre_qqma_terminal_command_invalid_receipt', plugin=manifest.name)
        return None

    @staticmethod
    def _lifecycle_value_matches(value: Any, expected_type: str) -> bool:
        if expected_type == 'mapping':
            return isinstance(value, dict)
        if expected_type == 'nonempty_string':
            return isinstance(value, str) and bool(value.strip())
        return False

    @classmethod
    def _validate_lifecycle_schema(cls, plugin: str, label: str, raw: Any, *, failure: bool = False) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise _lifecycle_error(f'{plugin}.{label} must be a mapping')
        keys = raw.get('keys')
        if not isinstance(keys, list) or not keys or any(not isinstance(key, str) or not key for key in keys):
            raise _lifecycle_error(f'{plugin}.{label}.keys must be a nonempty string list')
        if len(set(keys)) != len(keys) or 'outcome' not in keys:
            raise _lifecycle_error(f'{plugin}.{label}.keys must contain outcome exactly once')
        outcomes = raw.get('outcomes')
        if failure:
            outcome = raw.get('outcome')
            if not isinstance(outcome, str) or not outcome:
                raise _lifecycle_error(f'{plugin}.{label}.outcome must be a nonempty string')
            outcomes = [outcome]
        if not isinstance(outcomes, list) or not outcomes or any(not isinstance(value, str) or not value for value in outcomes):
            raise _lifecycle_error(f'{plugin}.{label}.outcomes must be a nonempty string list')
        if len(set(outcomes)) != len(outcomes):
            raise _lifecycle_error(f'{plugin}.{label}.outcomes must not contain duplicates')
        value_types = raw.get('value_types') or {}
        if not isinstance(value_types, dict):
            raise _lifecycle_error(f'{plugin}.{label}.value_types must be a mapping')
        normalized_types: dict[str, str] = {}
        for field, expected_type in value_types.items():
            if not isinstance(field, str) or field not in keys or field == 'outcome':
                raise _lifecycle_error(f'{plugin}.{label}.value_types field is invalid')
            if not isinstance(expected_type, str) or expected_type not in _LIFECYCLE_VALUE_TYPES:
                raise _lifecycle_error(f'{plugin}.{label}.value_types has unsupported type')
            normalized_types[field] = expected_type
        return {'keys': frozenset(keys), 'outcomes': frozenset(outcomes), 'value_types': normalized_types}

    @classmethod
    def _validate_lifecycle_spec(cls, manifest: PluginManifest, phase: str) -> dict[str, Any] | None:
        lifecycle = manifest.config.get('lifecycle') if isinstance(manifest.config, dict) else None
        if lifecycle is None:
            return None
        if not isinstance(lifecycle, dict):
            raise _lifecycle_error(f'{manifest.name}.lifecycle must be a mapping')
        raw = lifecycle.get(phase)
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise _lifecycle_error(f'{manifest.name}.lifecycle.{phase} must be a mapping')
        allowed = {
            'checkpoint', 'order', 'operation', 'dispatch', 'success', 'failure',
            'on_missing', 'on_invalid', 'on_failed', 'on_dispatch_error',
        }
        unknown = set(raw) - allowed
        if unknown:
            raise _lifecycle_error(f'{manifest.name}.lifecycle.{phase} has unknown keys: {sorted(unknown)}')
        checkpoint = raw.get('checkpoint')
        if not isinstance(checkpoint, str) or checkpoint not in _LIFECYCLE_CHECKPOINTS or not checkpoint.startswith(f'{phase}.'):
            raise _lifecycle_error(f'{manifest.name}.lifecycle.{phase}.checkpoint is invalid')
        order = raw.get('order')
        if isinstance(order, bool) or not isinstance(order, int):
            raise _lifecycle_error(f'{manifest.name}.lifecycle.{phase}.order must be an integer')
        operation = raw.get('operation')
        if not isinstance(operation, str) or not _VERSIONED_OPERATION.fullmatch(operation):
            raise _lifecycle_error(f'{manifest.name}.lifecycle.{phase}.operation must be versioned')
        dispatch = raw.get('dispatch')
        if dispatch not in {'sync', 'async'}:
            raise _lifecycle_error(f'{manifest.name}.lifecycle.{phase}.dispatch is invalid')
        policies: dict[str, str] = {}
        for classification in ('missing', 'invalid', 'failed', 'dispatch_error'):
            policy = raw.get(f'on_{classification}')
            if not isinstance(policy, str) or policy not in _LIFECYCLE_POLICIES:
                raise _lifecycle_error(f'{manifest.name}.lifecycle.{phase}.on_{classification} is invalid')
            policies[classification] = policy
        return {
            'plugin': manifest.name,
            'checkpoint': checkpoint,
            'order': order,
            'operation': operation,
            'dispatch': dispatch,
            'success': cls._validate_lifecycle_schema(manifest.name, f'lifecycle.{phase}.success', raw.get('success')),
            'failure': cls._validate_lifecycle_schema(manifest.name, f'lifecycle.{phase}.failure', raw.get('failure'), failure=True),
            'policies': policies,
        }

    @classmethod
    def _matches_lifecycle_schema(cls, decision: Any, schema: dict[str, Any]) -> bool:
        if not isinstance(decision, dict) or set(decision) != schema['keys']:
            return False
        if decision.get('outcome') not in schema['outcomes']:
            return False
        return all(cls._lifecycle_value_matches(decision.get(field), expected_type) for field, expected_type in schema['value_types'].items())

    def _configured_lifecycle_specs(self, phase: str, checkpoint: str) -> list[dict[str, Any]]:
        if checkpoint not in _LIFECYCLE_CHECKPOINTS or not checkpoint.startswith(f'{phase}.'):
            raise _lifecycle_error(f'checkpoint {checkpoint!r} does not belong to phase {phase!r}')
        specs: dict[str, dict[str, Any]] = {}
        for manifest in self.manifests:
            if manifest.enabled:
                spec = self._validate_lifecycle_spec(manifest, phase)
                if spec is not None:
                    specs[manifest.name] = spec
        for manifest in self.manifests:
            spec = specs.get(manifest.name)
            if spec is None or spec['checkpoint'] != checkpoint:
                continue
            for dependency in manifest.depends_on:
                dependency_spec = specs.get(dependency)
                if dependency_spec is not None and dependency_spec['checkpoint'] == checkpoint and dependency_spec['order'] > spec['order']:
                    raise _lifecycle_error(f'{manifest.name}.{phase} is ordered before lifecycle dependency {dependency}')
        return sorted(
            (spec for spec in specs.values() if spec['checkpoint'] == checkpoint),
            key=lambda spec: (spec['order'], self._manifest_position(spec['plugin'])),
        )

    async def dispatch_configured_lifecycle(self, phase: str, checkpoint: str) -> list[ConfiguredPluginLifecycleReceipt]:
        """Run opt-in plugin lifecycle operations at one framework checkpoint."""
        if phase not in {'startup', 'shutdown'}:
            raise _lifecycle_error(f'unsupported phase {phase!r}')
        receipts: list[ConfiguredPluginLifecycleReceipt] = []
        for spec in self._configured_lifecycle_specs(phase, checkpoint):
            decision: dict[str, Any] | None = None
            error_type = ''
            try:
                context = PluginContext.from_legacy('', {'_alyx_internal_operation': spec['operation']})
                result = (
                    await self.dispatch_named_async_message(spec['plugin'], context)
                    if spec['dispatch'] == 'async'
                    else self.dispatch_named_message(spec['plugin'], context)
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                classification = 'dispatch_error'
                error_type = exc.__class__.__name__
            else:
                if result.type in {PluginResultType.PASS, PluginResultType.ERROR}:
                    classification = 'missing'
                else:
                    payload = result.payload if isinstance(result.payload, dict) else {}
                    candidate = payload.get('decision')
                    if self._matches_lifecycle_schema(candidate, spec['failure']):
                        classification = 'failed'
                        decision = dict(candidate)
                    elif self._matches_lifecycle_schema(candidate, spec['success']):
                        classification = 'success'
                        decision = dict(candidate)
                    else:
                        classification = 'invalid'
            policy = 'ignore' if classification == 'success' else spec['policies'][classification]
            receipt = ConfiguredPluginLifecycleReceipt(
                plugin=spec['plugin'], phase=phase, checkpoint=checkpoint,
                operation=spec['operation'], classification=classification,
                policy=policy, decision=decision, error_type=error_type,
            )
            receipts.append(receipt)
            if classification != 'success' and policy == 'audit':
                audit_payload: dict[str, Any] = {
                    'plugin': receipt.plugin,
                    'phase': receipt.phase,
                    'checkpoint': receipt.checkpoint,
                    'operation': receipt.operation,
                    'classification': receipt.classification,
                }
                if receipt.error_type:
                    audit_payload['error_type'] = receipt.error_type
                if receipt.classification == 'failed' and receipt.decision is not None:
                    audit_payload['error'] = str(receipt.decision['error'])[:300]
                self.services.audit('plugin_lifecycle_nonfatal', **audit_payload)
            if classification != 'success' and policy == 'fatal':
                reason = error_type or classification
                raise ConfiguredPluginLifecycleError(
                    f'configured_plugin_lifecycle_{classification}:{spec["plugin"]}:{spec["operation"]}:{reason}'
                )
        return receipts


@dataclass
class PluginRuntime:
    """Lazy process-local owner for the configured plugin host."""

    config_path: str | Path | None = None
    services: PluginServices = field(default_factory=PluginServices)
    _host: PluginHost | None = field(default=None, init=False, repr=False)

    def host(self) -> PluginHost:
        if self._host is None:
            self._host = build_default_plugin_host(self.config_path, services=self.services)
        return self._host

    def dispatch_named_message(self, name: str, context: PluginContext) -> PluginResult:
        return self.host().dispatch_named_message(name, context)

    def dispatch_configured_non_at_handlers(self, content: str, context: dict[str, Any]) -> dict[str, Any] | None:
        return self.host().dispatch_configured_non_at_handlers(content, context)

    def resolve_configured_public_asset(self, asset_name: str, file_path: str) -> Path | None:
        return self.host().resolve_configured_public_asset(asset_name, file_path)

    def outbound_public_asset_url(self, local_path: str, public_base_url: str) -> str | None:
        return self.host().outbound_public_asset_url(local_path, public_base_url)

    def dispatch_configured_http_capability(self, capability: str, body: dict[str, Any]) -> PluginResult:
        return self.host().dispatch_configured_http_capability(capability, body)

    def dispatch_configured_external_webhook(self, webhook: str, body: Any, query: dict[str, Any] | None = None) -> PluginResult:
        return self.host().dispatch_configured_external_webhook(webhook, body, query)

    def dispatch_configured_onebot_inbound_hook(
        self,
        hook: str,
        event: Any,
        transport: str,
        *,
        dry_run: bool = False,
        effective_self_id: str = '',
    ) -> PluginResult:
        return self.host().dispatch_configured_onebot_inbound_hook(
            hook,
            event,
            transport,
            dry_run=dry_run,
            effective_self_id=effective_self_id,
        )

    def dispatch_configured_admitted_message_action(self, action: str, payload: Any) -> bool:
        return self.host().dispatch_configured_admitted_message_action(action, payload)

    def dispatch_configured_admitted_message_observers(self, event: str, payload: Any) -> int:
        return self.host().dispatch_configured_admitted_message_observers(event, payload)

    def resolve_configured_admitted_message_action_receipt(self, action: str, payload: Any) -> dict[str, Any] | None:
        return self.host().resolve_configured_admitted_message_action_receipt(action, payload)

    def resolve_configured_router_capability(self, capability: str, payload: Any) -> dict[str, Any] | None:
        return self.host().resolve_configured_router_capability(capability, payload)

    def resolve_configured_admitted_message_ingress_router(self, payload: Any) -> dict[str, Any] | None:
        return self.host().resolve_configured_admitted_message_ingress_router(payload)

    def dispatch_configured_admitted_message_ingress_gates(self, event: Any) -> dict[str, Any] | None:
        return self.host().dispatch_configured_admitted_message_ingress_gates(event)

    def dispatch_configured_admitted_message_terminal_handlers(self, payload: Any, *, phase: str) -> dict[str, Any] | None:
        return self.host().dispatch_configured_admitted_message_terminal_handlers(payload, phase=phase)

    def dispatch_configured_fail_closed_terminal_commands(self, payload: Any, *, phase: str) -> dict[str, Any] | None:
        return self.host().dispatch_configured_fail_closed_terminal_commands(payload, phase=phase)

    def dispatch_configured_post_normalization_message_gate(self, gate: str, payload: Any) -> tuple[int, dict[str, Any]] | None:
        return self.host().dispatch_configured_post_normalization_message_gate(gate, payload)

    def resolve_configured_qqma_turn_policy(self, payload: Any) -> dict[str, Any]:
        return self.host().resolve_configured_qqma_turn_policy(payload)

    def resolve_configured_qqma_turn_entitlement(self, payload: Any) -> dict[str, Any] | None:
        return self.host().resolve_configured_qqma_turn_entitlement(payload)

    def resolve_configured_pre_qqma_terminal_command(self, payload: Any, *, phase: str) -> str | None:
        return self.host().resolve_configured_pre_qqma_terminal_command(payload, phase=phase)

    def collect_configured_health_projections(self) -> dict[str, dict[str, Any]]:
        return self.host().collect_configured_health_projections()

    async def dispatch_named_async_message(self, name: str, context: PluginContext) -> PluginResult:
        return await self.host().dispatch_named_async_message(name, context)

    def dispatch_message(self, context: PluginContext) -> PluginResult:
        return self.host().dispatch_message(context)

    def get_service(self, name: str) -> Any | None:
        return self.host().get_service(name)

    def emit_event(self, event: dict[str, Any]) -> list[PluginEventOutcome]:
        return self.host().emit_event(event)

    def qqma_prompt_contributors(self) -> list[dict[str, Any]]:
        return self.host().qqma_prompt_contributors()

    def qqma_execution_profile_contributors(self) -> list[dict[str, str | int]]:
        return self.host().qqma_execution_profile_contributors()

    def qqma_prompt_context_enrichers(self) -> list[dict[str, str | int | list[str]]]:
        return self.host().qqma_prompt_context_enrichers()

    def qqma_output_postprocessors(self) -> list[dict[str, str | int]]:
        return self.host().qqma_output_postprocessors()

    def qqma_event_metadata_keys(self) -> list[str]:
        return self.host().qqma_event_metadata_keys()

    def qqma_model_output_fields(self) -> list[dict[str, Any]]:
        return self.host().qqma_model_output_fields()

    def outbound_presentation_token_resolvers(self) -> list[dict[str, str | int]]:
        return self.host().outbound_presentation_token_resolvers()

    def qqma_identity_augmentation_provider(self) -> dict[str, str | int] | None:
        return self.host().qqma_identity_augmentation_provider()

    async def dispatch_configured_lifecycle(self, phase: str, checkpoint: str) -> list[ConfiguredPluginLifecycleReceipt]:
        return await self.host().dispatch_configured_lifecycle(phase, checkpoint)

    def dispatch_legacy(self, content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
        result = self.dispatch_message(PluginContext.from_legacy(content, context))
        return result.to_legacy()

    def dispatch_named_legacy(self, name: str, content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
        result = self.dispatch_named_message(name, PluginContext.from_legacy(content, context))
        return result.to_legacy()

    def dispatch_configured_http_capability_legacy(self, capability: str, body: dict[str, Any]) -> str | dict[str, Any] | None:
        return self.dispatch_configured_http_capability(capability, body).to_legacy()

    def dispatch_configured_external_webhook_legacy(self, webhook: str, body: Any, query: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
        return self.dispatch_configured_external_webhook(webhook, body, query).to_legacy()

    def dispatch_configured_onebot_inbound_hook_legacy(
        self,
        hook: str,
        event: Any,
        transport: str,
        *,
        dry_run: bool = False,
        effective_self_id: str = '',
    ) -> str | dict[str, Any] | None:
        return self.dispatch_configured_onebot_inbound_hook(
            hook,
            event,
            transport,
            dry_run=dry_run,
            effective_self_id=effective_self_id,
        ).to_legacy()

    async def dispatch_named_async_legacy(self, name: str, content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
        result = await self.dispatch_named_async_message(name, PluginContext.from_legacy(content, context))
        return result.to_legacy()

    def reset(self) -> None:
        if self._host is not None:
            for loaded in reversed(self._host.plugins):
                shutdown = getattr(loaded.instance, 'shutdown', None)
                if callable(shutdown):
                    shutdown()
        self._host = None


def _default_plugin_config_path() -> Path:
    """Resolve the plugin manifest from AIR Plugin Runtime's required root."""
    runtime_root = str(os.getenv('ALYX_RUNTIME_ROOT') or '').strip()
    if not runtime_root:
        raise RuntimeError('plugin_runtime_root_required')
    path = Path(runtime_root).expanduser().resolve() / 'plugins.yaml'
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def load_plugin_manifests(config_path: str | Path | None = None) -> list[PluginManifest]:
    path = Path(config_path) if config_path else _default_plugin_config_path()
    if not path.exists():
        raise FileNotFoundError(f'plugin config not found: {path}')
    raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    if not isinstance(raw, dict):
        raise ValueError(f'plugin config must be a mapping: {path}')
    entries = raw.get('plugins') or []
    if not isinstance(entries, list) or not entries:
        raise ValueError(f'plugin config contains no plugins: {path}')
    manifests: list[PluginManifest] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f'invalid plugin entry in {path}: expected mapping')
        manifest = PluginManifest.from_dict(entry)
        if not manifest.name or not manifest.module:
            raise ValueError(f'invalid plugin entry in {path}: name and module are required')
        manifests.append(manifest)
    names = [manifest.name for manifest in manifests]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f'duplicate plugin names in {path}: {duplicates}')
    return manifests


def build_default_plugin_host(config_path: str | Path | None = None, services: PluginServices | None = None) -> PluginHost:
    return PluginHost(manifests=load_plugin_manifests(config_path), services=services or PluginServices())
