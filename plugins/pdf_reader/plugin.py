from typing import Any

from qqa_plugin_sdk import PluginContext, PluginResult
from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.pdf_reader import runtime

PDF_READER_EXTRACT_CONTEXT_OPERATION = 'pdf_reader.extract_context.v1'


class PdfReaderPlugin(RuntimeHandlerPlugin):
    name = 'pdf_reader'
    priority = 53
    title = 'PDF Reader'
    handler_key = 'plugins.pdf_reader.runtime.try_handle'
    runtime_module = runtime

    def extract_context(self, content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Return PDF-derived prompt context through the public plugin service."""
        return runtime.extract_pdf_context(content, context)

    def on_message(self, context: PluginContext) -> PluginResult:
        if str(context.extras.get('_qqa_internal_operation') or '') == PDF_READER_EXTRACT_CONTEXT_OPERATION:
            payload = context.extras.get('_qqa_internal_payload')
            payload = payload if isinstance(payload, dict) else {}
            pdf_context = self.extract_context(
                str(payload.get('content') or ''),
                payload.get('context') if isinstance(payload.get('context'), dict) else {},
            )
            return PluginResult.reply_('', plugin=self.name, payload={
                'pdf_reader_operation': PDF_READER_EXTRACT_CONTEXT_OPERATION,
                'decision': {'pdf_context': pdf_context if isinstance(pdf_context, dict) else None},
            })
        return super().on_message(context)


def create_plugin(config=None, services=None):
    return PdfReaderPlugin(config=config, services=services)
