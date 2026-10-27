#!/usr/bin/env python3
"""Fail-closed local SoulX-Singer direct singing service."""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import threading
import time
import unicodedata
import uuid
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MAX_BODY = 2 * 1024 * 1024
SOULX_COMMIT = "81aeb3ae772c70093c3de74dc23c92d983801ae4"
SOULX_REPOSITORY = "https://github.com/Soul-AILab/SoulX-Singer.git"
SOULX_ADAPTER_ID = "qqa.soulx-singer-api-adapter"
SOULX_IMPORT_PROBE_TIMEOUT_SECONDS = 90.0


def normalize_lyrics(value: str) -> str:
    return "".join(c for c in str(value) if not c.isspace() and not unicodedata.category(c).startswith(("P", "S")))


def validate_score(value: Any, lyrics: str) -> tuple[list[dict[str, Any]], bool]:
    notes = value.get("notes") if isinstance(value, dict) else value
    if not isinstance(notes, list) or not notes or len(notes) > 512:
        raise ValueError("soulx_score_required")
    result, tokens, total = [], [], 0.0
    for index, note in enumerate(notes):
        if not isinstance(note, dict):
            raise ValueError(f"soulx_score_note_invalid:{index}")
        try:
            duration = float(note.get("duration_seconds", note.get("duration")))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"soulx_score_duration_invalid:{index}") from exc
        if not 0.05 <= duration <= 30.0:
            raise ValueError(f"soulx_score_duration_invalid:{index}")
        total += duration
        if bool(note.get("rest", False)):
            if note.get("pitch") is not None or str(note.get("lyric") or "").strip():
                raise ValueError(f"soulx_rest_must_not_have_pitch_or_lyric:{index}")
            result.append({"rest": True, "duration_seconds": round(duration, 6)})
            continue
        pitch, lyric = note.get("pitch"), str(note.get("lyric") or "").strip()
        if isinstance(pitch, bool) or not isinstance(pitch, int) or not 0 <= pitch <= 127:
            raise ValueError(f"soulx_score_pitch_invalid:{index}")
        if not lyric or len(lyric) > 32:
            raise ValueError(f"soulx_score_lyric_required:{index}")
        tokens.append(lyric)
        result.append({"pitch": pitch, "duration_seconds": round(duration, 6), "lyric": lyric})
    if total > 180.0:
        raise ValueError("soulx_score_too_long")
    if normalize_lyrics("".join(tokens)) != normalize_lyrics(lyrics):
        raise ValueError("soulx_score_lyrics_mismatch")
    return result, True


def _git(root: Path, *args: str) -> str | None:
    try:
        return subprocess.check_output(["git", "-C", str(root), *args], text=True, stderr=subprocess.DEVNULL, timeout=8).strip()
    except Exception:
        return None


def _wav(path: Path) -> bool:
    try:
        with wave.open(str(path), "rb") as stream:
            return stream.getnchannels() > 0 and stream.getframerate() > 0 and stream.getnframes() > 0
    except (OSError, EOFError, wave.Error):
        return False


def _prompt_bundle(prompt: Path, metadata: Path) -> bool:
    if not _wav(prompt) or not metadata.is_file():
        return False
    try:
        with wave.open(str(prompt), "rb") as stream:
            duration_ms = stream.getnframes() * 1000 / stream.getframerate()
        value = json.loads(metadata.read_text(encoding="utf-8"))
        if not isinstance(value, list) or not value:
            return False
        for segment in value:
            start, end = segment.get("time", [None, None])
            if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or start < 0 or end <= start or end > duration_ms + 750:
                return False
        return True
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False


def _verify_adapter(python: Path, adapter: Path, repo: Path) -> bool:
    try:
        value = json.loads(subprocess.check_output([str(python), str(adapter), "--verify", "--repo", str(repo)], text=True, timeout=8))
        return value.get("adapter_id") == SOULX_ADAPTER_ID and value.get("adapter_version") == 1 and bool(value.get("valid"))
    except Exception:
        return False


