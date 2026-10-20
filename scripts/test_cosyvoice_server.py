from __future__ import annotations

import asyncio
import inspect
import sys
from io import BytesIO
from pathlib import Path

import numpy as np
from fastapi import UploadFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.cosyvoice_server import _pcm_chunks, _stage_prompt, create_app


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

    print('PASS: CosyVoice server stages prompts, forwards speed, and removes staged files')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
