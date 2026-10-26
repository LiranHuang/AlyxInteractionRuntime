from __future__ import annotations

import argparse
import importlib
import os
import tempfile
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse

MAX_PROMPT_BYTES = 32 * 1024 * 1024
CUDA_DEVICE_INDEX = 0
GPU_PRECONDITION_EXIT_STATUS = 78


def _require_cuda(
    torch_module: Any,
    model: Any | None = None,
    onnxruntime_module: Any | None = None,
) -> None:
    if not bool(torch_module.cuda.is_available()):
        raise RuntimeError('cosyvoice_cuda_required')
    if onnxruntime_module is not None:
        available_providers = list(onnxruntime_module.get_available_providers() or [])
        if 'CUDAExecutionProvider' not in available_providers:
            raise RuntimeError('cosyvoice_cuda_onnxruntime_provider_required')
    if model is None:
        torch_module.cuda.set_device(CUDA_DEVICE_INDEX)
        return
    device = getattr(getattr(model, 'model', None), 'device', None)
    device_type = getattr(device, 'type', str(device).split(':', 1)[0])
    if device_type != 'cuda':
        raise RuntimeError(f'cosyvoice_cuda_model_required:{device}')


def _gpu_precondition_exit_code(error: BaseException) -> int | None:
    if str(error).startswith('cosyvoice_cuda_'):
        return GPU_PRECONDITION_EXIT_STATUS
    return None


def _require_gpu_audio_runtime(import_module: Callable[[str], Any]) -> None:
    try:
        import_module('torchcodec')
    except (ImportError, OSError) as exc:
        raise RuntimeError('cosyvoice_cuda_audio_runtime_required') from exc


def _pcm_chunks(model_output: Iterable[dict[str, Any]], prompt_path: Path) -> Iterator[bytes]:
    try:
        for item in model_output:
            speech = item['tts_speech'].detach().cpu().numpy()
            yield (speech * (2**15)).clip(-32768, 32767).astype(np.int16).tobytes()
    finally:
        prompt_path.unlink(missing_ok=True)


async def _stage_prompt(upload: UploadFile) -> Path:
    descriptor, raw_path = tempfile.mkstemp(prefix='qqagent-cosyvoice-', suffix='.wav')
    path = Path(raw_path)
    size = 0
    try:
        with os.fdopen(descriptor, 'wb') as output:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_PROMPT_BYTES:
                    raise HTTPException(status_code=413, detail='prompt_audio_too_large')
                output.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail='prompt_audio_empty')
        return path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def create_app(model: Any) -> FastAPI:
    app = FastAPI(title='QQAgent CosyVoice', version='1.0.0')

    @app.post('/inference_zero_shot')
    async def inference_zero_shot(
        tts_text: str = Form(),
        prompt_text: str = Form(),
        speed: float = Form(1.0),
        prompt_wav: UploadFile = File(),
    ) -> StreamingResponse:
        prompt_path = await _stage_prompt(prompt_wav)
        output = model.inference_zero_shot(tts_text, prompt_text, str(prompt_path), speed=speed)
        return StreamingResponse(_pcm_chunks(output, prompt_path), media_type='application/octet-stream')

    @app.post('/inference_cross_lingual')
    async def inference_cross_lingual(
        tts_text: str = Form(),
        speed: float = Form(1.0),
        prompt_wav: UploadFile = File(),
    ) -> StreamingResponse:
        prompt_path = await _stage_prompt(prompt_wav)
        output = model.inference_cross_lingual(tts_text, str(prompt_path), speed=speed)
        return StreamingResponse(_pcm_chunks(output, prompt_path), media_type='application/octet-stream')

    @app.post('/inference_instruct2')
    async def inference_instruct2(
        tts_text: str = Form(),
        instruct_text: str = Form(),
        speed: float = Form(1.0),
        prompt_wav: UploadFile = File(),
    ) -> StreamingResponse:
        prompt_path = await _stage_prompt(prompt_wav)
        output = model.inference_instruct2(tts_text, instruct_text, str(prompt_path), speed=speed)
        return StreamingResponse(_pcm_chunks(output, prompt_path), media_type='application/octet-stream')

    return app


def main() -> int:
    parser = argparse.ArgumentParser(description='QQAgent-owned local CosyVoice model server')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=50000)
    parser.add_argument('--model-dir', required=True)
    args = parser.parse_args()

    import torch
    import onnxruntime

    try:
        _require_cuda(torch, onnxruntime_module=onnxruntime)
        _require_gpu_audio_runtime(importlib.import_module)
        if hasattr(onnxruntime, 'preload_dlls'):
            try:
                onnxruntime.preload_dlls()
            except Exception as exc:
                raise RuntimeError('cosyvoice_cuda_onnxruntime_libraries_required') from exc
    except RuntimeError as exc:
        exit_code = _gpu_precondition_exit_code(exc)
        if exit_code is None:
            raise
        print(f'CosyVoice GPU precondition failed: {exc}', flush=True)
        return exit_code

    from cosyvoice.cli.cosyvoice import AutoModel
    import uvicorn

    try:
        model = AutoModel(model_dir=args.model_dir)
        _require_cuda(torch, model, onnxruntime_module=onnxruntime)
    except RuntimeError as exc:
        exit_code = _gpu_precondition_exit_code(exc)
        if exit_code is None:
            raise
        print(f'CosyVoice GPU precondition failed: {exc}', flush=True)
        return exit_code
    uvicorn.run(create_app(model), host=args.host, port=args.port)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
