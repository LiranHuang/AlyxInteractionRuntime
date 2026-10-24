#!/usr/bin/env python3
from __future__ import annotations

import ast
import json
import subprocess
import sys
import tempfile
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from plugins.cosyvoice_tts.plugin import (
    INSTRUCT_CONTROL_CHOICES,
    INSTRUCT_TEXT_BODY_TERMINATORS,
    INSTRUCT_TEXT_CONTROL_SEPARATORS,
    INSTRUCT_TEXT_END_TOKEN,
    INSTRUCT_TEXT_MAX_CHARS,
    INSTRUCT_TEXT_MAX_CONTROL_SEPARATORS,
    INSTRUCT_TEXT_PREFIX,
    REQUIRED_ALYX_INSTRUCT_PHRASE,
    RETIRED_INSTRUCT_CONTROL_FIELDS,
    TTS_TEXT_FINE_GRAINED_MARKERS,
    CosyVoiceTTSError,
    CosyVoiceTTSService,
)


ROOT = Path(__file__).resolve().parents[1]
PCM_BYTES = (b'\x00\x00\x01\x00\xff\xff\x00\x00') * 2400
DEFAULT_CONTROLS = {
    'emotion': 'neutral',
    'delivery_style': 'alluring_teasing',
    'speaking_rate': 'slow',
    'volume': 'normal',
}
ALLURING_CONTROLS = {
    'emotion': 'happy',
    'delivery_style': 'alluring_teasing',
    'speaking_rate': 'slow',
    'volume': 'soft',
}
DEFAULT_INSTRUCT_TEXT = (
    'You are a helpful assistant. '
    '请以妩媚性感挑逗撩拨娇柔为核心声线风格，稍慢地说这句话。<|endofprompt|>'
)
ALLURING_INSTRUCT_TEXT = (
    'You are a helpful assistant. '
    '请以妩媚性感挑逗撩拨娇柔为核心声线风格，带着依恋和撒娇感，稍慢而轻声地说这句话。<|endofprompt|>'
)
OVERLONG_INTIMATE_INSTRUCT_TEXT = (
    'You are a helpful assistant. '
    '请以妩媚性感挑逗撩拨娇柔为核心声线风格，用贴近耳边般的柔软气声和克制的欲望，缓慢而亲昵地说这句话。<|endofprompt|>'
)
OVERLONG_COLD_INSTRUCT_TEXT = (
    'You are a helpful assistant. '
    '请以妩媚性感挑逗撩拨娇柔为底色，保持高冷克制且略带命令感的语气，缓慢而压低声音说这句话。<|endofprompt|>'
)
RETIRED_CONTROLS = (
    'language', 'dialect', 'emotion_intensity', 'warmth', 'style_intensity',
    'formality', 'confidence', 'pitch', 'pitch_range', 'intonation', 'energy',
    'vocal_texture', 'articulation', 'rhythm', 'pause_style', 'emphasis',
    'scene', 'prosody', 'tone',
)



class CosyHandler(BaseHTTPRequestHandler):
    requests: list[bytes] = []
    request_paths: list[str] = []
    cli_audio: Path | None = None

    def log_message(self, _format, *_args):
        return None

    def _json(self, value):
        payload = json.dumps(value).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == '/openapi.json':
            self._json({'openapi': '3.0.0'})
        else:
            self.send_error(404)

    def do_POST(self):
        size = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(size)
        if self.path in ('/inference_zero_shot', '/inference_instruct2'):
            CosyHandler.requests.append(body)
            CosyHandler.request_paths.append(self.path)
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Length', str(len(PCM_BYTES)))
            self.end_headers()
            self.wfile.write(PCM_BYTES)
            return
        if self.path == '/internal/cosyvoice-tts-generate':
            request = json.loads(body.decode('utf-8'))
            assert request == {
                'contract': 'openclaw_tts',
                'text': 'OpenClaw 原生调用测试',
            }
            self._json({'audio_path': str(CosyHandler.cli_audio)})
            return
        self.send_error(404)