class Pipeline:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.lock = threading.Lock()

    def readiness(self) -> dict[str, Any]:
        a = self.args
        reasons: list[str] = []
        remote = (_git(a.soulx_root, "config", "--get", "remote.origin.url") or "").rstrip("/").removesuffix(".git").lower()
        wanted = SOULX_REPOSITORY.removesuffix(".git").lower()
        checks = (
            ("soulx_root_missing", a.soulx_root.is_dir()),
            ("soulx_repository_unverified", remote == wanted),
            ("soulx_commit_unpinned", _git(a.soulx_root, "rev-parse", "HEAD") == SOULX_COMMIT),
            ("soulx_model_missing", a.soulx_model_file.is_file()),
            ("soulx_prompt_bundle_invalid", _prompt_bundle(a.soulx_prompt_wav, a.soulx_prompt_metadata)),
            ("soulx_adapter_missing", a.soulx_adapter.is_file()),
            ("soulx_python_missing", a.adapter_python.is_file()),
            ("soulx_adapter_unverified", _verify_adapter(a.adapter_python, a.soulx_adapter, a.soulx_root)),
        )
        reasons.extend(name for name, ok in checks if not ok)
        if not reasons:
            probe = "from cli.inference import build_model, process; from preprocess.tools.g2p import g2p_transform; from soulxsinger.utils.data_processor import DataProcessor; assert callable(build_model) and callable(process) and callable(g2p_transform) and callable(DataProcessor)"
            try:
                subprocess.run([str(a.adapter_python), "-c", probe], cwd=str(a.soulx_root), capture_output=True, text=True, check=True, timeout=a.soulx_import_probe_timeout_seconds)
            except Exception:
                reasons.append("soulx_runtime_import_probe_failed")
        return {"ok": not reasons, "ready": not reasons, "provider": "soulx_singer", "soulx_repository": SOULX_REPOSITORY, "soulx_commit": SOULX_COMMIT, "adapter_id": SOULX_ADAPTER_ID, "adapter_version": 1, "fallback": False, "direct_output": True, "reasons": reasons}

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("soulx_end_to_end_deadline_exceeded")
        return remaining

    def _run(self, command: list[str], cwd: Path, deadline: float) -> None:
        process = subprocess.Popen(command, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            _, stderr = process.communicate(timeout=self._remaining(deadline))
        except subprocess.TimeoutExpired as exc:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
            raise TimeoutError("soulx_generation_deadline_exceeded") from exc
        if process.returncode:
            raise RuntimeError(f"soulx_generation_failed:{process.returncode}:{stderr[-240:]}")

    def generate(self, body: dict[str, Any]) -> dict[str, Any]:
        if body.get("contract") != "qqma_alyx_singing":
            raise ValueError("soulx_request_contract_unsupported")
        prompt, lyrics = str(body.get("singing_prompt") or "").strip(), str(body.get("lyrics") or "").strip()
        if not prompt or not lyrics:
            raise ValueError("soulx_prompt_and_lyrics_required")
        score, aligned = validate_score(body.get("score"), lyrics)
        if not self.readiness()["ready"]:
            raise RuntimeError("soulx_runtime_not_ready")
        output = Path(str(body.get("output_dir") or self.args.output_root)).resolve()
        root = self.args.output_root.resolve()
        if output != root and root not in output.parents:
            raise ValueError("soulx_output_directory_not_allowed")
        output.mkdir(parents=True, exist_ok=True)
        prefix = str(body.get("filename_prefix") or "qqa_qqma_alyx_singing").strip()
        if not prefix or any(c in prefix for c in "/\\"):
            raise ValueError("soulx_filename_prefix_invalid")
        deadline = time.monotonic() + self.args.deadline_seconds
        if not self.lock.acquire(timeout=min(10.0, self._remaining(deadline))):
            raise TimeoutError("soulx_generation_busy")
        job = output / f".soulx-job-{uuid.uuid4().hex}"
        final = output / f"{prefix}-{uuid.uuid4().hex}.wav"
        try:
            job.mkdir()
            request = job / "request.json"
            request.write_text(json.dumps({"score": score}, ensure_ascii=False), encoding="utf-8")
            self._run([str(self.args.adapter_python), str(self.args.soulx_adapter), "--repo", str(self.args.soulx_root), "--model-path", str(self.args.soulx_model_file), "--request", str(request), "--output", str(final), "--prompt-wav", str(self.args.soulx_prompt_wav), "--prompt-metadata", str(self.args.soulx_prompt_metadata)], self.args.soulx_root, deadline)
            if not _wav(final):
                raise RuntimeError("soulx_output_missing_or_undecodable")
            return {"ok": True, "contract": "qqma_alyx_singing", "audio_path": str(final), "mime_type": "audio/wav", "direct_output": True, "source_melody_preserved": True, "lyrics_preserved": True, "lyric_alignment_verified": aligned}
        except Exception:
            final.unlink(missing_ok=True)
            raise
        finally:
            for child in job.iterdir() if job.is_dir() else ():
                child.unlink(missing_ok=True)
            job.rmdir() if job.is_dir() else None
            self.lock.release()


class Handler(BaseHTTPRequestHandler):
    pipeline: Pipeline

    def reply(self, status: int, value: dict[str, Any]) -> None:
        data = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path != "/health":
            self.reply(404, {"ok": False, "error": "not_found"})
            return
        value = self.pipeline.readiness()
        self.reply(200 if value["ready"] else 503, value)

    def do_POST(self) -> None:
        try:
            if self.path != "/generate":
                raise ValueError("not_found")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError("request_body_invalid")
            self.reply(200, self.pipeline.generate(json.loads(self.rfile.read(length))))
        except (ValueError, json.JSONDecodeError) as exc:
            self.reply(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self.reply(502, {"ok": False, "error": str(exc)[:240]})

    def log_message(self, *_: Any) -> None:
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8015)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--soulx-root", type=Path, required=True)
    parser.add_argument("--soulx-model-file", type=Path, required=True)
    parser.add_argument("--soulx-prompt-wav", type=Path, required=True)
    parser.add_argument("--soulx-prompt-metadata", type=Path, required=True)
    parser.add_argument("--soulx-adapter", type=Path, required=True)
    parser.add_argument("--adapter-python", type=Path, required=True)
    parser.add_argument("--deadline-seconds", type=float, default=180)
    parser.add_argument("--soulx-import-probe-timeout-seconds", type=float, default=SOULX_IMPORT_PROBE_TIMEOUT_SECONDS)
    args = parser.parse_args()
    for key, value in vars(args).items():
        if isinstance(value, Path):
            # Resolving the venv interpreter follows its symlink to the base
            # Python and drops the venv site-packages. Keep that executable
            # path lexical; resolve the data paths used for containment checks.
            normalized = value.expanduser().absolute() if key == "adapter_python" else value.expanduser().resolve()
            setattr(args, key, normalized)
    if not 0 < args.deadline_seconds <= 900:
        parser.error("deadline-seconds out of range")
    if not 1 <= args.soulx_import_probe_timeout_seconds <= 180:
        parser.error("soulx-import-probe-timeout-seconds out of range")
    Handler.pipeline = Pipeline(args)
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
