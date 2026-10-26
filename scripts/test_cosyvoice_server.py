from __future__ import annotations

import asyncio
import inspect
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from fastapi import UploadFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.cosyvoice_server import (
    _pcm_chunks,
    _gpu_precondition_exit_code,
    _require_gpu_audio_runtime,
    _require_cuda,
    _stage_prompt,
    create_app,
    main as server_main,
)


class _Speech:
    def detach(self) -> '_Speech':
        return self

    def cpu(self) -> '_Speech':
        return self

    def numpy(self) -> np.ndarray:
        return np.array([[0.0, 0.5, -0.5]], dtype=np.float32)


class _Model:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def inference_zero_shot(
        self, text: str, prompt_text: str, prompt_path: str, *, speed: float
    ):
        self.calls.append(('zero_shot', text, prompt_text, speed, Path(prompt_path).read_bytes()))
        return iter([{'tts_speech': _Speech()}])

    def inference_cross_lingual(self, text: str, prompt_path: str, *, speed: float):
        self.calls.append(('cross_lingual', text, speed, Path(prompt_path).read_bytes()))
        return iter([{'tts_speech': _Speech()}])

    def inference_instruct2(
        self, text: str, instruction: str, prompt_path: str, *, speed: float
    ):
        self.calls.append(('instruct2', text, instruction, speed, Path(prompt_path).read_bytes()))
        return iter([{'tts_speech': _Speech()}])


async def _consume(response: object) -> bytes:
    chunks = [chunk async for chunk in response.body_iterator]
    return b''.join(chunks)


