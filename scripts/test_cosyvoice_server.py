from __future__ import annotations

import asyncio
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
    def inference_zero_shot(self, text: str, prompt_text: str, prompt_path: str):
        raise AssertionError('route construction must not invoke inference')

    def inference_cross_lingual(self, text: str, prompt_path: str):
        raise AssertionError('route construction must not invoke inference')

    def inference_instruct2(self, text: str, instruction: str, prompt_path: str):
        raise AssertionError('route construction must not invoke inference')


def main() -> int:
    upload = UploadFile(filename='reference.wav', file=BytesIO(b'RIFF-test'))
    prompt_path = asyncio.run(_stage_prompt(upload))
    assert prompt_path.is_file()
    assert prompt_path.read_bytes() == b'RIFF-test'

    output = iter([{'tts_speech': _Speech()}])
    pcm = b''.join(_pcm_chunks(output, prompt_path))
    assert pcm == np.array([0, 16384, -16384], dtype=np.int16).tobytes()
    assert not prompt_path.exists()

    app = create_app(_Model())
    routes = sorted(route.path for route in app.routes if route.path.startswith('/inference_'))
    assert routes == ['/inference_cross_lingual', '/inference_instruct2', '/inference_zero_shot']

    print('PASS: CosyVoice server stages file-backed prompts and removes them after streaming')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
