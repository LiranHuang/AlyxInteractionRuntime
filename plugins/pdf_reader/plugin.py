from typing import Any

from plugins._runtime_handler_plugin import RuntimeHandlerPlugin
from plugins.pdf_reader import runtime


class PdfReaderPlugin(RuntimeHandlerPlugin):
    name = 'pdf_reader'
    priority = 53
    title = 'PDF Reader'
    handler_key = 'plugins.pdf_reader.runtime.try_handle'
    runtime_module = runtime

    def extract_context(self, content: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Return PDF-derived prompt context through the public plugin service."""
        return runtime.extract_pdf_context(content, context)


def create_plugin(config=None, services=None):
    return PdfReaderPlugin(config=config, services=services)
