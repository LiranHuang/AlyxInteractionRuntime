from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import unicodedata
import wave
from pathlib import Path
from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices

SERVICE_ROOT = Path(__file__).resolve().parents[2] / "qq_agent_service"
DEFAULT_OUTPUT_ROOT = SERVICE_ROOT / "state/plugins/soulx_singing/generated"
DEFAULT_PROMPT = SERVICE_ROOT / "state/plugins/soulx_singing/prompt/alyx-soulx-prompt-r1.wav"
DEFAULT_PROMPT_METADATA = SERVICE_ROOT.parent / "qq_agent_service/state/models/soulx_svc/soulx-singer/example/audio/zh_prompt.json"
SOULX_COMMIT = "81aeb3ae772c70093c3de74dc23c92d983801ae4"
SOULX_REPOSITORY = "https://github.com/Soul-AILab/SoulX-Singer.git"
DEFAULT_SOULX_ROOT = SERVICE_ROOT / "state/models/soulx_svc/soulx-singer"
DEFAULT_SOULX_ADAPTER = SERVICE_ROOT.parent / "scripts/soulx_singer_adapter.py"
SERVICE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.@-]+$")
PITCH_MIN, PITCH_MAX, MAX_SCORE_NOTES = 0, 127, 512


class SoulXSingingError(RuntimeError):
    """Caller-safe error from the canonical SoulX-Singer route."""


def _path(value: Any, fallback: Path) -> Path:
    text = str(value or "").strip()
    if not text:
        return fallback
    candidate = Path(text).expanduser()
    return candidate if candidate.is_absolute() else SERVICE_ROOT.parent / candidate


def normalize_lyrics(value: str) -> str:
    return "".join(ch for ch in str(value) if not ch.isspace() and not unicodedata.category(ch).startswith(("P", "S")))


def validate_score(value: Any, lyrics: str) -> tuple[list[dict[str, Any]], bool]:
    notes = value.get("notes") if isinstance(value, dict) else value
    if not isinstance(notes, list) or not notes or len(notes) > MAX_SCORE_NOTES:
        raise SoulXSingingError("soulx_score_required")
    validated, tokens, total = [], [], 0.0
    for index, raw in enumerate(notes):
        if not isinstance(raw, dict):
            raise SoulXSingingError(f"soulx_score_note_invalid:{index}")
        rest = bool(raw.get("rest", False))
        try:
            seconds = float(raw.get("duration_seconds", raw.get("duration")))
        except (TypeError, ValueError) as exc:
            raise SoulXSingingError(f"soulx_score_duration_invalid:{index}") from exc
        if seconds < 0.05 or seconds > 30.0:
            raise SoulXSingingError(f"soulx_score_duration_invalid:{index}")
        total += seconds
        if rest:
            if raw.get("pitch") is not None or str(raw.get("lyric") or "").strip():
                raise SoulXSingingError(f"soulx_rest_must_not_have_pitch_or_lyric:{index}")
            validated.append({"rest": True, "duration_seconds": round(seconds, 6)})
            continue
        pitch, lyric = raw.get("pitch"), str(raw.get("lyric") or "").strip()
        if isinstance(pitch, bool) or not isinstance(pitch, int) or not PITCH_MIN <= pitch <= PITCH_MAX:
            raise SoulXSingingError(f"soulx_score_pitch_invalid:{index}")
        if not lyric or len(lyric) > 32:
            raise SoulXSingingError(f"soulx_score_lyric_required:{index}")
        tokens.append(lyric)
        validated.append({"pitch": pitch, "duration_seconds": round(seconds, 6), "lyric": lyric})
    if total > 180.0:
        raise SoulXSingingError("soulx_score_too_long")
    if normalize_lyrics("".join(tokens)) != normalize_lyrics(lyrics):
        raise SoulXSingingError("soulx_score_lyrics_mismatch")
    return validated, True


def _git(root: Path, *args: str) -> str:
    try:
        return subprocess.check_output(["git", "-C", str(root), *args], text=True, timeout=8).strip()
    except Exception as exc:
        raise SoulXSingingError("soulx_source_unverified") from exc


