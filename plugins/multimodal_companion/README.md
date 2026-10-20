# Multimodal Companion

Canonical plugin for explicit text, image, voice, and combined companion workflows.

Commands:

- `多模态 文本 <prompt>`
- `多模态 图片 <prompt>`
- `多模态 语音 <prompt>`
- `多模态 全部 <prompt>`

Text generation uses `PluginServices.multimodal_service()` and optional `MemoryService`
recall. Image generation resolves the single `comfyui_wai` plugin service; voice generation
resolves the single `cosyvoice_tts` plugin service. Image replies use `MEDIA:` and voice
replies use `AUDIO:`. Scope remains configuration-controlled.
