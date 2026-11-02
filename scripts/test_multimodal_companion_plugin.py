from __future__ import annotations

import tempfile
from pathlib import Path

from plugins.multimodal_companion.plugin import MultimodalCompanionPlugin
from alyx_plugin_sdk import PluginContext, PluginResultType, PluginServices


class MemoryStub:
    def recall_l2(self, **kwargs):
        return {'items': [{'text': 'l2'}]}

    def recall_l3(self, **kwargs):
        return {'items': [{'text': 'l3'}]}


class MultimodalStub:
    def __init__(self, root: Path):
        self.image = root / 'image.png'
        self.audio = root / 'voice.wav'
        self.image.write_bytes(b'png')
        self.audio.write_bytes(b'wav')

    def generate_text(self, **kwargs):
        assert kwargs['memory']['l2'][0]['text'] == 'l2'
        return '生成文本'


class WAIStub:
    def __init__(self, image: Path):
        self.image = image

    def generate(self, request):
        assert request['contract'] == 'multimodal_companion'
        assert request['profile'] == 'general'
        return {'media_path': str(self.image)}


class TTSStub:
    def __init__(self, audio: Path):
        self.audio = audio

    def generate(self, request):
        assert request['contract'] == 'multimodal_companion'
        assert request['text'] == '生成文本'
        return {'audio_path': str(self.audio)}


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = MultimodalStub(Path(tmp))
        plugin = MultimodalCompanionPlugin(
            config={'scope': {'default': 'enabled'}, 'memory': {'enabled': True}},
            services=PluginServices(
                multimodal=service,
                memory=MemoryStub(),
                service_lookup=lambda name: (
                    WAIStub(service.image) if name == 'comfyui_wai'
                    else TTSStub(service.audio) if name == 'cosyvoice_tts'
                    else None
                ),
            ),
        )
        for label, mode in [('文本', 'text'), ('图片', 'image'), ('语音', 'voice'), ('全部', 'combined')]:
            result = plugin.on_message(PluginContext(content=f'多模态 {label} 测试', user_id='1', group_id='2'))
            assert result.type == PluginResultType.REPLY
            assert result.payload['multimodal_action'] == mode
        combined = plugin.on_message(PluginContext(content='多模态 全部 测试', user_id='1', group_id='2'))
        assert combined.reply.count('MEDIA:') == 1
        assert combined.reply.count('AUDIO:') == 1
        disabled = MultimodalCompanionPlugin(
            config={'scope': {'default': 'disabled'}},
            services=PluginServices(
                multimodal=service,
                service_lookup=lambda name: (
                    WAIStub(service.image) if name == 'comfyui_wai'
                    else TTSStub(service.audio) if name == 'cosyvoice_tts'
                    else None
                ),
            ),
        ).on_message(PluginContext(content='多模态 图片 测试', group_id='9'))
        assert disabled.type == PluginResultType.PASS
        normal = plugin.on_message(PluginContext(content='普通消息', group_id='2'))
        assert normal.type == PluginResultType.PASS
    print('PASS: multimodal companion modes, memory routing, and disable isolation')


if __name__ == '__main__':
    main()
