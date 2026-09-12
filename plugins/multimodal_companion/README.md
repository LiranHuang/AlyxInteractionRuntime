# Multimodal Companion

Canonical plugin for explicit text, image, voice, and combined companion workflows.

Commands:

- `多模态 文本 <prompt>`
- `多模态 图片 <prompt>`
- `多模态 语音 <prompt>`
- `多模态 全部 <prompt>`

The plugin depends only on `PluginServices.multimodal_service()` and the optional public
`MemoryService` contract. Image replies use `MEDIA:`; voice replies use `AUDIO:`.
It is disabled by default until a production generation adapter is configured.