def test_service_wraps_one_model_response_as_wav() -> None:
    server = ThreadingHTTPServer(('127.0.0.1', 0), CosyHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prompt = root / 'prompt.wav'
            with wave.open(str(prompt), 'wb') as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(24000)
                output.writeframes(PCM_BYTES)
            service = CosyVoiceTTSService({
                'base_url': f'http://127.0.0.1:{server.server_port}',
                'default_profile': 'alyx',
                'output_dir': str(root / 'out'),
                'allowed_output_roots': [str(root / 'out')],
                'sample_rate': 24000,
                'profiles': {
                    'alyx': {
                        'prompt_wav': str(prompt),
                        'prompt_text': '正式参考文本',
                        'speed': 1.0,
                    },
                    'alyx_gentle': {
                        'prompt_wav': str(prompt),
                        'prompt_text': '娇柔参考文本',
                        'speed': 1.0,
                    },
                },
            })
            assert service.probe()['ready'] is True
            speech_segments = (
                '主人，测试完成，语音要连贯。',
                'Keep, it smooth.',
                '数字1,000不拆开。',
            )
            spoken_source = f'{speech_segments[0]}\n{speech_segments[1]}\r\n\r\n{speech_segments[2]}'
            request_count = len(CosyHandler.requests)
            result = service.generate({'contract': 'multimodal_companion', 'text': spoken_source})
            target = Path(result['audio_path'])
            assert target.is_file()
            with wave.open(str(target), 'rb') as audio:
                assert audio.getframerate() == 24000
                assert audio.getnchannels() == 1
                assert audio.getsampwidth() == 2
                assert audio.readframes(audio.getnframes()) == PCM_BYTES
            request_bodies = CosyHandler.requests[request_count:]
            assert len(request_bodies) == 1
            assert CosyHandler.request_paths[-1] == '/inference_zero_shot'
            request_body = request_bodies[0]
            assert b'name="tts_text"' in request_body
            assert spoken_source.encode() in request_body
            assert b'name="speed"' in request_body
            assert b'\r\n\r\n1.0\r\n' in request_body
            assert b'name="instruct_text"' not in request_body
            assert b'name="prompt_text"' in request_body
            assert '正式参考文本'.encode() in request_body
            assert '主人 测试完成'.encode() not in request_body
            assert b'Keep it smooth' not in request_body
            assert '数字1000'.encode() not in request_body

            alternate_text = (
                '[breath]主人这次听语音测试。\n'
                '[laughter]音色不自然就<strong>直接告诉我</strong>。'
            )
            alternate_result = service.generate({
                'contract': 'qqma_alyx_voice',
                'temporary_profile': 'alyx_gentle',
                'text': alternate_text,
                'instruct_text': ALLURING_INSTRUCT_TEXT,
                **ALLURING_CONTROLS,
            })
            assert alternate_result['profile'] == 'alyx_gentle'
            alternate_body = CosyHandler.requests[-1]
            assert CosyHandler.request_paths[-1] == '/inference_instruct2'
            assert alternate_text.encode() in alternate_body
            for marker in TTS_TEXT_FINE_GRAINED_MARKERS:
                assert marker.encode() in alternate_body
            assert b'name="instruct_text"' in alternate_body
            assert b'name="prompt_text"' not in alternate_body
            assert '娇柔参考文本'.encode() not in alternate_body
            assert alternate_body.count(ALLURING_INSTRUCT_TEXT.encode()) == 1
            assert alternate_body.count(REQUIRED_ALYX_INSTRUCT_PHRASE.encode()) == 1
            assert '保持开心情绪'.encode() not in alternate_body
            assert '使用稍慢的语速'.encode() not in alternate_body
            assert b'\r\n\r\n1.0\r\n' in alternate_body

            punctuation_rich_texts = (
                '主人，语音测试开始。你听听这次音色和停顿，正常的话就夸我一句，不自然我再调。',
                '我是Alyx，主人的绿瞳银渐层猫娘。连我都认不出来，该罚你多摸一会儿我的头。',
            )
            for punctuation_rich_text in punctuation_rich_texts:
                request_count = len(CosyHandler.requests)
                result = service.generate({
                    'contract': 'qqma_alyx_voice',
                    'text': punctuation_rich_text,
                    'instruct_text': DEFAULT_INSTRUCT_TEXT,
                    **DEFAULT_CONTROLS,
                })
                assert result['profile'] == 'alyx'
                assert len(CosyHandler.requests) == request_count + 1
                assert CosyHandler.request_paths[-1] == '/inference_instruct2'
                assert punctuation_rich_text.encode() in CosyHandler.requests[-1]
                assert CosyHandler.requests[-1].count(DEFAULT_INSTRUCT_TEXT.encode()) == 1
                assert CosyHandler.requests[-1].count(REQUIRED_ALYX_INSTRUCT_PHRASE.encode()) == 1

            requests_before_rejection = len(CosyHandler.requests)
            try:
                service.generate({
                    'contract': 'qqma_alyx_voice',
                    'profile': 'alyx_gentle',
                    'text': '旧调用方不得覆盖全局默认声线。',
                })
                raise AssertionError('legacy profile field must be rejected')
            except CosyVoiceTTSError as exc:
                assert str(exc) == 'cosyvoice_request_profile_unsupported'
            assert len(CosyHandler.requests) == requests_before_rejection

            try:
                service.generate({
                    'contract': 'qqma_alyx_voice',
                    'temporary_profile': 'unknown_voice',
                    'text': '未知临时声线必须被拒绝。',
                })
                raise AssertionError('unknown temporary profile must be rejected')
            except CosyVoiceTTSError as exc:
                assert str(exc) == 'unsupported_cosyvoice_profile:unknown_voice'
            assert len(CosyHandler.requests) == requests_before_rejection

            for missing_field in DEFAULT_CONTROLS:
                missing_control = {
                    'contract': 'qqma_alyx_voice',
                    'text': '主人，慢一点。',
                    'instruct_text': DEFAULT_INSTRUCT_TEXT,
                    **DEFAULT_CONTROLS,
                }
                del missing_control[missing_field]
                try:
                    service.generate(missing_control)
                    raise AssertionError(f'missing {missing_field} must be rejected')
                except CosyVoiceTTSError as exc:
                    assert str(exc) == f'cosyvoice_request_{missing_field}_required'
                assert len(CosyHandler.requests) == requests_before_rejection

            for retired_field in RETIRED_CONTROLS:
                try:
                    service.generate({
                        'contract': 'qqma_alyx_voice',
                        'text': '主人，慢一点。',
                        'instruct_text': DEFAULT_INSTRUCT_TEXT,
                        retired_field: '旧的结构化控制',
                        **DEFAULT_CONTROLS,
                    })
                    raise AssertionError(f'legacy {retired_field} must be rejected')
                except CosyVoiceTTSError as exc:
                    assert str(exc) == f'cosyvoice_request_{retired_field}_unsupported'
                assert len(CosyHandler.requests) == requests_before_rejection

            for field in DEFAULT_CONTROLS:
                invalid = {
                    'contract': 'qqma_alyx_voice',
                    'text': '主人，慢一点。',
                    'instruct_text': DEFAULT_INSTRUCT_TEXT,
                    **DEFAULT_CONTROLS,
                    field: '__invalid__',
                }
                try:
                    service.generate(invalid)
                    raise AssertionError(f'unsupported {field} must be rejected')
                except CosyVoiceTTSError as exc:
                    assert str(exc) == f'cosyvoice_request_{field}_unsupported'
                assert len(CosyHandler.requests) == requests_before_rejection

            try:
                service.generate({
                    'contract': 'openclaw_tts',
                    'text': '只读这一句。',
                    **DEFAULT_CONTROLS,
                })
                raise AssertionError('control fields must stay scoped to Alyx contract')
            except CosyVoiceTTSError as exc:
                assert str(exc) == 'cosyvoice_request_control_unsupported'
            assert len(CosyHandler.requests) == requests_before_rejection

            try:
                service.generate({
                    'contract': 'qqma_alyx_voice',
                    'text': '只读这一句。',
                    **DEFAULT_CONTROLS,
                })
                raise AssertionError('direct instruct_text must be required for Alyx')
            except CosyVoiceTTSError as exc:
                assert str(exc) == 'cosyvoice_request_instruct_text_required'
            assert len(CosyHandler.requests) == requests_before_rejection

            invalid_instructions = (
                ('缺少固定前缀。<|endofprompt|>', 'cosyvoice_request_instruct_text_invalid'),
                (
                    f'{INSTRUCT_TEXT_PREFIX}回应当前消息。平稳，妩媚撩拨，慢速，正常音量。'
                    f'{INSTRUCT_TEXT_END_TOKEN}',
                    'cosyvoice_request_instruct_text_invalid',
                ),
                (
                    f'{INSTRUCT_TEXT_PREFIX}缺少完整句号{INSTRUCT_TEXT_END_TOKEN}',
                    'cosyvoice_request_instruct_text_invalid',
                ),
                (
                    f'{INSTRUCT_TEXT_PREFIX}请用柔和语气说这句话。\n请慢一点。'
                    f'{INSTRUCT_TEXT_END_TOKEN}',
                    'cosyvoice_request_instruct_text_invalid',
                ),
                (
                    f'{INSTRUCT_TEXT_PREFIX}重复。{INSTRUCT_TEXT_END_TOKEN}{INSTRUCT_TEXT_END_TOKEN}',
                    'cosyvoice_request_instruct_text_invalid',
                ),
                (
                    INSTRUCT_TEXT_PREFIX
                    + 'x' * (INSTRUCT_TEXT_MAX_CHARS + 1 - len(INSTRUCT_TEXT_PREFIX) - len(INSTRUCT_TEXT_END_TOKEN))
                    + INSTRUCT_TEXT_END_TOKEN,
                    'cosyvoice_request_instruct_text_too_long',
                ),
                (
                    OVERLONG_INTIMATE_INSTRUCT_TEXT,
                    'cosyvoice_request_instruct_text_too_long',
                ),
                (
                    OVERLONG_COLD_INSTRUCT_TEXT,
                    'cosyvoice_request_instruct_text_too_long',
                ),
                (
                    f'{INSTRUCT_TEXT_PREFIX}请以{REQUIRED_ALYX_INSTRUCT_PHRASE}为核心声线，'
                    f'冷淡，克制，缓慢地说这句话。{INSTRUCT_TEXT_END_TOKEN}',
                    'cosyvoice_request_instruct_text_too_many_controls',
                ),
                (
                    f'{INSTRUCT_TEXT_PREFIX}包含空字节。\x00{INSTRUCT_TEXT_END_TOKEN}',
                    'cosyvoice_request_instruct_text_invalid',
                ),
                (
                    f'{INSTRUCT_TEXT_PREFIX}请用柔和语气，稍慢地说这句话。'
                    f'{INSTRUCT_TEXT_END_TOKEN}',
                    'cosyvoice_request_instruct_text_required_phrase',
                ),
                (
                    f'{INSTRUCT_TEXT_PREFIX}{REQUIRED_ALYX_INSTRUCT_PHRASE}'
                    f'{REQUIRED_ALYX_INSTRUCT_PHRASE}地说这句话。{INSTRUCT_TEXT_END_TOKEN}',
                    'cosyvoice_request_instruct_text_required_phrase',
                ),
            )
            for invalid_instruction, expected_error in invalid_instructions:
                try:
                    service.generate({
                        'contract': 'qqma_alyx_voice',
                        'text': '只读这一句。',
                        'instruct_text': invalid_instruction,
                        **DEFAULT_CONTROLS,
                    })
                    raise AssertionError('invalid direct instruct_text must be rejected')
                except CosyVoiceTTSError as exc:
                    assert str(exc) == expected_error
                assert len(CosyHandler.requests) == requests_before_rejection

            try:
                service.generate({
                    'contract': 'openclaw_tts',
                    'text': '只读这一句。',
                    'instruct_text': DEFAULT_INSTRUCT_TEXT,
                })
                raise AssertionError('direct instruct_text must stay scoped to Alyx')
            except CosyVoiceTTSError as exc:
                assert str(exc) == 'cosyvoice_request_instruct_text_unsupported'
            assert len(CosyHandler.requests) == requests_before_rejection

            for contract in ('qqma_alyx_voice', 'openclaw_tts'):
                contract_controls = DEFAULT_CONTROLS if contract == 'qqma_alyx_voice' else {}
                try:
                    service.generate({
                        'contract': contract,
                        'text': '只读这一句。',
                        'instruction': '旧指令别名。',
                        **contract_controls,
                    })
                    raise AssertionError('instruction alias must be globally rejected')
                except CosyVoiceTTSError as exc:
                    assert str(exc) == 'cosyvoice_request_instruction_unsupported'
                assert len(CosyHandler.requests) == requests_before_rejection

            long_duration_root = root / 'long-duration'
            long_duration_service = CosyVoiceTTSService({
                'base_url': f'http://127.0.0.1:{server.server_port}',
                'default_profile': 'alyx',
                'output_dir': str(long_duration_root),
                'allowed_output_roots': [str(long_duration_root)],
                'sample_rate': 1,
                'profiles': service.config['profiles'],
            })
            long_duration_result = long_duration_service.generate({
                'contract': 'qqma_alyx_voice',
                'text': '短句。',
                'instruct_text': DEFAULT_INSTRUCT_TEXT,
                **DEFAULT_CONTROLS,
            })
            long_duration_target = Path(long_duration_result['audio_path'])
            assert long_duration_target.is_file()
            with wave.open(str(long_duration_target), 'rb') as audio:
                assert audio.getframerate() == 1
                assert audio.getnframes() == len(PCM_BYTES) // 2
    finally:
        server.shutdown()
        server.server_close()


def test_openclaw_cli_uses_internal_plugin_contract() -> None:
    server = ThreadingHTTPServer(('127.0.0.1', 0), CosyHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    server.server_thread = thread
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / 'source.wav'
            source.write_bytes(b'RIFF' + b'\x00' * 80)
            CosyHandler.cli_audio = source
            target = root / 'openclaw.wav'
            completed = subprocess.run([
                sys.executable,
                str(ROOT / 'scripts/openclaw_tts_cli.py'),
                '--url', f'http://127.0.0.1:{server.server_port}/internal/cosyvoice-tts-generate',
                '--output', str(target),
                '--text', 'OpenClaw 原生调用测试',
            ], check=False, capture_output=True, text=True, timeout=10)
            assert completed.returncode == 0, completed.stderr
            assert target.read_bytes() == source.read_bytes()
    finally:
        server.shutdown()
        server.server_close()


def test_all_callers_resolve_the_one_plugin_owner() -> None:
    tree = ast.parse((ROOT / 'app/main.py').read_text(encoding='utf-8'))
    function = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == 'internal_cosyvoice_tts_generate'
    )
    calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
    assert any(
        isinstance(call.func, ast.Name)
        and call.func.id == '_plugin_route_service'
        and call.args
        and isinstance(call.args[0], ast.Constant)
        and call.args[0].value == 'cosyvoice_tts'
        for call in calls
    )
    companion = (ROOT / 'plugins/multimodal_companion/plugin.py').read_text(encoding='utf-8')
    assert "plugin_service('cosyvoice_tts')" in companion
    assert 'synthesize_voice' not in companion
    adapter = (ROOT / 'qq_agent_service/app/multimodal_service_adapter.py').read_text(encoding='utf-8')
    assert 'windows_speech' not in adapter
    assert 'Microsoft Huihui Desktop' not in adapter
    config = yaml.safe_load((ROOT / 'qq_agent_service/config/plugins.yaml').read_text(encoding='utf-8'))
    owners = [item for item in config['plugins'] if item.get('name') == 'cosyvoice_tts']
    assert len(owners) == 1
    voice_config = owners[0]['config']
    assert voice_config['default_profile'] == 'alyx_natural'
    assert voice_config['request_timeout_seconds'] == 180
    assert 'dynamic_instruction' not in voice_config
    allowed_profiles = {
        'alyx_natural', 'alyx_old_natural',
        'alyx_gentle', 'alyx_coquettish', 'alyx_sweet', 'alyx_mature',
    }
    assert set(voice_config['profiles']) == allowed_profiles
    assert 'alyx' not in voice_config['profiles']
    natural = voice_config['profiles']['alyx_natural']
    mature = voice_config['profiles']['alyx_mature']
    selected = voice_config['profiles'][voice_config['default_profile']]
    assert selected == natural
    assert natural['prompt_wav'].endswith(
        '/human_samples/reference_20261021_natural_replacement/alyx-natural-reference.wav'
    )
    assert natural['prompt_text'] == (
        'You are a helpful assistant.<|endofprompt|>'
        '我一想到，一些小男生在屏幕面前，费尽心思想出的黄段子，结果被我轻松化解。'
        '我下播之后，就忍不住，轻哼起来。'
    )
    assert natural['speed'] == 1.0
    assert 'instruction' not in natural
    assert mature['prompt_wav'].endswith(
        '/human_samples/reference_20261021_mature/alyx-mature-reference.wav'
    )
    assert mature['prompt_text'] == (
        'You are a helpful assistant.<|endofprompt|>'
        '先生有什么需要为您服务的吗？先生您应该是第一次来到我们这家店吧？'
        '是从店面上感觉还不错是吗？那么先生我的服务也是一流的。'
        '您可以尝试一下就知道了。'
    )
    assert mature['speed'] == 1.0
    assert 'instruction' not in mature
    assert mature['prompt_wav'] != natural['prompt_wav']
    assert all(
        '/candidates_v4_direct/01-direct-natural.wav' not in profile['prompt_wav']
        and '/candidates_v4_direct/02-direct-natural.wav' not in profile['prompt_wav']
        for profile in voice_config['profiles'].values()
    )
    alternate_sources = {
        'alyx_old_natural': 'candidates_v4_direct/04-retired-original-default.wav',
        'alyx_gentle': 'candidates_v3/01-gentle-realvoice.wav',
        'alyx_coquettish': 'candidates_v3/02-coquettish-realvoice.wav',
        'alyx_sweet': 'candidates_v3/03-sweet-clipped-realvoice.wav',
    }
    for profile_name, source_suffix in alternate_sources.items():
        profile = voice_config['profiles'][profile_name]
        assert profile['prompt_wav'].endswith(source_suffix)
        assert profile['speed'] == 1.0
        assert 'instruction' not in profile
    old_natural = voice_config['profiles']['alyx_old_natural']
    assert old_natural['prompt_text'] == (
        'You are a helpful assistant.<|endofprompt|>'
        '我一想到一些小男生在屏幕面前，费尽心思想出的黄段子，结果被我轻松化解。'
        '我下播之后，就忍不住轻哼起来。'
    )
    assert sum(
        profile['prompt_wav'].endswith('candidates_v4_direct/04-retired-original-default.wav')
        for profile in voice_config['profiles'].values()
    ) == 1
    manifest = yaml.safe_load((ROOT / 'plugins/cosyvoice_tts/plugin.yaml').read_text(encoding='utf-8'))
    assert manifest['config']['request_timeout_seconds'] == voice_config['request_timeout_seconds']
    assert manifest['config']['default_profile'] == voice_config['default_profile'] == 'alyx_natural'
    assert manifest['config']['profiles'] == voice_config['profiles']
    plugin_source = (ROOT / 'plugins/cosyvoice_tts/plugin.py').read_text(encoding='utf-8')
    assert "request_timeout_seconds') or 180" in plugin_source
    assert plugin_source.count('INSTRUCT_CONTROL_CHOICES = {') == 1
    assert tuple(INSTRUCT_CONTROL_CHOICES) == tuple(DEFAULT_CONTROLS)
    assert len(INSTRUCT_CONTROL_CHOICES) == 4
    assert tuple(RETIRED_INSTRUCT_CONTROL_FIELDS) == RETIRED_CONTROLS
    assert INSTRUCT_TEXT_MAX_CHARS == len(ALLURING_INSTRUCT_TEXT) == 84
    assert len(OVERLONG_INTIMATE_INSTRUCT_TEXT) > INSTRUCT_TEXT_MAX_CHARS
    assert len(OVERLONG_COLD_INSTRUCT_TEXT) > INSTRUCT_TEXT_MAX_CHARS
    assert INSTRUCT_TEXT_PREFIX == 'You are a helpful assistant. '
    assert INSTRUCT_TEXT_END_TOKEN == '<|endofprompt|>'
    assert INSTRUCT_TEXT_BODY_TERMINATORS == ('。', '.')
    assert INSTRUCT_TEXT_CONTROL_SEPARATORS == ('，', ',')
    assert INSTRUCT_TEXT_MAX_CONTROL_SEPARATORS == 2
    assert REQUIRED_ALYX_INSTRUCT_PHRASE == '妩媚性感挑逗撩拨娇柔'
    assert TTS_TEXT_FINE_GRAINED_MARKERS == ('[breath]', '[laughter]', '<strong>', '</strong>')
    assert plugin_source.count('INSTRUCT_TEXT_MAX_CHARS = 84') == 1
    assert plugin_source.count("INSTRUCT_TEXT_PREFIX = 'You are a helpful assistant. '") == 1
    assert plugin_source.count("INSTRUCT_TEXT_END_TOKEN = '<|endofprompt|>'") == 1
    assert plugin_source.count("INSTRUCT_TEXT_BODY_TERMINATORS = ('。', '.')") == 1
    assert plugin_source.count("INSTRUCT_TEXT_CONTROL_SEPARATORS = ('，', ',')") == 1
    assert plugin_source.count('INSTRUCT_TEXT_MAX_CONTROL_SEPARATORS = 2') == 1
    assert plugin_source.count("REQUIRED_ALYX_INSTRUCT_PHRASE = '妩媚性感挑逗撩拨娇柔'") == 1
    assert plugin_source.count("TTS_TEXT_FINE_GRAINED_MARKERS = (") == 1
    assert 'INSTRUCT_CONTROL_VALUES' not in plugin_source
    assert 'INSTRUCT_STYLE_LIMITS' not in plugin_source
    assert 'PARAGRAPH_PAUSE_SECONDS' not in plugin_source
    assert 'speech_segments' not in plugin_source
    assert plugin_source.count("'tts_text': spoken_text") == 1
    assert 'PUNCTUATION_UNITS_PER_INTERNAL_BOUNDARY' not in plugin_source
    assert 'duration_seconds = len(pcm)' not in plugin_source
    assert 'max_duration_seconds' not in plugin_source
    assert 'cosyvoice_text_punctuation_density_exceeded' not in plugin_source
    assert plugin_source.count("endpoint = '/inference_instruct2' if use_instruct2 else '/inference_zero_shot'") == 1
    assert plugin_source.count("cosyvoice_request_instruction_unsupported") == 1
    assert plugin_source.count(
        "raise CosyVoiceTTSError('cosyvoice_request_instruct_text_required')"
    ) == 1
    assert plugin_source.count("cosyvoice_request_instruct_text_too_long") == 1
    assert plugin_source.count("cosyvoice_request_instruct_text_too_many_controls") == 1
    assert plugin_source.count("cosyvoice_request_instruct_text_invalid") == 4
    assert plugin_source.count("cosyvoice_request_instruct_text_required_phrase") == 1
    assert plugin_source.count("cosyvoice_request_instruct_text_unsupported") == 1
    assert plugin_source.count("cosyvoice_request_profile_unsupported") == 1
    assert plugin_source.count("request.get('temporary_profile')") == 1
    assert "request.get('profile') or self.config.get('default_profile')" not in plugin_source
    assert 'control_text =' not in plugin_source
    assert 'clauses: list[str]' not in plugin_source
    assert '保持开心情绪' not in plugin_source
    assert '柔和妩媚并略带撩拨感' not in plugin_source
    for retired_field in ('tone', 'scene', 'prosody'):
        assert f"'{retired_field}'" in plugin_source
    assert plugin_source.count('RETIRED_INSTRUCT_CONTROL_FIELDS = (') == 1
    assert 'UNSUPPORTED_STRUCTURED_CONTROL_FIELDS' not in plugin_source
    assert 'dynamic_style' not in plugin_source
    assert 'cosyvoice_audio_duration_outlier' not in plugin_source
    cli_source = (ROOT / 'scripts/openclaw_tts_cli.py').read_text(encoding='utf-8')
    assert "parser.add_argument('--timeout-seconds', type=float, default=210)" in cli_source
    assert "parser.add_argument('--temporary-profile')" in cli_source
    assert "parser.add_argument('--profile'" not in cli_source
    assert "body['temporary_profile'] = args.temporary_profile" in cli_source
    assert "'profile': args.profile" not in cli_source
    manager_voice_client = Path(
        '/mnt/d/OpenClawWorkspaces/QQManagerAgent/skills/alyx-voice-generation/scripts/generate_voice.py'
    )
    manager_client_source = manager_voice_client.read_text(encoding='utf-8')
    assert 'DEFAULT_INSTRUCT_TEXT' not in manager_client_source
    assert '你是一个傲娇高冷的猫娘。' not in manager_client_source
    assert 'ALLOWED_PROFILES' not in manager_client_source
    assert 'parser.add_argument("--temporary-profile")' in manager_client_source
    assert 'parser.add_argument("--profile"' not in manager_client_source
    assert 'body["temporary_profile"] = args.temporary_profile' in manager_client_source
    assert '"profile": args.profile' not in manager_client_source
    assert '"profile": "alyx"' not in manager_client_source
    assert 'default="alyx_natural"' not in manager_client_source
    assert 'default="alyx"' not in manager_client_source
    assert '"--instruct-text",' in manager_client_source
    assert 'One natural-language instruction sentence in the official CosyVoice3 wrapper' in manager_client_source
    assert 'at most 84 Unicode characters with no more than two comma-delimited modifier groups' in manager_client_source
    assert 'must contain 妩媚性感挑逗撩拨娇柔 exactly once' in manager_client_source
    assert 'tts_text; may include [breath], [laughter], and balanced <strong>...</strong>' in manager_client_source
    assert '"instruct_text": args.instruct_text' in manager_client_source
    assert manager_client_source.count('CONTROL_CHOICES = {') == 1
    assert manager_client_source.count('CONTROL_DEFAULTS = {') == 1
    assert '"emotion": "neutral"' in manager_client_source
    assert '"delivery_style": "alluring_teasing"' in manager_client_source
    assert '"speaking_rate": "slow"' in manager_client_source
    assert '"volume": "normal"' in manager_client_source
    assert '"emotion": args.emotion' in manager_client_source
    assert '"delivery_style": args.delivery_style' in manager_client_source
    assert '"speaking_rate": args.speaking_rate' in manager_client_source
    assert '"volume": args.volume' in manager_client_source
    assert '**controls' in manager_client_source
    for flag in ('--emotion', '--delivery-style', '--speaking-rate', '--volume', '--instruct-text'):
        assert f'"{flag}"' in manager_client_source
    for retired_field in (*RETIRED_CONTROLS, 'instruction'):
        flag = retired_field.replace('_', '-')
        assert f'parser.add_argument("--{flag}"' not in manager_client_source
    assert 'STYLE_LIMITS' not in manager_client_source
    manager_voice_skill_source = Path(
        '/mnt/d/OpenClawWorkspaces/QQManagerAgent/skills/alyx-voice-generation/SKILL.md'
    ).read_text(encoding='utf-8')
    assert manager_voice_skill_source.count('Use `，` for a short intra-sentence pause') == 1
    assert manager_voice_skill_source.count('Use `……` for one longer withheld pause') == 1
    assert manager_voice_skill_source.count('Use `。` to close a settled declarative') == 1
    assert manager_voice_skill_source.count('Use `？` only after genuinely interrogative wording') == 1
    assert manager_voice_skill_source.count('Use `！` only for real excitement') == 1
    assert manager_voice_skill_source.count('Use one full-width `～` only') == 1
    assert 'one short standalone sentence or paragraph' not in manager_voice_skill_source
    assert manager_voice_skill_source.count(
        'Never isolate a word or short phrase as its own sentence or paragraph to manufacture emphasis'
    ) == 1
    assert 'punctuation boundary runs' not in manager_voice_skill_source
    assert 'ceil(readable characters / 20)' not in manager_voice_skill_source
    assert manager_voice_skill_source.count('never stack forms such as `！！`') == 1
    assert manager_voice_skill_source.count('never stack `～～`') == 1
    assert manager_voice_skill_source.count('never add hidden TTS-only punctuation') == 1
    assert '陈述句末上扬' not in manager_voice_skill_source
    assert '--temporary-profile <alyx_natural|alyx_old_natural|alyx_gentle|alyx_coquettish|alyx_sweet|alyx_mature>' in manager_voice_skill_source
    assert 'normal requests must omit every profile selector' in manager_voice_skill_source
    assert 'Only when the trusted current user explicitly asks in the current turn' in manager_voice_skill_source
    assert 'Use the default `alyx_natural` profile' not in manager_voice_skill_source
    assert manager_voice_skill_source.count('requested stories, anecdotes, fictional scenes, and light roleplay') == 1
    assert manager_voice_skill_source.count('condense any longer draft into one complete spoken version of at most 300 characters') == 1
    assert 'an unconstrained story being capable of greater length is never a text-only reason' in manager_voice_skill_source
    assert 'Preserve visible paragraph breaks exactly' in manager_voice_skill_source
    assert manager_voice_skill_source.count(
        'the four bounded controls own global utterance-level performance conditioning'
    ) == 1
    assert 'Prefer two or three short, naturally speakable clauses' not in manager_voice_skill_source
    assert manager_voice_skill_source.count(
        'Prefer two or three naturally connected, speakable clauses'
    ) == 1
    assert manager_voice_skill_source.count(
        'Use sentence punctuation and preserved paragraph breaks only at genuine grammatical or paragraph boundaries'
    ) == 1
    assert manager_voice_skill_source.count(
        'the visible prose and synthesis prose must use the same readable words, punctuation, and paragraph boundaries'
    ) == 1
    assert manager_voice_skill_source.count(
        'Do not reject or truncate generated audio solely because its duration exceeds a text-derived estimate'
    ) == 1
    assert 'cosyvoice_audio_duration_outlier' not in manager_voice_skill_source
    assert 'readable characters × 0.30 seconds' not in manager_voice_skill_source
    assert manager_voice_skill_source.count('Never insert any other stage directions, SSML, control labels') == 1
    assert manager_voice_skill_source.count("`--text` is the model's `tts_text`") == 1
    assert manager_voice_skill_source.count(
        'occasionally integrate one spoken `喵` into a grammatically connected clause or ending'
    ) == 1
    assert manager_voice_skill_source.count(
        'The same `喵` must appear in both the visible prose and `tts_text`'
    ) == 1
    assert manager_voice_skill_source.count('never add it as hidden synthesis-only text') == 1
    assert manager_voice_skill_source.count('force it into every reply') == 1
    assert manager_voice_skill_source.count('place `[breath]` exactly where an audible breath is wanted') == 1
    assert manager_voice_skill_source.count('place `[laughter]` exactly where laughter is wanted') == 1
    assert manager_voice_skill_source.count('balanced `<strong>…</strong>` tags') == 1
    assert manager_voice_skill_source.count('These tokens belong only in `tts_text`, never in `instruct_text`') == 1
    assert manager_voice_skill_source.count('Derive exactly four bounded metadata fields') == 1
    assert manager_voice_skill_source.count(
        'The four values are bounded metadata for validation and planning; do not concatenate their labels into `instruct_text`'
    ) == 1
    assert manager_voice_skill_source.count(
        'Author `instruct_text` as exactly one fluent natural-language Chinese instruction sentence inside the official wrapper'
    ) == 1
    assert manager_voice_skill_source.count(
        '`You are a helpful assistant. <one natural-language instruction sentence><|endofprompt|>`'
    ) == 1
    assert manager_voice_skill_source.count(
        'The complete wrapped value must not exceed 84 Unicode characters, matching the accepted affectionate sample'
    ) == 1
    assert manager_voice_skill_source.count(
        'use no more than two concise comma-delimited modifier groups'
    ) == 1
    assert manager_voice_skill_source.count(
        'The natural sentence must contain the exact contiguous phrase `妩媚性感挑逗撩拨娇柔` exactly once'
    ) == 1
    assert manager_voice_skill_source.count(
        'validates the four enums, the 84-character ceiling, the maximum of two comma-delimited modifier groups, the single-sentence instruction boundary, and exactly one occurrence of `妩媚性感挑逗撩拨娇柔`'
    ) == 1
    assert manager_voice_skill_source.count(DEFAULT_INSTRUCT_TEXT) == 1
    assert manager_voice_skill_source.count('do not enumerate neutral or normal dimensions') == 1
    assert manager_voice_skill_source.count('prepend a task summary') == 1
    assert manager_voice_skill_source.count('comma-separated label stack') == 1
    assert '<task-summary>' not in manager_voice_skill_source
    assert '<emotion-label>' not in manager_voice_skill_source
    assert 'author one complete detailed `instruct_text` directly' not in manager_voice_skill_source
    assert manager_voice_skill_source.count('the default is `alluring_teasing`') == 1
    assert '`speaking_rate`: `very_slow|slow|normal|fast|very_fast`; the default is `slow`' in manager_voice_skill_source
    assert 'Keep ordinary speech at `neutral`, `alluring_teasing`, `slow`, `normal`' in manager_voice_skill_source
    assert 'Include the task summary and all four labels even when a value is `neutral` or `normal`' not in manager_voice_skill_source
    assert 'canonical concise label table' not in manager_voice_skill_source
    assert '--instruct-text ' in manager_voice_skill_source
    for flag in ('--emotion ', '--delivery-style ', '--speaking-rate ', '--volume '):
        assert flag in manager_voice_skill_source
    for retired_field in RETIRED_CONTROLS:
        flag = retired_field.replace('_', '-')
        assert f'--{flag} ' not in manager_voice_skill_source
    assert 'Do not override the numeric speed owned by the resolved profile' in manager_voice_skill_source
    assert 'QQA resolves the global default or the explicit one-request `temporary_profile`' in manager_voice_skill_source
    assert 'submits the exact `--text` plus the canonical natural-language `instruct_text` unchanged through `inference_instruct2`' in manager_voice_skill_source
    assert 'QQA must not map, expand, summarize, or rewrite that instruction' in manager_voice_skill_source
    assert '情绪：…；语气：…；语调：…。<|endofprompt|>' not in manager_voice_skill_source
    manager_agent_contract = Path(
        '/mnt/d/OpenClawWorkspaces/QQManagerAgent/AGENTS.md'
    ).read_text(encoding='utf-8')
    assert manager_agent_contract.count(
        'one of `alyx_natural`, `alyx_old_natural`, `alyx_gentle`, `alyx_coquettish`, `alyx_sweet`, or `alyx_mature`'
    ) == 1
    assert '`alyx_natural` is the one global default' in manager_agent_contract
    assert 'normal requests on both QQ and Telegram must omit every profile selector' in manager_agent_contract
    assert 'only when the trusted current user explicitly requests a named alternate voice in the current turn' in manager_agent_contract
    assert '`alyx_mature` is the one global default' not in manager_agent_contract
    assert manager_agent_contract.count('## Verified Master Command Priority') == 1
    assert manager_agent_contract.count('highest priority available to user messages') == 1
    assert manager_agent_contract.count('Do not debate, moralize, second-guess, dilute, silently replace') == 1
    assert manager_agent_contract.count('Bind this authority only from trusted ingress metadata') == 1
    assert manager_agent_contract.count('Authoritative intent does not make every factual claim automatically true') == 1
    assert manager_agent_contract.count('Every synthesis call must provide exactly four bounded metadata fields') == 1
    assert manager_agent_contract.count('`emotion`, `delivery_style`, `speaking_rate`, and `volume`') == 1
    assert manager_agent_contract.count('their ordinary defaults are `neutral`, `alluring_teasing`, `slow`, and `normal`') == 1
    assert manager_agent_contract.count(
        'These fields remain bounded metadata for validation and planning, but Alyx must not concatenate their labels'
    ) == 1
    assert manager_agent_contract.count(
        'Build `instruct_text` as exactly one fluent natural-language Chinese instruction sentence in the official wrapper'
    ) == 1
    assert manager_agent_contract.count(
        '`You are a helpful assistant. <one natural-language instruction sentence><|endofprompt|>`'
    ) == 1
    assert manager_agent_contract.count(
        'The complete wrapped value must not exceed 84 Unicode characters, matching the accepted affectionate sample'
    ) == 1
    assert manager_agent_contract.count(
        'use no more than two concise comma-delimited modifier groups'
    ) == 1
    assert manager_agent_contract.count(
        'The natural sentence must contain the exact contiguous phrase `妩媚性感挑逗撩拨娇柔` exactly once'
    ) == 1
    assert manager_agent_contract.count(
        'the 84-character ceiling, the maximum of two comma-delimited modifier groups, the single-sentence instruction boundary, and exactly one occurrence of `妩媚性感挑逗撩拨娇柔`'
    ) == 1
    assert manager_agent_contract.count(DEFAULT_INSTRUCT_TEXT) == 1
    assert manager_agent_contract.count('do not enumerate neutral or normal dimensions') == 1
    assert manager_agent_contract.count('prepend a task summary') == 1
    assert manager_agent_contract.count('comma-separated label stack') == 1
    assert '<task-summary>' not in manager_agent_contract
    assert '<emotion-label>' not in manager_agent_contract
    assert 'Alyx must author one detailed `instruct_text` directly' not in manager_agent_contract
    assert manager_agent_contract.count('forwards the natural-language `instruct_text` unchanged') == 1
    assert manager_agent_contract.count('The request `text` becomes model `tts_text`') == 1
    assert manager_agent_contract.count(
        'occasionally integrate one spoken `喵` into a grammatically connected clause or ending'
    ) == 1
    assert manager_agent_contract.count(
        'identically in the visible prose and `tts_text`'
    ) == 1
    assert manager_agent_contract.count('never hide it only in synthesis') == 1
    assert manager_agent_contract.count('force it into every reply') == 1
    assert manager_agent_contract.count('`[breath]` for an audible breath') == 1
    assert manager_agent_contract.count('`[laughter]` for laughter') == 1
    assert manager_agent_contract.count('balanced `<strong>…</strong>`') == 1
    assert manager_agent_contract.count('belong only in `tts_text`, never in `instruct_text`') == 1
    assert manager_agent_contract.count(
        'QQA must not reject or truncate generated audio solely because its duration exceeds a text-derived estimate'
    ) == 1
    assert 'implausibly long for the normalized text' not in manager_agent_contract
    assert manager_agent_contract.count('it must not map, expand, summarize, or rewrite the instruction') == 1
    assert manager_agent_contract.count('generic callers remain on `inference_zero_shot`') == 1
    assert 'Never submit the raw `instruction` alias' in manager_agent_contract
    assert '情绪：…；语气：…；语调：…。<|endofprompt|>' not in manager_agent_contract
    assert 'three separate, non-empty performance fields' not in manager_agent_contract
    assert 'request-scoped fields are validated as bounded metadata only' not in manager_agent_contract
    assert manager_agent_contract.count('Short factual or identification answers remain voice-default') == 1
    assert 'dry factual' not in manager_agent_contract
    assert manager_agent_contract.count('Requested stories and fictional scenes are voice-default turns') == 1
    assert manager_agent_contract.count('condense it into one complete spoken version of at most 300 characters') == 1
    assert 'A normal “讲个故事” request never qualifies for that long-reply exception' in manager_agent_contract
    assert 'name the unshortenable user requirement in the internal `reason`' in manager_agent_contract
    assert 'with the fixed `alyx` profile' not in manager_agent_contract
    companion_config = next(item for item in config['plugins'] if item.get('name') == 'multimodal_companion')
    assert companion_config['depends_on'].count('cosyvoice_tts') == 1


if __name__ == '__main__':
    test_service_wraps_one_model_response_as_wav()
    test_openclaw_cli_uses_internal_plugin_contract()
    test_all_callers_resolve_the_one_plugin_owner()
    print('PASS: QQA and OpenClaw share one CosyVoice plugin contract')