class SoulXSingingService:
    """Synchronous client for the sole local SoulX-Singer direct API."""

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = copy.deepcopy(config or {})
        self.services = services or PluginServices()
        self._generation_lock = threading.Lock()

    def _url(self, path: str) -> str:
        base = str(self.config.get("base_url") or "http://127.0.0.1:8015").rstrip("/")
        return f"{base}/{path.lstrip('/') }"

    def _json(self, path: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
        request = urllib.request.Request(self._url(path), data=json.dumps(body, ensure_ascii=False).encode(), headers={"Accept": "application/json", "Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
                value = json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            raise SoulXSingingError(f"soulx_service_http_{exc.code}") from exc
        except Exception as exc:
            raise SoulXSingingError(f"soulx_service_unavailable:{exc.__class__.__name__}") from exc
        if not isinstance(value, dict):
            raise SoulXSingingError("soulx_service_invalid_response")
        if value.get("ok") is False:
            raise SoulXSingingError(str(value.get("error") or "soulx_service_failed")[:160])
        return value

    def _allowed_output(self, value: Any) -> Path:
        raw = self.config.get("allowed_output_roots")
        roots = [_path(item, DEFAULT_OUTPUT_ROOT).resolve() for item in raw] if isinstance(raw, list) else [DEFAULT_OUTPUT_ROOT.resolve()]
        target = _path(value, _path(self.config.get("output_dir"), DEFAULT_OUTPUT_ROOT)).resolve()
        if not any(target == root or root in target.parents for root in roots):
            raise SoulXSingingError("soulx_output_directory_not_allowed")
        return target

    def _prompt(self) -> Path:
        target = _path(self.config.get("soulx_prompt_wav"), DEFAULT_PROMPT).resolve()
        roots = [_path(item, DEFAULT_PROMPT).resolve() for item in self.config.get("allowed_prompt_roots", [str(DEFAULT_PROMPT.parent)])]
        if not any(target == root or root in target.parents) or target.suffix.lower() != ".wav" or not target.is_file():
            raise SoulXSingingError("soulx_prompt_missing")
        try:
            with wave.open(str(target), "rb") as stream:
                if stream.getnchannels() != 1 or stream.getframerate() <= 0 or stream.getnframes() <= 0:
                    raise SoulXSingingError("soulx_prompt_undecodable")
        except (OSError, EOFError, wave.Error) as exc:
            raise SoulXSingingError("soulx_prompt_undecodable") from exc
        return target

    def _runtime_path(self, key: str, fallback: Path) -> Path:
        return _path(self.config.get(key), fallback).absolute()

    def _runtime_env(self) -> dict[str, str]:
        env = os.environ.copy()
        for key, variable in (("soulx_runtime_pythonpath", "PYTHONPATH"), ("soulx_runtime_ld_library_path", "LD_LIBRARY_PATH")):
            value = str(self.config.get(key) or "").strip()
            if value:
                env[variable] = str(_path(value, DEFAULT_SOULX_ROOT).resolve()) if variable == "PYTHONPATH" else value
        return env

    def _preflight(self, deadline: float) -> None:
        if not bool(self.config.get("preflight_enabled", True)):
            return
        root = self._runtime_path("soulx_root", DEFAULT_SOULX_ROOT)
        adapter = self._runtime_path("soulx_adapter", DEFAULT_SOULX_ADAPTER)
        python = self._runtime_path("adapter_python", root / ".venv/bin/python")
        model = self._runtime_path("soulx_model_file", root / "model/model.pt")
        metadata = self._runtime_path("soulx_prompt_metadata", DEFAULT_PROMPT_METADATA)
        prompt = self._prompt()
        if not root.is_dir() or not adapter.is_file() or not python.is_file() or not model.is_file() or not metadata.is_file():
            raise SoulXSingingError("soulx_preflight_paths_missing")
        if _git(root, "rev-parse", "HEAD") != SOULX_COMMIT:
            raise SoulXSingingError("soulx_preflight_source_unverified")
        remote = _git(root, "config", "--get", "remote.origin.url").rstrip("/").removesuffix(".git").lower()
        if remote != SOULX_REPOSITORY.removesuffix(".git").lower():
            raise SoulXSingingError("soulx_preflight_source_unverified")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SoulXSingingError("soulx_preflight_deadline_exceeded")
        probe = "from cli.inference import build_model, process; from preprocess.tools.g2p import g2p_transform; from soulxsinger.utils.data_processor import DataProcessor; assert callable(build_model) and callable(process) and callable(g2p_transform) and callable(DataProcessor)"
        try:
            subprocess.run([str(python), "-c", probe], cwd=str(root), env=self._runtime_env(), capture_output=True, text=True, check=True, timeout=min(float(self.config.get("preflight_timeout_seconds", 90)), remaining))
            value = json.loads(subprocess.check_output([str(python), str(adapter), "--verify", "--repo", str(root)], env=self._runtime_env(), text=True, timeout=8))
        except Exception as exc:
            raise SoulXSingingError("soulx_preflight_failed") from exc
        if value.get("adapter_id") != "qqa.soulx-singer-api-adapter" or value.get("adapter_version") != 1 or not value.get("valid"):
            raise SoulXSingingError("soulx_preflight_adapter_unverified")
        _ = prompt

    def _service_name(self, key: str, fallback: str) -> str:
        value = str(self.config.get(key) or fallback).strip()
        if not SERVICE_NAME_PATTERN.fullmatch(value):
            raise SoulXSingingError(f"soulx_systemd_name_invalid:{key}")
        return value

    def _systemctl(self, action: str, service: str, check: bool = True, deadline: float | None = None) -> subprocess.CompletedProcess[str]:
        try:
            timeout = float(self.config.get("systemctl_timeout_seconds", 120))
            if deadline is not None:
                timeout = min(timeout, max(0.01, deadline - time.monotonic()))
            return subprocess.run(["systemctl", "--user", action, service], capture_output=True, text=True, check=check, timeout=timeout)
        except Exception as exc:
            raise SoulXSingingError(f"soulx_systemctl_{action}_failed:{exc.__class__.__name__}") from exc

    def _active(self, service: str, deadline: float) -> bool:
        return self._systemctl("is-active", service, check=False, deadline=deadline).returncode == 0

    def _ready(self, key: str, fallback: str, error: str, deadline: float) -> None:
        url = str(self.config.get(key) or fallback)
        while True:
            if deadline <= time.monotonic():
                raise SoulXSingingError(error)
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(urllib.request.Request(url), timeout=min(3.0, deadline - time.monotonic())):
                    return
            except Exception:
                time.sleep(min(float(self.config.get("runtime_probe_interval_seconds", 2)), max(0.1, deadline - time.monotonic())))

    def _restore(self, cosy: bool, comfy: bool, deadline: float) -> None:
        errors = []
        for active, service_key, ready_key, fallback, error in ((cosy, "cosyvoice_systemd_service", "cosyvoice_ready_url", "http://127.0.0.1:50000/openapi.json", "cosyvoice_runtime_restore_timeout"), (comfy, "comfyui_systemd_service", "comfyui_ready_url", "http://127.0.0.1:8188/system_stats", "comfyui_runtime_restore_timeout")):
            if not active:
                continue
            try:
                self._systemctl("start", self._service_name(service_key, service_key.replace("_", "-") + ".service"), deadline=deadline)
                self._ready(ready_key, fallback, error, deadline)
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise errors[0]

    def _prepare_gpu(self, deadline: float, restoration_deadline: float | None = None) -> tuple[bool, bool, bool]:
        restoration_deadline = restoration_deadline or deadline
        if not bool(self.config.get("manage_gpu_services", True)):
            return False, False, False
        own = self._service_name("soulx_systemd_service", "qqagent-soulx-singer.service")
        cosy = self._service_name("cosyvoice_systemd_service", "qqagent-cosyvoice.service")
        comfy = self._service_name("comfyui_systemd_service", "qqagent-comfyui.service")
        own_active, cosy_active, comfy_active = self._active(own, deadline), self._active(cosy, deadline), self._active(comfy, deadline)
        if own_active and (cosy_active or comfy_active):
            raise SoulXSingingError("soulx_gpu_runtime_conflict")
        if own_active:
            return False, False, False
        try:
            if cosy_active:
                self._systemctl("stop", cosy, deadline=deadline)
            if comfy_active:
                self._systemctl("stop", comfy, deadline=deadline)
            self._systemctl("start", own, deadline=deadline)
            self._ready("service_ready_url", "http://127.0.0.1:8015/health", "soulx_runtime_startup_timeout", deadline)
            return True, cosy_active, comfy_active
        except Exception:
            try:
                self._systemctl("stop", own, check=False, deadline=restoration_deadline)
            finally:
                self._restore(cosy_active, comfy_active, restoration_deadline)
            raise

    def generate(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise SoulXSingingError("soulx_request_must_be_object")
        allowed = {"contract", "singing_prompt", "lyrics", "score", "output_dir", "filename_prefix"}
        unknown = sorted(set(request) - allowed)
        if unknown:
            raise SoulXSingingError(f"soulx_request_field_unsupported:{unknown[0]}")
        if str(request.get("contract") or "").strip() != "qqma_alyx_singing":
            raise SoulXSingingError("soulx_request_contract_unsupported")
        prompt, lyrics = str(request.get("singing_prompt") or "").strip(), str(request.get("lyrics") or "").strip()
        if not prompt:
            raise SoulXSingingError("soulx_singing_prompt_required")
        if not lyrics:
            raise SoulXSingingError("soulx_lyrics_required")
        score, _ = validate_score(request.get("score"), lyrics)
        output_dir = self._allowed_output(request.get("output_dir"))
        prefix = str(request.get("filename_prefix") or "qqa_qqma_alyx_singing").strip()
        if not prefix or any(c in prefix for c in "/\\"):
            raise SoulXSingingError("soulx_filename_prefix_invalid")
        deadline = time.monotonic() + float(self.config.get("generation_timeout_seconds", 210))
        if not self._generation_lock.acquire(timeout=min(float(self.config.get("queue_timeout_seconds", 10)), max(0.01, deadline - time.monotonic()))):
            raise SoulXSingingError("soulx_generation_busy")
        started = restore_cosy = restore_comfy = False
        try:
            stage_deadline = deadline - float(self.config.get("restore_budget_seconds", 30))
            self._preflight(stage_deadline)
            started, restore_cosy, restore_comfy = self._prepare_gpu(stage_deadline, deadline)
            body = {"contract": "qqma_alyx_singing", "singing_prompt": prompt, "lyrics": lyrics, "score": score, "output_dir": str(output_dir), "filename_prefix": prefix}
            result = self._json("/generate", body, max(1.0, stage_deadline - time.monotonic()))
            audio = Path(str(result.get("audio_path") or "")).resolve()
            if audio.parent != output_dir or not audio.is_file() or audio.stat().st_size <= 44:
                raise SoulXSingingError("soulx_output_invalid")
            return {"ok": True, "contract": "qqma_alyx_singing", "audio_path": str(audio), "mime_type": "audio/wav", "source_melody_preserved": True, "lyrics_preserved": True, "lyric_alignment_verified": True}
        finally:
            if started:
                try:
                    self._systemctl("stop", self._service_name("soulx_systemd_service", "qqagent-soulx-singer.service"), check=False, deadline=deadline)
                finally:
                    self._restore(restore_cosy, restore_comfy, deadline)
            self._generation_lock.release()

    def probe(self) -> dict[str, Any]:
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(urllib.request.Request(self._url("/health")), timeout=float(self.config.get("probe_timeout_seconds", 3))) as response:
                value = json.loads(response.read().decode())
            return value if isinstance(value, dict) else {"provider": "soulx_singing", "ready": False, "error": "soulx_service_invalid_response"}
        except Exception as exc:
            return {"provider": "soulx_singing", "ready": False, "error": f"soulx_service_unavailable:{exc.__class__.__name__}"}


class SoulXSingingPlugin:
    name = "soulx_singing"
    priority = 45

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.services = services or PluginServices()
        self.service = SoulXSingingService(config, self.services)

    def setup(self, services: PluginServices) -> None:
        self.services = services
        self.service.services = services

    def _decision(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            generated = self.service.generate(payload.get("request") or {})
            if not isinstance(generated, dict):
                try:
                    self.services.audit("soulx_singing_generation_failed", error_type="invalid_result_type")
                except Exception:
                    pass
                return {"outcome": "failed"}
            return {"outcome": "success", "result": generated}
        except (ValueError, SoulXSingingError) as exc:
            return {"outcome": "rejected", "detail": str(exc)[:200]}
        except Exception as exc:
            self.services.audit("soulx_singing_generation_failed", error_type=exc.__class__.__name__)
            return {"outcome": "failed"}

    def on_message(self, context: PluginContext) -> PluginResult:
        operation = str(context.extras.get("_qqa_internal_operation") or "")
        if operation not in {"soulx_singing.generate.v1", "soulx_singing.http_generate.v1"}:
            return PluginResult.pass_(plugin=self.name, reason="service_only")
        payload = context.extras.get("_qqa_internal_payload")
        decision = self._decision(payload if isinstance(payload, dict) else {})
        if operation.endswith("http_generate.v1"):
            if decision["outcome"] == "success":
                return PluginResult.reply_("", plugin=self.name, payload={"decision": {"outcome": "http_success", "status": 200, "body": decision["result"]}})
            status = 400 if decision["outcome"] == "rejected" else 502
            return PluginResult.reply_("", plugin=self.name, payload={"decision": {"outcome": "http_rejected" if status == 400 else "http_failed", "status": status, "detail": decision.get("detail", "soulx_singing_generation_failed")}})
        return PluginResult.reply_("", plugin=self.name, payload={"decision": decision})

    def on_command(self, context: PluginContext) -> PluginResult:
        return self.on_message(context)

    def on_event(self, event: dict[str, Any]) -> PluginResult:
        return PluginResult.pass_(plugin=self.name)

    def on_tick(self) -> None:
        return None

    def admin_action(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if action != "probe":
            raise ValueError("unknown_action")
        return self.service.probe()

    def admin_schema(self) -> dict[str, Any]:
        return {"name": self.name, "title": "SoulX-Singer Direct Singing", "description": "Direct SoulX-Singer output with explicit lyrics and lyric-aligned melody.", "settings": [], "actions": [{"key": "probe", "label": "Probe SoulX-Singer", "danger": False}], "status": self.service.probe()}


def create_plugin(config: dict[str, Any] | None = None, services: PluginServices | None = None) -> SoulXSingingPlugin:
    return SoulXSingingPlugin(config=config, services=services)