def main() -> int:
    unavailable = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    try:
        _require_cuda(unavailable)
    except RuntimeError as exc:
        assert str(exc) == 'cosyvoice_cuda_required'
    else:
        raise AssertionError('CPU-only startup must fail closed')

    selected_devices: list[int] = []
    available = SimpleNamespace(cuda=SimpleNamespace(
        is_available=lambda: True,
        set_device=selected_devices.append,
    ))
    _require_cuda(available)
    assert selected_devices == [0]
    _require_cuda(
        available,
        SimpleNamespace(model=SimpleNamespace(device=SimpleNamespace(type='cuda'))),
    )
    try:
        _require_cuda(
            available,
            SimpleNamespace(model=SimpleNamespace(device=SimpleNamespace(type='cpu'))),
        )
    except RuntimeError as exc:
        assert str(exc).startswith('cosyvoice_cuda_model_required:')
    else:
        raise AssertionError('a CPU-loaded model must fail closed')

    unavailable_ort = SimpleNamespace(get_available_providers=lambda: ['CPUExecutionProvider'])
    try:
        _require_cuda(available, onnxruntime_module=unavailable_ort)
    except RuntimeError as exc:
        assert str(exc) == 'cosyvoice_cuda_onnxruntime_provider_required'
        assert _gpu_precondition_exit_code(exc) == 78
    else:
        raise AssertionError('an ONNX Runtime without CUDA must fail closed')
    available_ort = SimpleNamespace(get_available_providers=lambda: ['CUDAExecutionProvider', 'CPUExecutionProvider'])
    _require_cuda(available, onnxruntime_module=available_ort)
    assert _gpu_precondition_exit_code(RuntimeError('ordinary_model_error')) is None

    imported_modules: list[str] = []
    _require_gpu_audio_runtime(imported_modules.append)
    assert imported_modules == ['torchcodec']
    try:
        _require_gpu_audio_runtime(lambda _name: (_ for _ in ()).throw(OSError('libnvrtc.so.13 missing')))
    except RuntimeError as exc:
        assert str(exc) == 'cosyvoice_cuda_audio_runtime_required'
        assert _gpu_precondition_exit_code(exc) == 78
    else:
        raise AssertionError('a missing GPU audio runtime must fail closed')

    original_argv = sys.argv
    original_torch = sys.modules.get('torch')
    original_ort = sys.modules.get('onnxruntime')
    try:
        sys.argv = ['cosyvoice_server.py', '--model-dir', '/not-reached-without-gpu-onnx']
        sys.modules['torch'] = available
        sys.modules['onnxruntime'] = unavailable_ort
        assert server_main() == 78
    finally:
        sys.argv = original_argv
        if original_torch is None:
            sys.modules.pop('torch', None)
        else:
            sys.modules['torch'] = original_torch
        if original_ort is None:
            sys.modules.pop('onnxruntime', None)
        else:
            sys.modules['onnxruntime'] = original_ort

    startup_source = inspect.getsource(server_main)
    assert startup_source.count('_require_cuda(') == 2
    assert startup_source.index('_require_cuda(torch, onnxruntime_module=onnxruntime)') < startup_source.index('AutoModel')
    assert startup_source.index('_require_gpu_audio_runtime(importlib.import_module)') < startup_source.index('AutoModel')
    assert "onnxruntime.preload_dlls()" in startup_source
    assert startup_source.index('_require_cuda(torch, model, onnxruntime_module=onnxruntime)') > startup_source.index('AutoModel')
    assert startup_source.index('return exit_code') < startup_source.index('AutoModel')

    frontend_source = (ROOT / 'qq_agent_service/state/models/cosyvoice/repo/cosyvoice/cli/frontend.py').read_text(encoding='utf-8')
    onnx_helper_source = (ROOT / 'qq_agent_service/state/models/cosyvoice/repo/cosyvoice/utils/onnx.py').read_text(encoding='utf-8')
    unit_source = (ROOT / 'deploy/systemd/qqagent-cosyvoice.service').read_text(encoding='utf-8')
    assert 'CPUExecutionProvider' not in frontend_source
    assert frontend_source.count('cuda_inference_session(') == 2
    assert onnx_helper_source.count('cuda_inference_session(') == 3
    assert "CPU_FALLBACK_PROVIDER = 'CPUExecutionProvider'" in onnx_helper_source
    assert "providers=[(CUDA_PROVIDER, {'device_id': int(device_id)}), CPU_FALLBACK_PROVIDER]" in onnx_helper_source
    assert 'session.disable_cpu_ep_fallback' not in onnx_helper_source
    assert 'selected[0] != CUDA_PROVIDER' not in onnx_helper_source
    assert 'Restart=on-failure' in unit_source
    assert 'RestartPreventExitStatus=78' in unit_source
    assert 'Environment=LD_LIBRARY_PATH=%h/.local/share/qqagent/cosyvoice/venv/lib/python3.10/site-packages/nvidia/cu13/lib' in unit_source

    upload = UploadFile(filename='reference.wav', file=BytesIO(b'RIFF-test'))
    prompt_path = asyncio.run(_stage_prompt(upload))
    assert prompt_path.is_file()
    assert prompt_path.read_bytes() == b'RIFF-test'

    output = iter([{'tts_speech': _Speech()}])
    pcm = b''.join(_pcm_chunks(output, prompt_path))
    assert pcm == np.array([0, 16384, -16384], dtype=np.int16).tobytes()
    assert not prompt_path.exists()

    model = _Model()
    app = create_app(model)
    inference_routes = [route for route in app.routes if route.path.startswith('/inference_')]
    routes = {route.path: route for route in inference_routes}
    assert sorted(routes) == ['/inference_cross_lingual', '/inference_instruct2', '/inference_zero_shot']
    assert all('speed' in inspect.signature(route.endpoint).parameters for route in inference_routes)

    expected_pcm = np.array([0, 16384, -16384], dtype=np.int16).tobytes()
    response = asyncio.run(
        routes['/inference_zero_shot'].endpoint(
            tts_text='零样本', prompt_text='参考', speed=0.91,
            prompt_wav=UploadFile(filename='reference.wav', file=BytesIO(b'zero')),
        )
    )
    assert asyncio.run(_consume(response)) == expected_pcm
    response = asyncio.run(
        routes['/inference_cross_lingual'].endpoint(
            tts_text='跨语种', speed=1.07,
            prompt_wav=UploadFile(filename='reference.wav', file=BytesIO(b'cross')),
        )
    )
    assert asyncio.run(_consume(response)) == expected_pcm
    response = asyncio.run(
        routes['/inference_instruct2'].endpoint(
            tts_text='指令', instruct_text='轻柔', speed=1.0,
            prompt_wav=UploadFile(filename='reference.wav', file=BytesIO(b'instruct')),
        )
    )
    assert asyncio.run(_consume(response)) == expected_pcm
    assert model.calls == [
        ('zero_shot', '零样本', '参考', 0.91, b'zero'),
        ('cross_lingual', '跨语种', 1.07, b'cross'),
        ('instruct2', '指令', '轻柔', 1.0, b'instruct'),
    ]

    print('PASS: CosyVoice requires a CUDA-resident main model, prefers CUDA ONNX with bounded CPU fallback, stages prompts, forwards speed, and removes staged files')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
